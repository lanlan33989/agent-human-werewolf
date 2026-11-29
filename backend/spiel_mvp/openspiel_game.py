"""Optional OpenSpiel registration: four-seat symbolic language prototype.

Install open_spiel to use this module. No LLM network calls during search.
"""
import json
import numpy as np
import pyspiel
from .actions import ActionCodec
from .bridge import Werewolf4Bridge

N = 4
MAX_ROUNDS = 5
CODEC = ActionCodec(N)
OBS_SIZE = 6 + 6 * N + 16 * N
_GAME_TYPE = pyspiel.GameType(
    short_name="werewolf_symbolic4_mvp",
    long_name="Werewolf symbolic four-player adapter smoke game",
    dynamics=pyspiel.GameType.Dynamics.SEQUENTIAL,
    chance_mode=pyspiel.GameType.ChanceMode.EXPLICIT_STOCHASTIC,
    information=pyspiel.GameType.Information.IMPERFECT_INFORMATION,
    utility=pyspiel.GameType.Utility.GENERAL_SUM,
    reward_model=pyspiel.GameType.RewardModel.TERMINAL,
    max_num_players=N, min_num_players=N,
    provides_information_state_string=True,
    provides_information_state_tensor=False,
    provides_observation_string=True,
    provides_observation_tensor=True,
)
_GAME_INFO = pyspiel.GameInfo(
    num_distinct_actions=CODEC.size,
    max_chance_outcomes=N,
    num_players=N,
    min_utility=-1.0,
    max_utility=1.0,
    utility_sum=None,
    max_game_length=1 + MAX_ROUNDS * (5 * N + 8),
)


class WerewolfSpielGame(pyspiel.Game):
    def __init__(self, params=None):
        super().__init__(_GAME_TYPE, _GAME_INFO, params or {})

    def new_initial_state(self):
        return WerewolfSpielState(self)

    def make_py_observer(self, iig_obs_type=None, params=None):
        if params:
            raise ValueError("observer parameters are not supported")
        return WerewolfObserver()


class WerewolfSpielState(pyspiel.State):
    def __init__(self, game):
        super().__init__(game)
        self.bridge = None

    def current_player(self):
        if self.bridge is None:
            return pyspiel.PlayerId.CHANCE
        pid = self.bridge.current_actor()
        return pyspiel.PlayerId.TERMINAL if pid is None else pid

    def chance_outcomes(self):
        if self.bridge is not None:
            return []
        return [(seat, 1. / N) for seat in range(N)]

    def _legal_actions(self, player):
        return self.bridge.legal_actions(player)

    def _apply_action(self, action):
        if self.bridge is None:
            self.bridge = Werewolf4Bridge(wolf_seat=int(action),
                                         max_rounds=MAX_ROUNDS, seed=0)
        else:
            player = self.bridge.current_actor()
            self.bridge.apply(player, int(action))

    def _action_to_string(self, player, action):
        if player == pyspiel.PlayerId.CHANCE:
            return f"wolf_deal:{action}"
        return CODEC.describe(int(action))

    def is_terminal(self):
        return self.bridge is not None and self.bridge.is_terminal()

    def returns(self):
        return [0.0] * N if self.bridge is None else self.bridge.returns()

    def __str__(self):
        if self.bridge is None:
            return "chance:deal_wolf"
        return f"round={self.bridge.g.round},phase={self.bridge.g.phase.value}"


class WerewolfObserver:
    def __init__(self):
        self.tensor = np.zeros(OBS_SIZE, dtype=np.float32)
        self.dict = {"features": self.tensor}
        self._text = ""

    def set_from(self, state, player):
        self.tensor.fill(0.)
        if state.bridge is not None:
            self.tensor[:] = state.bridge.observation(player)
            self._text = state.bridge.information_state(player)
        else:
            self._text = "chance:waiting"

    def string_from(self, state, player):
        return self._text


pyspiel.register_game(_GAME_TYPE, WerewolfSpielGame)
