import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError

MAX_OUTPUT_CHARS = 2000


class SearchRulesArgs(BaseModel):
    query: str = Field(min_length=1, max_length=200, description="要检索的跑单/申诉/判责问题关键词")
    top_k: int = Field(default=3, ge=1, le=5, description="返回的条款数量，1到5之间")


class AppealCheckArgs(BaseModel):
    category: Literal["timeout", "unreachable", "deduction", "ban"] = Field(
        description="申诉类型：timeout超时 / unreachable联系不上顾客 / deduction扣款 / ban封号"
    )


def _tool_search_rules(args: SearchRulesArgs) -> str:
    # 放函数里面延迟导入，避免以后 services.py 导入 agent_tools.py 时循环导入，
    # 也能让离线单测不依赖 embedding 客户端初始化
    from services import get_rule_content, pick_chunks

    chunks = get_rule_content()
    hits = pick_chunks(args.query, chunks, top_n=args.top_k)
    if isinstance(hits, list):
        return "\n\n".join(str(h) for h in hits)
    return str(hits)


_CHECKLISTS: dict[str, list[str]] = {
    "timeout": ["订单详情截图（含预计送达时间）", "商家出餐慢/路况照片", "与顾客或站长沟通记录"],
    "unreachable": ["App 内多次拨号通话记录", "短信/聊天记录截图", "及时上报“联系不上顾客”的记录"],
    "deduction": ["扣款明细截图", "对应订单时间线与轨迹", "相关聊天或现场凭证"],
    "ban": ["违规/处罚通知截图", "服务分变动记录", "对应历史订单申诉证据"],
}


def _tool_get_appeal_checklist(args: AppealCheckArgs) -> str:
    items = _CHECKLISTS[args.category]
    return "\n".join(f"- {item}" for item in items)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Any], str]
    read_only: bool = True
    timeout_s: float = 5.0


TOOLS: dict[str, ToolSpec] = {
    "search_rules": ToolSpec(
        name="search_rules",
        description="检索跑单规则、申诉流程和判责条款原文",
        args_model=SearchRulesArgs,
        handler=_tool_search_rules,
        read_only=True,
        timeout_s=5.0,
    ),
    "get_appeal_checklist": ToolSpec(
        name="get_appeal_checklist",
        description="按申诉类型返回需要留存的证据清单",
        args_model=AppealCheckArgs,
        handler=_tool_get_appeal_checklist,
        read_only=True,
        timeout_s=2.0,
    ),
}


def get_openai_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.args_model.model_json_schema(),
            },
        }
        for spec in TOOLS.values()
    ]


def execute_tool(name: str, raw_args: dict[str, Any] | str) -> dict[str, Any]:
    spec = TOOLS.get(name)
    if spec is None:
        return {"ok": False, "error": f"unknown tool: {name}"}

    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            return {"ok": False, "error": f"invalid json arguments: {exc}"}

    try:
        parsed = spec.args_model.model_validate(raw_args)
    except ValidationError as exc:
        return {"ok": False, "error": f"invalid arguments: {exc.errors()}"}

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(spec.handler, parsed)
    try:
        result = future.result(timeout=spec.timeout_s)
    except FuturesTimeoutError:
        return {"ok": False, "error": f"tool timeout after {spec.timeout_s}s"}
    except Exception as exc:
        return {"ok": False, "error": f"tool execution error: {exc}"}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    text = str(result)
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + "\n...(truncated)"
    return {"ok": True, "data": text}
