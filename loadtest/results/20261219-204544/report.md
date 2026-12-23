# 限流验证报告（loadtest / 20261219-204544）

**一句话结论**：代码里真实的限流是「**按来源 IP、10 次 / 60 秒、滑动窗口、进程内内存计数**」——**不是「按用户 10 次/分」**。按它的真实实现做了 19 个用例，**全部 PASS**：第 11 次开始 429、窗口约 61 秒后恢复、不同 IP 互不影响、20 并发下只放行 10 个、429 不触发 LLM / 不写库 / 无 COST 日志。同时记录了若干差异与风险（按 IP 不按用户、`/ask_ai` 路由不存在、无 `Retry-After`、多 worker 会各算各的、XFF 依赖部署），**按约定只报告、未改任何应用代码**。

- 运行目录：`loadtest/results/20261219-204544/`
- 测试脚本：`loadtest/run_loadtest.py`（可重复运行）
- 测试方式：本地 Starlette `TestClient` + 运行时 mock LLM；**没有真调模型、没有访问线上、没有产生费用**

---

## 一、先读代码：限流现状结论

### 1.1 限流配置原文（`main.py`）

`main.py:23-42`：

```python
import time
from collections import defaultdict, deque
import threading
_lock = threading.Lock()

_hits = defaultdict(deque)  # {ip: [时间戳, 时间戳, ...]}
LIMIT = 10  # 每个 IP 每分钟最多 10 次
WINDOW = 60  # 时间窗 60 秒


def rate_limited(ip: str) -> bool:
    now = time.time()
    with _lock:
        q = _hits[ip]
        while q and now - q[0] > WINDOW:
            q.popleft()
        if len(q) >= LIMIT:
            return True
        q.append(now)
        return False
```

限流调用点 `main.py:181-182`（`POST /ask_ai_stream` 内）：

```python
    if rate_limited(http_req.client.host):
        raise HTTPException(status_code=429, detail="请求太频繁，歇一分钟再来")
```

### 1.2 实现摘要

| 项目 | 实际实现 | 依据 |
| --- | --- | --- |
| 阈值 | **10 次** | `main.py:29` `LIMIT = 10` |
| 窗口 | **60 秒，滑动窗口**（时间戳队列，`now - q[0] > WINDOW` 逐个弹出；不是固定窗口计数器） | `main.py:30, 36-39` |
| 维度 | **按来源 IP**（`http_req.client.host`），**不是按用户 / key / session** | `main.py:28` 注释 `{ip: [...]}`、`main.py:181` |
| 存储 | **进程内内存** `defaultdict(deque)` + `threading.Lock`，不是 Redis、不持久化、重启清零 | `main.py:26-28, 35` |
| 计数范围 | 单个 Python 进程内共享；**多 worker 各算各的**（N 个 worker 实际变成 N×10） | 内存全局变量，无跨进程共享 |
| 触发顺序 | 校验 token（401）→ `rate_limited`（429）→ 写库 → 调 LLM | `main.py:174-189` |
| 429 响应 | FastAPI 默认 JSON `{"detail":"请求太频繁，歇一分钟再来"}`；**无 `Retry-After`、无 `X-RateLimit-*`** | `main.py:182`；实测响应头见下 |
| 身份取值 | `http_req.client.host`（ASGI 连接对端 IP）；应用代码**没有**读 `X-Forwarded-For` / `X-Real-IP` | `main.py:181`；全文件 grep 无 X-Forwarded/X-Real |
| `/ask_ai` | **仓库里没有 `POST /ask_ai` 路由**（只有 `POST /ask_ai_stream`），请求会 404、不经限流。`index.html` 的 `API.url = "/ask_ai"` 只是未被使用的占位配置 | `@app.` 路由只有 `/`、`/health`、`/login`、`/auth/key`、`/ask_ai_stream` |
| `/health` | **不受限流**（不调用 `rate_limited`） | `main.py:100-133` |
| 其它路由 | `/`、`/login`、`/auth/key` 也不限流 | `main.py:82, 141, 153` |
| 被拒请求是否计入 | 否（`len(q) >= LIMIT` 时直接 `return True`，不再 `append`）→ 封禁期内继续请求不会顺延解封时间 | `main.py:38-40` |

### 1.3 启动方式与 worker 数

- `Dockerfile`：`CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]` —— **没有 `--workers`，即单进程 1 个 worker**。
- `README.md`：`uvicorn main:app --reload` —— 默认 1 个 worker。
- `deploy.py`：`docker run` 跑上面的镜像（未见 `--workers` 或 gunicorn 配置）。
- 结论：**当前部署形态是单 worker，内存计数在进程内一致**；一旦用 `--workers N` 或多实例扩容，每个进程各算各的，实际阈值变成 N×10 —— 结构性风险。

### 1.4 代理头（X-Forwarded-For）

- 应用层：限流直接用 `http_req.client.host`，不解析 `X-Forwarded-For`。
- 运行层：项目 venv 的 `uvicorn 0.54.0` 中 `Config.proxy_headers` 默认 `True`，`forwarded_allow_ips` 默认取环境变量 `FORWARDED_ALLOW_IPS`，未设置时是 `"127.0.0.1,::1"`——即用 uvicorn CLI 启动、且请求来自本机可信反代时，`ProxyHeadersMiddleware` 会按 `X-Forwarded-For` 改写 `client` 地址。
- 仓库里没有 nginx 配置、部署脚本也没有反代配置，**无法从仓库确认线上是否经过 nginx、是否传 XFF**。如果线上反代不在受信列表或没传 XFF，后端看到的都会是反代 IP，所有用户共用一个桶——需在线上核实。

### 1.5 与「按用户 10 次/分」的差异（重要）

**实际是「按来源 IP 10 次 / 60 秒（滑动窗口）」，不是「按用户 10 次/分」**：

- 同一 IP 下，不同用户 / 不同 JWT / 不同 `session_id` 共用同一个桶；
- 同一用户换一个 IP 就换一个新桶；
- 401（鉴权失败）不占额度；422（参数校验失败）不占额度。

因此下面**没有按「按用户」的错误假设测**，而是按真实实现（按 IP）设计用例，并把「按 IP 不按用户」本身作为发现记录。

---

## 二、测试方法（不改应用代码）

- 脚本 `loadtest/run_loadtest.py`：`.venv/Scripts/python.exe loadtest/run_loadtest.py`
- 用 Starlette `TestClient(main.app, client=(ip, port))` 调真实的 `POST /ask_ai_stream`：**鉴权（JWT）、限流、`_hits` 计数、写库、日志全部是真实代码**；
- 只在运行时把 `services.ask_llm_stream` 替换成 mock（`LLM 调用计数 + 1`、`await asyncio.sleep(0.05)` 后 yield 一句固定文本）——**不调云端/本地模型，不产生费用**；
- 不同用例用不同测试 IP（RFC 5737 文档保留段 `198.51.100.11–18`）来模拟不同来源；用户 A / 用户 B 用 `auth.create_token(...)` 在本地签发（`JWT_SECRET` 从项目根 `.env` 读取，脚本不打印、不落盘任何 key）；
- 运行期 `LOG_FILE` 与 `database.DB_NAME` 指向 `loadtest/results/20261219-204544/_work/`：**没有写项目里的 `app.log` / `chat.db`**（运行前后 mtime/size 一致：`app.log 228677 字节`、`chat.db 192512 字节`，均为 `2026-12-18 20:12:00`）；
- 并发上限 20（本次即 20 线程 + `threading.Barrier` 同时放行）；总耗时约 70 秒（其中 ~50s + 11.5s 为等待窗口以证明恢复与滑动窗口）；
- mock 不写 `COST` 日志是预期行为（`COST` 在真 `_stream` 里打）；我们额外用它验证“被限流的请求没有进入 LLM 调用”。

---

## 三、测试矩阵结果（`results.csv`）

数据文件：`loadtest/results/20261219-204544/results.csv`（逐请求明细：`requests.csv`，89 条记录；汇总：`summary.json`）。

| case | 说明 | IP | 并发 | 请求 | 2xx | 429 | 5xx | first_429_at | reset_after_s | LLM 增量 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| under_limit_N-1 | 单 IP 连续 9 次（< 阈值 10） | .11 | 1 | 9 | 9 | 0 | 0 | — | — | 9 | PASS |
| over_limit_N+2 | 单 IP 连续 12 次：前 10 次 200，第 11、12 次 429 | .12 | 1 | 12 | 10 | 2 | 0 | **11** | — | 10 | PASS |
| same_ip_other_token_blocked | 同一 IP 换另一个已鉴权用户（token B）再发 1 次 → 仍 429（按 IP 不按用户） | .12 | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| isolation_ipA_threshold | IP A 发满 10 次（此时 IP .12 已被封） | .13 | 1 | 10 | 10 | 0 | 0 | — | — | 10 | PASS |
| isolation_ipB_threshold | IP B 用**同一个用户**（token A）发满 10 次 → 不受影响 | .14 | 1 | 10 | 10 | 0 | 0 | — | — | 10 | PASS |
| isolation_ipA_over | IP A 第 11 次 → 429 | .13 | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| isolation_ipB_over | IP B 第 11 次 → 429 | .14 | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| concurrency_20_same_ip | 新 IP 用 Barrier 同时发 20 个请求 | .15 | 20 | 20 | **10** | **10** | 0 | — | — | 10 | PASS |
| health_not_limited_new_ip | 新 IP 连续 GET /health 15 次 → 全 200 | .16 | 1 | 15 | 15 | 0 | 0 | — | — | 0 | PASS |
| health_exempt_on_blocked_ip | 已被 429 的 IP 再 GET /health → 仍 200 | .12 | 1 | 1 | 1 | 0 | 0 | — | — | 0 | PASS |
| ask_ai_route_missing | POST /ask_ai → **404**（路由不存在） | .16 | 1 | 1 | 0 | 0 | 0 | — | — | 0 | PASS（按设计） |
| xff_header_ignored | 连接 IP 固定、每次换不同 X-Forwarded-For 共 11 次 → 第 11 次仍 429 | .18 | 1 | 11 | 10 | 1 | 0 | 11 | — | 10 | PASS |
| sliding_t0_single | 滑动窗口证明 t=0 发 1 次 → 200 | .17 | 1 | 1 | 1 | 0 | 0 | — | — | 1 | PASS |
| mid_window_still_blocked | 被拒后等到第 30 秒（窗口中点）再发 1 次 → 仍 429 | .12 | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| sliding_t50_nine | t=50s 再发 9 次（桶内 1+9=10）→ 全 200 | .17 | 1 | 9 | 9 | 0 | 0 | — | — | 9 | PASS |
| sliding_t50_over | t=50s 第 11 次 → 429 | .17 | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| sliding_partial_release_61s | t≈61.5s 再发 1 次 → 200（t=0 那条滚出、t=50s 的 9 条仍在 → 滑动窗口） | .17 | 1 | 1 | 1 | 0 | 0 | — | **61.5** | 1 | PASS |
| recovery_after_window | 触顶封禁后等满一个窗口再发 1 次 → 200 恢复 | .12 | 1 | 1 | 1 | 0 | 0 | — | **64.7** | 1 | PASS |
| cost_429_no_llm | 核对 429 不触发 LLM / 不写库 / 无 COST 日志 | — | — | — | — | — | — | — | — | — | PASS |

**429 实测响应**：HTTP 429，body 为 `{"detail":"请求太频繁，歇一分钟再来"}`；响应头里 **没有 `Retry-After`，也没有任何 `X-RateLimit-*` / `RateLimit-*`** 头（与代码一致）。

**成本核对（`cost_429_no_llm` 实测数）**：

| 指标 | 数值 | 说明 |
| --- | --- | --- |
| mock LLM 总调用次数 | **71** | 等于 `/ask_ai_stream` 的 2xx 总数 71 |
| `/ask_ai_stream` 的 2xx 总数 | **71** | |
| 429 总数 | **18** | 其中触发 LLM 的：**0** |
| 测试库 `history` 表行数 | **142** | 恰好 = 2 × 71（每个被放行的请求一条 user + 一条 ai）；429 没有写库 |
| 日志「收到请求！」行数 | **71** | `main.py:184` 在 `rate_limited` 之后才打，等于被放行数 |
| 日志「COST session_id=」行数 | **0** | mock 不经过真实 `_stream`，也佐证 429 没调用 LLM |

---

## 四、验收逐条对照

| 验收项 | 结果 | 证据 |
| --- | --- | --- |
| 超阈值确实出 429，从第 N+1 次开始被拒 | ✅ | `over_limit_N+2`：12 次里第 1–10 次 200，`first_429_at=11`，第 11、12 次 429 |
| 窗口重置后恢复 | ✅ | `mid_window_still_blocked`（+30s 仍 429）；`recovery_after_window`（+64.7s → 200）；且 `sliding_partial_release_61s`（+61.5s 放行）证明是**滑动窗口**而非固定窗口 |
| 不同用户互不影响 | ✅（按 IP 维度） | 两个 IP `.13`/`.14` 各 10 次全 200、各自第 11 次才 429；同一 token 在另一 IP 不受影响。**但同一 IP 换 token B 仍 429** → 隔离的是 IP，不是用户 |
| 并发下最多放行 N 个，不是全放行 | ✅ | `concurrency_20_same_ip`：20 并发 → 2xx=10、429=10、5xx=0，LLM 增量=10 |
| 429 不触发 LLM、不产生成本 | ✅ | LLM 调用 71 = 2xx 71；18 个 429 的 `llm_delta` 全为 0；DB 行数=2×71；COST 日志=0 |
| `/ask_ai_stream` 限流、`/health` 豁免 | ✅ | `/ask_ai_stream` 受限；`/health` 新 IP 15 次全 200，且被限流的 IP 访问 `/health` 仍 200 |

**总体判定：限流按当前代码的设计正常工作，19 个用例全部 PASS。** 但下面这些“问题/差异”需要你知道（按任务约定：记录证据后停下，不改代码）。

---

## 五、异常现象与风险（只记录，未修）

1. **维度是“按 IP”不是“按用户”**（`main.py:181` `rate_limited(http_req.client.host)`）。
   - 证据：`same_ip_other_token_blocked` —— IP `.12` 被限后换另一个合法用户（token B）仍 429；`isolation_ipB_threshold` —— 同一个 token A 在 IP `.14` 上照样拿到完整 10 次额度。
   - 影响：同一公司/同一 Wi-Fi（NAT 出口）下的多个骑手会共用一个 10 次/分的桶；反过来，同一个人换 IP（切 4G/5G、代理）就能绕过限制。
2. **`/ask_ai` 路由不存在**：`POST /ask_ai` 返回 404（`ask_ai_route_missing`）；仓库里只有 `POST /ask_ai_stream` 受限流，`/ask_ai` 是 `index.html` 里未使用的 `API.url` 占位。任务里“/ask_ai 和 /ask_ai_stream 是否都限流”的答案：只存在后者，前者无实现。
3. **429 响应没有 `Retry-After` / 限流响应头**：实测 429 响应头里没有任何 `Retry-After`、`X-RateLimit-*`；前端提示“歇一分钟”是写死的文案。客户端无法按标准头自动退避。
4. **内存计数按进程隔离**：`_hits` 是模块级内存 dict。
   - 当前默认启动是单 worker（`Dockerfile` CMD 没有 `--workers`；`README` 用 `uvicorn main:app --reload`；`deploy.py` 用该镜像 `docker run`），所以现在一致；
   - 一旦 `--workers N` 或多实例部署，每个进程各自计数，实际变成 N×10 次/分（未在当前单进程里可复现，属代码结构结论）。
5. **X-Forwarded-For / 反向代理依赖部署**：
   - 应用层不解析 XFF；本次 TestClient 测试里每次换不同 `X-Forwarded-For` 仍在第 11 次被 429（`xff_header_ignored`）——证明应用/未经过 uvicorn 代理中间件时不采信 XFF；
   - 但生产若用 uvicorn CLI 启动（`uvicorn 0.54.0` 的 `proxy_headers` 默认 `True`、`forwarded_allow_ips` 默认 `127.0.0.1,::1`），来自本机受信反代的 XFF 会被用来改写 `client`；如果 nginx/反代不在受信列表、或没设置 XFF，则后端看到的都是反代 IP（如 127.0.0.1），所有用户共用一个 10 次/分的桶。仓库里没有 nginx 配置，**无法离线证实线上是哪一种，需上线核实**。
6. **小问题（不影响验收）**：
   - `_hits` 里每个出现过的 IP 都会留下一个空 `deque` 键，永不删除（内存随独立 IP 数缓慢增长，量很小）；
   - 窗口用 `time.time()` 墙钟，系统时钟回拨/跳变会影响判定；
   - 限流在 401/422 之后执行，所以未授权或参数非法的请求不占额度（这是合理的，但要知道）。

---

## 六、下一步建议（不改代码，仅供参考）

1. 如果产品口径确实是“**按用户** 10 次/分”：把限流 key 从 `client.host` 改为已验证身份（如 `verify_token` 返回的 `sub` + `session_id`，或登录用户 ID）；IP 维度可作为附加防线。
2. 多 worker / 多实例前，把计数挪到共享存储（如 Redis）或用网关层限流；否则需明确接受 N× 阈值。
3. 429 响应补 `Retry-After`（以及可选的 `X-RateLimit-Limit/Remaining/Reset`）。
4. 核实线上反代链路：nginx 是否设置 `X-Forwarded-For`、后端是否只接受本机反代连接、uvicorn 的 `FORWARDED_ALLOW_IPS` 是否正确；避免全体用户共享一个桶或被伪造 XFF 绕过。
5. 顺手清理空 key（`q` 为空时 `_hits.pop(ip, None)`）避免字典慢慢变大。

---

## 七、复现命令

```powershell
cd D:\Python学习区\AI调试接口
.venv\Scripts\python.exe loadtest/run_loadtest.py
# 复跑并写入本次同名结果目录（会先清空该目录下的 _work 临时库/日志）：
.venv\Scripts\python.exe loadtest/run_loadtest.py --out 20261219-204544
```

- 全程约 70 秒（其中约 50s + 11.5s 是等待窗口以证明恢复/滑动窗口）；
- 依赖：项目的 `.venv`、根目录 `.env` 里的 `JWT_SECRET`（只用于本地签发测试 token，不打印、不落盘）；
- 不访问外网、不调用任何模型、不写项目里的 `app.log` / `chat.db`（临时 DB 与日志在 `_work/`）。

## 八、产出文件

| 文件 | 内容 |
| --- | --- |
| `loadtest/run_loadtest.py` | 可重复运行的限流验证脚本（19 个用例） |
| `loadtest/README.md` | 怎么跑、测了什么、目录说明 |
| `loadtest/results/20261219-204544/results.csv` | 每个用例的汇总（case, concurrency, requests, 2xx, 429, 5xx, first_429_at, reset_after_s, llm_calls_delta, pass, notes） |
| `loadtest/results/20261219-204544/requests.csv` | 89 条逐请求明细（status、elapsed_ms、llm_calls_after、llm_delta、ratelimit_headers、detail） |
| `loadtest/results/20261219-204544/report.md` | 本报告 |
| `loadtest/results/20261219-204544/summary.json` | 机器可读汇总（含代码读取到的配置、全部用例结果、成本核对数） |
| `loadtest/results/20261219-204544/_work/` | 运行期临时 SQLite（`loadtest.db`）与日志（`loadtest_app.log`） |

---
*本次只新增了 `loadtest/` 目录下的脚本与结果；未修改任何应用代码、配置、限流参数、prompt、检索、接口；未 `git add -A`、未提交、未 push、未部署、未访问线上。*
