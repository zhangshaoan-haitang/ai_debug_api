# 电路小助手

基于 FastAPI、受控 Agent 和纯 Python 电路求解器的课程演示项目。数值由仿真工具计算，模型负责理解问题、选择工具和解释概念。工作台展示电路接线、幅相曲线、元件滑杆以及调用轨迹。

## 本地运行

使用 Python 3.12。在项目根目录用 PowerShell 执行以下命令。已有虚拟环境和本地配置时可跳过对应步骤。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install pytest httpx
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

在本机私有配置中设置随机的 `JWT_SECRET`。沿用现有邀请码或已有登录会话进入工作台，未授权直接访问根路径会收到 403。新实例可以先在同源客户端用配置的密码调用 `POST /login`，携带响应设置的 Cookie 访问首页。密码登录共享一个演示账户，多人使用时请为每位用户分配独立的邀请标签。

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload --no-access-log
```

使用浏览器访问 http://127.0.0.1:8000/health 检查数据库连通性。部署时避免代理记录邀请链接中的查询参数。生产环境在容器外持久化 SQLite 文件，由 Docker 轮转控制台日志，使用服务器已有的私有配置。Compose 用于本地多进程联调。

## 请求路径

- `main.py` 校验登录状态并管理会话。`circuit_web.py` 对提问和重算分别限流。Redis 故障时切到进程内计数，60 秒内不反复尝试连接。多进程共享限流需要 Redis。
- `POST /circuit/ask` 接收 `session_id` 和 `question`。校验归属后，`agent_loop.py` 以最多 4 步、默认 6000 token 的预算执行。写入整轮问答前再次校验归属。
- `circuit_policy.py` 处理条件检查、确定性规划与数值汇报。模型请求优先走 DeepSeek，失败后仅本题切换到同机 Ollama。容器内回环地址指向容器自身，未运行本地模型时无法降级。云端费用按原有输入、输出每百万 2 元和 8 元估算，实际以账单为准。
- `agent_tools.py` 管理知识检索、模板列表、校验和仿真。`circuit_tools.py` 读取 `circuit_kb/` 并调用 `circuit_engine/`。模型只接收摘要，曲线单独发给浏览器。
- `POST /circuit/simulate` 接收模板参数或结构化电路规格。滑杆重算不会调用模型或写入聊天历史。

支持电阻分压、RC 低通和高通、串联 RLC、反相和同相运放。求解范围为线性直流与交流小信号、理想运放。最多 30 个器件、20 个节点、200 个频点。暂不模拟非线性、饱和与暂态。

## 验收与评测

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
node --check static/circuit.js
.\.venv\Scripts\python.exe -X utf8 eval/run_circuit_eval.py --report-only
```

测试使用内存数据库、模拟模型与离线限流。Node 只用于检查脚本语法。三栏评测的[历史报告](eval/circuit-agent-report.md)与当前线上运行情况分开记录。JSON 数据文件保持标准格式，方便直接解析。

| 文件 | 用途 |
| --- | --- |
| `eval/circuit_questions.json` | 概念题、命中要点和禁止出现的错误 |
| `eval/circuit_tasks.json` | 数值参考答案、单位及缺条件和超范围题 |
| `eval/circuit_results.json` | 首轮三种模式的逐题答卷与评分 |
| `eval/circuit_agent_retest.json` | 修复路由后的数值题独立复测答卷 |

去掉 `--report-only` 会调用本地 Ollama 重新生成答卷。重跑前先保留需要对照的结果。
