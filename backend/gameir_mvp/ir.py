"""A minimal, RULE-FREE IR validator/dispatcher for a pre-existing Game bridge.

IMPORTANT: this is a contract compiler, not Python source-to-source compilation.
The actual legal actions, transitions, and observations are delegated to the
underlying original Game bridge. See the .md design document for production work.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Callable, Any
import copy


@dataclass(frozen=True)
class GameSpec:
    name: str
    ruleset: str
    players: int
    num_actions: int
    obs_size: int
    max_rounds: int
    phases: tuple[str, ...]
    action_kinds: tuple[str, ...]


class IRState:
    """Minimal normalized state API; Game is still sole rules authority."""
    def __init__(self, game: Any, spec: GameSpec):
        self._game = game
        self.spec = spec

    def clone(self) -> "IRState":
        return IRState(self._game.clone(), self.spec)

    def current_player(self) -> int | None:
        return self._game.current_actor()

    def is_terminal(self) -> bool:
        return self._game.is_terminal()

    def legal_actions(self, player: int) -> list[int]:
        out = list(self._game.legal_actions(player))
        if any(not isinstance(x, int) or x < 0 or x >= self.spec.num_actions for x in out):
            raise AssertionError("game generated out-of-vocabulary action")
        if len(set(out)) != len(out):
            raise AssertionError("duplicated action IDs")
        return out

    def apply_action(self, action_id: int) -> None:
        actor = self.current_player()
        if actor is None or action_id not in self.legal_actions(actor):
            raise ValueError("illegal action")
        self._game.apply(actor, action_id)

    def observation(self, player: int) -> list[float]:
        out = list(self._game.observation(player))
        if len(out) != self.spec.obs_size:
            raise AssertionError("observation dimension mismatch")
        return out

    def information_state(self, player: int) -> str:
        return self._game.information_state(player)

    def returns(self) -> list[float]:
        out = list(self._game.returns())
        if len(out) != self.spec.players:
            raise AssertionError("incorrect reward dimension")
        return out


@dataclass(frozen=True)
class GameIR:
    spec: GameSpec
    source_factory: Callable[..., Any]

    def new_state(self, *, wolf_seat: int, seed: int = 0) -> IRState:
        return IRState(
            self.source_factory(wolf_seat=wolf_seat,
                                max_rounds=self.spec.max_rounds,
                                seed=seed),
            self.spec,
        )


def compile_game(spec: GameSpec, source_factory: Callable[..., Any]) -> GameIR:
    """Check adapter contract; DO NOT generate/reimplement domain rules."""
    if spec.players < 2 or spec.num_actions < 2 or spec.obs_size < 1:
        raise ValueError("invalid game shape")
    if not spec.phases or not spec.action_kinds:
        raise ValueError("phase and action declarations required")
    candidate = GameIR(spec, source_factory)
    smoke = candidate.new_state(wolf_seat=0, seed=0)
    pid = smoke.current_player()
    if pid is None or not smoke.legal_actions(pid):
        raise ValueError("source factory failed to expose first decision")
    smoke.observation(pid)
    clone = smoke.clone()
    if clone.current_player() != pid or clone.legal_actions(pid) != smoke.legal_actions(pid):
        raise ValueError("clone contract violation")
    return candidate
