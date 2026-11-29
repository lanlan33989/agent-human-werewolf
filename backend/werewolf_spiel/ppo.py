"""Masked PPO update for the OpenSpiel sampling loop, no GameIR dependency."""
from __future__ import annotations
import numpy as np
import torch
from torch.distributions import Categorical


def ppo_update(model, optimizer, transitions, *, epochs=3, batch_size=256,
               clip=0.2, entropy_coef=0.015, value_coef=0.5):
    if not transitions:
        return {'samples': 0, 'loss': None}
    # Store the prepared payload, then recollate each minibatch. For an
    # nn.Module encoder this recomputes features WITH gradients every epoch.
    # External model calls belong to prepare(), never to this update loop.
    collate = getattr(model, "collate", None)
    model.eval()  # consistent rollout/update behavior; gradients remain enabled
    if collate is None:  # backward-compatible legacy tensor model
        collate = lambda rows: torch.as_tensor(np.stack(rows), dtype=torch.float32, device=next(model.parameters()).device)
    device = next(model.parameters()).device
    actions = torch.tensor([x.action for x in transitions],dtype=torch.long,device=device)
    oldlog = torch.tensor([x.old_logp for x in transitions],dtype=torch.float32,device=device)
    rewards = torch.tensor([x.reward for x in transitions],dtype=torch.float32,device=device)
    baseline = torch.tensor([x.old_value for x in transitions],dtype=torch.float32,device=device)
    advantages = rewards - baseline
    if len(advantages)>1:
        advantages=(advantages-advantages.mean())/(advantages.std(unbiased=False)+1e-6)
    masks=torch.full((len(transitions),model.pi.out_features),float('-inf'),device=device)
    for i,t in enumerate(transitions):
        masks[i,list(t.legal)] = 0.0
    losses=[]
    for _ in range(epochs):
        for ix in torch.randperm(len(transitions)).split(batch_size):
            batch = collate([transitions[i].obs for i in ix.tolist()])
            ix = ix.to(device)
            logits, values = model(batch)
            if logits.shape != (len(ix), model.pi.out_features) or values.shape != (len(ix),):
                raise ValueError("policy encoder must preserve the minibatch axis")
            dist=Categorical(logits=logits+masks[ix])
            ratio=(dist.log_prob(actions[ix])-oldlog[ix]).exp()
            adv=advantages[ix]
            policy_loss=-torch.min(ratio*adv,ratio.clamp(1-clip,1+clip)*adv).mean()
            value_loss=(values-rewards[ix]).square().mean()
            loss=policy_loss+value_coef*value_loss-entropy_coef*dist.entropy().mean()
            if not bool(torch.isfinite(loss)):
                raise FloatingPointError("non-finite PPO loss")
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(),1.0)
            optimizer.step()
            losses.append(float(loss.detach()))
    return {'samples': len(transitions),
            'loss': float(np.mean(losses)),
            'mean_reward': float(rewards.mean())}
