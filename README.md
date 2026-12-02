# CoDesk

**桌面长时陪伴与认知沉淀引擎 · Desktop Companion & Implicit-Salience Semantic Diff Engine**

CoDesk 是一个采用 **Rust (Tauri v2) 轻量透明桌宠壳 + Python 异步感知与 Agent 引擎** 双栈构建的桌面陪伴系统。它在完全本地化与严格隐私边界下，将多应用桌面屏幕流编译为跨应用语义图、个人认知增量胶囊与天级知识库，兼顾 **真实日常可用性** 与 **UIST 2027 实证研究评测**。

CoDesk is a local-first desktop companion built with a **Tauri v2 (Rust)** transparent always-on-top pet shell and an async **Python** sensing & Agent Harness engine. It compiles multi-application screen activity into an implicit-salience workspace graph, three-tier Semantic Diff capsules (`OBS` / `INF` / `CONF` + `UNKNOWN`), and a day-level personal knowledge base.

---

## 核心技术特性 / Core Technical Insights

1. **隐式显著性跨应用工作语义图 (`WorkspaceGraphCompiler`)**
   - 无需眼动仪，以 `dwell_sec * (1 + change_density) * (1 + log1p(revisit_count))` 量化桌面内容的隐式注意力权重，并在跨应用回访中构建有向因果边（`CausalEdge`）。
   - 支持双模式切换：`pixel_only`（纯屏幕像素与时间戳）与 `pixel_plus_ax`（可选 macOS `AXUIElement` 辅助功能树）。
2. **个人认知过滤与桌面 Semantic Git Diff (`CognitiveGapFilter` + `SemanticDiffBuilder`)**
   - 对照跨天演化的个人知识状态衰减熟知概念、提权卡壳盲区，并通过用户确认/编辑/删除反馈在线更新权重。
   - 折叠重复翻页，裁剪高显著性变化区域的局部高清切片（`EvidenceSlice`），强制按 `OBS`（屏幕证据）/ `INF`（待核验草稿）/ `CONF`（用户确认停点与下一步）输出胶囊；静态画面与离屏时段严格保留 `UNKNOWN`，不推断“专注/走神”。
3. **天级个人知识库与克制陪伴桌宠 (`DailyKnowledgeBase` + `CompanionCueStrategy`)**
   - 维护每日目标契约（`DailyGoal`）、跨会话用户偏好规则（`PreferenceRule`）与结构化一日陪伴日报（`DailyReport`），实现次日无断层续接。
   - 6 态桌宠状态机（`IDLE` / `COMPANION_QUIET` / `NOTING_DIFF` / `UNKNOWN_REST` / `SPEAKING_CUE` / `CELEBRATE`）配合零解释陪伴对话与实时 `Harness Trace` 面板。

---

## 系统管线 / Pipeline Overview

```text
ScreenCapture / FrameDiff / OCR (+ optional MacAX)
   └─▶ PrivacyGate (Pre-Ingestion Redaction & Hard-Delete Receipt)
        └─▶ WorkspaceGraphCompiler (Implicit Salience & Cross-App Causal Edges)
             └─▶ CognitiveGapFilter (Personal Familiarity Decay & Gap Elevation)
                  └─▶ SemanticDiffBuilder (Three-Tier OBS/INF/CONF + UNKNOWN Capsules)
                       └─▶ StrategyRegistry (StudyNotes / WorkStopPoint / CompanionCue)
                            └─▶ AgentHarness (TraceSpan) ─▶ DailyKnowledgeBase ─▶ SQLite / WS
```

---

## 快速开始 / Quick Start

### 1. 安装依赖 / Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# macOS 原生 Vision OCR 与可选 AXUIElement 支持
pip install -e ".[mac]"
```

### 2. 启动本地服务与 Web 陪伴台 / Start Server & Companion UI

```bash
# 启动 FastAPI + WebSocket 引擎与内嵌桌面 UI（默认 http://127.0.0.1:8895）
PYTHONPATH=src python run.py --serve

# 运行合成桌面会话回放，即时体验三层胶囊、状态机与 Harness Trace
PYTHONPATH=src python run.py --demo-replay

# 生成当日个人知识库与陪伴日报
PYTHONPATH=src python run.py --daily-report
```

### 3. 启动 Tauri 透明置顶桌宠壳 / Run Tauri Desktop Pet Shell

```bash
cd desktop/src-tauri
cargo tauri dev
```

### 4. 运行测试与离线消融 / Tests & Causal Ablation

```bash
# 全量无硬件单元测试
PYTHONPATH=src pytest -q

# 严格因果回放与帧采样消融 (S1 / S2 / C1 / Direct Prompt)
PYTHONPATH=src python eval/ablation_frames.py
```

---

## 技术文档 / Documentation

- 完整技术架构、三大核心 Insight 建模、隐私硬删除契约与 UIST 2027 评测方案：[docs/CoDesk_技术架构与项目方案.md](docs/CoDesk_技术架构与项目方案.md)
