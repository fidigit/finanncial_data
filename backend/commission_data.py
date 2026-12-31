"""Commission confirmation projection. No unapproved financial calculations."""
import hashlib
import json
from datetime import datetime
from typing import Literal

from backend.reference_data import charge_system_id, payment_company, team_labels, sort_payment_groups

StatusFilter = Literal['', 'yes', 'no', 'pending']


def claw_key(values):
    from scripts.sync_commission import identity
    if not values.get('订单号'):
        return ''
    try:
        fields = identity(values) + (values.get('_refund_line') or '1',)
    except ArithmeticError:
        return ''
    return 'claw:' + hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def payment_quarter(value):
    try:
        date = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return f'{date.year}Q{(date.month - 1) // 3 + 1}'


def settlement_order(stamp, row):
    return (stamp or datetime.max, row.get('order_no', ''), row['purchase_type'] == '续费', row['row_id'])


def apply_clawbacks(calculated, settings):
    from collections import Counter
    counts = Counter(row['claw_key'] for row in calculated.values() if row['is_refunded'])
    for row in calculated.values():
        refund = bool(row['is_refunded'])
        row['order_status'] = '退款' if refund else '正常'
        key = row['claw_key']
        # The MySQL refund timestamp belongs to this specific line. Legacy ledgers
        # record the refund of the original and of each subsequent balance separately.
        if refund and not row.get('refund_at') and row.get('order_no'):
            ledger = settings.get('refundledger:' + refund_key(row['order_no']))
            events = json.loads(ledger.value) if ledger else []
            if row.get('is_balance'):
                events = [e for e in events if e['date'] > row['paid_at']]
            if events:
                row['refund_at'] = events[0]['date']
        paid_q = payment_quarter(row.get('paid_at'))
        refund_q = payment_quarter(row.get('refund_at'))
        timing = ('same' if refund_q == paid_q else 'cross') if refund and paid_q and refund_q else None
        row['refund_timing'] = timing
        row['can_claw'] = bool(refund and key and counts[key] == 1)
        saved = settings.get(key) if row['can_claw'] else None
        row['claw_version'] = saved.version if saved else 0
        row['is_clawed'] = json.loads(saved.value)['is_clawed'] if saved else None
        row['original_bonus'] = row['bonus']
        if timing == 'same' or row['is_clawed']:
            row['bonus'] = '0.00'


def commission_page(snapshot, calculated, page, page_size, search, quarter, owner,
                    payment_sort, company, is_paid, is_refunded, is_clawed):
    """Filter the final, permission-scoped rows without changing quarterly totals."""
    needle = search.strip().casefold()
    flags = {'yes': True, 'no': False, 'pending': None}
    selected = []
    for raw in snapshot['rows']:
        values = raw['values']
        row = calculated[raw['row_id']]
        if ((quarter and row['quarter'] != quarter) or (owner and row['owner'] != owner)
                or (company and payment_company(values) != company)
                or (is_paid and row['is_paid'] is not flags[is_paid])
                or (is_refunded == 'normal' and row['is_refunded'] is True)
                or (is_refunded and is_refunded != 'normal' and row['is_refunded'] is not flags[is_refunded])
                or (is_clawed and row['is_clawed'] is not flags[is_clawed])
                or (needle and needle not in row['company'].casefold() and not any(needle in value.casefold() for value in values.values()))):
            continue
        selected.append(raw)
    sort_payment_groups(selected, payment_sort)
    visible = selected[(page - 1) * page_size:page * page_size]
    return {'rows': [with_display_note(calculated[raw['row_id']]) for raw in visible],
            'total': len(selected), 'options': snapshot['options'],
            'source_dates': {k:snapshot['rows'][0]['values'].get(k) for k in ('_order_dt','_refund_dt')} if snapshot['rows'] else {},
            'snapshot_updated_at': snapshot.get('snapshot_updated_at'),
            'mysql_snapshot': snapshot.get('source_name') == 'mysql-buss-reference.csv'}


def bonus_segments(inside, low, excess, high):
    # Keep unrounded contributions. Rounding each part before summing can lose a cent.
    return [{'basis': str(basis), 'rate': str(rate), 'amount': str(basis * rate)}
            for basis, rate in ((inside, low), (excess, high))]


def service_key(service):
    return 'commission_service_' + hashlib.sha256(service.encode()).hexdigest()[:40]


def record_key(row):
    if row['values'].get('_source_id'):
        identity='hiido_report.dws_marki_bill_detail_bd_quarter_buss_da:'+row['values']['_source_id']
        return 'commission_record_' + hashlib.sha256(identity.encode()).hexdigest()[:40]
    identity = json.dumps(row['values'], ensure_ascii=False, sort_keys=True) + ':' + str(row['row_id'])
    return 'commission_record_' + hashlib.sha256(identity.encode()).hexdigest()[:40]


def refund_key(order_no):
    return 'bonus_refund_' + hashlib.sha256(order_no.strip().encode()).hexdigest()[:40]


def project_row(row, rule=None, confirmation=None, refunded=False):
    values = row['values']
    confirmed = confirmation or {}
    enabled = confirmed.get('enabled')
    if enabled is None:
        enabled = rule.get('enabled') if rule else None
    try:
        paid_date = datetime.fromisoformat(values.get('付费时间', '')).strftime('%Y年%m月%d日')
    except ValueError:
        paid_date = values.get('付费时间', '')
    source = values.get('订单来源', '').strip()
    referral = source if source in ('协会推荐', '合伙人推荐') and values.get('首购/续费') != '续费' else ''
    return {
        'row_id': row['row_id'], 'record_key': record_key(row), 'order_no': values.get('订单号', ''),
        'quarter': values.get('季度', ''), 'owner': values.get('BD姓名', ''),
        'company': payment_company(values), 'charge_sys_id': charge_system_id(values),
        'teams': team_labels(values) if not values.get('付款户名', '').strip() and not charge_system_id(values) else [],
        'paid_date': paid_date, 'paid_at': values.get('付费时间', ''), 'service': values.get('付费项目', ''),
        'is_balance': '_balance_refunded' in values, 'claw_key': claw_key(values),
        'refund_at': values.get('_refund_at',''), 'refund_amount': values.get('_refund_amount',''),
        'order_dt': values.get('_order_dt',''), 'refund_dt': values.get('_refund_dt',''),
        'purchase_type': values.get('首购/续费', ''), 'order_amount': values.get('订单金额', ''),
        'enabled': enabled, 'rule_enabled': rule.get('enabled') if rule else None,
        'rule_note': rule.get('note', '') if rule else '', 'rule_issue': rule.get('issue', '') if rule else '',
        'shared_bd': confirmed.get('shared_bd', ''), 'allocation_ratio': confirmed.get('allocation_ratio'),
        'bonus_basis': confirmed.get('bonus_basis'),
        'market_bd': confirmed.get('market_bd', ''),
        'market_pending': '市场同事推荐' in source and not confirmed.get('market_bd'),
        'referral': referral, 'revenue_total': None, 'tier_rate': None,
        'confirmed_rate': confirmed.get('confirmed_rate'), 'bonus': confirmed.get('bonus'),
        'is_paid': confirmed.get('is_paid'), 'is_refunded': (values['_balance_refunded'] == '是' if '_balance_refunded' in values else True if refunded or values.get('_refund_line') else confirmed.get('is_refunded')),
        'note': confirmed.get('note') or ('部分退款余额' if '_balance_refunded' in values else ''), 'source_bonus': values.get('奖金金额', ''),
        'version': confirmed.get('version', 0), 'confirmation': confirmed,
    }


def with_display_note(row):
    """Expose exactly the editable note shown on screen, including the initial generated text."""
    confirmed = row.get('confirmation', {})
    if 'note_override' in confirmed:
        row['note'] = confirmed['note_override']
    else:
        parts = [row.get('note') or row.get('rule_note', '')]
        calculation = row.get('calculation') or {}
        parts.extend(calculation.get('problems', []))
        overrides=[name for name in calculation.get('overrides',[]) if name!='计提资格' or not confirmed.get('eligibility_note')]
        if overrides:
            parts.append('人工覆盖：' + '、'.join(overrides))
        row['note'] = '\n'.join(str(p) for p in parts if p)
    eligibility_note=confirmed.get('eligibility_note')
    if eligibility_note and eligibility_note not in row['note'].split('\n'):
        row['note']='\n'.join(filter(None,[row['note'],eligibility_note]))
    return row
