import asyncio, os, database, services, sqlite3

from dotenv import load_dotenv
from starlette.responses import HTMLResponse

from auth import create_token, verify_token
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse

from schemas import AskRequest, LoginRequest, KeyIn
import uuid
from logger import logger, set_request_id

from fastapi import FastAPI, Request, Header, HTTPException, Response


load_dotenv()

database.init_db()

app = FastAPI()
database.init_access_keys()

import time
from collections import defaultdict, deque
import threading
_lock = threading.Lock()

_hits = defaultdict(deque)  # {ip: [时间戳, 时间戳, ...]}
LIMIT = 10  # 每个 IP 每分钟最多 10 次
WINDOW = 60  # 时间窗 60 秒


def rate_limited(ip: str) -> bool:
    now = time.time()
    with _lock:
        q = _hits[ip]
        while q and now - q[0] > WINDOW:
            q.popleft()
        if len(q) >= LIMIT:
            return True
        q.append(now)
        return False


API_TOKEN = os.getenv("API_TOKEN", "")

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
    return resp

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(f"未捕获异常 | 路径={request.url.path} | 类型={type(exc).__name__} | 详情={exc}")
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
    except Exception as e:
        err = str(e)[:200]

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
def login(body:LoginRequest):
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


@app.post("/ask_ai_stream")
async def ask_ai_stream(
    request: AskRequest,
    http_req: Request,
    authorization: str = Header(default=""),
) -> JSONResponse:

    # 票可以从两个地方来：请求头 Bearer（老前端），或 httponly cookie（/login 和 /auth/key 都会种）
    bearer = authorization[7:] if authorization.startswith("Bearer ") else ""
    token = bearer or http_req.cookies.get("token", "")

    if not verify_token(token):
        raise HTTPException(status_code=401, detail="未授权或登录已过期")

    if rate_limited(http_req.client.host):
        raise HTTPException(status_code=429, detail="请求太频繁，歇一分钟再来")

    logger.info(f"收到请求！用户ID: {request.session_id}, 问题是: {request.question[:50]}")


    user_id = request.session_id
    database.save_user_message(user_id, "user", request.question)
    rows = database.get_all_messages(user_id)

    async def gen():
        buf = []
        try:
            for attempt in range(2):
                produced = False
                try:
                    async for chunk in services.ask_llm_stream(request.question, rows, request.session_id):
                        produced = True
                        buf.append(chunk)
                        yield chunk
                    return
                except Exception as e:
                    if produced:
                        logger .error(f"流式中途断开：{e}")
                        raise
                    if attempt == 1:
                        raise
                    logger.warning(f"第{attempt+1} 次失败，1秒后重试：{e}")
                    await asyncio.sleep(1)
        finally:
            if buf:
                database.save_ai_message(user_id, "assistant", "".join(buf))

    return StreamingResponse(gen(), media_type="text/plain; charset=utf-8")

    reply = services.ask_llm(request.question, rows, request.session_id)

    logger.info(reply)


    database.save_ai_message(user_id,"assistant", reply)



    return {"reply": reply, "history": rows}













