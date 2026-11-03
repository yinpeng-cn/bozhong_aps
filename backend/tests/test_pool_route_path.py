"""Order-list route paths use real order steps and preserve route bindings.

All fixture writes use grade_db's empty private schema, never business rows.
"""
import json

from sqlalchemy import text

from app.api.orders import list_orders
from test_customer_grade_policy import grade_db


def product(db, key):
    db.execute(text("insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit) values(:id,:code,:name,'件')"),
               {'id': key, 'code': key+'-CODE', 'name': key+'产品'})


def route(db, key, product_id, steps=(), *, code=None, version='1', status='active', structure=None):
    db.execute(text("""insert into t_mst_route_process_route
        (c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data)
        values(:id,:code,:version,:product,:status,cast(:data as jsonb))"""),
        {'id': key, 'code': code or key, 'version': version, 'product': product_id,
         'status': status, 'data': json.dumps({'structure': structure or []})})
    for seq, label, *codes in steps:
        db.execute(text("""insert into t_mst_route_process
            (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no)
            values(:id,:route,:code,:name,:seq)"""),
            {'id': key+'-'+str(seq), 'route': key, 'code': codes[0] if codes else 'OP-'+str(seq), 'name': label, 'seq': seq})


def order(db, key, *, product_id='P', route_id=None, route_code=None, no=None, line=None):
    db.execute(text("""insert into t_ord_base_production_order
        (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,
         n_order_quantity,c_quantity_unit,c_route_id,c_route_code)
        values(:id,:no,:line,'C',:product,500,'件',:route,:code)"""),
        {'id': key, 'no': no or key, 'line': line, 'product': product_id, 'route': route_id, 'code': route_code})


def listing(db, **kwargs):
    return list_orders(page=kwargs.pop('page', 1), page_size=kwargs.pop('page_size', 100),
                       include_readiness=False, db=db, user={}, **kwargs)


def test_paths_preserve_explicit_versions_codes_product_aliases_and_missing_data(grade_db):
    db=grade_db
    for key in ['P', 'Q', 'JSON', 'EMPTY']:
        product(db,key)
    route(db,'OLD','P',[(2,'制袋','0082'),(1,'印刷','A1')],version='1',status='inactive')
    route(db,'NEW','P',[(1,'新版工序','NEW-CODE')],version='9')
    route(db,'CODE-OLD','Q',[(1,'旧编码工序')],code='Q-ROUTE',version='1')
    route(db,'CODE-NEW','Q',[(1,'新版编码工序')],code='Q-ROUTE',version='2')
    route(db,'JSON-R','JSON',structure=['印刷',{'processName':'烫金'},'印刷',{'processCode':'0082'}])
    route(db,'EMPTY-R','EMPTY')
    order(db,'explicit',route_id='OLD',route_code='NEW')
    order(db,'default')
    order(db,'alias',product_id='P-CODE')
    order(db,'by-code',product_id='Q',route_code='Q-ROUTE')
    order(db,'deleted',route_id='MISSING',route_code='NEW')
    order(db,'wrong-product',route_id='CODE-NEW')
    order(db,'missing-code',route_code='MISSING')
    order(db,'json',product_id='JSON',route_id='JSON-R')
    order(db,'empty',product_id='EMPTY',route_id='EMPTY-R')
    order(db,'unmatched',product_id='UNKNOWN')
    db.flush()
    result=listing(db)
    paths={row['c_order_id']:row['c_route_process_path'] for row in result['items']}
    assert paths=={
        'explicit':'印刷 → 制袋','default':'新版工序','alias':'新版工序',
        'by-code':'新版编码工序','deleted':None,'wrong-product':None,
        'missing-code':None,'json':'印刷 → 烫金 → 印刷 → 0082','empty':None,'unmatched':None,
    }
    assert result['total']==10
    assert {row['c_order_id']:row['c_route_process_code_path'] for row in result['items']}=={
        'explicit':'A1 → 0082','default':'NEW-CODE','alias':'NEW-CODE',
        'by-code':'OP-1','deleted':None,'wrong-product':None,'missing-code':None,
        'json':'未维护编号 → 未维护编号 → 未维护编号 → 0082','empty':None,'unmatched':None,
    }
    assert all('_route_structure' not in row for row in result['items'])


def test_order_processes_override_master_order_and_keep_repeated_and_unknown_steps(grade_db):
    db=grade_db
    product(db,'P')
    route(db,'R','P',[(1,'印刷'),(2,'包装'),(3,'<特殊工序 & "名称">')])
    order(db,'O',route_id='R')
    # Order sequence intentionally differs from master order and includes a
    # repeated operation. A dangling process must stay visible as a data gap.
    for seq,process in [(4,'DELETED'),(3,'R-2'),(1,'R-2'),(2,'R-3')]:
        db.execute(text("""insert into t_ord_route_order_process
            (c_order_process_id,c_order_id,c_route_id,c_process_id,n_sequence_no)
            values(:id,'O','R',:process,:seq)"""),
            {'id':'OP-'+str(seq),'process':process,'seq':seq})
    row=listing(db)['items'][0]
    assert row['c_route_process_path']=='包装 → <特殊工序 & "名称"> → 包装 → 未维护工序'
    assert row['c_route_process_code_path']=='OP-2 → OP-3 → OP-2 → 未维护编号'


def test_each_order_line_keeps_its_route_across_pages_without_read_side_writes(grade_db):
    db=grade_db
    product(db,'P')
    route(db,'R1','P',[(1,'印刷','A1'),(2,'制袋','0082')])
    route(db,'R2','P',[(1,'烫金','F'),(2,'包装','1003')])
    for line in ['1','2']:
        order(db,'LINE-'+line,route_id='R'+line,no='MO',line=line)
    db.commit()
    db.execute(text('set transaction read only'))
    first=listing(db,page=1,page_size=1)
    second=listing(db,page=2,page_size=1)
    rows=first['items']+second['items']
    assert first['total']==second['total']==2
    assert {row['c_order_display_no'] for row in rows}=={'MO-01','MO-02'}
    assert {row['c_order_id']:row['c_route_process_path'] for row in rows}=={
        'LINE-1':'印刷 → 制袋','LINE-2':'烫金 → 包装',
    }
    assert {row['c_order_id']:row['c_route_process_code_path'] for row in rows}=={
        'LINE-1':'A1 → 0082','LINE-2':'F → 1003',
    }


def test_blank_codes_and_legacy_ids_are_never_used_as_operation_codes(grade_db):
    db=grade_db
    product(db,'P')
    route(db,'R','P',[(1,'印刷','A1'),(2,'制袋','  '),(3,'制袋','0082'),(4,'复检','0082')])
    order(db,'normal',route_id='R')
    route(db,'LEGACY','P',structure=[{'processId':'INTERNAL-ID','processName':'制袋'},
                                   {'processCode':'0082','processName':'制袋'}])
    order(db,'legacy',route_id='LEGACY')
    rows={row['c_order_id']:row for row in listing(db)['items']}
    assert rows['normal']['c_route_process_code_path']=='A1 → 未维护编号 → 0082 → 0082'
    assert rows['legacy']['c_route_process_code_path']=='未维护编号 → 0082'
