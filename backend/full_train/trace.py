"""Save an OFFLINE referee-only full-match trace for conformance debugging.

This includes true roles and must not be served to other participants.
"""
from __future__ import annotations
import argparse,json,pathlib
from .env import FullWerewolfEnv
from .agents import RuleAgent,RandomAgent


def trace(players=6,seed=42,mode='rule',out='results/full_train/trace.json'):
    env=FullWerewolfEnv(players,seed=seed)
    agents=[(RuleAgent if mode=='rule' else RandomAgent)(seed*100+s)
            for s in range(players)]
    while not env.is_terminal():
        seat=env.current_actor()
        obs=env.observation(seat)
        legal=env.legal_actions(seat)
        view=env.visible_view(seat)
        d=agents[seat].act(obs,legal,env.codec,view)
        env.apply(seat,d.action)
    result={'metadata':env.metadata(),
            'true_roles':[p.role.value for p in env.g.players],
            'returns':env.returns(),'events':env.events,
            'public_log':env.g.public_log,'public_speeches':env.g.speeches}
    path=pathlib.Path(out)
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    return result


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--players',type=int,default=6)
    p.add_argument('--seed',type=int,default=42)
    p.add_argument('--mode',choices=['rule','random'],default='rule')
    p.add_argument('--out',default='results/full_train/trace.json')
    a=p.parse_args()
    j=trace(**vars(a))
    print(f"winner={j['metadata']['winner']} round={j['metadata']['round']} decisions={j['metadata']['decisions']} -> {a.out}")
if __name__=='__main__':main()
