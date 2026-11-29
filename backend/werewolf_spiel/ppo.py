"""Masked PPO update for the OpenSpiel sampling loop, no GameIR dependency."""
from __future__ import annotations
import math
import numpy as np
import torch
from torch.distributions import Categorical


def belief_losses(probabilities, batch, labels):
    unknown = batch['known'].sum(-1) > 1
    selected = probabilities.gather(-1, labels.unsqueeze(-1)).squeeze(-1)
    target = torch.nn.functional.one_hot(labels, probabilities.shape[-1])
    scale = unknown.sum().clamp_min(1)
    nll = -(selected.clamp_min(1e-8).log() * unknown).sum() / scale
    brier = ((probabilities - target).square().sum(-1) * unknown).sum() / scale
    counts = (probabilities.sum(1) - batch['counts']).square().mean()
    confidence, prediction = probabilities.max(-1)
    bins = (confidence * 10).long().clamp_max(9)
    gaps = (confidence - (prediction == labels).float()) * unknown
    calibration = torch.zeros(10, device=probabilities.device).scatter_add_(0, bins.flatten(), gaps.flatten())
    return nll, counts, brier, calibration.abs().sum() / scale


def ppo_update(model, optimizer, transitions, *, epochs=3, batch_size=256,
               clip=0.2, entropy_coef=0.015, value_coef=0.5,
               role_labels=None, belief_coef=0.0, count_coef=0.0, imitation_coef=0.0):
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
    auxiliary = bool(belief_coef or count_coef)
    if auxiliary:
        if role_labels is None or len(role_labels) != len(transitions):
            raise ValueError('belief training needs one completed-deal label per transition')
        labels = torch.as_tensor(role_labels, dtype=torch.long, device=device)
    actions = torch.tensor([x.action for x in transitions],dtype=torch.long,device=device)
    oldlog = torch.tensor([x.old_logp for x in transitions],dtype=torch.float32,device=device)
    rewards = torch.tensor([x.reward for x in transitions],dtype=torch.float32,device=device)
    baseline = torch.tensor([x.old_value for x in transitions],dtype=torch.float32,device=device)
    advantages = rewards - baseline
    if len(advantages)>1:
        advantages=(advantages-advantages.mean())/(advantages.std(unbiased=False)+1e-6)
    masks=torch.full((len(transitions),model.pi.out_features),float('-inf'),device=device)
    for i,t in enumerate(transitions):
        bias = getattr(t, 'action_bias', None)
        if bias is None:
            masks[i,list(t.legal)] = 0.0
        else:
            if len(bias) != len(t.legal) or not all(map(math.isfinite, bias)):
                raise ValueError('stored policy prior must match the legal action list')
            masks[i,list(t.legal)] = masks.new_tensor(bias)
    if imitation_coef:
        if any(t.teacher_action not in t.legal for t in transitions):
            raise ValueError('each imitation target must be a legal action')
        teacher_actions = torch.tensor([t.teacher_action for t in transitions], device=device)
    losses=[]
    for _ in range(epochs):
        for ix in torch.randperm(len(transitions)).split(batch_size):
            batch = collate([transitions[i].obs for i in ix.tolist()])
            ix = ix.to(device)
            if auxiliary:
                logits, values, probabilities = model.forward_with_belief(batch)
                nll, count_loss, brier, calibration = belief_losses(probabilities, batch, labels[ix])
            else:
                logits, values = model(batch)
            if logits.shape != (len(ix), model.pi.out_features) or values.shape != (len(ix),):
                raise ValueError("policy encoder must preserve the minibatch axis")
            dist=Categorical(logits=logits+masks[ix])
            ratio=(dist.log_prob(actions[ix])-oldlog[ix]).exp()
            adv=advantages[ix]
            policy_loss=-torch.min(ratio*adv,ratio.clamp(1-clip,1+clip)*adv).mean()
            value_loss=(values-rewards[ix]).square().mean()
            entropy = dist.entropy().mean()
            loss=policy_loss+value_coef*value_loss-entropy_coef*entropy
            metrics = dict(policy_loss=policy_loss, value_loss=value_loss, entropy=entropy)
            if auxiliary:
                loss = loss + belief_coef * nll + count_coef * count_loss
                metrics.update(belief_nll=nll, belief_count_loss=count_loss,
                               belief_brier=brier, belief_ece=calibration)
            if imitation_coef:
                imitation = -dist.log_prob(teacher_actions[ix]).mean()
                loss = loss + imitation_coef * imitation
                metrics['imitation_loss'] = imitation
            if not bool(torch.isfinite(loss)):
                raise FloatingPointError("non-finite PPO loss")
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(),1.0)
            optimizer.step()
            losses.append({key: float(value.detach()) for key, value in dict(loss=loss, **metrics).items()})
    return {'samples': len(transitions),
            **{key: float(np.mean([row[key] for row in losses])) for key in losses[0]},
            'mean_reward': float(rewards.mean())}
