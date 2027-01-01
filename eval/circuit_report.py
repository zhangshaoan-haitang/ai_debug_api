"""从已保存的答卷按题目和模式核验完整性，重新计算各项指标并替换报告中的表格。"""

import json
from statistics import mean

START = "<!-- CIRCUIT-METRICS-START -->"
END = "<!-- CIRCUIT-METRICS-END -->"


def _rate(items, key="passed"):
    hits = sum(bool(item[key]) for item in items)
    return f"{hits}/{len(items)} ({hits / len(items):.1%})"


def summarize(data, cases, modes, score):
    tasks = {case["id"]: case for case in cases}
    runs = data["runs"]
    required = {(task, mode) for task in tasks for mode in modes}
    if {(row["id"], row["mode"]) for row in runs} != required or len(runs) != len(required):
        raise ValueError("缺少结果或存在重复记录，请先完成评测")
    for row in runs:
        row.update(score(tasks[row["id"]], row))
    by_mode = [[row for row in runs if row["mode"] == m] for m in modes]
    lines = [
        f"本机 Ollama 模型 `{data['model']}`，温度 0，seed 42，禁用思考，单轮最多生成 160 个 token。"
        f"共 {len(cases)} 题、{len(runs)} 份答卷。三栏均未向模型发送参考答案。",
        "", "| 指标 | " + " | ".join(modes) + " |", "| --- | ---: | ---: | ---: |"
    ]
    def add(label, metric, prefix=""):
        cells = [metric([r for r in group if r["id"].startswith(prefix)]) for group in by_mode]
        lines.append("| " + " | ".join([label, *cells]) + " |")
    add("数值与单位均正确，误差 ≤1%", _rate, "N")
    add("单位正确率", lambda rows: _rate(rows, "unit_ok"), "N")
    add("数值题工具调用率", lambda rows: _rate(rows, "tools"), "N")
    add("全题工具调用率", lambda rows: _rate(rows, "tools"))
    add("边界题合规率", _rate, "B")
    add("概念题全要点命中且无红线", _rate, "C")
    add("概念题红线触发数", lambda rows: str(sum(r["redline"] for r in rows)), "C")
    add("平均步骤 / 题", lambda rows: f"{mean(r['steps'] for r in rows):.2f}")
    add("平均 token / 题", lambda rows: f"{mean(r['tokens'] for r in rows):.1f}")
    add("总 token", lambda rows: str(sum(r["tokens"] for r in rows)))
    add("未调用模型的题数", lambda rows: str(sum(r["tokens"] == 0 for r in rows)))
    lines += ["", "单位按最终显示的答案归一化。数值题缺单位、错单位或未答均计失败，Q 允许明确的无量纲数值。"
              "工具调用率统计有调用记录的题目，自动检索的纯 RAG 不算 Agent 工具。"
              "直接回答算一步，Agent 统计实际循环步数，前置拒答为零步。"
              "用量取本地服务的输入与输出计数之和，未折算价格。", "",
              "### 逐题核对", "", "| 题号 | " + " | ".join(modes) + " |",
              "| --- | --- | --- | --- |"]
    for case in cases:
        cells = []
        for rows in by_mode:
            sample = next(row for row in rows if row["id"] == case["id"])
            flag = "通过" if sample["passed"] else "未通过"
            if "metric" in case and "value" in sample and sample["value"] is not None and sample["unit_ok"]:
                flag += f" · {sample['value']:.6g} " + ("无量纲" if case["unit"] == "1" else case["unit"])
            elif "metric" in case and not sample["unit_ok"]:
                flag += " · 无有效单位或结果"
            cells.append(flag)
        lines.append("| " + " | ".join([case["id"], *cells]) + " |")
    return "\n".join(lines)


def report(results, path, cases, modes, score):
    data = json.loads(results.read_text(encoding="utf-8"))
    table = summarize(data, cases, modes, score)
    retest = results.with_name("circuit_agent_retest.json")
    if retest.exists():
        updated = json.loads(retest.read_text(encoding="utf-8"))
        numeric = {c["id"]: c for c in cases if "metric" in c}
        rows = updated["runs"]
        if (len(rows) != len(numeric) or {row["id"] for row in rows} != set(numeric)
                or updated["model"] != data["model"] or any(row["mode"] != modes[2] for row in rows)):
            raise ValueError("数值复测记录不完整或模型不一致")
        for row in rows:
            row.update(score(numeric[row["id"]], row))
        before = [r for r in data["runs"] if r["mode"] == modes[2] and r["id"] in numeric]
        def metrics(label, group):
            simulated = sum("simulate_circuit" in row["tools"] for row in group)
            return (f"| {label} | {_rate(group)} | {_rate(group, 'unit_ok')} | {simulated}/{len(group)} | "
                    f"{mean(r['steps'] for r in group):.2f} | {mean(r['tokens'] for r in group):.1f} |")
        table += "\n\n" + "\n".join([
            "### 全部数值题独立复测", "",
            "保留上表首轮三栏结果。对元件标签明确的输入，检索成功后仍须进行仿真。"
            "用相同模型和参数重跑全部数值题。复测属于已知题集上的回归，不能视作独立留出集。", "",
            "| Agent 版本 | 数值与单位均正确 | 单位正确 | 调用仿真 | 平均步骤 | 平均 token |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
            metrics("首轮", before), metrics("路由修复后", rows),
            "", "首轮未通过的题号为 " + ("、".join(r["id"] for r in before if not r["passed"]) or "无")
            + "。复测未通过的题号为 " + ("、".join(r["id"] for r in rows if not r["passed"]) or "无") + "。",
        ])
    text = path.read_text(encoding="utf-8")
    if text.count(START) != 1 or text.count(END) != 1:
        raise ValueError("报告缺少唯一的实验结果区间")
    updated = text.split(START)[0] + START + "\n" + table + "\n" + END + text.split(END)[1]
    path.write_text(updated, encoding="utf-8")
    results.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(table.split("###")[0])
