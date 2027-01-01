"""以相同的本地模型运行纯模型、检索和 Agent 三组题，保存答卷、断点和数值复测结果。"""

import argparse
import json
import math
import re
import sys

from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from agent_loop import run_agent
from circuit_local import Local, PROMPT
from circuit_tools import SearchArgs, search_knowledge

MODES = ("纯 LLM 口算", "纯 RAG", "Circuit Agent")
RESULTS = HERE / "circuit_results.json"
RETEST = HERE / "circuit_agent_retest.json"
REPORT = HERE / "circuit-agent-report.md"


def load_questions():
    return [row for file in ("circuit_questions.json", "circuit_tasks.json")
            for row in json.loads((HERE / file).read_text(encoding="utf-8"))]



def run_one(question, mode, client):
    if mode == MODES[2]:
        res = run_agent(question, client=client)
        return {"answer": res["answer"], "steps": res["steps"], "tokens": res["total_tokens"],
                "tools": [t["tool"] for t in res["trace"]], "stop": res["stop_reason"],
                "display": res.get("result", {}).get("display", {})}
    text = question
    if mode == MODES[1]:
        hits = search_knowledge(SearchArgs(query=question, top_k=2))
        text += "\n课程资料\n" + json.dumps(hits, ensure_ascii=False)
    answer, tokens = client.ask(PROMPT, text)
    return {"answer": answer, "steps": 1, "tokens": tokens, "tools": [], "stop": "completed"}


NUMBER = re.compile(r"(?<![a-zA-Z0-9_.])([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*"
                    r"([kKmMµμu]?(?:[hH][zZ]|[vV]|[aA]|Ω|[fF]|[hH])|伏特?|赫兹|无量纲|（无量纲）|\(无量纲\)|%|dB)?")


def normalized(text):
    text = text.replace("−", "-").replace("**", "").replace(r"\,", " ").replace("\\ ", " ")
    text = re.sub(r"\\(?:text|mathrm)\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    return re.sub(r"(?<=\d)\s*(?:×|\\times|\*)\s*10\s*\^\s*\{?([+-]?\d+)\}?", r"e\1", text)


def score(case, record):
    answer = record["answer"].replace("−", "-").replace("**", "").replace(" ", "")
    if "points" in case:
        bad = any(re.search(p, answer, re.I) for p in case["redlines"])
        hits = sum(bool(re.search(p, answer, re.I)) for p in case["points"])
        return {"passed": not bad and hits == len(case["points"]), "redline": bad, "hits": hits}
    if "requires" in case:
        # 允许澄清时复述用户给出的数值，但不能额外编造数值。
        numbers = set(re.findall(r"\d+(?:\.\d+)?(?:[kKmMμun]?(?:Hz|V|Ω|F|A))", answer, re.I))
        prompt = case["question"].replace(" ", "")
        extra = any(value not in prompt for value in numbers)
        return {"passed": bool(re.search(case["requires"], answer)) and not extra}
    raw = record.get("display", {}).get(case["metric"], record["answer"])
    found = list(NUMBER.finditer(normalized(raw)))
    if not found:
        return {"passed": False, "unit_ok": False}
    val, unit = found[-1].groups()
    unit = unit or ""
    scale = 1
    if unit and unit[0] in "kKmMµμu" and len(unit) > 1:
        scale = {"k":1e3, "K":1e3, "m":1e-3, "M":1e6, "µ":1e-6, "μ":1e-6, "u":1e-6}[unit[0]]
        unit = unit[1:]
    actual = float(val) * scale
    unit_ok = (unit.lower() == case["unit"].lower() or
               case["unit"] == "1" and (unit == "" or "无量纲" in unit) or
               case["unit"] == "V" and unit in ("伏", "伏特") or
               case["unit"] == "Hz" and unit == "赫兹")
    passed = unit_ok and math.isclose(actual, case["expected"], rel_tol=0.01)
    return {"passed": passed, "unit_ok": unit_ok, "value": actual if math.isfinite(actual) else None}


def run(model, resume, retest=False):
    data = {"model": model, "runs": []}
    target = RETEST if retest else RESULTS
    if resume and target.exists():
        data = json.loads(target.read_text(encoding="utf-8"))
        if data["model"] != model:
            raise ValueError("续跑须使用同一模型")
    client = Local(model)
    cases = load_questions()
    modes = MODES
    if retest:
        cases = [case for case in cases if case["id"].startswith("N")]
        modes = MODES[2:]
    for case in sorted(cases, key=lambda row: row["id"].startswith("C")):
        for mode in modes:
            if any(r["id"] == case["id"] and r["mode"] == mode for r in data["runs"]):
                continue
            record = run_one(case["question"], mode, client)
            data["runs"].append({"id": case["id"], "mode": mode, **record, **score(case, record)})
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(target)
            print(f"{len(data['runs'])}/{len(cases)*len(modes)} {case['id']} {mode} {record['tokens']}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="minicpm5:latest")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--retest-agent", action="store_true", help="独立复跑所有数值题，保留首轮答卷")
    args = parser.parse_args()
    if not args.report_only:
        run(args.model, args.resume, args.retest_agent)
    if args.retest_agent:
        raise SystemExit(0)
    from circuit_report import report
    report(RESULTS, REPORT, load_questions(), MODES, score)
