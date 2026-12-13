"""pytest 全局准备：让测试在「没有 .env、没有 chat.db」的干净机器上也能跑。

CI 的 runner 是一台干净机器，所以这里必须自己兜底：
1. 补齐 import main 时就需要的环境变量（假值，测试不会调用真实大模型）
2. 把 database.DB_NAME 指向临时目录，测试不读写项目里的 chat.db
"""

import os
import tempfile

# setdefault：本地有 .env 时也不会覆盖真实值（load_dotenv 默认不覆盖已有变量）
os.environ.setdefault("JWT_SECRET", "test-secret-only-for-pytest")
os.environ.setdefault("DEEPSEEK_API_KEY", "dummy")
os.environ.setdefault("SILICONFLOW_API_KEY", "dummy")
os.environ.setdefault("LLM_MODE", "local")

_tmp_dir = tempfile.mkdtemp(prefix="pytest-ai-db-")
os.environ.setdefault("LOG_FILE", os.path.join(_tmp_dir, "test.log"))

import database  # noqa: E402

database.DB_NAME = os.path.join(_tmp_dir, "test.db")
