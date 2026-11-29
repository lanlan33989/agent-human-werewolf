"""Stable integer protocol. No legality rules live here."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class Command:
    kind: str
    target: int | None = None


class ActionCodec:
    """One shared action vocabulary per player count; legal masks are state-derived.

    Role/phase-specific actions can be added via `extra` before creating nets.
    Existing IDs must never be changed within a ruleset version.
    """
    def __init__(self, n: int, extra: tuple[Command, ...] = (),
                 claim_roles: tuple[str, ...] = ('wolf','villager','witch','seer','hunter','guard','idiot')):
        if n < 3 or n > 32:
            raise ValueError('supported player counts: 3..32')
        cmds = [Command(k) for k in ('say_pass','confirm','skip','pass')]
        # Keep the retired seer retarget IDs reserved for catalogue stability.
        for k in ('guard','kill','revise','investigate','retarget','heal','poison','shoot','vote','accuse','defend'):
            cmds.extend(Command(k,t) for t in range(-1 if k in ('guard','kill','revise','shoot','vote') else 0,n))
        cmds.extend(Command('claim', t) for t in range(len(claim_roles)))  # no role change
        cmds.extend(extra)
        if len(set(cmds)) != len(cmds):
            raise ValueError('duplicate command registration')
        self.id_to_command = tuple(cmds)
        self.command_to_id = {c:i for i,c in enumerate(cmds)}
        self.n=n
        self.claim_roles=tuple(claim_roles)

    @property
    def size(self)->int: return len(self.id_to_command)

    def encode(self, cmd: Command)->int:
        return self.command_to_id[cmd]

    def decode(self, id_: int)->Command:
        if not 0 <= id_ < self.size:
            raise ValueError(f'unknown action ID {id_}')
        return self.id_to_command[id_]
