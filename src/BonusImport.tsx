import { useState } from 'react';
import { Alert, App, Button, Card, Descriptions, Modal, Table, Upload } from 'antd';
import { UploadOutlined } from '@ant-design/icons';

type Status = { is_paid?: boolean | null; is_clawed?: boolean | null };
type Change = { service?:string; sheet: string; owner: string; quarter: string; order_no: string; before: Status; after: Status };
type Preview = { suffix: string; filename: string; total: number; changed_count: number; rows: Change[] };

const show = (value?: boolean | null) => value == null ? '待确认' : value ? '是' : '否';

async function uploadFile<T>(endpoint: string, file: File, type: string): Promise<T> {
  const response = await fetch(endpoint + '?' + new URLSearchParams({ filename: file.name }), {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': type, 'X-Requested-With': 'BD-Workbench' }, body: file,
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw Error(result.detail || '导入失败，请检查文件格式和内容');
  return result as T;
}

export default function BonusImport() {
  const title = '导入XLSX';
  const { message } = App.useApp();
  const [busy, setBusy] = useState(false), [file, setFile] = useState<File>();
  const [preview, setPreview] = useState<Preview>(), [error, setError] = useState('');
  const submit = (file: File, preview: boolean) => uploadFile<Preview>(
    '/api/bonus-import/all' + (preview ? '/preview' : ''), file,
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  );
  return <>
    <Upload accept=".xlsx" showUploadList={false} disabled={busy} beforeUpload={async selected => {
      if (!selected.name.toLowerCase().endsWith('.xlsx') || selected.size > 10 * 1024 * 1024) {
        message.error('请选择 10MB 以内的系统导出 XLSX 文件'); return Upload.LIST_IGNORE;
      }
      setBusy(true); setError('');
      try { const result = await submit(selected, true); setFile(selected); setPreview(result); }
      catch (e) { message.error((e as Error).message); }
      finally { setBusy(false); }
      return Upload.LIST_IGNORE;
    }}><Button aria-label={title} icon={<UploadOutlined />} loading={busy}>{title}</Button></Upload>
    <Modal title="奖金导入预览" width={820} open={!!preview} closable={!busy} maskClosable={!busy}
      confirmLoading={busy} okText="确认导入"
      onCancel={() => { if (!busy) { setPreview(undefined); setFile(undefined); setError(''); } }}
      onOk={async () => {
        if (!file) return;
        setBusy(true); setError('');
        try {
          const result = await submit(file, false);
          message.success('导入成功，已更新 ' + result.changed_count + ' 项变更');
          setPreview(undefined); setFile(undefined);
          window.dispatchEvent(new Event('bonus-rules-changed'));
        } catch (e) { setError((e as Error).message); }
        finally { setBusy(false); }
      }}>
      <Alert type="info" showIcon title="同季度退款自动归零。跨季度退款保留原奖金，仅管理员可通过回传确认扣回。退款与扣回不改变累计营收。" description="请使用当前账号最后一次导出的文件。确认导入时会再次校验，整批成功后才保存。" />
      {error && <Alert style={{ marginTop: 12 }} type="error" showIcon title={error} />}
      <Descriptions style={{ marginTop: 16, marginBottom: 16 }} column={2} items={[
        { key: 'file', label: '文件', children: preview?.filename, span: 2 },
        { key: 'version', label: '导出版本', children: preview?.suffix },
        { key: 'count', label: '记录', children: '共 ' + (preview?.total || 0) + ' 条，' + (preview?.changed_count || 0) + ' 项变更' },
      ]} />
      <Table<Change> size="small" rowKey={(_, i) => String(i)} pagination={false} dataSource={preview?.rows || []}
        scroll={{ y: 330 }} locale={{ emptyText: '没有状态变化，确认后此版本会标记为已导入' }} columns={[
          { title: '工作表', dataIndex: 'sheet' }, { title: 'BD 姓名', dataIndex: 'owner' },
          { title: '季度', dataIndex: 'quarter' }, { title: '订单号／会议日期', dataIndex: 'order_no' },
          { title: '服务', dataIndex: 'service' },
          { title: '变更项', render: (_, row) => 'is_clawed' in row.after ? '扣回' : '发放' },
          { title: '变更前 → 变更后', render: (_, row) => {
            const field = 'is_clawed' in row.after ? 'is_clawed' : 'is_paid';
            return show(row.before[field]) + ' → ' + show(row.after[field]);
          } },
        ]} />
      {(preview?.changed_count || 0) > 50 && <p className="subtext">仅预览前 50 项，确认后提交全部变更。</p>}
    </Modal>
  </>;
}

export function BonusImportWorkspace({ canImportRefunds }: { canImportRefunds: boolean }) {
  return <Card title="奖金状态回传">
    <BonusImport />
    <p className="subtext">请上传本人最后一次导出的 XLSX。{canImportRefunds
      ? '可同时修改发放状态和退款明细的扣回状态。'
      : '仅可修改本人的发放状态，请保持扣回列不变。'}</p>
  </Card>;
}
