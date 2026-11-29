"""Player-view-only numeric encoder. No privileged Game data is accepted.

A frozen deterministic baseline, not an LLM encoder. Full texts are preserved
separately for future language models and perfect-recall histories.
"""
from __future__ import annotations
import hashlib, math, re
import numpy as np

PHASES=('night','shoot','dawn','lastword','discuss','vote','exile','ended')
ROLES=('wolf','villager','witch','seer','hunter','guard','idiot')
# The retired seer_finalize entry reserves the existing tensor position.
TASK_KINDS=('guard','wolf_pick','wolf_finalize','witch_heal','witch_poison',
            'seer_pick','seer_finalize','shoot','discuss','lastword','vote')


def public_view(game, seat: int):
    view = game.get_view_for(seat)
    # In mixed human/AI matches the agent type is not player-visible metadata.
    for item in view.get('players',[]):
        item.pop('kind',None)
    return view


def text_features(speeches, width=24):
    """Stable hashed features; for cheap headless training only."""
    v=np.zeros(width,dtype=np.float32)
    # Keep a bounded trailing window; the complete words remain in info_state.
    for event in speeches[-128:]:
        text=str(event.get('text',''))
        if not text: continue
        s=int(event.get('seat',0))
        tokens=re.findall(r'\d+号|[\u4e00-\u9fff]{1,2}|[A-Za-z]+',text)
        for token in tokens[:80]:
            key=f'{s}:{token}'.encode('utf-8')
            idx=int.from_bytes(hashlib.blake2b(key,digest_size=4).digest(),'little') % width
            v[idx] += 1
    return np.tanh(v/10.)


def encode_view(view: dict, speeches: list[dict], n: int, roles=ROLES) -> np.ndarray:
    if not 0 <= int(view['seat']) < n: raise ValueError('invalid player view')
    seat=int(view['seat'])
    alive=[bool(p['alive']) for p in view['players']]
    if len(alive)!=n: raise ValueError('mismatched player count')
    vec=[]
    vec += [min(1.,float(view.get('round',1))/20.)]
    vec += [float(view.get('phase')==p) for p in PHASES]
    vec += [float(view.get('role')==p) for p in roles]
    vec += [float(view.get('decision_kind')==k) for k in TASK_KINDS]
    vec += [float(seat==i) for i in range(n)]
    vec += [float(v) for v in alive]
    vec += [float(i in view.get('team_mates',[])) for i in range(n)]
    wolf_points=view.get('wolf_points',{}) or {}
    count=[0.]*n
    for proposal in wolf_points.values():
        if isinstance(proposal,int) and 0<=proposal<n:count[proposal]+=1
    vec += list(np.tanh(np.asarray(count,dtype=np.float32)/2.))
    mine=wolf_points.get(seat,wolf_points.get(str(seat)))
    vec += [float(mine==i) for i in range(n)]
    confirmed=view.get('wolf_confirmed',[]) or []
    vec += [float(i in confirmed) for i in range(n)]
    vec += [float(i in view.get('investigations',{}) and view['investigations'][i]) or
            float(str(i) in view.get('investigations',{}) and view['investigations'][str(i)]) for i in range(n)]
    vec += [float(i in view.get('investigations',{}) or str(i) in view.get('investigations',{})) for i in range(n)]
    pot=view.get('potions',{}) or {}
    vec += [float(bool(pot.get('heal'))),float(bool(pot.get('poison')))]
    victim=view.get('night_victim')
    vec += [float(victim==i) for i in range(n)]
    runoff=view.get('runoff') or {}
    vec += [float(runoff.get('stage',0))/2.]
    vec += [float(i in runoff.get('candidates',[])) for i in range(n)]
    counts=np.zeros(n,dtype=np.float32)
    for record in view.get('vote_patterns',[]):
        for target in (record.get('votes') or {}).values():
            try: t=int(target)
            except (ValueError,TypeError): continue
            if 0<=t<n: counts[t]+=1
    vec+=list(np.tanh(counts/3.))
    own=np.zeros(n,dtype=np.float32)
    for record in view.get('my_votes',[]):
        target=record.get('target')
        if isinstance(target,int) and 0<=target<n: own[target]+=1
    vec+=list(np.tanh(own/3.))
    vec+=list(text_features(speeches))
    return np.asarray(vec,dtype=np.float32)


def obs_size(n:int, roles=ROLES)->int:
    # 1 + 8 + 7 + 2 + 3 + 2 + 1 + 1 + 1 + 1 = 27 + 11*n? compute explicitly
    # scalar round(1), phases(8), roles(7), 10 n-vectors, potions(2),
    # runoff_stage(1), hashed speech(24)
    return 1+8+len(roles)+len(TASK_KINDS)+12*n+2+1+24
