"""为整个测试进程隔离真实配置、Redis 和文件日志，用共享内存 SQLite 验证多请求读写。"""

import logging
import os
import sqlite3
from contextlib import ExitStack, closing
from unittest.mock import patch

import dotenv
import redis


_resources = ExitStack()
_resources.enter_context(patch.object(dotenv, "load_dotenv", return_value=False))
# 离线单测走原有本地限流分支，避免访问开发机或线上 Redis。
_resources.enter_context(patch.object(
    redis.Redis, "from_url", side_effect=redis.ConnectionError("offline test")
))
os.environ["JWT_SECRET"] = os.urandom(32).hex()
os.environ["DEEPSEEK_API_KEY"] = os.urandom(16).hex()

# logger.setup_logger 遇到已注册的 handler 就会跳过文件初始化。
_logger = logging.getLogger("MyAIApp")
_sink = logging.NullHandler()
_logger.addHandler(_sink)
_resources.callback(_logger.removeHandler, _sink)

_connect = sqlite3.connect
_databases = {}


def _memory_connect(database, *args, **kwargs):
    """每个原路径对应一个内存库。保留一个连接，让多次请求能看到同一批数据。"""
    if database == ":memory:":
        return _connect(database, *args, **kwargs)
    if database not in _databases:
        uri = f"file:pytest-{len(_databases)}?mode=memory&cache=shared"
        _resources.enter_context(closing(_connect(uri, uri=True, check_same_thread=False)))
        _databases[database] = uri
    kwargs["uri"] = True
    return _connect(_databases[database], *args, **kwargs)


_resources.enter_context(patch.object(sqlite3, "connect", _memory_connect))


def pytest_unconfigure():
    _resources.close()
