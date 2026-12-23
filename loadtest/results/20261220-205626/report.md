# 限流验证报告 · 第二轮（按【鉴权用户】分桶 / 20261220-205626）

**一句话结论**：限流已从「按来源 IP」改为「按鉴权用户」（桶 key = 验签后 token 里的 `sub`），阈值与窗口不变（**10 次 / 60 秒滑动窗口**），429 补齐 `Retry-After` 与 `X-RateLimit-*` 响应头，计时改 `time.monotonic()`，并清理过期空 key。用更新后的 loadtest（27 个用例，全部改用“按用户”断言）重跑 **27/27 PASS**，`pytest -q` **5 passed**。旧一轮报告 `loadtest/results/20261219-204544/` 原样保留。

- 运行目录：`loadtest/results/20261220-205626/`
- 脚本：`loadtest/run_loadtest.py`（已重写用例断言，mock LLM 计数，不真调模型）
- 仅改 `main.py` 的限流部分 + `loadtest/` 下的脚本/README/新结果；未改模型 / system prompt / 检索 / `rule.txt` / eval 20 题 / 评分 / 接口；未提交、未 push、未部署、未访问线上。

---

## 一、用户身份用的什么字段，为什么稳定

- 鉴权：`/ask_ai_stream` 的 `token` = `Authorization: Bearer <jwt>` 或 cookie `token`，经 `auth.verify_token(token)` 验签（HS256），验签结果 `payload` 里带 **`sub`** 字段：
  - `/login`（密码登录）：`create_token("web-user")` → `sub = "web-user"`；
  - `/auth/key`（邀请码）：`create_token("key:" + row["label"])` → `sub = "key:<label>"`（每把邀请码的 label 即该 key 的身份）。
- 桶 key = `"user:" + str(payload.get("sub"))`。
- 为什么稳定：
  - **不是原始 token 字符串**：同一用户重新登录会拿到新的 JWT（新的 `exp`/签名，字符串不同），但 `sub` 不变 → 仍落同一个桶（用例 `same_user_new_token_429` 用“同一 sub、不同 JWT 字符串”验证仍是 429）；
  - **不是 IP / X-Forwarded-For**：换 IP、换 XFF 仍是同一用户（`same_user_diff_ip_429`、`same_user_xff_429`）；
  - **不是 session_id**：同一用户换 `session_id` 仍共用额度（`same_user_two_sessions_10 / _11_over`）；
  - **不是 cookie 原文**：cookie 里的 token 验签后也取同一个 `sub`；
  - `sub` 来自验签通过的 payload，客户端改不了；未登录 / 验签失败在 `verify_token` 处直接 **401**，不会进入任何用户桶（`unauthenticated_401_no_bucket`）。
- 注意点（保持原样、未改）：`/login` 给所有用密码登录的人签的都是 `sub="web-user"`，所以 **所有密码登录的用户共用 `web-user` 这一个桶**（10 次/分）；使用邀请码登录的各自是 `key:<label>` 独立桶；登录用户与 `web-user` 互不影响。如果以后需要“每个密码登录者独立桶”，需要改 `/login` 签发的身份标识——这超出本次范围，仅记录。

## 二、限流改动摘要

| 项目 | 改前（20261219-204544） | 改后（本次） |
| --- | --- | --- |
| 桶 key | `http_req.client.host`（IP） | `"user:" + payload["sub"]`（验签后的用户） |
| 阈值 / 窗口 | 10 次 / 60 秒滑动窗口 | **不变**：10 次 / 60 秒滑动窗口 |
| 计时 | `time.time()`（墙钟） | **`time.monotonic()`**（不受系统时钟回拨影响） |
| 存储 | 进程内 `defaultdict(deque)` + `threading.Lock` | 进程内 `dict[user] -> deque` + `threading.Lock`；新增 `_sweep_expired()` 每个窗口清扫一次整桶过期的 key（本次实测结束时 `_hits` 只剩仍活跃的 2 个 key） |
| 429 响应头 | 无 | `Retry-After`（整数秒，= 最早一条记录滑出窗口的剩余时间，向上取整、至少 1）、`X-RateLimit-Limit: 10`、`X-RateLimit-Remaining: 0`、`X-RateLimit-Reset`（同 Retry-After） |
| 429 响应体 | `{"detail":"请求太频繁，歇一分钟再来"}` | 不变 |
| 401 | `verify_token` 失败 → 401，不计数 | 不变（且明确不进入用户桶） |
| `/health` | 豁免 | 豁免（`health_exempt_on_blocked_user_ip` 仍 200） |
| `/ask_ai` | 不存在（404） | 仍不存在（404），没有新开 |
| IP / XFF | 按 IP（应用不读 XFF） | **不再参与限流**：`client.host` 不再传给限流函数，也没有 IP 兜底；XFF 只在 uvicorn 层可能改写 `client`，与限流无关 |
| 兼容 | — | 保留 `rate_limited(user)` 布尔封装（`test_basic.py` 的 `from main import rate_limited, _hits` 仍可用：`_hits.clear()`、`rate_limited(key)` 行为不变） |
| 依赖 | 标准库 | 只新增 `import math`（标准库）；无 Redis / 新依赖 |

### 限流配置原文（改后 `main.py:23-84`，节选）

```python
import time
from collections import defaultdict, deque
import math
import threading
_lock = threading.Lock()

_hits = {}  # {用户: deque([monotonic 时间戳, ...])}，单进程内存计数（多 worker 会各算各的 → N×LIMIT）
LIMIT = 10  # 每个用户每分钟最多 10 次（10 次 / WINDOW 秒，滑动窗口）
WINDOW = 60  # 时间窗 60 秒（滑动窗口）
_last_sweep = 0.0


def _prune(q, now: float) -> None:
    """弹出已经滑出窗口的时间戳（严格大于 WINDOW 才算过期）。"""
    while q and now - q[0] > WINDOW:
        q.popleft()


def _sweep_expired(now: float) -> None:
    """清理整桶都已过期（或空）的用户 key，避免字典随历史用户数一直变大。"""
    stale = [k for k, q in _hits.items() if not q or now - q[-1] > WINDOW]
    for k in stale:
        _hits.pop(k, None)


def rate_limit_hit(user: str) -> tuple:
    """返回 (limited, retry_after, remaining, reset)；计时用 time.monotonic()。"""
    global _last_sweep
    now = time.monotonic()
    with _lock:
        if now - _last_sweep > WINDOW:   # 每过一个窗口顺手扫一次过期空 key
            _sweep_expired(now)
            _last_sweep = now
        q = _hits.get(user)
        if q is None:
            q = deque()
            _hits[user] = q
        _prune(q, now)
        if len(q) >= LIMIT:
            # 窗口满：这次不计入，只给出最早一条滑出窗口还需的秒数
            wait = max(1, int(math.ceil(WINDOW - (now - q[0]))))
            return True, wait, 0, wait
        q.append(now)
        reset = int(math.ceil(max(0.0, WINDOW - (now - q[0]))))
        return False, 0, LIMIT - len(q), reset


def rate_limited(user: str) -> bool:
    """兼容旧调用：只返回是否被限（内部按用户桶计数）。"""
    limited, _retry, _remaining, _reset = rate_limit_hit(user)
    return limited
```

`/ask_ai_stream` 内（`main.py` 约 217-240 行）：

```python
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="未授权或登录已过期")

    # 限流按【鉴权后的用户】分桶：用 token 里验签过的 sub ...
    rl_user = "user:" + str(payload.get("sub"))
    limited, retry_after, remaining, reset = rate_limit_hit(rl_user)
    if limited:
        raise HTTPException(
            status_code=429,
            detail="请求太频繁，歇一分钟再来",
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(LIMIT),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(reset),
            },
        )
```

完整 diff 见 `loadtest/results/20261220-205626/ratelimit_changes.diff`（`git diff -- main.py` 的副本，仅限流这一块改动）。

## 三、旧 19/19 里哪些断言被替换了（按 IP → 按用户）

旧一轮的 19 个用例里，凡是“把 IP 当身份”的断言都**删除/改写**了，没有为了保留 19/19 而留下旧的 IP 语义：

| 旧用例（按 IP，已废弃） | 旧断言 | 新用例（按用户，替代它） | 新断言 |
| --- | --- | --- | --- |
| `same_ip_other_token_blocked` | 同 IP 换另一用户 → **仍 429** | `same_ip_other_user_ok` | 同 IP2 用户 B 打满后，换用户 A → **200** |
| `isolation_ipB_threshold` | 换 IP 用同一 token → 不受影响（新桶） | `same_user_diff_ip_429` | 同一用户 B 换 IP3 → **仍 429**（共用额度） |
| `xff_header_ignored`（旧：换 XFF 仍按连接 IP 计） | 同一 IP 换 XFF 第 11 次 429（证明按连接 IP） | `same_user_xff_429` | 同一用户 B 换 IP4 + 伪造 XFF → **仍 429**（XFF 不参与；按用户） |
| `isolation_ipA_threshold / isolation_ipB_threshold`（两个 IP） | 两个 IP 各 10 次互不影响 | `isolation_userD_threshold` / `isolation_userE_same_ip_threshold` | 同一 IP3 上用户 D 满 10 次后，用户 E 照样满 10 次 200（按用户隔离） |
| `concurrency_20_same_ip`（同 IP） | 同 IP 20 并发 → 10 放行 | `concurrency_20_same_user` | **同一用户 F** 20 并发（20 个连接/端口）→ 10 放行、10 个 429 |
| `sliding_*` / `recovery_*`（按 IP 的桶） | 同一 IP 的滑动窗口/恢复 | `sliding_*` / `recovery_*`（用户 L / 用户 B） | 同一**用户**的滑动窗口/恢复，并新增 `Retry-After` 递减验证 |
| `over_limit_N+2`（按 IP） | 单 IP 12 次第 11 次 429 | `over_limit_N+2`（用户 B） | 同一用户 12 次第 11 次 429 |
| `under_limit_N-1`（按 IP） | 单 IP 9 次全 200 | `under_limit_N-1`（用户 A） | 同一用户 9 次全 200 |
| — | — | `same_user_new_token_429`（新增） | 同一用户换新签发 JWT（同 sub、不同字符串）→ 仍 429 |
| — | — | `same_user_two_sessions_10 / _11_over`（新增） | 同一用户两个 session_id + 两个 IP 交替 → 第 11 次 429 |
| — | — | `429_headers_retry_after`（新增） | 429 带 Retry-After / X-RateLimit-Limit / Remaining / Reset |
| — | — | `unauthenticated_401_no_bucket`（新增） | 无 token/假 token 全 401，不进用户桶 |
| — | — | `bucket_keys_are_users`（新增） | `main._hits` 的 key 全是 `user:<sub>`，无任何测试 IP |

保留未变的部分：`health_not_limited_new_ip` → `health_not_limited`（/health 豁免）、`health_exempt_on_blocked_ip` → `health_exempt_on_blocked_user_ip`、`ask_ai_route_missing`（/ask_ai 仍 404）、`cost_429_no_llm`（成本核对）。

## 四、新测试矩阵结果（`results.csv`，27/27 PASS）

数据文件：`loadtest/results/20261220-205626/results.csv`；逐请求明细 `requests.csv`；机器可读 `summary.json`。

| case | 说明 | 用户 | 并发 | 请求 | 2xx | 429 | 5xx | first_429_at | reset_after_s | LLM 增量 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| under_limit_N-1 | 用户 A 连续 9 次（< 10） | A | 1 | 9 | 9 | 0 | 0 | — | — | 9 | PASS |
| over_limit_N+2 | 用户 B 连续 12 次：前 10 次 200，第 11 次起 429 | B | 1 | 12 | 10 | 2 | 0 | **11** | — | 10 | PASS |
| 429_headers_retry_after | 第 11 次 429 的响应头 | B | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| same_ip_other_user_ok | 同一 IP2 上 B 已打满，用户 A → 200 | A | 1 | 1 | 1 | 0 | 0 | — | — | 1 | PASS |
| same_ip_other_user_A_over | 同一 IP2 用户 A 第 11 次 → 429 | A | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| same_user_diff_ip_429 | 用户 B 换 IP3 → 429（共用额度） | B | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| same_user_xff_429 | 用户 B 换 IP4 + 伪造 XFF → 429 | B | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| same_user_new_token_429 | 用户 A 换新签发 JWT（同 sub、不同字符串）→ 429 | A | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| same_user_two_sessions_10 | 用户 C 交替两个 session_id、两个 IP 发 10 次 → 全 200 | C | 1 | 10 | 10 | 0 | 0 | — | — | 10 | PASS |
| same_user_two_sessions_11_over | 用户 C 第 11 次（再换 session_id）→ 429 | C | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| isolation_userD_threshold | 用户 D 在 IP3 发满 10 次 → 全 200 | D | 1 | 10 | 10 | 0 | 0 | — | — | 10 | PASS |
| isolation_userE_same_ip_threshold | 同一 IP3 用户 E 也发满 10 次 → 全 200 | E | 1 | 10 | 10 | 0 | 0 | — | — | 10 | PASS |
| isolation_userD_over | 用户 D 第 11 次 → 429 | D | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| isolation_userE_over | 用户 E 第 11 次 → 429 | E | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| concurrency_20_same_user | 同一用户 F Barrier 同时 20 个请求 | F | 20 | 20 | **10** | **10** | 0 | — | — | 10 | PASS |
| health_not_limited | GET /health 连续 15 次 → 全 200 | — | 1 | 15 | 15 | 0 | 0 | — | — | 0 | PASS |
| health_exempt_on_blocked_user_ip | 用户 A 已满桶的 IP1 上 GET /health → 200 | — | 1 | 1 | 1 | 0 | 0 | — | — | 0 | PASS |
| ask_ai_route_missing | POST /ask_ai → 404 | — | 1 | 1 | 0 | 0 | 0 | — | — | 0 | PASS |
| unauthenticated_401_no_bucket | 无 token ×5 + 假 token ×1 → 全 401；新用户 G 首次 → 200 | G | 1 | 7 | 1 | 0 | 0 | —（6 个 401） | — | 1 | PASS |
| sliding_t0_single | 用户 L t=0 发 1 次 → 200 | L | 1 | 1 | 1 | 0 | 0 | — | — | 1 | PASS |
| mid_window_429_retry_after_decreases | 用户 B 第 30 秒再发 → 仍 429，Retry-After 60→30 | B | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| sliding_t50_nine | 用户 L t=50s 再发 9 次 → 全 200 | L | 1 | 9 | 9 | 0 | 0 | — | — | 9 | PASS |
| sliding_t50_over | 用户 L t=50s 第 11 次 → 429，Retry-After=10 | L | 1 | 1 | 0 | 1 | 0 | 1 | — | 0 | PASS |
| sliding_partial_release_61s | 用户 L t≈61.5s 再发 1 次 → 200（滑动窗口） | L | 1 | 1 | 1 | 0 | 0 | — | **61.5** | 1 | PASS |
| recovery_after_window | 用户 B 等满窗口再发 1 次 → 200（恢复） | B | 1 | 1 | 1 | 0 | 0 | — | **64.8** | 1 | PASS |
| bucket_keys_are_users | `main._hits` 的 key 全是 `user:<sub>`，无 IP | — | — | — | — | — | — | — | — | — | PASS |
| cost_429_no_llm | 429 不触发 LLM / 不写库 / 无 COST 日志 | — | — | — | — | — | — | — | — | — | PASS |

**429 响应实测**（第 11 次，`over_limit` 用例）：

- 状态码 429，body `{"detail":"请求太频繁，歇一分钟再来"}`
- 响应头：`Retry-After: 60`、`X-RateLimit-Limit: 10`、`X-RateLimit-Remaining: 0`、`X-RateLimit-Reset: 60`
- 窗口中点（+30s）再请求：`Retry-After: 30`（随最早一条记录出窗的剩余时间递减）；t=50s 桶满时请求：`Retry-After: 10`（t=0 的那条 ~10s 后出窗）
- 并发 20 个中全部 10 个 429 都带合法 `Retry-After`

**成本核对实测**：

| 指标 | 数值 | 说明 |
| --- | --- | --- |
| mock LLM 总调用 | **73** | = `/ask_ai_stream` 2xx 总数 73 |
| 429 总数 | **21** | 其中触发 LLM 的：**0** |
| 测试库 `history` 行数 | **146** | = 2 × 73（每放行一次写 user+ai 两行）；429 没写库 |
| 日志「收到请求！」行数 | **73** | `main.py` 在限流之后才打日志 |
| 日志「COST session_id=」行数 | **0** | mock 不经过真实 `_stream`，也佐证 429 没调用 LLM |
| 测试结束时 `_hits` 残留 key | `['user:loadtest-user-B', 'user:loadtest-user-L']` | 只有仍活跃的两个用户；其余用户的桶被 `_sweep_expired` 清掉了 |

## 五、验收逐条对照

| 验收项 | 结果 | 证据 |
| --- | --- | --- |
| 同 IP、两个用户 → 互不影响：A 打满后 B 仍 200 | ✅ | `same_ip_other_user_ok`（IP2 上 B 满后 A 仍 200）；`isolation_userD/E_same_ip_threshold`（同 IP3 两用户各自满 10 次 200） |
| 同一用户、换 IP / XFF → 共用额度：合计第 11 次 429 | ✅ | `same_user_diff_ip_429`、`same_user_xff_429` |
| 同一用户、两个 session_id → 共用额度 | ✅ | `same_user_two_sessions_10`（10 次全 200）+ `_11_over`（第 11 次 429） |
| 单用户 20 并发 → 最多 10 个 2xx | ✅ | `concurrency_20_same_user`：20 并发 → 2xx=10、429=10、5xx=0、LLM 增量=10 |
| 429 带 Retry-After；429 不触发 LLM、不产生 COST | ✅ | `429_headers_retry_after`（Retry-After=60 / Limit=10 / Remaining=0 / Reset=60）；`cost_429_no_llm`（21 个 429 触发 LLM=0，COST 日志=0） |
| 窗口恢复；/health 仍豁免 | ✅ | `mid_window_429_retry_after_decreases`（+30s 仍 429）；`sliding_partial_release_61s`（+61.5s 放行 → 滑动窗口）；`recovery_after_window`（+64.8s → 200）；`health_not_limited`、`health_exempt_on_blocked_user_ip` |
| 同用户换新 token 仍共用桶（不是按 token 字符串） | ✅ | `same_user_new_token_429` |
| 401 不进入用户桶 | ✅ | `unauthenticated_401_no_bucket` |
| `/ask_ai` 仍不存在 | ✅ | `ask_ai_route_missing`（404） |
| 桶 key 是用户不是 IP | ✅ | `bucket_keys_are_users`：`main._hits` 里只有 `user:<sub>`，无任何测试 IP |

**总体判定：全部通过，27/27 PASS。**

## 六、`pytest -q` 结果

```
.....                                                                    [100%]
5 passed in 1.45s
```

（`test_basic.py` 里的 `test_限流第11次被拒` 用 `rate_limited(key)` + `_hits.clear()`，通过保留的 `rate_limited()` 兼容封装继续通过；没有回归。跑 pytest 用的临时 DB/日志在系统临时目录，没碰项目 `chat.db` / `app.log`，前后 mtime/size 一致。）

## 七、风险与说明（不改，仅记录）

1. **多 worker 仍是 N×10**：`_hits` 是单进程内存，`Dockerfile` CMD 无 `--workers`、`README` 用 `uvicorn main:app --reload`、`deploy.py` 用该镜像单容器启动 → 当前单 worker 计数一致；一旦 `--workers N` 或多实例横向扩容，每个进程各自计数，实际变成 N×10。要跨进程一致需共享存储（Redis/网关限流），本次按约束未引入。
2. **所有密码登录用户共享 `web-user` 桶**：`/login` 签发的 `sub` 固定是 `"web-user"`，所以用密码登录的不同人共用一个 10 次/分额度；邀请码登录的各自独立（`key:<label>`）。这是现有鉴权模型的直接结果，如需按人隔离需改 `/login` 的身份标识（未改）。
3. **单进程内滑动窗口是精确的**：`time.monotonic()` + 锁；多 worker 下每个进程各自精确。
4. **`X-RateLimit-*` 只在 429 响应上返回**（2xx 未加剩余次数头；题述为可选）。
5. **XFF / nginx 不再参与限流**：应用层已完全不用 `client.host`；无论反代怎么传 XFF，桶只由验签后的 `sub` 决定。uvicorn 的 `ProxyHeadersMiddleware` 仍可能改写 `client`，但对限流无影响。（如果日志里有 `client.host` 依赖，那不在本次范围。）

## 八、复现命令

```powershell
cd D:\Python学习区\AI调试接口
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe loadtest/run_loadtest.py
# 或写回本次目录（会先清空该目录下的 _work 临时库/日志）：
.venv\Scripts\python.exe loadtest/run_loadtest.py --out 20261220-205626
```

- loadtest 约 75 秒（含 ~50s + 11.5s 等待以证明滑动窗口/恢复），不访问外网、不调模型、不产生费用；
- 依赖 `.venv` 与根目录 `.env` 的 `JWT_SECRET`（仅本地签发测试 token，不打印不落盘）。

## 九、产出文件

| 文件 | 内容 |
| --- | --- |
| `loadtest/run_loadtest.py` | 更新后的按用户限流验证脚本（27 个用例） |
| `loadtest/README.md` | 更新后的运行说明与用例表 |
| `loadtest/results/20261220-205626/results.csv` | 27 个用例汇总 |
| `loadtest/results/20261220-205626/requests.csv` | 逐请求明细（含 status / retry_after / rl_* / llm_delta） |
| `loadtest/results/20261220-205626/report.md` | 本报告 |
| `loadtest/results/20261220-205626/summary.json` | 机器可读汇总 |
| `loadtest/results/20261220-205626/ratelimit_changes.diff` | `git diff -- main.py` 的副本（仅限流改动） |
| `loadtest/results/20261220-205626/_work/` | 运行期临时 SQLite 与日志 |
| `loadtest/results/20261219-204544/` | 旧一轮（按 IP）报告，原样保留 |

---
*本次改动仅 `main.py`（限流按用户分桶 / monotonic 计时 / 清理空 key / 429 响应头）与 `loadtest/` 下的脚本、README、新结果目录；未改模型、system prompt、检索、`rule.txt`、eval 20 题、评分、接口；未 `git add -A`、未提交、未 push、未部署。*
