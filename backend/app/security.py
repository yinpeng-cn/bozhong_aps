import base64
import hashlib
import hmac
import json
import time
import uuid
from typing import Any
from fastapi import Depends, Header, HTTPException
from app.config.settings import get_settings


EXTERNAL_READ_PERMISSIONS = ('SCHEDULE_VERSION_VIEW', 'DEVICE_CAPABILITY_VIEW')


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def issue_token(user_id: str, role: str = 'planner', roles: list[str] | None = None,
                access_mode: str | None = None) -> str:
    """Issue the small HMAC token used by the local API.

    ``role`` is retained for compatibility with the original front end.  It is
    deliberately not used for authorization; every request resolves the
    user's enabled roles and permissions from the database.
    """
    header = _b64(b'{"alg":"HS256","typ":"BZ"}')
    claims = {
        'sub': user_id,
        'role': role,
        'roles': roles or ([role] if role else []),
        'exp': int(time.time()) + 86400,
        'jti': uuid.uuid4().hex,
    }
    if access_mode:
        claims['access_mode'] = access_mode
    payload = _b64(json.dumps(claims, separators=(',', ':')).encode())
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
            sql = __import__('sqlalchemy').text
            revoked=db.execute(sql('select 1 from t_sys_auth_revoked_token where c_token_hash=:hash'),{'hash':token_hash}).scalar()
            active=db.execute(sql("""select 1 from t_sys_base_user
                where c_user_id=:user and c_user_status='active' and coalesce(b_enabled,true)=true"""), {'user': data.get('sub')}).scalar()
        if revoked or not active:
            raise ValueError
        return data
    except Exception as exc:
        raise HTTPException(status_code=401, detail={'code': 'AUTH_INVALID', 'message': '登录已失效'}) from exc


def verify_password(password: str, encoded: str) -> bool:
    try:
        _, algorithm, rounds, salt_text, digest_text = encoded.split('$', 4)
        if algorithm != 'sha256': return False
        # New users use URL-safe base64 without padding while the bootstrap
        # hash retains ``=`` padding.  Accept both representations.
        salt = base64.urlsafe_b64decode(salt_text + '=' * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + '=' * (-len(digest_text) % 4))
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, int(rounds))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def get_user_roles(db, user_id: str) -> list[dict[str, Any]]:
    """Return all enabled roles for a user.

    Authorization must be based on this result rather than the display role in
    a JWT.  The ``b_enabled`` predicate is kept on both relationship and role
    rows so disabling either immediately takes effect.
    """
    from sqlalchemy import text

    rows = db.execute(text("""
        select r.c_role_id, r.c_role_code, r.c_role_name,
               coalesce(r.j_data_scope, '{}'::jsonb) as j_data_scope
          from t_sys_acl_user_role ur
          join t_sys_base_role r on r.c_role_id = ur.c_role_id
         where ur.c_user_id = :user_id
           and coalesce(ur.b_enabled, true) = true
           and coalesce(r.b_enabled, true) = true
         order by r.c_role_code
    """), {'user_id': user_id}).mappings().all()
    return [dict(row) for row in rows]


def get_scope_types(db, user_id: str, permission_code: str, action: str = 'read') -> list[dict[str, Any]]:
    """Resolve permission scope grants for a user.

    Both the scope on the permission grant and optional user/role bindings are
    returned.  This helper intentionally does not apply a time condition: the
    project has no permission expiry concept.
    """
    from sqlalchemy import text

    rows = db.execute(text("""
        select rp.c_scope_type, coalesce(rp.j_scope_config, '{}'::jsonb) as j_scope_config,
               r.c_role_id, r.c_role_code, 'role' as principal_type
          from t_sys_acl_user_role ur
          join t_sys_base_role r on r.c_role_id = ur.c_role_id
          join t_sys_acl_role_permission rp on rp.c_role_id = r.c_role_id
         where ur.c_user_id = :user_id
           and coalesce(ur.b_enabled, true) = true
           and coalesce(r.b_enabled, true) = true
           and rp.c_permission_code = :code
           and (rp.c_permission_action = :action
                or (:action = 'read' and rp.c_permission_action = 'write'))
        union all
        select sb.c_scope_type, jsonb_build_object('value', sb.c_scope_value),
               null, null, sb.c_principal_type
          from t_sys_acl_scope_binding sb
         where sb.c_principal_type = 'user'
           and sb.c_principal_id = :user_id
           and coalesce(sb.b_enabled, true) = true
           and sb.c_scope_type = 'all'
    """), {'user_id': user_id, 'code': permission_code, 'action': action}).mappings().all()
    return [dict(row) for row in rows]


def has_permission(db, user_id: str, permission_code: str, action: str = 'write') -> bool:
    """Check a permission using all currently enabled roles.

    A write grant also satisfies read access, which keeps existing read-only
    endpoints compatible with the older ACL that only stored write grants.
    """
    from sqlalchemy import text

    return bool(db.execute(text("""
        select 1
          from t_sys_acl_user_role ur
          join t_sys_base_role r on r.c_role_id = ur.c_role_id
          join t_sys_acl_role_permission rp on rp.c_role_id = r.c_role_id
         where ur.c_user_id = :user_id
           and coalesce(ur.b_enabled, true) = true
           and coalesce(r.b_enabled, true) = true
           and rp.c_permission_code = :code
           and (rp.c_permission_action = :action
                or (:action = 'read' and rp.c_permission_action = 'write'))
         limit 1
    """), {'user_id': user_id, 'code': permission_code, 'action': action}).scalar())


def scope_allows(db, user_id: str, permission_code: str, *, action: str = 'read',
                 scope_type: str = 'all', scope_value: str | None = None,
                 owner_id: str | None = None) -> bool:
    """Evaluate a resolved data scope for one business row.

    ``scope_type`` is the row dimension (customer/workshop/interface/business/
    self).  ``all`` grants access.  For ``self`` the row owner must be the
    caller; customer/workshop/interface values must match a configured value.
    """
    if not has_permission(db, user_id, permission_code, action):
        return False
    grants = get_scope_types(db, user_id, permission_code, action)
    if not grants:
        return False
    from sqlalchemy import text
    bindings = db.execute(text("""
        select c_scope_type, c_scope_value
          from t_sys_acl_scope_binding
         where coalesce(b_enabled, true) = true
           and ((c_principal_type='user' and c_principal_id=:user_id)
             or (c_principal_type='role' and c_principal_id in
               (select c_role_id from t_sys_acl_user_role
                 where c_user_id=:user_id and coalesce(b_enabled,true)=true)))
    """), {'user_id': user_id}).mappings().all()
    allowed_values = {(r['c_scope_type'], str(r['c_scope_value'])) for r in bindings}
    for grant in grants:
        grant_type = grant.get('c_scope_type') or 'all'
        if grant_type == 'all' or scope_type == 'all':
            return True
        if grant_type == 'business' and scope_type in ('business', 'customer', 'workshop', 'interface'):
            return True
        if grant_type == 'self' and owner_id and owner_id == user_id:
            return True
        if grant_type == scope_type:
            config = grant.get('j_scope_config') or {}
            configured = config.get('values') if isinstance(config, dict) else None
            if configured and scope_value is not None and str(scope_value) in {str(v) for v in configured}:
                return True
            if scope_value is not None and (grant_type, str(scope_value)) in allowed_values:
                return True
            if (grant_type, '*') in allowed_values:
                return True
    return False


def apply_customer_scope(db, user_id: str, permission_code: str, *, action: str = 'read',
                         column: str = 'c_customer_id') -> tuple[str, dict[str, Any]]:
    """Return a safe SQL predicate and parameters for customer-scoped reads."""
    # The predicate is intentionally parameterized; callers append it to a
    # trusted SQL statement and never interpolate a user supplied column.
    grants = get_scope_types(db, user_id, permission_code, action)
    if any((g.get('c_scope_type') or 'all') == 'all' for g in grants):
        return '1=1', {}
    if any((g.get('c_scope_type') or 'all') == 'business' for g in grants):
        return '1=1', {}
    values: list[str] = []
    for grant in grants:
        config = grant.get('j_scope_config') or {}
        if isinstance(config, dict) and config.get('values'):
            values.extend(str(v) for v in config['values'])
    from sqlalchemy import text
    rows = db.execute(text("""
        select c_scope_value from t_sys_acl_scope_binding
         where c_scope_type='customer' and coalesce(b_enabled,true)=true
           and ((c_principal_type='user' and c_principal_id=:user_id)
             or c_principal_type='role' and c_principal_id in
               (select c_role_id from t_sys_acl_user_role where c_user_id=:user_id and coalesce(b_enabled,true)=true))
    """), {'user_id': user_id}).scalars().all()
    values.extend(str(v) for v in rows)
    if '*' in values:
        return '1=1', {}
    if not values:
        return '1=0', {}
    params = {f'customer_scope_{i}': value for i, value in enumerate(sorted(set(values)))}
    return f"{column} in ({', '.join(':'+key for key in params)})", params


def apply_workshop_scope(db, user_id: str, permission_code: str, *, action: str = 'read',
                         column: str = 'c_workshop_code') -> tuple[str, dict[str, Any]]:
    return _apply_dimension_scope(db, user_id, permission_code, 'workshop', column, action)


def apply_interface_scope(db, user_id: str, permission_code: str, *, action: str = 'read',
                          column: str = 'c_interface_no') -> tuple[str, dict[str, Any]]:
    return _apply_dimension_scope(db, user_id, permission_code, 'interface', column, action)


def _apply_dimension_scope(db, user_id: str, permission_code: str, dimension: str,
                           column: str, action: str) -> tuple[str, dict[str, Any]]:
    grants = get_scope_types(db, user_id, permission_code, action)
    if any((g.get('c_scope_type') or 'all') == 'all' for g in grants):
        return '1=1', {}
    if dimension == 'workshop' and any((g.get('c_scope_type') or 'all') == 'business' for g in grants):
        return '1=1', {}
    from sqlalchemy import text
    rows = db.execute(text("""
        select c_scope_value from t_sys_acl_scope_binding
         where c_scope_type=:dimension and coalesce(b_enabled,true)=true
           and ((c_principal_type='user' and c_principal_id=:user_id)
             or c_principal_type='role' and c_principal_id in
               (select c_role_id from t_sys_acl_user_role where c_user_id=:user_id and coalesce(b_enabled,true)=true))
    """), {'user_id': user_id, 'dimension': dimension}).scalars().all()
    values = [str(v) for v in rows]
    if '*' in values:
        return '1=1', {}
    if not values:
        return '1=0', {}
    params = {f'{dimension}_scope_{i}': value for i, value in enumerate(sorted(set(values)))}
    return f"{column} in ({', '.join(':'+key for key in params)})", params


def require_permission(permission_code: str, action: str = "write"):
    def dependency(user=Depends(get_current_user)):
        # Tokens issued from the environment-backed external account are
        # limited to the published read permissions.
        # Database ACLs remain the second authorization gate below.
        if user.get('access_mode') == 'external_read' and (
            permission_code not in EXTERNAL_READ_PERMISSIONS or action != 'read'
        ):
            raise HTTPException(status_code=403, detail={
                'code': 'EXTERNAL_READ_ONLY',
                'message': '外部只读账号仅可读取排产结果和设备能力',
            })
        from app.db.session import SessionLocal
        from sqlalchemy import text
        with SessionLocal() as db:
            allowed = has_permission(db, user['sub'], permission_code, action)
        if not allowed:
            raise HTTPException(status_code=403, detail={'code': 'PERMISSION_DENIED', 'message': f'缺少权限：{permission_code}'})
        return user
    return dependency


def require_any_permission(*permission_codes: str, action: str = 'read'):
    """FastAPI dependency for endpoints supporting a compatibility permission."""
    def dependency(user=Depends(get_current_user)):
        eligible_codes = permission_codes
        if user.get('access_mode') == 'external_read':
            eligible_codes = [code for code in permission_codes if code in EXTERNAL_READ_PERMISSIONS]
            if action != 'read' or not eligible_codes:
                raise HTTPException(status_code=403, detail={
                    'code': 'EXTERNAL_READ_ONLY',
                    'message': '外部只读账号仅可读取排产结果和设备能力',
                })
        from app.db.session import SessionLocal
        with SessionLocal() as db:
            if not any(has_permission(db, user['sub'], code, action) for code in eligible_codes):
                raise HTTPException(status_code=403, detail={'code': 'PERMISSION_DENIED', 'message': f'缺少权限：{" / ".join(permission_codes)}'})
        return user
    return dependency
