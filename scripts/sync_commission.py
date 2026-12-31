"""Build one atomic order snapshot from two independently dated full partitions."""
import csv
import hashlib
import json
import os
import tempfile
from collections import defaultdict, deque
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pymysql
from scripts.import_buss_snapshot import FIELDS, ROOT

ORDER = 'dws_marki_bill_detail_bd_quarter_buss_da'
REFUND = 'dws_marki_refund_bill_detail_da'
EXTRA = ['_team_id', '_team_name', '_charge_sys_id', '_refund_at', '_refund_amount', '_refund_line', '_order_dt', '_refund_dt']


def identity(row):
    return tuple(row.get(k, '').strip() for k in ('订单号','付费项目','BD姓名','付费时间')) + (
        str(Decimal(row.get('订单金额') or '0').normalize()),)


def normalized(x):
    return '' if x is None else str(x).strip()


def merge(orders, refunds, previous):
    old = defaultdict(deque)
    for row in previous:
        old[identity(row)].append(row['_source_id'])
    result = []
    for record in orders:
        row = {key: normalized(record[col]) for key, col in FIELDS.items()}
        row['_team_id'] = normalized(record.get('team_id'))
        row['_team_name'] = normalized(record.get('team_name'))
        row['_charge_sys_id'] = normalized(record.get('charge_sys_id'))
        result.append(row)
    merge_refunds(result, refunds)
    assign_ids(result, old, orders[0]['dt'], refunds[0]['dt'])
    return result


def merge_refunds(result, refunds, *, missing_only=False):
    groups = defaultdict(list)
    for row in result:
        groups[row['订单号']].append(row)
    candidates = defaultdict(set)
    for item in refunds:
        names = normalized(item['buss_name']).split('/')
        uids = normalized(item['buss_uids']).split(',')
        if len(names)==len(uids)==1 and uids[0] not in ('','0') and names[0] not in ('','无'):
            candidates[uids[0]].add(names[0])
    by_uid = {uid: next(iter(names)) for uid, names in candidates.items() if len(names) == 1}
    for item in refunds:
        number = normalized(item['trade_no'])
        if not number:
            raise ValueError('Missing refund trade number')
        names = [n.strip() for n in normalized(item['buss_name']).split('/') if n.strip() not in ('','无')]
        if missing_only and (names or number in groups):
            continue
        total = Decimal(str(item['amount']))
        paid = normalized(item['pay_time'])
        # A unique, full share is the only safe way to infer an absent BD.
        inferred = False
        if not names and paid and number not in groups:
            try:
                info = json.loads(item.get('sub_order_info') or '{}')
                allocation = info.get('bussProportion') or []
                if len(allocation) == 1 and Decimal(str(allocation[0].get('proportion'))) == 100:
                    owner = by_uid.get(normalized(allocation[0].get('bussUid')))
                    if owner:
                        names, inferred = [owner], True
            except (ValueError, AttributeError, ArithmeticError, TypeError):
                pass
        if missing_only and not inferred:
            continue
        stamp = datetime.fromisoformat(paid) if paid and names else None
        info = json.loads(item['sub_order_info'] or '{}') if names else {}
        parts = json.loads(item['subs'] or '[]') if names else []
        if not parts:
            parts = [dict(name=item['service_name'], amountYuan=str(total),no=1)]
        for part in parts:
            if not normalized(part.get('amountYuan')):
                part['amountYuan'] = str(Decimal(str(part['amount'])) / 100)
        shares = {str(v['bussUid']):Decimal(str(v['proportion'])) for v in info.get('bussProportion') or []}
        uids = normalized(item['buss_uids']).split(',')
        if len(names)>1 and (len(names)!=len(uids) or sum(shares.values())!=100):
            raise ValueError('Ambiguous share allocation')
        if sum(Decimal(str(s['amountYuan'])) for s in parts)!=total:
            raise ValueError('Refund components do not reconcile')
        for position, part in enumerate(parts, 1):
            service = normalized(part.get('nameDiy') or part['name'])
            amount = Decimal(str(part['amountYuan']))
            matches = [row for row in groups[number] if row['付费项目']==service and
                       Decimal(row['订单金额'])==amount and row['付费时间']==paid]
            meta = dict(_refund_at=normalized(item['update_time']),_refund_amount=str(total),
                        _refund_line=normalized(part.get('no') or position))
            if normalized(item.get('relation_type')) == '收费系统ID':
                meta['_charge_sys_id'] = normalized(item.get('relation_id'))
            if normalized(item.get('relation_type')) == '团队ID':
                meta.update(_team_id=normalized(item.get('relation_id')), _team_name=normalized(item.get('relation_name')))
            for row in matches:
                direct_id = row.get('_charge_sys_id')
                row.update(meta)
                if direct_id and direct_id != '0':
                    row['_charge_sys_id'] = direct_id
            for index, owner in enumerate(names):
                if any(row['BD姓名']==owner for row in matches):
                    continue
                proportion = shares[uids[index]] if len(names)>1 else Decimal(100)
                row = next((x for x in matches if not x['BD姓名'] and len(names)==1),None)
                if row is not None:
                    row['BD姓名']=owner
                    row['有/无归属BD']='有归属'
                    if not row['_share_amount']:
                        row['_share_amount']=str(amount)
                    continue
                sources = info.get('customFromList') or [{}]
                market_uid = info.get('marketBussUid')
                share = str(amount*proportion/100)
                row = dict.fromkeys(FIELDS,'')
                row.update(meta)
                row.update(订单号=number,付费项目=service,订单金额=str(amount),BD姓名=owner,
                           季度=f'{stamp.year}Q{(stamp.month-1)//3+1}',付费时间=paid,
                           付款户名=normalized(item['pay_account_name']),营收金额=share,
                           运营姓名=normalized(item['op_name']),支付方式=normalized(item['pay_type']),
                           订单来源=normalized(item['custom_from'] or sources[0].get('customFrom')),
                           订单来源补充=normalized(item['custom_from_diy'] or sources[0].get('customFromDiy')),
                           _share_amount=share,_market_name=by_uid.get(str(market_uid),'') if market_uid else '')
                # Existing named refunds use the original is_renew, like the order snapshot.
                # Only UID-recovered rows use the individual service's purchase type first.
                purchase = normalized(item['is_renew'])
                if inferred or not purchase:
                    purchase = normalized(part.get('orderType')) or purchase
                row['首购/续费']={'0':'首购','1':'续费'}.get(purchase,'')
                row['有/无归属BD']='有归属'
                result.append(row)


def assign_ids(result, old, order_dt, refund_dt):
    seen = set()
    for row in result:
        key = identity(row)
        ordinal = len(seen)
        ids = old.get(key,[])
        source = ids.popleft() if ids else 'bill:'+hashlib.sha256(json.dumps([key,row.get('_refund_line','')]).encode()).hexdigest()[:36]
        if source in seen:
            source += ':'+str(ordinal)
        seen.add(source)
        row.update(_source_id=source,_order_dt=str(order_dt),_refund_dt=str(refund_dt))


def recover_missing_rows(rows, archive):
    """Upgrade an existing snapshot in memory, without changing its rows or partition."""
    if not rows or not rows[0].get('_refund_dt'):
        return []
    refunds = json.loads(archive.read_text(encoding='utf-8-sig'))
    if not refunds or any(str(x['dt']) != rows[0]['_refund_dt'] for x in refunds):
        return []
    merged = list(rows)
    merge_refunds(merged, refunds, missing_only=True)
    added = merged[len(rows):]
    assign_ids(added, {}, rows[0]['_order_dt'], rows[0]['_refund_dt'])
    return added


def publish(orders, refunds, root=ROOT):
    if not orders or not refunds or any(len({r['id'] for r in rows})!=len(rows) for rows in (orders,refunds)):
        raise ValueError('Empty or duplicate source IDs')
    if len({r['trade_no'] for r in refunds})!=len(refunds):
        raise ValueError('Duplicate refund order')
    target=root/'data/mysql-buss-reference.csv'
    target.parent.mkdir(exist_ok=True)
    previous=[]
    if target.exists():
        with target.open(encoding='utf-8-sig',newline='') as stream:
            previous=list(csv.DictReader(stream))
    if previous:
        for field, batch in [('_order_dt',orders),('_refund_dt',refunds)]:
            if previous[0].get(field,'') > str(batch[0]['dt']):
                raise ValueError('Refusing older source partition')
    merged=merge(orders,refunds,previous)
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        stage=Path(work)/target.name
        with stage.open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=[*FIELDS,*EXTRA])
            writer.writeheader()
            writer.writerows(merged)
        archive=Path(work)/'mysql-refunds.json'
        archive.write_text(json.dumps(refunds,ensure_ascii=False,default=str),encoding='utf8')
        os.replace(archive,target.with_name(archive.name))
        os.replace(stage,target)
    return dict(date=str(orders[0]['dt']),refund_date=str(refunds[0]['dt']),rows=len(merged),
                refunds=len(refunds),added=len(merged)-len(orders),table=ORDER)


def sync_snapshot(config, root=ROOT):
    connection=pymysql.connect(host=config['host'],port=int(config['port']),user=config['username'],
        password=config['password'],database=config['database'],connect_timeout=8,read_timeout=120,
        cursorclass=pymysql.cursors.DictCursor)
    try:
        with connection.cursor() as cur:
            def read(table):
                cur.execute(f'SELECT * FROM {table} WHERE dt=(SELECT MAX(dt) FROM {table}) ORDER BY id')
                return cur.fetchall()
            return publish(read(ORDER),read(REFUND),root)
    finally:
        connection.close()
