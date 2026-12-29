import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent_loop import run_agent


def evaluate_case(case: dict) -> dict:
    res = run_agent(
        case["question"],
        max_steps=case["max_steps"],
        token_budget=case["max_tokens"],
    )
    called = [item["tool"] for item in res["trace"]]
    called_set = set(called)

    missing = [t for t in case["expected_tools"] if t not in called_set]
    forbidden = [t for t in case["forbidden_tools"] if t in called_set]
    ok = (
        res["stop_reason"] == "completed"
        and not missing
        and not forbidden
        and res["total_tokens"] <= case["max_tokens"]
    )
    return {
        "id": case["id"],
        "pass": ok,
        "steps": res["steps"],
        "total_tokens": res["total_tokens"],
        "stop_reason": res["stop_reason"],
        "called_tools": called,
        "missing_tools": missing,
        "forbidden_hits": forbidden,
        "answer_preview": res["answer"][:120],
    }


def main() -> None:
    cases_path = ROOT / "eval" / "agent_cases.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8"))

    results = []
    for case in cases:
        r = evaluate_case(case)
        results.append(r)
        mark = "PASS" if r["pass"] else "FAIL"
        print(
            f"[{mark}] {r['id']} | steps={r['steps']} | tokens={r['total_tokens']} "
            f"| tools={r['called_tools']} | stop={r['stop_reason']}"
        )
        if not r["pass"]:
            print(f"       missing={r['missing_tools']} forbidden={r['forbidden_hits']}")

    passed = sum(1 for r in results if r["pass"])
    total_tokens = sum(r["total_tokens"] for r in results)
    avg_steps = sum(r["steps"] for r in results) / len(results)
    print(f"\nSUMMARY: {passed}/{len(results)} PASS | total_tokens={total_tokens} | avg_steps={avg_steps:.2f}")

    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "agent_eval_latest.json"
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved: {out_path}")


if __name__ == "__main__":
    main()