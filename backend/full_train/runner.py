"""Native self-play episodes, per-player rollouts, role-aware arenas."""
from __future__ import annotations
from dataclasses import dataclass,asdict
import random, time
import numpy as np
from .env import FullWerewolfEnv
from .agents import RandomAgent


@dataclass
class Transition:
    seat: int
    role: str
    obs: np.ndarray
    legal: tuple[int,...]
    action: int
    old_logp: float
    old_value: float
    on_policy: bool
    reward: float=0.0


@dataclass
class MatchResult:
    seed: int
    winner: str | None
    truncated: bool
    rounds: int
    decisions: int
    roles: tuple[str,...]
    rewards: tuple[float,...]
    transitions: list[Transition]
    event_types: tuple[str,...]


def play_match(*,players=6,seed=0,agents=None,max_rounds=14,
               max_actions=1500, rules=None, board=None, collect=True):
    env=FullWerewolfEnv(players,seed,max_rounds=max_rounds,max_actions=max_actions,
                        rules=rules,board=board)
    if agents is None: agents=[RandomAgent(seed+100+i) for i in range(env.players)]
    if len(agents)!=env.players:raise ValueError('one agent per player required')
    transitions=[]
    while not env.is_terminal():
        seat=env.current_actor()
        legal=env.legal_actions(seat)
        obs=env.observation(seat)
        view=env.visible_view(seat)
        d=agents[seat].act(obs,legal,env.codec,view)
        if d.action not in legal:
            # A training environment must NEVER silently replace a proposed action.
            raise ValueError(f'Agent seat={seat} issued illegal action={d.action}; legal={legal}')
        if collect:
            transitions.append(Transition(seat,str(view['role']),obs.copy(),tuple(legal),
                                          d.action,d.log_prob,d.value,d.policy_trained))
        env.apply(seat,d.action)
    ret=env.returns()
    for row in transitions:row.reward=ret[row.seat]
    return MatchResult(seed,env.g.winner,env.truncated,env.g.round,env.decision_count,
                       tuple(p.role.value for p in env.g.players),tuple(ret),transitions,
                       tuple(str(ev[0]) for ev in env.events))


def evaluate(*,players=6,seeds=100,agent_factory=None,baseline_factory=None,
             max_rounds=14):
    """Seat-balanced: each evaluation seed is repeated for all controlled seats.

    Deterministic engine role deals are not stratified, report both role groups.
    """
    from collections import defaultdict
    wins=defaultdict(list)
    completed=0
    for seed in range(seeds):
        for controlled in range(players):
            agents=[(agent_factory(i,seed) if i==controlled else
                     baseline_factory(i,seed)) for i in range(players)]
            result=play_match(players=players,seed=seed,agents=agents,
                              max_rounds=max_rounds,collect=False)
            if result.truncated: continue
            completed+=1
            role='wolf' if result.roles[controlled]=='wolf' else 'good'
            wins[role].append(float(result.rewards[controlled]>0))
    return {'completed':completed,'total':players*seeds,
            'by_team':{k:{'matches':len(v),'win_rate':float(np.mean(v)) if v else None}
                       for k,v in wins.items()},
            'overall_win_rate':float(np.mean([x for v in wins.values() for x in v]))
                                if completed else None}
