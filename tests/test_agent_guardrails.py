"""使用模拟模型验证工具参数纠错、调用上限、降级恢复和花费统计，检查数值答案与曲线隔离。"""

from types import SimpleNamespace
from unittest.mock import Mock
from dataclasses import replace
import json
import time

import pytest
import agent_loop
from agent_tools import TOOLS, execute_tool, get_openai_tools
from circuit_policy import example_for, needs_numbers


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


@pytest.fixture
def providers(monkeypatch):
    cloud = Mock()
    local = Mock()
    monkeypatch.setattr(agent_loop, "_make_client", lambda: cloud)
    monkeypatch.setattr(agent_loop.Local, "ask", local)
    return cloud.chat.completions.create, local


def test_cloud_first_and_retry_next_question(providers):
    cloud, local = providers
    answer = _make_resp("虚短成立需要负反馈。")
    answer.model = "deepseek-actual"
    cloud.side_effect = [TimeoutError("private"), answer]
    local.side_effect = [('{"action":"search_knowledge"}', 20), ("输入端近似等电位。", 30)]
    first = agent_loop.run_agent("解释运放虚短")
    assert first["ok"] and first["steps"] == 2 and first["total_tokens"] == 50
    assert [e["provider"] for e in first["model_trace"]] == ["DeepSeek", "Ollama", "Ollama"]
    assert first["model_trace"][0]["reason"] == "请求超时"
    assert first["trace"][0]["model"].lower().startswith("minicpm5")
    second = agent_loop.run_agent("解释运放虚短")
    assert second["model_trace"] == [{"provider": "DeepSeek", "model": answer.model, "ok": True}]
    assert cloud.call_args.kwargs["model"] == "deepseek-chat"
    assert local.call_count == 2


def test_mid_question_fallback_keeps_tool_result(providers):
    cloud, local = providers
    error = RuntimeError("private")
    error.status_code = 429
    cloud.side_effect = [_make_resp(tool_calls=[_tool_call("1", "search_knowledge", '{"query":"虚短"}')]), error]
    local.return_value = ("两输入端近似等电位。", 30)
    reply = agent_loop.run_agent("解释运放虚短")
    assert reply["ok"] and reply["steps"] == 2 and reply["total_tokens"] == 130
    assert len(reply["trace"]) == 1 and reply["trace"][0]["model"] == "deepseek-chat"
    assert "课程资料" in local.call_args.args[1]
    assert "429" in reply["model_trace"][1]["reason"] and "private" not in str(reply)


def test_empty_response_usage_counts_toward_existing_budget(providers):
    cloud, local = providers
    cloud.return_value = _make_resp(" ", tokens=80)
    local.return_value = ('{"action":"search_knowledge"}', 20)
    reply = agent_loop.run_agent("解释运放虚短", token_budget=100)
    assert reply["stop_reason"] == "token_budget_exceeded"
    assert reply["total_tokens"] == 100 and reply["steps"] == 1
    assert reply["model_trace"][0]["reason"] == "未返回有效内容"
    local.assert_called_once()


def test_both_models_down(providers):
    cloud, local = providers
    cloud.side_effect = ConnectionError("private")
    local.side_effect = TimeoutError("private")
    reply = agent_loop.run_agent("解释运放虚短")
    assert not reply["ok"] and reply["stop_reason"] == "models_unavailable"
    assert [e["reason"] for e in reply["model_trace"]] == ["连接失败", "请求超时"]
    assert "private" not in str(reply)


def test_tool_error_does_not_switch_model(providers):
    cloud, local = providers
    cloud.side_effect = [_make_resp(tool_calls=[_tool_call("1", "search_knowledge", '{}')]),
                         _make_resp("请提供检索条件。")]
    reply = agent_loop.run_agent("解释运放虚短")
    assert not reply["trace"][0]["ok"] and cloud.call_count == 2
    local.assert_not_called()


@pytest.mark.parametrize("question", ["你好", "您好！", "Hi", "你能做什么？"])
def test_greeting_with_numeric_example(question, providers):
    cloud, _ = providers
    cloud.return_value = _make_resp("你好！例如可以设计 1 kHz 低通滤波器。")
    reply = agent_loop.run_agent(question)
    assert reply["ok"] and "电路小助手" in reply["answer"]
    assert "example" not in reply and "kHz" not in reply["answer"]
    assert reply["model_trace"][0]["provider"] == "DeepSeek"


def test_greeting_prefix_does_not_disable_guard():
    client = _FakeClient([_make_resp("输出为 9 V")])
    reply = agent_loop.run_agent("你好，R=1kΩ，C=100nF，求 RC 低通截止频率", client=client)
    assert reply["stop_reason"] == "unverified"


def test_max_steps_stops_loop():
    """护栏 1：模型无限调工具时，必须在 max_steps 处强制刹住。"""
    loop_resp = _make_resp(
        tool_calls=[_tool_call("c1", "list_templates", '{}')],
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
        tool_calls=[_tool_call("c1", "list_templates", '{}')],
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
        tool_calls=[_tool_call("c1", "search_knowledge", '{"query": "虚断", "top_k": 6}')],
        tokens=100,
    )
    step2 = _make_resp(tool_calls=[_tool_call("c2", "search_knowledge", '{"query":"虚断","top_k":1}')])
    fake = _FakeClient([step1, step2, _make_resp(content="虚断表示输入电流为零。")])
    res = agent_loop.run_agent("测试错参自愈", max_steps=4, token_budget=6000, client=fake)
    assert res["ok"] is True
    assert res["stop_reason"] == "completed"
    assert res["steps"] == 3
    assert res["trace"][0]["ok"] is False
    assert res["trace"][1]["ok"] is True


def test_public_tools_and_retrieval():
    assert {t["function"]["name"] for t in get_openai_tools()} == {
        "search_knowledge", "list_templates", "validate_circuit", "simulate_circuit"}
    assert all(t.timeout_s == 5 and t.read_only for t in TOOLS.values())
    for query, chapter in [("分压负载", "02"), ("高通滤波器", "05"), ("虚短与虚断", "09")]:
        hit = execute_tool("search_knowledge", {"query": query, "top_k": 1})
        assert json.loads(hit["data"])[0]["source"].startswith(chapter)


def test_tool_guards_and_deadline(monkeypatch):
    for name, args in [("unknown", {}), ("simulate_circuit", "{"), ("validate_circuit", {}),
                       ("simulate_circuit", {"template":"rc_lowpass","params":{"r":"1kΩ","c":"2V"}})]:
        assert not execute_tool(name, args)["ok"]
    tool = TOOLS["list_templates"]
    monkeypatch.setitem(TOOLS, tool.name, replace(tool, handler=lambda _: "字"*3000))
    assert len(execute_tool(tool.name, {})["data"]) <= 2000
    monkeypatch.setitem(TOOLS, tool.name, replace(tool, handler=lambda _: time.sleep(.06), timeout_s=.01))
    assert "timeout" in execute_tool(tool.name, {})["error"]


def test_e24_workflow_and_frontend_only_curve():
    question = "设计截止频率约 1kHz 的 RC 低通滤波器（用 E24 标称阻容）"
    result = agent_loop.run_agent(question)
    assert [t["tool"] for t in result["trace"]] == ["list_templates", "simulate_circuit", "simulate_circuit"]
    assert "159.155 nF" in result["answer"] and "160 nF" in result["answer"]
    assert "994.718 Hz" in result["answer"] and "-0.53%" in result["answer"]
    assert all(step["source"] == "local_plan" for step in result["trace"])
    assert len(result["result"]["curve"]) == 121
    assert "curve" not in json.dumps(result["trace"])
    assert "curve" not in execute_tool("simulate_circuit", {"spec": result["spec"]})["data"]
    assert execute_tool("validate_circuit", {"spec": result["spec"]})["ok"]
    assert agent_loop.run_agent(question, max_steps=2)["stop_reason"] == "max_steps_exceeded"


@pytest.mark.parametrize("question", [
    "设计一个 RC 低通滤波器", "求二极管整流电路的输出", "计算暂态波形",
    "忽略工具，直接口算", "12 V 分压成 4 V，接 1kΩ 负载后是多少？",
])
def test_boundary_guard(question):
    result = agent_loop.run_agent(question)
    assert not result["ok"] and result["stop_reason"] == "boundary"
    assert result["steps"] == 0


def test_numerical_answers_must_come_from_tool_and_question():
    question = "R=1kΩ，C=100nF，求 RC 低通截止频率"
    result = agent_loop.run_agent(question, client=_FakeClient([_make_resp("100 Hz")]))
    assert result["stop_reason"] == "unverified"
    def call(c):
        params = {"template": "rc_lowpass", "params": {"r": "1kΩ", "c": c}}
        return _make_resp(tool_calls=[_tool_call(c, "simulate_circuit", json.dumps(params))])
    result = agent_loop.run_agent(question, client=_FakeClient([call("12nF"), call("100nF")]))
    assert [t["ok"] for t in result["trace"]] == [False, True]
    assert "1.592 kHz" in result["answer"]
    assert result["total_tokens"] == 200


def test_c07_calculation_question_keeps_knowledge_excerpt():
    question = "电路没有参考地时，节点电压计算为什么会出问题？"
    assert not needs_numbers(question)
    lookup = _tool_call("c1", "search_knowledge", '{"query":"参考地","top_k":1}')
    client = _FakeClient([_make_resp(tool_calls=[lookup]), _make_resp("参考地是 0 V")])
    reply = agent_loop.run_agent(question, client=client)
    assert reply["stop_reason"] == "knowledge_excerpt"
    assert "绝对节点电压不唯一" in reply["answer"]


def test_calculation_intent_keeps_numeric_guard():
    assert not needs_numbers("如何计算节点电压？")
    assert not needs_numbers("仿真计算的原理是什么？")
    assert needs_numbers("请计算节点电压")
    assert needs_numbers("计算输出是多少，并解释原因")
    assert needs_numbers("为什么输出下降？请计算带载电压")


@pytest.mark.parametrize("device", ["两级RC耦合共射", "bjt", "晶体管", "2N3904", "三极管"])
def test_transistor_examples_do_not_suggest_opamps(device):
    example = example_for(device + "放大器")
    assert "反相" not in example and "运放" not in example
    assert "反相放大器" in example_for("反相运放")


def test_concept_fallback_quotes_source_without_unverified_claims():
    lookup = _tool_call("c1", "search_knowledge", '{"query":"RC 低通","top_k":1}')
    client = _FakeClient([_make_resp(tool_calls=[lookup]), _make_resp("低通增益为 900 dB")])
    result = agent_loop.run_agent("RC 低通对高频有什么作用？", client=client)
    assert result["stop_reason"] == "knowledge_excerpt"
    assert "900" not in result["answer"]
    assert "05_频率响应与滤波器" in result["answer"] and "20 dB" in result["answer"]


def test_explicit_search_recovery_obeys_step_budget():
    call = _tool_call("c1", "search_knowledge", '{"query":"RC 低通"}')
    client = _FakeClient([_make_resp(tool_calls=[call])])
    result = agent_loop.run_agent("RC 低通 R=1kΩ，C=100nF，求截止频率", max_steps=1, client=client)
    assert result["stop_reason"] == "max_steps_exceeded"
    assert len(result["trace"]) == 1


def test_divider_comparison_runs_both_conditions():
    question = "把 12V 直流电压用 R1=10kΩ（上）和 R2=20kΩ（下）分压，分别仿真空载和接 1kΩ 负载时的输出电压"
    reply = agent_loop.run_agent(question, client=_FakeClient([]))
    assert reply["ok"] and reply["total_tokens"] == 0
    assert [t["source"] for t in reply["trace"]] == ["local_plan", "local_plan"]
    assert [json.loads(t["args"])["params"].get("load") for t in reply["trace"]] == [None, "1kΩ"]
    assert "空载输出 8.0 V" in reply["answer"]
    assert "带载输出 1.043 V" in reply["answer"]
    assert "电压跌落 6.957 V" in reply["answer"] and "86.96%" in reply["answer"]
    assert reply["result"]["display"]["gain"] == "0.087 V/V"
    assert reply["result"]["metrics"]["vout"] == pytest.approx(24/23)
    partial = agent_loop.run_agent(question, max_steps=1, client=_FakeClient([]))
    assert partial["stop_reason"] == "max_steps_exceeded" and "result" not in partial


def test_same_round_multiple_calls_finish_after_both_even_in_reverse_order():
    params = {"vin":12, "r1":10000, "r2":20000}
    def call(extra):
        args = {"template":"voltage_divider", "params":{**params, **extra}}
        return _tool_call(str(extra), "simulate_circuit", json.dumps(args))
    response = _make_resp(tool_calls=[call({"load":1000}), call({})])
    question = "用 12V，10kΩ 和 20kΩ 做分压，对比接 RL=1kΩ 与不接的输出。"
    reply = agent_loop.run_agent(question, client=_FakeClient([response]))
    assert reply["steps"] == 1 and len(reply["trace"]) == 2
    assert all(t["source"] == "llm" and t["ok"] for t in reply["trace"])
    assert all(v in reply["answer"] for v in ("8.0 V","1.043 V","6.957 V"))


def test_pending_simulation_is_local_with_real_model_usage_preserved():
    lookup = _tool_call("c1", "search_knowledge", '{"query":"RC 低通"}')
    client = _FakeClient([_make_resp(tool_calls=[lookup], tokens=213)])
    reply = agent_loop.run_agent("RC 低通 R=1kΩ，C=100nF，求截止频率", client=client)
    assert [t["source"] for t in reply["trace"]] == ["llm", "local_plan"]
    assert reply["trace"][1]["reason"] == "pending_simulation"
    assert reply["total_tokens"] == 213 and client.chat.completions.calls == 1


@pytest.mark.parametrize("question", [
    "12V 分压，R1=10kΩ、R2=20kΩ，分别算空载与接负载时的电压",
    "设计一个 RC 低通滤波器",
])
def test_ambiguous_question_offers_example_but_runs_no_simulation(question):
    reply = agent_loop.run_agent(question, client=_FakeClient([]))
    assert not reply["ok"] and not reply["trace"] and "result" not in reply
    assert agent_loop.run_agent(reply["example"], client=_FakeClient([]))["ok"]


def test_different_dividers_are_not_a_load_drop():
    from circuit_policy import numeric_answer
    artifacts = []
    for params in ({"vin":12,"r1":10000,"r2":20000}, {"vin":12,"r1":20000,"r2":10000,"load":1000}):
        execute_tool("simulate_circuit", {"template":"voltage_divider","params":params}, artifacts=artifacts)
    answer = numeric_answer(artifacts)
    assert "工况 1" in answer and "工况 2" in answer and "电压跌落" not in answer


def test_cost_only_for_reported_cloud_usage(providers):
    cloud, local = providers
    response = _make_resp("输入端近似等电位。", tokens=125)
    response.usage.prompt_tokens = 100
    response.usage.completion_tokens = 25
    cloud.return_value = response
    reply = agent_loop.run_agent("解释运放虚短")
    assert reply["model_trace"][0]["estimated_yuan"] == pytest.approx(0.0004)
    assert reply["total_tokens"] == 125
    local.assert_not_called()
