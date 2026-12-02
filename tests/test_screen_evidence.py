from codesk.core.screen_evidence import foreground_text, screen_regions, summarize_screen
from codesk.core.harness import AgentHarness
from codesk.core.workspace_graph import FrameEvent


def test_spatial_regions_keep_browser_and_terminal_separate():
    blocks = [
        {"text": "Terminal Shell Edit View", "bbox": [0.57, 0.1, 0.22, 0.03]},
        {"text": "Chrome File Edit View History", "bbox": [0.04, 0.1, 0.3, 0.03]},
        {"text": "AssertionError: expected 200, got 401", "bbox": [0.58, 0.35, 0.32, 0.04]},
        {"text": "Set SESSION_TOKEN before login.", "bbox": [0.05, 0.3, 0.36, 0.04]},
        {"text": "$ pytest tests/test_login.py", "bbox": [0.58, 0.2, 0.25, 0.04]},
        {"text": "1 failed", "bbox": [0.58, 0.45, 0.07, 0.04]},
    ]
    regions = screen_regions(blocks)
    assert [region["position"] for region in regions] == ["left", "right"]
    text = foreground_text("", regions, "Terminal")
    summary = summarize_screen("Terminal", "Login tests", text)
    assert "expected 200, got 401" in summary["inferred_draft"]
    assert "pytest tests/test_login.py" in summary["next_step"]
    assert "Chrome" not in summary["inferred_draft"]
    assert "SESSION_TOKEN" in foreground_text("", regions, "Chrome")


def test_latest_command_uses_only_output_below_it():
    content = "$ pytest old.py\n5 passed\n$ pytest login.py\nAssertionError: received 401\n1 failed"
    summary = summarize_screen("Terminal", "pytest", content)
    assert "1 failed" in summary["inferred_draft"]
    assert "5 passed" not in summary["inferred_draft"]
    assert "pytest login.py" in summary["next_step"]
    summary = summarize_screen("Terminal", "pytest", content + "\n$ pytest signup.py")
    assert "还没有可确认的结果" in summary["inferred_draft"]
    assert "1 failed" not in summary["inferred_draft"]


def test_pipeline_uses_most_recent_test_result_and_falls_back_on_nontext():
    harness = AgentHarness()
    earlier = FrameEvent("old", 0, 0, app_hint="Terminal", window_title="Login", ocr_text="$ pytest login.py\nAssertionError: got 401\n1 failed")
    later = FrameEvent("new", 1000, 1, app_hint="Terminal", window_title="Login", ocr_text="$ pytest login.py\n12 passed")
    output = harness.run_pipeline("s", [earlier, later], strategy="work_stoppoint")
    assert "12 passed" in output.capsules[0].inferred_draft
    assert "401" not in output.capsules[0].inferred_draft
    assert "未提取到足够文字" in summarize_screen("Preview", "Chart", "")["inferred_draft"]
    assert "画面识别" in summarize_screen("Preview", "Chart", "Figure 1", "图中有两组柱状数据")["inferred_draft"]


def test_real_macos_ocr_noise_filtered_and_wrapped_lines_merged():
    messy_ocr = (
        "Antigravity File\n"
        "Edit View\n"
        "Window\n"
        "1←→Q Retrievi....\n"
        "：\n"
        "目\n"
        "•J/パW以三\n"
        "1.打开 系统设置 → 隐私与安全性→ 录屏与系统\n"
        "录音 （Screen & System Audio Recording）；\n"
        "2. 找到并开启 Electron（以及如果你是在终\n"
        "端/IDE 里拉起的，一并开启对应的宿主应用）\n"
    )
    summary = summarize_screen("Antigravity", "CoDesk 权限配置", messy_ocr)
    draft = summary["inferred_draft"]
    assert "Antigravity File" not in draft
    assert "Edit View" not in draft
    assert "Retrievi" not in draft
    assert "以三" not in draft
    assert "系统设置" in draft
    assert "找到并开启 Electron" in draft


def test_causal_graph_infers_action_intent_and_completion():
    from codesk.core.workspace_graph import WorkspaceGraphCompiler

    compiler = WorkspaceGraphCompiler()
    events = [
        FrameEvent("e1", 1000, 0.0, app_hint="Terminal", window_title="pytest", ocr_text="$ pytest test_auth.py\nAssertionError: 401\n1 failed", diff_score=0.3),
        FrameEvent("e2", 15000, 15.0, app_hint="Google Chrome", window_title="FastAPI Docs", ocr_text="Set Authorization Bearer header for token verification", diff_score=0.4),
        FrameEvent("e3", 30000, 30.0, app_hint="Code", window_title="auth.py", ocr_text="headers = {'Authorization': f'Bearer {token}'}", diff_score=0.3),
        FrameEvent("e4", 45000, 45.0, app_hint="Terminal", window_title="pytest", ocr_text="$ pytest test_auth.py\n4 passed in 0.21s", diff_score=0.25),
    ]
    graph = compiler.compile("sess_causal", events)
    assessment = graph.infer_causal_assessment()
    assert assessment["overall_completion"] == "verified_done"
    intents = {e.inferred_intent for e in graph.edges}
    assert "error_lookup" in intents
    assert "apply_reference" in intents
    assert "verify_execution" in intents
