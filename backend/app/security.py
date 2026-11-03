import base64
import hashlib
import hmac
import json
import time
import uuid
from fastapi import Depends, Header, HTTPException
from app.config.settings import get_settings


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def issue_token(user_id: str, role: str = 'planner') -> str:
    header = _b64(b'{"alg":"HS256","typ":"BZ"}')
    payload = _b64(json.dumps({'sub': user_id, 'role': role, 'exp': int(time.time()) + 86400, 'jti': uuid.uuid4().hex}, separators=(',', ':')).encode())
    raw = f'{header}.{payload}'.encode()
    signature = _b64(hmac.new(get_settings().secret_key.encode(), raw, hashlib.sha256).digest())
    return f'{header}.{payload}.{signature}'


def get_current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith('bearer '):
        raise HTTPException(status_code=401, detail={'code': 'AUTH_REQUIRED', 'message': '请先登录'})
    try:
        header, payload, signature = authorization.split(' ', 1)[1].split('.')
        raw = f'{header}.{payload}'.encode()
        expected = _b64(hmac.new(get_settings().secret_key.encode(), raw, hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        if data['exp'] < time.time():
            raise ValueError
        from app.db.session import SessionLocal
        token_hash=hashlib.sha256(authorization.split(' ',1)[1].encode()).hexdigest()
        with SessionLocal() as db:
            revoked=db.execute(__import__('sqlalchemy').text('select 1 from t_sys_auth_revoked_token where c_token_hash=:hash'),{'hash':token_hash}).scalar()
        if revoked:
            raise ValueError
        return data
    except Exception as exc:
        raise HTTPException(status_code=401, detail={'code': 'AUTH_INVALID', 'message': '登录已失效'}) from exc


def verify_password(password: str, encoded: str) -> bool:
    try:
        _, algorithm, rounds, salt_text, digest_text = encoded.split('$', 4)
        if algorithm != 'sha256': return False
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(digest_text.encode())
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, int(rounds))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def require_permission(permission_code: str, action: str = "write"):
    def dependency(user=Depends(get_current_user)):
        from app.db.session import SessionLocal
        from sqlalchemy import text
        with SessionLocal() as db:
            allowed = db.execute(text("""select 1 from t_sys_acl_user_role ur join t_sys_acl_role_permission rp on rp.c_role_id=ur.c_role_id where ur.c_user_id=:user and rp.c_permission_code=:code and rp.c_permission_action=:action limit 1"""), {'user': user['sub'], 'code': permission_code, 'action': action}).scalar()
        if not allowed:
            raise HTTPException(status_code=403, detail={'code': 'PERMISSION_DENIED', 'message': f'缺少权限：{permission_code}'})
        return user
    return dependency
