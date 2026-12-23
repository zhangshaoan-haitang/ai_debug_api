# 跑单小助手 · Rider Assistant

面向外卖骑手的规则问答助手（申诉 / 罚款 / 保险 / 路线 / 超时）。

线上体验：https://zhangshaoan.cn

## 解决什么问题

骑手遇到罚单或需申诉时，规则散落在平台公告和地方政策里，找不到、看不懂。本项目把政策条文做成可检索的知识库，用「检索 + 大模型」给出可直接执行的处理步骤，并按生产级工程标准完成鉴权、限流、降级、可观测、容器安全与合规部署。

## 系统架构

```mermaid
flowchart LR
    U["用户浏览器 (HTTPS 443)"] --> N["Nginx 反向代理 (301 / TLS)"]
    N --> D["Docker 容器 (127.0.0.1:8000)"]
    subgraph App["FastAPI 单进程 (--workers 1, 非 root appuser)"]
        M["鉴权 / 按用户限流 / request_id"]
        S["RAG 检索 / SSE 流式 / Function Calling"]
        H["/health 真探活 (DB 缺表返回 503)"]
    end
    D --> App
    S --> DB[("SQLite (chat.db)")]
    S --> LLM["云端 DeepSeek API"]
    S -. "降级切换" .-> OLLAMA["本地 Ollama (MiniCPM5-15B / deepseek-r1:8b)"]
```

## 技术栈

FastAPI · DeepSeek API · SiliconFlow API · Ollama（本地降级）· RAG（切片 + 向量检索 + 余弦相似度）· Function Calling · SSE 流式 · SQLite · Docker（多阶段构建 / 非 root）· Nginx · Let's Encrypt HTTPS · GitHub Actions CI

## 关键实现与工程特性

- **RAG 检索**：按空行切片，短段合并、长段切碎（100–500 字），整条切块并去重（15 → 12 块）；问题向量与文档向量计算余弦相似度，取 top-N 拼进 system prompt，实测提示词 token 降低约 86%。
- **Function Calling**：工具声明 / 分发 / `tool_call_id` 严格配对；`while` 循环限制最大轮数防死循环；业务参数（`session_id`）由后端注入，不让模型传，防止 Prompt 注入越权。
- **鉴权与按用户限流**：JWT 登录（`/login` 签发）+ Bearer / Cookie 校验（401）；手写滑动窗口限流（10 次/分钟，超限返回 429），已从按 IP 升级为按鉴权用户（2026-12-20 上线）。
  - *已知限制*：当前限流为进程内内存计数，多 worker 存在 `N × 10` 放行风险，故生产容器显式固定 `--workers 1`；后续计划迁移至 Redis 共享计数。
- **云端 → 本地降级**：`config.py` 支持双端点切换（DeepSeek API ↔ 本地 Ollama `MiniCPM5-15B Q4` 约 22.73 tok/s / `deepseek-r1:8b`）。
- **可观测性与健壮性**：`/health` 真实探测 SQLite 表状态（缺表返回 503）；`request_id` 穿透日志并写入响应头；日志轮转 `5MB × 3`，时区统一 CST；全局异常拦截与多轮上下文 `LIMIT 10` 截断。
- **容器安全与多阶段构建**：
  - `builder` 阶段建 `/opt/venv` 安装依赖，`runtime` 阶段仅拷贝虚拟环境与业务代码。
  - 非 `root` 用户 `appuser` 运行，并对 `/app` 执行 `chown` 授权，避免新建日志/数据库报 `PermissionError`。
  - `.dockerignore` 拦截 `.env`、`deploy.py`、`*.db`、`*.log` 等敏感与运行文件。
  - 内置基于 Python 标准库的 `HEALTHCHECK`，每 30 秒探测 `/health`，并固定 `--workers 1`。
- **网络与 HTTPS 安全**：Nginx 反向代理 443 → `127.0.0.1:8000`；Let's Encrypt HTTPS（HTTP→HTTPS 301，续期 dry-run 通过）；容器仅绑回环；防火墙仅开放 `22 / 80 / 443 / ICMP`，公网 `IP:8000` 不可达。

## 目录结构

| 文件 / 目录 | 作用 |
|---|---|
| `main.py` | 路由、JWT 登录、按用户限流、SSE、`/health`、全局异常拦截 |
| `services.py` | 拼 system prompt、调模型、RAG、Function Calling |
| `auth.py` | 鉴权与令牌校验逻辑 |
| `config.py` | 配置加载与云端/本地模型双端点切换 |
| `schemas.py` | Pydantic 请求模型 |
| `database.py` | SQLite 持久化，按 `session_id` 隔离 |
| `logger.py` | 全项目统一日志与轮转（5MB × 3，CST） |
| `rule.txt` | 人设与规则（挂载支持热更新） |
| `index.html` | 前端单页 |
| `Dockerfile` | 多阶段构建、非 `root`（`appuser`）、`HEALTHCHECK`、`--workers 1` |
| `conftest.py` / `test_basic.py` | pytest 自动化测试 |
| `eval/` | 固定 20 问评估脚本与结果（29 → 36 → 40/40） |
| `loadtest/` | 限流验证脚本与报告 |

## 测试、CI 与评估

- **单元测试**：`pytest -q`（当前 `5 passed`）。
- **CI 验证**：GitHub Actions 已完成红绿实测（`0f7ad6d` 红 / `61f5d18` 绿）。
- **20 问评估回归**：`29/40 → 36/40 → 40/40`（prompt 增加边界与依据规则，检索去重与整条切块）。
  - *评估边界*：当前为同 20 题、同一 LLM 评分，仅用于改 prompt / 检索时的回归参考；已补充 5 道未参与调参的 Holdout 题（H1–H5）验证泛化能力：实测 9/10（零红线），并定位出需补齐“劳动关系/外包模式区分”的知识库缺口。

## 本地运行

```bash
pip install -r requirements.txt
cp .env.example .env
uvicorn main:app --reload
```

打开 `http://127.0.0.1:8000`（健康检查：`http://127.0.0.1:8000/health`）

### 环境变量

复制 `.env.example` 为 `.env` 后填入真实值（**切勿提交 `.env` 或任何密钥**）：

| 变量名 | 用途 |
|---|---|
| `DEEPSEEK_API_KEY` | 云端主模型 DeepSeek API 密钥 |
| `SILICONFLOW_API_KEY` | 硅基流动 API 密钥（向量检索 / 备用模型调用） |
| `API_TOKEN` | 接口调用访问令牌 |
| `JWT_SECRET` | JWT 签发与校验密钥 |
| `APP_PASSWORD` | 登录 / 管理访问口令 |

## 备案与合规

- ICP 备案：苏ICP备2026103120号-1
- 公安联网备案：苏公网安备32060202003209号