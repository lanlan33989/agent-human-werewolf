"""Small local examples exercising the plugin boundaries, not strong policies."""
from __future__ import annotations
import random


class ExamplePolicy:
    def __init__(self, seed):
        self.rng = random.Random(seed)

    def decide(self, observation):
        # Prefer a pass where legal; otherwise choose uniformly.
        # Every field is player-visible; no Game or true role table.
        for action, kind, target in observation.legal_commands:
            if kind == "say_pass":
                return action
        return self.rng.choice(observation.legal_actions)


def build_policy(context, config, role, seed):
    if config:
        raise ValueError("example policy accepts no config")
    return ExamplePolicy(seed)


def render_plan(request):
    from werewolf_language.decoder import TemplateDecoder
    return TemplateDecoder().render(request).text
