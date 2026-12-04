from fastapi import APIRouter, Depends, Header
import secrets
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.schemas.api import LoginRequest
from app.security import EXTERNAL_READ_PERMISSIONS, get_scope_types, issue_token, verify_password, get_user_roles, get_current_user
from app.config.settings import get_settings
import hashlib

router = APIRouter(prefix='/auth', tags=['auth'])

@router.post('/login')
def login(body: LoginRequest, db: Session = Depends(get_db)):
    settings = get_settings()
    row = db.execute(text("""
        select u.c_user_id,u.c_username,u.c_display_name,u.c_user_status,u.c_password_hash
          from t_sys_base_user u
         where u.c_username=:u and coalesce(u.b_enabled,true)=true
         limit 1
    """), {'u': body.username}).mappings().first()
    external_read = bool(
        settings.external_read_enabled
        and settings.external_read_username
        and settings.external_read_password.get_secret_value()
        and secrets.compare_digest(body.username, settings.external_read_username)
        and secrets.compare_digest(body.password, settings.external_read_password.get_secret_value())
    )
    password_valid = bool(row and verify_password(body.password, row['c_password_hash']))
    # The environment-backed account still resolves to the matching active DB
    # user, so disabling that user immediately revokes the external account.
    if not row or row['c_user_status'] != 'active' or not (password_valid or external_read):
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail={'code':'AUTH_FAILED','message':'账号或密码错误'})
    roles = get_user_roles(db, row['c_user_id'])
    role_codes = [role['c_role_code'] for role in roles]
    # c_role_code remains for old clients. Authorization never trusts it and
    # resolves the complete role set from the database on each request.
    primary_role = role_codes[0] if role_codes else 'readonly'
    token = issue_token(
        row['c_user_id'], primary_role, role_codes,
        access_mode='external_read' if external_read else None,
    )
    user = {key: row[key] for key in ('c_user_id','c_username','c_display_name','c_user_status')}
    user.update({'c_role_code': primary_role, 'roles': role_codes,
                 'accessMode': 'external_read' if external_read else 'normal'})
    return {'accessToken': token, 'tokenType': 'bearer', 'user': user}

@router.post('/logout')
def logout(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    if authorization and authorization.lower().startswith('bearer '):
        token=authorization.split(' ',1)[1]
        db.execute(text('insert into t_sys_auth_revoked_token(c_token_hash,c_user_id) values(:hash,:user) on conflict(c_token_hash) do nothing'),{'hash':hashlib.sha256(token.encode()).hexdigest(),'user':None}); db.commit()
    return {'status': 'ok', 'revoked': bool(authorization)}


@router.get('/me/permissions')
def current_permissions(user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Return the caller's effective permissions for UI gating.

    This endpoint is informational for the client; every business endpoint
    still performs its own database-backed authorization check.
    """
    if user.get('access_mode') == 'external_read':
        permissions = {}
        for code in EXTERNAL_READ_PERMISSIONS:
            grants = get_scope_types(db, user['sub'], code)
            if any(grant['c_role_id'] for grant in grants):
                permissions[code] = {'actions': ['read'], 'scopes': sorted({grant['c_scope_type'] for grant in grants}),
                                     'roles': ['external_read']}
        return {
            'userId': user['sub'],
            'roles': [{'c_role_code': 'external_read', 'c_role_name': '外部只读账号'}],
            'permissions': permissions,
            'scopeBindings': [],
        }
    roles = get_user_roles(db, user['sub'])
    rows = db.execute(text('''select rp.c_permission_code,rp.c_permission_action,
        rp.c_scope_type,rp.j_scope_config,r.c_role_code
        from t_sys_acl_user_role ur
        join t_sys_base_role r on r.c_role_id=ur.c_role_id
        join t_sys_acl_role_permission rp on rp.c_role_id=r.c_role_id
        where ur.c_user_id=:user and coalesce(ur.b_enabled,true)=true
          and coalesce(r.b_enabled,true)=true
        order by rp.c_permission_code,rp.c_permission_action'''), {'user': user['sub']}).mappings().all()
    permissions = {}
    for row in rows:
        code = row['c_permission_code']
        item = permissions.setdefault(code, {'actions': [], 'scopes': [], 'roles': []})
        if row['c_permission_action'] not in item['actions']:
            item['actions'].append(row['c_permission_action'])
        if row['c_scope_type'] not in item['scopes']:
            item['scopes'].append(row['c_scope_type'])
        if row['c_scope_type']=='workshop':
            values=(row['j_scope_config'] or {}).get('values') or []
            item['workshops']=sorted(set(item.get('workshops',[]))|set(values))
        if row['c_role_code'] not in item['roles']:
            item['roles'].append(row['c_role_code'])
    scope_rows = db.execute(text('''select c_scope_type,c_scope_value,c_principal_type,c_principal_id
        from t_sys_acl_scope_binding where coalesce(b_enabled,true)=true and
        ((c_principal_type='user' and c_principal_id=:user) or
         (c_principal_type='role' and c_principal_id in
          (select c_role_id from t_sys_acl_user_role where c_user_id=:user and coalesce(b_enabled,true)=true)))
        order by c_scope_type,c_scope_value'''), {'user': user['sub']}).mappings().all()
    return {'userId': user['sub'], 'roles': roles, 'permissions': permissions,
            'scopeBindings': [dict(row) for row in scope_rows]}
