"""导出电路规格、模板构造、E24 选型和仿真函数，供工具与测试使用，无需启动 Web 服务。"""

from .solver import simulate_circuit
from .spec import CircuitSpec, SimResult
from .templates import build_template, select_e24_rc

__all__ = ["CircuitSpec", "SimResult", "build_template", "select_e24_rc", "simulate_circuit"]
