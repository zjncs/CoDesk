"""Offline causal replay and priority ablation harness (S1 vs S2 vs Direct-Prompt vs CoDesk C1)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Sequence

from codesk.core.cognitive_gap import PersonalKnowledgeStore
from codesk.core.semantic_diff import build_semantic_diff_capsules
from codesk.core.workspace_graph import compile_workspace_graph, extract_key_terms
from codesk.models import DiffCapsule, ScenarioMode, ScreenFrame


def slice_causal_frames(frames: Sequence[ScreenFrame], cutoff_sec: float) -> list[ScreenFrame]:
    """Strict causal slice: guarantees NO frame with active_sec > cutoff_sec leaks into replay."""
    sliced = [f for f in frames if f.active_sec <= cutoff_sec]
    assert all(f.active_sec <= cutoff_sec for f in sliced), "Causal violation: future frame leaked!"
    return sliced


@dataclass
class AblationMetrics:
    condition: str
    input_frame_count: int
    capsule_count: int
    target_term_recall: float
    noise_leakage_rate: float
    familiar_leakage_rate: float
    causal_loop_count: int
    input_char_count: int
    output_char_count: int
    compression_ratio: float

    def to_dict(self) -> dict:
        return asdict(self)


def _eval_condition(
    condition: str,
    frames: Sequence[ScreenFrame],
    *,
    goal: str,
    scenario: ScenarioMode,
    target_terms: set[str],
    noise_terms: set[str],
    familiar_terms: set[str],
    knowledge: PersonalKnowledgeStore | None,
    use_salience_filter: bool = True,
    slices_dir: str | Path | None = None,
) -> tuple[AblationMetrics, list[DiffCapsule]]:
    graph = compile_workspace_graph(frames)
    if knowledge is not None:
        knowledge.score_graph_cognitive_gap(graph, goal_terms=extract_key_terms(goal))
    else:
        for n in graph.nodes.values():
            n.cognitive_gap_score = 1.0 if not n.is_unknown else 0.0
            n.final_priority = n.salience_score if use_salience_filter else (0.5 if not n.is_unknown else 0.0)

    capsules = build_semantic_diff_capsules(
        graph,
        goal=goal,
        scenario=scenario,
        slices_dir=slices_dir,
        max_capsules=4 if use_salience_filter else 20,
        min_priority=0.08 if use_salience_filter else 0.0,
    )

    out_terms = {t.lower() for c in capsules if not c.is_unknown for t in c.key_terms}
    recall = len(out_terms & target_terms) / float(max(1, len(target_terms)))
    noise_leak = len(out_terms & noise_terms) / float(max(1, len(noise_terms))) if noise_terms else 0.0
    fam_leak = len(out_terms & familiar_terms) / float(max(1, len(familiar_terms))) if familiar_terms else 0.0
    loops = sum(1 for e in graph.edges.values() if e.relation in ("cross_reference", "return_verify"))

    in_chars = sum(len(f.ocr_text or "") for f in frames)
    out_chars = sum(len(c.obs_snippet) + len(c.inf_summary) for c in capsules)
    comp = round(out_chars / float(max(1, in_chars)), 3)

    return (
        AblationMetrics(
            condition=condition,
            input_frame_count=len(frames),
            capsule_count=len([c for c in capsules if not c.is_unknown]),
            target_term_recall=round(recall, 3),
            noise_leakage_rate=round(noise_leak, 3),
            familiar_leakage_rate=round(fam_leak, 3),
            causal_loop_count=loops,
            input_char_count=in_chars,
            output_char_count=out_chars,
            compression_ratio=comp,
        ),
        capsules,
    )


def run_priority_ablation(
    frames: Sequence[ScreenFrame],
    *,
    goal: str,
    target_terms: Iterable[str],
    noise_terms: Iterable[str] = (),
    familiar_terms: Iterable[str] = (),
    scenario: ScenarioMode = "study_notes",
    slices_dir: str | Path | None = None,
) -> list[AblationMetrics]:
    """Compare S1 (single end-frame), S2 (start+end), Direct-Prompt (no graph/gap), and C1 (Full CoDesk)."""
    ordered = sorted(frames, key=lambda f: f.active_sec)
    if not ordered:
        return []
    t_set = {t.lower() for t in target_terms}
    n_set = {t.lower() for t in noise_terms}
    f_set = {t.lower() for t in familiar_terms}

    ks = PersonalKnowledgeStore()
    if f_set:
        ks.set_familiar(f_set, mastery=0.90)

    s1_m, _ = _eval_condition(
        "S1_SingleEndFrame",
        [ordered[-1]],
        goal=goal,
        scenario=scenario,
        target_terms=t_set,
        noise_terms=n_set,
        familiar_terms=f_set,
        knowledge=None,
        use_salience_filter=False,
    )
    s2_frames = [ordered[0], ordered[-1]] if len(ordered) > 1 else [ordered[-1]]
    s2_m, _ = _eval_condition(
        "S2_StartEndFrames",
        s2_frames,
        goal=goal,
        scenario=scenario,
        target_terms=t_set,
        noise_terms=n_set,
        familiar_terms=f_set,
        knowledge=None,
        use_salience_filter=False,
    )
    direct_m, _ = _eval_condition(
        "Direct_AllFrames_NoFilter",
        ordered,
        goal=goal,
        scenario=scenario,
        target_terms=t_set,
        noise_terms=n_set,
        familiar_terms=f_set,
        knowledge=None,
        use_salience_filter=False,
    )
    c1_m, _ = _eval_condition(
        "C1_Full_CoDesk_3Stage",
        ordered,
        goal=goal,
        scenario=scenario,
        target_terms=t_set,
        noise_terms=n_set,
        familiar_terms=f_set,
        knowledge=ks,
        use_salience_filter=True,
        slices_dir=slices_dir,
    )
    return [s1_m, s2_m, direct_m, c1_m]
