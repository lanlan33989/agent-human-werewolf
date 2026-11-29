"""FAKE ENGINE FOR CONTRACT TESTS; NOT A COPY OR VALIDATION OF ORIGINAL RULES.

Models only the original engine method signatures and phase transitions to run
CI without a private-repository checkout. NEVER import for production.
"""
from __future__ import annotations
from enum import Enum
from dataclasses import dataclass, field
import random

class Role(str,Enum):
    WOLF='wolf'; VILLAGER='villager'; WITCH='witch'; SEER='seer'
    HUNTER='hunter'; GUARD='guard'; IDIOT='idiot'
    @property
    def is_wolf(self):return self is Role.WOLF
    @property
    def is_god(self):return self not in (Role.WOLF,Role.VILLAGER)

class Phase(str,Enum):
    SETUP='setup'; NIGHT='night'; DAWN='dawn'; DISCUSS='discuss'; VOTE='vote'
    EXILE='exile'; SHOOT='shoot'; LASTWORD='lastword'; ENDED='ended'

@dataclass
class Board:
    key:str; label:str; roles:list; lives:int=1

@dataclass
class Rules:
    tie_vote_rule:str='no_exile'
    speech_mode:str='rotation'
    guard_can_self_guard:bool=True
    guard_can_repeat:bool=False
    hunter_can_shoot_on_witch_poison:bool=False

@dataclass
class PrivateInfo:
    team_mates:list=field(default_factory=list)
    potions:dict=field(default_factory=lambda:{'heal':True,'poison':True})
    investigations:dict=field(default_factory=dict)
    guard_last:int|None=None
    flipped:bool=False

@dataclass
class Player:
    seat:int; role:Role; kind:str='ai'; alive:bool=True; lives:int=1
    @property
    def display(self):return f'{self.seat+1} 号'


def make_board(humans,ais):
    n=humans+ais
    if n not in (4,6,9,12,15):raise ValueError('unsupported toy board')
    w=max(1,int(n*.34))
    gods=[Role.WITCH,Role.SEER,Role.HUNTER,Role.GUARD,Role.IDIOT][:w]
    roles=[Role.WOLF]*w+gods+[Role.VILLAGER]*(n-w-len(gods))
    return Board(f'toy{n}',f'toy {n}',roles)

class Game:
    def __init__(self,board,kinds,seed=0,rules=None):
        self.board=board;self.rules=rules or Rules();self.rng=random.Random(seed)
        roles=list(board.roles);self.rng.shuffle(roles)
        self.players=[Player(i,r,kinds[i]) for i,r in enumerate(roles)]
        self.private={p.seat:PrivateInfo() for p in self.players}
        wolves=[p.seat for p in self.players if p.role.is_wolf]
        for s in wolves:self.private[s].team_mates=[x for x in wolves if x!=s]
        self.phase=Phase.SETUP;self.round=0;self.winner=None
        self.night={};self.votes={};self.vote_history=[];self.speeches=[];self.public_log=[]
        self.runoff_stage=0;self.runoff_candidates=[];self.runoff_first_votes={}
        self.speaking_order=[];self.vote_order=[];self.speak_cursor=0
        self.deaths=[];self.lastword_order=[];self.lastword_cursor=0
        self.lastword_back='discuss';self.shooter=None;self.shoot_from=None
    @property
    def alive(self):return [p for p in self.players if p.alive]
    def player(self,s):return self.players[s]
    def _open_night(self):
        self.phase=Phase.NIGHT
        self.night={'stage':None,'guard':None,'guard_settled':False,
                    'wolf_points':{},'wolf_confirm':[],'kill':None,
                    'kill_settled':False,'heal':None,'heal_settled':False,
                    'poison':None,'poison_settled':False,'investigate':None,
                    'seer_confirmed':False,'seer_settled':False,'witch_done':False}
    def start(self):self.round=1;self._open_night()
    def _alive(self,s):return 0<=s<len(self.players) and self.player(s).alive
    def _check(self,role,s):
        if self.player(s).role is not role:raise PermissionError()
    def night_guard(self,seat,t):
        self._check(Role.GUARD,seat)
        if t>=0:
            if not self._alive(t):raise ValueError()
            if not self.rules.guard_can_self_guard and t==seat:raise ValueError()
            if not self.rules.guard_can_repeat and t==self.private[seat].guard_last:raise ValueError()
            self.private[seat].guard_last=t
        self.night['guard']=None if t<0 else t
    def settle_guard_window(self):self.night['guard_settled']=True
    def night_kill(self,seat,t):
        self._check(Role.WOLF,seat)
        if t>=0 and not self._alive(t):raise ValueError()
        self.night['wolf_points'][seat]=t
    def night_confirm(self,seat):
        self._check(Role.WOLF,seat)
        if seat not in self.night['wolf_points']:raise ValueError()
        self.night['wolf_confirm'].append(seat)
    def settle_wolf_window(self):
        pts=[t for t in self.night['wolf_points'].values() if t>=0]
        self.night['kill']=self.rng.choice(pts) if pts else -1
        self.night['kill_settled']=True
    def knife_target(self):
        t=self.night['kill']
        return t if t is not None and t>=0 else None
    def night_heal(self,seat,t):
        self._check(Role.WITCH,seat)
        if self.knife_target()!=t or not self.private[seat].potions['heal']:raise ValueError()
        self.night['heal']=t
    def night_poison(self,seat,t):
        self._check(Role.WITCH,seat)
        if not self._alive(t) or not self.private[seat].potions['poison'] or self.night['heal'] is not None:raise ValueError()
        self.night['poison']=t
    def night_decline(self,seat):self._check(Role.WITCH,seat)
    def settle_witch_heal(self):
        if self.night['heal'] is not None:
            for p in self.players:
                if p.role is Role.WITCH:self.private[p.seat].potions['heal']=False
        self.night['heal_settled']=True
    def settle_witch_poison(self):
        if self.night['poison'] is not None:
            for p in self.players:
                if p.role is Role.WITCH:self.private[p.seat].potions['poison']=False
        self.night['poison_settled']=True;self.night['witch_done']=True
    def night_investigate(self,seat,t):
        self._check(Role.SEER,seat)
        if not self._alive(t):raise ValueError()
        self.night['investigate']=t
        self.private[seat].investigations[t]=self.player(t).role.is_wolf
    def night_skip_investigate(self,seat):self._check(Role.SEER,seat);self.night['investigate']=-1
    def night_seer_confirm(self,seat):
        self._check(Role.SEER,seat)
        if self.night['investigate'] in (None,-1):raise ValueError()
        self.night['seer_confirmed']=True
    def settle_seer_window(self):self.night['seer_settled']=True
    def check_winner(self):
        w=sum(p.role.is_wolf for p in self.alive)
        g=sum(not p.role.is_wolf for p in self.alive)
        if w==0:return 'good'
        if w>=g:return 'wolf'
        if len(self.players)>=9:
            if not any(p.role.is_god for p in self.alive):return 'wolf'
            if not any(p.role is Role.VILLAGER for p in self.alive):return 'wolf'
        return None
    def _damage(self,seat,cause):
        if not self._alive(seat):return
        self.player(seat).alive=False
        self.deaths.append({'seat':seat,'cause':cause,'round':self.round,'lastword':cause=='vote' or self.round==1,'lw_done':False})
        self.public_log.append(f'{seat+1}号出局')
        if self.player(seat).role is Role.HUNTER and cause!='poison' and self.shooter is None:
            self.shooter=seat
    def resolve_night(self):
        t=self.knife_target()
        if t is not None and t!=self.night['heal'] and t!=self.night['guard']:self._damage(t,'kill')
        if self.night['poison'] is not None:self._damage(self.night['poison'],'poison')
        self.winner=self.check_winner()
        self.phase=Phase.SHOOT if self.shooter is not None else Phase.ENDED if self.winner else Phase.DAWN
    def night_shoot(self,seat,t):
        if seat!=self.shooter:raise ValueError()
        self.shooter=None
        if t>=0:self._damage(t,'shoot')
        self.winner=self.check_winner()
        self.phase=Phase.ENDED if self.winner else (self.shoot_from or Phase.DAWN)
    def pending_lastwords(self):
        return [d['seat'] for d in self.deaths if d['lastword'] and not d['lw_done']]
    def open_lastwords(self,seats,back='discuss'):
        self.phase=Phase.LASTWORD
        self.lastword_order=list(seats);self.lastword_cursor=0;self.lastword_back=back
        for d in self.deaths:
            if d['seat'] in seats:d['lw_done']=True
    def current_lastword(self):
        if self.phase is not Phase.LASTWORD or self.lastword_cursor>=len(self.lastword_order):return None
        return self.lastword_order[self.lastword_cursor]
    def end_lastword(self):self.lastword_cursor+=1
    def end_lastwords(self):
        self.phase=Phase.DAWN if self.lastword_back=='discuss' else Phase.EXILE
        self.lastword_order=[];self.lastword_cursor=0
    def open_discuss(self):
        self.phase=Phase.DISCUSS
        start=self.rng.randrange(len(self.players))
        self.speaking_order=[p.seat for p in self.players if p.alive]
        if self.speaking_order:
            k=start%len(self.speaking_order)
            self.speaking_order=self.speaking_order[k:]+self.speaking_order[:k]
        self.speak_cursor=0
    def current_speaker(self):
        if self.phase is not Phase.DISCUSS or self.speak_cursor>=len(self.speaking_order):return None
        return self.speaking_order[self.speak_cursor]
    def log_speech(self,seat,text):self.speeches.append({'seat':seat,'round':self.round,'text':text})
    def end_speech(self):self.speak_cursor+=1
    def open_vote(self):
        self.phase=Phase.VOTE;self.votes={}
        if self.runoff_stage==1:
            self.runoff_stage=2
            self.vote_order=[s for s in self.vote_order if s not in self.runoff_candidates and self.can_vote(s)]
        else:self.vote_order=[s for s in self.speaking_order if self.can_vote(s)]
    def can_vote(self,seat):
        return self._alive(seat) and not (self.runoff_stage==2 and seat in self.runoff_candidates)
    def cast_vote(self,seat,t):
        if not self.can_vote(seat):raise ValueError()
        if t>=0 and not self._alive(t):raise ValueError()
        if self.runoff_stage==2 and t>=0 and t not in self.runoff_candidates:raise ValueError()
        self.votes[seat]=t
    def resolve_vote(self):
        counts={}
        for t in self.votes.values():
            if t>=0:counts[t]=counts.get(t,0)+1
        leaders=[]
        if counts:
            maxv=max(counts.values());leaders=[t for t,v in counts.items() if v==maxv]
        if len(leaders)>1 and self.runoff_stage==0:
            self.runoff_stage=1
            self.runoff_candidates=sorted(leaders)
            self.runoff_first_votes=dict(self.votes)
            self.phase=Phase.DISCUSS
            self.speaking_order=[s for s in self.vote_order if s in leaders]
            self.speak_cursor=0
            return
        self.vote_history.append(dict(self.votes))
        if len(leaders)==1:self._damage(leaders[0],'vote')
        self.winner=self.check_winner()
        self.shoot_from=Phase.EXILE
        self.phase=Phase.SHOOT if self.shooter is not None else Phase.ENDED if self.winner else Phase.EXILE
    def next_night(self):
        self.round+=1;self.runoff_stage=0;self.runoff_candidates=[];self._open_night()
    def get_view_for(self,seat):
        p=self.player(seat)
        v={'seat':seat,'role':p.role.value,'round':self.round,'phase':self.phase.value,
           'players':[{'seat':q.seat,'alive':q.alive,'kind':q.kind} for q in self.players],
           'my_votes':[{'target':r.get(seat)} for r in self.vote_history],
           'vote_patterns':[{'votes':r} for r in self.vote_history],
           'public_log':list(self.public_log),'runoff':{'stage':self.runoff_stage,'candidates':list(self.runoff_candidates)} if self.runoff_stage else None}
        if p.role is Role.WOLF:
            v['team_mates']=list(self.private[seat].team_mates)
            v['wolf_points']={s:self.night['wolf_points'].get(s) for s in [seat]+v['team_mates']}
        if p.role is Role.SEER:v['investigations']=dict(self.private[seat].investigations)
        if p.role is Role.WITCH:
            v['potions']=dict(self.private[seat].potions)
            if self.phase is Phase.NIGHT:v['night_victim']=self.knife_target()
        return v
