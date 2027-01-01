"""注册四个工具，将参数模型转换为模型可用的 JSON Schema，校验输入、限制执行时间并分离前端曲线和模型摘要。"""

import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

import circuit_tools as circuit

MAX_OUTPUT_CHARS = 2000


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Any], Any]
    read_only: bool = True
    timeout_s: float = 5.0


TOOLS: dict[str, ToolSpec] = {
    "search_knowledge": ToolSpec("search_knowledge", "检索电阻、频响与运放自编笔记，返回来源和小节",
                                 circuit.SearchArgs, circuit.search_knowledge),
    "list_templates": ToolSpec("list_templates", "列出可仿真的电路模板、输入参数和单位",
                               circuit.ListArgs, circuit.list_templates),
    "validate_circuit": ToolSpec("validate_circuit", "校验 CircuitSpec 或模板参数和接线",
                                 circuit.CircuitArgs, circuit.validate_circuit),
    "simulate_circuit": ToolSpec("simulate_circuit", "仿真给定电路。RC 设计先 ideal 再 e24。只引用 display",
                                 circuit.CircuitArgs, circuit.simulate),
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


def _bound(value: str) -> str:
    suffix = "…(truncated)"
    return value if len(value) <= MAX_OUTPUT_CHARS else value[:MAX_OUTPUT_CHARS-len(suffix)] + suffix


def execute_tool(name: str, raw_args: dict[str, Any] | str, *, artifacts: list | None = None) -> dict[str, Any]:
    spec = TOOLS.get(name)
    if spec is None:
        return {"ok": False, "error": _bound(f"unknown tool: {name}")}

    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            return {"ok": False, "error": f"invalid json arguments: {exc}"}

    try:
        parsed = spec.args_model.model_validate(raw_args)
    except ValidationError as exc:
        return {"ok": False, "error": _bound(f"invalid arguments: {exc.errors(include_input=False)}")}

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(spec.handler, parsed)
    try:
        result = future.result(timeout=spec.timeout_s)
    except FuturesTimeoutError:
        return {"ok": False, "error": f"tool timeout after {spec.timeout_s}s"}
    except ValidationError as exc:
        return {"ok": False, "error": _bound(str(exc.errors(include_input=False)))}
    except Exception as exc:
        return {"ok": False, "error": _bound(f"tool execution error: {exc}")}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # 只在请求方显式提供的容器中保留图形数据，禁止它进入工具返回值和历史。
    if isinstance(result, circuit.Simulation):
        if artifacts is not None:
            artifacts.append(result.frontend)
        result = result.summary
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    return {"ok": True, "data": _bound(text)}
