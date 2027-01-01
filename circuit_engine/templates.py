"""通过六种固定接线构建电路规格，选择 E24 标称阻容并反算截止频率及偏差。"""

import math
from decimal import Decimal

from .spec import AnalysisSpec, CircuitSpec, ComponentSpec, Template


E24 = (10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30,
       33, 36, 39, 43, 47, 51, 56, 62, 68, 75, 82, 91)


def _positive(value: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("元件值或频率必须是有限正数")
    return value


def nearest_e24(value: float) -> float:
    """按绝对差选值，包括下一数量级的 10；距离相同取较小值。"""
    target = Decimal(str(_positive(value)))
    exponent = target.adjusted() - 1
    candidates = (Decimal(base).scaleb(exponent) for base in (*E24, 100))
    best = min(candidates, key=lambda candidate: abs(candidate - target))
    return _positive(float(best))


def _rc_hz(r: float, c: float) -> float:
    return _positive(1 / _positive(math.tau * r * c))


def deviation_pct(actual: float, target: float) -> float:
    """带方向的百分比，负值表示实际频率偏低。"""
    deviation = (_positive(actual) / _positive(target) - 1) * 100
    if not math.isfinite(deviation):
        raise ValueError("偏差超出数值范围")
    return deviation


def select_e24_rc(target_hz: float, r: float = 1000) -> dict[str, float]:
    """先固定最接近给定阻值的 E24 电阻，再选电容，反算实际截止频率。"""
    r = nearest_e24(r)
    ideal_c = 1 / _positive(math.tau * r * _positive(target_hz))
    c = nearest_e24(ideal_c)
    fc = _rc_hz(r, c)
    return {
        "target_hz": target_hz, "r_ohm": r, "ideal_c_f": ideal_c, "c_f": c,
        "fc_hz": fc, "deviation_pct": deviation_pct(fc, target_hz),
    }


# 两端电阻、电容、电感无方向。电压源按 [正, 负]，运放按 [out, vp, vn]。
_PINS = {
    "voltage_divider": {"R1": ("in", "out"), "R2": ("out", "0")},
    "rc_lowpass": {"R1": ("in", "out"), "C1": ("out", "0")},
    "rc_highpass": {"C1": ("in", "out"), "R1": ("out", "0")},
    "rlc_series": {"L1": ("in", "mid"), "C1": ("mid", "out"), "R1": ("out", "0")},
    "inverting_amp": {"Rin": ("in", "neg"), "Rf": ("out", "neg"), "U1": ("out", "0", "neg")},
    "non_inverting_amp": {"Rg": ("neg", "0"), "Rf": ("out", "neg"), "U1": ("out", "in", "neg")},
}


def _pins(name: Template, loaded: bool) -> dict[str, tuple[str, ...]]:
    pins = {"V1": ("in", "0"), **_PINS[name]}
    if name == "voltage_divider" and loaded:
        pins["RL"] = ("out", "0")
    return pins


def _kind(identifier: str) -> str:
    return "OPAMP" if identifier == "U1" else identifier[0]


def template_values(spec: CircuitSpec) -> dict[str, float]:
    """只有拓扑与声明一致时才允许套用模板公式，避免按错电路算出看似可信的指标。"""
    if spec.template is None:
        return {}
    parts = {part.id: part for part in spec.components}
    pins = _pins(spec.template, "RL" in parts)
    if parts.keys() != pins.keys():
        raise ValueError("元件清单与所选模板不符")
    values = {}
    for name, expected in pins.items():
        part = parts[name]
        actual = tuple(part.nodes)
        passive = part.type in ("R", "C", "L")
        if part.type != _kind(name) or not (
            actual == expected or (passive and actual[::-1] == expected)
        ):
            raise ValueError(f"{name} 类型或接线与所选模板不符")
        if passive:
            values[name] = part.value
    return values


def characteristic_hz(name: Template | None, values: dict[str, float]) -> float | None:
    if name in ("rc_lowpass", "rc_highpass"):
        return _rc_hz(values["R1"], values["C1"])
    if name == "rlc_series":
        return _positive(1 / (math.tau * math.sqrt(_positive(values["L1"] * values["C1"]))))
    return None


def _make(
    name: Template, vin: float, values: dict[str, float], target_hz: float | None = None,
) -> CircuitSpec:
    parts = [
        ComponentSpec(id=key, type=_kind(key), nodes=list(nodes),
                      value=vin if key == "V1" else values.get(key))
        for key, nodes in _pins(name, "RL" in values).items()
    ]
    center = characteristic_hz(name, values)
    analysis = AnalysisSpec()
    if center is not None:
        # 默认扫四个十倍频程，奇数点使中心落在采样点上。
        analysis = AnalysisSpec(type="ac", start_hz=center / 100, stop_hz=center * 100,
                                points=121, target_hz=target_hz)
    return CircuitSpec(name=name, template=name, components=parts, analysis=analysis)


def voltage_divider(vin: float, r1: float, r2: float, load: float | None = None) -> CircuitSpec:
    """R1 上臂、R2 下臂，load 并在下臂，省略时开路。"""
    values = {"R1": r1, "R2": r2}
    if load is not None:
        values["RL"] = load
    return _make("voltage_divider", vin, values)


def rc_lowpass(r: float, c: float, vin: float = 1, *, target_hz: float | None = None) -> CircuitSpec:
    return _make("rc_lowpass", vin, {"R1": r, "C1": c}, target_hz)


def rc_highpass(r: float, c: float, vin: float = 1, *, target_hz: float | None = None) -> CircuitSpec:
    return _make("rc_highpass", vin, {"R1": r, "C1": c}, target_hz)


def rlc_series(r: float, l: float, c: float, vin: float = 1) -> CircuitSpec:
    """串联谐振，输出取电阻两端电压。"""
    return _make("rlc_series", vin, {"R1": r, "L1": l, "C1": c})


def inverting_amp(rin: float, rf: float, vin: float = 1) -> CircuitSpec:
    return _make("inverting_amp", vin, {"Rin": rin, "Rf": rf})


def non_inverting_amp(rg: float, rf: float, vin: float = 1) -> CircuitSpec:
    return _make("non_inverting_amp", vin, {"Rg": rg, "Rf": rf})


TEMPLATES = {
    "voltage_divider": voltage_divider, "rc_lowpass": rc_lowpass, "rc_highpass": rc_highpass,
    "rlc_series": rlc_series, "inverting_amp": inverting_amp, "non_inverting_amp": non_inverting_amp,
}


def build_template(name: str, **params: float) -> CircuitSpec:
    if name not in TEMPLATES:
        raise ValueError(f"不支持的模板 {name}")
    try:
        return TEMPLATES[name](**params)
    except TypeError as exc:
        raise ValueError(f"{name} 参数缺失或多余") from exc
