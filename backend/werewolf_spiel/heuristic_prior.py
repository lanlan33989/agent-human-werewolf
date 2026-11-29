"""Finite logit biases computed from the acting seat's legal observation."""
from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class HeuristicPrior:
    strength: float = 0.0

    def __post_init__(self):
        if (type(self.strength) not in (int, float) or not math.isfinite(self.strength)
                or not 0 <= self.strength <= 3):
            raise ValueError('prior strength must be finite and between 0 and 3')

    def metadata(self):
        return {'version': 'wolf-seer-v1', 'strength': self.strength}

    @classmethod
    def from_metadata(cls, config):
        if config is None:
            return cls()
        if not isinstance(config, dict) or set(config) != {'version', 'strength'} or config['version'] != 'wolf-seer-v1':
            raise ValueError('unsupported policy prior configuration')
        return cls(config['strength'])

    def biases(self, observation):
        """Return biases in legal_actions order, or None for an inactive prior."""
        if not self.strength:
            return None
        view = observation.view
        role = view.get('role')
        stage = view.get('decision_kind')
        if role == 'wolf' and stage in {'wolf_pick', 'wolf_finalize', 'vote'}:
            scores = _wolf_scores(observation, stage)
        elif role == 'seer' and stage in {'seer_pick', 'vote'}:
            scores = _seer_scores(observation, stage)
        else:
            return None
        return tuple(self.strength * scores[action] for action in observation.legal_actions)


def _wolf_scores(observation, stage):
    seat = observation.player
    others = set(observation.view.get('team_mates', ()))
    team = others | {seat}
    points = {int(wolf): target for wolf, target in (observation.view.get('wolf_points') or {}).items()}
    active_others = others & points.keys()
    scores = {}
    for action, kind, target in observation.legal_commands:
        if kind == 'confirm':
            target = points.get(seat)
        if stage == 'vote':
            scores[action] = -1.1 if target == -1 else (-2.0 if target in team else 0.0)
            continue
        agreement = sum(points[wolf] == target for wolf in active_others) / max(1, len(active_others))
        if target in team:
            # Explicit coordination on a friendly target softens the penalty.
            score = -2.3 + 1.1 * agreement
        elif target in (None, -1):
            score = -1.1
        else:
            score = .50 * agreement + (.65 if kind == 'confirm' else 0.0)
        scores[action] = score
    return scores


def _seer_scores(observation, stage):
    seat = observation.player
    inspected = {int(target): wolf for target, wolf in (observation.view.get('investigations') or {}).items()}
    commands = observation.legal_commands
    fresh = any(kind == 'investigate' and target != seat and target not in inspected
                for _, kind, target in commands)
    verified = {target for _, kind, target in commands if kind == 'vote' and inspected.get(target) is True}
    scores = {}
    for action, kind, target in commands:
        if stage == 'seer_pick':
            if kind == 'skip':
                score = -1.3 if fresh else 0.0
            else:
                score = -2.4 if target == seat else (-2.1 if target in inspected else 0.0)
        elif target in verified:
            score = 2.6
        elif target == seat or inspected.get(target) is False:
            score = -1.1
        else:
            score = -.7 if target == -1 and verified else 0.0
        scores[action] = score
    return scores
