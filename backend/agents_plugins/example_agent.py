# -*- coding: utf-8 -*-
"""最小 AI 玩家插件示例（不是强 AI，只演示统一接口）。

启用：
    AI_PLAYER=agents_plugins.example_agent

它只做合法动作，不读取任何私有信息 —— 适合验证插件接线是否通。
"""
import random
from typing import Any, Dict, List

from agent_api import Decision


class ExampleAgent:
    kind = "example"
    model = "example-random"
    personality = None
    level = ""
    experiences: List[str] = []
    summarize = None
    best_of = 1
    prefetch = False

    def __init__(self, seat: int, rng=None) -> None:
        self.seat = int(seat)
        self.rng = rng or random.Random(seat * 7919)

    def _others(self, view: Dict[str, Any]) -> List[int]:
        return [p["seat"] for p in view["players"]
                if p["alive"] and p["seat"] != self.seat]

    def speak(self, view: Dict[str, Any], history: List[str]) -> Decision:
        return Decision(text="我先过，听大家的。", raw='{"thought":"观察"}')

    def act_on_target(self, view: Dict[str, Any], history: List[str],
                      kind: str) -> Decision:
        pool = self._others(view)
        return Decision(target=self.rng.choice(pool) if pool else None,
                        raw=f'{{"target":{pool[0] if pool else -1}}}')

    def decide_yes(self, view: Dict[str, Any], history: List[str],
                   kind: str) -> Decision:
        return Decision(yes=None)

    def decide_target(self, view: Dict[str, Any], history: List[str],
                      kind: str) -> Decision:
        return self.act_on_target(view, history, kind)


def create_agent(seat: int, rng=None, level: str = "", config=None):
    ag = ExampleAgent(seat, rng)
    ag.level = level
    return ag
