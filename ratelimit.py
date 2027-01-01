"""使用 Redis 原子滑动窗口按用户限制请求。连接异常时冷却 60 秒并切到线程安全的本地计数。"""

import math
import os
import time
import uuid
import redis
import threading
from collections import deque
from logger import logger

LIMIT = 10
WINDOW = 60  # 秒

_local_hits: dict[str, deque[float]] = {}
_local_lock = threading.Lock()
_local_last_sweep = 0.0


def rate_limit_hit_local(user_key: str) -> tuple[bool, int, int, int]:
    """Redis 不可用时的进程内滑动窗口兜底（单 worker 生效）。"""
    global _local_last_sweep
    now = time.monotonic()
    cutoff = now - WINDOW
    with _local_lock:
        if now - _local_last_sweep > WINDOW:
            stale = [k for k, q in _local_hits.items() if not q or q[-1] <= cutoff]
            for k in stale:
                _local_hits.pop(k, None)
            _local_last_sweep = now
        q = _local_hits.setdefault(user_key, deque())
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= LIMIT:
            retry_after = max(1, math.ceil(max(0.0, WINDOW - (now - q[0]))))
            return True, retry_after, 0, retry_after
        q.append(now)
        reset = max(1, math.ceil(max(0.0, WINDOW - (now - q[0]))))
        return False, 0, LIMIT - len(q), reset

# 原子滑动窗口 Lua 脚本：KEYS[1]=桶key, ARGV=[now_ms, window_ms, limit, member]
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

-- 1. 删掉滑出窗口的旧记录
redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)

-- 2. 看当前窗口内已经有几次
local count = redis.call('ZCARD', key)

if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local oldest_ms = tonumber(oldest[2]) or now_ms
    local wait_ms = window_ms - (now_ms - oldest_ms)
    local retry_after = math.max(1, math.ceil(wait_ms / 1000))
    return {1, retry_after, 0, retry_after}
end

-- 3. 没超限：写入本次请求，并顺手续期 TTL（防冷门用户 key 永久占内存）
redis.call('ZADD', key, now_ms, member)
redis.call('EXPIRE', key, math.ceil(window_ms / 1000) + 5)

local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local oldest_ms = tonumber(oldest[2]) or now_ms
local reset_ms = window_ms - (now_ms - oldest_ms)
local reset = math.max(1, math.ceil(reset_ms / 1000))
return {0, 0, limit - (count + 1), reset}
"""

_redis_client: redis.Redis | None = None
_lua_script = None
_REDIS_RETRY_COOLDOWN = 60.0  # Redis 失败后 60 秒内直接走本地限流
_redis_down_until = 0.0


def _get_script():
    global _redis_client, _lua_script
    if _lua_script is None:
        redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
        _redis_client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
        _lua_script = _redis_client.register_script(_SLIDING_WINDOW_LUA)
    return _lua_script


def rate_limit_hit_redis(user_key: str) -> tuple[bool, int, int, int]:
    """返回 (limited, retry_after, remaining, reset)。"""
    global _redis_down_until

    # 冷却期内直接走本地兜底，不再白等 Redis DNS 超时
    if time.monotonic() < _redis_down_until:
        return rate_limit_hit_local(user_key)

    now_ms = int(time.time() * 1000)
    window_ms = WINDOW * 1000
    member = f"{now_ms}-{uuid.uuid4().hex}"
    redis_key = f"rl:{user_key}"

    try:
        script = _get_script()
        limited, retry_after, remaining, reset = script(
            keys=[redis_key],
            args=[now_ms, window_ms, LIMIT, member],
        )
        _redis_down_until = 0.0
        return bool(limited), int(retry_after), int(remaining), int(reset)
    except redis.RedisError as exc:
        _redis_down_until = time.monotonic() + _REDIS_RETRY_COOLDOWN
        logger.warning(
            "Redis 限流不可用，%ds 内降级本地限流: %s",
            int(_REDIS_RETRY_COOLDOWN),
            exc,
        )
        return rate_limit_hit_local(user_key)
