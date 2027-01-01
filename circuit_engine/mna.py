"""为各元件构建节点方程和电压约束，使用带部分主元的高斯消元求 DC 和 AC 节点电压。"""

import cmath
import math

from .spec import CircuitSpec, SourceValue


def _check_reference(spec: CircuitSpec, ac: bool) -> None:
    """找出整组电压可同时平移的浮置节点，避免把消元时的舍入残差当成有效主元。"""
    links = {node: set() for c in spec.components for node in c.nodes}
    for c in spec.components:
        # 独立电流源、直流下的电容都不约束端电压。运放只约束两个输入。
        if c.type == "I" or (c.type == "C" and not ac):
            continue
        p, q = c.nodes[-2:]
        links[p].add(q)
        links[q].add(p)
    pending = ["0"]
    reached = {"0"}
    while pending:
        node = pending.pop()
        for other in links[node] - reached:
            reached.add(other)
            pending.append(other)
    if floating := links.keys() - reached:
        raise ValueError(f"电路无唯一解，悬空节点：{', '.join(sorted(floating))}")


def _build_system(
    spec: CircuitSpec, frequency_hz: float | None = None,
) -> tuple[list[str], list[list[complex]], list[complex]]:
    """构造 A x = b。x 先放节点电压，再放额外的支路电流。"""
    _check_reference(spec, ac=frequency_hz is not None)
    # 直流用实数，交流相量用复数。暂态积分留给 P1.5。
    jw = 0.0 if frequency_hz is None else 1j * (math.tau * frequency_hz)
    nodes = list(dict.fromkeys(n for c in spec.components for n in c.nodes if n != "0"))
    index = {node: i for i, node in enumerate(nodes)}
    branches = ("V", "L", "OPAMP")
    size = len(nodes) + sum(c.type in branches for c in spec.components)
    a = [[0.0] * size for _ in range(size)]
    b = [0.0] * size

    def add(row: int | None, col: int | None, value: complex) -> None:
        # 地的电压已知为 0，不给它分配行、列。下标 0 本身是有效的！
        if row is not None and col is not None:
            a[row][col] += value

    k = len(nodes)
    for c in spec.components:
        # 运放是 [out, vp, vn]，其余元件是 [p, q]。
        p, q = (index.get(node) for node in c.nodes[-2:])
        value = c.value
        if isinstance(value, SourceValue):
            value = value.dc if frequency_hz is None else value.ac_mag
        if c.type in ("R", "C"):
            # 从 p 流向 q 的电流是 Y*(Vp - Vq)。直流时电容导纳为 0。
            y = 1 / value if c.type == "R" else jw * value
            add(p, p, y)
            add(p, q, -y)
            add(q, p, -y)
            add(q, q, y)
        elif c.type == "I":
            # 已知电流从 p 流向 q，移到等号右边要变号。
            if p is not None:
                b[p] -= value
            if q is not None:
                b[q] += value
        elif c.type in branches:
            # 第 k 行写电压约束，第 k 列放未知电流。
            add(k, p, 1)
            add(k, q, -1)
            if c.type == "OPAMP":
                # 线性负反馈下 V+ - V- = 0，只有输出端有电流。
                out = index[c.nodes[0]]
                add(out, k, 1)
            else:
                add(p, k, 1)
                add(q, k, -1)
                if c.type == "L":
                    # Vp - Vq - jωL*I = 0。直流时等效为 0 V 电压源。
                    add(k, k, -jw * value)
                else:
                    b[k] = value
            k += 1
    return nodes, a, b


def _solve_linear(a: list[list[complex]], b: list[complex]) -> list[complex]:
    """部分选主元高斯消元。直接修改本次计算新建的 a 和 b。"""
    n = len(b)
    if any(not cmath.isfinite(value) for row in a for value in row):
        raise ValueError("矩阵系数超出数值范围，请检查元件值或频率")
    # 电压和电流列量级不同。用消元前的列尺度衡量残余主元，不设置绝对下限。
    column_scale = [max(map(abs, column)) for column in zip(*a)]
    for k in range(n):
        # 只在当前列、尚未消元的行中，选绝对值最大的数作除数。
        pivot = max(range(k, n), key=lambda i: abs(a[i][k]))
        if abs(a[pivot][k]) <= 1e-12 * column_scale[k]:
            raise ValueError("电路无唯一解，请检查悬空节点或冲突的电压约束")
        a[k], a[pivot] = a[pivot], a[k]
        b[k], b[pivot] = b[pivot], b[k]

        # 第 i 行减去第 k 行的 factor 倍，消掉 x[k]。
        for i in range(k + 1, n):
            if a[i][k] == 0:
                continue
            factor = a[i][k] / a[k][k]
            a[i][k] = 0.0
            for j in range(k + 1, n):
                a[i][j] -= factor * a[k][j]
            b[i] -= factor * b[k]

    # 此时矩阵左下角全是 0。从最后一行开始，每次只剩一个未知量。
    x = [0.0] * n
    for i in reversed(range(n)):
        known = sum(a[i][j] * x[j] for j in range(i + 1, n))
        x[i] = (b[i] - known) / a[i][i]
    return x


def _solve_nodes(spec: CircuitSpec, frequency_hz: float | None) -> dict[str, complex]:
    nodes, a, b = _build_system(spec, frequency_hz)
    x = _solve_linear(a, b)
    if not all(cmath.isfinite(v) for v in x):
        raise ValueError("计算结果超出数值范围，请检查元件值或频率")
    return {"0": 0j, **{node: x[i] for i, node in enumerate(nodes)}}


def solve_dc(spec: CircuitSpec) -> dict[str, float]:
    """各节点对地的直流电压，单位 V。"""
    return {node: v.real for node, v in _solve_nodes(spec, None).items()}


def solve_ac(spec: CircuitSpec, frequency_hz: float) -> dict[str, complex]:
    """单频节点电压相量，单位 V。数值源直接作激励，复合源取 ac_mag。"""
    if type(frequency_hz) not in (int, float) or not math.isfinite(frequency_hz) or frequency_hz <= 0:
        raise ValueError("交流频率必须是有限正数，单位 Hz")
    return _solve_nodes(spec, frequency_hz)
