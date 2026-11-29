"""Fail-closed production verification with the ORIGINAL rules and REAL pyspiel.

Run from the user's original repository backend directory after pip installation.
Only this command, with no stubs on PYTHONPATH, can clear the release gate.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path

import pyspiel
from full_train.env import HEADLESS_PROTOCOL
from .smoke import run


def verify(episodes=100, api_check=False):
    import engine
    import night_script
    paths={name:Path(mod.__file__).resolve() for name, mod in
           [('engine', engine),('night_script', night_script),('pyspiel', pyspiel)]}
    for name,path in paths.items():
        s=str(path).replace('\\','/').lower()
        if '/stubs/' in s or '/stub_pyspiel/' in s or '/spiel_stubs/' in s:
            raise RuntimeError(f'release gate refuses a test double: {name}={path}')
    # pyspiel stub has no official registered_names/random_sim_test support.
    if not callable(getattr(pyspiel, 'registered_names',None)):
        raise RuntimeError('real OpenSpiel pyspiel wheel is required')
    if 'python_werewolf_original' not in pyspiel.registered_names():
        raise RuntimeError('custom game is not registered')
    results={}
    for n in (6,9,12,15):
        r=run(n,episodes=episodes,seed=101)
        if r['truncated']:
            raise RuntimeError(f'{n}-player matches truncated: {r}')
        results[str(n)]=r
    if api_check:
        from .game import make_game
        for n in (6,9,12,15):
            # Some OpenSpiel invariants are stronger than a simple random roll.
            pyspiel.random_sim_test(make_game(n), 2,
                                    serialize=False, verbose=False)
    return {"engine":str(paths['engine']),"night_script":str(paths['night_script']),
            "pyspiel":str(paths['pyspiel']),"api_check":api_check,
            "headless_protocol":HEADLESS_PROTOCOL,"seed_base":101,"seed_stride":7919,
            "status":"pass","cases":results}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--episodes',type=int,default=100)
    parser.add_argument('--api-check',action='store_true')
    parser.add_argument('--out',default='')
    args=parser.parse_args()
    r=verify(args.episodes,args.api_check)
    s=json.dumps(r,ensure_ascii=False,indent=2)
    print(s)
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(s, encoding="utf-8")

if __name__=='__main__':main()
