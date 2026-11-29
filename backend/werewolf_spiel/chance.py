"""A replayable discrete RNG used only by the OpenSpiel adapter.

It turns ORIGINAL game.rng.choice/getrandbits into chance nodes without
changing the game's skills, vote resolution, or win logic. The adapter
transactionally retries an action on a clone after each sampled outcome.
"""
from __future__ import annotations
class NeedChance(Exception):
    def __init__(self, count: int, kind: str):
        super().__init__(count, kind)
        self.count = int(count)
        self.kind = kind

    def __str__(self):
        return f"chance required: {self.kind}({self.count})"


class ChanceTape:
    def __init__(self, outcomes=()):
        self.outcomes = tuple(int(x) for x in outcomes)
        self.index = 0

    def _next(self, count: int, kind: str) -> int:
        if count <= 0:
            raise ValueError("empty stochastic outcome set")
        if self.index >= len(self.outcomes):
            raise NeedChance(count, kind)
        result = self.outcomes[self.index]
        self.index += 1
        if result < 0 or result >= count:
            raise ValueError(f"invalid chance choice {result}/{count}")
        return result

    def choice(self, sequence):
        # Python's random.choice is uniform over positions, not unique values.
        return sequence[self._next(len(sequence), "choice")]

    def getrandbits(self, k):
        k = int(k)
        if not 1 <= k <= 4:
            raise NotImplementedError(f"cannot finitely enumerate getrandbits({k})")
        return self._next(1 << k, f"getrandbits:{k}")

    def randrange(self, start, stop=None, step=1):
        candidates = list(range(0 if stop is None else start,
                                start if stop is None else stop, step))
        return self.choice(candidates)

    def randint(self, a, b):
        return self.randrange(a, b + 1)

    def random(self):
        raise NotImplementedError(
            "Continuous random.random() is not an explicit finite chance node. "
            "Add a discrete outcome spec to the adapter before enabling this rule."
        )

    def shuffle(self, _):
        raise NotImplementedError(
            "Unexpected shuffle after setup: expose it as chance assignments."
        )
