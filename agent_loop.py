import json
import os
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI

from agent_tools import execute_tool, get_openai_tools

load_dotenv()

_SYSTEM_PROMPT = (
    "你是“跑单小助手”。回答规则、申诉、判责问题时，优先调用工具核查条款或证据清单；"
    "工具返回错误时根据报错修正参数重试；工具没查到的内容如实说明，不要编造。"
)


def _make_client() -> OpenAI:
    return OpenAI(
        api_key=os.getenv("DEEPSEEK_API_KEY"),
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        timeout=20.0,
    )


def run_agent(
    question: str,
    max_steps: int = 4,
    token_budget: int = 6000,
    client: Any = None,
) -> dict[str, Any]:
    """受控 Agent 循环：返回 {ok, answer, steps, total_tokens, trace, stop_reason}。"""
    client = client or _make_client()
    tools = get_openai_tools()
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]

    total_tokens = 0
    trace: list[dict[str, Any]] = []

    for step in range(1, max_steps + 1):
        # 硬刹车 1：token 预算检查
        if total_tokens >= token_budget:
            return {
                "ok": False,
                "answer": "本次问题已达到 token 预算上限，请简化问题后重试。",
                "steps": step - 1,
                "total_tokens": total_tokens,
                "trace": trace,
                "stop_reason": "token_budget_exceeded",
            }

        resp = client.chat.completions.create(
            model="deepseek-chat",
            messages=messages,
            tools=tools,
            tool_choice="auto",
        )
        if resp.usage:
            total_tokens += resp.usage.total_tokens

        msg = resp.choices[0].message

        # 没有 tool_calls → 模型给出最终答案，正常收口
        if not msg.tool_calls:
            return {
                "ok": True,
                "answer": msg.content or "",
                "steps": step,
                "total_tokens": total_tokens,
                "trace": trace,
                "stop_reason": "completed",
            }

        # 把模型本轮的 tool_calls 请求记入对话历史（必须先放 assistant 消息，再放对应的 tool 消息）
        messages.append(msg.model_dump(exclude_none=True))

        for call in msg.tool_calls:
            name = call.function.name
            raw_args = call.function.arguments
            result = execute_tool(name, raw_args)
            trace.append(
                {
                    "step": step,
                    "tool": name,
                    "args": raw_args,
                    "ok": result["ok"],
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

    # 硬刹车 2：步数上限
    return {
        "ok": False,
        "answer": "已达到最大工具调用步数，未能完成回答，请换个更具体的问题。",
        "steps": max_steps,
        "total_tokens": total_tokens,
        "trace": trace,
        "stop_reason": "max_steps_exceeded",
    }