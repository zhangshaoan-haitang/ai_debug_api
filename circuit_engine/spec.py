"""约束元件类型、接线、节点数量和分析范围，定义以 SI 为单位的仿真输入与结果结构。"""


from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True,
        revalidate_instances="always",
    )


Label = Annotated[str, Field(min_length=1, max_length=64)]
Template = Literal[
    "voltage_divider", "rc_lowpass", "rc_highpass",
    "rlc_series", "inverting_amp", "non_inverting_amp",
]


class SourceValue(_Model):
    """需要区分直流偏置和交流幅值时使用，交流相位默认为零。"""

    dc: float = 0.0
    ac_mag: float = Field(ge=0)


class ComponentSpec(_Model):
    id: Label
    type: Literal["R", "C", "L", "V", "I", "OPAMP"]
    nodes: list[Label] = Field(min_length=2, max_length=3)
    value: float | SourceValue | None = None

    @model_validator(mode="after")
    def check_component(self) -> Self:
        if self.type == "OPAMP":
            # 电压跟随器允许反相端与输出端相连。
            if len(self.nodes) != 3 or self.nodes[0] == "0" or self.value is not None:
                raise ValueError("理想运放用 [out, vp, vn]，输出不能接地，无需 value")
        elif len(self.nodes) != 2 or self.value is None:
            raise ValueError("二端元件需要两个节点和 value")
        if self.nodes[-2] == self.nodes[-1]:
            raise ValueError("二端元件不能自短接，运放的两个输入不能接同一个节点")
        if self.type in ("R", "C", "L"):
            if not isinstance(self.value, float) or self.value <= 0:
                raise ValueError("R、C、L 的值必须是正数，单位分别为 Ω、F、H")
        return self


class AnalysisSpec(_Model):
    type: Literal["dc", "ac"] = "dc"
    start_hz: float = Field(default=1.0, gt=0)
    stop_hz: float = Field(default=1e6, gt=0)
    points: int = Field(default=60, ge=2, le=200)
    target_hz: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.stop_hz <= self.start_hz:
            raise ValueError("stop_hz 必须大于 start_hz")
        if self.type == "dc" and self.target_hz is not None:
            raise ValueError("直流分析不接受目标频率")
        return self


class CircuitSpec(_Model):
    name: Label = "未命名电路"
    template: Template | None = None
    components: list[ComponentSpec] = Field(min_length=1, max_length=30)
    analysis: AnalysisSpec = Field(default_factory=AnalysisSpec)

    @model_validator(mode="after")
    def check_circuit(self) -> Self:
        if len({c.id for c in self.components}) != len(self.components):
            raise ValueError("元件编号不能重复")
        nodes = {n for c in self.components for n in c.nodes}
        if "0" not in nodes:
            raise ValueError('缺少参考地节点 "0"')
        if len(nodes) > 20:
            raise ValueError("含参考地最多 20 个节点")
        return self


class SimResult(_Model):
    ok: bool = True
    metrics: dict[str, float] = Field(default_factory=dict)
    display: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    curve: list[dict[str, float]] = Field(default_factory=list, max_length=200)

    def for_llm(self) -> dict:
        """工具调用只回传摘要，前端可以取完整结果。"""
        return self.model_dump(exclude={"curve"})
