"""Separate agents from IRState; no network calls in game transitions."""
from __future__ import annotations
from dataclasses import dataclass
import random
import numpy as np
import torch
from torch import nn
from torch.distributions import Categorical
from .actions import ActionCodec,Command


@dataclass
class Decision:
    action: int
    log_prob: float = 0.0
    value: float = 0.0
    policy_trained: bool = False
    teacher_action: int | None = None
    action_bias: tuple[float, ...] | None = None


class RandomAgent:
    def __init__(self,seed=0): self.rng=random.Random(seed)
    def act(self,obs,legal,codec,view): return Decision(self.rng.choice(legal))


class RuleAgent(RandomAgent):
    """Visible-view-only heuristic baseline, not the original LLM agent."""
    def act(self,obs,legal,codec,view):
        by_kind={}
        for aid in legal: by_kind.setdefault(codec.decode(aid).kind,[]).append(aid)
        seat=view['seat']
        role=view.get('role')
        def choose_kind(kind):
            arr=by_kind.get(kind,[])
            return self.rng.choice(arr) if arr else None
        prefer=None
        mates=set(view.get('team_mates',[])) if role=='wolf' else set()
        avoid=mates|{seat} if role=='wolf' else set()
        if 'kill' in by_kind:
            a=[a for a in by_kind['kill'] if codec.decode(a).target not in avoid
               and codec.decode(a).target!=-1]
            prefer=self.rng.choice(a) if a else choose_kind('kill')
        if 'revise' in by_kind:
            prefer=choose_kind('confirm') if self.rng.random()<0.85 else choose_kind('revise')
        if 'heal' in by_kind and self.rng.random()<0.65:prefer=choose_kind('heal')
        if 'poison' in by_kind and self.rng.random()<0.25:
            a=[a for a in by_kind['poison'] if codec.decode(a).target!=seat
               and codec.decode(a).target not in mates]
            prefer=self.rng.choice(a) if a else None
        if 'investigate' in by_kind:
            known={int(k) for k in view.get('investigations',{})}
            a=[x for x in by_kind['investigate'] if codec.decode(x).target not in known]
            prefer=self.rng.choice(a) if a else choose_kind('skip')
        if 'vote' in by_kind:
            verified=[int(k) for k,v in view.get('investigations',{}).items() if v]
            a=[x for x in by_kind['vote'] if codec.decode(x).target in verified]
            if a:prefer=self.rng.choice(a)
            elif role=='wolf':
                a=[x for x in by_kind['vote'] if codec.decode(x).target not in avoid
                   and codec.decode(x).target!=-1]
                prefer=self.rng.choice(a) if a else None
        if 'accuse' in by_kind:
            a=[x for x in by_kind['accuse'] if codec.decode(x).target not in mates]
            if a:prefer=self.rng.choice(a)
        if prefer is None: prefer=self.rng.choice(legal)
        return Decision(prefer)


class ActorCritic(nn.Module):
    def __init__(self,obs_size:int, action_size:int,hidden:int=128):
        super().__init__()
        self.body=nn.Sequential(nn.Linear(obs_size,hidden),nn.Tanh(),
                                nn.Linear(hidden,hidden),nn.Tanh())
        self.pi=nn.Linear(hidden,action_size)
        self.v=nn.Linear(hidden,1)

    def forward(self,obs):
        x=self.body(obs)
        return self.pi(x),self.v(x).squeeze(-1)


class NetworkAgent:
    def __init__(self,model:ActorCritic,seed=0,training=True,greedy=False):
        self.model=model
        self.training=training
        self.greedy=greedy
        self.rng=random.Random(seed)

    @torch.no_grad()
    def act(self,obs,legal,codec,view):
        logits,value=self.model(torch.as_tensor(obs,dtype=torch.float32))
        mask=torch.full_like(logits,float('-inf'))
        mask[legal]=0.
        dist=Categorical(logits=logits+mask)
        action=torch.argmax(logits+mask) if self.greedy else dist.sample()
        return Decision(int(action.item()),float(dist.log_prob(action).item()),
                        float(value.item()),bool(self.training))
