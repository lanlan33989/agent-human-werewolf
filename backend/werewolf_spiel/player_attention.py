"""Relation-biased player attention built from a detached seat observation."""
from __future__ import annotations

import re

import numpy as np
import torch
from torch import nn

from full_train.observations import PHASES, encode_view
from .policy_encoder import PolicyEncoder


_STANCE = re.compile(r"(?:我(?:目前|暂时)?)(怀疑|支持)(\d+)号")
_CLAIM = re.compile(r"我声明自己(?:的身份)?是(\w+)")
_CHINESE_ROLES = dict(zip(
    ('狼人', '村民', '女巫', '预言家', '猎人', '守卫', '白痴'),
    ('wolf', 'villager', 'witch', 'seer', 'hunter', 'guard', 'idiot'),
))


class PlayerAttention(PolicyEncoder):
    version = '1'

    def __init__(self, context, dim, heads, name):
        super().__init__(dim)
        self.name = name
        self.context = context
        self.heads = heads
        roles = len(context.role_names)
        self.role_index = {role: i for i, role in enumerate(context.role_names)}
        self.players = nn.Linear(6 + roles, dim)
        self.relations = nn.Linear(4, heads, bias=False)
        self.attention = nn.MultiheadAttention(dim, heads, batch_first=True)
        self.norm = nn.LayerNorm(dim)
        self.belief = nn.Linear(dim, roles) if name == 'belief-attention-v1' else None
        self.events = nn.GRU(5, dim, batch_first=True) if name == 'event-attention-v1' else None
        extra = context.num_players * roles if self.belief is not None else 0
        if self.events is not None:
            extra += dim
        self.fusion = nn.Sequential(nn.Linear(context.baseline_size + 2 * dim + extra, dim), nn.Tanh())

    def schema(self):
        return {**super().schema(), 'heads': self.heads, 'role_counts': list(self.context.role_counts)}

    def prepare(self, observation):
        n = self.context.num_players
        if observation.num_players != n:
            raise ValueError('player count changed')
        view, actor = observation.view, observation.player
        role_count = np.asarray(self.context.role_counts, dtype=np.float32)
        constraints = np.broadcast_to(role_count > 0, (n, len(role_count))).copy()
        nodes = np.zeros((n, 6 + len(role_count)), dtype=np.float32)
        edges = np.zeros((n, n, 4), dtype=np.float32)
        wolf = self.role_index['wolf']
        for player in view['players']:
            seat = int(player['seat'])
            nodes[seat, :3] = [player['alive'], seat == actor, player.get('flipped', False)]
            if player.get('flipped'):
                constraints[seat] = False
                constraints[seat, self.role_index['idiot']] = True
        for seat in view.get('team_mates', ()):
            constraints[seat] = False
            constraints[seat, wolf] = True
        for seat, is_wolf in view.get('investigations', {}).items():
            seat = int(seat)
            if is_wolf:
                constraints[seat] = False
                constraints[seat, wolf] = True
            else:
                constraints[seat, wolf] = False
        constraints[actor] = False
        constraints[actor, self.role_index[view['role']]] = True
        nodes[:, 3] = constraints[:, wolf] & (constraints.sum(axis=1) == 1)
        nodes[:, 4] = ~constraints[:, wolf]
        runoff = view.get('runoff') or {}
        nodes[runoff.get('candidates', []), 5] = 1
        votes = [record['votes'] for record in view.get('vote_patterns', ())]
        if runoff.get('first_votes'):
            votes.append(runoff['first_votes'])
        for ballots in votes:
            for seat, target in ballots.items():
                if 0 <= target < n:
                    edges[int(seat), target, 0] += 1
        for speech in observation.public_speeches:
            seat, text = speech['seat'], speech['text']
            for kind, target in _STANCE.findall(text):
                target = int(target) - 1
                if 0 <= target < n:
                    edges[seat, target, 1 if kind == '怀疑' else 2] += 1
            claim = _CLAIM.search(text)
            if claim:
                name = claim[1]
                role = self.role_index.get(_CHINESE_ROLES.get(name, name))
                if role is not None:
                    nodes[seat, 6 + role] = 1
        proposals = view.get('wolf_points', {})
        for seat, target in proposals.items():
            if isinstance(target, int) and 0 <= target < n:
                edges[int(seat), target, 3] = 1
        facts = encode_view(view, list(observation.public_speeches), n, self.context.role_names)
        result = dict(nodes=nodes, edges=np.tanh(edges), facts=facts, actor=actor,
                      known=constraints, counts=role_count)
        if self.events is not None:
            # The ordered visible snapshots already omit other seats' secret actions.
            history = observation.visible_history[-48:] or (view,)
            result['events'] = [[item['round'] / 14, (PHASES.index(item['phase']) + 1) / len(PHASES),
                                 sum(p['alive'] for p in item['players']) / n,
                                 len(item.get('vote_patterns', ())) / 14,
                                 len(item.get('investigations', ())) / n] for item in history]
        return result

    def collate(self, samples):
        batch = {key: torch.as_tensor(np.stack([sample[key] for sample in samples]))
                 for key in samples[0] if key != 'events'}
        if self.events is not None:
            events = [torch.tensor(sample['events'], dtype=torch.float32) for sample in samples]
            batch['event_lengths'] = torch.tensor([len(item) for item in events])
            batch['events'] = nn.utils.rnn.pad_sequence(events, batch_first=True)
        return batch

    def _represent(self, batch):
        nodes = self.players(batch['nodes'])
        bias = self.relations(batch['edges']).permute(0, 3, 1, 2).flatten(0, 1)
        update, _ = self.attention(nodes, nodes, nodes, attn_mask=bias, need_weights=False)
        seats = self.norm(nodes + update)
        rows = torch.arange(len(seats), device=seats.device)
        inputs = [seats[rows, batch['actor']], seats.mean(dim=1), batch['facts']]
        probability = None
        if self.belief is not None:
            probability = self.belief(seats).masked_fill(~batch['known'], float('-inf')).softmax(dim=-1)
            inputs.append(probability.flatten(1))
        if self.events is not None:
            sequence, _ = self.events(batch['events'])
            inputs.append(sequence[rows, batch['event_lengths'] - 1])
        return self.fusion(torch.cat(inputs, dim=-1)), probability

    def forward(self, batch):
        return self._represent(batch)[0]

    def encode_with_belief(self, batch):
        if self.belief is None:
            raise ValueError('belief losses require belief-attention-v1')
        return self._represent(batch)


def build_attention(context, config, name):
    if set(config) - {'dim', 'heads'}:
        raise ValueError('attention Encoder accepts dim and heads')
    dim, heads = config.get('dim', 48), config.get('heads', 4)
    if type(dim) is not int or type(heads) is not int or min(dim, heads) <= 0 or dim % heads:
        raise ValueError('dim and heads must be positive integers and dim divisible by heads')
    if len(context.role_counts) != len(context.role_names) or sum(context.role_counts) != context.num_players:
        raise ValueError('attention Encoder requires the public board role counts')
    return PlayerAttention(context, dim, heads, name)
