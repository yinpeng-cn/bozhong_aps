"""Regression cases for mixing historical API patches and newer database snapshots."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.tooling_audit import change_summary, route_tool_assignments


def test_legacy_patch_reports_only_effective_changes():
    before = {'c_tool_id':'tool-1', 'n_changeover_minutes':'15.000', 'j_extra_data':{'products':[{'code':'P1'}]}}
    patch = {'changeover':20, 'extra':{'participatesInAps':True, 'priority':'备用', 'products':[]}}
    summary = change_summary('TOOLING_UPDATE', before, patch)
    assert '15 分钟' in summary and '20 分钟' in summary
    assert '主用' in summary and '备用' in summary and '移除产品关系 P1' in summary
    assert '参与 APS' not in summary


def test_deleted_child_history_uses_saved_before_snapshot():
    before = {'c_tool_id':'tool-1','c_process_name':'分切'}
    assert change_summary('TOOLING_BINDING_DELETE', before, None) == '解除与工序“分切”的绑定。'
    before = {'instanceCode':'G-1','d_start_time':'2026-08-12T20:00:00Z',
              'd_end_time':'2026-08-12T22:00:00Z','c_reason':'维修'}
    summary = change_summary('TOOLING_UNAVAILABILITY_DELETE', before, {})
    assert '撤销G-1' in summary and '2026-08-13 04:00 至 2026-08-13 06:00' in summary and '维修' in summary


def test_effective_route_assignments_respect_explicit_empty_steps_and_variants():
    data = {'processes':[{'processCode':'S', 'processName':'分切',
                          'constraints':{'toolGroups':[{'mode':'OR','tools':['A','B']}]}}],
            'variants':[{'code':'std','config':{}}, {'code':'V2','config':{'tools':{'S':[]}}},
                        {'code':'V3','config':{'tools':{'分切':['C']}}}]}
    assert route_tool_assignments(data) == {'A':{'标准工艺 · 分切'}, 'B':{'标准工艺 · 分切'}, 'C':{'V3 · 分切'}}


def test_grouped_route_overrides_and_old_variants_without_steps_include_all_references():
    configured = {'toolIds': ['direct'], 'toolGroups': [{'mode': 'OR', 'tools': ['a', 'b']}]}
    data = {'processes': [{'processCode': 'S', 'processName': '分切', 'constraints': {'toolIds': ['source']}}],
            'variants': [{'code': 'base', 'config': {'tools': {'S': configured, '分切': ['shadowed']}}},
                         {'code': 'empty', 'config': {'tools': {'分切': {'toolIds': [], 'toolGroups': []}}}},
                         {'code': 'legacy', 'processes': [], 'config': {'tools': {'烫金': configured}}}]}
    assert route_tool_assignments(data) == {key: {'标准工艺 · 分切', 'legacy · 烫金'} for key in ('direct', 'a', 'b')}
