# 构建生产镜像。仅复制运行所需源码和知识库，使用普通用户启动并定期检查数据库健康。
# 第一段：装依赖
FROM python:3.12-slim AS builder
WORKDIR /build
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY requirements.txt .
RUN pip install --no-cache-dir -i https://mirrors.cloud.tencent.com/pypi/simple -r requirements.txt

# 第二段：干净运行
FROM python:3.12-slim
WORKDIR /app

# 只拷装好的虚拟环境过来
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# 建普通用户，别用 root 跑
RUN useradd -m appuser && chown appuser:appuser /app
COPY --chown=appuser:appuser agent_loop.py agent_tools.py auth.py circuit_dispatch.py circuit_local.py circuit_policy.py circuit_tools.py circuit_web.py database.py logger.py main.py ratelimit.py index.html ./
COPY --chown=appuser:appuser circuit_engine/ circuit_engine/
COPY --chown=appuser:appuser circuit_kb/ circuit_kb/
COPY --chown=appuser:appuser static/ static/
USER appuser
# 容器仅向标准错误输出，避免依赖宿主机文件所有者。
ENV LOG_FILE=-

EXPOSE 8000

# 每 30 秒自己探一次 /health（不用额外装 curl）
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

# 单 worker 使 Redis 不可用时的本地兜底仍按同一进程计数。
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
