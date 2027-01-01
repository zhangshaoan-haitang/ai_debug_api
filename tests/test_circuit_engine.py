"""按解析解校验六种电路模板的幅值、相位、直流与谐振指标，同时覆盖奇异电路和输入边界。"""

import cmath
import json
import math

import pytest
from pydantic import ValidationError

from circuit_engine.mna import _build_system, _solve_linear, solve_ac, solve_dc
from circuit_engine.solver import simulate_circuit
from circuit_engine.spec import AnalysisSpec, CircuitSpec, SimResult
from circuit_engine.templates import (
    E24, build_template, nearest_e24, rc_lowpass, rlc_series, select_e24_rc,
    voltage_divider,
)


def part(id_, kind, nodes, value=None):
    return {"id": id_, "type": kind, "nodes": nodes.split(), "value": value}


DIVIDER = [
    part("V1", "V", "in 0", 12),
    part("R1", "R", "in out", 10_000),
    part("R2", "R", "out 0", 20_000),
]


def test_spec_defaults_and_result_for_llm():
    assert CircuitSpec(components=DIVIDER).analysis.type == "dc"
    result = SimResult(
        metrics={"vout": 8}, display={"vout": "8.0 V"}, curve=[{"hz": 10}]
    )
    assert "curve" not in result.for_llm()
    assert result.for_llm()["display"]["vout"] == "8.0 V"
    assert result.model_dump()["curve"] == [{"hz": 10}]


@pytest.mark.parametrize("components", [
    DIVIDER + [DIVIDER[1]],
    [part("R1", "R", "in out", 1)],
    [part("R1", "R", "in 0", 0)],
    [part("C1", "C", "in 0", float("nan"))],
    [part("L1", "L", "in 0", "3mH")],
    [part("V1", "V", "in 0", True)],
    [part("U1", "OPAMP", "in out")],
    [part("R" + str(i), "R", f"n{i} 0", 1) for i in range(20)],
    [part("R" + str(i), "R", "in 0", 1) for i in range(31)],
])
def test_invalid_circuit(components):
    with pytest.raises(ValidationError):
        CircuitSpec(components=components)


@pytest.mark.parametrize("args", [
    {"points": 201}, {"start_hz": 0}, {"start_hz": 10, "stop_hz": 1},
])
def test_invalid_sweep(args):
    with pytest.raises(ValidationError):
        AnalysisSpec(type="ac", **args)


def test_divider_stamps():
    nodes, a, b = _build_system(CircuitSpec(components=DIVIDER))
    assert nodes == ["in", "out"]
    assert a[0] == pytest.approx([1e-4, -1e-4, 1])
    assert a[1] == pytest.approx([-1e-4, 1.5e-4, 0])
    assert a[2] == [1, 0, 0]
    # 电源向外供电，所以流入正端的电流为负。
    x = [12, 8, -0.0004]
    assert b == [0, 0, 12]
    for row, rhs in zip(a, b):
        assert sum(v * coeff for v, coeff in zip(x, row)) == pytest.approx(rhs)


def test_current_source_direction():
    spec = CircuitSpec(components=[*DIVIDER, part("I1", "I", "in out", 0.001)])
    _, _, b = _build_system(spec)
    assert b == [-0.001, 0.001, 12]


def test_pivot_swaps_equations_including_rhs():
    # y = 2, x + 3y = 7。第一行里 x 的系数是 0，必须换行。
    assert _solve_linear([[0, 1], [1, 3]], [2, 7]) == pytest.approx([1, 2])


@pytest.mark.parametrize("scale", [1.0, 1e-18, 1e12j])
def test_pivot_tolerance_is_relative(scale):
    for delta in (0, 1e-14):
        with pytest.raises(ValueError, match="无唯一解"):
            _solve_linear([[scale, scale], [scale, scale * (1 + delta)]], [scale, scale])
    assert _solve_linear([[scale, scale], [scale, 2 * scale]],
                         [3 * scale, 5 * scale]) == pytest.approx([1, 2])


def test_divider_dc_and_load():
    unloaded = solve_dc(CircuitSpec(components=DIVIDER))
    assert unloaded == pytest.approx({"0": 0, "in": 12, "out": 8})
    loaded = CircuitSpec(components=[*DIVIDER, part("RL", "R", "out 0", 1000)])
    # 下臂等效电阻为 20kΩ || 1kΩ。
    lower = 1 / (1 / 20_000 + 1 / 1000)
    assert solve_dc(loaded)["out"] == pytest.approx(12 * lower / (10_000 + lower))


def test_current_source_and_floating_voltage_source():
    spec = CircuitSpec(components=[
        part("I1", "I", "0 a", 0.002),
        part("R1", "R", "a 0", 1000),
        part("V1", "V", "b a", 3),
    ])
    assert solve_dc(spec) == pytest.approx({"0": 0, "a": 2, "b": 5})


@pytest.mark.parametrize("extra", [
    part("R3", "R", "floating_a floating_b", 1000),
    part("V2", "V", "in 0", 5),
])
def test_no_unique_solution(extra):
    with pytest.raises(ValueError, match="无唯一解"):
        solve_dc(CircuitSpec(components=[*DIVIDER, extra]))


@pytest.mark.parametrize("inputs, resistor, gain", [
    ("out 0 neg", "in neg", -10),  # -Rf/Rin
    ("out in neg", "0 neg", 11),   # 1 + Rf/Rin
])
def test_opamp_feedback(inputs, resistor, gain):
    spec = CircuitSpec(components=[
        part("V1", "V", "in 0", 0.2),
        part("U1", "OPAMP", inputs),
        part("R1", "R", resistor, 1000),
        part("Rf", "R", "out neg", 10_000),
        part("RL", "R", "out 0", 500),
    ])
    volts = solve_dc(spec)
    assert volts["neg"] == pytest.approx(volts[inputs.split()[1]])
    assert volts["out"] == pytest.approx(0.2 * gain)


def test_voltage_follower():
    spec = CircuitSpec(components=[
        part("V1", "V", "in 0", 3),
        part("U1", "OPAMP", "out in out"),
        part("RL", "R", "out 0", 1000),
    ])
    assert solve_dc(spec)["out"] == pytest.approx(3)


@pytest.mark.parametrize("r_nodes, c_nodes, dc_out, at_cutoff", [
    ("in out", "out 0", 3, 0.5 - 0.5j),  # 低通 -45°
    ("out 0", "in out", 0, 0.5 + 0.5j),  # 高通 +45°
])
def test_rc_cutoff(r_nodes, c_nodes, dc_out, at_cutoff):
    r, c = 1000, 100e-9
    spec = CircuitSpec(components=[
        part("V1", "V", "in 0", {"dc": 3, "ac_mag": 1}),
        part("R1", "R", r_nodes, r),
        part("C1", "C", c_nodes, c),
    ])
    assert solve_dc(spec)["out"] == pytest.approx(dc_out)
    fc = 1 / (math.tau * r * c)
    assert solve_ac(spec, fc)["out"] == pytest.approx(at_cutoff)


def test_series_rlc_voltage_across_resistor():
    r, inductance, c = 100, 0.01, 1e-6
    spec = CircuitSpec(components=[
        part("V1", "V", "in 0", 1),
        part("L1", "L", "in mid", inductance),
        part("C1", "C", "mid out", c),
        part("R1", "R", "out 0", r),
    ])
    assert solve_dc(spec) == pytest.approx({"0": 0, "in": 1, "mid": 1, "out": 0})
    f0 = 1 / (math.tau * math.sqrt(inductance * c))
    assert solve_ac(spec, f0)["out"] == pytest.approx(1)
    # 两倍谐振频率时 XL = 200 Ω，XC = 50 Ω。
    assert solve_ac(spec, 2 * f0)["out"] == pytest.approx(r / (r + 150j))


@pytest.mark.parametrize("freq", [0, -1, math.inf, math.nan])
def test_invalid_ac_frequency(freq):
    with pytest.raises(ValueError, match="频率"):
        solve_ac(CircuitSpec(components=DIVIDER), freq)


# 统一入口验收。非零值用相对误差，解析解为零时单独检查绝对误差。
def check_error(actual, expected):
    if expected == 0:
        assert abs(actual) < 1e-10
    else:
        assert abs(actual - expected) / abs(expected) < 0.005


@pytest.mark.parametrize("upper, lower, load, expected", [
    (10_000, 20_000, None, 8),
    (10_000, 20_000, 1000, 24 / 23),
    (20_000, 10_000, None, 4),
    (20_000, 10_000, 1000, 12 / 23),
])
def test_divider_template(upper, lower, load, expected):
    spec = voltage_divider(12, upper, lower, load)
    result = simulate_circuit(spec.model_dump(mode="json"))
    assert result.ok and not result.curve
    check_error(result.metrics["vout"], expected)
    check_error(result.metrics["gain"], expected / 12)
    assert result.display["vout"].endswith("V")


@pytest.mark.parametrize("name, phase", [("rc_lowpass", -45), ("rc_highpass", 45)])
def test_rc_template_curve_and_summary(name, phase):
    spec = build_template(name, r=1000, c=100e-9, vin=2.5)
    spec.analysis = AnalysisSpec(type="ac", start_hz=10, stop_hz=1e6, points=200)
    result = simulate_circuit(spec)
    fc = 1 / (2 * math.pi * 1000 * 100e-9)
    check_error(result.metrics["fc_hz"], fc)
    check_error(result.metrics["gain_db"], -10 * math.log10(2))
    check_error(result.metrics["phase_deg"], phase)
    assert result.metrics.keys() == result.display.keys()
    assert result.display["C1"] == "100 nF"
    assert "curve" not in result.for_llm()
    assert len(result.curve) == 200
    frequencies = [p["freq_hz"] for p in result.curve]
    assert frequencies[0] == 10 and frequencies[-1] == 1e6
    assert all(a < b for a, b in zip(frequencies, frequencies[1:]))


def test_rlc_template_resonance_q_and_half_power():
    spec = rlc_series(r=10, l=0.01, c=1e-6)
    result = simulate_circuit(spec)
    # sqrt(L/C) = 100 Ω，Q = 100 Ω / 10 Ω = 10。
    f0, q = 10_000 / (2 * math.pi), 10
    check_error(result.metrics["f0_hz"], f0)
    check_error(result.metrics["q"], q)
    check_error(result.metrics["gain_db"], 0)
    check_error(result.metrics["phase_deg"], 0)
    check_error(result.metrics["bandwidth_hz"], f0 / q)
    # 在谐振点两边独立代入半功率频率，验证实际幅值，而非只比公式。
    for sign in (-1, 1):
        hz = f0 * (math.sqrt(1 + 1 / (4 * q**2)) + sign / (2 * q))
        check_error(abs(solve_ac(spec, hz)["out"]), math.sqrt(0.5))


@pytest.mark.parametrize("name", ["rc_lowpass", "rc_highpass", "rlc_series"])
def test_sweep_accuracy(name):
    """从曲线还原复增益，与独立的阻抗分压解比较。用 pytest -s 查看报告指标。"""
    params = {"r": 10, "l": 0.01, "c": 1e-6} if name == "rlc_series" else {"r": 1000, "c": 1e-7}
    spec = build_template(name, **params)
    spec.analysis.points = 200
    result = simulate_circuit(spec)
    assert len(result.curve) == 200
    errors = []
    for point in result.curve:
        omega = 2 * math.pi * point["freq_hz"]
        zc = 1 / (1j * omega * params["c"])
        zl = 1j * omega * params.get("l", 0)
        zout = zc if name == "rc_lowpass" else params["r"]
        expected = zout / (params["r"] + zl + zc)
        actual = cmath.rect(10 ** (point["gain_db"] / 20), math.radians(point["phase_deg"]))
        errors.append(abs(actual - expected) / abs(expected))
    assert max(errors) < 0.005
    print(f"{name}  samples={len(errors)}  max_relative_error={max(errors):.6g}")
    if name == "rc_lowpass":
        full = json.dumps(result.model_dump(), ensure_ascii=False, separators=(",", ":"))
        summary = json.dumps(result.for_llm(), ensure_ascii=False, separators=(",", ":"))
        assert '"curve"' not in summary
        print(f"JSON characters  full={len(full)}  summary={len(summary)}")


@pytest.mark.parametrize("name, resistors, pins, gain", [
    ("inverting_amp", {"rin": 1000, "rf": 10_000}, ["out", "0", "neg"], -10),
    ("non_inverting_amp", {"rg": 1000, "rf": 10_000}, ["out", "in", "neg"], 11),
])
def test_amp_templates(name, resistors, pins, gain):
    spec = build_template(name, vin=0.2, **resistors)
    assert next(c.nodes for c in spec.components if c.type == "OPAMP") == pins
    result = simulate_circuit(spec)
    check_error(result.metrics["gain"], gain)
    check_error(result.metrics["vout"], 0.2 * gain)


def test_e24_design_then_resimulate():
    assert len(set(E24)) == 24
    assert nearest_e24(950) == 910
    assert nearest_e24(960) == 1000
    assert nearest_e24(1050) == 1000
    choice = select_e24_rc(1000, r=1020)
    assert choice["r_ohm"] == 1000
    assert choice["c_f"] == pytest.approx(160e-9)
    ideal = simulate_circuit(rc_lowpass(1000, choice["ideal_c_f"]))
    nominal = simulate_circuit(rc_lowpass(1000, choice["c_f"], target_hz=1000))
    check_error(ideal.metrics["fc_hz"], 1000)
    check_error(nominal.metrics["fc_hz"], 994.718394324346)
    check_error(nominal.metrics["deviation_pct"], -0.5281605675654)
    assert nominal.metrics["deviation_pct"] == pytest.approx(choice["deviation_pct"])
    assert nominal.display["C1"] == "160 nF"
    assert nominal.display["deviation_pct"].endswith("%")


@pytest.mark.parametrize("value", [0, -1, math.inf, math.nan, True, "1k"])
def test_e24_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        select_e24_rc(value)


def test_wrong_template_and_extra_parts_are_not_silently_accepted():
    spec = rc_lowpass(1000, 100e-9)
    spec.template = "rc_highpass"
    with pytest.raises(ValueError, match="接线"):
        simulate_circuit(spec)
    raw = spec.model_dump()
    raw["components"].append(part("R2", "R", "out 0", 1000))
    with pytest.raises(ValueError, match="清单"):
        simulate_circuit(raw)


def test_revalidate_mutated_spec_and_reject_bad_requests():
    spec = rc_lowpass(1000, 100e-9)
    spec.analysis.points = 201
    with pytest.raises(ValidationError):
        simulate_circuit(spec)
    with pytest.raises(ValueError):
        build_template("unknown")
    with pytest.raises(ValueError):
        build_template("rc_lowpass", r=1000)
    with pytest.raises(ValueError, match="幅值"):
        simulate_circuit(rc_lowpass(1000, 100e-9, vin=0))
    with pytest.raises(ValidationError):
        simulate_circuit({"components": DIVIDER, "analysis": {"type": "transient"}})


def test_sweep_outside_cutoff_does_not_invent_a_peak():
    spec = rc_lowpass(1000, 100e-9)
    spec.analysis = AnalysisSpec(type="ac", start_hz=1, stop_hz=10, points=10)
    result = simulate_circuit(spec)
    assert result.warnings and "gain_db" not in result.metrics
    assert len(result.curve) == 10
    assert result.curve[-1]["freq_hz"] == 10


def test_floating_island_even_with_roundoff_and_current_source():
    spec = CircuitSpec(components=[
        *DIVIDER, part("R3", "R", "a b", 10), part("R4", "R", "b c", 47_000),
        part("I1", "I", "a 0", 0.001),
    ])
    with pytest.raises(ValueError, match="悬空节点"):
        solve_dc(spec)


def test_capacitor_is_a_reference_path_only_in_ac():
    spec = CircuitSpec(components=[
        part("I1", "I", "0 a", {"dc": 0.1, "ac_mag": 0.002}),
        part("C1", "C", "a 0", 1e-6),
    ])
    with pytest.raises(ValueError, match="悬空节点"):
        solve_dc(spec)
    check_error(solve_ac(spec, 1000)["a"], 0.002 / (2j * math.pi * 1000 * 1e-6))


def test_extreme_values_raise_instead_of_returning_invalid_numbers():
    with pytest.raises(ValueError, match="数值范围"):
        solve_dc(CircuitSpec(components=[part("R1", "R", "in 0", 1e-321)]))
    spec = rc_lowpass(1000, 1e-7)
    spec.analysis = AnalysisSpec(type="ac", start_hz=1, stop_hz=math.nextafter(1, 2))
    with pytest.raises(ValueError, match="区间过窄"):
        simulate_circuit(spec)


def test_high_q_peak_in_even_sized_sweep():
    spec = rlc_series(r=0.01, l=0.01, c=1e-6)
    spec.analysis = AnalysisSpec(type="ac", start_hz=100, stop_hz=1e5, points=60)
    result = simulate_circuit(spec)
    check_error(result.metrics["q"], 10_000)
    peak = max(result.curve, key=lambda point: point["gain_db"])
    check_error(peak["gain_db"], 0)
    assert peak["freq_hz"] == result.metrics["f0_hz"]


def test_custom_ac_reports_measured_endpoints_without_claiming_cutoff():
    spec = CircuitSpec(components=DIVIDER, analysis={"type": "ac", "points": 2})
    result = simulate_circuit(spec)
    assert "fc_hz" not in result.metrics
    for endpoint in ("start", "stop"):
        check_error(result.metrics[f"{endpoint}_gain_db"], 20 * math.log10(2 / 3))
        check_error(result.metrics[f"{endpoint}_phase_deg"], 0)


def test_limits_are_inclusive_and_result_is_json_serializable():
    components = [
        part(f"R{i}", "R", f"n{i % 19} 0", 1000) for i in range(30)
    ]
    result = simulate_circuit({"components": components})
    assert len(result.metrics) == 19
    assert SimResult.model_validate_json(result.model_dump_json()) == result
