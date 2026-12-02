# CoDesk

**桌面实时陪伴桌宠与认知沉淀引擎 · Desktop Companion Pet & Implicit-Salience Semantic Diff Engine**

CoDesk 是一个采用 **Electron 透明置顶桌宠壳（`app/`）+ Python 本地感知与 Agent 核心引擎（`src/codesk/`）** 构建的桌面实时陪伴产品。屏幕抽帧、脏矩形差分、Apple Vision OCR、SQLite 索引与 Markdown 记忆均在本地运行；**启用本地 Ollama 或离线模式时完全本地化**，启用云端大模型（DashScope / OpenAI 兼容）时仅将脱敏后的文本上下文发送至用户自行配置的模型接口。

---

## 核心架构与特性

1. **纯透明置顶桌宠形态（`app/`）**
   - 无边框透明置顶、空白区鼠标穿透、自由拖拽、眼神跟随光标与状态微动作（静默陪伴 / 记笔记 / 休眠未知 / 轻气泡提示）。
   - 左键点击桌宠或按 `Cmd+Shift+Space` 呼出极简毛玻璃卡片：**笔记停点 / 零解释快聊 / Markdown 记忆日报 / 三档模型与权限设置**。
   - 右键桌宠或顶部 `🐾 CoDesk` 菜单栏可一键打开独立开发者调试台（`http://127.0.0.1:8895/debug`）与 macOS 录屏权限设置。
2. **三阶段本地计算管线（`src/codesk/core/`）**
   - **隐式显著性跨应用工作语义图（`workspace_graph.py`）**：按 `dwell_sec * (1 + change_density) * (1 + log1p(revisit_count))` 量化关注热力并建立跨应用因果边。
   - **个人认知增量过滤 + Semantic Diff 胶囊（`cognitive_gap.py`、`semantic_diff.py`）**：衰减已熟知概念、高亮卡壳盲区、裁剪局部原图切片，严格按 `OBS`（屏幕证据）/ `INF`（待核验草稿）/ `CONF`（用户确认）输出，静态或证据不足保留 `UNKNOWN`。
   - **可审计 Markdown 记忆库 + `MemoryCurator`（`markdown_memory.py`、`curator.py`、`daily_kb.py`）**：自动归并沉淀为人类直接可读可改的 `output/memory/{daily,topics,rules.md}`。
3. **三档模型路由与原生 Apple Vision OCR（`config/settings.py`、`adapters/model_router.py`、`scripts/codesk_ocr.swift`）**
   - `Vision`（看屏）/ `Chat`（对话）/ `Memory`（记忆整理）分开配置，支持 DashScope / OpenAI-compatible / Ollama，修改设置后热生效。
   - 内置原生 macOS Swift `Vision.framework` 离线 OCR 编译源码（`scripts/codesk_ocr.swift`）。

---

## 目录结构

```text
CoDesk/
├── app/                         # Electron 透明置顶桌宠 + 毛玻璃工作卡片
├── src/codesk/
│   ├── config/                  # 持久化设置与三档模型配置 (~/.codesk/settings.json)
│   ├── sensing/                 # 桌面录屏、脏矩形差分、Apple Vision OCR、可选 AX 树
│   ├── core/                    # workspace_graph, cognitive_gap, semantic_diff, grounding,
│   │                            # markdown_memory, curator, daily_kb, privacy, harness, strategies/
│   ├── adapters/                # model_router (Vision/Chat/Memory), llm, store (SQLite)
│   └── server/                  # FastAPI + WebSocket 守护引擎 + 开发者 /debug 控制台
├── scripts/codesk_ocr.swift     # 原生 macOS Apple Vision OCR 源码
├── eval/                        # 严格因果回放 (<= t) 与单帧/多帧/Direct Prompt 消融
├── tests/                       # 全量无硬件自动化测试 (17 passed)
└── docs/                        # 完整技术架构与项目方案
```

---

## 快速开始

### 1. 安装 Python 核心引擎与原生 macOS Vision OCR

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 可选（macOS）：编译原生 Apple Vision OCR 助手
mkdir -p bin
swiftc -O scripts/codesk_ocr.swift -o bin/codesk-ocr -framework Vision -framework AppKit -framework Foundation
```

### 2. 启动 Electron 透明桌宠（自动拉起后台 Python 引擎）

```bash
cd app
npm install
npm start
```

### 3. 运行离线测试与消融评测

```bash
# 全量无硬件单元测试
PYTHONPATH=src pytest -q

# 合成多应用会话回放
PYTHONPATH=src python run.py --demo-replay

# 严格因果回放与帧采样消融 (S1 / S2 / Direct Prompt / C1)
PYTHONPATH=src python eval/ablation_frames.py
```

---

## 文档

- 完整技术架构与项目方案：[docs/CoDesk_技术架构与项目方案.md](docs/CoDesk_技术架构与项目方案.md)
