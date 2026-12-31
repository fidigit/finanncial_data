import csv
import pytest
from scripts import import_buss_snapshot as importer


def test_snapshot_replaces_atomically_and_keeps_old_data_on_invalid_source(tmp_path,monkeypatch):
    record={key:None for key in importer.FIELDS.values()}
    record.update(id=1,buss_name='测试BD',amount='100',sales_share_amt='50',pay_quarter='2026Q4')
    records=[record]
    class Cursor:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def execute(self,*args):pass
        def fetchone(self):return {'dt':'2026-11-16'}
        def fetchall(self):return records
    class Connection:
        def cursor(self):return Cursor()
        def close(self):pass
    monkeypatch.setattr(importer.pymysql,'connect',lambda **kwargs:Connection())
    config=dict(host='test',port=3306,username='test',password='secret',database='test')
    result=importer.sync_snapshot(config,tmp_path)
    assert result['rows']==1
    target=tmp_path/'data/mysql-buss-reference.csv'
    with target.open(encoding='utf-8-sig',newline='') as stream:
        row=next(csv.DictReader(stream))
    assert row['_share_amount']=='50' and row['订单金额']=='100' and row['_source_id']=='1'
    before=target.read_bytes()
    records.append(record)
    with pytest.raises(ValueError,match='Duplicate'):
        importer.sync_snapshot(config,tmp_path)
    assert target.read_bytes()==before
    records.clear()
    with pytest.raises(ValueError,match='Empty'):
        importer.sync_snapshot(config,tmp_path)
    assert target.read_bytes()==before


def test_dual_snapshot_preserves_original_and_does_not_recreate_balance(tmp_path):
    from scripts.sync_commission import publish
    source = dict.fromkeys(importer.FIELDS.values(), '')
    source.update(id=17,dt='2026-11-15',order_id='kept',pay_time='2026-10-01 00:00:00',
                  service_name='系统',amount='2000',sales_share_amt='2000',buss_name='甲')
    refund = dict(id=11,dt='2026-11-16',trade_no='old',amount='10000',buss_name='甲',
                  pay_time='2026-07-10 12:00:00',update_time='2026-10-01 00:00:00',
                  buss_uids='1',sub_order_info='{}',subs='[]',service_name='系统',
                  pay_account_name='测试',op_name='',pay_type='',custom_from='',custom_from_diy='',is_renew='0')
    assert publish([source],[refund],tmp_path)['added']==1
    file=tmp_path/'data/mysql-buss-reference.csv'
    def read():
        with file.open(encoding='utf-8-sig',newline='') as stream:
            return list(csv.DictReader(stream))
    first=read()
    assert len(first)==2 and first[1]['季度']=='2026Q3' and first[1]['_refund_line']=='1'
    assert first[0]['订单金额']=='2000' and not first[0]['_refund_line']
    publish([{**source,'id':88}],[refund],tmp_path)
    assert read()==first
    matching = {**source,'order_id':'old','amount':'10000','sales_share_amt':'10000',
                'pay_time':refund['pay_time'],'bill_type':'直接收入'}
    assert publish([matching],[refund],tmp_path)['added']==0
    assert read()[0]['直接/间接收入']=='直接收入' and read()[0]['_refund_line']=='1'
    before=file.read_bytes()
    with pytest.raises(ValueError):
        publish([source],[],tmp_path)
    assert file.read_bytes()==before


def test_charge_system_fallback():
    from backend.reference_data import payment_company
    row = {'_source_id':'1','付款户名':' ', '业务id信息':'(团队ID:789)', '_charge_sys_id':'0'}
    assert payment_company(row) == '团队ID：789'
    row['业务id信息'] = '(收费系统ID:123)'
    assert payment_company(row) == '收费系统ID：123'
    row['_charge_sys_id'] = '456'
    assert payment_company(row) == '收费系统ID：456'
    row['付款户名'] = '测试公司'
    assert payment_company(row) == '测试公司'


def test_team_priority_and_multiple_ids():
    from backend.reference_data import payment_company, team_labels
    row = {'_source_id':'8', '业务id信息':'甲(团队ID:123)\n乙(团队ID:456)\n甲(团队ID:123)'}
    assert team_labels(row) == ['甲（团队ID：123）','乙（团队ID：456）']
    assert payment_company(row) == '甲（团队ID：123）、乙（团队ID：456）'
    row['_charge_sys_id'] = '78'
    assert payment_company(row) == '收费系统ID：78'
    row['付款户名'] = '甲公司'
    assert payment_company(row) == '甲公司'
    assert payment_company({'_team_id':'987','_team_name':'丙'}) == '丙（团队ID：987）'


def test_restore_missing_refund_from_unique_uid_in_cache_and_sync(tmp_path):
    import json
    from scripts.sync_commission import merge, recover_missing_rows
    source = dict.fromkeys(importer.FIELDS.values(), '')
    source.update(id=17, dt='2026-12-01', order_id='kept', pay_time='2026-10-01 00:00:00',
                  service_name='系统', amount='2000', sales_share_amt='2000', buss_name='甲')
    old = dict(id=1, dt='2026-12-02', trade_no='named', amount='100', buss_name='甲',
               pay_time='2026-08-11', update_time='2026-10-01', buss_uids='1',
               sub_order_info='{}', subs='[]', service_name='系统', pay_account_name='测试',
               op_name='', pay_type='', custom_from='', custom_from_diy='', is_renew='0')
    unnamed = dict(old, trade_no='missing', buss_uids='', buss_name='',
                   sub_order_info=json.dumps({'bussProportion':[{'bussUid':1,'proportion':'100'}]}),
                   subs=json.dumps([dict(name='系统', amountYuan='', amount=7200, orderType='1'),
                                    dict(name='维护', amountYuan='', amount=2800, orderType='0')]))
    archive = tmp_path / 'mysql-refunds.json'
    archive.write_text(json.dumps([old, unnamed]), encoding='utf8')
    old['subs'] = json.dumps([dict(name='系统', amountYuan='100', orderType='1')])
    initial = merge([source], [old], [])
    assert initial[1]['首购/续费'] == '首购'  # named refund uses is_renew
    inferred = recover_missing_rows(initial, archive)
    assert [(r['BD姓名'],r['付费项目'],r['订单金额'],r['首购/续费']) for r in inferred] == [
        ('甲', '系统', '72', '续费'), ('甲', '维护', '28', '首购')]
    updated = merge([source], [old, unnamed], initial)
    assert updated[-2:] == inferred
    assert not recover_missing_rows(updated, archive)
    conflict = dict(old, buss_name='乙', trade_no='ambiguous')
    assert len(merge([source], [old, conflict, unnamed], [])) == 3
    archive.write_text(json.dumps([old, dict(unnamed, dt='2026-12-03')]), encoding='utf8')
    assert not recover_missing_rows(initial, archive)
