#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""限流验证脚本（第二轮：按【鉴权用户】分桶）——只读应用代码 + 运行时 monkeypatch LLM，不改任何应用文件。

被测实现（main.py）：
- 桶 key = 验签后 token 里的 sub（"user:<sub>"），不是 IP、不是 session_id、不是原始 token 字符串；
- 阈值 10 次 / 60 秒滑动窗口（time.monotonic 计时），进程内内存计数；
- 429 带 Retry-After / X-RateLimit-Limit / X-RateLimit-Remaining / X-RateLimit-Reset；
- 401 不进桶；/health 豁免；/ask_ai 不存在（404）。

做法：
- 用 Starlette TestClient 调真实路由（鉴权 / 限流 / 写库 / 日志都是真的）；
- 只把 services.ask_llm_stream 在运行时替换成 mock（计数 + 50ms 延迟），不真调模型、不产生费用；
- 用不同的测试 IP（RFC 5737 文档段）和不同的 token / session_id 验证“桶跟着用户走”；
- 运行期数据库和日志都指向 loadtest/results/<时间戳>/_work/，不碰项目里的 chat.db / app.log；
- 只从项目根目录 .env 加载配置（签发测试 token 用），不打印、不落盘任何 key。

用法（任意目录）：
    .venv/Scripts/python.exe loadtest/run_loadtest.py
    .venv/Scripts/python.exe loadtest/run_loadtest.py --out 20261220-205626
"""
import argparse
import asyncio
import csv
import json
import os
import sys
import threading
import time
from pathlib import Path

LOADTEST_DIR = Path(__file__).resolve().parent
ROOT = LOADTEST_DIR.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

# 测试 IP（RFC 5737 文档保留段，不会和真实地址冲突）
IP1 = "198.51.100.31"
IP2 = "198.51.100.32"
IP3 = "198.51.100.33"
IP4 = "198.51.100.34"
IP5 = "198.51.100.35"
IP6 = "198.51.100.36"

RECORDS = []        # 每条请求的明细
ROWS = []           # 每个用例的汇总


def load_env():
    from dotenv import dotenv_values, load_dotenv
    env_path = ROOT / ".env"
    if not env_path.exists():
        sys.exit("[loadtest] 找不到项目根目录 .env，无法签发测试 token；未发起任何请求。")
    vals = dotenv_values(env_path)
    if not (vals.get("JWT_SECRET") or "").strip():
        sys.exit("[loadtest] .env 缺少 JWT_SECRET；未发起任何请求。")
    load_dotenv(dotenv_path=env_path, override=True)  # 只用本地配置；不打印任何值


def sleep_until(target_mono):
    while True:
        left = target_mono - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, 0.5))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="", help="结果目录名（默认当前时间戳）")
    args = ap.parse_args()
    ts = args.out or time.strftime("%Y%m%d-%H%M%S")
    out_dir = LOADTEST_DIR / "results" / ts
    work_dir = out_dir / "_work"
    work_dir.mkdir(parents=True, exist_ok=True)
    for p in work_dir.glob("*"):      # 同一 --out 重跑时先清掉上次的临时 DB / 日志，保证计数可复现
        if p.is_file():
            p.unlink()

    load_env()
    os.environ["LOG_FILE"] = str(work_dir / "loadtest_app.log")
    os.environ.setdefault("LOG_LEVEL", "INFO")

    import database
    database.DB_NAME = str(work_dir / "loadtest.db")

    import main  # 导入时用上面的临时 DB 初始化表结构
    import services
    import auth
    from starlette.testclient import TestClient

    LIMIT, WINDOW = main.LIMIT, main.WINDOW
    print(f"[loadtest] 读到的真实配置：LIMIT={LIMIT}, WINDOW={WINDOW}, 维度=user(sub), 存储=内存", flush=True)
    if (LIMIT, WINDOW) != (10, 60):
        sys.exit(f"[loadtest] 实际配置不是 10/60（是 {LIMIT}/{WINDOW}），按约定先停，不按错误假设跑。")
    main._hits.clear()

    # ---- 运行时替换 LLM：只保留路由 + 鉴权 + 限流 + 写库 + 日志 ----
    llm = {"calls": 0}

    async def fake_ask_llm_stream(question, history_list, session_id):
        llm["calls"] += 1
        await asyncio.sleep(0.05)      # 让并发请求在“模型出字”期间真正重叠
        yield "（mock 回复）超时申诉要点：报备、留证据。"

    services.ask_llm_stream = fake_ask_llm_stream

    # 两套 token 用户 + 一个“同一用户的新 token”（同样 sub、不同 JWT 字符串）
    UA, UB, UC, UD, UE = "loadtest-user-A", "loadtest-user-B", "loadtest-user-C", "loadtest-user-D", "loadtest-user-E"
    tok = {
        "A": auth.create_token(UA),
        "B": auth.create_token(UB),
        "C": auth.create_token(UC),
        "D": auth.create_token(UD),
        "E": auth.create_token(UE),
    }
    # 模拟“用户 A 之后重新登录拿到的新 token”：同一 sub、不同 exp（所以 JWT 字符串不同）
    import datetime as _dt
    import jwt as _jwt
    tok["A2"] = _jwt.encode(
        {"sub": UA, "exp": _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=6, hours=1)},
        auth.SECRET, algorithm=auth.ALGO)
    assert tok["A2"] != tok["A"] and auth.verify_token(tok["A2"])["sub"] == auth.verify_token(tok["A"])["sub"]

    _clients = {}

    def client_for(ip, port=50000):
        key = (ip, port)
        if key not in _clients:
            _clients[key] = TestClient(main.app, client=(ip, port))
        return _clients[key]

    def call(case, ip, seq, token, token_label="A", headers=None, session_id=None):
        """/ask_ai_stream 一次请求，记录状态 / 耗时 / LLM 计数器 / 限流响应头。"""
        cl = client_for(ip)
        before = llm["calls"]
        h = {"Authorization": "Bearer " + token} if token else {}
        if headers:
            h.update(headers)
        t0 = time.perf_counter()
        r = cl.post("/ask_ai_stream",
                    json={"session_id": session_id or f"loadtest-{case}-{seq}", "question": "限流验证用短问题"},
                    headers=h)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        rec = {
            "case": case, "seq": seq, "ip": ip, "token": token_label,
            "session_id": session_id or f"loadtest-{case}-{seq}",
            "status": r.status_code, "elapsed_ms": ms,
            "llm_calls_after": llm["calls"], "llm_delta": llm["calls"] - before,
            "retry_after": "", "rl_limit": "", "rl_remaining": "", "rl_reset": "",
            "detail": "",
        }
        try:
            j = r.json()
            rec["detail"] = str(j.get("detail", ""))[:80]
        except Exception:
            rec["detail"] = (r.text or "")[:80].replace("\n", " ")
        hdr = {k.lower(): v for k, v in r.headers.items()}
        if "retry-after" in hdr:
            rec["retry_after"] = hdr["retry-after"]
        if "x-ratelimit-limit" in hdr:
            rec["rl_limit"] = hdr["x-ratelimit-limit"]
            rec["rl_remaining"] = hdr.get("x-ratelimit-remaining", "")
            rec["rl_reset"] = hdr.get("x-ratelimit-reset", "")
        RECORDS.append(rec)
        return rec

    def add_row(case, desc, recs, concurrency=1, reset_after_s="", passed=True, notes="", user=""):
        st = [r["status"] for r in recs]
        c2 = sum(1 for s in st if isinstance(s, int) and 200 <= s < 300)
        c429 = st.count(429)
        c5 = sum(1 for s in st if isinstance(s, int) and 500 <= s < 600)
        other = len(st) - c2 - c429 - c5
        first_429 = (st.index(429) + 1) if (429 in st and concurrency == 1) else ""
        ROWS.append({
            "case": case, "description": desc, "user": user, "concurrency": concurrency,
            "requests": len(st), "2xx": c2, "429": c429, "5xx": c5, "other": other,
            "first_429_at": first_429, "reset_after_s": reset_after_s,
            "llm_calls_delta": sum(r.get("llm_delta", 0) for r in recs),
            "pass": "PASS" if passed else "FAIL", "notes": notes,
        })
        print(f"[{'PASS' if passed else 'FAIL'}] {case}: requests={len(st)} 2xx={c2} 429={c429} 5xx={c5} other={other} first_429_at={first_429} reset_after_s={reset_after_s} llm_delta={sum(r.get('llm_delta', 0) for r in recs)}", flush=True)

    W = WINDOW

    # ---------- 用例 1：单用户低于阈值 N-1=9 次（IP1） ----------
    recs = [call("under_limit", IP1, i, tok["A"]) for i in range(1, LIMIT)]
    add_row("under_limit_N-1", f"用户 A 在 IP1 连续 {LIMIT-1} 次（< 阈值 {LIMIT}）→ 全部 200", recs, user="A",
            passed=all(r["status"] == 200 for r in recs) and sum(r["llm_delta"] for r in recs) == LIMIT - 1)

    # ---------- 用例 2：同用户超过阈值 N+2=12 次（IP2，用新的用户 B 保证桶是干净的）----------
    t0_over = time.monotonic()
    recs = [call("over_limit", IP2, i, tok["B"]) for i in range(1, LIMIT + 3)]
    st = [r["status"] for r in recs]
    first429 = recs[LIMIT]          # 第 11 次
    over_pass = (st == [200] * LIMIT + [429, 429] and sum(r["llm_delta"] for r in recs) == LIMIT)
    over_ra = int(first429["retry_after"]) if first429["retry_after"].isdigit() else None
    over_hdr_ok = (over_ra is not None and 55 <= over_ra <= 60 and first429["rl_limit"] == str(LIMIT)
                   and first429["rl_remaining"] == "0" and first429["rl_reset"].isdigit() and int(first429["rl_reset"]) == over_ra)
    add_row("over_limit_N+2", f"用户 B 在 IP2 连续 {LIMIT+2} 次：前 {LIMIT} 次 200，第 {LIMIT+1} 次起 429", recs, user="B",
            passed=over_pass, notes="first_429_at=11 即第 N+1 次开始被拒")
    add_row("429_headers_retry_after", "第 11 次的 429 响应带 Retry-After(≈60 整数秒) + X-RateLimit-Limit/Remaining/Reset",
            [first429], user="B", passed=over_hdr_ok,
            notes=f"Retry-After={first429['retry_after']} Limit={first429['rl_limit']} Remaining={first429['rl_remaining']} Reset={first429['rl_reset']} body={first429['detail']!r}")

    # ---------- 用例 3：同 IP、两个用户互不影响：B 打满后，同一 IP 上用户 A 仍 200 ----------
    r = call("iso_same_ip_other_user", IP2, 13, tok["A"], token_label="A")
    add_row("same_ip_other_user_ok", "同一 IP2 上用户 B 已打满，用户 A 再发 1 次 → 200（按用户隔离，不是按 IP）",
            [r], user="A", passed=r["status"] == 200 and r["llm_delta"] == 1)
    # 用户 A 在 IP2 继续发到满（此前 9 次 + 这 1 次 = 10）→ 再来 1 次 429
    r = call("iso_same_ip_other_user", IP2, 14, tok["A"], token_label="A")
    add_row("same_ip_other_user_A_over", "用户 A 在同一 IP2 第 11 次 → 429（自己的桶满了，与 B 无关）",
            [r], user="A", passed=r["status"] == 429 and r["llm_delta"] == 0 and r["retry_after"].isdigit())

    # ---------- 用例 4：同一用户换 IP / 换 XFF / 换 token → 共用额度 ----------
    r = call("same_user_diff_ip", IP3, 15, tok["B"], token_label="B")
    add_row("same_user_diff_ip_429", "用户 B 换到 IP3 再发 1 次 → 429（同一用户换 IP 共用额度）",
            [r], user="B", passed=r["status"] == 429 and r["llm_delta"] == 0)
    r = call("same_user_diff_xff", IP4, 16, tok["B"], token_label="B", headers={"X-Forwarded-For": "203.0.113.200"})
    add_row("same_user_xff_429", "用户 B 换 IP4 并带伪造的 X-Forwarded-For → 仍 429（XFF 不参与分桶）",
            [r], user="B", passed=r["status"] == 429 and r["llm_delta"] == 0)
    # 同一用户 A 换一枚新签发的 token（同一 sub、不同 JWT 字符串）→ 仍 429
    r2 = call("same_user_new_token", IP5, 18, tok["A2"], token_label="A2(new JWT, same sub)")
    add_row("same_user_new_token_429", "用户 A 换一枚新签发的 token（同一 sub、不同 JWT 字符串）再发 1 次 → 仍 429（桶按 sub 不按 token 字符串）",
            [r2], user="A", passed=r2["status"] == 429 and r2["llm_delta"] == 0)

    # ---------- 用例 5：同一用户两个 session_id 共用额度 ----------
    recs = []
    for i in range(1, LIMIT + 1):
        ip = IP1 if i % 2 else IP3
        recs.append(call("same_user_two_sessions", ip, i, tok["C"], token_label="C",
                         session_id="loadtest-session-C-1" if i % 2 else "loadtest-session-C-2"))
    add_row("same_user_two_sessions_10", "用户 C 交替用两个 session_id、在 IP1/IP3 之间切换，发 10 次 → 全 200",
            recs, user="C", passed=all(r["status"] == 200 for r in recs))
    r = call("same_user_two_sessions", IP1, 11, tok["C"], token_label="C", session_id="loadtest-session-C-3")
    add_row("same_user_two_sessions_11_over", "用户 C 第 11 次（又换了一个 session_id）→ 429：session_id 不影响分桶",
            [r], user="C", passed=r["status"] == 429 and r["llm_delta"] == 0)

    # ---------- 用例 6：不同用户各到阈值互不影响（同 IP3）----------
    recs = [call("iso_user_D", IP3, i, tok["D"], token_label="D") for i in range(1, LIMIT + 1)]
    add_row("isolation_userD_threshold", "用户 D 在 IP3 发满 10 次 → 全 200", recs, user="D",
            passed=all(r["status"] == 200 for r in recs))
    recs = [call("iso_user_E", IP3, i, tok["E"], token_label="E") for i in range(1, LIMIT + 1)]
    add_row("isolation_userE_same_ip_threshold", "同一 IP3 上用户 E 也发满 10 次 → 全 200（与 D 互不影响）",
            recs, user="E", passed=all(r["status"] == 200 for r in recs))
    rD = call("iso_user_D", IP3, 11, tok["D"], token_label="D")
    rE = call("iso_user_E", IP3, 11, tok["E"], token_label="E")
    add_row("isolation_userD_over", "用户 D 第 11 次 → 429", [rD], user="D", passed=rD["status"] == 429 and rD["llm_delta"] == 0)
    add_row("isolation_userE_over", "用户 E 第 11 次 → 429", [rE], user="E", passed=rE["status"] == 429 and rE["llm_delta"] == 0)

    # ---------- 用例 7：单用户 20 并发 → 最多 10 个 2xx ----------
    UF = "loadtest-user-F"
    tokF = auth.create_token(UF)
    N_CONC = 20
    barrier = threading.Barrier(N_CONC)
    conc_results = [None] * N_CONC

    def worker(i):
        cl = client_for(IP6, 50000 + i)   # 20 个不同端口/连接，甚至换 IP 也一样：桶只看用户
        try:
            barrier.wait(timeout=20)
            t0 = time.perf_counter()
            r = cl.post("/ask_ai_stream",
                        json={"session_id": f"loadtest-conc-{i}", "question": "限流验证并发"},
                        headers={"Authorization": "Bearer " + tokF})
            hdr = {k.lower(): v for k, v in r.headers.items()}
            try:
                detail = str(r.json().get("detail", ""))[:80]
            except Exception:
                detail = (r.text or "")[:80].replace("\n", " ")
            conc_results[i] = {
                "case": "concurrency", "seq": i + 1, "ip": IP6, "token": "F",
                "session_id": f"loadtest-conc-{i}", "status": r.status_code,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                "llm_delta": 0, "detail": detail,
                "retry_after": hdr.get("retry-after", ""), "rl_limit": hdr.get("x-ratelimit-limit", ""),
                "rl_remaining": hdr.get("x-ratelimit-remaining", ""), "rl_reset": hdr.get("x-ratelimit-reset", ""),
            }
        except Exception as e:  # noqa: BLE001
            conc_results[i] = {"case": "concurrency", "seq": i + 1, "ip": IP6, "token": "F",
                               "session_id": f"loadtest-conc-{i}", "status": 0, "elapsed_ms": 0,
                               "llm_delta": 0, "detail": f"EXC: {e}", "retry_after": "", "rl_limit": "", "rl_remaining": "", "rl_reset": ""}

    llm_before_conc = llm["calls"]
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(N_CONC)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    llm_after_conc = llm["calls"]
    conc_recs = [r for r in conc_results if r]
    for r in conc_recs:
        r["llm_calls_after"] = llm_after_conc
    ok_recs = [r for r in conc_recs if r["status"] == 200]
    for i, r in enumerate(ok_recs):  # 把这次并发造成的 LLM 增量分摊到被放行的记录上，便于汇总
        r["llm_delta"] = 1 if i < (llm_after_conc - llm_before_conc) else 0
    RECORDS.extend(conc_recs)
    c2 = sum(1 for r in conc_recs if r["status"] == 200)
    c429 = sum(1 for r in conc_recs if r["status"] == 429)
    ra_ok = all(str(r.get("retry_after", "")).isdigit() for r in conc_recs if r["status"] == 429)
    conc_pass = c2 == LIMIT and c429 == N_CONC - LIMIT and (llm_after_conc - llm_before_conc) == LIMIT and ra_ok
    add_row("concurrency_20_same_user", f"同一用户 F 用 Barrier 同时发 {N_CONC} 个请求：最多放行 {LIMIT} 个",
            conc_recs, concurrency=N_CONC, user="F", passed=conc_pass,
            notes=f"并发下放行 {c2} 个（阈值 {LIMIT}），其余 {c429} 个 429（全部带 Retry-After={ra_ok}）；LLM 调用增量 {llm_after_conc - llm_before_conc}")

    # ---------- 用例 8：路由（/health 豁免、/ask_ai 不存在）----------
    cl_h = client_for(IP1)
    health_statuses = [cl_h.get("/health").status_code for _ in range(15)]
    add_row("health_not_limited", "连续 GET /health 15 次 → 全部 200，不受限流",
            [{"status": s, "llm_delta": 0} for s in health_statuses],
            passed=all(s == 200 for s in health_statuses))
    hs_blocked_user = cl_h.get("/health").status_code   # IP1 上用户 A 刚才已经满桶
    add_row("health_exempt_on_blocked_user_ip", "用户 A 已满桶的 IP1 上 GET /health → 仍 200（/health 豁免）",
            [{"status": hs_blocked_user, "llm_delta": 0}], passed=hs_blocked_user == 200)
    r_ask_ai = cl_h.post("/ask_ai", json={"session_id": "loadtest-askai", "question": "x"},
                         headers={"Authorization": "Bearer " + tok["D"]})
    add_row("ask_ai_route_missing", "POST /ask_ai → 404：仓库里没有该路由（只有 /ask_ai_stream）",
            [{"status": r_ask_ai.status_code, "llm_delta": 0}], passed=r_ask_ai.status_code == 404,
            notes="不新开 /ask_ai；仅记录其不存在")

    # ---------- 用例 9：401 不进用户桶 ----------
    cl_unauth = client_for(IP4)
    unauth = [cl_unauth.post("/ask_ai_stream", json={"session_id": "loadtest-unauth", "question": "x"}).status_code for _ in range(5)]
    bad_tok = cl_unauth.post("/ask_ai_stream", json={"session_id": "loadtest-badtok", "question": "x"},
                             headers={"Authorization": "Bearer not-a-real-token"}).status_code
    UG = "loadtest-user-G"
    rG = call("auth_401_no_bucket", IP4, 1, auth.create_token(UG), token_label="G")
    add_row("unauthenticated_401_no_bucket", "无 token 5 次 + 假 token 1 次 → 全 401；随后新用户 G 首次请求 → 200（401 不占任何用户桶）",
            [{"status": s, "llm_delta": 0} for s in unauth + [bad_tok]] + [rG],
            passed=all(s == 401 for s in unauth + [bad_tok]) and rG["status"] == 200 and rG["llm_delta"] == 1,
            notes="未登录/鉴权失败交给 401，不进用户桶")

    # ---------- 用例 10：Retry-After 随等待递减（用 B 的桶，已被封且记录在案）----------
    # ---------- 用例 11/12：滑动窗口与恢复 ----------
    UL = "loadtest-user-L"
    tokL = auth.create_token(UL)
    t0_ul = time.monotonic()
    r0 = call("sliding", IP1, 0, tokL, token_label="L")
    add_row("sliding_t0_single", "滑动窗口证明：用户 L 在 t=0 发 1 次 → 200", [r0], user="L", passed=r0["status"] == 200)

    # 等到用户 B 首个请求 +30s：窗口中点仍应被封，且 Retry-After 应已递减到 ~30
    sleep_until(t0_over + W / 2)
    mid = call("recovery", IP5, 19, tok["B"], token_label="B")
    mid_ra = int(mid["retry_after"]) if mid["retry_after"].isdigit() else None
    mid_ok = (mid["status"] == 429 and mid["llm_delta"] == 0 and mid_ra is not None and 20 <= mid_ra <= 32
              and over_ra is not None and mid_ra < over_ra)
    add_row("mid_window_429_retry_after_decreases", f"被拒后等到第 {W//2} 秒（窗口中点）再发 1 次 → 仍 429，Retry-After 从 {over_ra} 降到 {mid_ra}",
            [mid], user="B", passed=mid_ok,
            notes=f"Retry-After 初始 {over_ra}s → 中点 {mid_ra}s，说明它按最早一条记录出窗的剩余时间动态计算")

    # 等到用户 L t=0 + 50s：再发 9 次（桶内 1+9=10）→ 全 200；紧接着再发 1 次 → 429
    sleep_until(t0_ul + 50)
    recs9 = [call("sliding", IP1, i, tokL, token_label="L") for i in range(1, LIMIT)]
    add_row("sliding_t50_nine", "t=50s 用户 L 再发 9 次（窗口内共 10 次）→ 全部 200", recs9, user="L",
            passed=all(r["status"] == 200 for r in recs9))
    over = call("sliding", IP1, 10, tokL, token_label="L")
    over_raL = int(over["retry_after"]) if over["retry_after"].isdigit() else None
    add_row("sliding_t50_over", "t=50s 用户 L 第 11 次 → 429（窗口满），Retry-After≈10 秒（t=0 那条还剩 ~10s 出窗）",
            [over], user="L", passed=over["status"] == 429 and over["llm_delta"] == 0 and over_raL is not None and 5 <= over_raL <= 11,
            notes=f"Retry-After={over['retry_after']}（t=0 的那条 ~10s 后滑出窗口）")

    # 等到用户 L t=0 + WINDOW + 1.5s：t=0 那 1 条已过期（>60s），t=50s 的 9 条仍在 → 应放行 1 次
    sleep_until(t0_ul + W + 1.5)
    t_ok = time.monotonic()
    rel = call("sliding", IP1, 11, tokL, token_label="L")
    reset_s = round(t_ok - t0_ul, 2)
    add_row("sliding_partial_release_61s", "t≈61.5s 用户 L 再发 1 次 → 200：t=0 的 1 条已滚出窗口、t=50s 的 9 条仍在 → 证明是滑动窗口",
            [rel], user="L", reset_after_s=reset_s, passed=rel["status"] == 200,
            notes=f"若为从 t=50s 起算的固定窗口，此时应仍被拒；实际放行，reset_after_s={reset_s}（自 t=0 起）")

    # 用户 B：首个请求已过 > W+1.5s → 应恢复 200
    t_rec = time.monotonic()
    rec_ok = call("recovery", IP5, 20, tok["B"], token_label="B")
    if rec_ok["status"] != 200:
        time.sleep(2.5)
        rec_ok = call("recovery", IP5, 21, tok["B"], token_label="B")
        t_rec = time.monotonic()
    rec_reset = round(t_rec - t0_over, 2)
    add_row("recovery_after_window", f"用户 B 封禁后等满一个窗口（约 {W}+ 秒）再发 1 次 → 200 恢复",
            [rec_ok], user="B", reset_after_s=rec_reset, passed=rec_ok["status"] == 200,
            notes=f"reset_after_s≈{rec_reset}（自用户 B 首次请求起算）")

    # ---------- 用例 13：桶 key 是用户，不是 IP ----------
    keys_now = [k for k in main._hits.keys()]
    ip_like = [k for k in keys_now if any(part in k for part in ("198.51.100", "127.0.0.1", "testclient", "203.0.113"))]
    non_user = [k for k in keys_now if not k.startswith("user:")]
    add_row("bucket_keys_are_users", "检查 main._hits 的 key：应全部是 user:<sub>，不含任何测试 IP",
            [], passed=(not ip_like and not non_user and len(keys_now) > 0),
            notes=f"keys={sorted(keys_now)} | ip_like={ip_like} | non_user={non_user}")

    # ---------- 用例 14：成本（429 是否调用 LLM / 写库 / 打 COST 日志）----------
    time.sleep(0.3)
    ask_stream_2xx = sum(1 for r in RECORDS if isinstance(r.get("status"), int) and r["status"] == 200 and "llm_calls_after" in r)
    recs_429 = [r for r in RECORDS if r.get("status") == 429]
    bad_429 = [r for r in recs_429 if r.get("llm_delta", 0) != 0]
    llm_total = llm["calls"]
    import sqlite3
    try:
        conn = sqlite3.connect(database.DB_NAME)
        db_rows = conn.execute("SELECT COUNT(*) FROM history").fetchone()[0]
        conn.close()
    except Exception as e:  # noqa: BLE001
        db_rows = f"ERR {e}"
    log_path = Path(os.environ["LOG_FILE"])
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    got_req_lines = sum(1 for l in log_text.splitlines() if "收到请求！" in l)
    cost_lines = sum(1 for l in log_text.splitlines() if "COST session_id=" in l)
    cost_ok = (len(bad_429) == 0 and llm_total == ask_stream_2xx and db_rows == 2 * ask_stream_2xx
               and got_req_lines == ask_stream_2xx and cost_lines == 0)
    add_row("cost_429_no_llm", "429 请求不触发 LLM、不写库、无 COST 日志：核对 LLM 计数 / DB 行数 / 日志行数",
            [], passed=cost_ok,
            notes=(f"LLM 总调用={llm_total}，/ask_ai_stream 2xx={ask_stream_2xx}，429 数={len(recs_429)}（其中触发 LLM 的={len(bad_429)}），"
                   f"history 表行数={db_rows}（应为 2×2xx={2*ask_stream_2xx}），“收到请求”日志={got_req_lines}，COST 日志={cost_lines}"))

    # ---------- 写出结果 ----------
    res_csv = out_dir / "results.csv"
    fields = ["case", "description", "user", "concurrency", "requests", "2xx", "429", "5xx", "other",
              "first_429_at", "reset_after_s", "llm_calls_delta", "pass", "notes"]
    with open(res_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in ROWS:
            w.writerow({k: row.get(k, "") for k in fields})

    req_csv = out_dir / "requests.csv"
    rfields = ["case", "seq", "ip", "token", "session_id", "status", "elapsed_ms", "llm_calls_after", "llm_delta",
               "retry_after", "rl_limit", "rl_remaining", "rl_reset", "detail"]
    with open(req_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rfields)
        w.writeheader()
        for r in RECORDS:
            w.writerow({k: r.get(k, "") for k in rfields})

    summary = {
        "timestamp": ts,
        "config_read_from_code": {
            "file": "main.py", "limit": LIMIT, "window_s": WINDOW, "window_type": "sliding (deque of monotonic timestamps)",
            "dimension": "authenticated user: 'user:' + JWT sub (verified)", "storage": "in-process memory dict(user -> deque) + threading.Lock",
            "clock": "time.monotonic()", "empty_key_cleanup": "_sweep_expired() once per WINDOW + pop stale keys",
            "http_429_headers": ["Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset"],
            "routes_limited": ["POST /ask_ai_stream"], "routes_not_limited": ["/", "/health", "/login", "/auth/key"],
            "ask_ai_route_exists": False, "workers_default": "1 (Dockerfile CMD 无 --workers；README: uvicorn main:app --reload)",
            "xff_participates": False,
        },
        "all_pass": all(r["pass"] == "PASS" for r in ROWS),
        "cases": {r["case"]: {"pass": r["pass"], "requests": r["requests"], "2xx": r["2xx"], "429": r["429"],
                              "first_429_at": r["first_429_at"], "reset_after_s": r["reset_after_s"],
                              "llm_calls_delta": r["llm_calls_delta"], "notes": r["notes"]} for r in ROWS},
        "llm_total_calls": llm_total, "ask_stream_2xx": ask_stream_2xx, "requests_429": len(recs_429),
        "requests_429_that_called_llm": len(bad_429), "db_history_rows": db_rows,
        "log_got_request_lines": got_req_lines, "log_cost_lines": cost_lines,
        "bucket_keys_after_test": sorted(main._hits.keys()),
        "mock_note": "services.ask_llm_stream 在运行时被替换为 mock（计数 + 50ms 延迟），其余鉴权/限流/写库/日志均为真实代码",
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[loadtest] all_pass={summary['all_pass']} -> {res_csv}", flush=True)
    print(f"[loadtest] 429 first: Retry-After={first429['retry_after']} Limit={first429['rl_limit']} Remaining={first429['rl_remaining']} Reset={first429['rl_reset']} body={first429['detail']!r}", flush=True)


if __name__ == "__main__":
    main()
