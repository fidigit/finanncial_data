"""Market commission calculation shared by the table and workbook exports."""
import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from backend.app import commission_snapshot
from backend.bonus_config import all_settings, market_rates
from backend.bonus_rules import RENEWAL_RATE, capped_basis, order_year, shared_service_rule
from backend.commission_data import project_row, record_key, refund_key, settlement_order, commission_page, apply_clawbacks
from backend.sales_formulas import decimal, effective_target, global_parameters

CENT = Decimal('0.01')
ZERO = Decimal(0)


def money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def market_basis(values):
    amount = decimal(values.get('订单金额'))
    share = decimal(values.get('_share_amount'))
    if amount is None:
        return None, None
    if not values.get('_source_id'):
        return None, None
    if share is None or (not amount and share) or (amount and not ZERO <= share / amount <= 1):
        return None, None
    # The source share equals amount × the unrounded ratio.
    return share / amount if amount else Decimal(1), money(share)


def percent(rate):
    return format((rate * 100).normalize(), 'f') + '%'


def text_number(value):
    return str(value) if value is not None else None


def classify(values):
    value = values.get('直接/间接收入', '').strip()
    return {'直接收入': '直接营收', '间接收入': '间接营收',
            '直接营收': '直接营收', '间接营收': '间接营收'}.get(value, '待确认')


def payment_time(values):
    try:
        return datetime.fromisoformat(values.get('付费时间', '')).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def calculate_market(group, threshold, rates):
    cumulative = ZERO
    for paid, row in sorted(group, key=lambda item: settlement_order(*item)):
        trace = row['calculation']
        basis, channel = decimal(row['bonus_basis']), trace['channel']
        direct = channel == '直接营收'
        before = cumulative
        if direct and basis is not None and paid:
            cumulative += basis
        # Only direct revenue consumes the direct target. Referral work is independent.
        payable = capped_basis(basis, before, threshold) if direct else basis
        trace.update(before=str(before), target=text_number(threshold),
                     payable_basis=text_number(payable),
                     over_target=cumulative > threshold if threshold else None)
        row['revenue_total'] = str(cumulative) if paid else None
        rate, bonus, label = None, None, '待确认'
        if row['enabled'] is False:
            rate, bonus, label = ZERO, money(ZERO), '0%（不计提）'
        elif row['enabled'] is None:
            trace['problems'].append('计提资格待确认')
        elif basis is None:
            trace['problems'].append('分摊金额待确认')
        elif not paid:
            trace['problems'].append('付款时间待确认')
        elif channel == '待确认':
            trace['problems'].append('直接／间接营收待确认')
        elif not payable and basis:
            rate, bonus, label = ZERO, money(ZERO), '0%（已封顶）'
        elif row['purchase_type'] == '续费':
            rate = RENEWAL_RATE
        elif row['purchase_type'] == '首购' and direct:
            rate = rates['direct_referral' if trace['referral'] else 'direct_no_referral']
        elif row['purchase_type'] == '首购':
            rate = rates['indirect_first']
        else:
            trace['problems'].append('首购／续费待确认')
        if rate is not None and bonus is None:
            # Keep the unrounded commission until the quarter is summed.
            bonus = payable * rate
            label = percent(rate)
        row.update(confirmed_rate=text_number(rate), bonus=text_number(bonus), rate_display=label)


def market_response(db, user, page, page_size, search, quarter, owner, payment_sort='none', company='', is_paid='', is_refunded='', is_clawed=''):
    snapshot = commission_snapshot(db, user, category='market', page_size=1000000)
    all_rows = snapshot['rows']
    settings = all_settings(db)
    vip_minimum = global_parameters(settings)['vip_minimum']
    rates = {key: Decimal(value) / 100 for key, value in market_rates(settings).items()}
    peers = defaultdict(set)
    for raw in all_rows:
        values = raw['values']
        if values.get('订单号'):
            peers[(values['订单号'], values.get('付费项目'))].add(values.get('BD姓名', '').strip())
    groups, calculated, rules = defaultdict(list), {}, {}
    for raw in all_rows:
        values = raw['values']
        service = values.get('付费项目', '')
        rule = shared_service_rule(settings, service, values.get('订单金额'), vip_minimum, order_year(values))
        rules[service] = rule
        saved = settings.get(record_key(raw))
        confirmation = {**json.loads(saved.value), 'version': saved.version} if saved else None
        row = project_row(raw, rule, confirmation, refund_key(values.get('订单号', '')) in settings)
        ratio, basis = market_basis(values)
        name, period = row['owner'].strip(), row['quarter']
        shared = peers[(row['order_no'], service)] - {name, ''}
        market_bd = values.get('_market_name', '').strip()
        if market_bd in ('无', '测试', 'null', 'None'):
            market_bd = ''
        channel = classify(values)
        row.update(allocation_ratio=text_number(ratio), bonus_basis=text_number(basis),
                   shared_bd=('、'.join(sorted(shared)) or '共享订单') if ratio is not None and ratio < 1 else '',
                   market_bd=market_bd or row['market_bd'], market_pending=row['market_pending'] and not market_bd,
                   calculation={'channel': channel, 'referral': bool(row['referral']),
                                'problems': [], 'overrides': ['计提资格'] if confirmation and isinstance(confirmation.get('enabled'), bool) else []})
        groups[(name, period)].append((payment_time(values), row))
        calculated[row['row_id']] = row
    for (name, period), group in groups.items():
        calculate_market(group, decimal(effective_target(settings, name, period)), rates)
    apply_clawbacks(calculated, settings)
    return {**commission_page(snapshot, calculated, page, page_size, search, quarter, owner,
                              payment_sort, company, is_paid, is_refunded, is_clawed),
            'pending_services': [], 'rules': rules, 'can_edit': user.role in ('admin', 'superadmin'),
            'can_edit_note': True}
