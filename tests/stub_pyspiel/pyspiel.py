"""TEST DOUBLE ONLY. Simulates a tiny subset of pyspiel registration and State."""
class PlayerId:
    CHANCE = -1
    TERMINAL = -4

class GameType:
    class Dynamics:
        SEQUENTIAL = 1
    class ChanceMode:
        EXPLICIT_STOCHASTIC = 1
    class Information:
        IMPERFECT_INFORMATION = 1
    class Utility:
        GENERAL_SUM = 1
    class RewardModel:
        TERMINAL = 1
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

class GameInfo:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

class Game:
    def __init__(self, game_type, game_info, params=None):
        self.game_type = game_type
        self.game_info = game_info
        self.params = params
    def get_type(self): return self.game_type

class State:
    def __init__(self, game): self._game = game
    def get_game(self): return self._game
    def is_chance_node(self): return self.current_player() == PlayerId.CHANCE
    def apply_action(self, action): return self._apply_action(action)
    def legal_actions(self, player=None):
        if player is None: player = self.current_player()
        if player == PlayerId.CHANCE:
            return [x for x, _ in self.chance_outcomes()]
        return self._legal_actions(player)
    def observation_tensor(self, player):
        obs = self._game.make_py_observer()
        obs.set_from(self, player)
        return obs.tensor.tolist()
    def clone(self):
        import copy
        return copy.deepcopy(self)

_registry = {}
def register_game(game_type, cls):
    _registry[game_type.short_name] = cls

def load_game(name): return _registry[name]()
