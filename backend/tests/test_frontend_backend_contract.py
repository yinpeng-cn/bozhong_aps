from pathlib import Path


ROOT = Path(__file__).parents[2]


def test_frontend_pages_and_backend_hydration_cover_all_primary_modules():
    html = (ROOT / 'index.html').read_text(encoding='utf-8')
    hydration = (ROOT / 'js/backend-hydration.js').read_text(encoding='utf-8')
    bridge = (ROOT / 'js/backend-bridge.js').read_text(encoding='utf-8')
    api_client = (ROOT / 'js/api-client.js').read_text(encoding='utf-8')
    for page_id in ('promise', 'pool', 'engine', 'result', 'rolling', 'risk', 'process', 'device', 'tooling', 'calendar', 'settings'):
        assert f'id="{page_id}"' in html
    for endpoint in ('/aps/orders', '/aps/evaluations', '/aps/customers', '/aps/resources', '/aps/audit', '/aps/risks', '/aps/rolling-comparison'):
        assert endpoint in hydration or endpoint in api_client
    for endpoint in ('/aps/orders/pool-edit', '/integration/erp/orders/sync', '/integration/mes/push', '/aps/rolling-versions', '/aps/tasks/', '/aps/rules/'):
        assert endpoint in bridge
    assert '/auth/login' in api_client
    result = (ROOT / 'js/result-v19.js').read_text(encoding='utf-8')
    assert 'window.BZApi.pauseTask(row.id,{remark})' in result
    assert 'window.BZApi.resumeTask(r.id)' in result
    assert '暂停已提交后端并记录审计' in result
    assert '恢复已提交后端并记录审计' in result


def test_frontend_formal_history_and_error_path_do_not_use_local_success_as_truth():
    app = (ROOT / 'js/app.js').read_text(encoding='utf-8')
    hydration = (ROOT / 'js/backend-hydration.js').read_text(encoding='utf-8')
    assert "window.BZApi?.request?.('/aps/audit')" in app
    assert 'if(items.length){rows=items;poolAuditPage=1;render();}' in app
    assert 'hydrateOrders?.([])' in hydration
    assert 'hydrateEvaluations?.([])' in hydration
    assert 'renderTasks([], null)' in hydration
    assert 'renderRisk([], null)' in hydration


def test_engine_history_uses_backend_versions_and_task_snapshots():
    engine = (ROOT / 'js/engine-v17.js').read_text(encoding='utf-8')
    assert 'hydrateBackendRecords' in engine
    assert "'/aps/schedule-versions'" not in engine  # 通过 BZApi.versions() 复用统一客户端
    assert '/aps/schedule-versions/${encodeURIComponent(version.c_schedule_version_id)}/tasks' in engine
    assert 'hydrateBackendTasks' in engine
    assert 'backendVersionId' in engine
    assert 'buildVirtualScheduleRecords(){return []}' in engine
    assert 'frontBottleneckBacklogProcesses(){return []}' in engine


def test_frontend_master_data_saves_after_backend_success():
    device = (ROOT / 'js/device-management.js').read_text(encoding='utf-8')
    app = (ROOT / 'js/app.js').read_text(encoding='utf-8')
    tooling = (ROOT / 'js/tooling-management.js').read_text(encoding='utf-8')
    bridge = (ROOT / 'js/backend-bridge.js').read_text(encoding='utf-8')
    process = (ROOT / 'js/process-tooling-v1983.js').read_text(encoding='utf-8')
    assert "'/aps/resources'" in device
    assert "persistResource(nextDevice,'POST')" in device
    assert "persistResource(nextItem)" in device
    assert 'await persistResource(nextDevice' in device
    assert 'await persistResource(nextItem)' in device
    assert 'await window.BZApi.request' in tooling
    assert 'fixtureRelations=nextRelations' in tooling
    assert 'customJointPlans.push(plan)' in tooling
    assert 'persistToolState' in tooling
    assert 'unavailablePeriods:next.unavailablePeriods' in tooling
    assert "const knownCategories = ['印版','烫金版','刀模','治具','定位工装','通用工装','模板'];" in tooling
    assert "state.type = String(category || '').trim();" in tooling
    assert 'preview.conflict||{}' in bridge
    assert '后端约束校验未通过' in bridge
    assert 'currentVariant.config=before' in process
    assert 'variants[currentRoute.code]=before' in process
    assert "window.addEventListener('bz:login-success',()=>hydrateMasterData())" in process
    assert 'rateToMinutes' in process
    assert 'persistedRate=minutes>0' in process
    assert 'stored=Array.isArray(route.variants)' in process
    assert 'processCodes' in app


def test_frontend_does_not_present_stale_demo_metadata_as_formal_truth():
    html = (ROOT / 'index.html').read_text(encoding='utf-8')
    app = (ROOT / 'js/app.js').read_text(encoding='utf-8')
    rules = (ROOT / 'js/rule-settings-v1920.js').read_text(encoding='utf-8')
    customer = (ROOT / 'js/customer-grade.js').read_text(encoding='utf-8')
    assert 'ERP/MES 08-03 14:30' not in app
    assert '<b>管理员</b>' not in html
    for marker in ('scheduleRulePublisher', 'scheduleRuleEffective', 'promiseParamVersion', 'permissionRoleCount', 'permissionUserCount', 'permissionRiskCount', 'permissionLastChange'):
        assert marker in html
    assert 'bz:rule-meta' in rules
    assert 'gradeCountS' in html and 'gradeCountC' in customer + html


def test_risk_badge_uses_current_formal_version_scope():
    hydration = (ROOT / 'js/backend-hydration.js').read_text(encoding='utf-8')
    assert 'const formalRisks = (riskResult.items || []).filter(item => item.c_schedule_version_id === formal.c_schedule_version_id);' in hydration
    assert 'renderRisk(formalRisks, formal);' in hydration
    assert "scoped.filter(item => item.c_risk_status === 'open').length" in hydration


def test_frontend_empty_backend_master_data_does_not_throw_on_boot():
    process = (ROOT / 'js/process-tooling-v1983.js').read_text(encoding='utf-8')
    app = (ROOT / 'js/app.js').read_text(encoding='utf-8')
    assert 'routes[0]||null' in process
    assert 'currentRoute?.structure?.[0]||' in process
    assert 'window.BZCustomerGrade?.render?.()' in app


def test_frontend_order_queries_respect_backend_page_limit():
    hydration = (ROOT / 'js/backend-hydration.js').read_text(encoding='utf-8')
    engine = (ROOT / 'js/engine-v17.js').read_text(encoding='utf-8')
    assert 'page_size:100' in hydration
    assert 'page_size:100' in engine
    assert 'page_size=500' not in hydration + engine
    assert 'page_size:200' not in hydration + engine


def test_frontend_replaces_boot_loading_placeholders_with_backend_values():
    html = (ROOT / 'index.html').read_text(encoding='utf-8')
    hydration = (ROOT / 'js/backend-hydration.js').read_text(encoding='utf-8')
    topbar = (ROOT / 'js/topbar-v239.js').read_text(encoding='utf-8')
    result = (ROOT / 'js/result-v19.js').read_text(encoding='utf-8')
    assert 'id="promiseBaselineSummary"' in html
    assert "api().rules()" in hydration
    assert 'promiseBaselineSummary' in hydration
    assert 'resultPeriod' in hydration and '排程周期：暂无排产任务' in hydration
    assert 'bz.lastLoginAt' in topbar
    assert 'accountLastLogin' in topbar
    assert 'customerSyncStatus' in (ROOT / 'js/customer-grade.js').read_text(encoding='utf-8')
    assert 'scheduleRuleVersion' in hydration and 'promiseParamVersion' in hydration
    assert 'BZCustomerGrade?.hydrate' in hydration
    assert 'rollingNextReplan' in hydration and 'rollingReportCutoff' in hydration
    process = (ROOT / 'js/process-tooling-v1983.js').read_text(encoding='utf-8')
    assert 'setupMinutes:prep' in process
    assert 'prepMinutes!==null' in process
    assert '排程周期：后端加载中' in html
    assert '排程周期：后端加载中' not in result


def test_rolling_pause_resume_uses_rendered_task_identifier():
    result = (ROOT / 'js/result-v19.js').read_text(encoding='utf-8')
    assert 'data-detail="${r.id}"' in result
    assert 'actualTasks.find(x=>x.id===b.dataset.detail)' in result
    assert 'actualTasks.find(x=>x.id===b.dataset.id)' not in result
