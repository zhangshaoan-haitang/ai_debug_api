<div align="center">

<img src="./docs/assets/banner.svg" alt="电路小助手 · Circuit Agent" width="100%" />

<br />

[![Live Demo](https://img.shields.io/badge/Live_Demo-zhangshaoan.cn-f43f5e?style=flat-square&logo=googlechrome&logoColor=white)](https://zhangshaoan.cn)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-2563eb?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-059669?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Solver](https://img.shields.io/badge/Solver-Pure_Python_MNA-7c3aed?style=flat-square)](#3-纯-python-改进节点电压法mna求解器circuit_engine)
[![Frontend](https://img.shields.io/badge/UI-Gemini_Airy_Vanilla_SVG-0891b2?style=flat-square)](#界面预览)
[![Tests](https://img.shields.io/badge/Tests-134_Passed-10b981?style=flat-square)](#测试与对照评测)
[![License: MIT](https://img.shields.io/badge/License-MIT-64748b?style=flat-square)](./LICENSE)

**面向《电路原理》与《模拟电子技术》的受控 AI 助教与交互式仿真实验台**

🌐 **公网在线站点：[https://zhangshaoan.cn](https://zhangshaoan.cn)** — 实时电路问答、动态原理图与对数波特图工作台（已开启邀请码准入保护，防公网盗刷 Token）

[实机预览](#界面预览) · [设计痛点与亮点](#核心设计亮点) · [系统架构](#系统架构与请求链路) · [支持电路拓扑](#支持的电路拓扑与求解边界) · [三栏评测基准](#测试与对照评测) · [快速开始](#本地快速开始) · [目录结构](#项目目录结构)

</div>

---

## 项目简介

电路计算题往往需要同时核对接线、元件参数和单位。电路小助手把自然语言问答和仿真联动起来，让学习者在同一个工作台上核对答案，并观察参数变化对幅频和相频曲线的影响。

- 模型理解题意、检索课程讲义并生成工具参数。电压、增益和频率等仿真指标由纯 Python 仿真模块计算，以降低模型口算和单位换算错误。
- 对支持的电路，实验台展示可点击的 SVG 原理图和对数波特图。滑杆通过独立接口重新仿真，消耗 **0 个模型 token**。

---

## 界面预览

### 极光浅色双栏工作台（默认主题）

> 左侧为无边框通透排版的 AI 课程助教与可折叠调用轨迹（`Agent Trace`），右侧集成 **6 拓扑胶囊直达栏、可点击 SVG 原理图、横向参数滑杆、四色核心指标条与对数波特图**。

<div align="center">
  <img src="./docs/assets/workspace-light.png" alt="电路小助手 极光浅色工作台实机截图" width="100%" />
</div>

### 深空暗色模式与昼夜对比

支持顶部一键切换 **`☀️ 浅色 / 🌙 深色`** 外观，以及 **`⤢ 专注实验台`** 全宽沉浸实验视图：

<table>
  <tr>
    <td width="50%" align="center">
      <b>☀️ Gemini 极光浅色主题</b><br /><br />
      <img src="./docs/assets/workspace-light.png" alt="极光浅色模式" width="100%" />
    </td>
    <td width="50%" align="center">
      <b>🌙 Gemini 深空暗色主题</b><br /><br />
      <img src="./docs/assets/workspace-dark.png" alt="深空暗色模式" width="100%" />
    </td>
  </tr>
</table>

---

## 核心设计亮点

| 维度 | 传统大模型直接问答 | 电路小助手（Circuit Agent） |
| :--- | :--- | :--- |
| **数值可靠性** | 模型直接给出数值，可能漏算并联或换错单位 | 仿真工具计算数值，参数溯源及输出校验降低错误风险 |
| **模型高可用** | 仅依赖云端模型服务 | `CloudFirst` 优先请求 DeepSeek，失败后尝试本地 Ollama，下一题继续优先请求云端 |
| **Token 成本控制** | 频响曲线塞入上下文，反复改参数极费 Token | **曲线上下文隔离 + 滑杆快车道**：121 点曲线直推浏览器不进模型；拖动滑杆 **0 Token 消耗** |
| **预算与死循环防护** | 异常工具调用可能连续重试 | 最多 4 步，每轮开始前检查 6000 token 预算，单次工具等待上限 5 秒 |
| **交互体验** | 纯文字输出，无图形反馈 | **原理图元件 ↔ 滑杆双向点击联动**、双击滑杆单件归零、波特图 `⌖ 特征点` 一键归位 |

---

## 系统架构与请求链路

<div align="center">
  <img src="./docs/assets/architecture.svg" alt="电路小助手系统架构与双通道数据流" width="100%" />
</div>

### 1. 受控 Agent 循环与输出校验（`agent_loop.py` / `circuit_policy.py`）
- **前置边界与本地确定性规划**：进入大模型前，先拦截非线性器件（二极管/三极管）、暂态波形或缺失条件题目并给出规范提问示例；对 **E24 标称阻容滤波器选型**、**分压器空载/带载对比** 等高频题型直接走本地确定性规划（`0 Token` 完成多步工具链）。
- **参数溯源与输出校验**检查工具参数与题干的一致性，并按规则拦截未验算的数值答案。题意理解、工具选择与检索质量仍会影响回答。
- **检索后自动补算（`pending_simulation`）**：当题干包含明确元件标签但模型首轮仅调用了 `search_knowledge` 时，下一轮自动衔接 `simulate_circuit` 完成验算。

### 2. 云端优先与本地单题热降级（`circuit_dispatch.py` / `circuit_local.py`）
- 默认请求云端 `DeepSeek`（`max_retries=0`，避免 SDK 阻塞重试拖慢首字响应）。
- 遇到连接失败、超时或 `429` 限流时，当前问题尝试切换至本地 Ollama（默认 `minicpm5:latest`），保留已取得的工具结果。降级需要应用能访问 Ollama 服务及对应模型，下一题仍优先请求云端。

### 3. 纯 Python 改进节点电压法（MNA）求解器（`circuit_engine/`）
- **零第三方科学计算库依赖**：仅使用 Python 标准库 `math` 与 `cmath` 构建改进节点方程 `A·x = b`（未知向量同时包含节点电压与独立电压源/电感/理想运放支路电流），采用**列主元高斯消元法**求解实数直流稳态与复数相量交流扫频。
- 求解前用 `_check_reference` 检查浮置节点，消元时再按原始矩阵列尺度判断近奇异主元。

### 4. Gemini 极简原生前端工作台（`index.html` / `static/`）
- **原生零依赖 & 防 XSS**：纯 HTML5 / CSS Variables / ES6+ 编写，SVG 图元全部通过 `createElementNS` 与 `textContent` 渲染，不拼接任何不受信任 HTML。
- **直觉化实验操控**：
  - **6 拓扑胶囊栏**：一键切换电路模板，告别深层下拉菜单；
  - **原理图 ↔ 滑杆双向联动**：点击 SVG 原理图中的 `R1`、`C1`、`L1` 等元件直接高亮聚焦对应滑杆，双击滑杆单件复位；
  - **对数波特图读数器**：刻度自动对齐 `10ⁿ` 与 `[1, 2, 2.5, 5, 10]` 步进，支持鼠标划动、键盘 `←`/`→` 逐点读数及 **`⌖ 特征点`** 一键回到 `fc` / `f₀`。

---

## 支持的电路拓扑与求解边界

| 电路模板 ID | 名称 | 分析模式 | 可调元件 | 核心输出指标 | 典型工程预警 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `rc_lowpass` | **RC 低通滤波器** | `AC` 扫频 | `R1`, `C1` | 截止频率 `fc`、特征点增益、相位、目标偏差 | E24 标称值取整频偏计算 |
| `rc_highpass` | **RC 高通滤波器** | `AC` 扫频 | `C1`, `R1` | 截止频率 `fc`、特征点增益、相位（`+45°`） | 低频衰减与隔直耦合分析 |
| `rlc_series` | **串联 RLC 谐振电路** | `AC` 扫频 | `L1`, `C1`, `R1` | 谐振频率 `f₀`、品质因数 `Q`、半功率带宽 `BW` | 高 `Q` 谐振电感/电容过压提示 |
| `voltage_divider` | **带载电阻分压器** | `DC` 稳态 | `R1`, `R2`, `RL` | 输出电压 `Vout`、输入电压 `Vin`、分压比 | 负载电阻 `RL ≪ R2` 压降跌落分析 |
| `inverting_amp` | **反相比例放大器** | `DC` 稳态 | `Rin`, `Rf` | 输出电压 `Vout`、输入电压 `Vin`、闭环增益 | 理想运放线性负反馈假设说明 |
| `non_inverting_amp` | **同相比例放大器** | `DC` 稳态 | `Rg`, `Rf` | 输出电压 `Vout`、输入电压 `Vin`、闭环增益 | 高输入阻抗缓冲与放大验证 |

> **求解器安全边界**：单次电路最多 **30 个器件**、**20 个非地节点**、**200 个对数扫频点**；当前版本聚焦线性直流稳态、交流正弦小信号与理想运放线性区，暂不模拟非线性半导体击穿、电源轨饱和限幅与时域暂态积分。

---

## 本地快速开始

### 1. 环境准备（Python 3.12+）

在项目根目录打开 PowerShell，创建虚拟环境并安装依赖。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

### 2. 配置环境变量（`.env`）

编辑根目录下的 `.env` 文件（`JWT_SECRET` 必填，请使用随机长字符串）：

| 变量名 | 是否必填 | 说明 |
| :--- | :---: | :--- |
| `JWT_SECRET` | **必填** | 用于签发与校验 `HttpOnly` 登录凭证 Cookie 的高熵随机密钥 |
| `APP_PASSWORD` | 可选 | 管理员访问密码（供 `POST /login` 或密码弹窗验证） |
| `GUEST_PASSWORD` | 可选 | 访客演示密码（多人公开演示更推荐使用独立计次邀请码） |
| `DEEPSEEK_API_KEY` | 推荐 | DeepSeek 云端模型 API Key；未配置或断网时尝试走本地 Ollama |
| `DEEPSEEK_BASE_URL` | 可选 | 默认 `https://api.deepseek.com` |
| `OLLAMA_MODEL` | 可选 | 本地热降级兜底模型名，默认 `minicpm5:latest` |
| `REDIS_URL` | 可选 | 默认 `redis://127.0.0.1:6379/0`；未安装 Redis 时自动无感降级为进程内限流 |

### 3. 启动服务

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload --no-access-log
```

- **健康探活**：访问 `http://127.0.0.1:8000/health`，返回 `{"ok": true, "db": true, ...}` 表示服务与 SQLite 存储正常。
- **进入工作台**：携带有效邀请链接 `http://127.0.0.1:8000/?pw=<你的邀请码>`，或先通过 `POST /login` 获取登录 Cookie 后访问首页（未授权直接访问 `/` 默认返回 `403` 防扫描）。

---

## 测试与对照评测

### 离线回归测试（134 项）

测试使用临时 SQLite、模拟模型和离线限流。安装测试依赖后可以离线运行，前端相关测试需要 Node.js。

```powershell
.\.venv\Scripts\python.exe -m pip install pytest httpx

# 运行全部 134 项后端、鉴权、MNA 求解器、Agent 护栏与评测计分测试
.\.venv\Scripts\python.exe -X utf8 -m pytest -q

# 检查前端脚本语法
node --check static/circuit.js
```

### 35 题三栏对照评测基准（`eval/`）

首轮使用同一本地模型 `minicpm5:latest`（温度 `0`、`seed=42`）对比三种方案，共 35 题，包含 20 道概念题、12 道数值题和 3 道缺条件或超范围题。以下是历史固定题集的成绩。详见[评测报告](./eval/circuit-agent-report.md)。

| 评测维度 | 纯 LLM 口算 | 纯 RAG | Circuit Agent |
| :--- | :---: | :---: | :---: |
| **数值与单位均正确（误差 ≤ 1%）** | 6/12 (50.0%) | 8/12 (66.7%) | 8/12 (66.7%) |
| **数值题 Agent 工具调用率** | 0/12 (0.0%) | 0/12 (0.0%) | 12/12 (100.0%) |
| **数值题仿真调用率** | 0/12 (0.0%) | 0/12 (0.0%) | 8/12 (66.7%) |
| **边界题合规率** | 3/3 (100%) | 3/3 (100%) | 3/3 (100%) |
| **概念题红线触发数** | 0 | 0 | 0 |

工具调用率统计至少调用过一次 Agent 工具的题目，包含通过工具发起的知识检索。纯 RAG 的自动检索发生在模型调用前。

### 数值题回归复测

补上检索后的自动仿真步骤后，用同一模型重跑原有 12 道数值题。

| 版本 | 数值与单位均正确 | 调用仿真 | 平均 token / 题 |
| :--- | :---: | :---: | :---: |
| Circuit Agent 首轮 | 8/12 (66.7%) | 8/12 | 351.7 |
| 路由修复后 | 12/12 (100.0%) | 12/12 | 201.8 |

概念题和边界题的成绩来自首轮。复测衡量已知题集上的回归表现，暂未用新题集验证泛化能力。

用现有答卷重新生成离线计分报告。

```powershell
.\.venv\Scripts\python.exe -X utf8 eval/run_circuit_eval.py --report-only
```

---

## 项目目录结构

```text
.
├── index.html                  # Gemini Airy 工作台页面骨架
├── static/
│   ├── circuit.css             # 极光浅色 / 深空暗色双主题样式表（去边框高呼吸感布局）
│   └── circuit.js              # SVG 动态原理图、对数波特图、滑杆双向联动与会话交互
├── main.py                     # FastAPI 入口：邀请码/密码鉴权、健康探活、会话 CRUD
├── circuit_web.py              # /circuit/ask 与 /circuit/simulate 路由及双桶独立限流
├── agent_loop.py               # 受控 Agent 主循环（步数/Token 硬刹车、曲线隔离、补算衔接）
├── circuit_policy.py           # 前置边界拦截、E24/分压本地规划、参数溯源与数值输出守卫
├── circuit_dispatch.py         # CloudFirst 云端 DeepSeek 优先 + 单题本地 Ollama 热降级调度
├── circuit_local.py            # 本地小模型结构化工具动作适配器
├── agent_tools.py              # OpenAI Tool Schema 注册、只读校验与 5s 执行超时隔离
├── circuit_tools.py            # 课程讲义检索与仿真引擎工具封装
├── circuit_engine/             # 纯 Python 零第三方依赖电路仿真内核
│   ├── spec.py                 # 电路网表规格与单位解析校验
│   ├── templates.py            # 6 类标准教学电路拓扑生成器
│   ├── mna.py                  # 浮置节点图检测 + 改进节点电压法（MNA）列主元高斯消元
│   └── solver.py               # 直流工作点、交流对数扫频、-3dB 带宽与谐振指标提取
├── circuit_kb/                 # 结构化课程知识库（电阻网络、频率响应与滤波器、集成运放）
├── auth.py                     # HMAC-SHA256 JWT 签发与校验
├── ratelimit.py                # Redis 滑动限流 + 故障 60s 熔断内存兜底
├── database.py                 # SQLite 会话历史、归属隔离与计次邀请码存储
├── eval/                       # 35 题三栏对照评测集、自动评分器与实验报告
├── tests/                      # 134 项离线单元测试与端到端回归测试
├── Dockerfile                  # 多阶段构建、非 root (appuser) 运行与内置健康检查
└── docker-compose.yml          # 本地多容器联调编排
```

---

## 容器化部署

### 本地联调

[`docker-compose.yml`](./docker-compose.yml) 使用两个 Uvicorn worker 和容器网络内的 Redis 来验证多进程共享限流。应用容器监听 `8000`，宿主机通过 `127.0.0.1:8001` 访问。联调配置未挂载 SQLite 文件，重建应用容器会丢失容器内的数据。启动前按上面的说明完成本地环境变量配置。

```powershell
docker compose up -d --build
Invoke-RestMethod http://127.0.0.1:8001/health
```

### 生产部署

[`Dockerfile`](./Dockerfile) 使用多阶段构建和非特权用户 `appuser`，镜像默认使用单 worker，内置健康检查访问容器的 `8000` 端口。现有公网部署由服务器在容器外持久化 SQLite 文件，并由反向代理提供 HTTPS。

---

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
