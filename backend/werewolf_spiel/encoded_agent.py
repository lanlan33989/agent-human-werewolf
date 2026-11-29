"""Action sampling and stored trajectories for pluggable encoders."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any

import torch
from torch.distributions import Categorical
from full_train.agents import Decision


@dataclass
class EncodedTransition:
    seat: int
    role: str
    obs: Any  # prepared, detached payload; not necessarily a vector
    legal: tuple[int, ...]
    action: int
    old_logp: float
    old_value: float
    on_policy: bool
    reward: float = 0.0


class EncodedAgent:
    def __init__(self, model, training=True, greedy=False, seed=None):
        self.model = model.eval()
        self.training = training
        self.greedy = greedy
        # Independent per-seat stream for paired league matches. Legacy
        # callers without a seed retain their previous global Torch stream.
        self.generator = None
        if seed is not None:
            self.generator = torch.Generator(device=next(model.parameters()).device)
            self.generator.manual_seed(seed)

    @torch.no_grad()
    def decide(self, observation):
        payload = self.model.prepare(observation)
        logits, values = self.model(self.model.collate([payload]))
        if logits.shape[0] != 1 or values.shape != (1,):
            raise ValueError("rollout encoder must preserve the batch axis")
        logits = logits[0]
        mask = torch.full_like(logits, float("-inf"))
        mask[list(observation.legal_actions)] = 0.0
        dist = Categorical(logits=logits + mask)
        if self.greedy:
            action = torch.argmax(logits + mask)
        elif self.generator is not None:
            action = torch.multinomial(dist.probs, 1, generator=self.generator).squeeze(0)
        else:
            action = dist.sample()
        return (Decision(int(action.item()), float(dist.log_prob(action).item()),
                         float(values[0].item()), bool(self.training)), payload)
