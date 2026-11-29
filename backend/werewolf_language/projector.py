"""Explicit, versioned vectorization; intentionally no compatibility magic.

One policy/checkpoint must use the SAME feature schema and encoder version.
Replacing a language model or semantic schema requires retraining or a deliberate
feature migration. Never fold/truncate arbitrary embedding dimensions silently.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import numpy as np
from .schema import LanguageEncoding, ACTS, SCHEMA_VERSION


@dataclass(frozen=True)
class FeatureSchema:
    players: int
    embedding_dim: int
    encoder_version: str
    event_kinds: tuple[str,...]=tuple(sorted(ACTS))
    version: str=SCHEMA_VERSION

    @property
    def size(self):
        return self.players*(self.embedding_dim+len(self.event_kinds)+1)

    @property
    def fingerprint(self):
        raw=json.dumps({
            'players':self.players,'embedding_dim':self.embedding_dim,
            'encoder_version':self.encoder_version,'event_kinds':self.event_kinds,
            'version':self.version},sort_keys=True)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


class FeatureProjector:
    """Simple baseline pooling; replaceable independently of encoders/decoders."""
    def __init__(self,schema:FeatureSchema):
        self.schema=schema
        if schema.players<=0 or schema.embedding_dim<=0:
            raise ValueError('invalid feature schema')

    def transform(self, records:list[LanguageEncoding])->np.ndarray:
        spec=self.schema
        v=np.zeros((spec.players,spec.embedding_dim+len(spec.event_kinds)+1),dtype=np.float32)
        counts=np.zeros(spec.players,dtype=np.float32)
        kind_idx={name:i for i,name in enumerate(spec.event_kinds)}
        for item in records:
            if item.encoder_version!=spec.encoder_version or item.schema_version!=spec.version:
                raise ValueError('incompatible encoder/schema version: retrain or convert explicitly')
            if len(item.embedding)!=spec.embedding_dim:
                raise ValueError('embedding dimension changed: no silent folding')
            seat=item.speaker
            if not 0<=seat<spec.players:
                raise ValueError('bad speech author')
            v[seat,:spec.embedding_dim]+=np.asarray(item.embedding,dtype=np.float32)
            counts[seat]+=1
            for ev in item.events:
                col=kind_idx.get(ev.kind,kind_idx.get('other'))
                if col is not None:
                    v[seat,spec.embedding_dim+col]+=float(ev.confidence)
        for seat in range(spec.players):
            if counts[seat]:
                v[seat,:-1]/=counts[seat]
            v[seat,-1]=min(1.,counts[seat]/20.)
        return v.ravel()
