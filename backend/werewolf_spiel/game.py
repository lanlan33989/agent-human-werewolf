"""Multi-player original-engine Werewolf implemented as a Python OpenSpiel game.

This is an ADAPTER, not a rewritten game. The underlying engine.Game owns all
role effects, voting, deaths, and utility. The existing full_train env owns
headless phase scheduling. This layer owns pyspiel chance, state, observation.

Imports: require `pip install open-spiel` and the original repository's
`backend/engine.py`, `backend/night_script.py`, and `backend/full_train/`.
"""
from __future__ import annotations

import copy
import json
from collections import Counter
from dataclasses import dataclass, replace

import numpy as np
import pyspiel

from full_train.actions import ActionCodec
from full_train.env import FullWerewolfEnv
from full_train.observations import obs_size
from .chance import ChanceTape, NeedChance

_GAME_NAME = "python_werewolf_original"
_DEFAULT_PARAMS = {"players": 6, "max_rounds": 14,
                   "max_actions": 1500, "seed": 0}

_GAME_TYPE = pyspiel.GameType(
    short_name=_GAME_NAME,
    long_name="Original-engine multiplayer Werewolf (headless symbolic speech)",
    dynamics=pyspiel.GameType.Dynamics.SEQUENTIAL,
    chance_mode=pyspiel.GameType.ChanceMode.EXPLICIT_STOCHASTIC,
    information=pyspiel.GameType.Information.IMPERFECT_INFORMATION,
    utility=pyspiel.GameType.Utility.GENERAL_SUM,
    reward_model=pyspiel.GameType.RewardModel.TERMINAL,
    max_num_players=15, min_num_players=3,
    provides_information_state_string=True,
    provides_information_state_tensor=False,
    provides_observation_string=True,
    provides_observation_tensor=True,
    parameter_specification=_DEFAULT_PARAMS,
)


@dataclass(frozen=True)
class _Pending:
    player_action: int
    tape: tuple[int, ...] = ()
    need: NeedChance | None = None


class WerewolfSpielGame(pyspiel.Game):
    """Registration entry point; pass `players=6/9/12/15` in game params."""

    def __init__(self, params=None, *, board=None, stage_handlers=None,
                 extra_commands=(), rules=None, speech_decoders=None):
        params = {**_DEFAULT_PARAMS, **(params or {})}
        self.players = int(params["players"])
        self.max_rounds = int(params["max_rounds"])
        self.max_actions = int(params["max_actions"])
        self.seed = int(params["seed"])
        if not 3 <= self.players <= 15:
            raise ValueError("player count must be within the original engine's 3..15")
        if self.max_rounds <= 0 or self.max_actions <= 0:
            raise ValueError("max_rounds and max_actions must be positive")

        from engine import Role, make_board
        self.board = board if board is not None else make_board(0, self.players)
        if len(self.board.roles) != self.players:
            raise ValueError('board role count does not match players')
        self.stage_handlers = dict(stage_handlers or {})
        self.extra_commands = tuple(extra_commands)
        self.rules = rules
        from full_train.speech import decoder_seats
        self.speech_decoders = decoder_seats(speech_decoders, self.players)
        self.role_vocabulary = tuple(sorted(r.value for r in Role))
        self.role_to_action = {r: i for i, r in enumerate(self.role_vocabulary)}
        self.codec = ActionCodec(self.players, extra=self.extra_commands,
                                 claim_roles=tuple(role.value for role in Role))
        self.observation_size = obs_size(self.players, tuple(role.value for role in Role))
        # Each player action may be followed by a few explicit chance events.
        # This conservative bound covers the supported finite headless rules.
        max_length = 5 * self.max_actions + 20 * self.max_rounds + self.players + 50
        info = pyspiel.GameInfo(
            num_distinct_actions=self.codec.size,
            # Role-deal action IDs use the entire role vocabulary, even when
            # a small board contains only a subset of roles.
            max_chance_outcomes=max(self.players, len(self.role_vocabulary)),
            num_players=self.players,
            min_utility=-1.0, max_utility=1.0,
            utility_sum=None,
            max_game_length=max_length,
        )
        super().__init__(_GAME_TYPE, info, params)

    def new_initial_state(self):
        return WerewolfSpielState(self)

    def make_py_observer(self, iig_obs_type=None, params=None):
        if params:
            raise ValueError(f"unsupported observer parameters: {params}")
        return WerewolfObserver(self.observation_size,
                                bool(getattr(iig_obs_type, "perfect_recall", False)))


class WerewolfSpielState(pyspiel.State):
    def __init__(self, game: WerewolfSpielGame):
        super().__init__(game)
        self._assigned_roles: list[str] = []
        self._remaining = Counter(r.value for r in game.board.roles)
        self._env: FullWerewolfEnv | None = None
        self._pending: _Pending | None = None
        self._visible_history: list[list[str]] = [[] for _ in range(game.players)]
        self._own_actions: list[list[str]] = [[] for _ in range(game.players)]

    def current_player(self):
        if self._env is None or self._pending is not None:
            return pyspiel.PlayerId.CHANCE
        if self._env.is_terminal():
            return pyspiel.PlayerId.TERMINAL
        return self._env.current_actor()

    def chance_outcomes(self):
        if self._env is None:
            total = sum(self._remaining.values())
            if total <= 0:
                raise RuntimeError("no remaining roles")
            return [(self.get_game().role_to_action[r], float(c) / total)
                    for r, c in sorted(self._remaining.items()) if c]
        if self._pending is None or self._pending.need is None:
            raise RuntimeError("not at a stochastic decision")
        count = self._pending.need.count
        if count > self.get_game().players:
            raise RuntimeError(f"too many chance outcomes: {count}")
        return [(i, 1.0 / count) for i in range(count)]

    def _legal_actions(self, player):
        return sorted(self._env.legal_actions(player))

    def _apply_action(self, action):
        action = int(action)
        if self._env is None:
            if not 0 <= action < len(self.get_game().role_vocabulary):
                raise ValueError(f"illegal role deal action: {action}")
            role = self.get_game().role_vocabulary[action]
            if self._remaining[role] <= 0:
                raise ValueError(f"illegal role assignment: {role}")
            if len(self._assigned_roles) + 1 == self.get_game().players:
                game = self.get_game()
                self._env = FullWerewolfEnv(
                    players=game.players,
                    seed=game.seed,
                    max_rounds=game.max_rounds,
                    max_actions=game.max_actions,
                    board=game.board,
                    rules=game.rules,
                    extra_commands=game.extra_commands,
                    stage_handlers=game.stage_handlers,
                    assigned_roles=(*self._assigned_roles, role),
                    speech_decoders=game.speech_decoders,
                )
                # Every later random engine outcome MUST become a chance action.
                self._env.g.rng = ChanceTape()
                self._record_observations()
            self._remaining[role] -= 1
            self._assigned_roles.append(role)
            return

        if self._pending is not None:
            if action < 0 or action >= self._pending.need.count:
                raise ValueError("illegal random outcome")
            self._retry_pending(replace(self._pending, tape=(*self._pending.tape, action)))
            return

        who = self._env.current_actor()
        if action not in self._env.legal_actions(who):
            raise ValueError(f"illegal action {action} for player {who}")
        self._retry_pending(_Pending(player_action=action))

    def _retry_pending(self, pending):
        """Transactional retry keeps partial mutations from leaking on chance."""
        candidate = copy.deepcopy(self._env)
        candidate.g.rng = ChanceTape(pending.tape)
        try:
            candidate.step(pending.player_action)
        except NeedChance as ex:
            self._pending = replace(pending, need=ex)
            return
        if candidate.g.rng.index != len(pending.tape):
            raise RuntimeError("stale chance tape; game became nondeterministic")
        task = self._env.current_task()
        cmd = self.get_game().codec.decode(pending.player_action)
        self._own_actions[task.actor].append(
            json.dumps({"round": self._env.g.round,
                        "task": task.kind, "cmd": cmd.kind,
                        "target": cmd.target}, ensure_ascii=False, sort_keys=True))
        candidate.g.rng = ChanceTape()
        self._env = candidate
        self._pending = None
        self._record_observations()

    def _record_observations(self):
        if self._env is None:
            return
        for player in range(self.get_game().players):
            s = self.observation_string(player)
            seq = self._visible_history[player]
            if not seq or seq[-1] != s:
                seq.append(s)

    def _action_to_string(self, player, action):
        if player == pyspiel.PlayerId.CHANCE:
            if self._env is None:
                return "deal:" + self.get_game().role_vocabulary[int(action)]
            return f"random-position:{action}"
        cmd = self.get_game().codec.decode(int(action))
        return f"{cmd.kind}({cmd.target})"

    def is_terminal(self):
        return self._env is not None and self._pending is None and self._env.is_terminal()

    def returns(self):
        if not self.is_terminal():
            return [0.0] * self.get_game().players
        return [float(v) for v in self._env.returns()]

    def observation_string(self, player):
        if not 0 <= player < self.get_game().players:
            raise ValueError("invalid player")
        if self._env is None:
            return json.dumps({"seat": player, "phase": "deal_pending"}, sort_keys=True)
        # Always use original get_view_for; never export State.history()/true roles.
        return json.dumps(self._env.visible_view(player), sort_keys=True,
                          ensure_ascii=False, default=str)

    def information_state_string(self, player=None):
        if player is None:
            player = self.current_player()
        if not 0 <= player < self.get_game().players:
            raise ValueError("information-state player must be a seat ID")
        return json.dumps({"seat": player,
                           "visible_sequence": self._visible_history[player],
                           "own_decisions": self._own_actions[player]},
                          ensure_ascii=False, sort_keys=True)

    def clone(self):
        """Rebuild from public *internal* actions, including explicit chance.

        Slow but safe for Python-backed pyspiel.State. OpenSpiel's State.history
        is an internal tree trace; it must never be passed to an Agent.
        """
        result = self.get_game().new_initial_state()
        for action in self.history():
            result.apply_action(int(action))
        return result

    def __str__(self):
        if self._env is None:
            return f"{len(self._assigned_roles)}/{self.get_game().players} roles assigned"
        return (f"round={self._env.g.round};phase={self._env.g.phase.value};"
                f"pending_chance={self._pending is not None}")


class WerewolfObserver:
    """OpenSpiel Python observer for player-visible observations.

    The 1D tensor is a short-form observation, not a perfect-recall tensor.
    State.information_state_string() is a visible-history approximation.
    """
    def __init__(self, length: int, perfect_recall: bool = False):
        self.tensor = np.zeros(length, dtype=np.float32)
        self.dict = {"features": self.tensor}
        self._perfect_recall = perfect_recall

    def set_from(self, state: WerewolfSpielState, player: int):
        self.tensor.fill(0.0)
        if state._env is not None:
            v = state._env.observation(player)
            if v.size != self.tensor.size:
                raise ValueError("observer tensor schema mismatch")
            self.tensor[:] = v

    def string_from(self, state: WerewolfSpielState, player: int):
        if self._perfect_recall:
            return state.information_state_string(player)
        return state.observation_string(player)


def make_game(players=6, max_rounds=14, max_actions=1500, seed=0,
              *, board=None, stage_handlers=None, extra_commands=(), rules=None, speech_decoders=None):
    return WerewolfSpielGame(
        {"players": int(players), "max_rounds": int(max_rounds),
         "max_actions": int(max_actions), "seed": int(seed)},
        board=board, stage_handlers=stage_handlers,
        extra_commands=extra_commands, rules=rules, speech_decoders=speech_decoders)


pyspiel.register_game(_GAME_TYPE, WerewolfSpielGame)
