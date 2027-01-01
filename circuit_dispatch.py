"""按问题调度云端和本地模型。记录脱敏故障原因与云端用量，在当前步骤切换模型，避免重复执行工具。"""

import logging
from types import SimpleNamespace

from openai import APIConnectionError, APITimeoutError


def _reason(exc):
    # 不将 SDK 原始异常、请求头和服务端响应正文写入用户可见轨迹。
    if isinstance(exc, (TimeoutError, APITimeoutError)):
        return "请求超时"
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        label = {401: "认证失败", 403: "访问被拒绝", 429: "请求受限"}.get(code, "服务返回错误")
        return f"{label}（HTTP {code}）"
    if isinstance(exc, EmptyResponse):
        return "未返回有效内容"
    if isinstance(exc, (OSError, APIConnectionError)):
        return "连接失败"
    return "模型请求失败"


class EmptyResponse(RuntimeError):
    pass


class ModelsUnavailable(RuntimeError):
    pass


class CloudFirst:
    def __init__(self, make_cloud, local):
        self.make_cloud = make_cloud
        self.cloud = None
        self.local = local
        self.chat = SimpleNamespace(completions=self)
        self.attempts = []
        self.on_local = False
        self.failed_usage = 0

    def create(self, **kwargs):
        self.failed_usage = 0
        for provider in (["local"] if self.on_local else ["cloud", "local"]):
            cloud = provider == "cloud"
            event = {"provider": "DeepSeek" if cloud else "Ollama",
                     "model": kwargs["model"] if cloud else self.local.model, "ok": False}
            self.attempts.append(event)
            response = None
            try:
                if cloud and self.cloud is None:
                    self.cloud = self.make_cloud()
                client = self.cloud if cloud else self.local
                response = client.chat.completions.create(**{**kwargs, "model": event["model"]})
                event["model"] = getattr(response, "model", None) or event["model"]
                if cloud:
                    # 沿用原系统的估算单价。仅记录供应商返回的用量，不写题目或用户信息。
                    usage = getattr(response, "usage", None)
                    p = getattr(usage, "prompt_tokens", None)
                    c = getattr(usage, "completion_tokens", None)
                    if isinstance(p, int) and isinstance(c, int):
                        yuan = p / 1_000_000 * 2 + c / 1_000_000 * 8
                        event["estimated_yuan"] = yuan
                        logging.getLogger("MyAIApp").info(
                            "COST prompt=%d completion=%d yuan=%.6f", p, c, yuan)
                if not response.choices:
                    raise EmptyResponse()
                message = response.choices[0].message
                if not message.tool_calls and not (message.content or "").strip():
                    raise EmptyResponse()
            except Exception as exc:
                # 空回复也可能附带用量，按服务端实际报告累计。
                usage = getattr(response, "usage", None)
                self.failed_usage += getattr(usage, "total_tokens", 0) or 0
                event["reason"] = _reason(exc)
                if cloud:
                    self.on_local = True
                    continue
                raise ModelsUnavailable("云端与本机模型均不可用") from None
            event["ok"] = True
            return response
