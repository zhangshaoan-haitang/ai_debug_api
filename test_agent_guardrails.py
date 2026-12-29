from types import SimpleNamespace
import agent_loop


class _FakeCompletions:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def create(self, **kwargs):
        resp = self._responses[min(self.calls, len(self._responses) - 1)]
        self.calls += 1
        return resp


class _FakeClient:
    def __init__(self, responses):
        self.chat = SimpleNamespace(completions=_FakeCompletions(responses))


def _make_resp(content=None, tool_calls=None, tokens=100):
    msg = SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
        model_dump=lambda exclude_none=True: {
            "role": "assistant",
            **({"content": content} if content is not None else {}),
            **({"tool_calls": [{"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}} for c in tool_calls]} if tool_calls else {}),
        },
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(message=msg)],
        usage=SimpleNamespace(total_tokens=tokens),
    )


def _tool_call(call_id, name, args_json):
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=args_json),
    )


def test_max_steps_stops_loop():
    """护栏 1：模型无限调工具时，必须在 max_steps 处强制刹住。"""
    loop_resp = _make_resp(
        tool_calls=[_tool_call("c1", "get_appeal_checklist", '{"category": "timeout"}')],
        tokens=100,
    )
    fake = _FakeClient([loop_resp])
    res = agent_loop.run_agent("测试死循环", max_steps=3, token_budget=6000, client=fake)
    assert res["ok"] is False
    assert res["stop_reason"] == "max_steps_exceeded"
    assert res["steps"] == 3
    assert fake.chat.completions.calls == 3


def test_token_budget_stops_loop():
    """护栏 2：累计 token 达到预算时，下一轮前必须强制刹住。"""
    expensive_resp = _make_resp(
        tool_calls=[_tool_call("c1", "get_appeal_checklist", '{"category": "timeout"}')],
        tokens=4000,
    )
    fake = _FakeClient([expensive_resp])
    res = agent_loop.run_agent("测试超预算", max_steps=5, token_budget=6000, client=fake)
    assert res["ok"] is False
    assert res["stop_reason"] == "token_budget_exceeded"
    assert res["total_tokens"] == 8000
    assert res["steps"] == 2  # 第 2 轮花完累计 8000 >= 6000，第 3 轮前被拦下


def test_bad_args_recorded_and_self_recovers():
    """护栏 3：第 1 轮传错参数不崩溃，模型看到报错后第 2 轮修正完成。"""
    step1 = _make_resp(
        tool_calls=[_tool_call("c1", "get_appeal_checklist", '{"category": "bad_value"}')],
        tokens=100,
    )
    step2 = _make_resp(content="已修正参数并给出建议", tool_calls=None, tokens=100)
    fake = _FakeClient([step1, step2])
    res = agent_loop.run_agent("测试错参自愈", max_steps=4, token_budget=6000, client=fake)
    assert res["ok"] is True
    assert res["stop_reason"] == "completed"
    assert res["steps"] == 2
    assert res["trace"][0]["ok"] is False