import logging
import os

def setup_logger():
    # 1. 创建一个日志记录器，名字叫 "MyAIApp"
    logger = logging.getLogger("MyAIApp")
    logger.setLevel(logging.INFO) # 设置最低记录级别为 INFO

    # 防止多次调用导致重复打印
    if not logger.handlers:
        # 2. 定义日志格式：时间 - 级别 - 文件名:行号 - 信息
        formatter = logging.Formatter(
            '%(asctime)s - %(levelname)s - %(filename)s:%(lineno)d - %(message)s'
        )

        # 3. 创建一个输出到控制台（终端）的 Handler
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

        # 4. 创建一个输出到文件（app.log）的 Handler
        # encoding="utf-8" 必须要加，防止 Windows 下中文乱码
        file_handler = logging.FileHandler("app.log", encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger

# 实例化一个全局的 logger 对象，这样别的文件直接 import 就能用
logger = setup_logger()