from collections import Counter
from datetime import datetime, timezone
import json
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.services.order_window import order_window_sql
from app.services.order_route import order_route_locked_sql, select_order_variant
from app.services.operation_quantity import operation_plan_quantity
from app.services.order_schedule_state import PREVIEWED_ORDER_SQL
from app.services.adoption_baseline import lock_plan_writer
from app.schemas.api import OrderCreate
from app.security import get_current_user, require_permission, require_any_permission, get_scope_types, apply_customer_scope, scope_allows, has_permission
from app.services.ids import new_id
from app.services.material_status import material_allows_schedule, purchase_material_gate_sql, purchase_readiness
from app.services.customer_grade import current_customer_grade, save_customer_grade
from app.services.product_dimensions import parse_product_dimensions

router = APIRouter(prefix='/aps/orders', tags=['orders'])

_PENDING_LOCKED_ORDER = """o.b_locked and o.c_order_status not in
    ('scheduled','dispatched','partially_dispatched','running','completed','cancelled','source_excluded')"""
_MATERIAL_READY_VALUES = ('READY', '100%', '齐套', '已齐套')
_READY_MATERIAL = f"upper(trim(coalesce(material_gate.c_material_ready_status,''))) in {_MATERIAL_READY_VALUES}"
_EXECUTION_ORDER_STATUSES = ('scheduled', 'dispatched', 'partially_dispatched', 'running', 'completed', 'cancelled')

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
        from t_mst_route_process_route r left join t_mst_product_schedule_route m
        on m.c_route_id=r.c_route_id and m.c_product_id in (:id,:code)
        where r.c_route_status='active' and (r.c_product_id in (:id,:code) or m.c_product_id is not null)
        order by (m.c_product_id is not null) desc,r.c_route_version desc limit 1'''), {'id':product['c_product_id'],'code':product['c_product_code']}).mappings().first()

def _active_route_code(product_id: str, db: Session) -> str | None:
    route=_active_route(product_id, db)
    return route['c_route_code'] if route else None


def _order_scope_allowed(db: Session, user_id: str, order: dict, *, permission_code: str = 'ORDER_POOL_VIEW',
                         action: str = 'read') -> bool:
    """Resolve the caller's ACL against one production order.

    Order detail and material-readiness endpoints must perform the same scope
    check as the list endpoint.  Looking up an order by an opaque id is not an
    authorization boundary: self-scoped users need an explicit owner mapping,
    while customer-scoped users need a matching customer binding.
    """
    if scope_allows(db, user_id, permission_code, action=action, scope_type='business'):
        return True
    if scope_allows(db, user_id, permission_code, action=action, scope_type='customer',
                    scope_value=str(order.get('c_customer_id') or '')):
        return True
    owner = db.execute(text("""select 1 from t_ord_order_business_owner
        where c_order_id=:order_id and c_user_id=:user_id and coalesce(b_enabled,true)=true
        limit 1"""), {'order_id': order.get('c_order_id'), 'user_id': user_id}).scalar()
    return bool(owner) and scope_allows(db, user_id, permission_code, action=action,
                                        scope_type='self', owner_id=user_id)


def _require_order_scope(db: Session, user_id: str, order: dict, *, permission_code: str = 'ORDER_POOL_VIEW',
                         action: str = 'read') -> None:
    if not _order_scope_allowed(db, user_id, order, permission_code=permission_code, action=action):
        raise HTTPException(status_code=403, detail={'code': 'DATA_SCOPE_DENIED', 'message': '当前用户无权访问该订单'})


def _require_order_lock_scope(db: Session, user_id: str, order: dict) -> None:
    _require_order_scope(db, user_id, order)
    _require_order_scope(db, user_id, order, permission_code='ORDER_LOCK', action='write')


@router.get('/material-readiness/preview', dependencies=[Depends(lock_plan_writer)])
def material_readiness_preview(product_id: str, quantity: float = Query(..., gt=0), route_code: str | None = None,
                               order_id: str | None = Query(None), db: Session = Depends(get_db),
                               user=Depends(require_any_permission('ORDER_POOL_VIEW', 'EVALUATION_USE', action='read'))):
    """实时预览评估单前三步输入对应的物料齐套和预计到料结果。"""
    if order_id:
        order = db.execute(text('''select c_order_id,c_product_id,c_customer_id,n_order_quantity,j_purchase_materials
            from t_ord_base_production_order where c_order_id=:id or c_order_no=:id limit 1'''), {'id': order_id}).mappings().first()
        if not order:
            raise HTTPException(404, detail={'code': 'ORDER_NOT_FOUND', 'message': '订单不存在'})
        _require_order_scope(db, user['sub'], dict(order))
        # A caller cannot use an authorized order as a wrapper for another
        # product's BOM preview.
        product = _product_row(product_id, db)
        if not product or str(order.get('c_product_id')) not in {
            str(product.get('c_product_id')), str(product.get('c_product_code')), str(product_id)
        }:
            raise HTTPException(403, detail={'code': 'DATA_SCOPE_DENIED', 'message': '产品与订单不匹配'})
        if order['j_purchase_materials'] is not None:
            return purchase_readiness(order['j_purchase_materials'],
                                      quantity_ratio=quantity / float(order['n_order_quantity']))
    elif not (scope_allows(db, user['sub'], 'ORDER_POOL_VIEW', action='read', scope_type='business')
              or has_permission(db, user['sub'], 'EVALUATION_USE', action='read')):
        # A product-only preview has no order/customer owner context.  Deny it
        # for self/customer scoped users instead of exposing arbitrary BOM and
        # inventory information.
        raise HTTPException(status_code=403, detail={'code': 'DATA_SCOPE_CONTEXT_REQUIRED', 'message': '请提供订单范围后预览物料齐套'})
    return _material_readiness_for_product(product_id, quantity, db, route_code)

@router.get('/{order_id}/source-status')
def order_source_status(order_id: str, db: Session=Depends(get_db),
                        user=Depends(require_permission('ORDER_POOL_VIEW',action='read'))):
    order=db.execute(text("""select c_order_id,c_customer_id,c_order_no,
            j_route_snapshot->>'erpBusinessStatus' as status,d_source_update_time
        from t_ord_base_production_order where c_order_id=:id"""),{'id':order_id}).mappings().first()
    if not order or not _order_scope_allowed(db,user['sub'],order):
        raise HTTPException(404, detail={'code':'ORDER_NOT_FOUND','message':'无法查看此订单'})
    return {'orderId':order_id,'orderNo':order['c_order_no'],'status':order['status'],
            'sourceUpdatedAt':order['d_source_update_time']}


@router.get('/{order_id}/material-readiness', dependencies=[Depends(lock_plan_writer)])
def material_readiness(order_id: str, db: Session = Depends(get_db), user=Depends(require_permission('ORDER_POOL_VIEW', action='read'))):
    order = db.execute(text('select c_order_id,c_product_id,c_customer_id,c_route_code,n_order_quantity,c_material_ready_status,d_expected_arrival_time,j_purchase_materials,b_material_exception_active,c_erp_source_entry from t_ord_base_production_order where c_order_id=:id or c_order_no=:id limit 1'), {'id': order_id}).mappings().first()
    if not order: raise HTTPException(404, detail={'code':'ORDER_NOT_FOUND','message':'订单不存在'})
    _require_order_scope(db, user['sub'], dict(order))
    if order['j_purchase_materials'] is not None:
        facts = purchase_readiness(order['j_purchase_materials'])
        manual = order['b_material_exception_active']
        projected = facts['expectedArrivalTime']
        arrival = order['d_expected_arrival_time'] if manual else datetime.fromisoformat(projected) if projected else None
        return {**facts, 'orderId':order['c_order_id'], 'routeCode':order['c_route_code'],
                'systemStatus':facts['status'],
                'status':order['c_material_ready_status'] if manual else facts['status'],
                'identityUnresolved':not order['c_erp_source_entry'] and not facts['items'],
                'manualRelease':manual, 'expectedArrivalTime':arrival}
    route_code=order.get('c_route_code') or _active_route_code(order['c_product_id'],db)
    readiness=_material_readiness_for_product(order['c_product_id'],float(order['n_order_quantity'] or 0),db,route_code)
    # Viewing BOM shortages must not silently revoke an explicit release.
    items=readiness['items']; current=order['c_material_ready_status']
    status=current if current in ('READY','齐套','已齐套') else readiness['status'] if items else current
    if status != order['c_material_ready_status']:
        db.execute(text("""update t_ord_base_production_order set c_material_ready_status=:status,d_update_time=now()
            where c_order_id=:id and j_purchase_materials is null and c_material_ready_status is not distinct from :previous"""),
            {'status':status,'id':order['c_order_id'],'previous':current})
        db.commit()
    return {'orderId':order['c_order_id'],'status':status,'items':items,'arrivalDate':readiness.get('arrivalDate'),'expectedArrivalTime':order.get('d_expected_arrival_time'),'routeCode':route_code,'source':'BOM_INVENTORY'}

@router.get('')
def list_orders(search: str | None = None, grade: str | None = None, material_status: str | None = None,
                material_group: Literal['ready', 'expected', 'shortage'] | None = None,
                lock_status: str | None = None, stage_status: str | None = Query(None, alias='stage_status'),
                page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                order_ids: list[str] | None = Query(None),
                sort: Literal['urgent_due_desc'] | None = None,
                search_mode: Literal['contains', 'order_no_first', 'order_no'] = 'contains',
                include_readiness: bool = Query(True, description='是否实时重算 BOM/库存齐套状态；路线关联只读场景可关闭'),
                db: Session = Depends(get_db), user=Depends(require_permission('ORDER_POOL_VIEW', action='read'))):
    if include_readiness:
        # Recalculating readiness can write order status. Browsing a stored
        # snapshot can continue while a schedule version is being adopted.
        lock_plan_writer(db)
    # source_excluded rows represent K3 orders outside the import criteria.
    # They remain for traceability but never return to the active pool.
    where, params = ["o.c_order_status <> 'source_excluded'", "o.b_source_excluded=false", 'o.n_order_quantity >= 500', order_window_sql('o')], {}
    # A sales user receives only orders explicitly mapped to that user.  The
    # business scope used by planning/production roles intentionally keeps the
    # complete business pool; an unmapped scope is fail-closed.
    scope_grants = get_scope_types(db, user['sub'], 'ORDER_POOL_VIEW', 'read')
    scope_types = {str(grant.get('c_scope_type') or 'all') for grant in scope_grants}
    scope_predicate = '1=1'
    if not (scope_types & {'all', 'business'}):
        scope_parts = []
        if 'self' in scope_types:
            scope_parts.append("exists (select 1 from t_ord_order_business_owner bo where bo.c_order_id=o.c_order_id and bo.c_user_id=:scope_user and bo.b_enabled=true)")
            params['scope_user'] = user['sub']
        if 'customer' in scope_types:
            customer_sql, customer_params = apply_customer_scope(db, user['sub'], 'ORDER_POOL_VIEW', action='read', column='o.c_customer_id')
            scope_parts.append(customer_sql)
            params.update(customer_params)
        if scope_parts:
            scope_predicate = '(' + ' or '.join(scope_parts) + ')'
            where.append(scope_predicate)
        else:
            scope_predicate = '1=0'
            where.append(scope_predicate)
    search = (search or '').strip()
    if search:
        exact_order_no = 'lower(o.c_order_no)=lower(:order_no)'
        # Resolve an exact number within the visible pool before applying tab
        # filters, so changing tabs cannot switch to a different document.
        if search_mode in ('order_no_first', 'order_no') and db.execute(text(f'''
            select exists(select 1 from t_ord_base_production_order o
                where {' and '.join(where)} and {exact_order_no})
        '''), {**params, 'order_no': search}).scalar():
            where.append(exact_order_no)
            params['order_no'] = search
        elif search_mode == 'order_no':
            where.append("o.c_order_no ilike :search escape '!'")
            literal = search.replace('!', '!!').replace('%', '!%').replace('_', '!_')
            params['search'] = f'%{literal}%'
        else:
            where.append('''(o.c_order_no ilike :search or o.c_order_id ilike :search
                or o.c_customer_id ilike :search or o.c_product_id ilike :search
                or cu.c_customer_name ilike :search or p.c_product_name ilike :search
                or o.c_sales_order_no ilike :search)''')
            params['search'] = f'%{search}%'
    if order_ids:
        where.append('o.c_order_id=any(:order_ids)')
        params['order_ids'] = list(dict.fromkeys(order_ids))
    if grade: where.append("coalesce(cu.c_customer_grade,o.c_customer_grade_snapshot,'C')=:grade"); params['grade'] = grade
    if material_group and not include_readiness:
        where.append({'ready':_READY_MATERIAL, 'expected':"material_gate.c_material_ready_status='EXPECTED'",
                      'shortage':f"not ({_READY_MATERIAL}) and material_gate.c_material_ready_status <> 'EXPECTED'"}[material_group])
    if lock_status == 'locked': where.append('o.b_locked=true')
    if lock_status == 'unlocked': where.append('o.b_locked=false')
    # When the 已锁 tab is open, its sub-tabs must be server-side
    # filters as well.  Filtering only the current page made a 31-order locked
    # pool display one row on page 1 (the page happened to contain one pending
    # order and nineteen already-scheduled orders).
    stage_status = str(stage_status or '').strip().lower() or None
    if stage_status:
        if stage_status not in {'locked', 'engine_pending', 'previewed', 'scheduled', 'dispatched'}:
            raise HTTPException(status_code=422, detail={'code': 'INVALID_STAGE_STATUS', 'message': '无效的计划状态筛选'})
        where.append('o.b_locked=true')
        if stage_status in {'locked', 'engine_pending'}:
            where.append(_PENDING_LOCKED_ORDER)
            if stage_status == 'engine_pending':
                where.append(f'not ({PREVIEWED_ORDER_SQL})')
        elif stage_status == 'previewed':
            where.append(PREVIEWED_ORDER_SQL)
        elif stage_status == 'scheduled':
            where.append("o.c_order_status='scheduled'")
        else:
            where.append("o.c_order_status in ('dispatched','partially_dispatched','running','completed')")
    clause=' and '.join(where)
    # The pool UI only needs one page.  The previous query materialized every
    # candidate order and its route/process paths before slicing in Python,
    # which made switching back to the 1,656-row unlocked tab feel blocked.
    # Material-status filtering still needs the complete candidate set because
    # readiness is calculated row by row; ordinary lock/stage tabs can page in
    # SQL and calculate route paths only for the visible rows.
    recalc_material_group = material_group if include_readiness else None
    sql_paged = material_status is None and recalc_material_group is None
    start = (page - 1) * page_size
    if sql_paged:
        params['_page_limit'] = page_size
        params['_page_offset'] = start
    pagination_sql = ' limit :_page_limit offset :_page_offset' if sql_paged else ''
    # Group the entire result before pagination, so packaging cannot appear
    # on earlier pages while semi-finished orders are still on later pages.
    # Prefer source type codes; names support older payloads without codes.
    bill_type_rank="""case coalesce(nullif(trim(o.c_erp_bill_type_code),''),
        case trim(o.c_erp_bill_type_name)
          when '直接入库-半成品普通生产' then 'SCDD03_SYS'
          when '直接入库-包装普通生产' then 'SCDD031_SYS' end)
        when 'SCDD03_SYS' then 0 when 'SCDD031_SYS' then 1 else 2 end"""
    order_sort = f"{bill_type_rank},coalesce(o.n_plan_sequence,999999),case coalesce(cu.c_customer_grade,o.c_customer_grade_snapshot,'C') when 'S' then 1 when 'A' then 2 when 'B' then 3 when 'C' then 4 else 5 end,o.d_customer_due_time nulls last,o.c_order_no,o.c_order_id"
    outer_bill_type_rank = bill_type_rank.replace('o.', 'po.')
    outer_order_sort = f"{outer_bill_type_rank},coalesce(po.n_plan_sequence,999999),case po.c_customer_grade_snapshot when 'S' then 1 when 'A' then 2 when 'B' then 3 when 'C' then 4 else 5 end,po.d_customer_due_time nulls last,po.c_order_no,po.c_order_id"
    if sort == 'urgent_due_desc':
        pool_sort = '{row}.b_urgent desc nulls last,{row}.d_customer_due_time desc nulls last,{row}.c_order_no,{row}.c_order_id'
        order_sort = pool_sort.format(row='o')
        outer_order_sort = pool_sort.format(row='po')
    # Expose IDs and legacy codes as equality join keys, counting a master
    # record only once when both keys are identical.
    master_joins = purchase_material_gate_sql() + '''
        left join (
            select c_customer_id as lookup_key,c_customer_id,c_customer_name,c_customer_grade
            from t_mst_customer_customer
            union all
            select c_customer_code,c_customer_id,c_customer_name,c_customer_grade
            from t_mst_customer_customer where c_customer_code<>c_customer_id
        ) cu on cu.lookup_key=o.c_customer_id
        left join (
            select c_product_id as lookup_key,c_product_code,c_product_name,c_product_category,c_specification,c_material_code
            from t_mst_product_product
            union all
            select c_product_code,c_product_code,c_product_name,c_product_category,c_specification,c_material_code
            from t_mst_product_product where c_product_code<>c_product_id
        ) p on p.lookup_key=o.c_product_id'''
    # 普通翻页只重算当前页；按齐套状态筛选时仍需先计算全部候选订单，
    # 再筛选、计数和分页，保持与物料详情相同的实时判定口径。
    rows=db.execute(text(f'''with page_orders as (
        select o.c_order_id,o.c_order_no,o.c_order_line_no,o.c_customer_id,
            coalesce(cu.c_customer_name,o.c_customer_id) as c_customer_name,
            coalesce(cu.c_customer_id,o.c_customer_id) as grade_customer_id,
            o.c_product_id,coalesce(p.c_product_name,o.c_product_id) as c_product_name,
            coalesce(p.c_product_category,'未分类') as c_product_category,
            p.c_product_code as _product_code,
            o.n_order_quantity,o.c_quantity_unit,o.d_customer_due_time,o.c_order_status,
            o.j_route_snapshot->'erpImposition' as _imposition,
            (o.b_locked and ({PREVIEWED_ORDER_SQL})) as b_has_candidate_preview,
            coalesce(cu.c_customer_grade,o.c_customer_grade_snapshot,'C') as c_customer_grade_snapshot,
            (o.j_purchase_materials is not null) as _purchase_synced,material_gate.c_material_ready_status,material_gate.d_expected_arrival_time,o.b_locked,o.n_expected_version,o.n_plan_sequence,o.b_urgent,
            o.c_sales_order_no,
            nullif(concat_ws('；',nullif(o.j_route_snapshot->>'erpBusinessStatus',''),
                             nullif(o.c_order_remark,'')),'') as c_order_remark,
            o.c_order_type,o.d_erp_plan_start_time,o.d_erp_plan_finish_time,
            o.c_erp_bill_type_code,o.c_erp_bill_type_name,o.c_route_id,o.c_route_code,
            o.c_specification,o.c_material_code,p.c_specification as _product_specification,
            p.c_material_code as _product_material_code
        from t_ord_base_production_order o
        {master_joins}
        where {clause}
        order by {order_sort}{pagination_sql}
    )
    select po.c_order_id,po.c_order_no,po.c_order_line_no,po.c_customer_id,po.c_customer_name,po.grade_customer_id,
        po.c_product_id,po.c_product_name,po.c_product_category,po.n_order_quantity,po.c_quantity_unit,
        po.d_customer_due_time,po.c_order_status,po.b_has_candidate_preview,po.c_customer_grade_snapshot,po.c_material_ready_status,
        po._purchase_synced,po.d_expected_arrival_time,po.b_locked,po.n_expected_version,po.n_plan_sequence,po.b_urgent,
        po.c_sales_order_no,po.c_order_remark,po.c_order_type,po.d_erp_plan_start_time,po.d_erp_plan_finish_time,
        po.c_erp_bill_type_code,po.c_erp_bill_type_name,
        coalesce(po.c_route_id,r.c_route_id) as c_route_id,coalesce(po.c_route_code,r.c_route_code) as c_route_code,
        case when order_path.step_count>0 then order_path.path else master_path.path end as c_route_process_path,
        case when order_path.step_count>0 then order_path.code_path else master_path.code_path end as c_route_process_code_path,
        po._imposition,case when order_path.step_count>0 then order_path.operations else master_path.operations end as _operations,
        case when order_path.step_count>0 or master_path.step_count>0 then null else r.j_route_data->'structure' end as _route_structure,
        case when r.j_route_data ? 'variants' then
            case when order_path.step_count=0 or not {order_route_locked_sql('po.c_order_id')} then r.j_route_data end
        end as _configured_route,
        coalesce(po.c_specification,po._product_specification) as c_specification,
        coalesce(po.c_material_code,po._product_material_code) as c_material_code
    from page_orders po
    left join lateral (
        select c_route_id,c_route_code,j_route_data
        from (
            select c_route_id,c_route_code,j_route_data,c_route_version from t_mst_route_process_route
            where c_route_id=nullif(po.c_route_id,'')
              and (c_product_id is null or c_product_id in (po.c_product_id,po._product_code))
            union all
            select c_route_id,c_route_code,j_route_data,c_route_version from t_mst_route_process_route
            where nullif(po.c_route_id,'') is null and c_route_code=nullif(po.c_route_code,'')
              and (c_product_id is null or c_product_id in (po.c_product_id,po._product_code))
            union all
            select c_route_id,c_route_code,j_route_data,c_route_version from t_mst_route_process_route
            where nullif(po.c_route_id,'') is null and nullif(po.c_route_code,'') is null
              and c_route_status='active' and c_product_id in (po.c_product_id,po._product_code)
        ) routes
        order by c_route_version desc,c_route_id limit 1
    ) r on true
    left join lateral (
        select count(*) as step_count,
            string_agg(coalesce(nullif(trim(process.c_process_name),''),nullif(trim(process.c_process_code),''),'未维护工序'), ' → ' order by op.n_sequence_no,op.c_order_process_id) as path,
            string_agg(coalesce(nullif(trim(process.c_process_code),''),'未维护编号'), ' → ' order by op.n_sequence_no,op.c_order_process_id) as code_path,
            jsonb_agg(jsonb_build_object('processCode', process.c_process_code, 'processName', process.c_process_name)
                order by op.n_sequence_no,op.c_order_process_id) filter (where po._imposition is not null) as operations
        from t_ord_route_order_process op left join t_mst_route_process process on process.c_process_id=op.c_process_id
        where op.c_order_id=po.c_order_id and op.c_process_status<>'superseded'
    ) order_path on true
    left join lateral (
        select count(*) as step_count,
            string_agg(coalesce(nullif(trim(process.c_process_name),''),nullif(trim(process.c_process_code),''),'未维护工序'), ' → ' order by process.n_sequence_no,process.c_process_id) as path,
            string_agg(coalesce(nullif(trim(process.c_process_code),''),'未维护编号'), ' → ' order by process.n_sequence_no,process.c_process_id) as code_path,
            jsonb_agg(jsonb_build_object('processCode', process.c_process_code, 'processName', process.c_process_name)
                order by process.n_sequence_no,process.c_process_id) filter (where po._imposition is not null) as operations
        from t_mst_route_process process where process.c_route_id=r.c_route_id
    ) master_path on true
    order by {outer_order_sort}'''),params).mappings().all()
    filtered_total = None
    if sql_paged:
        if len(rows) < page_size and (page == 1 or rows):
            # A short page already gives the exact count (often all locked
            # orders). An empty later page can be past the end of the list.
            filtered_total = start + len(rows)
        else:
            filtered_total = int(db.execute(text(f'''select count(*) from t_ord_base_production_order o
                {master_joins}
                where {clause}'''), params).scalar() or 0)
    route_labels = {}
    variant_rows = [row for row in rows if (row['_configured_route'] or {}).get('variants')]
    if variant_rows:
        # Historic route variants can refer to a line by its old suffixed label.
        line_rows = db.execute(text(f'''select * from (
            select src.c_order_id,src.c_order_no,src.c_order_line_no,
                count(*) over(partition by src.c_order_no) as route_lines,
                row_number() over(partition by src.c_order_no order by src.c_order_id) as route_index
            from t_ord_base_production_order src
            where src.c_order_no=any(:line_order_nos) and src.c_order_status<>'source_excluded'
              and not src.b_source_excluded and {order_window_sql('src')}
        ) lines where c_order_id=any(:line_order_ids)'''), {
            'line_order_nos': list({row['c_order_no'] for row in variant_rows}),
            'line_order_ids': [row['c_order_id'] for row in variant_rows],
        }).mappings()
        for line in line_rows:
            order_no = line['c_order_no']
            line_no = str(line['c_order_line_no'] or line['route_index']).zfill(2)
            route_labels[line['c_order_id']] = f'{order_no}-{line_no}' if line['route_lines'] > 1 else order_no
    sequence_counts=Counter(str(row.get('n_plan_sequence')) for row in rows if row.get('n_plan_sequence') is not None)
    items=[]; status_updates=[]
    for row_index, row in enumerate(rows, start=1):
        item=dict(row)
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
        item['c_order_display_no'] = item['c_order_no'] or item['c_order_id']
        configured = item.pop('_configured_route', None) or {}
        selected = select_order_variant(configured.get('variants'), item['c_order_id'], route_labels.get(item['c_order_id']))
        steps = selected.get('processes') or configured.get('processes')
        if steps:
            item['c_route_process_path'] = ' → '.join(str(p.get('processName') or p.get('processCode') or '未维护工序') for p in steps)
            item['c_route_process_code_path'] = ' → '.join(str(p.get('processCode') or '未维护编号') for p in steps)
        imposition = item.pop('_imposition')
        operations = item.pop('_operations')
        if isinstance(imposition, dict):
            item['operationPlanQuantities'] = []
            for step in steps or operations or []:
                code = step.get('processCode')
                quantity, issue = operation_plan_quantity(item['n_order_quantity'], imposition, code)
                item['operationPlanQuantities'].append({'processCode':code,
                    'processName':step.get('processName') or code, 'quantity':quantity, 'issue':issue})
        # 同步数据没有可靠的唯一计划序号时，用当前数据库排序生成显示序号；
        # 这是数据库结果的行号，不是前端静态演示数据。
        if item.get('n_plan_sequence') is None or sequence_counts[str(item.get('n_plan_sequence'))] > 1:
            item['n_plan_sequence']=row_index + (start if sql_paged else 0)
        current=str(item.get('c_material_ready_status') or 'UNKNOWN').upper()
        needs_readiness=not item.pop('_purchase_synced') and current in ('UNKNOWN','UNVERIFIED','SHORTAGE')
        on_page=sql_paged or start <= row_index-1 < start+page_size
        if include_readiness and needs_readiness and (material_status or recalc_material_group or on_page):
            route_code=_active_route_code(item.get('c_product_id'),db)
            readiness=_material_readiness_for_product(item.get('c_product_id'),float(item.get('n_order_quantity') or 0),db,route_code)
            # UNKNOWN/SHORTAGE 是可由 BOM/库存重新确认的状态；READY 可能是人工强制齐套，
            # 不能因为一次实时预览缺料就静默撤销人工放行。
            if readiness['items'] and (current in ('UNKNOWN','UNVERIFIED') or (current=='SHORTAGE' and readiness['status']=='READY')):
                item['c_material_ready_status']=readiness['status']
                if item['c_material_ready_status'] != current:
                    status_updates.append((item['c_order_id'],readiness['status'],current))
        if material_status and item['c_material_ready_status'] != material_status:
            continue
        if recalc_material_group:
            ready = str(item['c_material_ready_status'] or '').strip().upper() in _MATERIAL_READY_VALUES
            group = 'ready' if ready else 'expected' if item['c_material_ready_status'] == 'EXPECTED' else 'shortage'
            if group != recalc_material_group:
                continue
        items.append(item)
    if status_updates:
        for order_id,status,previous in sorted(status_updates):
            db.execute(text("""update t_ord_base_production_order set c_material_ready_status=:status,d_update_time=now()
                where c_order_id=:id and j_purchase_materials is null and upper(coalesce(c_material_ready_status,'UNKNOWN'))=:previous"""),
                {'status':status,'id':order_id,'previous':previous})
        db.commit()
    total=filtered_total if sql_paged and filtered_total is not None else len(items)
    # The sidebar badge represents actionable, unlocked orders rather than the
    # whole database total. Keep these aggregates independent of pagination so
    # loading the first 20 rows cannot make the badge misleading.
    badge_counts=db.execute(text(f"""select count(*) as total,
        count(*) filter (where o.b_locked=false) as unlocked,
        count(*) filter (where o.b_locked=true) as locked,
        count(*) filter (where {_PENDING_LOCKED_ORDER}) as pending,
        count(*) filter (where o.b_locked and ({PREVIEWED_ORDER_SQL})) as previewed,
        count(*) filter (where o.b_locked=true and o.c_order_status='scheduled') as scheduled,
        count(*) filter (where o.b_locked=true and o.c_order_status in ('dispatched','partially_dispatched','running','completed')) as dispatched
        from t_ord_base_production_order o
        where o.c_order_status <> 'source_excluded' and o.b_source_excluded=false
          and o.n_order_quantity >= 500 and {order_window_sql('o')} and {scope_predicate}"""), params).mappings().one()
    for item in items:
        sales_no=str(item.get('c_sales_order_no') or '').strip()
        production_no=str(item.get('c_order_no') or '').strip()
        same=bool(sales_no and production_no and sales_no == production_no)
        item['c_sales_order_same_as_production']=same
        item['c_sales_order_source']=sales_no
        item['c_sales_order_display_no']='无独立销售订单号' if same else (sales_no or None)
    page_items = items if sql_paged else items[start:start+page_size]
    return {'items':page_items,'page':page,'pageSize':page_size,'total':total,
            'overallTotal':int(badge_counts['total'] or 0),
            'unlockedTotal':int(badge_counts['unlocked'] or 0),'lockedTotal':int(badge_counts['locked'] or 0),
            'stageCounts': {'locked': int(badge_counts['pending'] or 0),
                            'previewed': int(badge_counts['previewed'] or 0),
                            'scheduled': int(badge_counts['scheduled'] or 0),
                            'dispatched': int(badge_counts['dispatched'] or 0)}}

@router.post('', dependencies=[Depends(lock_plan_writer)])
def create_order(body: OrderCreate, db: Session = Depends(get_db), user=Depends(require_permission('ORDER_POOL'))):
    oid=new_id('ord')
    material_status = 'UNKNOWN'
    product=_product_row(body.product_id,db)
    if not product:
        raise HTTPException(422, detail={'code':'PRODUCT_NOT_FOUND','message':f'产品不存在：{body.product_id}'})
    route=_active_route(product['c_product_id'],db)
    if not route:
        raise HTTPException(422, detail={'code':'PRODUCT_ROUTE_NOT_FOUND','message':'该产品未维护启用中的固定工艺路线，不能创建订单'})
    route_code=route['c_route_code']
    # A product can specify only length and width. Free-text placeholders in
    # synchronized product master data are left empty on the new order.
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


@router.put('/{order_id}/business-owners', dependencies=[Depends(lock_plan_writer)])
def replace_business_owners(order_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('USER_MANAGE'))):
    """Maintain explicit order-to-business-user mappings for self scope."""
    order = db.execute(text('select c_order_id from t_ord_base_production_order where c_order_id=:id or c_order_no=:id limit 1'), {'id': order_id}).scalar()
    if not order:
        raise HTTPException(404, detail={'code': 'ORDER_NOT_FOUND', 'message': '订单不存在'})
    requested = payload.get('userIds') or payload.get('owners') or []
    if not isinstance(requested, list):
        requested = [requested]
    user_ids = [str(item.get('userId') if isinstance(item, dict) else item).strip() for item in requested]
    user_ids = [item for item in user_ids if item]
    if user_ids:
        valid = {row[0] for row in db.execute(text('select c_user_id from t_sys_base_user where c_user_id=any(:ids) and b_enabled=true'), {'ids': user_ids}).all()}
        if len(valid) != len(set(user_ids)):
            raise HTTPException(422, detail={'code': 'USER_NOT_FOUND', 'message': '包含不存在或已停用的用户'})
    before = [row[0] for row in db.execute(text("select c_user_id from t_ord_order_business_owner where c_order_id=:id and b_enabled=true"), {'id': order}).all()]
    db.execute(text('update t_ord_order_business_owner set b_enabled=false,d_update_time=now() where c_order_id=:id'), {'id': order})
    for owner_id in sorted(set(user_ids)):
        db.execute(text('''insert into t_ord_order_business_owner(c_order_id,c_user_id,c_owner_type,b_enabled)
            values (:order,:user,'business',true)
            on conflict(c_order_id,c_user_id,c_owner_type) do update set b_enabled=true,d_update_time=now()'''), {'order': order, 'user': owner_id})
    db.execute(text('''insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values (:log,:operator,'ORDER_BUSINESS_OWNER_UPDATE','production_order',:order,cast(:before as jsonb),cast(:after as jsonb),'success')'''), {
        'log': new_id('audit'), 'operator': user['sub'], 'order': order,
        'before': json.dumps({'userIds': before}, ensure_ascii=False), 'after': json.dumps({'userIds': sorted(set(user_ids))}, ensure_ascii=False),
    })
    db.commit()
    return {'orderId': order, 'userIds': sorted(set(user_ids))}

def _audit_order_lock(db: Session, user_id: str, order_id: str, before: dict, locked: bool, status: str) -> None:
    db.execute(text("""insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values (:log,:user,:action,'production_order',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""),
        {'log': new_id('audit'), 'user': user_id, 'action': 'ORDER_LOCK' if locked else 'ORDER_UNLOCK',
         'id': order_id, 'before': json.dumps(before),
         'after': json.dumps({'b_locked': locked, 'c_order_status': status})})


@router.post('/{order_id}/lock', dependencies=[Depends(lock_plan_writer)])
def lock_order(order_id: str, locked: bool | None = None, db: Session = Depends(get_db),
               user=Depends(require_permission('ORDER_LOCK')), payload: dict | None = None):
    if locked is None:
        locked = (payload or {}).get('locked', True)
        if not isinstance(locked, bool):
            raise HTTPException(422, detail={'code':'ORDER_LOCK_VALUE_INVALID','message':'锁定状态必须为是或否'})
    before=db.execute(text('select c_order_id,b_locked,c_order_status from t_ord_base_production_order where c_order_id=:id or c_order_no=:id limit 1'), {'id':order_id}).mappings().first()
    if not before: raise HTTPException(404, detail={'code':'ORDER_NOT_FOUND','message':'订单不存在'})
    changed=db.execute(text("""update t_ord_base_production_order set b_locked=:locked,
        c_order_status=case when c_order_status=any(:protected) then c_order_status
            when :locked then 'locked' else 'pending_schedule' end,
        n_expected_version=n_expected_version+1,d_update_time=now()
        where c_order_id=:id and (:locked or not(c_order_status=any(:protected)))
        returning c_order_status"""), {'locked':locked,'id':before['c_order_id'],'protected':list(_EXECUTION_ORDER_STATUSES)}).scalar()
    if changed is None:
        raise HTTPException(409, detail={'code':'ORDER_STATE_LOCKED','message':'已排产或进入执行的订单不能直接解锁'})
    _audit_order_lock(db, user['sub'], order_id, dict(before), locked, changed)
    db.commit(); return {'orderId':order_id,'locked':locked}

def _material_exception_inputs(payload, enabled):
    reason=str(payload.get('reason') or '').strip()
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
    return reason, arrival


def _save_material_exception(db, user_id, row, *, enabled, status, reason, arrival, lock_after=False, batch_id=None):
    before={k:v for k,v in row.items() if k != 'j_purchase_materials'}
    db.execute(text("""update t_ord_base_production_order
        set c_material_ready_status=:status, b_material_exception_active=:enabled,
            d_expected_arrival_time=:arrival,
            b_locked=case when :lock_after then true else b_locked end,
            c_order_status=case when :lock_after and c_order_status not in ('scheduled','dispatched','partially_dispatched','running','completed','cancelled') then 'locked' else c_order_status end,
            n_expected_version=n_expected_version+1,d_update_time=now()
        where c_order_id=:id"""),{'id':row['c_order_id'],'status':status,'arrival':arrival,'lock_after':lock_after,'enabled':enabled})
    after = {'enabled':enabled,'reason':reason,'materialReadyStatus':status,
             'expectedArrivalTime':arrival.isoformat() if arrival else None,'locked':lock_after or row['b_locked']}
    if batch_id:
        after['batchId'] = batch_id
    db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,
        c_business_id,j_before_data,j_after_data,c_result_status)
        values(:log,:user,'MATERIAL_EXCEPTION','production_order',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""),
        {'log':new_id('audit'),'user':user_id,'id':row['c_order_id'],'before':json.dumps(before,default=str),
         'after':json.dumps(after,ensure_ascii=False)})


@router.post('/{order_id}/material-exception', dependencies=[Depends(lock_plan_writer)])
def material_exception(order_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('ORDER_LOCK'))):
    enabled=bool(payload.get('enabled',True))
    reason, arrival = _material_exception_inputs(payload, enabled)
    row=db.execute(text("""select c_order_id,c_customer_id,c_material_ready_status,d_expected_arrival_time,b_locked,j_purchase_materials
        from t_ord_base_production_order where c_order_id=:id or c_order_no=:id limit 1 for update"""),{'id':order_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'ORDER_NOT_FOUND','message':'订单不存在'})
    _require_order_lock_scope(db, user['sub'], dict(row))
    status='READY' if enabled else 'SHORTAGE'
    if not enabled and row['j_purchase_materials'] is not None:
        facts = purchase_readiness(row['j_purchase_materials'])
        status, arrival = facts['status'], facts['expectedArrivalTime']
        arrival = datetime.fromisoformat(arrival) if arrival else None
    _save_material_exception(db, user['sub'], row, enabled=enabled, status=status, reason=reason, arrival=arrival,
                             lock_after=enabled and bool(payload.get('lockAfterException', False)))
    db.commit(); return {'orderId':row['c_order_id'],'enabled':enabled,'materialReadyStatus':status,'expectedArrivalTime':arrival,'reason':reason}


@router.post('/material-exceptions/batch', dependencies=[Depends(lock_plan_writer)])
def batch_material_exception(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('ORDER_LOCK'))):
    requested = payload.get('orderIds')
    if not isinstance(requested, list) or not requested or any(not isinstance(oid, str) or not oid.strip() for oid in requested):
        raise HTTPException(422, detail={'code':'ORDER_IDS_REQUIRED','message':'请选择要强制齐套的已锁订单'})
    order_ids = list(dict.fromkeys(oid.strip() for oid in requested))
    reason, arrival = _material_exception_inputs(payload, True)
    rows = db.execute(text(f"""select o.c_order_id,o.c_customer_id,o.c_order_status,material_gate.c_material_ready_status,
        material_gate.d_expected_arrival_time,o.b_locked,o.b_source_excluded
        from t_ord_base_production_order o {purchase_material_gate_sql()}
        where o.c_order_id=any(:ids) order by o.c_order_id for update of o"""),
        {'ids':order_ids}).mappings().all()
    if len(rows) != len(order_ids):
        raise HTTPException(404, detail={'code':'ORDER_NOT_FOUND','message':'选中订单中有记录不存在，请刷新计划池'})
    for order in rows:
        _require_order_lock_scope(db, user['sub'], dict(order))
        if (not order['b_locked'] or order['b_source_excluded']
                or order['c_order_status'] in ('source_excluded','completed','cancelled')):
            raise HTTPException(409, detail={'code':'ORDER_STATE_BLOCKED','message':'选中订单已解锁、已结束或已退出计划池，请刷新后重试',
                                             'orderId':order['c_order_id']})
    batch_id = new_id('material')
    updated, skipped = [], []
    for row in rows:
        if material_allows_schedule(row) or str(row['c_material_ready_status'] or '').strip().upper() in _MATERIAL_READY_VALUES:
            skipped.append(row['c_order_id'])
            continue
        _save_material_exception(db, user['sub'], row, enabled=True, status='READY', reason=reason, arrival=arrival, batch_id=batch_id)
        updated.append(row['c_order_id'])
    db.commit()
    return {'batchId':batch_id,'updatedOrderIds':updated,'alreadyReadyOrderIds':skipped}

def _set_pool_selection_lock(db: Session, user_id: str, order_ids: list[str], *, locked: bool) -> list[str]:
    selection = db.execute(text('''select c_order_id,c_customer_id,c_order_status,b_locked,b_source_excluded
        from t_ord_base_production_order where c_order_id=any(:ids) order by c_order_id for update'''),
        {'ids': order_ids}).mappings().all()
    if len(selection) != len(order_ids):
        raise HTTPException(404, detail={'code': 'ORDER_NOT_FOUND', 'message': '选中订单中有记录不存在，请刷新计划池'})
    for order in selection:
        _require_order_lock_scope(db, user_id, dict(order))
        if (order['b_source_excluded'] or order['c_order_status'] == 'source_excluded' or
                order['c_order_status'] in _EXECUTION_ORDER_STATUSES):
            raise HTTPException(409, detail={'code': 'ORDER_STATE_LOCKED', 'message': '部分选中订单已退出计划池或进入执行，请刷新后重试'})
    changed = [row for row in selection if row['b_locked'] != locked]
    if not changed:
        return []
    changed_ids = [row['c_order_id'] for row in changed]
    status = 'locked' if locked else 'pending_schedule'
    db.execute(text("""update t_ord_base_production_order set b_locked=:locked,c_order_status=:status,
        n_expected_version=n_expected_version+1,d_update_time=now() where c_order_id=any(:ids)"""),
        {'ids': changed_ids, 'locked': locked, 'status': status})
    for order in changed:
        before = {key: order[key] for key in ('c_order_id','b_locked','c_order_status')}
        _audit_order_lock(db, user_id, order['c_order_id'], before, locked, status)
    return changed_ids


@router.post('/unlock/batch', dependencies=[Depends(lock_plan_writer)])
def batch_unlock_orders(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('ORDER_LOCK'))):
    requested = payload.get('orderIds')
    if not isinstance(requested, list) or not requested or any(not isinstance(oid, str) or not oid.strip() for oid in requested):
        raise HTTPException(422, detail={'code':'ORDER_IDS_REQUIRED','message':'请选择要解锁的订单'})
    order_ids = list(dict.fromkeys(oid.strip() for oid in requested))
    changed = _set_pool_selection_lock(db, user['sub'], order_ids, locked=False)
    db.commit()
    return {'unlockedOrderIds': changed}


@router.post('/pool-edit', dependencies=[Depends(lock_plan_writer)])
def edit_pool(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('ORDER_LOCK'))):
    items=payload.get('items') or []
    grades = payload.get('customerGrades') or []
    lock_order_ids = payload.get('lockOrderIds', [])
    if not isinstance(lock_order_ids, list) or any(
        not isinstance(order_id, str) or not order_id.strip() for order_id in lock_order_ids
    ):
        raise HTTPException(422, detail={'code': 'ORDER_LOCK_IDS_INVALID', 'message': '批量锁定必须提供有效的订单 ID'})
    lock_order_ids = list(dict.fromkeys(order_id.strip() for order_id in lock_order_ids))
    if not items and not grades and not lock_order_ids:
        raise HTTPException(422, detail={'code':'POOL_ITEMS_REQUIRED','message':'至少提供一条计划池维护记录或勾选待锁定订单'})
    if grades:
        if not has_permission(db, user['sub'], 'MASTER_DATA_WRITE'):
            raise HTTPException(403, detail={'code':'PERMISSION_DENIED','message':'没有维护客户等级的权限'})
        if not isinstance(grades, list) or any(not isinstance(g, dict) or not isinstance(g.get('customerId'), str)
                                               or not g['customerId'].strip() for g in grades):
            raise HTTPException(422, detail={'message':'客户等级修改缺少有效的客户编号'})
        for edit in sorted(grades, key=lambda g: g['customerId']):
            save_customer_grade(db, user['sub'], edit['customerId'], edit.get('grade'), expected=edit.get('expectedGrade'))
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
        # 未锁订单由生产计划池维护；已锁但尚未进入排产执行的订单由
        # APS 智能排程页维护急单标识和顺序。进入排产/MES/执行链路后仍拒绝修改。
        result=db.execute(text("""update t_ord_base_production_order
            set n_plan_sequence=:sequence,b_urgent=:urgent,
                n_expected_version=n_expected_version+1,d_update_time=now()
            where (c_order_id=:id or c_order_no=:id)
              and n_expected_version=:expected
              and (b_locked=false or (b_locked=true and c_order_status='locked'))"""), {'id':order_id,'sequence':item.get('sequence',index),'urgent':bool(item.get('urgent',False)),'expected':expected})
        if result.rowcount == 0: raise HTTPException(409, detail={'code':'ORDER_VERSION_CONFLICT','message':f'订单 {order_id} 已被其他用户更新'})
        changed += result.rowcount
        if result.rowcount:
            db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values (:log,:user,'POOL_EDIT','production_order',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':order_id,'after':json.dumps({'sequence':item.get('sequence',index),'urgent':bool(item.get('urgent',False))})})
    locked_ids = _set_pool_selection_lock(db, user['sub'], lock_order_ids, locked=True) if lock_order_ids else []
    db.commit(); return {'updated':changed,'total':len(items),'status':'saved','lockedOrderIds':locked_ids}

def _normalize_specification(value: str | None) -> str | None:
    if value in (None, ''): return None
    numbers = parse_product_dimensions(value)
    if numbers is None or min(numbers[:2]) <= 0:
        raise HTTPException(422, detail={'code':'SPECIFICATION_INVALID','message':'规格长度和宽度必须大于 0，无高度时可省略或填 0'})
    return ' × '.join(f'{number:g}' for number in numbers)
