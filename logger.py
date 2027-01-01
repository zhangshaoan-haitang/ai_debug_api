"""建立共用日志器，用上下文变量绑定请求编号，输出到控制台并可选写入轮转文件。"""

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

    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    stream.addFilter(RequestIdFilter())
    logger.addHandler(stream)

    # 容器交给 Docker 轮转。开发机文件目录不可写时也能保留控制台诊断。
    if LOG_FILE and LOG_FILE != "-":
        try:
            file_handler = RotatingFileHandler(
                LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
        except OSError:
            logger.warning("无法创建文件日志，继续使用控制台输出")
        else:
            file_handler.setFormatter(fmt)
            file_handler.addFilter(RequestIdFilter())
            logger.addHandler(file_handler)
    return logger


logger = setup_logger()
