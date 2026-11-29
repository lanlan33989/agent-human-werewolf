"""Run random multi-role original Game matches, with integrity checks."""
from __future__ import annotations
import argparse, json
from collections import Counter
from .runner import play_match
from .agents import RandomAgent,RuleAgent
from .ir import FullGameIR


def smoke(players=6,episodes=20,seed=1,mode='rule'):
    import engine
    ir=FullGameIR(players=players)
    failures=[]
    summaries=[]
    for i in range(episodes):
        s=seed+i
        agents=[(RuleAgent(s*100+j) if mode=='rule' else RandomAgent(s*100+j))
                for j in range(players)]
        try:
            result=play_match(players=players,seed=s,agents=agents)
            if result.truncated: failures.append({'seed':s,'issue':'truncated'})
            elif result.winner not in ('wolf','good'):
                failures.append({'seed':s,'issue':'invalid winner'})
            summaries.append({'seed':s,'winner':result.winner,'rounds':result.rounds,
                              'decisions':result.decisions,'roles':result.roles,
                              'stages':sorted(set(result.event_types))})
        except Exception as e:
            failures.append({'seed':s,'issue':f'{type(e).__name__}: {e}'})
    out={'source_engine_file':str(engine.__file__),
         'test_double':('/stubs/' in str(engine.__file__).replace('\\','/')),
         'players':players,'requested':episodes,'completed':len(summaries)-
         sum(x.get('issue')=='truncated' for x in failures),
         'failures':failures,'mean_decisions':sum(x['decisions'] for x in summaries)/max(len(summaries),1),
         'role_counts':dict(Counter(r for row in summaries for r in row['roles'])),
         'sample':summaries[:3], 'schema_sha256':ir.spec.schema_sha256,
         'ruleset_sha256':ir.spec.ruleset_sha256}
    return out


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--players',type=int,default=6)
    p.add_argument('--episodes',type=int,default=20)
    p.add_argument('--seed',type=int,default=1)
    p.add_argument('--mode',choices=['rule','random'],default='rule')
    a=p.parse_args()
    result=smoke(**vars(a))
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if result['failures']:raise SystemExit(1)
if __name__=='__main__':main()
