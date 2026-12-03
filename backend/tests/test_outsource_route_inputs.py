"""Regression coverage for the route editor's variants and authorised split quantities."""
import sys
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.scheduling.outsource_inputs import committed_parts, load_order_policies, process_policy


def test_existing_route_variant_is_resolved_by_pool_line_number():
    required = {'mode':'必须委外','leadTimeDays':2,'maxQty':1000,'capacityPerDay':500}
    standard = {'orders':[], 'config':{'outsourceRules':{'印刷4色':{'mode':'自制'}}}}
    variant = {'orders':['ORDER-02'], 'config':{'outsourceRules':{'印刷4色':required}}}
    orders = [dict(c_order_id=f'line-{i}',c_order_no='ORDER',lines=2,c_order_line_no=i,
                   line_index=i,route_id='route',variants=[standard,variant]) for i in (1,2)]
    db = Mock()
    read_orders, read_commitments = Mock(), Mock()
    read_orders.mappings.return_value = orders
    read_commitments.mappings.return_value = []
    db.execute.side_effect = [read_orders,read_commitments]
    policies = load_order_policies(db,['line-1','line-2'])
    base,_ = process_policy(policies['line-1'],'印刷4色','P')
    selected,_ = process_policy(policies['line-2'],'印刷4色','P')
    assert base['outsourceRule']['mode']=='自制'
    assert selected['outsourceRule']=={**required,'capacityKey':'route/P'}


def test_existing_partial_confirmation_keeps_mandatory_remainder_external():
    fact={'quantity':400,'status':'已确认待发出','lead':2,'id':'confirmed','supplier':'S'}
    for configured,remainder_mode in [('可委外','自制'),('必须委外','必须委外')]:
        constraints={'outsourceRule':{'mode':configured,'leadTimeDays':3,'capacityPerDay':1000,'maxQty':1000}}
        (remaining,rest),(sent,confirmed)=committed_parts(1000,constraints,fact)
        assert (remaining,sent)==(600,400)
        assert rest['outsourceRule']['mode']==remainder_mode
        assert confirmed['outsourceRule']['mode']=='必须委外'
        assert confirmed['outsourceRule']['leadTimeDays']==2
