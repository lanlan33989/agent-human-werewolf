"""Action sampling and stored trajectories for pluggable encoders."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any

import torch
from torch.distributions import Categorical
from full_train.agents import Decision, RuleAgent
from .heuristic_prior import HeuristicPrior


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
    teacher_action: int | None = None
    action_bias: tuple[float, ...] | None = None


class EncodedAgent:
    def __init__(self, model, training=True, greedy=False, seed=None, teacher_codec=None, policy_prior=None):
        self.model = model.eval()
        self.training = training
        self.greedy = greedy
        self.teacher_codec = teacher_codec
        self.teacher = RuleAgent(seed) if training and teacher_codec is not None else None
        self.policy_prior = policy_prior if policy_prior is not None else getattr(model, 'policy_prior', HeuristicPrior())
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
        legal = list(observation.legal_actions)
        action_bias = self.policy_prior.biases(observation)
        mask[legal] = 0.0 if action_bias is None else logits.new_tensor(action_bias)
        dist = Categorical(logits=logits + mask)
        if self.greedy:
            action = torch.argmax(logits + mask)
        elif self.generator is not None:
            action = torch.multinomial(dist.probs, 1, generator=self.generator).squeeze(0)
        else:
            action = dist.sample()
        teacher_action = None
        if self.teacher is not None:
            teacher_action = self.teacher.act(None, observation.legal_actions,
                                              self.teacher_codec, observation.view).action
        return (Decision(int(action.item()), float(dist.log_prob(action).item()),
                         float(values[0].item()), bool(self.training), teacher_action, action_bias), payload)
