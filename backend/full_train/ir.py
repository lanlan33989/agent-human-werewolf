"""GameIR contract over the original rules, compatible with existing IRState."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib, json
from .env import HEADLESS_PROTOCOL, FullWerewolfEnv


@dataclass(frozen=True)
class FullGameSpec:
    name: str
    ruleset: str
    players: int
    num_actions: int
    obs_size: int
    action_names: tuple[str, ...]
    schema_sha256: str
    ruleset_sha256: str


class FullIRState:
    def __init__(self, env: FullWerewolfEnv, spec: FullGameSpec):
        self._game=env
        self.spec=spec

    def clone(self): return FullIRState(self._game.clone(),self.spec)
    def current_player(self): return self._game.current_actor()
    def is_terminal(self): return self._game.is_terminal()
    def legal_actions(self,player): return self._game.legal_actions(player)
    def apply_action(self,action_id): return self._game.step(action_id)
    def observation(self,player): return self._game.observation(player)
    def information_state(self,player): return self._game.information_state(player)
    def returns(self): return self._game.returns()
    def current_task(self): return self._game.current_task()
    def visible_view(self,player): return self._game.visible_view(player)
    @property
    def codec(self): return self._game.codec


class FullGameIR:
    """Builds an IRState of the FULL source game, not a reimplementation."""
    def __init__(self,players=6,max_rounds=14,**env_kwargs):
        self.players=players
        self.max_rounds=max_rounds
        self.env_kwargs=env_kwargs
        sample=FullWerewolfEnv(players=players,max_rounds=max_rounds,seed=0,**env_kwargs)
        self.spec=FullGameSpec(
            name='werewolf_original', ruleset='original_engine_game',
            players=sample.players, num_actions=sample.num_actions,
            obs_size=sample.observation_size,
            action_names=tuple(f'{x.kind}:{x.target}' for x in sample.codec.id_to_command),
            schema_sha256=hashlib.sha256(json.dumps(
                {'actions':[(x.kind,x.target) for x in sample.codec.id_to_command],
                 'roles':sample.role_names}
            ).encode()).hexdigest(),
            ruleset_sha256=hashlib.sha256(json.dumps({
                'headless_protocol':HEADLESS_PROTOCOL,
                'board_roles':sorted(p.value for p in sample.board.roles),
                'rules':vars(sample.g.rules),
                'night_stages':sample._night_seq,
                'max_rounds':max_rounds,
            },sort_keys=True,default=str).encode()).hexdigest())

    def new_state(self,seed=0):
        env=FullWerewolfEnv(players=self.players,max_rounds=self.max_rounds,
                            seed=seed,**self.env_kwargs)
        if (env.num_actions,env.observation_size)!=(self.spec.num_actions,self.spec.obs_size):
            raise RuntimeError('GameIR shape drift after compilation')
        return FullIRState(env,self.spec)
