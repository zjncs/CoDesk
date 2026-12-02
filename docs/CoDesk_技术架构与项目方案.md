# CoDesk 技术架构与项目方案

**面向多应用桌面学习与工作的长时陪伴与认知沉淀引擎**
*Repository: `https://github.com/zjncs/CoDesk`*

---

## 一、项目定位与演进背景

我设计并构建 **CoDesk**，目标是在同一套工程底座上同时达成两件事：做出一款**每天愿意常驻在自己桌面上的轻量陪伴产品**，并交付一套**经得起 UIST 2027 严格实证检验的桌面认知计算系统**。

当前的桌面 AI 助手普遍停留在“瞬时截屏 + 单轮问答”的浅层形态：用户必须主动打断心流、框选屏幕、复述上下文，对话结束后所有工作轨迹随会话清零。另一端，传统屏幕录制与活动追踪工具虽然记录了全量数据，却只吐出冗长流水账或黑盒“专注度打分”，既无法直接沉淀为可复用的知识资产，也缺乏持续陪伴的交互温度。

在系统设计阶段，我系统调研了两个代表性开源架构范式，并以此作为 CoDesk 的工程参考基线：

1. **桌面上下文与 Agent 编排基线（参考 `Everywhere` 的架构分层）**：`Everywhere.Core` 将桌面上下文采集（`Automation`）、策略分发（`StrategyEngine`）、会话与执行管线（`Harness`）、结构化持久化（`Storage`）以及进程隔离（`ProcessIsolation`）清晰解耦。我借鉴这一商业级模块化分层思路，将其重构为面向长时陪伴的异步感知与认知编排引擎。
2. **常驻桌宠交互载体基线（参考 `BongoCat` 的原生悬浮架构）**：`BongoCat` 展示了无边框透明置顶窗口、鼠标点击穿透、系统托盘控制与低占用渲染的桌面陪伴范式。我以此确立 CoDesk 的视觉承载形态——它不是一个抢占全屏的聊天窗口，而是一个安静栖息在桌面角落、在关键节点递出高密度认知胶囊的轻量桌宠。

CoDesk 在代码层面 **100% 自主从零构建**，采用 **Rust (Tauri v2) 桌面桌宠壳 + Python 异步感知与 Agent 引擎** 双栈架构，零外部源码拷贝。我在上述基线之上引入三项决定性的演进：从“单帧瞬时理解”跃迁为“跨应用连续语义图”，从“通用屏幕摘要”跃迁为“个人认知增量 Semantic Diff”，从“单次会话记忆”跃迁为“天级个人知识库与次日无断层续接”。

---

## 二、三大核心技术 Insight

CoDesk 拒绝做大模型套壳（Prompt Wrapper）。核心智能全部下沉在本地确定性三阶段管线中，大模型仅承担最后一步的自然语言润色与对话合成；即使在完全断网、无 API Key 的离线模式下，三阶段核心管线依然完整可运行、可复现、可评测。

### Insight 1：动作与语义对齐 —— 隐式显著性跨应用工作语义图 (`WorkspaceGraphCompiler`)

真实桌面学习与工作天然是跨应用、非线性的：我在 PDF 论文中卡在某个公式，切到浏览器查阅定义，再切回 IDE 修改代码，随后又折返 PDF 核对符号。单帧截图丢失了这条跨应用因果链，而全量帧输入大语言模型则会被大量一扫而过的翻页噪音淹没。

我用 `WorkspaceGraphCompiler`（`src/codesk/core/workspace_graph.py`）在不依赖眼动仪的前提下完成动作与语义对齐：

- **隐式显著性权重模型**：系统将连续屏幕事件聚类为语义节点 `GraphNode(node_id, label, app_hint, text_digest, dwell_sec, change_density, revisit_count, salience_score, evidence_slices)`，以如下公式量化每个桌面语义单元的隐式认知权重：

  $$\text{Salience}(v) = \text{dwell\_sec}(v) \times \bigl(1 + \text{change\_density}(v)\bigr) \times \bigl(1 + \ln(1 + \text{revisit\_count}(v))\bigr)$$

  其中，`dwell_sec` 衡量有效停留时长，`change_density` 衡量局部滚动/编辑/高亮的画面变化密度，`revisit_count` 捕捉跨应用折返查阅次数。一扫而过的页面自然沉底，真正消耗认知资源的公式、报错栈与代码段自然浮出。
- **跨应用因果边构建**：当用户在短时间窗口内于节点 $u$ 与节点 $v$ 之间发生应用切换或内容回访，`WorkspaceGraphCompiler` 自动生成有向因果边 `CausalEdge(source_id, target_id, relation, weight, count)`，将零散窗口还原为可追溯的工作拓扑（如 `课程公式 -> 网页查概念 -> 本地代码验证`）。
- **双模式感知边界**：感知层原生支持 `pixel_only` 与 `pixel_plus_ax` 两种模式。默认 `pixel_only` 仅消费用户授权录制的桌面像素帧与时间戳（配合 `LocalOCREngine`），满足 UIST 2027 最小权限研究边界；日常商用或消融对照时可一键切换 `pixel_plus_ax`，叠加 `MacAXExtractor` 获取 macOS `AXUIElement` 窗口标题与焦点文本结构。

### Insight 2：个人认知过滤 + 桌面 Semantic Git Diff (`CognitiveGapFilter` + `SemanticDiffBuilder`)

同等显著性的桌面内容，对不同人的价值完全不同。我已经滚瓜烂熟的基础语法不该反复出现在笔记里，而反复回访、耗时卡壳的新概念才是真正的认知增量。

我将这一过程拆解为两个紧耦合的本地模块：

1. **个人认知增量过滤（`CognitiveGapFilter`，`src/codesk/core/cognitive_gap.py`）**
   - 维护跨天演化的个人知识条目 `KnowledgeEntry(concept, familiarity, exposure_count, last_seen_ts, user_pinned)`。
   - 对每个 `GraphNode` 计算认知增量得分：高熟悉度（`familiarity` 接近 1.0）且未置顶的概念自动衰减降权；低熟悉度、高回访次数或用户显式标星的概念显著提权。
   - **在线反馈闭环**：用户在 UI 中对胶囊执行 `[确认]`、`[编辑停点与下一步]` 或 `[删除]` 时，反馈实时回流至 `CognitiveGapFilter`，动态修正对应概念的熟悉度权重与过滤阈值。

2. **桌面 Semantic Git Diff 与三层认知边界胶囊（`SemanticDiffBuilder`，`src/codesk/core/semantic_diff.py`）**
   - 将冗余的来回翻页折叠为紧凑的语义变更集，并基于 `FrameDiffDetector` 输出的变化区域边界框（`changed_bbox`）裁剪高显著性局部高清原图切片 `EvidenceSlice(slice_id, timestamp_ms, active_sec, caption, bbox, ocr_excerpt, image_b64)`。
   - 每一张输出胶囊 `ThreeTierCapsule` 强制执行**三层认知边界 + `UNKNOWN` 诚实性契约**（`src/codesk/core/grounding.py`）：
     - **`OBS`（Observed Facts）**：直接锚定时间戳与局部截图/OCR 切片的屏幕客观事实；
     - **`INF`（Inferred Draft）**：模型基于语义图综合出的待核验草稿与停点建议，视觉上显式标注为未确认态；
     - **`CONF`（Confirmed Facts）**：经用户确认或编辑后的停点、结论与下一步行动；
     - **`UNKNOWN`（Epistemic Honesty）**：当画面持续静态超过 `static_threshold_sec`、处于暂停/离屏时段或 OCR/像素证据不足时，系统严格写入 `unknown_spans`。**CoDesk 在架构层面永久禁止推断用户“是否专注”或“是否走神”。**

### Insight 3：天级个人知识库与一日陪伴日报 (`DailyKnowledgeBase`)

桌面陪伴的价值不只发生在单个 45 分钟的番茄钟内，更发生在跨会话与跨天的连续性中。我用 `DailyKnowledgeBase`（`src/codesk/core/daily_kb.py`）将零散会话收束为天级个人认知资产：

- **每日目标契约（`DailyGoal`）**：记录当日目标、计划投入时长、累计活跃分钟数（由双时钟机制精确剔除暂停时段）与达成状态，作为桌宠顶部常驻锚点。
- **跨会话偏好规则（`PreferenceRule`）**：将用户在长期交互中沉淀的偏好（如“推导类笔记保留原图公式切片”、“代码排错胶囊优先记录报错栈与最终修复 diff”）结构化持久化为跨天生效的规则库，彻底超越单次会话的临时 Prompt 补丁。
- **一日陪伴日报与次日无断层续接（`DailyReport`）**：每日结束时自动聚合当日目标进度、已确认的认知增量（`key_learnings`）、未闭合停点（`unfinished_stop_points`）与次日开局建议（`next_day_suggestion`），导出结构化 JSON 与 Markdown 日报。次日启动桌面时，桌宠直接从昨日停点无缝续接，将冷启动成本降至最低。

---

## 三、商业级完整架构与模块职责

### 3.1 总体双进程架构与 Agent 上下游编排

CoDesk 采用**前后端彻底解耦的双进程本地架构**：前端为常驻系统层的 **Tauri v2 / Rust 桌宠壳与统一 Web 工作台**，后端为基于 **Python FastAPI + WebSocket** 的异步感知与 Agent 编排引擎。所有状态同步通过本地 `127.0.0.1:8895` 的 REST API 与 `/ws/live` 实时推送完成，前端同一套 HTML/CSS/JS 同时运行在 Tauri 透明悬浮窗与独立浏览器中。

```mermaid
flowchart LR
    subgraph Shell["Tauri v2 / Rust 桌面桌宠壳 (desktop/)"]
        PET["透明置顶桌宠舞台\n6态状态机 / 光球切换"]
        DRAWER["可展开工作台抽屉\nDiff胶囊 / 零解释对话 / 日报 / Trace"]
        TRAY["系统托盘 & 全局快捷键\nCmdOrCtrl+Shift+Space"]
    end

    subgraph Engine["Python 异步感知与 Agent 引擎 (src/codesk/)"]
        direction LR
        S1["Sensing Layer\nScreenCapture / FrameDiff\nLocalOCR / MacAX"]
        S2["PrivacyGate\n前置脱敏 & 硬删除回执"]
        S3["WorkspaceGraphCompiler\n隐式显著性 & 跨应用因果图"]
        S4["CognitiveGapFilter\n个人熟悉度衰减 & 盲区提权"]
        S5["SemanticDiffBuilder\n局部切片 & OBS/INF/CONF/UNKNOWN"]
        S6["StrategyRegistry\nStudyNotes / WorkStopPoint\nCompanionCue"]
        S7["AgentHarness\n全链路编排 & TraceSpan"]
        S8["DailyKnowledgeBase\n日目标 / 偏好规则 / 一日日报"]
        DB["CoDeskStore (SQLite)\n& LLMGateway (离线降级)"]
        HUB["CoDeskHub\nFastAPI REST + WS /ws/live"]

        S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7
        S7 --> S8 --> DB
        S7 --> HUB
        DB --> HUB
    end

    HUB <== "REST / WebSocket (no-store)" ==> PET
    HUB <== "REST / WebSocket (no-store)" ==> DRAWER
    TRAY --> PET
    TRAY --> DRAWER
```

### 3.2 核心模块职责矩阵

| 层级 | 模块路径 | 核心类 / 契约 | 职责定位 |
| :--- | :--- | :--- | :--- |
| **桌面原生壳** | `desktop/src-tauri/src/` | `lib.rs`, `main.rs` | Tauri v2 无边框透明置顶窗口、鼠标点击穿透（`set_ignore_cursor_events`）、紧凑桌宠/工作台抽屉尺寸切换（`set_window_mode`）、系统托盘菜单与全局快捷键 `CmdOrCtrl+Shift+Space` |
| **前端工作台** | `desktop/ui/` | `index.html`, `styles.css`, `app.js` | 原创 SVG/Canvas 桌宠（呼吸、眼神跟随、记笔记、休眠、光球切换）+ 四标签抽屉（Semantic Diff 胶囊、零解释对话、今日日报与隐私脱敏、Harness Trace 时间轴） |
| **感知层** | `src/codesk/sensing/` | `ScreenCaptureService`, `FrameDiffDetector`, `LocalOCREngine`, `MacAXExtractor` | 授权屏幕采集与离线帧注入、像素/块级差分与 `STATIC_SCREEN -> UNKNOWN` 判定、变化区域裁剪、macOS Vision OCR（含离线降级）、可选 `AXUIElement` 窗口树抽取 |
| **认知核心层** | `src/codesk/core/` | `WorkspaceGraphCompiler`, `CognitiveGapFilter`, `SemanticDiffBuilder`, `ThreeTierCapsule` | 三阶段核心本地算法：隐式显著性图编译、个人知识增量过滤、三层认知边界胶囊构建与 `UNKNOWN` 诚实性护栏 |
| **隐私与知识层** | `src/codesk/core/` | `PrivacyGate`, `RedactionReceipt`, `DailyKnowledgeBase`, `DailyReport` | LLM 调用前敏感片段拦截与字节级硬删除回执；每日目标、跨会话偏好规则与一日陪伴日报管理 |
| **策略与编排层** | `src/codesk/core/strategies/` & `harness.py` | `StrategyRegistry`, `StudyNotesStrategy`, `WorkStopPointStrategy`, `CompanionCueStrategy`, `AgentHarness` | 按场景动态路由输出策略；`AgentHarness` 串联全链路并在每个阶段发射结构化 `TraceSpan` 与 `ReasoningMetadata` |
| **适配与持久层** | `src/codesk/adapters/` | `LLMGateway`, `CoDeskStore` | 统一对接 DashScope / OpenAI 兼容接口 / 本地 Ollama，无 Key 时确定性离线合成；SQLite 持久化 7 张核心业务表 |
| **服务与入口层** | `src/codesk/server/` & `run.py` | `CoDeskHub`, `create_app`, `run.py` | 线程安全双时钟会话生命周期管理（`start/pause/resume/end`）、REST API、WebSocket 广播与统一 CLI 入口 |

### 3.3 服务接口与可观测 Harness Trace

`CoDeskHub` 通过 `src/codesk/server/app.py` 暴露完整 REST 与 WebSocket 契约：

- **会话与状态**：`GET /api/health`、`GET /api/state`、`POST /api/session/start`、`POST /api/session/pause`、`POST /api/session/resume`、`POST /api/session/end`
- **认知闭环**：`POST /api/goal`（更新当日目标）、`POST /api/capsule/{capsule_id}/confirm`（确认/编辑/删除胶囊并在线更新个人认知权重）、`POST /api/chat`（零解释陪伴对话）
- **隐私与日报**：`POST /api/privacy/redact`（指定区间硬删除并返回 `RedactionReceipt`）、`GET /api/daily-report`（获取当日结构化日报）
- **实时总线**：`WS /ws/live` 推送 `state`、`pet_state`、`trace`、`capsule`、`chat`、`cue` 六类事件

`AgentHarness` 在执行全链路时按统一格式发射 `TraceSpan(span_id, ts, clock, kind, title, summary, duration_ms, payload)`，覆盖 `SENSING`、`GRAPH`、`COGNITIVE_GAP`、`DIFF`、`STRATEGY`、`PRIVACY`、`DAILY_KB`、`CHAT` 八个分类。前端 Harness Trace 面板直接渲染毫秒级耗时条与可展开 JSON 载荷，实现端到端白盒可观测。

---

## 四、桌宠状态机与克制细节开口陪伴机制

桌面陪伴产品的成败取决于存在感与打扰度的精确平衡。CoDesk 定义了 **6 个严格互斥的桌宠状态**，由 `CompanionCueStrategy` 结合当前会话双时钟、视觉差分流与认知胶囊事件统一驱动：

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> COMPANION_QUIET: 启动会话 (session/start)
    COMPANION_QUIET --> NOTING_DIFF: 捕获高显著性增量节点
    NOTING_DIFF --> COMPANION_QUIET: 胶囊落盘完成
    COMPANION_QUIET --> UNKNOWN_REST: 静态屏 >= static_threshold_sec 或暂停
    UNKNOWN_REST --> COMPANION_QUIET: 检测到新视觉变化或恢复会话
    NOTING_DIFF --> SPEAKING_CUE: 触发自然停点 / 高认知卡壳阈值
    COMPANION_QUIET --> SPEAKING_CUE: 用户主动唤醒对话
    SPEAKING_CUE --> COMPANION_QUIET: 气泡自动收起或用户交互结束
    COMPANION_QUIET --> CELEBRATE: 完成胶囊确认 / 达成日目标
    CELEBRATE --> COMPANION_QUIET: 庆祝动效结束
    COMPANION_QUIET --> IDLE: 结束会话 (session/end)
    UNKNOWN_REST --> IDLE: 结束会话 (session/end)
```

### 状态行为与视觉映射

| 状态 | 触发条件 | 桌宠视觉反馈（双形态：几何桌宠 / 极简光球） | 开口权限 |
| :--- | :--- | :--- | :--- |
| `IDLE` | 未开启会话或已收工 | 柔和缓慢呼吸，低透明度静默待机 | 静默 |
| `COMPANION_QUIET` | 会话活跃且处于常规工作流 | 轻呼吸 + 视线微随光标方向，零文字气泡 | 静默 |
| `NOTING_DIFF` | `SemanticDiffBuilder` 正在编译增量胶囊 | 爪尖/笔尖轻点记录动效，状态灯短促微闪 | 静默（仅静默写入胶囊列表） |
| `UNKNOWN_REST` | 屏幕静态超时、离屏或手动暂停 | 闭眼休眠与微弱 `zzz` 动效，显式记录 `UNKNOWN` | 静默（绝不催促或评判走神） |
| `SPEAKING_CUE` | 跨应用高频卡壳回访、自然停点或用户点击对话 | 弹出单行克制细节气泡（如“刚才在公式页和代码间切了 3 次，需要把差异记成停点吗？”） | 低打扰单句触发，带冷却窗口 |
| `CELEBRATE` | 用户确认重要胶囊或完成每日目标 | 轻跃/光环扩散短动效，随即回归安静陪伴 | 一句简短正向确认 |

### 零解释陪伴对话（Zero-Context Chat）

当用户在工作流中卡壳并点击桌宠提问时，不需要粘贴代码或复述背景。`CompanionCueStrategy` 自动将当前活跃 `WorkspaceGraph` 的 Top-K 高显著节点、最近跨应用因果路径以及最近一张 `ThreeTierCapsule` 的 `OBS` 证据摘要注入 `stuck_chat.txt` 上下文模板，直接基于用户眼前正在处理的问题给出精准回应。

---

## 五、完整目录结构、隐私与数据硬删除契约

### 5.1 仓库目录结构

```text
CoDesk/
├── pyproject.toml                       # Python 包配置 (codesk, src 布局, [dev]/[mac])
├── run.py                               # 统一 CLI 入口 (--serve / --demo-replay / --daily-report)
├── README.md                            # 双语项目主页说明
├── .env.example                         # 本地环境变量模板
├── .gitignore                           # Python / Rust / 本地媒体与数据库忽略规则
├── .github/workflows/ci.yml             # 自动化 CI (compileall + 无硬件 pytest + JS 语法检查)
├── docs/
│   └── CoDesk_技术架构与项目方案.md      # 本架构与技术方案文档
├── desktop/
│   ├── src-tauri/                       # Tauri v2 Rust 桌面桌宠原生壳
│   │   ├── Cargo.toml
│   │   ├── tauri.conf.json
│   │   ├── build.rs
│   │   └── src/
│   │       ├── main.rs
│   │       └── lib.rs
│   └── ui/                              # 桌宠舞台 + 四标签工作台抽屉 (Tauri / 浏览器双运行)
│       ├── index.html
│       ├── styles.css
│       └── app.js
├── src/codesk/
│   ├── __init__.py
│   ├── sensing/                         # 感知层
│   │   ├── screen_capture.py            # 授权屏幕采集与离线帧注入
│   │   ├── frame_diff.py                # 像素差分、静态 UNKNOWN 检测与变化框裁剪
│   │   ├── ocr.py                       # macOS Vision OCR 与离线降级
│   │   └── ax_tree.py                   # 可选 macOS AXUIElement 抽取器
│   ├── core/                            # 认知计算与编排核心
│   │   ├── grounding.py                 # OBS / INF / CONF / UNKNOWN 数据契约
│   │   ├── workspace_graph.py           # Insight 1: 隐式显著性跨应用语义图
│   │   ├── cognitive_gap.py             # Insight 2a: 个人认知增量过滤与在线反馈
│   │   ├── semantic_diff.py             # Insight 2b: 局部切片与三层 Semantic Diff 胶囊
│   │   ├── privacy.py                   # PrivacyGate 前置脱敏与硬删除回执
│   │   ├── daily_kb.py                  # Insight 3: 日目标、跨天偏好规则与一日日报
│   │   ├── harness.py                   # AgentHarness 全链路编排与 TraceSpan
│   │   └── strategies/
│   │       ├── registry.py              # 策略注册中心
│   │       ├── study_notes.py           # 学习笔记增量策略
│   │       ├── work_stoppoint.py        # 工作进度与前瞻停点策略
│   │       └── companion_cue.py         # 6态桌宠状态机与零解释对话上下文
│   ├── adapters/
│   │   ├── llm.py                       # 多模型网关 + 无 Key 确定性离线合成
│   │   └── store.py                     # SQLite 持久化 (7张业务表)
│   ├── prompts/
│   │   ├── study_notes.txt
│   │   ├── work_stoppoint.txt
│   │   ├── stuck_chat.txt
│   │   └── companion_cue.txt
│   └── server/
│       ├── __init__.py
│       ├── hub.py                       # CoDeskHub 双时钟会话协调与 WS 广播
│       └── app.py                       # FastAPI REST API + 静态资源托管
├── eval/
│   ├── causal_replay.py                 # 严格因果 (<= t) 离线回放与零未来泄漏断言
│   └── ablation_frames.py               # S1 / S2 / C1 与 Direct Prompt 消融评测
└── tests/                               # 100% 无硬件离线自动化测试套件
    ├── test_sensing_and_diff.py
    ├── test_workspace_graph_and_gap.py
    ├── test_daily_kb_and_privacy.py
    ├── test_harness_and_server.py
    └── test_causal_replay_and_ablation.py
```

### 5.2 隐私边界与数据硬删除契约

CoDesk 将隐私控制下沉为不可绕过的系统级硬约束：

1. **前置脱敏闸门（`PrivacyGate`）**：所有捕获帧与 OCR 文本在进入 `WorkspaceGraphCompiler` 或任何外部 LLM 网关之前，必须先经由 `PrivacyGate` 执行规则过滤（支持按敏感关键词、窗口标题正则、时间区间屏蔽）。被拦截帧立即从内存缓冲区剔除，绝不进入下游 Prompt。
2. **可审计硬删除回执（`RedactionReceipt`）**：用户随时可通过界面或 `POST /api/privacy/redact` 指定时间区间执行硬删除。系统同步清除原始帧缓存、对应切片、关联胶囊及 SQLite 记录，并签发不可伪造的结构化回执 `RedactionReceipt(receipt_id, session_id, redacted_frames, deleted_bytes, timestamp)` 写入持久化审计表。
3. **默认会话后即毁原始帧**：配置项 `CODESK_DELETE_RAW_AFTER_SESSION=true` 默认开启，会话结束后仅保留用户确认的轻量化胶囊与局部证据切片，原始全屏像素帧直接销毁。
4. **本地优先与零缓存响应头**：后端仅绑定 `127.0.0.1`，所有 HTTP 响应强制注入 `Cache-Control: no-store, no-cache, must-revalidate`；不依赖任何云端账号即可完成全部核心感知、图谱编译、知识库沉淀与日报导出。

---

## 六、核心消融与评测设计（面向 UIST 2027）

为在 UIST 2027 评审中提供扎实、可复现的实证支撑，我在 `eval/` 中构建了离线因果评测体系，并配套设计了人类用户研究指标。

### 6.1 严格因果回放基座（`eval/causal_replay.py`）

离线回放引擎强制执行时间因果不变量：在任意回放时刻 $t$，系统输入严格限定为时间戳 $\le t$ 的帧与历史知识状态；任何试图引用 $> t$ 帧或未来事件的操作都会触发显式断言异常，彻底杜绝评估阶段的未来信息泄漏。

### 6.2 四组核心消融实验矩阵（`eval/ablation_frames.py`）

| 消融维度 | 对照条件 | 核心检验假设 |
| :--- | :--- | :--- |
| **1. 时间连续性消融** | `S1`（仅结束单帧） vs `S2`（起止双帧） vs `C1`（连续帧 `WorkspaceGraph + CognitiveGap + SemanticDiff`） | 验证连续帧隐式显著性与跨应用因果边在还原真实卡壳路径与关键学习增量上显著优于单帧/双帧快照 |
| **2. 感知边界消融** | `pixel_only`（纯像素 + 本地 OCR） vs `pixel_plus_ax`（叠加 macOS `AXUIElement` 窗口树） | 量化“最小权限纯像素边界”与“系统级辅助功能树”在跨应用节点召回率、OCR 容错率与隐私侵入度上的帕累托前沿 |
| **3. 认知管线消融** | `Direct Prompt Baseline`（直接拼接 OCR 文本调用 LLM） vs `Full CoDesk`（三阶段本地管线） | 验证 `CognitiveGapFilter` 与 `SemanticDiffBuilder` 在降低冗余字数、提升证据锚定率与抑制幻觉上的核心贡献 |
| **4. 跨天记忆消融** | `Session-Only`（单会话无状态） vs `DailyKB`（天级知识库 + 偏好规则） | 评估多日连续工作场景下，重复已知概念的过滤效率与次日停点续接的准确度提升 |

### 6.3 核心定量与人机交互评测指标

1. **TTCA（Time-to-Context-Acquisition，任务续接恢复时间）**：衡量用户在中断 2 小时或隔夜回归桌面后，借助 CoDesk 停点胶囊与局部证据切片重新进入有效工作状态所需的时间（秒），直接对照无辅助基线与纯录屏回看基线。
2. **编辑负担（Edit Burden & Confirmation Ratio）**：统计用户将 `INF` 待核验草稿转化为 `CONF` 确认停点时的字符级编辑距离（Normalized Levenshtein Distance）与一键确认率，验证胶囊的“开箱即用度”。
3. **认知诚实率（Epistemic Calibration & `UNKNOWN` Honesty）**：在人工注入的静态屏、离屏休息与模糊画面片段上，检验系统正确输出 `UNKNOWN` 的召回率，以及零“专注/走神”幻觉推断的合规率（目标 100%）。
4. **显著性对齐度（Salience Alignment F1）**：以用户事后标注的高价值学习/工作节点为真值，评估 `WorkspaceGraphCompiler` Top-K 节点的 Precision/Recall/F1 与跨应用因果边准确率。
