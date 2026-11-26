from dotenv import load_dotenv
from auth import create_token, verify_token
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import  os
import json
from datetime import datetime
from schemas import AskRequest, LoginRequest
from logger import logger
import database
import services
from fastapi import FastAPI, Request, Header, HTTPException
from fastapi.responses import JSONResponse


load_dotenv()

database.init_db()

app = FastAPI()
import time
from collections import defaultdict

_hits = defaultdict(list)  # {ip: [时间戳, 时间戳, ...]}
LIMIT = 10  # 每个 IP 每分钟最多 10 次
WINDOW = 60  # 时间窗 60 秒


def rate_limited(ip: str) -> bool:
    now = time.time()
    _hits[ip] = [t for t in _hits[ip] if now - t < WINDOW]  # 丢掉过期的
    if len(_hits[ip]) >= LIMIT:
        return True
    _hits[ip].append(now)
    return False


API_TOKEN = os.getenv("API_TOKEN", "")

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(f"未捕获异常 | 路径={request.url.path} | 类型={type(exc).__name__} | 详情={exc}")
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部出错了，请稍后再试"},
    )



@app.get("/")
def get_index():
    return FileResponse("index.html")

APP_PASSWORD = os.getenv("APP_PASSWORD", "")
GUEST_PASSWORD = os.getenv("GUEST_PASSWORD", "")

@app.post("/login")
def login(body:LoginRequest):
    allowed = {p for p in (APP_PASSWORD, GUEST_PASSWORD) if p}
    if not allowed or body.password not in allowed:
        raise HTTPException(status_code=401, detail="密码错误")
    return {"token": create_token("web-user")}

@app.post("/ask_ai")
def ask_ai(
    request: AskRequest,
    http_req: Request,
    authorization: str = Header(default=""),
) -> JSONResponse:

    ok_jwt = authorization.startswith("Bearer") and verify_token(authorization[7:])

    if not ok_jwt:
        raise HTTPException(status_code=401, detail="未授权或登录已过期")

    if rate_limited(http_req.client.host):
        raise HTTPException(status_code=429, detail="请求太频繁，歇一分钟再来")

    logger.info(f"收到请求！用户ID: {request.session_id}, 问题是: {request.question}")



    user_id = request.session_id

    logger.info(user_id)
    database.save_user_message(user_id, "user", request.question)
    rows = database.get_all_messages(user_id)

    reply = services.ask_llm(request.question, rows, request.session_id)

    logger.info(reply)


    database.save_ai_message(user_id,"assistant", reply)



    return {"reply": reply, "history": rows}













