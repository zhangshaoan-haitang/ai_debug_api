"""FastAPI 正式入口。初始化数据库和邀请鉴权，提供健康检查及会话 CRUD，把电路请求交给带归属校验和限流的路由。"""

import os
import sqlite3
import time
import uuid

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

load_dotenv()

import database
from auth import create_token, verify_token
from circuit_web import circuit_router
from logger import logger, set_request_id
from ratelimit import rate_limit_hit_redis

database.init_db()
database.init_sessions()
database.init_access_keys()
app = FastAPI(title="电路小助手")


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=512)


class KeyIn(BaseModel):
    pw: str = Field(min_length=1, max_length=512)


@app.middleware("http")
async def access_log(request, call_next):
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:8]
    set_request_id(rid)
    t0 = time.perf_counter()

    try:
        resp = await call_next(request)
    except Exception:
        cost = (time.perf_counter() - t0) * 1000
        logger.error("REQ %s %s -> 500 %.0fms", request.method, request.url.path, cost)
        raise

    cost = (time.perf_counter() - t0) * 1000
    line = "REQ %s %s -> %d %.0fms" % (
        request.method, request.url.path, resp.status_code, cost
    )
    if cost > 1000:
        logger.warning(line + " SLOW")
    else:
        logger.info(line)

    resp.headers["X-Request-ID"] = rid
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    return resp

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(f"未捕获异常 | 路径={request.url.path} | 类型={type(exc).__name__}")
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部出错了，请稍后再试"},
    )


@app.get("/")
def get_index(request: Request, pw: str = ""):
    # 1 已有有效 cookie：直接进
    if verify_token(request.cookies.get("token")):
        return FileResponse("index.html")

    # 2 带了邀请码：必须库里真有这把 key 且没过期/没吊销，才把页面发下去
    #   （只查不消耗次数，真正消耗发生在 POST /auth/key）
    if pw and database.key_is_valid(pw):
        return FileResponse("index.html")

    # 3 其它情况一律 403，?pw=随便写什么都进不来
    return HTMLResponse(
        "<h1>403 无权限</h1><p>请使用邀请链接进入</p>",
        status_code=403,
    )

START_TS = time.time()
@app.get("/health")
def health(response: Response):
    """真探活：打开一次 SQLite 并查询，失败返回 503。"""
    db_ok = False
    err = None
    t0 = time.time()

    try:
        conn = sqlite3.connect(database.DB_NAME, timeout=2)
        try:
            conn.execute("SELECT 1").fetchone()
            n = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
            ).fetchone()[0]
        finally:
            conn.close()
        db_ok = n > 0
        if not db_ok:
            err = "db has no table"
    except sqlite3.Error:
        err = "storage unavailable"

    latency_ms = round((time.time() - t0) * 1000, 1)
    body = {
        "ok": db_ok,
        "db": db_ok,
        "uptime_s": int(time.time() - START_TS),
        "db_latency_ms": latency_ms,
    }
    if err:
        body["error"] = err

    response.status_code = 200 if db_ok else 503
    return body


APP_PASSWORD = os.getenv("APP_PASSWORD", "")
GUEST_PASSWORD = os.getenv("GUEST_PASSWORD", "")


@app.post("/login")
def login(body: LoginRequest):
    allowed = {p for p in (APP_PASSWORD, GUEST_PASSWORD) if p}
    if not allowed or body.password not in allowed:
        raise HTTPException(status_code=401, detail="密码错误")

    token = create_token("web-user")
    resp = JSONResponse({"token": token})
    resp.set_cookie("token", token, httponly=True, samesite="lax", max_age=7 * 86400)
    return resp


@app.post("/auth/key")
def auth_by_key(body: KeyIn):
    row = database.check_key(body.pw)
    if not row:
        resp = JSONResponse({"detail": "链接无效或已过期"}, status_code=401)
        resp.delete_cookie("token")  # ← 顺手把旧 cookie 也废掉
        return resp

    token = create_token("key:" + str(row["label"]))
    resp = JSONResponse({"token": token, "label": row["label"]})
    resp.set_cookie("token", token, httponly=True, samesite="lax", max_age=7 * 86400)
    return resp


class SessionTitleIn(BaseModel):
    title: str = Field(default="新对话", min_length=1, max_length=50)


def _require_owner_id(request: Request) -> str:
    """只从已验签的 JWT sub 取 owner_id，支持 Cookie 和 Bearer 两种方式。"""
    token = request.cookies.get("token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    payload = verify_token(token) if token else None
    if not payload or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return str(payload["sub"])


app.include_router(circuit_router(_require_owner_id, rate_limit_hit_redis, database))


@app.post("/sessions", status_code=201)
def api_create_session(request: Request, body: SessionTitleIn | None = None):
    owner_id = _require_owner_id(request)
    title = body.title if body else "新对话"
    return database.create_session(owner_id, title)


@app.get("/sessions")
def api_list_sessions(request: Request):
    owner_id = _require_owner_id(request)
    return {"sessions": database.list_sessions(owner_id)}


@app.get("/sessions/{session_id}/messages")
def api_get_session_messages(session_id: str, request: Request):
    owner_id = _require_owner_id(request)
    sess = database.get_session_owned(session_id, owner_id)
    if not sess:
        raise HTTPException(status_code=404, detail="会话不存在")
    rows = database.get_all_messages(session_id)
    return {"session": sess, "messages": [{"role": r, "content": c} for r, c in rows]}


@app.patch("/sessions/{session_id}")
def api_rename_session(session_id: str, body: SessionTitleIn, request: Request):
    owner_id = _require_owner_id(request)
    if not database.rename_session(session_id, owner_id, body.title):
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"ok": True}


@app.delete("/sessions/{session_id}")
def api_delete_session(session_id: str, request: Request):
    owner_id = _require_owner_id(request)
    if not database.delete_session(session_id, owner_id):
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"ok": True}
