"""Role, user and permission administration endpoints.

The UI uses these endpoints for the five-column permission matrix.  Every
mutation is protected by the existing ACL and is recorded in the operation
log so that an administrator can trace who changed an authorization.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.security import get_current_user, require_permission, get_user_roles
from app.services.ids import new_id

router = APIRouter(prefix="/aps", tags=["access-control"])


def _json(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _audit(db: Session, user_id: str, action: str, business_type: str,
           business_id: str | None, before: Any = None, after: Any = None) -> None:
    db.execute(text("""
        insert into t_aud_log_operation_log
          (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,
           j_before_data,j_after_data,c_result_status)
        values (:log,:operator,:action,:type,:id,cast(:before as jsonb),cast(:after as jsonb),'success')
    """), {
        "log": new_id("audit"), "operator": user_id, "action": action,
        "type": business_type, "id": business_id,
        "before": _json(before) if before is not None else None,
        "after": _json(after) if after is not None else None,
    })


def _hash_password(password: str) -> str:
    if not password or len(password) < 6:
        raise HTTPException(422, detail={"code": "PASSWORD_TOO_SHORT", "message": "密码至少需要 6 位"})
    salt = os.urandom(16)
    rounds = 240000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    enc = lambda value: base64.urlsafe_b64encode(value).decode().rstrip("=")
    return f"pbkdf2$sha256${rounds}${enc(salt)}${enc(digest)}"


def _role(db: Session, role_id: str):
    row = db.execute(text("select * from t_sys_base_role where c_role_id=:id or c_role_code=:id limit 1"), {"id": role_id}).mappings().first()
    if not row:
        raise HTTPException(404, detail={"code": "ROLE_NOT_FOUND", "message": "角色不存在"})
    return row


def _user(db: Session, user_id: str):
    row = db.execute(text("select * from t_sys_base_user where c_user_id=:id or c_username=:id limit 1"), {"id": user_id}).mappings().first()
    if not row:
        raise HTTPException(404, detail={"code": "USER_NOT_FOUND", "message": "用户不存在"})
    return row


@router.get("/permissions/catalog")
def permission_catalog(db: Session = Depends(get_db), user=Depends(require_permission("PERMISSION_MANAGE", "read"))):
    rows = db.execute(text("""
        select c_permission_code,c_permission_name,c_module,c_resource,c_default_action,
               c_risk_level,c_matrix_group,b_enabled,d_create_time,d_update_time
          from t_sys_acl_permission_catalog
         where coalesce(b_enabled,true)=true
         order by c_matrix_group nulls last,c_module,c_permission_code
    """)).mappings().all()
    return {"items": [dict(row) for row in rows]}


@router.get("/roles")
def roles(include_permissions: bool = Query(True), db: Session = Depends(get_db), user=Depends(require_permission("ROLE_MANAGE", "read"))):
    role_rows = db.execute(text("""
        select c_role_id,c_role_code,c_role_name,j_data_scope,b_enabled,d_create_time,d_update_time
          from t_sys_base_role order by c_role_code
    """)).mappings().all()
    items = [dict(row) for row in role_rows]
    if include_permissions and items:
        permissions = db.execute(text("""
            select c_role_id,c_permission_code,c_permission_action,c_scope_type,j_scope_config
              from t_sys_acl_role_permission order by c_permission_code,c_permission_action
        """)).mappings().all()
        grouped: dict[str, list[dict[str, Any]]] = {row["c_role_id"]: [] for row in items}
        for permission in permissions:
            grouped.setdefault(permission["c_role_id"], []).append(dict(permission))
        for item in items:
            item["permissions"] = grouped.get(item["c_role_id"], [])
    return {"items": items}


@router.post("/roles")
def create_role(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission("ROLE_MANAGE"))):
    code = str(payload.get("c_role_code") or payload.get("roleCode") or payload.get("code") or "").strip()
    name = str(payload.get("c_role_name") or payload.get("roleName") or payload.get("name") or "").strip()
    if not code or not name:
        raise HTTPException(422, detail={"code": "ROLE_FIELDS_REQUIRED", "message": "角色编码和名称不能为空"})
    role_id = str(payload.get("c_role_id") or payload.get("roleId") or new_id("role"))
    scope = payload.get("j_data_scope") or payload.get("dataScope") or {}
    try:
        db.execute(text("""
            insert into t_sys_base_role(c_role_id,c_role_code,c_role_name,j_data_scope,b_enabled)
            values (:id,:code,:name,cast(:scope as jsonb),:enabled)
        """), {"id": role_id, "code": code, "name": name, "scope": _json(scope), "enabled": bool(payload.get("b_enabled", payload.get("enabled", True)))})
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, detail={"code": "ROLE_EXISTS", "message": "角色编码已存在"}) from exc
    _audit(db, user["sub"], "ROLE_CREATE", "role", role_id, after={"roleId": role_id, "roleCode": code, "roleName": name, "dataScope": scope})
    db.commit()
    return {"roleId": role_id, "roleCode": code, "roleName": name}


@router.put("/roles/{role_id}")
def update_role(role_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission("ROLE_MANAGE"))):
    before = _role(db, role_id)
    values: dict[str, Any] = {}
    if payload.get("roleCode") is not None or payload.get("c_role_code") is not None:
        values["code"] = str(payload.get("roleCode") or payload.get("c_role_code")).strip()
    if payload.get("roleName") is not None or payload.get("c_role_name") is not None:
        values["name"] = str(payload.get("roleName") or payload.get("c_role_name")).strip()
    if payload.get("dataScope") is not None or payload.get("j_data_scope") is not None:
        values["scope"] = _json(payload.get("dataScope") if payload.get("dataScope") is not None else payload.get("j_data_scope"))
    if "enabled" in payload or "b_enabled" in payload:
        values["enabled"] = bool(payload.get("enabled", payload.get("b_enabled")))
    if not values:
        return {"roleId": before["c_role_id"], "status": "unchanged"}
    setters = []
    params: dict[str, Any] = {"id": before["c_role_id"]}
    if "code" in values: setters.append("c_role_code=:code"); params["code"] = values["code"]
    if "name" in values: setters.append("c_role_name=:name"); params["name"] = values["name"]
    if "scope" in values: setters.append("j_data_scope=cast(:scope as jsonb)"); params["scope"] = values["scope"]
    if "enabled" in values: setters.append("b_enabled=:enabled"); params["enabled"] = values["enabled"]
    setters.append("d_update_time=now()")
    try:
        db.execute(text(f"update t_sys_base_role set {', '.join(setters)} where c_role_id=:id"), params)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, detail={"code": "ROLE_EXISTS", "message": "角色编码已存在"}) from exc
    after = _role(db, before["c_role_id"])
    _audit(db, user["sub"], "ROLE_UPDATE", "role", before["c_role_id"], dict(before), dict(after))
    db.commit()
    return {"roleId": after["c_role_id"], "roleCode": after["c_role_code"], "roleName": after["c_role_name"], "status": "saved"}


@router.post("/roles/{role_id}/permissions")
def update_role_permissions(role_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission("PERMISSION_MANAGE"))):
    role = _role(db, role_id)
    entries = payload.get("permissions") if isinstance(payload.get("permissions"), list) else [payload]
    before = [dict(row) for row in db.execute(text("select c_permission_code,c_permission_action,c_scope_type,j_scope_config from t_sys_acl_role_permission where c_role_id=:id"), {"id": role["c_role_id"]}).mappings().all()]
    for item in entries:
        code = str(item.get("permissionCode") or item.get("c_permission_code") or item.get("code") or "").strip()
        if not code:
            continue
        action = str(item.get("permissionAction") or item.get("c_permission_action") or item.get("action") or "write").strip()
        scope_type = str(item.get("scopeType") or item.get("c_scope_type") or "all").strip()
        scope_config = item.get("scopeConfig") if item.get("scopeConfig") is not None else item.get("j_scope_config") or {}
        db.execute(text("""
            insert into t_sys_acl_role_permission(c_role_id,c_permission_code,c_permission_action,c_scope_type,j_scope_config)
            values (:role,:code,:action,:scope,cast(:config as jsonb))
            on conflict(c_role_id,c_permission_code,c_permission_action)
            do update set c_scope_type=excluded.c_scope_type,j_scope_config=excluded.j_scope_config
        """), {"role": role["c_role_id"], "code": code, "action": action, "scope": scope_type, "config": _json(scope_config)})
    if payload.get("replace") is True:
        keep = {(str(item.get("permissionCode") or item.get("c_permission_code") or item.get("code")), str(item.get("permissionAction") or item.get("c_permission_action") or item.get("action") or "write")) for item in entries}
        for row in before:
            if (row["c_permission_code"], row["c_permission_action"]) not in keep:
                db.execute(text("delete from t_sys_acl_role_permission where c_role_id=:role and c_permission_code=:code and c_permission_action=:action"), {"role": role["c_role_id"], "code": row["c_permission_code"], "action": row["c_permission_action"]})
    after = [dict(row) for row in db.execute(text("select c_permission_code,c_permission_action,c_scope_type,j_scope_config from t_sys_acl_role_permission where c_role_id=:id order by c_permission_code,c_permission_action"), {"id": role["c_role_id"]}).mappings().all()]
    _audit(db, user["sub"], "ROLE_PERMISSION_UPDATE", "role", role["c_role_id"], before, after)
    db.commit()
    return {"roleId": role["c_role_id"], "permissions": after}


@router.get("/users")
def users(db: Session = Depends(get_db), user=Depends(require_permission("USER_MANAGE", "read"))):
    rows = db.execute(text("""
        select c_user_id,c_username,c_display_name,c_user_status,b_enabled,d_create_time,d_update_time
          from t_sys_base_user order by c_username
    """)).mappings().all()
    items = []
    for row in rows:
        item = dict(row)
        item["roles"] = [role["c_role_code"] for role in get_user_roles(db, row["c_user_id"])]
        items.append(item)
    return {"items": items}


@router.post("/users")
def create_user(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission("USER_MANAGE"))):
    username = str(payload.get("username") or payload.get("c_username") or "").strip()
    display_name = str(payload.get("displayName") or payload.get("c_display_name") or username).strip()
    if not username:
        raise HTTPException(422, detail={"code": "USER_FIELDS_REQUIRED", "message": "用户名不能为空"})
    user_id = str(payload.get("userId") or payload.get("c_user_id") or new_id("user"))
    password_hash = _hash_password(str(payload.get("password") or ""))
    try:
        db.execute(text("""
            insert into t_sys_base_user(c_user_id,c_username,c_display_name,c_password_hash,c_user_status,b_enabled)
            values (:id,:username,:display,:password,:status,:enabled)
        """), {"id": user_id, "username": username, "display": display_name, "password": password_hash,
               "status": payload.get("status") or payload.get("c_user_status") or "active",
               "enabled": bool(payload.get("enabled", payload.get("b_enabled", True)))})
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, detail={"code": "USER_EXISTS", "message": "用户名或用户编号已存在"}) from exc
    _audit(db, user["sub"], "USER_CREATE", "user", user_id, after={"userId": user_id, "username": username, "displayName": display_name})
    db.commit()
    return {"userId": user_id, "username": username, "displayName": display_name}


@router.put("/users/{user_id}")
def update_user(user_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission("USER_MANAGE"))):
    before = _user(db, user_id)
    values: dict[str, Any] = {}
    if payload.get("displayName") is not None or payload.get("c_display_name") is not None:
        values["display"] = str(payload.get("displayName") or payload.get("c_display_name"))
    if payload.get("status") is not None or payload.get("c_user_status") is not None:
        values["status"] = str(payload.get("status") or payload.get("c_user_status"))
    if "enabled" in payload or "b_enabled" in payload:
        values["enabled"] = bool(payload.get("enabled", payload.get("b_enabled")))
    if payload.get("password"):
        values["password"] = _hash_password(str(payload["password"]))
    if not values:
        return {"userId": before["c_user_id"], "status": "unchanged"}
    setters = []; params = {"id": before["c_user_id"]}
    for key, column in (("display", "c_display_name"), ("status", "c_user_status"), ("enabled", "b_enabled"), ("password", "c_password_hash")):
        if key in values:
            setters.append(f"{column}=:{key}"); params[key] = values[key]
    setters.append("d_update_time=now()")
    db.execute(text(f"update t_sys_base_user set {', '.join(setters)} where c_user_id=:id"), params)
    after = _user(db, before["c_user_id"])
    _audit(db, user["sub"], "USER_UPDATE", "user", before["c_user_id"], dict(before), {k: v for k, v in dict(after).items() if k != "c_password_hash"})
    db.commit()
    return {"userId": after["c_user_id"], "username": after["c_username"], "displayName": after["c_display_name"], "status": "saved"}


@router.post("/users/{user_id}/roles")
def update_user_roles(user_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission("USER_MANAGE"))):
    target = _user(db, user_id)
    requested = payload.get("roleIds") or payload.get("roles") or []
    if not isinstance(requested, list):
        requested = [requested]
    role_ids = []
    for role_id in requested:
        role_ids.append(_role(db, str(role_id))["c_role_id"])
    before = [dict(row) for row in db.execute(text("select c_role_id,b_enabled from t_sys_acl_user_role where c_user_id=:id"), {"id": target["c_user_id"]}).mappings().all()]
    for role_id in role_ids:
        db.execute(text("""
            insert into t_sys_acl_user_role(c_user_id,c_role_id,b_enabled) values (:user,:role,true)
            on conflict(c_user_id,c_role_id) do update set b_enabled=true
        """), {"user": target["c_user_id"], "role": role_id})
    if payload.get("replace", True):
        db.execute(text("update t_sys_acl_user_role set b_enabled=false where c_user_id=:user and c_role_id <> all(:roles)"), {"user": target["c_user_id"], "roles": role_ids or [""]})
    after = [dict(row) for row in db.execute(text("select c_role_id,b_enabled from t_sys_acl_user_role where c_user_id=:id"), {"id": target["c_user_id"]}).mappings().all()]
    _audit(db, user["sub"], "USER_ROLE_UPDATE", "user", target["c_user_id"], before, after)
    db.commit()
    return {"userId": target["c_user_id"], "roles": [role["c_role_code"] for role in get_user_roles(db, target["c_user_id"])]}


@router.get("/permission-matrix")
def permission_matrix(db: Session = Depends(get_db), user=Depends(require_permission("PERMISSION_MANAGE", "read"))):
    role_rows = db.execute(text("select c_role_id,c_role_code,c_role_name,b_enabled,j_data_scope from t_sys_base_role order by c_role_code")).mappings().all()
    columns = [dict(row) for row in db.execute(text("""
        select c_permission_code,c_permission_name,c_module,c_resource,c_default_action,c_risk_level,c_matrix_group
          from t_sys_acl_permission_catalog where coalesce(b_enabled,true)=true
         order by c_matrix_group nulls last,c_module,c_permission_code
    """)).mappings().all()]
    permissions = db.execute(text("select c_role_id,c_permission_code,c_permission_action,c_scope_type,j_scope_config from t_sys_acl_role_permission")).mappings().all()
    matrix = []
    for role in role_rows:
        role_permissions = [dict(row) for row in permissions if row["c_role_id"] == role["c_role_id"]]
        matrix.append({"roleId": role["c_role_id"], "roleCode": role["c_role_code"], "roleName": role["c_role_name"], "permissions": role_permissions,
                       "permissionCodes": sorted({row["c_permission_code"] for row in role_permissions})})
    return {"roles": [dict(row) for row in role_rows], "columns": columns, "matrix": matrix}


@router.get("/scope-bindings")
def scope_bindings(db: Session = Depends(get_db), user=Depends(require_permission("PERMISSION_MANAGE", "read"))):
    rows = db.execute(text("""select c_binding_id,c_principal_type,c_principal_id,
        c_scope_type,c_scope_value,b_enabled,d_create_time,d_update_time
        from t_sys_acl_scope_binding order by c_principal_type,c_principal_id,c_scope_type,c_scope_value""")).mappings().all()
    return {"items": [dict(row) for row in rows]}


@router.post("/scope-bindings")
def create_scope_binding(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission("PERMISSION_MANAGE"))):
    principal_type = str(payload.get("principalType") or payload.get("c_principal_type") or "role")
    principal_id = str(payload.get("principalId") or payload.get("c_principal_id") or "").strip()
    scope_type = str(payload.get("scopeType") or payload.get("c_scope_type") or "").strip()
    scope_value = str(payload.get("scopeValue") or payload.get("c_scope_value") or "*").strip()
    if principal_type not in {"user", "role"} or not principal_id or scope_type not in {"all", "business", "self", "customer", "workshop", "interface"}:
        raise HTTPException(422, detail={"code": "SCOPE_BINDING_INVALID", "message": "主体、范围类型或范围值无效"})
    binding_id = str(payload.get("bindingId") or payload.get("c_binding_id") or new_id("scope"))
    try:
        db.execute(text("""insert into t_sys_acl_scope_binding
            (c_binding_id,c_principal_type,c_principal_id,c_scope_type,c_scope_value,b_enabled)
            values (:id,:principal_type,:principal_id,:scope_type,:scope_value,:enabled)"""), {
            "id": binding_id, "principal_type": principal_type, "principal_id": principal_id,
            "scope_type": scope_type, "scope_value": scope_value, "enabled": bool(payload.get("enabled", True)),
        })
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, detail={"code": "SCOPE_BINDING_EXISTS", "message": "范围绑定已存在"}) from exc
    _audit(db, user["sub"], "SCOPE_BINDING_CREATE", "scope", binding_id, after={"principalType": principal_type, "principalId": principal_id, "scopeType": scope_type, "scopeValue": scope_value})
    db.commit()
    return {"bindingId": binding_id, "principalType": principal_type, "principalId": principal_id, "scopeType": scope_type, "scopeValue": scope_value}


@router.delete("/scope-bindings/{binding_id}")
def delete_scope_binding(binding_id: str, db: Session = Depends(get_db), user=Depends(require_permission("PERMISSION_MANAGE"))):
    before = db.execute(text("select * from t_sys_acl_scope_binding where c_binding_id=:id"), {"id": binding_id}).mappings().first()
    if not before:
        raise HTTPException(404, detail={"code": "SCOPE_BINDING_NOT_FOUND", "message": "范围绑定不存在"})
    db.execute(text("delete from t_sys_acl_scope_binding where c_binding_id=:id"), {"id": binding_id})
    _audit(db, user["sub"], "SCOPE_BINDING_DELETE", "scope", binding_id, before=dict(before))
    db.commit()
    return {"bindingId": binding_id, "status": "deleted"}
