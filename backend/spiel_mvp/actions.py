"""One fixed action vocabulary for the prototype; target seats are zero-based."""
from .protocol import SpeechPlan


class ActionCodec:
    def __init__(self, n_players: int = 4):
        self.n = n_players
        self.SPEAK_PASS = 0
        self.ACCUSE_BASE = 1
        self.DEFEND_BASE = 1 + self.n
        self.VOTE_BASE = 1 + 2 * self.n
        self.ABSTAIN = 1 + 3 * self.n
        self.KILL_BASE = 2 + 3 * self.n
        self.KILL_PASS = 2 + 4 * self.n
        self.size = 3 + 4 * self.n

    def speech(self, code: int) -> SpeechPlan:
        if code == self.SPEAK_PASS:
            return SpeechPlan("pass")
        if self.ACCUSE_BASE <= code < self.DEFEND_BASE:
            return SpeechPlan("accuse", code - self.ACCUSE_BASE)
        if self.DEFEND_BASE <= code < self.VOTE_BASE:
            return SpeechPlan("defend", code - self.DEFEND_BASE)
        raise ValueError("Not a speech action")

    def vote_target(self, code: int) -> int:
        if code == self.ABSTAIN:
            return -1
        if self.VOTE_BASE <= code < self.ABSTAIN:
            return code - self.VOTE_BASE
        raise ValueError("Not a vote action")

    def kill_target(self, code: int) -> int:
        if code == self.KILL_PASS:
            return -1
        if self.KILL_BASE <= code < self.KILL_PASS:
            return code - self.KILL_BASE
        raise ValueError("Not a kill action")

    def describe(self, code: int) -> str:
        if code == self.SPEAK_PASS:
            return "speak:pass"
        if code < self.VOTE_BASE:
            p = self.speech(code)
            return f"speak:{p.intent}:{p.target}"
        if code <= self.ABSTAIN:
            return f"vote:{self.vote_target(code)}"
        return f"kill:{self.kill_target(code)}"
