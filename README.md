# CoDesk

CoDesk 是 macOS 上常驻的 Electron 桌宠。为今天的任务设定目标和时长后，桌宠可以根据可观察的桌面活动给出低打扰提示，记下工作进展，并在下次打开时帮你接着做。

## 桌面体验

- 点桌宠或按 ⌘⇧Space，设定目标和时长。首次开始需要 macOS 录屏授权。桌宠会显示是否在看屏，锁屏时暂停。
- 在「继续工作」看上次做到哪、下一步和相关线索。可以保存或修正这一步，也可以记住今后的提示偏好。
- 「问一下」带上最近屏幕文字和当前项目的记忆。默认本地处理，设置里可主动启用云端 AI。
- 「回顾」显示排版后的日报、未完事项和可复用的排错流程。文件保存在 CoDesk 数据目录的 memory 文件夹，已确认的排错流程可导出为 SKILL.md。
- 「设置」可开启下次打开后继续看屏，或删除本地记录。删除可能清除同一段会话的派生笔记。已提交给云端模型的数据由服务商管理。

## 感知与研究

低成本路径在本地比较画面变化，结合前台应用、窗口信息和 Apple Vision OCR。视觉模型仅在变化和文字信息满足升级条件时调用。启用云端 AI 后，该路径可上传压缩画面及屏幕文字，默认关闭。

跨应用语义图用停留、切换和回访构建工作轨迹。时间与内容相符的报错、参考资料、编辑以及同一检查的成功输出，可形成一个待核验的排错解释。有限的桌面偏离信号只触发询问，静止、离席和无法区分的活动保留为未知。屏幕上的检查通过只说明这项检查，任务整体是否完成仍由用户确认。

项目续接按目标标题匹配，快聊有上下文预算及项目记忆检索。开发调试入口需显式设置 CODESK_DEBUG=1。合成回放和自动化测试可验证机制，真实用户效果仍需实测。

## 本地运行与打包

~~~bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
mkdir -p bin
swiftc -O scripts/codesk_ocr.swift -o bin/codesk-ocr -framework Vision -framework AppKit -framework Foundation
npm --prefix app ci
npm --prefix app start
~~~

~~~bash
.venv/bin/python -m pytest
PYTHONPATH=src .venv/bin/python eval/ablation_frames.py
./scripts/build-mac-backend.sh
npm --prefix app run dist:mac
~~~

安装包输出在 dist-release，包含 Electron、Python 引擎及原生 OCR，无需在用户机器上另外安装 Python。打包应在目标 Mac 架构上执行。本地构建使用 ad-hoc 签名，公开分发所用的 Developer ID 签名和 Apple 公证需单独配置。

早期技术设计见 [技术架构与项目方案](docs/CoDesk_技术架构与项目方案.md)。
