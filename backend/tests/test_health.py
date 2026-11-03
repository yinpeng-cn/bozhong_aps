from fastapi.testclient import TestClient
import pytest

from app.config.settings import Settings

from app.main import app


def test_root() -> None:
    response = TestClient(app).get("/")
    assert response.status_code == 200
    assert response.json()["name"] == "Bozhong APS"


def test_password_is_hashed_and_wrong_password_rejected() -> None:
    client = TestClient(app)
    good = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    bad = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'wrong'})
    assert good.status_code == 200
    assert good.json()['user']['c_role_code'] == 'planner'
    assert 'c_password_hash' not in good.json()['user']
    assert bad.status_code == 401


def test_production_settings_reject_template_urls_and_wildcard_origins() -> None:
    base = {
        'environment': 'production',
        'secret_key': 's' * 40,
        'erp_base_url': 'https://erp.customer.local/api',
        'mes_base_url': 'https://mes.customer.local/api',
        'allow_origins': 'https://aps.customer.local',
    }
    Settings(**base)
    with pytest.raises(ValueError, match='MES_BASE_URL'):
        Settings(**{**base, 'mes_base_url': 'http://mes.customer.local/api'})
    with pytest.raises(ValueError, match='ALLOW_ORIGINS'):
        Settings(**{**base, 'allow_origins': '*'})
    with pytest.raises(ValueError, match='MES_STATUS_URL'):
        Settings(**{**base, 'mes_status_url': 'http://mes.customer.local/status'})


def test_production_settings_reject_development_secret() -> None:
    with pytest.raises(ValueError, match='SECRET_KEY'):
        Settings(
            environment='production',
            secret_key='bozhong-local-dev-secret-change-before-production',
            erp_base_url='https://erp.customer.local/api',
            mes_base_url='https://mes.customer.local/api',
            allow_origins='https://aps.customer.local',
        )
