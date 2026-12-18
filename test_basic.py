import time

from fastapi.testclient import TestClient

import auth
import main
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
    from main import rate_limited, _hits
    _hits.clear()                      # 每个测试从干净状态开始
    key = "test-limit-用户"
    for i in range(10):
        assert rate_limited(key) is False      # 前 10 次放行
    assert rate_limited(key) is True           # 第 11 次拦住


def test_健康检查():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert False, "CI red check"