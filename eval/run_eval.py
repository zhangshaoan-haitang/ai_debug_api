#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""跑单小助手 20 问评估脚本（只读产品代码，所有产出都写在 eval/ 内）。

用法（任意目录均可）：
    .venv/Scripts/python.exe eval/run_eval.py
    .venv/Scripts/python.exe eval/run_eval.py --ids A1,D1      # 只补跑指定题

行为：
- 从 eval/questions.json 读取题目；
- 只加载项目根目录的本地 .env（不打印、不落盘任何 key 的值）；
- 用 Starlette TestClient 调生产同一个 POST /ask_ai_stream 接口（同一套 RAG + LLM 链路），
  完整收完流式文本再落盘；
- 每题独立 session_id；题与题之间至少间隔 7 秒；
- 遇到 429 等 60 秒只重试 1 次；其他错误如实记为 error，不伪造答案；
- 运行时的日志、临时 SQLite 都指向 eval/results/<时间戳>/_work/，不改项目里的 app.log / chat.db。
"""
import argparse
import contextlib
import csv
import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

GAP_SECONDS = 7          # 题与题之间最少间隔
RETRY_429_WAIT = 60      # 429 等待秒数（只重试 1 次）


def load_project_env():
    """只读本地 .env；返回各配置项是否存在（绝不返回值本身）。"""
    from dotenv import dotenv_values, load_dotenv

    env_path = ROOT / ".env"
    if not env_path.exists():
        sys.exit("[eval] 找不到项目根目录的 .env，无法加载本地 LLM 配置；未发起任何请求。")
    vals = dotenv_values(env_path)
    need = ["DEEPSEEK_API_KEY", "SILICONFLOW_API_KEY", "JWT_SECRET"]
    missing = [k for k in need if not (vals.get(k) or "").strip()]
    if missing:
        sys.exit(f"[eval] .env 缺少必要配置：{missing}；未发起任何请求。")
    if not (vals.get("DEEPSEEK_API_KEY") or "").strip() and not (vals.get("SILICONFLOW_API_KEY") or "").strip():
        sys.exit("[eval] .env 里没有任何可用的 LLM key；未发起任何请求。")
    load_dotenv(dotenv_path=env_path, override=True)  # 只用本地配置
    return sorted(k for k, v in vals.items() if (v or "").strip())


def main():
    ap = argparse.ArgumentParser(description="跑单小助手 20 问评估")
    ap.add_argument("--ids", default="", help="只跑这些题号（逗号分隔，如 A1,D1）；默认全部")
    ap.add_argument("--out", default="", help="结果目录名（默认用当前时间戳）")
    args = ap.parse_args()

    qfile = EVAL_DIR / "questions.json"
    qdata = json.loads(qfile.read_text(encoding="utf-8"))
    all_questions = qdata["questions"]
    questions = all_questions
    if args.ids:
        want = [x.strip().upper() for x in args.ids.split(",") if x.strip()]
        by_id = {q["id"]: q for q in all_questions}
        bad = [x for x in want if x not in by_id]
        if bad:
            sys.exit(f"[eval] 未知题号: {bad}")
        questions = [by_id[x] for x in want]

    ts = args.out or time.strftime("%Y%m%d-%H%M%S")
    out_dir = EVAL_DIR / "results" / ts
    work_dir = out_dir / "_work"
    work_dir.mkdir(parents=True, exist_ok=True)

    env_names = load_project_env()

    # 日志和数据库都改到 eval 结果目录，避免写入项目的 app.log / chat.db
    os.environ["LOG_FILE"] = str(work_dir / "eval_app.log")
    os.environ.setdefault("LOG_LEVEL", "INFO")

    import database

    database.DB_NAME = str(work_dir / "eval_chat.db")

    import auth
    import main  # 导入时会用上面的临时 DB 执行 init_db / init_access_keys
    import services
    from starlette.testclient import TestClient

    stack = contextlib.ExitStack()
    client = stack.enter_context(TestClient(main.app))   # 整批题共用一个事件循环（与常驻 uvicorn 一致），
    # 避免全局 AsyncOpenAI 客户端在“每个请求一个新 loop”的测试方式下报 Event loop is closed
    token = auth.create_token("eval-runner")
    headers = {"Authorization": "Bearer " + token}

    run_id = "eval-" + ts
    rows = []
    errors = []
    prev_start = None

    def log(msg):
        print(msg, flush=True)

    log(f"[eval] run={run_id} questions={len(questions)} out={out_dir}")
    log(f"[eval] .env 中已配置的项: {env_names}")
    log(f"[eval] LLM_MODE={os.getenv('LLM_MODE', '(未设置，默认 local)')}  cloud_model={services.CLOUD.get('model')}  local_model={services.LOCAL.get('model')}")

    for idx, q in enumerate(questions, 1):
        qid = q["id"]
        question = q["question"]
        session_id = f"{run_id}-{qid}-{uuid.uuid4().hex[:6]}"

        # 题与题之间至少间隔 GAP_SECONDS 秒（按上一题开始时间算）
        if prev_start is not None:
            wait = GAP_SECONDS - (time.monotonic() - prev_start)
            if wait > 0:
                time.sleep(wait)
        prev_start = time.monotonic()

        payload = {"session_id": session_id, "question": question}
        t0 = time.perf_counter()
        status = "ok"
        answer = ""
        attempts = 0

        while True:
            attempts += 1
            answer = ""
            try:
                with client.stream("POST", "/ask_ai_stream", json=payload, headers=headers) as resp:
                    if resp.status_code == 429 and attempts == 1:
                        resp.read()
                        log(f"[eval] {qid} -> 429（应用限流），等待 {RETRY_429_WAIT}s 后重试 1 次")
                        time.sleep(RETRY_429_WAIT)
                        prev_start = time.monotonic()
                        continue
                    if resp.status_code != 200:
                        body = resp.read().decode("utf-8", "replace")[:300]
                        status = f"error_http_{resp.status_code}"
                        errors.append({"id": qid, "type": status, "detail": body, "attempts": attempts})
                        break
                    parts = []
                    for chunk in resp.iter_text():
                        parts.append(chunk)
                    answer = "".join(parts)
                    if not answer.strip():
                        status = "empty"
                        errors.append({"id": qid, "type": "empty", "detail": "流正常结束但没有收到任何文本", "attempts": attempts})
                    break
            except Exception as e:  # noqa: BLE001
                status = "error_exception"
                errors.append({"id": qid, "type": type(e).__name__, "detail": str(e)[:500], "attempts": attempts})
                break

        dur = round((time.perf_counter() - t0) * 1000)
        rows.append({
            "id": qid,
            "category": q["category"],
            "question": question,
            "answer": answer,
            "status": status,
            "duration_ms": dur,
        })
        log(f"[eval] ({idx}/{len(questions)}) {qid} status={status} chars={len(answer)} {dur}ms attempts={attempts}")

    stack.close()   # 关闭 TestClient 的常驻事件循环

    # ---- answers.csv ----
    ans_path = out_dir / "answers.csv"
    with open(ans_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id", "category", "question", "answer", "status", "duration_ms"])
        w.writeheader()
        w.writerows(rows)

    # ---- 检索结果（只调用同一个 pick_chunks 做诊断记录，不改检索逻辑）----
    retrieval = []
    try:
        chunks = services.get_rule_content()
        for q in questions:
            try:
                picked = services.pick_chunks(q["question"], chunks)
                items = []
                for p in picked:
                    idx = next((i for i, c in enumerate(chunks) if c == p), -1)
                    items.append({"index": idx, "preview": p[:90].replace("\n", " ")})
                retrieval.append({"id": q["id"], "question": q["question"], "picked": items})
            except Exception as e:  # noqa: BLE001
                retrieval.append({"id": q["id"], "error": f"{type(e).__name__}: {e}"})
    except Exception as e:  # noqa: BLE001
        retrieval.append({"error": f"{type(e).__name__}: {e}"})
    (out_dir / "retrieval.json").write_text(json.dumps(retrieval, ensure_ascii=False, indent=2), encoding="utf-8")

    meta = {
        "run_id": run_id,
        "timestamp": ts,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "requested": len(questions),
        "ok": sum(1 for r in rows if r["status"] == "ok"),
        "failed": sum(1 for r in rows if r["status"] != "ok"),
        "total_duration_ms": sum(r["duration_ms"] for r in rows),
        "gap_seconds": GAP_SECONDS,
        "cloud_model": services.CLOUD.get("model"),
        "local_model": services.LOCAL.get("model"),
        "rule_chunks": len(services.get_rule_content()),
        "errors": errors,
        "note": "运行时 LOG_FILE 与 database.DB_NAME 指向 _work/，未写入项目 app.log / chat.db；本文件不含任何密钥值。",
    }
    (out_dir / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"[eval] done ok={meta['ok']} failed={meta['failed']} answers={ans_path}")


if __name__ == "__main__":
    main()
