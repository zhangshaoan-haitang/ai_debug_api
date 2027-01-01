"""执行单次受控问答。先检查适用范围与本地计划，再逐步调模型和工具，累计用量并按预算、步数或仿真完成条件停止。"""

import json
import os
import re
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI

from agent_tools import execute_tool, get_openai_tools
from circuit_dispatch import CloudFirst, ModelsUnavailable
from circuit_local import Local
from circuit_policy import (
    SYSTEM_PROMPT as _SYSTEM_PROMPT, design_plan, labelled_circuit, needs_numbers, numeric_answer,
    example_for, precheck, social_reply, validate_source,
)


def _make_client() -> OpenAI:
    load_dotenv()
    return OpenAI(
        api_key=os.getenv("DEEPSEEK_API_KEY"),
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        timeout=20.0,
        max_retries=0,  # 失败即交给本地，不等待 SDK 反复重试
    )


def run_agent(
    question: str,
    max_steps: int = 4,
    token_budget: int = 6000,
    client: Any = None,
) -> dict[str, Any]:
    """受控 Agent 循环：返回 {ok, answer, steps, total_tokens, trace, stop_reason}。"""
    if client is None:
        client = CloudFirst(_make_client, Local(os.getenv("OLLAMA_MODEL", "minicpm5:latest")))
    attempts = client.attempts if isinstance(client, (CloudFirst, Local)) else []
    start = len(attempts)
    reply = _run_agent(question, max_steps, token_budget, client)
    reply["model_trace"] = attempts[start:]
    return reply


def _run_agent(question, max_steps, token_budget, client):
    refusal = precheck(question)
    if not refusal:
        try:
            plan = design_plan(question)
        except ValueError as exc:
            refusal = str(exc)
    if refusal:
        return {"ok": False, "answer": refusal, "steps": 0, "total_tokens": 0,
                "trace": [], "stop_reason": "boundary",
                **({"example": example_for(question)} if refusal.startswith("条件不足") else {})}
    pending_simulation = None
    artifacts = []
    references = []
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

        # 必须在 pending_simulation 被消费前记录来源，不能用 token 数量推断。
        source = "local_plan" if plan or pending_simulation else "llm"
        is_followup = bool(pending_simulation) and not plan
        if plan:
            name, params = plan[step - 1]
            calls = [(str(step), name, json.dumps(params, ensure_ascii=False))]
        elif pending_simulation:
            calls = [(str(step), "simulate_circuit", json.dumps(pending_simulation, ensure_ascii=False))]
            pending_simulation = None
        else:
            try:
                resp = client.chat.completions.create(
                    model="deepseek-chat", messages=messages, tools=tools, tool_choice="auto",
                )
            except ModelsUnavailable:
                resp = None
            if isinstance(client, CloudFirst):
                total_tokens += client.failed_usage
            if resp is None:
                return {"ok": False, "answer": "云端和本地模型暂时不可用，仍可使用电路模板。",
                        "steps": step, "total_tokens": total_tokens, "trace": trace,
                        "stop_reason": "models_unavailable"}
            if resp.usage:
                total_tokens += resp.usage.total_tokens
            msg = resp.choices[0].message
            if not msg.tool_calls:
                unsafe = needs_numbers(question) or bool(
                    re.search(r"<(?:svg|script|html)|```|\d+(?:\.\d+)?\s*(?:[kMmunµμ]?(?:Hz|Ω|V|A|F|H|dB)|%)",
                              msg.content or "", re.I))
                if unsafe and (greeting := social_reply(question)):
                    return {"ok": True, "answer": greeting, "steps": step,
                            "total_tokens": total_tokens, "trace": trace,
                            "stop_reason": "social_fallback"}
                if references and not needs_numbers(question):
                    hit = references[0]
                    source = f"《{hit['source']}》· {hit['section']}"
                    # 概念中出现固定电压、斜率等量时，回退到检索原文，避免转述失真。
                    answer = hit["text"] if unsafe else msg.content or hit["text"]
                    return {"ok": True, "answer": f"{answer}\n\n参考资料  {source}",
                            "steps": step, "total_tokens": total_tokens, "trace": trace,
                            "stop_reason": "knowledge_excerpt" if unsafe else "completed"}
                return {
                    "ok": not unsafe,
                    "answer": "尚未得到可信的仿真结果，请补充完整参数与接线。" if unsafe else msg.content or "",
                    "steps": step, "total_tokens": total_tokens, "trace": trace,
                    "stop_reason": "unverified" if unsafe else "completed",
                    **({"example": example_for(question)} if unsafe else {}),
                }
            messages.append(msg.model_dump(exclude_none=True))
            calls = [(c.id, c.function.name, c.function.arguments) for c in msg.tool_calls]

        should_finish = False
        for call_id, name, raw_args in calls:
            try:
                if name == "simulate_circuit" and not plan:
                    validate_source(question, json.loads(raw_args))
                result = execute_tool(name, raw_args, artifacts=artifacts)
            except (ValueError, TypeError) as exc:
                result = {"ok": False, "error": str(exc)[:500]}
            trace.append(
                {
                    "step": step,
                    "tool": name,
                    "args": raw_args,
                    "ok": result["ok"],
                    "source": source,
                    **({"model": client.attempts[-1]["model"]} if source == "llm"
                       and isinstance(client, CloudFirst) else {}),
                    **({"reason": "pending_simulation"} if is_followup else {}),
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )
            if plan and not result["ok"]:
                return {"ok": False, "answer": "电路参数无效，请检查元件值和单位。",
                        "example": example_for(question),
                        "steps": step, "total_tokens": total_tokens, "trace": trace, "stop_reason": "invalid"}
            if result["ok"] and name == "search_knowledge":
                try:
                    references = json.loads(result["data"])
                except json.JSONDecodeError:
                    references = []
                # 检索不能代替仿真。明确标注的元件可在下一轮直接交给同一个受控工具。
                pending_simulation = labelled_circuit(question)
            if result["ok"] and name == "simulate_circuit" and (not plan or step == len(plan)):
                should_finish = True
                # 数值答案从 display 确定性生成，无需模型复述、换算或读入曲线。

        if should_finish and artifacts:
            return {
                "ok": True,
                "answer": numeric_answer(artifacts),
                "steps": step,
                "total_tokens": total_tokens,
                "trace": trace,
                "stop_reason": "completed",
                **artifacts[-1],
            }
    # 硬刹车 2：步数上限
    return {
        "ok": False,
        "answer": "已达到最大工具调用步数，未能完成回答，请换个更具体的问题。",
        "steps": max_steps,
        "total_tokens": total_tokens,
        "trace": trace,
        "stop_reason": "max_steps_exceeded",
        "example": example_for(question),
    }
