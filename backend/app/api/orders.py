from datetime import datetime, timezone
import json
import re
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.schemas.api import OrderCreate
from app.security import get_current_user, require_permission
from app.services.ids import new_id
from app.services.customer_grade import current_customer_grade

router = APIRouter(prefix='/aps/orders', tags=['orders'])

def _material_readiness_for_product(product_id: str, quantity: float, db: Session, route_code: str | None = None):
    product = db.execute(text('select j_bom_data from t_mst_product_product where c_product_id=:id or c_product_code=:id or c_product_name=:id limit 1'), {'id': product_id}).mappings().first()
    bom = (product or {}).get('j_bom_data') or {} if product else {}
    # 支持路线级 BOM：{routes:{路线编码:{items:[...]}}}；没有路线专属 BOM 时使用产品通用 BOM。
    route_bom = (bom.get('routes') or {}).get(route_code, {}) if isinstance(bom, dict) and route_code else {}
    bom_items = route_bom.get('items') if isinstance(route_bom, dict) and route_bom.get('items') else bom.get('items', []) if isinstance(bom, dict) else []
    items=[]
    for item in bom_items:
        code=item.get('materialId') or item.get('materialCode')
        process_name=item.get('processName') or item.get('process_name')
        process_code=item.get('processCode') or item.get('process_code')
        if not process_code and process_name:
            process_code=db.execute(text('select c_process_code from t_mst_route_process where c_process_name=:name order by n_sequence_no limit 1'), {'name':process_name}).scalar()
        inv=db.execute(text('select c_material_name,n_available_quantity,c_expected_arrival_date from t_mst_material_inventory where c_material_id=:id or c_material_code=:id limit 1'), {'id':code}).mappings().first()
        available=float(inv['n_available_quantity'] or 0) if inv else 0
        required=float(item.get('requiredQuantity') or item.get('required_qty') or 0)*float(quantity or 0)
        shortage=max(0, required-available)
        items.append({'processCode':process_code,'processName':process_name,'materialCode':code,'materialName':item.get('materialName') or (inv['c_material_name'] if inv else None),'requiredQuantity':required,'availableQuantity':available,'shortage':shortage,'arrivalDate':str(inv['c_expected_arrival_date']) if inv and inv['c_expected_arrival_date'] else None,'inventoryFound':bool(inv),'inventoryStatus':'FOUND' if inv else 'NOT_FOUND'})
    status='UNKNOWN' if not items or any(not x['inventoryFound'] for x in items) else ('READY' if all(x['shortage'] <= 0 for x in items) else 'SHORTAGE')
    arrivals=[x['arrivalDate'] for x in items if x['shortage'] > 0 and x['arrivalDate']]
    return {'status':status,'items':items,'arrivalDate':max(arrivals) if arrivals else None,'source':'BOM_INVENTORY','routeCode':route_code}

def _product_row(product_id: str, db: Session):
    return db.execute(text('''select c_product_id,c_product_code,c_product_name,c_material_code,c_specification
        from t_mst_product_product where c_product_id=:product or c_product_code=:product or c_product_name=:product limit 1'''), {'product':product_id}).mappings().first()

def _active_route(product_id: str, db: Session):
    product=_product_row(product_id, db)
    if not product: return None
    return db.execute(text('''select r.c_route_id,r.c_route_code,r.c_route_version,r.j_route_data
        from t_mst_route_process_route r where r.c_route_status='active'
          and (r.c_product_id=:id or r.c_product_id=:code)
        order by r.c_route_version desc limit 1'''), {'id':product['c_product_id'],'code':product['c_product_code']}).mappings().first()

def _active_route_code(product_id: str, db: Session) -> str | None:
    route=_active_route(product_id, db)
    return route['c_route_code'] if route else None

@router.get('/material-readiness/preview')
def material_readiness_preview(product_id: str, quantity: float = Query(..., gt=0), route_code: str | None = None, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """实时预览评估单前三步输入对应的物料齐套和预计到料结果。"""
    return _material_readiness_for_product(product_id, quantity, db, route_code)

@router.get('/{order_id}/material-readiness')
def material_readiness(order_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    order = db.execute(text('select c_order_id,c_product_id,c_route_code,n_order_quantity,c_material_ready_status,d_expected_arrival_time from t_ord_base_production_order where c_order_id=:id or c_order_no=:id limit 1'), {'id': order_id}).mappings().first()
    if not order: raise HTTPException(404, detail={'code':'ORDER_NOT_FOUND','message':'订单不存在'})
    route_code=order.get('c_route_code') or _active_route_code(order['c_product_id'],db)
    readiness=_material_readiness_for_product(order['c_product_id'],float(order['n_order_quantity'] or 0),db,route_code)
    # Viewing BOM shortages must not silently revoke an explicit release.
    items=readiness['items']; current=order['c_material_ready_status']
    status=current if current in ('READY','齐套','已齐套') else readiness['status'] if items else current
    if status != order['c_material_ready_status']:
        db.execute(text('update t_ord_base_production_order set c_material_ready_status=:status,d_update_time=now() where c_order_id=:id'), {'status':status,'id':order['c_order_id']}); db.commit()
    return {'orderId':order['c_order_id'],'status':status,'items':items,'arrivalDate':readiness.get('arrivalDate'),'expectedArrivalTime':order.get('d_expected_arrival_time'),'routeCode':route_code,'source':'BOM_INVENTORY'}

@router.get('')
def list_orders(search: str | None = None, grade: str | None = None, material_status: str | None = None, lock_status: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), include_readiness: bool = Query(True, description='是否实时重算 BOM/库存齐套状态；路线关联只读场景可关闭'), db: Session = Depends(get_db), user=Depends(get_current_user)):
    # source_excluded rows represent K3 orders outside the import criteria.
    # They remain for traceability but never return to the active pool.
    where, params = ["o.c_order_status <> 'source_excluded'", 'o.n_order_quantity >= 500'], {}
    if search:
        # Search both source identifiers and the synchronized display names so
        # users can find a Chinese customer/product without knowing its K3 code.
        where.append('(o.c_order_no ilike :search or o.c_order_id ilike :search or o.c_customer_id ilike :search or o.c_product_id ilike :search or cu.c_customer_name ilike :search or p.c_product_name ilike :search or o.c_sales_order_no ilike :search)'); params['search'] = f'%{search}%'
    if grade: where.append("coalesce(cu.c_customer_grade,o.c_customer_grade_snapshot,'C')=:grade"); params['grade'] = grade
    if lock_status == 'locked': where.append('o.b_locked=true')
    if lock_status == 'unlocked': where.append('o.b_locked=false')
    clause=' and '.join(where)
    # Group the entire result before pagination, so packaging cannot appear
    # on earlier pages while semi-finished orders are still on later pages.
    # Prefer source type codes; names support older payloads without codes.
    bill_type_rank="""case coalesce(nullif(trim(o.c_erp_bill_type_code),''),
        case trim(o.c_erp_bill_type_name)
          when '直接入库-半成品普通生产' then 'SCDD03_SYS'
          when '直接入库-包装普通生产' then 'SCDD031_SYS' end)
        when 'SCDD03_SYS' then 0 when 'SCDD031_SYS' then 1 else 2 end"""
    # 普通翻页只重算当前页；按齐套状态筛选时仍需先计算全部候选订单，
    # 再筛选、计数和分页，保持与物料详情相同的实时判定口径。
    rows=db.execute(text(f'''select o.c_order_id,o.c_order_no,o.c_order_line_no,o.c_customer_id,coalesce(cu.c_customer_name,o.c_customer_id) as c_customer_name,o.c_product_id,coalesce(p.c_product_name,o.c_product_id) as c_product_name,coalesce(p.c_product_category,'未分类') as c_product_category,
        o.n_order_quantity,o.c_quantity_unit,o.d_customer_due_time,o.c_order_status,coalesce(cu.c_customer_grade,o.c_customer_grade_snapshot,'C') as c_customer_grade_snapshot,
        o.c_material_ready_status,o.d_expected_arrival_time,o.b_locked,o.n_expected_version,coalesce(o.n_plan_sequence,row_number() over (order by {bill_type_rank},o.n_plan_sequence nulls last,case coalesce(cu.c_customer_grade,o.c_customer_grade_snapshot,'C') when 'S' then 1 when 'A' then 2 when 'B' then 3 when 'C' then 4 else 5 end,o.d_customer_due_time nulls last,o.c_order_no,o.c_order_id)) as n_plan_sequence,o.b_urgent,
        o.c_sales_order_no,o.c_order_remark,o.c_order_type,o.d_erp_plan_start_time,o.d_erp_plan_finish_time,o.c_erp_bill_type_code,o.c_erp_bill_type_name,
        coalesce(o.c_route_id,r.c_route_id) as c_route_id,coalesce(o.c_route_code,r.c_route_code) as c_route_code,
        case when order_path.step_count>0 then order_path.path else master_path.path end as c_route_process_path,
        case when order_path.step_count>0 then order_path.code_path else master_path.code_path end as c_route_process_code_path,
        case when order_path.step_count>0 or master_path.step_count>0 then null else r.j_route_data->'structure' end as _route_structure,
        coalesce(o.c_specification,p.c_specification) as c_specification,
        coalesce(o.c_material_code,p.c_material_code) as c_material_code
        from t_ord_base_production_order o
        left join t_mst_customer_customer cu on cu.c_customer_id=o.c_customer_id or cu.c_customer_code=o.c_customer_id
        left join t_mst_product_product p on p.c_product_id=o.c_product_id or p.c_product_code=o.c_product_id
        left join lateral (
            select route.c_route_id,route.c_route_code,route.j_route_data from t_mst_route_process_route route
            where (route.c_product_id is null or route.c_product_id in (o.c_product_id,p.c_product_id,p.c_product_code))
              and case
                when nullif(o.c_route_id,'') is not null then route.c_route_id=o.c_route_id
                when nullif(o.c_route_code,'') is not null then route.c_route_code=o.c_route_code
                else route.c_route_status='active' and route.c_product_id in (o.c_product_id,p.c_product_id,p.c_product_code)
              end
            order by route.c_route_version desc,route.c_route_id limit 1
        ) r on true
        left join lateral (
            select count(*) as step_count,
                string_agg(coalesce(nullif(trim(process.c_process_name),''),nullif(trim(process.c_process_code),''),'未维护工序'), ' → ' order by op.n_sequence_no,op.c_order_process_id) as path,
                string_agg(coalesce(nullif(trim(process.c_process_code),''),'未维护编号'), ' → ' order by op.n_sequence_no,op.c_order_process_id) as code_path
            from t_ord_route_order_process op left join t_mst_route_process process on process.c_process_id=op.c_process_id
            where op.c_order_id=o.c_order_id
        ) order_path on true
        left join lateral (
            select count(*) as step_count,
                string_agg(coalesce(nullif(trim(process.c_process_name),''),nullif(trim(process.c_process_code),''),'未维护工序'), ' → ' order by process.n_sequence_no,process.c_process_id) as path,
                string_agg(coalesce(nullif(trim(process.c_process_code),''),'未维护编号'), ' → ' order by process.n_sequence_no,process.c_process_id) as code_path
            from t_mst_route_process process where process.c_route_id=r.c_route_id
        ) master_path on true
        where {clause} order by {bill_type_rank},coalesce(o.n_plan_sequence,999999),case coalesce(cu.c_customer_grade,o.c_customer_grade_snapshot,'C') when 'S' then 1 when 'A' then 2 when 'B' then 3 when 'C' then 4 else 5 end,o.d_customer_due_time nulls last,o.c_order_no,o.c_order_id'''),params).mappings().all()
    from collections import Counter, defaultdict
    # Derive line suffixes from the complete order table, not the current
    # filtered page. Otherwise the same order displays with `-01` in 全部 and
    # loses its suffix in 已锁 when only one of its lines is returned.
    global_line_rows=db.execute(text("select c_order_id,c_order_no,c_order_line_no from t_ord_base_production_order where c_order_status <> 'source_excluded' and n_order_quantity >= 500 order by c_order_no,c_order_id")).mappings().all()
    global_counts=Counter(str(row.get('c_order_no') or row.get('c_order_id') or '') for row in global_line_rows)
    global_line_map={}
    global_seen=defaultdict(int)
    for global_row in global_line_rows:
        base=str(global_row.get('c_order_no') or global_row.get('c_order_id') or '')
        global_seen[base]+=1
        global_line_map[str(global_row.get('c_order_id') or '')]=(global_counts[base],str(global_row.get('c_order_line_no') or global_seen[base]).zfill(2))
    sequence_counts=Counter(str(row.get('n_plan_sequence')) for row in rows if row.get('n_plan_sequence') is not None)
    line_counters=defaultdict(int)
    items=[]; status_updates=[]
    start=(page-1)*page_size
    for row_index, row in enumerate(rows, start=1):
        item=dict(row); base_order_no=str(item.get('c_order_no') or item.get('c_order_id') or '')
        structure=item.pop('_route_structure', None)
        if not item.get('c_route_process_path') and isinstance(structure,list):
            # Legacy routes can contain an ordered source structure before
            # normalized process rows have been maintained. Never invent steps.
            item['c_route_process_path']=' → '.join(
                str(step.get('processName') or step.get('processCode') or step.get('processId') or '未维护工序') if isinstance(step,dict) else str(step)
                for step in structure if step
            ) or None
        if not item.get('c_route_process_code_path') and isinstance(structure,list):
            # Display process codes (e.g. 0082), never internal process IDs or
            # names as substitute codes. Keep missing positions and repeats.
            item['c_route_process_code_path']=' → '.join(
                (str(step.get('processCode') or '').strip() or '未维护编号') if isinstance(step,dict) else '未维护编号'
                for step in structure if step
            ) or None
        # Material names may be Latin model names (e.g. TXKRM0687S-32).
        # Preserve them independently of the material number and specification.
        customer_name=str(item.get('c_customer_name') or '').strip()
        product_name=str(item.get('c_product_name') or '').strip()
        customer_code=str(item.get('c_customer_id') or '').strip()
        product_code=str(item.get('c_product_id') or '').strip()
        item['c_customer_display_name']=customer_name if any('\u4e00' <= ch <= '\u9fff' for ch in customer_name) else None
        item['c_product_display_name']=product_name if product_name != product_code else None
        item['c_customer_name_source']=customer_name or customer_code
        item['c_product_name_source']=product_name or product_code
        global_count,global_line=global_line_map.get(str(item.get('c_order_id') or ''),(1,str(item.get('c_order_line_no') or 1).zfill(2)))
        if global_count > 1:
            line_no=global_line
            item['c_order_line_no']=line_no
            item['c_order_display_no']=f'{base_order_no}-{line_no}'
        else:
            item['c_order_display_no']=base_order_no
        # 同步数据没有可靠的唯一计划序号时，用当前数据库排序生成显示序号；
        # 这是数据库结果的行号，不是前端静态演示数据。
        if item.get('n_plan_sequence') is None or sequence_counts[str(item.get('n_plan_sequence'))] > 1:
            item['n_plan_sequence']=row_index
        current=str(item.get('c_material_ready_status') or 'UNKNOWN').upper()
        needs_readiness=current in ('UNKNOWN','UNVERIFIED','SHORTAGE')
        on_page=start <= row_index-1 < start+page_size
        if include_readiness and needs_readiness and (material_status or on_page):
            route_code=_active_route_code(item.get('c_product_id'),db)
            readiness=_material_readiness_for_product(item.get('c_product_id'),float(item.get('n_order_quantity') or 0),db,route_code)
            # UNKNOWN/SHORTAGE 是可由 BOM/库存重新确认的状态；READY 可能是人工强制齐套，
            # 不能因为一次实时预览缺料就静默撤销人工放行。
            if readiness['items'] and (current in ('UNKNOWN','UNVERIFIED') or (current=='SHORTAGE' and readiness['status']=='READY')):
                item['c_material_ready_status']=readiness['status']
                if item['c_material_ready_status'] != current:
                    status_updates.append((item['c_order_id'],readiness['status']))
        if material_status and item['c_material_ready_status'] != material_status:
            continue
        items.append(item)
    if status_updates:
        for order_id,status in status_updates:
            db.execute(text('update t_ord_base_production_order set c_material_ready_status=:status,d_update_time=now() where c_order_id=:id'), {'status':status,'id':order_id})
        db.commit()
    total=len(items)
    # The sidebar badge represents actionable, unlocked orders rather than the
    # whole database total. Keep these aggregates independent of pagination so
    # loading the first 20 rows cannot make the badge misleading.
    badge_counts=db.execute(text("select count(*) as total, count(*) filter (where b_locked=false) as unlocked, count(*) filter (where b_locked=true) as locked from t_ord_base_production_order where c_order_status <> 'source_excluded' and n_order_quantity >= 500")).mappings().one()
    for item in items:
        sales_no=str(item.get('c_sales_order_no') or '').strip()
        production_no=str(item.get('c_order_no') or '').strip()
        same=bool(sales_no and production_no and sales_no == production_no)
        item['c_sales_order_same_as_production']=same
        item['c_sales_order_source']=sales_no
        item['c_sales_order_display_no']='无独立销售订单号' if same else (sales_no or None)
    return {'items':items[start:start+page_size],'page':page,'pageSize':page_size,'total':total,
            'overallTotal':int(badge_counts['total'] or 0),
            'unlockedTotal':int(badge_counts['unlocked'] or 0),'lockedTotal':int(badge_counts['locked'] or 0)}

@router.post('')
def create_order(body: OrderCreate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    oid=new_id('ord')
    material_status = 'UNKNOWN'
    product=_product_row(body.product_id,db)
    if not product:
        raise HTTPException(422, detail={'code':'PRODUCT_NOT_FOUND','message':f'产品不存在：{body.product_id}'})
    route=_active_route(product['c_product_id'],db)
    if not route:
        raise HTTPException(422, detail={'code':'PRODUCT_ROUTE_NOT_FOUND','message':'该产品未维护启用中的固定工艺路线，不能创建订单'})
    route_code=route['c_route_code']
    # Manual entry must use three numeric dimensions. Legacy synchronized
    # products may still carry a free-text placeholder; keep that master data
    # as empty until the implementation team maintains dimensions.
    specification=_normalize_specification(body.specification) if body.specification else None
    if specification is None and product.get('c_specification'):
        try: specification=_normalize_specification(product['c_specification'])
        except HTTPException: specification=None
    readiness=_material_readiness_for_product(body.product_id,float(body.order_quantity or 0),db,route_code)
    items=readiness['items']
    # 新建订单的齐套状态只能由路线级 BOM 与当前库存计算得出；
    # 前端传入的 READY/SHORTAGE 不允许覆盖数据库事实，避免数量变化后仍显示齐套。
    if items:
        material_status = readiness['status']
    try:
        db.execute(text('''insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,
             d_customer_due_time,c_material_ready_status,d_expected_arrival_time,c_customer_grade_snapshot,c_route_id,c_route_code,
             c_specification,c_material_code,j_route_snapshot,c_sales_order_no,c_order_remark,c_order_type)
            values (:id,:no,:line,:customer,:product,:qty,:unit,:due,:material,:expected_arrival,:grade,:route_id,:route_code,
                    :spec,:material_code,cast(:route_snapshot as jsonb),:sales_order_no,:remark,:order_type)'''), {
            'id':oid,'no':body.order_no,'line':body.order_line_no,'customer':body.customer_id,
            'product':product['c_product_id'],'qty':body.order_quantity,'unit':body.quantity_unit,
            'grade':current_customer_grade(db,body.customer_id),'due':body.customer_due_time,'material':material_status,'expected_arrival':body.expected_arrival_time,'route_id':route['c_route_id'],
            'route_code':route['c_route_code'],'spec':specification,
            'material_code':body.material_code or product['c_material_code'],
            'route_snapshot':json.dumps(dict(route),ensure_ascii=False,default=str),'sales_order_no':body.sales_order_no or body.order_no,'remark':body.remark,'order_type':body.order_type or '普通订单'})
        db.commit()
    except Exception as exc:
        db.rollback(); raise HTTPException(status_code=409, detail={'code':'ORDER_DUPLICATE_OR_INVALID','message':str(exc)}) from exc
    return {'orderId':oid,'status':'pending_schedule','materialReadyStatus':material_status,
            'productId':product['c_product_id'],'routeId':route['c_route_id'],'routeCode':route['c_route_code'],
            'specification':specification,'materialCode':body.material_code or product['c_material_code']}

@router.post('/{order_id}/lock')
def lock_order(order_id: str, locked: bool = True, db: Session = Depends(get_db), user=Depends(require_permission('ORDER_LOCK'))):
    before=db.execute(text('select c_order_id,b_locked,c_order_status from t_ord_base_production_order where c_order_id=:id or c_order_no=:id limit 1'), {'id':order_id}).mappings().first()
    if not before: raise HTTPException(404, detail={'code':'ORDER_NOT_FOUND','message':'订单不存在'})
    if before['c_order_status'] in ('scheduled','dispatched') and not locked:
        raise HTTPException(409, detail={'code':'ORDER_STATE_LOCKED','message':'已排产或已下发订单不能直接解锁'})
    result=db.execute(text('update t_ord_base_production_order set b_locked=:locked,c_order_status=case when :locked then \'locked\' else \'pending_schedule\' end,n_expected_version=n_expected_version+1,d_update_time=now() where c_order_id=:id or c_order_no=:id'), {'locked':locked,'id':order_id})
    if result.rowcount != 1: raise HTTPException(404, detail={'code':'ORDER_NOT_FOUND','message':'订单不存在'})
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values (:log,:user,:action,'production_order',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'action':'ORDER_LOCK' if locked else 'ORDER_UNLOCK','id':order_id,'before':json.dumps(dict(before),default=str),'after':json.dumps({'b_locked':locked,'c_order_status':'locked' if locked else 'pending_schedule'})})
    db.commit(); return {'orderId':order_id,'locked':locked}

@router.post('/{order_id}/material-exception')
def material_exception(order_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('ORDER_LOCK'))):
    enabled=bool(payload.get('enabled',True)); reason=str(payload.get('reason') or '').strip()
    lock_after_exception=bool(payload.get('lockAfterException', False)) and enabled
    if enabled and not reason: raise HTTPException(422,detail={'code':'MATERIAL_EXCEPTION_REASON_REQUIRED','message':'缺料例外放行必须填写原因'})
    arrival=None
    if enabled:
        raw=payload.get('expectedArrivalTime')
        if not raw:
            raise HTTPException(422,detail={'code':'MATERIAL_EXPECTED_ARRIVAL_REQUIRED','message':'强制齐套必须填写预计到料时间'})
        try:
            arrival=raw if isinstance(raw,datetime) else datetime.fromisoformat(str(raw).replace('Z','+00:00'))
            if arrival.tzinfo is None or arrival.utcoffset() is None: raise ValueError('timezone required')
        except (ValueError,TypeError) as exc:
            raise HTTPException(422,detail={'code':'MATERIAL_EXPECTED_ARRIVAL_INVALID','message':'预计到料时间必须是带时区的有效日期和时间'}) from exc
    row=db.execute(text('select c_order_id,c_material_ready_status,d_expected_arrival_time from t_ord_base_production_order where c_order_id=:id or c_order_no=:id limit 1'),{'id':order_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'ORDER_NOT_FOUND','message':'订单不存在'})
    before=dict(row)
    status='READY' if enabled else 'SHORTAGE'
    db.execute(text("""update t_ord_base_production_order
        set c_material_ready_status=:status,
            d_expected_arrival_time=:arrival,
            b_locked=case when :lock_after then true else b_locked end,
            c_order_status=case when :lock_after then 'locked' else c_order_status end,
            n_expected_version=n_expected_version+1,d_update_time=now()
        where c_order_id=:id"""),{'id':row['c_order_id'],'status':status,'arrival':arrival,'lock_after':lock_after_exception})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'MATERIAL_EXCEPTION','production_order',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"),{'log':new_id('audit'),'user':user['sub'],'id':row['c_order_id'],'before':json.dumps(before,default=str),'after':json.dumps({'enabled':enabled,'reason':reason,'materialReadyStatus':status,'expectedArrivalTime':arrival.isoformat() if arrival else None,'locked':lock_after_exception},ensure_ascii=False)})
    db.commit(); return {'orderId':row['c_order_id'],'enabled':enabled,'materialReadyStatus':status,'expectedArrivalTime':arrival,'reason':reason}

@router.post('/pool-edit')
def edit_pool(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('ORDER_LOCK'))):
    items=payload.get('items') or []
    if not items: raise HTTPException(422, detail={'code':'POOL_ITEMS_REQUIRED','message':'至少提供一条计划池维护记录'})
    changed=0
    for index,item in enumerate(items,1):
        order_id=item.get('orderId')
        if not order_id: continue
        expected=item.get('expectedVersion')
        if expected is None:
            raise HTTPException(422, detail={'code':'EXPECTED_VERSION_REQUIRED','message':f'订单 {order_id} 缺少 expectedVersion，请刷新计划池后重试'})
        try:
            expected=int(expected)
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, detail={'code':'EXPECTED_VERSION_INVALID','message':f'订单 {order_id} 的 expectedVersion 必须是整数'}) from exc
        result=db.execute(text('update t_ord_base_production_order set n_plan_sequence=:sequence,b_urgent=:urgent,n_expected_version=n_expected_version+1,d_update_time=now() where (c_order_id=:id or c_order_no=:id) and b_locked=false and n_expected_version=:expected'), {'id':order_id,'sequence':item.get('sequence',index),'urgent':bool(item.get('urgent',False)),'expected':expected})
        if result.rowcount == 0: raise HTTPException(409, detail={'code':'ORDER_VERSION_CONFLICT','message':f'订单 {order_id} 已被其他用户更新'})
        changed += result.rowcount
        if result.rowcount:
            db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values (:log,:user,'POOL_EDIT','production_order',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':order_id,'after':json.dumps({'sequence':item.get('sequence',index),'urgent':bool(item.get('urgent',False))})})
    db.commit(); return {'updated':changed,'total':len(items),'status':'saved'}

def _normalize_specification(value: str | None) -> str | None:
    if value in (None, ''): return None
    try:
        numbers = [float(item) for item in re.split(r'[x×*\s,，]+', re.sub(r'毫米|mm', '', str(value), flags=re.I).strip()) if item]
    except ValueError as exc:
        raise HTTPException(422, detail={'code':'SPECIFICATION_INVALID','message':'规格尺寸必须填写长、宽、高三个正数'}) from exc
    if len(numbers) != 3 or any(number <= 0 for number in numbers):
        raise HTTPException(422, detail={'code':'SPECIFICATION_INVALID','message':'规格尺寸必须填写长、宽、高三个正数'})
    return ' × '.join(f'{number:g}' for number in numbers)
