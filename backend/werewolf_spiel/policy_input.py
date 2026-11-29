"""Detached, player-visible input at a real OpenSpiel decision boundary.

No neural network, LLM or full game state is part of this object.
"""
from __future__ import annotations
import copy
import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PlayerObservation:
    player: int
    num_players: int
    view: dict[str, Any]
    public_speeches: tuple[dict[str, Any], ...]
    visible_history: tuple[dict[str, Any], ...]
    own_decisions: tuple[dict[str, Any], ...]
    legal_actions: tuple[int, ...]
    legal_commands: tuple[tuple[int, str, int | None], ...]


def player_observation(state, player: int) -> PlayerObservation:
    """The only bridge from State to an encoder; do not pass State itself.

    V3's headless speech path commits only public discussion/last words.
    Export only raw public utterance fields, not arbitrary speech metadata.
    For future private speech channels add an explicit audience-aware filter.
    """
    if state.is_terminal() or state.is_chance_node() or state.current_player() != player:
        raise ValueError("policy observations require the current decision player")
    game = state.get_game()
    # The original engine's visibility boundary. Copy to prevent mutation of Game.
    view = copy.deepcopy(state._env.visible_view(player))
    info = json.loads(state.information_state_string(player))
    speeches = tuple({"seat": int(s["seat"]), "round": int(s["round"]),
                      "text": str(s["text"])} for s in state._env.g.speeches)
    legal = tuple(int(a) for a in state.legal_actions())
    commands = tuple((a, game.codec.decode(a).kind, game.codec.decode(a).target)
                     for a in legal)
    return PlayerObservation(
        player, game.num_players(), view, speeches,
        tuple(json.loads(s) for s in info["visible_sequence"]),
        tuple(json.loads(s) for s in info["own_decisions"]), legal, commands)
