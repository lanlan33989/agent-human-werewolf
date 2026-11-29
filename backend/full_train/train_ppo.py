"""Executable multi-agent, multi-role native PPO over ORIGINAL Game.

Run from original repo backend/: `python -m full_train.train_ppo --players 6`.
No pyspiel, API, game_api.Session, or LLM needed for base training.
"""
from __future__ import annotations
import argparse, copy, json, random, pathlib, hashlib
from collections import defaultdict
import numpy as np
import torch
from torch.distributions import Categorical
from .ir import FullGameIR
from .agents import ActorCritic,NetworkAgent,RuleAgent,RandomAgent
from .runner import play_match,evaluate


def ppo_update(model, optimizer, transitions, *, epochs=4, batch_size=256,
               clip=0.2,entropy_coef=0.015,value_coef=0.5):
    if not transitions:return {'samples':0,'loss':None}
    obs=torch.as_tensor(np.stack([t.obs for t in transitions]),dtype=torch.float32)
    acts=torch.tensor([t.action for t in transitions],dtype=torch.long)
    oldlog=torch.tensor([t.old_logp for t in transitions],dtype=torch.float32)
    rewards=torch.tensor([t.reward for t in transitions],dtype=torch.float32)
    oldvalue=torch.tensor([t.old_value for t in transitions],dtype=torch.float32)
    adv=rewards-oldvalue
    if len(adv)>1:adv=(adv-adv.mean())/(adv.std(unbiased=False)+1e-6)
    masks=torch.full((len(transitions),model.pi.out_features),float('-inf'))
    for i,t in enumerate(transitions):masks[i,list(t.legal)]=0.
    losses=[]
    for _ in range(epochs):
        for indices in torch.randperm(len(transitions)).split(batch_size):
            logits,values=model(obs[indices])
            dist=Categorical(logits=logits+masks[indices])
            logp=dist.log_prob(acts[indices])
            ratio=(logp-oldlog[indices]).exp()
            s1=ratio*adv[indices]
            s2=ratio.clamp(1-clip,1+clip)*adv[indices]
            actor_loss=-torch.min(s1,s2).mean()
            critic_loss=((values-rewards[indices])**2).mean()
            loss=actor_loss+value_coef*critic_loss-entropy_coef*dist.entropy().mean()
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(),1.)
            optimizer.step()
            losses.append(float(loss.detach().item()))
    return {'samples':len(transitions),'loss':float(np.mean(losses)),
            'mean_reward':float(rewards.mean().item())}


def train(*,players=6,iters=8,episodes_per_iter=24,seed=10,
          out='results/full_train',max_rounds=14,eval_seeds=5,lr=3e-4):
    torch.set_num_threads(1)
    torch.manual_seed(seed)
    np.random.seed(seed)
    rng=random.Random(seed)
    import engine
    ir=FullGameIR(players=players,max_rounds=max_rounds)
    model=ActorCritic(ir.spec.obs_size,ir.spec.num_actions)
    initial={k:v.clone() for k,v in model.state_dict().items()}
    opt=torch.optim.Adam(model.parameters(),lr=lr)
    reference=ActorCritic(ir.spec.obs_size,ir.spec.num_actions)
    reference.load_state_dict(initial)
    reference.eval()
    snapshots=[]
    history=[]
    outdir=pathlib.Path(out)
    outdir.mkdir(parents=True,exist_ok=True)
    summary={'source_engine_file':str(engine.__file__),
             'test_double':('/stubs/' in str(engine.__file__).replace('\\','/')),
             'config':{'players':players,'iters':iters,'episodes_per_iter':episodes_per_iter,
                       'seed':seed,'max_rounds':max_rounds},
             'schema_sha256':ir.spec.schema_sha256,
             'ruleset_sha256':ir.spec.ruleset_sha256,'history':history}
    counter=0
    for iteration in range(iters):
        steps=[]
        role_steps=defaultdict(int)
        completed=0
        failed=0
        for ep in range(episodes_per_iter):
            game_seed=seed+iteration*episodes_per_iter+ep
            agents=[]
            is_train=[]
            for seat in range(players):
                # Per-seat assignments are chosen BEFORE knowing its hidden role.
                # Mix current policy, independent heuristics, and frozen past policies.
                roll=rng.random()
                if roll<0.62:
                    agent=NetworkAgent(model,training=True,seed=game_seed+seat)
                    is_train.append(seat)
                elif roll<0.81:
                    agent=RuleAgent(game_seed+seat)
                elif snapshots and roll<0.94:
                    agent=NetworkAgent(rng.choice(snapshots),training=False,
                                       seed=game_seed+seat)
                else:
                    agent=RandomAgent(game_seed+seat)
                agents.append(agent)
            if not is_train:
                seat=rng.randrange(players)
                agents[seat]=NetworkAgent(model,training=True,seed=game_seed+seat)
            result=play_match(players=players,seed=game_seed,agents=agents,
                              max_rounds=max_rounds,collect=True)
            if result.truncated:
                failed+=1
                continue  # never give zero as an invented terminal outcome
            completed+=1
            for tr in result.transitions:
                if tr.on_policy:
                    steps.append(tr)
                    role_steps[tr.role]+=1
            counter+=1
        update=ppo_update(model,opt,steps)
        row={'iteration':iteration+1,'completed':completed,'truncated':failed,
             'role_decisions':dict(role_steps),**update}
        history.append(row)
        print(json.dumps(row,ensure_ascii=False),flush=True)
        if (iteration+1)%max(1,iters//3)==0:
            snap=copy.deepcopy(model).eval()
            snapshots.append(snap)
            if len(snapshots)>6:snapshots.pop(0)
        torch.save({'state_dict':model.state_dict(),'obs_size':ir.spec.obs_size,
                    'num_actions':ir.spec.num_actions,'players':players,
                    'schema_sha256':ir.spec.schema_sha256,
                    'ruleset_sha256':ir.spec.ruleset_sha256,
                    'ruleset':ir.spec.ruleset,'iteration':iteration+1},
                   outdir/'policy_latest.pt')
        (outdir/'training_log.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    if eval_seeds:
        summary['evaluation']={}
        def eval_initial(i,s):
            return NetworkAgent(reference,training=False,greedy=True,seed=s*100+i)
        def eval_net(i,s):
            return NetworkAgent(model,training=False,greedy=True,seed=s*100+i)
        def eval_rule(i,s):return RuleAgent(seed=s*100+i)
        def eval_random(i,s):return RandomAgent(seed=s*100+i)
        for baseline,base in [('rule',eval_rule),('random',eval_random)]:
            summary['evaluation'][baseline]={
                'before':evaluate(players=players,seeds=eval_seeds,
                    agent_factory=eval_initial,baseline_factory=base,max_rounds=max_rounds),
                'after':evaluate(players=players,seeds=eval_seeds,
                    agent_factory=eval_net,baseline_factory=base,max_rounds=max_rounds)}
    summary['weights_changed']=any(not torch.equal(v,initial[k])
        for k,v in model.state_dict().items())
    (outdir/'training_log.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    return summary


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--players',type=int,default=6)
    p.add_argument('--iters',type=int,default=8)
    p.add_argument('--episodes-per-iter',type=int,default=24)
    p.add_argument('--seed',type=int,default=10)
    p.add_argument('--max-rounds',type=int,default=14)
    p.add_argument('--eval-seeds',type=int,default=5)
    p.add_argument('--out',default='results/full_train')
    args=p.parse_args()
    print(json.dumps(train(**vars(args)),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
