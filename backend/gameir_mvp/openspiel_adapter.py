"""Optional pyspiel wrapper over the same GameIR runtime used by native RL.

This 4-seat demonstration intentionally only supports the research smoke ruleset.
Production GameIR must expose full chance actions and perfect-recall information.
"""
from __future__ import annotations
import numpy as np
import pyspiel
from spiel_mvp.actions import ActionCodec
from .werewolf import build_ir, SPEC

_IR = build_ir()
_GAME_TYPE = pyspiel.GameType(
    short_name=SPEC.name,
    long_name="Werewolf 4-seat GameIR bridge smoke",
    dynamics=pyspiel.GameType.Dynamics.SEQUENTIAL,
    chance_mode=pyspiel.GameType.ChanceMode.EXPLICIT_STOCHASTIC,
    information=pyspiel.GameType.Information.IMPERFECT_INFORMATION,
    utility=pyspiel.GameType.Utility.GENERAL_SUM,
    reward_model=pyspiel.GameType.RewardModel.TERMINAL,
    max_num_players=SPEC.players, min_num_players=SPEC.players,
    provides_information_state_string=True,
    provides_information_state_tensor=False,
    provides_observation_string=True,
    provides_observation_tensor=True,
)
_GAME_INFO = pyspiel.GameInfo(
    num_distinct_actions=SPEC.num_actions,
    max_chance_outcomes=SPEC.players,
    num_players=SPEC.players,
    min_utility=-1.0, max_utility=1.0,
    utility_sum=None,
    max_game_length=1 + SPEC.max_rounds * (5 * SPEC.players + 8),
)


class IRSpielGame(pyspiel.Game):
    def __init__(self, params=None):
        super().__init__(_GAME_TYPE, _GAME_INFO, params or {})

    def new_initial_state(self):
        return IRSpielState(self)

    def make_py_observer(self, iig_obs_type=None, params=None):
        if params:
            raise ValueError("custom observer params not implemented")
        return IRObserver()


class IRSpielState(pyspiel.State):
    def __init__(self, game):
        super().__init__(game)
        self.ir_state = None

    def current_player(self):
        if self.ir_state is None:
            return pyspiel.PlayerId.CHANCE
        pid = self.ir_state.current_player()
        return pyspiel.PlayerId.TERMINAL if pid is None else pid

    def chance_outcomes(self):
        return [(p, 1 / SPEC.players) for p in range(SPEC.players)] if self.ir_state is None else []

    def _legal_actions(self, player):
        return self.ir_state.legal_actions(player)

    def _apply_action(self, action):
        if self.ir_state is None:
            self.ir_state = _IR.new_state(wolf_seat=int(action), seed=0)
        else:
            self.ir_state.apply_action(int(action))

    def _action_to_string(self, player, action):
        if player == pyspiel.PlayerId.CHANCE:
            return f"deal_wolf:{action}"
        return ActionCodec(SPEC.players).describe(action)

    def is_terminal(self):
        return self.ir_state is not None and self.ir_state.is_terminal()

    def returns(self):
        return [0.] * SPEC.players if self.ir_state is None else self.ir_state.returns()

    def __str__(self):
        return "chance:deal" if self.ir_state is None else self.ir_state.information_state(0)


class IRObserver:
    def __init__(self):
        self.tensor = np.zeros(SPEC.obs_size, dtype=np.float32)
        self.dict = {"features": self.tensor}
        self._text = ""

    def set_from(self, state, player):
        self.tensor.fill(0)
        if state.ir_state is not None:
            self.tensor[:] = state.ir_state.observation(player)
            self._text = state.ir_state.information_state(player)
        else:
            self._text = "chance:initial"

    def string_from(self, state, player):
        return self._text


pyspiel.register_game(_GAME_TYPE, IRSpielGame)
