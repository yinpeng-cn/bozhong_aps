import importlib.util
import os
from pathlib import Path


ROOT = Path(__file__).parents[2]


def _load_adapter():
    path = ROOT / "integration" / "node-red" / "k3cloud_source_adapter.py"
    spec = importlib.util.spec_from_file_location("k3cloud_source_adapter", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_k3_adapter_requires_node_red_source_token_and_runtime_credentials(monkeypatch):
    adapter = _load_adapter()
    assert adapter._source_request_authorized("Bearer source-secret", "source-secret")
    assert not adapter._source_request_authorized("", "source-secret")
    assert not adapter._source_request_authorized("Bearer wrong", "source-secret")

    for key in ("K3_BASE_URL", "K3_DBID", "K3_USERNAME", "K3_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    client = adapter.K3Client()
    try:
        client.login()
    except adapter.K3Error as exc:
        message = str(exc)
    else:  # pragma: no cover - defensive assertion
        raise AssertionError("K3 login unexpectedly proceeded without credentials")
    assert "K3_BASE_URL" in message
    assert "K3_PASSWORD" in message


def test_node_red_trigger_and_adapter_do_not_read_project_document_credentials():
    adapter_source = (ROOT / "integration" / "node-red" / "k3cloud_source_adapter.py").read_text(encoding="utf-8")
    backend_source = (ROOT / "backend" / "app" / "api" / "integration_sync.py").read_text(encoding="utf-8")
    flow_source = (ROOT / "integration" / "node-red" / "k3cloud_to_aps_sequential_flow.json").read_text(encoding="utf-8")
    assert "K3_READ_LOCAL_DOC" not in adapter_source
    assert "NODERED_TRIGGER_TOKEN" in backend_source
    assert "NODERED_TRIGGER_TOKEN" in flow_source
    assert "NODERED_TRIGGER_UNAUTHORIZED" in flow_source
    assert "Authorization" in backend_source
