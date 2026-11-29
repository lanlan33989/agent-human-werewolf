"""Versioned language feature cache. LLM inference belongs outside search nodes."""
from __future__ import annotations
import math
from .language import hash_embedding


class LanguageFeatureStore:
    """Store already computed language encodings; deepcopy-safe and model-agnostic."""
    def __init__(self, dim: int = 16, version: str = "lexical-v1"):
        self.dim = dim
        self.version = version
        self.records: dict[str, dict] = {}

    def add(self, speaker: int, text: str, source_id: str, encoded: dict | None = None):
        if source_id in self.records:
            raise ValueError("duplicate speech ID: " + source_id)
        if encoded is not None and encoded.get("raw_text") != text:
            raise ValueError("encoded/raw-text mismatch")
        source_embedding = ((encoded or {}).get("embedding") or hash_embedding(text, self.dim))
        if not source_embedding:
            raise ValueError("empty encoding")
        v = [0.] * self.dim
        for i, x in enumerate(source_embedding):
            v[i % self.dim] += float(x)
        norm = math.sqrt(sum(x*x for x in v)) or 1.
        self.records[source_id] = {"speaker": speaker, "text": text,
                                   "vector": [x/norm for x in v],
                                   "events": list((encoded or {}).get("events", [])),
                                   "version": self.version}

    def tensor(self, n_players: int) -> list[float]:
        out = []
        for speaker in range(n_players):
            values = [r["vector"] for r in self.records.values() if r["speaker"] == speaker]
            if values:
                out.extend([sum(a[j] for a in values)/len(values)
                            for j in range(self.dim)])
            else:
                out.extend([0.] * self.dim)
        return out
