"""提供工作台资源、提问和滑杆重算接口。提问校验会话归属并保存问答，重算单独限流且不写对话。"""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from agent_loop import run_agent
from agent_tools import execute_tool
from circuit_tools import CircuitArgs

ASSETS = Path(__file__).parent / "static"


class CircuitQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=600)
    session_id: str = Field(min_length=1, max_length=128)


def circuit_router(require_owner, rate_limit, store):
    router = APIRouter(prefix="/circuit")

    @router.get("/ui.css", include_in_schema=False)
    def styles():
        return FileResponse(ASSETS / "circuit.css", media_type="text/css")

    @router.get("/ui.js", include_in_schema=False)
    def scripts():
        return FileResponse(ASSETS / "circuit.js", media_type="text/javascript")

    def check_rate(bucket):
        limited, retry, _, reset = rate_limit(bucket)
        if limited:
            raise HTTPException(429, "操作过于频繁，请稍后再试", headers={
                "Retry-After": str(retry), "X-RateLimit-Reset": str(reset),
                "X-RateLimit-Remaining": "0",
            })

    @router.post("/simulate")
    def recalculate(request: Request, body: CircuitArgs):
        owner = require_owner(request)
        check_rate("circuit-preview:" + owner)
        artifacts = []
        result = execute_tool("simulate_circuit", body.model_dump(exclude_none=True), artifacts=artifacts)
        if not result["ok"]:
            raise HTTPException(422, result["error"])
        return artifacts[0]

    @router.post("/ask")
    def ask(request: Request, body: CircuitQuestion):
        owner = require_owner(request)
        sid = body.session_id
        if not store.get_session_owned(sid, owner):
            raise HTTPException(404, "会话不存在")
        check_rate("user:" + owner)
        try:
            reply = run_agent(body.question)
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(503, "模型暂时不可用，仍可使用右侧的电路模板。") from exc
        if not store.save_turn(sid, owner, body.question, reply["answer"]):
            raise HTTPException(404, "会话已关闭")
        return reply

    return router
