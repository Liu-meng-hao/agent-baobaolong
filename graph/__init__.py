"""智能体编排层。

router  快车道漏斗（零 LLM 的确定性入口）
agent   deepagents 外壳（主 Agent + 子 Agent + 工具）
"""

from graph.router import RouteDecision, route

__all__ = ["RouteDecision", "route"]