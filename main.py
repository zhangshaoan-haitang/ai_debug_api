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
import math
import threading
_lock = threading.Lock()

# 限流：按【鉴权用户】分桶，不是按 IP / session_id / 原始 token 字符串。
# 桶 key = 验签后 token 里的 sub（/login 签的是 "web-user"，邀请码 /auth/key 签的是 "key:<label>"）：
# 同一用户重新登录拿新 token、换 IP、换 session_id、带不带 X-Forwarded-For，都还是同一个桶。
_hits = {}  # {用户: deque([monotonic 时间戳, ...])}，单进程内存计数（多 worker 会各算各的 → N×LIMIT）
LIMIT = 10  # 每个用户每分钟最多 10 次（10 次 / WINDOW 秒，滑动窗口）
WINDOW = 60  # 时间窗 60 秒（滑动窗口）
_last_sweep = 0.0


def _prune(q, now: float) -> None:
    """弹出已经滑出窗口的时间戳（严格大于 WINDOW 才算过期）。"""
    while q and now - q[0] > WINDOW:
        q.popleft()


def _sweep_expired(now: float) -> None:
    """清理整桶都已过期（或空）的用户 key，避免字典随历史用户数一直变大。"""
    stale = [k for k, q in _hits.items() if not q or now - q[-1] > WINDOW]
    for k in stale:
        _hits.pop(k, None)


def rate_limit_hit(user: str) -> tuple:
    """记一次请求并判断是否超限。

    返回 (limited, retry_after, remaining, reset)：
    - limited=True 表示这次被拒，这次不计入窗口；
    - retry_after：滑动窗口下最早那条记录滑出窗口还需多少秒（整数，向上取整，至少 1）；
    - remaining：本窗口内还剩多少次；
    - reset：距窗口里最早一条滑出的秒数（向上取整）。
    计时用 time.monotonic()，不受系统墙钟回拨影响；过期空桶会被清理，字典不会随用户数无限变大。
    """
    global _last_sweep
    now = time.monotonic()
    with _lock:
        if now - _last_sweep > WINDOW:   # 每过一个窗口顺手扫一次过期空 key
            _sweep_expired(now)
            _last_sweep = now
        q = _hits.get(user)
        if q is None:
            q = deque()
            _hits[user] = q
        _prune(q, now)
        if len(q) >= LIMIT:
            # 窗口满：这次不计入，只给出最早一条滑出窗口还需的秒数
            wait = max(1, int(math.ceil(WINDOW - (now - q[0]))))
            return True, wait, 0, wait
        q.append(now)
        reset = int(math.ceil(max(0.0, WINDOW - (now - q[0]))))
        return False, 0, LIMIT - len(q), reset


def rate_limited(user: str) -> bool:
    """兼容旧调用：只返回是否被限（内部按用户桶计数）。"""
    limited, _retry, _remaining, _reset = rate_limit_hit(user)
    return limited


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

    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="未授权或登录已过期")

    # 限流按【鉴权后的用户】分桶：用 token 里验签过的 sub（同一个用户换 token / 换 IP / 换 session_id 都是同一个桶）。
    # 不按 IP（client.host / X-Forwarded-For），不按 session_id，也不按会过期的原始 token 字符串；
    # 验签失败已在上面 401 返回，不会进任何用户桶。
    rl_user = "user:" + str(payload.get("sub"))
    limited, retry_after, remaining, reset = rate_limit_hit(rl_user)
    if limited:
        raise HTTPException(
            status_code=429,
            detail="请求太频繁，歇一分钟再来",
            headers={
                "Retry-After": str(retry_after),           # 最早一条记录滑出窗口还需的整数秒
                "X-RateLimit-Limit": str(LIMIT),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(reset),
            },
        )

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













