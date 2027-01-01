"""检索本地三章知识库，把带单位的模板参数转换成电路规格，完成结构校验、求解并提取工具摘要。"""

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from circuit_engine import CircuitSpec, build_template, select_e24_rc, simulate_circuit
from circuit_engine.spec import Template
from circuit_engine.templates import template_values


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class SearchArgs(Args):
    query: str = Field(min_length=1, max_length=300)
    top_k: int = Field(default=3, ge=1, le=5)


class ListArgs(Args):
    name: Template | None = None


PARAMS = {
    "voltage_divider": "vin, r1 上臂, r2 下臂, 可选 load 负载",
    "rc_lowpass": "r, c 或 target_hz 和 stage",
    "rc_highpass": "r, c 或 target_hz 和 stage",
    "rlc_series": "r, l, c，输出取电阻两端",
    "inverting_amp": "rin, rf, 可选 vin",
    "non_inverting_amp": "rg, rf, 可选 vin",
}


def _terms(text):
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.lower())
    return {part for w in words for part in (
        [w] if w.isascii() else [w[i:i+2] for i in range(len(w)-1)]
    )}


@lru_cache(maxsize=1)
def _chapters():
    chunks = []
    for file in sorted(Path(__file__).with_name("circuit_kb").glob("*.md")):
        for section in file.read_text(encoding="utf-8").split("\n## ")[1:]:
            heading, body = section.strip().split("\n", 1)
            chunks.append((file.stem, heading, body.strip(), _terms(heading), _terms(body)))
    return chunks


def search_knowledge(args: SearchArgs) -> list[dict]:
    """小语料按标题加权和词频反比排序，无须外部向量服务。"""
    terms = _terms(args.query)
    chunks = _chapters()
    weights = {t: math.log(1 + len(chunks) / (1 + sum(t in h or t in b for _, _, _, h, b in chunks)))
               for t in terms}
    ranked = []
    for chapter, heading, text, h, b in chunks:
        score = sum(weights[t] * (3 * (t in h) + (t in b)) for t in sorted(terms))
        if score:
            ranked.append((score, {"source": chapter, "section": heading, "text": text}))
    return [hit for _, hit in sorted(ranked, key=lambda item: -item[0])[:args.top_k]]


def list_templates(args: ListArgs) -> dict:
    return {"units": "V, Ω, F, H, Hz", "templates": {
        name: description for name, description in PARAMS.items() if not args.name or name == args.name
    }}


_UNITS = {"vin": "V", "r": "Ω", "r1": "Ω", "r2": "Ω", "rf": "Ω",
          "rin": "Ω", "rg": "Ω", "load": "Ω", "c": "F", "l": "H", "target_hz": "Hz"}
_SCALE = {"": 1, "G": 1e9, "M": 1e6, "k": 1e3, "K": 1e3, "m": 1e-3,
          "u": 1e-6, "μ": 1e-6, "µ": 1e-6, "n": 1e-9, "p": 1e-12}


def parse_quantity(name, raw):
    if name not in _UNITS:
        raise ValueError(f"未知参数 {name}")
    if isinstance(raw, str):
        match = re.fullmatch(r"\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*"
                             r"([GMkKmuµμnp]?)\s*([a-zA-ZΩω欧]*)\s*", raw)
        if not match:
            raise ValueError(f"{name} 数值格式错误")
        number, prefix, unit = match.groups()
        expected = _UNITS[name]
        if unit and unit.lower() not in ({"ω", "欧", "ohm"} if expected == "Ω" else {expected.lower()}):
            raise ValueError(f"{name} 单位应为 {expected}")
        if prefix and not unit and expected != "Ω":
            raise ValueError(f"{name} 缺少单位 {expected}")
        raw = float(number) * _SCALE[prefix]
    if type(raw) not in (float, int) or not math.isfinite(raw):
        raise ValueError(f"{name} 必须是有限数")
    return raw


class CircuitArgs(Args):
    spec: dict | None = Field(default=None, description="完整 CircuitSpec，与 template 二选一")
    template: Template | None = None
    params: dict[str, float | str] = Field(default_factory=dict, max_length=10,
        description="模板参数，保留用户给出的单位，例如 r=1kΩ、c=100nF，纯数字按 SI")
    stage: Literal["direct", "ideal", "e24"] = "direct"

    @model_validator(mode="after")
    def check_mode(self):
        if (self.spec is None) == (self.template is None):
            raise ValueError("必须且只能提供 spec 或 template 之一")
        if self.spec is not None and (self.params or self.stage != "direct"):
            raise ValueError("完整电路不能同时提供模板参数或设计阶段")
        return self


def resolve_spec(args: CircuitArgs) -> CircuitSpec:
    if args.spec is not None:
        spec = CircuitSpec.model_validate(args.spec)
        template_values(spec)
        return spec
    params = {name: parse_quantity(name, v) for name, v in args.params.items()}
    if args.stage != "direct":
        if args.template not in ("rc_lowpass", "rc_highpass") or "target_hz" not in params or "c" in params:
            raise ValueError("RC 设计需要 target_hz，可选 r，不应指定 c")
        chosen = select_e24_rc(params["target_hz"], params.get("r", 1000))
        params.update(r=chosen["r_ohm"], c=chosen["ideal_c_f" if args.stage == "ideal" else "c_f"])
    return build_template(args.template, **params)


def validate_circuit(args: CircuitArgs) -> dict:
    spec = resolve_spec(args)
    nodes = sorted({n for c in spec.components for n in c.nodes})
    return {"valid": True, "template": spec.template, "nodes": nodes, "components": len(spec.components)}


@dataclass
class Simulation:
    summary: dict
    frontend: dict


def simulate(args: CircuitArgs) -> Simulation:
    spec = resolve_spec(args)
    result = simulate_circuit(spec)
    return Simulation(result.for_llm(), {"spec": spec.model_dump(), "result": result.model_dump()})
