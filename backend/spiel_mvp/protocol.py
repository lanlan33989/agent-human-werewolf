"""Domain-neutral contracts. No dependency on pyspiel, torch, FastAPI, or any LLM SDK."""
from dataclasses import dataclass
from typing import Any, Protocol, Sequence


@dataclass(frozen=True)
class SemanticEvent:
    speaker: int
    kind: str                 # accuse | defend | claim_role | deny | other
    target: int | None
    quote: str                # exact substring of the original text
    source_id: str
    confidence: float = 1.0  # confidence of EXTRACTION, never P(role=wolf)


@dataclass(frozen=True)
class SpeechPlan:
    intent: str               # pass | accuse | defend
    target: int | None = None
    evidence_ids: tuple[str, ...] = ()
    style: str = "neutral"


class GameAdapter(Protocol):
    """Search core does not call LLMs, APIs, timers or web servers."""
    def clone(self) -> "GameAdapter": ...
    def current_actor(self) -> int | None: ...
    def legal_actions(self, player: int) -> Sequence[int]: ...
    def apply(self, player: int, action: int) -> None: ...
    def observation(self, player: int) -> list[float]: ...
    def information_state(self, player: int) -> str: ...
    def is_terminal(self) -> bool: ...
    def returns(self) -> list[float]: ...
