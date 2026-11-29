"""Minimal differently shaped encoder example — contract demonstration only.

This is deliberately NOT a strategic encoder or an LLM implementation.
"""
from __future__ import annotations
import torch
from torch import nn
from torch.nn.utils.rnn import pad_sequence
from .policy_encoder import PolicyEncoder


class SequenceExample(PolicyEncoder):
    name = "sequence-example"
    version = "1"

    def __init__(self, context, dim):
        super().__init__(dim)
        self.embedding = nn.Embedding(context.num_players + 1, dim, padding_idx=0)

    def prepare(self, obs):
        # Preserve ragged sequence length; a sentinel representing the actor
        # guarantees nonempty sequences. This is a test of the interface only.
        return {"seats": [obs.player + 1] + [s["seat"] + 1 for s in obs.public_speeches]}

    def collate(self, samples):
        ids = pad_sequence([torch.tensor(x["seats"], dtype=torch.long) for x in samples],
                           batch_first=True, padding_value=0)
        return {"ids": ids, "mask": ids != 0}

    def forward(self, batch):
        mask = batch["mask"].unsqueeze(-1)
        return (self.embedding(batch["ids"]) * mask).sum(1) / mask.sum(1)


def build_sequence(context, config):
    unknown = set(config) - {"dim"}
    if unknown:
        raise ValueError(f"unknown sequence-example config: {sorted(unknown)}")
    return SequenceExample(context, int(config.get("dim", 32)))
