import { useEffect, useState } from 'react';
import { Alert, App, Button, Modal, Spin, Tabs, Tag } from 'antd';
import { CopyOutlined } from '@ant-design/icons';
import { api, money } from './api';
import type { RecordRow } from './CommissionDataTable';
import './CommissionDetail.css';

export type DetailTab = 'bonus' | 'order';
type Category = 'sales' | 'market';
type OrderInfo = {
  order_no: string;
  related: { current: boolean; owner: string; service: string; quarter: string; paid_at: string;
    amount: string; share: string | null; is_balance: boolean; category: Category }[];
  refunds: { date: string; amount: string }[];
};
const channelNames: Record<string,string> = { self:'自拓', market:'市场推荐', partner:'转介绍', pending:'待确认' };
const status = (v: boolean | null) => v == null ? '待确认' : v ? '是' : '否';
const amount = (n?: string | null) => n == null || n.trim() === '' || !Number.isFinite(Number(n)) ? '待确认' : money(n);
const ratio = (n: string | null) => n == null ? '待确认' : Number(n).toLocaleString('zh-CN', {style:'percent', maximumFractionDigits:6});
const timestamp = (s: string) => s.replace('T',' ') || '未记录';

function OrderNumber({ number }: { number: string }) {
  const {message} = App.useApp();
  async function copy() {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(number);
      } else {
        // Plain HTTP over the company intranet may not expose navigator.clipboard.
        const input = document.createElement('textarea');
        input.value = number;
        input.style.cssText = 'position:fixed;left:-9999px;top:0';
        document.body.append(input);
        try {
          input.select();
          if (!document.execCommand('copy')) throw new Error();
        } finally { input.remove(); }
      }
      message.success('订单号已复制');
    } catch { message.warning('浏览器未允许复制，请选中订单号手动复制'); }
  }
  return <div className="cd-number">订单号
    <code>{number || '未记录'}</code>
    {number && <Button type="link" size="small" icon={<CopyOutlined />} onClick={copy}>复制订单号</Button>}
  </div>;
}

function Calculation({ row, category }: {row: RecordRow; category: Category}) {
  const c = row.calculation;
  const sales = category === 'sales';
  const manual = c?.overrides ?? [];
  const manualBonus = manual.includes('奖金');
  const belowGate = sales && c?.quarter_total != null && c.threshold != null && Number(c.quarter_total) <= Number(c.threshold);
  const channel = sales ? row.purchase_type === '续费' ? '续费不区分渠道' : channelNames[c?.channel ?? ''] ?? '待确认'
    : [c?.channel ?? '待确认', row.purchase_type === '首购' && (c?.referral ? '有协会或合伙人转介绍' : '无协会或合伙人转介绍')].filter(Boolean).join(' · ');
  const problem = c?.problems?.join('；') || (row.bonus == null ? row.rule_note || '当前信息不足，暂时无法计算' : '');
  const segments = c?.segments ?? [];
  const autoZero = row.refund_timing === 'same';
  const capped = c?.payable_basis != null && Number(c.payable_basis) < Number(row.bonus_basis);
  const explanation = autoZero ? '同季度退款，奖金自动归零。退款前奖金' + (row.original_bonus == null ? '待确认' : '为 ' + amount(row.original_bonus) + ' 元')
    : row.is_clawed ? '原计奖金 ' + amount(row.original_bonus) + ' 元，已扣回，保留原季度累计营收' : manualBonus ? '以人工确认的奖金为准'
    : row.enabled === false ? '本笔不计发提成，奖金为 0 元'
    : row.bonus == null ? '奖金待确认'
    : belowGate ? '季度计入基数合计未超过起提门槛，奖金为 0 元'
    : capped ? '累计达到直接营收目标的 300%，超出部分不计奖'
    : segments.length ? '目标内和超额部分分别计算后相加'
    : '本笔奖金按计提基数乘以适用提点计算';
  return <div className="cd-calc">
    <div className="cd-math">
      <div className="cd-total">
        <div><strong>本笔奖金（元）</strong><p>{explanation}</p></div>
        <b>{amount(row.bonus)}</b>
      </div>
      {!autoZero && !row.is_clawed && !manualBonus && row.bonus != null && row.enabled && !belowGate && (
        segments.length ? segments.map((s,i) =>
          <div key={i}><span>{i === 0 ? '目标内' : '超额'}</span>
            <span>{amount(s.basis)} × {ratio(s.rate)} = {Number(s.amount).toLocaleString('zh-CN', {minimumFractionDigits:2,maximumFractionDigits:10})} 元</span>
          </div>)
          : <div><span>计算式</span><strong>{amount(c?.payable_basis ?? row.bonus_basis)} × {ratio(row.confirmed_rate)} = {amount(row.bonus)} 元</strong></div>
      )}
    </div>
    {row.refund_timing === 'cross' && <p className="cd-note">跨季度退款，保留原季度计提结果。已确认扣回的奖金归零。</p>}
    {manual.length > 0 && <div className="cd-manual"><Tag color="blue">人工确认</Tag>{manual.join('、')}</div>}
    {problem && <Alert type="warning" showIcon title={problem} />}
    <h3>1　确认本笔基数</h3>
    <dl>
      <dt>订单金额</dt><dd>{amount(row.order_amount)}</dd>
      <dt>本人分摊比例</dt><dd>{ratio(row.allocation_ratio)}</dd>
      <dt>奖金计算基数</dt><dd>{manual.includes('基数') ? '人工确认' : '订单金额 × 分摊比例'}　<b>{amount(row.bonus_basis)}</b></dd>
      {capped && <><dt>封顶后计奖基数</dt><dd>{amount(c?.payable_basis)}</dd></>}
    </dl>
    <h3>2　确认计提条件和档位</h3>
    <dl>
      <dt>是否计发提成</dt><dd>{status(row.enabled)}{!manual.includes('计提资格') && row.rule_note && <small>{row.rule_note}</small>}</dd>
      <dt>{sales ? '购买类型及渠道' : '购买类型及营收分类'}</dt><dd>{row.purchase_type || '待确认'} · {channel}</dd>
      {sales && <><dt>季度基数合计 / 起提门槛</dt><dd>{amount(c?.quarter_total)} / {amount(c?.threshold)}</dd></>}
      <dt>本笔前累计 → 本笔后累计</dt><dd>{amount(c?.before)} → {amount(row.revenue_total)}</dd>
      {sales || c?.channel === '直接营收'
        ? <><dt>季度直接营收目标</dt><dd>{c?.target == null ? '待配置' : amount(c.target)}</dd></> : null}
      <dt>适用提点</dt><dd><b>{row.rate_display || '待确认'}</b></dd>
    </dl>
    <p className="cd-note">{sales ? '按本人分摊金额累计。' : '只累计直接营收的本人分摊金额。'}不计提或扣回奖金均不影响累计营收。查询筛选不改变季度累计。</p>
  </div>;
}

function OrderDetail({row}: {row: RecordRow}) {
  const [data,setData] = useState<OrderInfo>();
  const [error,setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    api<OrderInfo>('/commission-data/order?' + new URLSearchParams({record:row.record_key}), {signal: controller.signal})
      .then(info => {
        if (info.order_no !== row.order_no.trim()) throw new Error('订单数据已更新，请重新查询');
        setData(info);
      })
      .catch(e => {if (!controller.signal.aborted) setError(e.message);});
    return () => controller.abort();
  }, [row.record_key, row.order_no]);
  return <div>
    <dl>
      <dt>付款公司</dt><dd>{row.company || '—'}</dd>
      {row.charge_sys_id && !row.company?.startsWith('收费系统ID：') && <><dt>收费系统ID</dt><dd>{row.charge_sys_id}</dd></>}
      <dt>{row.is_balance ? '余额入账时间' : '付款时间'}</dt><dd>{timestamp(row.paid_at)}</dd>
      <dt>本笔金额 / 分摊比例</dt><dd>{amount(row.order_amount)} 元 / {ratio(row.allocation_ratio)}</dd>
      <dt>订单状态 / 是否扣回</dt><dd>{row.order_status} / {status(row.is_clawed)}</dd>
    </dl>
    {error ? <Alert showIcon type="error" title={error}/> : !data ? <div className="cd-loading"><Spin /></div> : <>
      <h3>{row.order_no ? '同一订单号下的服务和分摊' : '当前记录'}（{data.related.length}）</h3>
      <p className="cd-note">仅列出你有权查看的明细。同一服务多人分摊时，订单金额不重复相加。</p>
      <div className="cd-related">
        <table><thead><tr><th>服务 / 归属</th><th>期间 / 时间</th><th>订单金额</th><th>来源分摊金额</th></tr></thead>
          <tbody>{data.related.map((r,i) => <tr key={i} className={r.current ? 'cd-current' : ''}>
            <td>{r.current && <Tag color="blue">当前</Tag>}{r.service || '—'}<small>{r.category === 'sales' ? '销售' : '市场'} · {r.owner}</small></td>
            <td>{r.quarter}{r.is_balance && <Tag>部分退款余额</Tag>}<small>{timestamp(r.paid_at)}</small></td>
            <td>{amount(r.amount)}</td><td>{r.share == null ? '—' : amount(r.share)}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <h3>退款记录</h3>
      {data.refunds.length ? <dl>{data.refunds.map((e,i) =>
        <div key={i} className="cd-event"><dt>{timestamp(e.date)}</dt><dd>订单级退款 {amount(e.amount)} 元</dd></div>)}</dl>
        : <p className="cd-note">{row.is_refunded ? '本笔已标记退款，暂无对应的退款时间和金额明细。' : '暂无关联退款明细。'}</p>}
    </>}
  </div>;
}

export default function CommissionDetail({row, category, tab, onClose}: {
  row: RecordRow; category: Category; tab: DetailTab; onClose: () => void;
}) {
  return <Modal title={`${row.owner || '未署名'} · ${row.quarter} · ${row.service || '订单详情'}`} open
    className="commission-detail" width={660} footer={null} onCancel={onClose} centered>
    <OrderNumber number={row.order_no}/>
    <Tabs defaultActiveKey={tab} items={[
      {key:'bonus',label:'奖金计算明细',children:<Calculation row={row} category={category}/>},
      {key:'order',label:'订单详情',children:<OrderDetail row={row}/>},
    ]}/>
  </Modal>;
}
