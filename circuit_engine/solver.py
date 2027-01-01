"""组织直流计算和交流扫频，把节点解转换为数值指标、带单位的显示文本和独立曲线。"""

import cmath
import math

from .mna import solve_ac, solve_dc
from .spec import AnalysisSpec, CircuitSpec, SimResult
from .templates import characteristic_hz, deviation_pct, template_values


def format_display(value: float, unit: str) -> str:
    """只在显示层舍入。极小的非零量保留科学计数法，避免误报为零。"""
    if value == 0:
        return "0%" if unit == "%" else f"0 {unit}"
    if unit in ("Hz", "Ω", "F", "H", "V"):
        prefixes = {9: "G", 6: "M", 3: "k", 0: "", -3: "m", -6: "µ", -9: "n", -12: "p"}
        for exponent, prefix in prefixes.items():
            if abs(value) >= 10**exponent:
                value /= 10**exponent
                unit = prefix + unit
                break
    places = 2 if unit in ("%", "dB", "°") else 3
    if abs(value) < 0.5 * 10**(-places) or abs(value) >= 1e6:
        text = f"{value:.2e}"
    else:
        text = f"{value:.{places}f}".rstrip("0").rstrip(".")
        if unit == "V" and "." not in text:
            text += ".0"
    return text + ("%" if unit == "%" else f" {unit}")


def _record(result: SimResult, key: str, value: float, unit: str) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{key} 超出数值范围")
    result.metrics[key] = value
    result.display[key] = format_display(value, unit)


def _dc(spec: CircuitSpec, result: SimResult) -> None:
    volts = solve_dc(spec)
    for node, voltage in volts.items():
        if node != "0":
            key = {"in": "vin", "out": "vout"}.get(node, f"v_{node}")
            _record(result, key, voltage, "V")
    if "out" in volts and volts.get("in"):
        _record(result, "gain", volts["out"] / volts["in"], "V/V")


def _frequencies(analysis: AnalysisSpec, center: float | None) -> list[float]:
    """对数扫频。保留端点，在范围内用真实特征频率替换最近的内部点，避免漏掉窄峰。"""
    start, stop, n = analysis.start_hz, analysis.stop_hz, analysis.points
    lo, hi = math.log(start), math.log(stop)
    values = [start]
    values.extend(math.exp(lo + (hi - lo) * i / (n - 1)) for i in range(1, n - 1))
    values.append(stop)
    if center is not None and start < center < stop and n >= 3:
        closest = min(range(1, n - 1), key=lambda i: abs(math.log(values[i]) - math.log(center)))
        values[closest] = center
    if any(a >= b for a, b in zip(values, values[1:])):
        raise ValueError("扫频区间过窄，请扩大频率范围或减少点数")
    return values


def _response(spec: CircuitSpec, hz: float) -> dict[str, float]:
    volts = solve_ac(spec, hz)
    if "in" not in volts or "out" not in volts:
        raise ValueError("交流传递函数需要 in 和 out 节点")
    if not volts["in"]:
        raise ValueError("输入交流幅值为零，无法计算增益")
    h = volts["out"] / volts["in"]
    if not h or not cmath.isfinite(h):
        raise ValueError("传递函数为零或非有限值，无法计算分贝和相位")
    return {"freq_hz": hz, "gain_db": 20 * math.log10(abs(h)),
            "phase_deg": math.degrees(cmath.phase(h))}


def _ac(spec: CircuitSpec, values: dict[str, float], result: SimResult) -> None:
    analysis = spec.analysis
    center = characteristic_hz(spec.template, values)
    if analysis.target_hz is not None and center is None:
        raise ValueError("仅 RC 和串联 RLC 模板支持目标频率")
    frequencies = _frequencies(analysis, center)
    result.curve = [_response(spec, f) for f in frequencies]
    if center is None:
        # 自定义电路没有已知的特征频率，摘要只报告实际扫描的两个端点。
        for label, point in (("start", result.curve[0]), ("stop", result.curve[-1])):
            _record(result, f"{label}_hz", point["freq_hz"], "Hz")
            _record(result, f"{label}_gain_db", point["gain_db"], "dB")
            _record(result, f"{label}_phase_deg", point["phase_deg"], "°")
        return

    if spec.template == "rlc_series":
        _record(result, "f0_hz", center, "Hz")
        q = math.tau * center * values["L1"] / values["R1"]
        if q <= 0:
            raise ValueError("Q 值超出数值范围")
        _record(result, "q", q, "（无量纲）")
        _record(result, "bandwidth_hz", center / q, "Hz")
    else:
        _record(result, "fc_hz", center, "Hz")

    if analysis.target_hz is not None:
        _record(result, "target_hz", analysis.target_hz, "Hz")
        _record(result, "deviation_pct", deviation_pct(center, analysis.target_hz), "%")

    # 不拿离散曲线的最大值冒充精确谐振点，不把范围外的点偷偷加入扫频。
    if center in frequencies:
        point = result.curve[frequencies.index(center)]
        _record(result, "gain_db", point["gain_db"], "dB")
        _record(result, "phase_deg", point["phase_deg"], "°")
    else:
        result.warnings.append("扫频没有覆盖特征频率，请扩大范围或至少取 3 个点。")


def simulate_circuit(spec: CircuitSpec | dict) -> SimResult:
    """校验失败或电路无唯一解时抛出 ValueError，供工具层明确反馈、纠错。"""
    spec = CircuitSpec.model_validate(spec)
    values = template_values(spec)
    result = SimResult()
    for key, value in values.items():
        unit = {"R": "Ω", "C": "F", "L": "H"}[key[0]]
        _record(result, key, value, unit)
    if spec.analysis.type == "dc":
        _dc(spec, result)
    else:
        _ac(spec, values, result)
    return result
