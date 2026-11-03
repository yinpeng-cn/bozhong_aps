from fastapi import APIRouter, Depends, Header
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.schemas.api import LoginRequest
from app.security import issue_token, verify_password
import hashlib

router = APIRouter(prefix='/auth', tags=['auth'])

@router.post('/login')
def login(body: LoginRequest, db: Session = Depends(get_db)):
    row = db.execute(text("select u.c_user_id,u.c_username,u.c_display_name,u.c_user_status,u.c_password_hash,coalesce(r.c_role_code,'readonly') as c_role_code from t_sys_base_user u left join t_sys_acl_user_role ur on ur.c_user_id=u.c_user_id left join t_sys_base_role r on r.c_role_id=ur.c_role_id where u.c_username=:u and u.b_enabled=true"), {'u': body.username}).mappings().first()
    # 本地初始化环境默认管理员；生产环境必须替换为密码哈希校验。
    if not row or row['c_user_status'] != 'active' or not verify_password(body.password, row['c_password_hash']):
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail={'code':'AUTH_FAILED','message':'账号或密码错误'})
    token = issue_token(row['c_user_id'], row['c_role_code'])
    return {'accessToken': token, 'tokenType': 'bearer', 'user': {key: row[key] for key in ('c_user_id','c_username','c_display_name','c_user_status','c_role_code')}}

@router.post('/logout')
def logout(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    if authorization and authorization.lower().startswith('bearer '):
        token=authorization.split(' ',1)[1]
        db.execute(text('insert into t_sys_auth_revoked_token(c_token_hash,c_user_id) values(:hash,:user) on conflict(c_token_hash) do nothing'),{'hash':hashlib.sha256(token.encode()).hexdigest(),'user':None}); db.commit()
    return {'status': 'ok', 'revoked': bool(authorization)}
