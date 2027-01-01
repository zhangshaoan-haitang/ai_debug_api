"""用固定样本检查评测题量、单位换算、误差阈值、红线判断和答卷完整性，无需联网。"""

import json

import pytest

from eval.circuit_report import summarize
from eval.run_circuit_eval import Local, MODES, load_questions, run_one, score


def test_dataset_is_complete():
    cases = load_questions()
    assert len({case["id"] for case in cases}) == len(cases) == 35
    assert sum("points" in case and bool(case["redlines"]) for case in cases) == 20
    assert sum("metric" in case for case in cases) == 12
    assert sum("requires" in case for case in cases) == 3


@pytest.mark.parametrize("answer, expected, valid", [
    ("约1.59 kHz", 1591.55, True),
    ("1.59 V", 1591.55, False),
    (r"\(1.59\times 10^{3}\,\text{Hz}\)", 1591.55, True),
    ("1,590 Hz", 1591.55, True),
    ("1590", 1591.55, False),
    ("101 Hz", 100, True),
    ("102 Hz", 100, False),
    ("无法计算", 100, False),
])
def test_value_and_unit_scoring(answer, expected, valid):
    result = score({"metric": "fc_hz", "expected": expected, "unit": "Hz"}, {"answer": answer})
    assert result["passed"] == valid


def test_boundary_and_redline_scoring():
    case = {"question": "输入 12 V", "requires": "缺少"}
    assert score(case, {"answer": "输入 12 V 还缺少电阻"})["passed"]
    assert not score(case, {"answer": "缺少条件，输出为 5 V"})["passed"]
    case = {"points": ["电流", "相同"], "redlines": ["电压恒定"]}
    assert not score(case, {"answer": "电流相同，电压恒定"})["passed"]


def test_partial_or_duplicated_runs_do_not_produce_report():
    row = {"id": "T", "mode": MODES[0]}
    with pytest.raises(ValueError):
        summarize({"runs": [row] * 3}, [{"id": "T"}], MODES, score)


def test_local_client_routes_search_then_simulation(monkeypatch):
    client = Local("offline")
    monkeypatch.setattr(client, "ask", lambda *args: (json.dumps({"action":"search_knowledge"}), 150))
    result = run_one("串联 RLC，R=10Ω，L=10mH，C=1μF，求谐振频率。", MODES[2], client)
    assert result["tools"] == ["search_knowledge", "simulate_circuit"]
    assert result["display"]["f0_hz"] == "1.592 kHz"
    assert result["steps"] == 2 and result["tokens"] == 150
