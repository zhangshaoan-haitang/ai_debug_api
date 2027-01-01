"""对正式应用及隔离路由发起 HTTP 请求，验证鉴权、限流、仿真重算、聊天记录和模型轨迹。"""

import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import circuit_web
import database
import main


def test_draw_circuit_with_null_template():
    # 用 Node 执行实际绘图函数，模拟 SVG 容器，跳过页面登录及联网初始化。
    subprocess.run(["node", "-e", """
        const assert = require("node:assert/strict");
        const source = require("node:fs").readFileSync(process.argv[1], "utf8");
        const root = {
            children: ["old diagram"],
            replaceChildren() { this.children = []; },
            append(node) { this.children.push(node); }
        };
        const document = {
            getElementById: () => root, querySelectorAll: () => [],
            createElementNS: (_, tag) => ({tag, setAttribute() {}})
        };
        const page = {document, ResizeObserver: class { observe() {} }};
        require("node:vm").runInNewContext(source.slice(0, source.lastIndexOf("boot();")), page);
        page.drawCircuit({spec: {template: null, components: []}, result: {display: {}}});
        assert.equal(root.children.length, 1);
        assert.equal(root.children[0].tag, "text");
        assert.ok(root.children[0].textContent);
    """, str(circuit_web.ASSETS / "circuit.js")], check=True)


@pytest.fixture
def workspace():
    state = SimpleNamespace(blocked=False, buckets=[])
    def rate(bucket):
        state.buckets.append(bucket)
        return state.blocked, 12, 0, 60
    owner = "test-" + uuid4().hex
    state.owner = owner
    database.init_db()
    database.init_sessions()
    app = FastAPI()
    app.include_router(circuit_web.circuit_router(lambda _: owner, rate, database))
    state.client = TestClient(app)
    state.sid = database.create_session(owner)["session_id"]
    state.question = {"question": "设计截止频率约 1kHz 的 RC 低通滤波器（用 E24 标称阻容）",
                      "session_id":state.sid}
    return state


def test_real_routes_reject_anonymous():
    client = TestClient(main.app)
    assert client.post("/circuit/ask", json={"question":"hello","session_id":"x"}).status_code == 401
    assert client.post("/circuit/simulate", json={"template":"rc_lowpass","params":{"r":1000,"c":1e-7}}).status_code == 401
    assert client.get("/circuit/ui.css").status_code == 200
    assert client.get("/circuit/ui.js").status_code == 200


def test_wrong_owner_cannot_run_agent_or_write_history(workspace):
    sid = database.create_session("other")["session_id"]
    response = workspace.client.post("/circuit/ask",json={**workspace.question,"session_id":sid})
    assert response.status_code == 404
    assert not workspace.buckets
    assert not database.get_all_messages(sid)


def test_ask_fallback_counts_once(workspace, monkeypatch):
    def unavailable():
        raise TimeoutError()
    monkeypatch.setattr("agent_loop._make_client", unavailable)
    monkeypatch.setattr("agent_loop.Local.ask", lambda *args: ('{"action":"clarify","answer":"请补充条件"}', 12))
    reply = workspace.client.post("/circuit/ask", json={**workspace.question, "question":"解释虚短"}).json()
    assert [e["ok"] for e in reply["model_trace"]] == [False, True]
    assert len(workspace.buckets) == 1 and reply["total_tokens"] == 12
    assert len(database.get_all_messages(workspace.sid)) == 2


def test_ask_and_slider_update(workspace):
    reply = workspace.client.post("/circuit/ask", json=workspace.question).json()
    assert reply["model_trace"] == []
    assert reply["steps"] == 3 and len(reply["result"]["curve"]) == 121
    assert [row[1] for row in database.get_all_messages(workspace.sid)] == [
        workspace.question["question"], reply["answer"]]
    spec = reply["spec"]
    r = next(p for p in spec["components"] if p["id"] == "R1")
    r["value"] *= 2
    update = workspace.client.post("/circuit/simulate", json={"spec":spec}).json()
    assert update["result"]["metrics"]["fc_hz"] == pytest.approx(reply["result"]["metrics"]["fc_hz"]/2)
    assert update["result"]["curve"] != reply["result"]["curve"]
    assert len(database.get_all_messages(workspace.sid)) == 2
    assert workspace.buckets[0].startswith("user:")
    assert workspace.buckets[1].startswith("circuit-preview:")


@pytest.mark.parametrize("template, params", [
    ("rc_lowpass", {"r":1000, "c":1e-7}), ("rc_highpass", {"r":1000, "c":1e-7}),
    ("rlc_series", {"r":10, "l":0.01, "c":1e-6}),
    ("inverting_amp", {"rin":1000,"rf":10000}), ("non_inverting_amp", {"rg":1000,"rf":10000}),
    ("voltage_divider", {"vin":12,"r1":10000,"r2":20000,"load":1000})
])
def test_each_workspace_template(workspace,template,params):
    data=workspace.client.post("/circuit/simulate",json={"template":template,"params":params}).json()
    assert data["spec"]["template"] == template
    assert data["result"]["display"]
    assert bool(data["result"]["curve"]) == (data["spec"]["analysis"]["type"] == "ac")


def test_reject_invalid_load_and_rate_limit(workspace):
    response = workspace.client.post("/circuit/simulate",json={"template":"rc_lowpass","params":{"r":0,"c":100}})
    assert response.status_code == 422
    workspace.blocked=True
    for path,body in [("ask",workspace.question),("simulate",{"template":"rc_highpass"})]:
        resp=workspace.client.post("/circuit/"+path,json=body)
        assert resp.status_code == 429 and resp.headers["retry-after"] == "12"
    assert not database.get_all_messages(workspace.sid)


def test_production_routes_and_limits():
    import auth
    import ratelimit
    from concurrent.futures import ThreadPoolExecutor
    owner = "test-" + uuid4().hex
    sid = database.create_session(owner)["session_id"]
    headers = {"Authorization": "Bearer " + auth.create_token(owner)}
    body = {"template": "voltage_divider", "params": {"vin": 12, "r1": 10000, "r2": 20000}}
    with TestClient(main.app, headers=headers) as client:
        assert client.post("/ask_ai_stream", json={}).status_code == 404
        with ThreadPoolExecutor(max_workers=6) as pool:
            codes = list(pool.map(lambda _: client.post("/circuit/simulate", json=body).status_code,
                                  range(ratelimit.LIMIT + 5)))
        assert codes.count(200) == ratelimit.LIMIT and codes.count(429) == 5
        response = client.post("/circuit/ask", json={
            "session_id": sid, "question": "设计截止频率约 1kHz 的 RC 低通滤波器（用 E24 标称阻容）"})
        assert response.status_code == 200 and response.json()["ok"]
        assert len(client.get(f"/sessions/{sid}/messages").json()["messages"]) == 2


def test_session_deleted_during_question(workspace, monkeypatch):
    def answer(_):
        assert database.delete_session(workspace.sid, workspace.owner)
        return {"ok": True, "answer": "测试"}
    monkeypatch.setattr(circuit_web, "run_agent", answer)
    assert workspace.client.post("/circuit/ask", json=workspace.question).status_code == 404
    assert not database.get_all_messages(workspace.sid)
