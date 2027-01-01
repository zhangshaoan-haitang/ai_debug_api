"""建立共用日志器，用上下文变量绑定请求编号，同时输出到控制台和按大小滚动的日志文件。"""

import os
import logging
from logging.handlers import RotatingFileHandler
from contextvars import ContextVar

LOG_FILE = os.getenv("LOG_FILE", "app.log")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

_request_id = ContextVar("request_id", default="-")


class RequestIdFilter(logging.Filter):
    def filter(self, record):
        record.request_id = _request_id.get()
        return True


def set_request_id(rid: str):
    _request_id.set(rid)


def setup_logger():
    logger = logging.getLogger("MyAIApp")
    logger.setLevel(LOG_LEVEL)
    if logger.handlers:
        return logger

    fmt = logging.Formatter(
        "%(asctime)s - %(levelname)s - %(request_id)s - "
        "%(filename)s:%(lineno)d - %(message)s"
    )

    # 文件：5MB 一个，最多留 3 个旧的，编码固定 utf-8
    fh = RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    fh.addFilter(RequestIdFilter())
    logger.addHandler(fh)

    # 控制台
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.addFilter(RequestIdFilter())
    logger.addHandler(sh)

    return logger

logger = setup_logger()
