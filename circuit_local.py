"""把本机 Ollama 的路由 JSON 转成受控循环的工具调用格式，并为离线评测和故障降级提供统一的模型用量。"""

import json
from http.client import HTTPConnection
from types import SimpleNamespace

PROMPT = """你是电路助教。严格按题意回答。缺少必要条件时请求补充，线性 DC、AC 和理想运放以外的仿真必须拒绝。
概念题用中文解释，限 100 字。数值题只输出一个最终数值和单位，例如 1.2 V，品质因数写成 3（无量纲）。
不得编造缺失条件。"""
ROUTER = """你是电路工具路由器。只输出一个 JSON 对象，不解题、不换算。概念题输出 {"action":"search_knowledge"}。
数值题必须输出 {"action":"simulate_circuit","template":"模板名","params":{"参数名":"原题数值和单位"}}。
仅以下模板可用，严格使用括号内的英文小写参数名。
voltage_divider(vin,r1,r2,load可选)，rc_lowpass(r,c)，rc_highpass(r,c)，rlc_series(r,l,c)，
inverting_amp(rin,rf,vin)，non_inverting_amp(rg,rf,vin)。输入电压写 vin，负载 RL 写 load，电感写 l。
原题没提供的可选字段直接省略，必要字段缺失则输出 {"action":"clarify","answer":"需要补充的条件"}。"""


class Local:
    """固定本机 Ollama 接口，记录服务端返回的输入和输出用量。"""
    def __init__(self, model):
        self.model = model
        self.attempts = []
        self.chat = SimpleNamespace(completions=self)

    def ask(self, system, text, use_json=False):
        body = {"model": self.model, "stream": False, "think": False,
                "options": {"seed": 42, "temperature": 0, "num_predict": 160, "num_ctx": 4096},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]}
        if use_json:
            body["format"] = "json"
        conn = HTTPConnection("127.0.0.1", 11434, timeout=150)
        try:
            conn.request("POST", "/api/chat", json.dumps(body), {"Content-Type": "application/json"})
            resp = conn.getresponse()
            if resp.status != 200:
                raise RuntimeError(f"Ollama HTTP {resp.status}")
            obj = json.load(resp)
        finally:
            conn.close()
        return obj["message"]["content"].strip(), obj["prompt_eval_count"] + obj["eval_count"]

    def create(self, *, messages, **kwargs):
        # 适配原循环的客户端注入接口。模型只看到题目、可调用参数和上轮工具反馈。
        question = messages[1]["content"]
        feedback = messages[-1]["content"] if messages[-1]["role"] == "tool" else ""
        calls = []
        if feedback and json.loads(feedback).get("ok"):
            answer, tokens = self.ask(PROMPT, question + "\n课程资料\n" + feedback)
        else:
            text, tokens = self.ask(ROUTER, question + ("\n请纠正错误 " + feedback if feedback else ""), True)
            try:
                obj = json.loads(text)
                if not isinstance(obj, dict):
                    obj = {}
            except json.JSONDecodeError:
                obj = {}
            name = obj.get("action", "invalid_action")
            answer = str(obj.get("answer", "请补充电路参数。"))
            if name != "clarify":
                params = {"query": question, "top_k": 2} if name == "search_knowledge" else {
                    "template": obj.get("template"), "params": obj.get("params", {})}
                calls = [SimpleNamespace(id=str(len(messages)), function=SimpleNamespace(
                    name=str(name), arguments=json.dumps(params, ensure_ascii=False)))]
        msg = SimpleNamespace(content=answer, tool_calls=calls,
                              model_dump=lambda **_: {"role": "assistant", "content": "选择工具"})
        self.attempts.append({"provider": "Ollama", "model": self.model, "ok": True})
        return SimpleNamespace(model=self.model, usage=SimpleNamespace(total_tokens=tokens),
                               choices=[SimpleNamespace(message=msg)])
