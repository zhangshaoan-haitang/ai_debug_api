# loadtest — 限流验证（按【鉴权用户】10 次 / 60 秒滑动窗口）

验证 `main.py` 里 `POST /ask_ai_stream` 的限流：**按鉴权用户**（桶 key = 验签后 JWT 里的 `sub`，即 `"user:" + sub`）、**10 次 / 60 秒滑动窗口**（`time.monotonic()` 计时）、进程内内存计数。

- 脚本：`run_loadtest.py`
- 最近一次结果：`results/20261220-205626/`（报告：`report.md`），27/27 PASS
- 旧一轮（按 IP 的版本）结果：`results/20261219-204544/`，保留不动
- 仅新增/更新 `loadtest/` 下的文件；测试不改应用代码，不访问线上、不调真实模型。

## 怎么跑

```powershell
cd D:\Python学习区\AI调试接口
.venv\Scripts\python.exe loadtest/run_loadtest.py
# 也可以指定结果目录名（默认用当前时间戳）：
.venv\Scripts\python.exe loadtest/run_loadtest.py --out 20261220-205626
```

- 耗时约 75 秒：脚本会真实等待约 50 秒 + 11.5 秒，用来证明“滑动窗口部分释放”和“窗口恢复”。
- 依赖项目 `.venv` 与根目录 `.env` 里的 `JWT_SECRET`（本地签发测试 token 用，不打印、不落盘任何 key）。
- 跑完 stdout 会打印每个用例 `[PASS]/[FAIL]`，并写结果文件。`--out` 指向已有结果目录重跑时，会先清空该目录下的 `_work/` 再跑，计数可从零复现。

## 怎么做（为什么不改代码也能测）

- 用 Starlette `TestClient(main.app, client=(ip, port))` 调真实路由：**鉴权（JWT）、限流、计数、写库、日志全部是真实代码**；
- 只在运行时把 `services.ask_llm_stream` 换成 mock（计数 + `await asyncio.sleep(0.05)` + 返回固定文本）——不调云端/本地模型、不产生费用；`requests.csv` 的 `llm_delta` 列就是每次请求是否触发了 LLM；
- 用不同的测试 IP（RFC 5737 文档段 `198.51.100.31–36`）、不同 token、不同 `session_id` 来验证“桶跟着用户走”：同一用户换 IP / 换 XFF / 换新 token / 换 session 仍共用额度，不同用户在同一 IP 上互不影响；
- 运行时把 `LOG_FILE`、`database.DB_NAME` 指到 `results/<ts>/_work/`，**不写项目里的 `app.log` / `chat.db`**。

## 限流规则速查（当前 `main.py`）

| 项目 | 实现 |
| --- | --- |
| 桶 key | `"user:" + payload["sub"]`（`verify_token` 验签后）——不是 IP、不是 XFF、不是 session_id、不是原始 token 字符串 |
| 阈值 / 窗口 | `LIMIT = 10` 次 / `WINDOW = 60` 秒滑动窗口，`time.monotonic()` 计时 |
| 存储 | 进程内 `dict[user] -> deque` + `threading.Lock`；`_sweep_expired()` 每窗口清理过期 key；**多 worker 下各算各的 → N×10**（当前 Dockerfile / README 默认单 worker） |
| 401 | 验签失败直接 401，不进入任何用户桶 |
| 429 | `{"detail":"请求太频繁，歇一分钟再来"}` + 响应头 `Retry-After`（最早一条滑出窗口的剩余整数秒）、`X-RateLimit-Limit: 10`、`X-RateLimit-Remaining: 0`、`X-RateLimit-Reset` |
| `/health` | 豁免 |
| `/ask_ai` | 不存在（404）；只有 `/ask_ai_stream` 受限 |

## 用例一览（27 个）

| case | 验证点 |
| --- | --- |
| `under_limit_N-1` | 用户 A 连续 9 次（< 10）全 200 |
| `over_limit_N+2` | 用户 B 12 次：前 10 次 200，第 11 次起 429（`first_429_at=11`） |
| `429_headers_retry_after` | 第 11 次 429 带 `Retry-After=60`、`X-RateLimit-Limit=10`、`X-RateLimit-Remaining=0`、`X-RateLimit-Reset=60` |
| `same_ip_other_user_ok` | 同一 IP2 上 B 已打满，用户 A → 200（按用户隔离） |
| `same_ip_other_user_A_over` | 同一 IP2 用户 A 第 11 次 → 429 |
| `same_user_diff_ip_429` | 用户 B 换 IP3 → 429（共用额度） |
| `same_user_xff_429` | 用户 B 换 IP4 + 伪造 XFF → 429（XFF 不参与） |
| `same_user_new_token_429` | 用户 A 换新签发 JWT（同 sub、不同字符串）→ 429（按 sub 不按 token） |
| `same_user_two_sessions_10` / `_11_over` | 用户 C 两个 session_id + 两个 IP 交替 10 次全 200，第 11 次（换 session）429 |
| `isolation_userD_threshold` / `isolation_userE_same_ip_threshold` | 同一 IP3 上两个用户各满 10 次互不影响 |
| `isolation_userD_over` / `isolation_userE_over` | 各第 11 次才 429 |
| `concurrency_20_same_user` | 同一用户 F Barrier 同时 20 个 → 2xx=10、429=10、5xx=0，429 全带 Retry-After |
| `health_not_limited` / `health_exempt_on_blocked_user_ip` | /health 连续 15 次 200；满桶用户的 IP 上 /health 仍 200 |
| `ask_ai_route_missing` | POST /ask_ai → 404 |
| `unauthenticated_401_no_bucket` | 无 token ×5 + 假 token ×1 全 401；新用户随后首次 200 |
| `sliding_t0_single` → `sliding_t50_nine` → `sliding_t50_over` → `sliding_partial_release_61s` | 证明滑动窗口：t=0 发 1 次；t=50s 发 9 次满桶；t=50s 第 11 次 429 且 `Retry-After=10`；t≈61.5s 时 t=0 那条滚出、t=50s 的 9 条仍在 → 放行 1 次 |
| `mid_window_429_retry_after_decreases` | 封禁后 +30s 仍 429，且 `Retry-After` 从 60 降到 30 |
| `recovery_after_window` | 用户 B 等满窗口（+64.8s）→ 200 恢复 |
| `bucket_keys_are_users` | `main._hits` 的 key 全部是 `user:<sub>`，无 IP |
| `cost_429_no_llm` | LLM 调用数 == 2xx 数；429 触发 LLM = 0；DB 行数 == 2×2xx；`收到请求` 日志 == 2xx；`COST` 日志 == 0 |

## 结果目录

```
results/<时间戳>/
├── results.csv      # 每个用例一行：case, description, user, concurrency, requests, 2xx, 429, 5xx,
│                    #   other, first_429_at, reset_after_s, llm_calls_delta, pass, notes
├── requests.csv     # 逐请求明细：case, seq, ip, token, session_id, status, elapsed_ms, llm_calls_after,
│                    #   llm_delta, retry_after, rl_limit, rl_remaining, rl_reset, detail
├── report.md        # 结论、身份字段与稳定性理由、限流配置原文、测试矩阵、验收对照、风险、复现命令
├── summary.json     # 机器可读汇总
├── ratelimit_changes.diff   # 本轮 main.py 限流改动的 diff 副本
└── _work/           # 运行期临时 SQLite 与日志（不是项目里的 chat.db / app.log）
```

## 注意

- 所有用密码 `/login` 登录的人拿到的是同一个 `sub = "web-user"` → 共用一个桶；邀请码 `/auth/key` 登录的各自是 `key:<label>` 独立桶。若要“每个密码登录者独立桶”，需要改 `/login` 的身份标识（未改）。
- 多 worker / 多实例部署时内存计数各算各的，实际阈值会变成 N×10；当前默认单 worker。
- 这是验证脚本，只读应用代码；如要再改限流逻辑，请改 `main.py` 并按项目流程评审。
