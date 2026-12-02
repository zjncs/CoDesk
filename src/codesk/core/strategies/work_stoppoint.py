"""WorkStopPointStrategy: progress & forward-looking stop-point capsules."""

from __future__ import annotations

from codesk.core.strategies.registry import BaseStrategy, StrategyContext, StrategyOutput


class WorkStopPointStrategy(BaseStrategy):
    """Formats salient workspace nodes into resumption-ready work stop-point capsules."""

    name = "work_stoppoint"

    def execute(self, ctx: StrategyContext) -> StrategyOutput:
        enriched = list(ctx.capsules)
        cross_app_edges = [
            e for e in ctx.graph.edges if "cross_app" in e.relation
        ]

        for cap in enriched:
            cap.strategy = self.name
            if not cap.next_step:
                if cap.causal_path:
                    cap.next_step = f"下次从「{cap.causal_path[-1]}」继续推进下一步改动。"
                else:
                    cap.next_step = f"回到「{cap.title}」确认当前停点并继续。"

        summary = (
            f"生成 {len(enriched)} 条工作停点胶囊，"
            f"捕获 {len(cross_app_edges)} 条跨应用因果链路，"
            f"静态未知区间 {len(ctx.graph.static_spans)} 段。"
        )
        pet_state = "NOTING_DIFF" if enriched else "COMPANION_QUIET"
        if not enriched and ctx.graph.static_spans:
            pet_state = "UNKNOWN_REST"

        return StrategyOutput(
            strategy_name=self.name,
            capsules=enriched,
            pet_state=pet_state,
            summary=summary,
            metadata={
                "cross_app_edge_count": len(cross_app_edges),
                "static_spans": len(ctx.graph.static_spans),
            },
        )
