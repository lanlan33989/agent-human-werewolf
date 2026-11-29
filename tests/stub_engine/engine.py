"""TEST DOUBLE ONLY: approximate Game interfaces, NOT official game rules."""
import random
from enum import Enum
from dataclasses import dataclass

class Role(str, Enum):
    WOLF = "wolf"
    VILLAGER = "villager"
    @property
    def is_wolf(self): return self == Role.WOLF

@dataclass
class Board:
    key: str
    label: str
    roles: list
    lives: int = 1

@dataclass
class Rules:
    tie_vote_rule: str = "no_exile"
    speech_mode: str = "rotation"

@dataclass
class P:
    seat: int
    role: Role
    alive: bool = True

class Game:
    def __init__(self, board, kinds, seed=0, rules=None):
        roles = list(board.roles)
        random.Random(seed).shuffle(roles)
        self.players = [P(i, r) for i, r in enumerate(roles)]
        self.round = 0
        self.phase = EnumPhase.SETUP
        self.winner = None
        self.votes = {}
        self.vote_history = []
        self.speeches = []
        self.public_log = []
        self.runoff_stage = 0
        self.runoff_candidates = []
        self.speaking_order = []
        self.vote_order = []
        self.speak_cursor = 0

    @property
    def alive(self): return [p for p in self.players if p.alive]
    def player(self, seat): return self.players[seat]
    def start(self): self.round = 1; self.phase = EnumPhase.NIGHT
    def wolf_agree_kill(self, target): self.night_kill = target
    def check_winner(self):
        wolves = sum(x.role.is_wolf for x in self.alive)
        good = sum(not x.role.is_wolf for x in self.alive)
        if wolves == 0: return 'good'
        if wolves >= good: return 'wolf'
        return None
    def resolve_night(self):
        if self.night_kill >= 0:
            self.player(self.night_kill).alive = False
            self.public_log.append(f'{self.night_kill + 1}号出局')
        self.winner = self.check_winner()
        self.phase = EnumPhase.ENDED if self.winner else EnumPhase.DAWN
    def open_discuss(self, start_seat=None):
        self.phase = EnumPhase.DISCUSS
        alive = sorted(p.seat for p in self.alive)
        n = next((i for i, s in enumerate(alive) if s >= start_seat), 0)
        self.speaking_order = alive[n:] + alive[:n]
        self.speak_cursor = 0
    def current_speaker(self):
        if self.phase is not EnumPhase.DISCUSS: return None
        return self.speaking_order[self.speak_cursor] if self.speak_cursor < len(self.speaking_order) else None
    def log_speech(self, seat, text):
        self.speeches.append({'round': self.round, 'seat': seat, 'text': text})
    def end_speech(self):
        self.speak_cursor += 1
        return self.current_speaker()
    def open_vote(self):
        self.phase = EnumPhase.VOTE
        self.votes = {}
        if self.runoff_stage == 1:
            self.runoff_stage = 2
            self.vote_order = [s for s in self.vote_order if s not in self.runoff_candidates]
        else:
            self.vote_order = self.speaking_order[:]
    def can_vote(self, seat):
        return self.player(seat).alive and not (self.runoff_stage == 2 and seat in self.runoff_candidates)
    def cast_vote(self, voter, target):
        if not self.can_vote(voter): raise ValueError('voter illegal')
        if target != -1 and (not self.player(target).alive or
                             (self.runoff_stage == 2 and target not in self.runoff_candidates)):
            raise ValueError('target illegal')
        self.votes[voter] = target
    def resolve_vote(self):
        tally = {}
        for t in self.votes.values():
            if t >= 0: tally[t] = tally.get(t, 0) + 1
        leaders = []
        if tally:
            best = max(tally.values())
            leaders = [s for s, cnt in tally.items() if cnt == best]
        if len(leaders) > 1 and self.runoff_stage == 0:
            self.runoff_stage = 1
            self.runoff_candidates = sorted(leaders)
            self.phase = EnumPhase.DISCUSS
            self.speaking_order = sorted(leaders)
            self.speak_cursor = 0
            return None
        self.vote_history.append(dict(self.votes))
        exiled = leaders[0] if len(leaders) == 1 else None
        if exiled is not None:
            self.player(exiled).alive = False
        self.winner = self.check_winner()
        self.phase = EnumPhase.ENDED if self.winner else EnumPhase.EXILE
        return exiled
    def next_night(self):
        self.round += 1
        self.phase = EnumPhase.NIGHT
        self.runoff_stage = 0
        self.runoff_candidates = []
    def get_view_for(self, seat):
        p = self.player(seat)
        return {'seat':seat,'role':p.role.value, 'round':self.round,
                'phase':self.phase.value,
                'players':[{'seat':q.seat,'alive':q.alive} for q in self.players],
                'vote_patterns':[{'round':i+1,'votes':v} for i,v in enumerate(self.vote_history)],
                'my_votes':[{'round':i+1,'target':v.get(seat)}
                            for i,v in enumerate(self.vote_history)],
                'public_log':list(self.public_log)}

class EnumPhase(str, Enum):
    SETUP='setup'
    NIGHT='night'
    DAWN='dawn'
    DISCUSS='discuss'
    VOTE='vote'
    EXILE='exile'
    ENDED='ended'
