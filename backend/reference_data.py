"""只读参考数据入口；与奖金模型分离，后续可替换为受控数据库查询。"""
from datetime import datetime, timezone
import csv
import re
import os
from collections import Counter
from functools import lru_cache
from pathlib import Path

from fastapi import HTTPException

DEFAULT_FILE = Path(__file__).resolve().parent.parent / '参考数据.csv'


@lru_cache(maxsize=2)
def _read_snapshot(path: str, modified: int, size: int, refund_modified=None):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames or []
        if not columns or len(set(columns)) != len(columns):
            raise ValueError('表头为空或包含重复字段')
        rows = []
        for line, row in enumerate(reader, start=2):
            if None in row or None in row.values():
                raise ValueError(f'第 {line} 行列数与表头不一致')
            # Source line is the row identity: order numbers need not be unique.
            rows.append({'row_id': line, 'values': row})
    if refund_modified is not None:
        from scripts.sync_commission import recover_missing_rows
        archive = Path(path).with_name('mysql-refunds.json')
        for values in recover_missing_rows([r['values'] for r in rows], archive):
            rows.append({'row_id': len(rows) + 2, 'values': {key: values.get(key, '') for key in columns}})
    order_counts = Counter(r['values'].get('订单号', '') for r in rows if r['values'].get('订单号', ''))
    return columns, rows, sum(n - 1 for n in order_counts.values())


def sort_payment_groups(rows, direction):
    if direction == 'none':
        return
    def timestamp(row):
        try:
            value = datetime.fromisoformat(row['values'].get('付费时间', ''))
            return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
        except ValueError:
            return datetime.min if direction == 'desc' else datetime.max
    # Stable sorts retain source order for tied times and preserve the outer groups.
    rows.sort(key=timestamp, reverse=direction == 'desc')
    rows.sort(key=lambda row: (row['values'].get('季度', ''), row['values'].get('BD姓名', '')), reverse=True)


def charge_system_id(values):
    identifier = str(values.get('_charge_sys_id') or '').strip()
    if not re.fullmatch(r'[0-9]+', identifier) or not identifier.strip('0'):
        match = re.search(r'收费系统ID[：:]\s*([0-9]+)\b', values.get('业务id信息', ''), re.I)
        identifier = match.group(1) if match else ''
    return identifier if identifier.strip('0') else ''


def team_labels(values):
    teams = {}
    for line in values.get('业务id信息', '').splitlines():
        match = re.fullmatch(r'\s*(.*?)\s*[(（]团队ID[：:]\s*(\d+)[)）]\s*', line, re.I)
        if match and match[2].strip('0'):
            teams[match[2]] = match[1]
    identifier = str(values.get('_team_id') or '').strip()
    if identifier.isdigit() and identifier.strip('0'):
        name = (values.get('_team_name') or '').strip()
        teams[identifier] = teams.get(identifier) or name
    return [f'{name}（团队ID：{uid}）' if name else f'团队ID：{uid}' for uid, name in teams.items()]


def payment_company(values):
    company = values.get('付款户名', '').strip()
    if company:
        return company
    identifier = charge_system_id(values)
    if identifier:
        return f'收费系统ID：{identifier}'
    teams = team_labels(values)
    if teams:
        return '、'.join(teams)
    return '' if '_source_id' in values else values.get('业务id信息', '').strip()


def query_reference(page=1, page_size=20, search='', quarter='', owner='', project='', ownership='', allowed_owner=None, allowed_owners=None, extra_rows=(), payment_sort='none', company=''):
    imported = DEFAULT_FILE.parent / 'data/mysql-buss-reference.csv'
    path = Path(os.getenv('REFERENCE_CSV_PATH', str(imported if imported.is_file() else DEFAULT_FILE)))
    if imported.is_file() and path.resolve()==DEFAULT_FILE.resolve():
        path=imported
    if not path.is_file():
        raise HTTPException(404, '参考数据文件尚未配置，请将参考数据.csv放入项目目录或配置 REFERENCE_CSV_PATH')
    try:
        stat = path.stat()
        archive = path.with_name('mysql-refunds.json')
        stamp = archive.stat().st_mtime_ns if path.name == 'mysql-buss-reference.csv' and archive.is_file() else None
        columns, rows, duplicates = _read_snapshot(str(path), stat.st_mtime_ns, stat.st_size, stamp)
    except (OSError, UnicodeError, ValueError, csv.Error):
        raise HTTPException(422, '参考数据读取失败，请检查 UTF-8 CSV 的表头和各行列数')
    if extra_rows:
        rows = [*rows, *extra_rows]
    # Restrict before filters, pagination, dropdowns and counts, never in the browser.
    if allowed_owner is not None:
        rows = [r for r in rows if r['values'].get('BD姓名', '').strip() == allowed_owner]
        order_counts = Counter(r['values'].get('订单号', '') for r in rows if r['values'].get('订单号', ''))
        duplicates = sum(n - 1 for n in order_counts.values())
    if allowed_owners is not None:
        rows = [r for r in rows if r['values'].get('BD姓名', '').strip() in allowed_owners]
    options = {
        key: sorted({r['values'].get(field, '') for r in rows if r['values'].get(field, '')}, reverse=key == 'quarters')
        for key, field in [('quarters', '季度'), ('owners', 'BD姓名'), ('projects', '付费项目'), ('ownerships', '有/无归属BD')]
    }
    options["companies"] = sorted({name for row in rows if (name := payment_company(row["values"]))})
    needle = search.strip().casefold()
    filtered = [row for row in rows if
                (not needle or any(needle in value.casefold() for value in row['values'].values()))
                and (not quarter or row['values'].get('季度') == quarter)
                and (not owner or row['values'].get('BD姓名') == owner)
                and (not company or payment_company(row["values"]) == company)
                and (not project or row['values'].get('付费项目') == project)
                and (not ownership or row['values'].get('有/无归属BD') == ownership)]
    if payment_sort != 'none':
        sort_payment_groups(filtered, payment_sort)
    else:
        filtered.sort(key=lambda row:(row['values'].get('季度',''),row['values'].get('BD姓名','')),reverse=True)
    return {
        'columns': columns, 'rows': filtered[(page-1)*page_size:page*page_size],
        'total': len(filtered), 'source_total': len(rows), 'page': page, 'page_size': page_size,
        'source_name': path.name, 'duplicate_order_rows': duplicates,
        'snapshot_updated_at': datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        'options': options, 'mode': 'reference_snapshot',
    }
