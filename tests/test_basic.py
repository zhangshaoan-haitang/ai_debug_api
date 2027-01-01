"""验证签名凭证、无效邀请、限流阈值及健康检查。只使用测试进程中的临时配置。"""

from fastapi.testclient import TestClient

import auth
from main import app

client = TestClient(app)


def test_token_签名与验签():
    t = auth.create_token("测试用户")
    payload = auth.verify_token(t)
    assert payload is not None
    assert payload["sub"] == "测试用户"


def test_乱码票必须被拒():
    assert auth.verify_token("这不是票") is None
    assert auth.verify_token("") is None
    assert auth.verify_token(None) is None


def test_无效邀请码返回401():
    r = client.post("/auth/key", json={"pw": "绝对不存在的key"})
    assert r.status_code == 401


def test_限流第11次被拒():
    from ratelimit import rate_limit_hit_redis
    from uuid import uuid4
    bucket = "user:" + uuid4().hex
    for i in range(10):
        assert rate_limit_hit_redis(bucket)[:3] == (False, 0, 9 - i)
    limited, retry, remaining, _ = rate_limit_hit_redis(bucket)
    assert limited and 0 < retry <= 60 and remaining == 0


def test_健康检查():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_logging_without_writable_file(monkeypatch):
    import logging
    from unittest.mock import Mock
    import logger

    factory = Mock(side_effect=PermissionError())
    monkeypatch.setattr(logger, "RotatingFileHandler", factory)
    for path in ("-", "unwritable"):
        target = logging.Logger("isolated")
        with monkeypatch.context() as patch:
            patch.setattr(logger, "LOG_FILE", path)
            patch.setattr(logging, "getLogger", lambda *args: target)
            assert logger.setup_logger() is target
            assert logger.setup_logger() is target
            assert len(target.handlers) == 1
            assert isinstance(target.handlers[0], logging.StreamHandler)
            if path == "-":
                factory.assert_not_called()
    factory.assert_called_once()
