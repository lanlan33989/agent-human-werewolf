"""Pure speech decoding for finite symbolic actions; no game state or LLM.

The selected claim is an assertion, not ground truth. All modes consume only
the explicitly selected action and public seat/catalogue. No decoder can see
the role table, investigations, seed, or another player's observation.
"""
from __future__ import annotations

DECODERS = ("inline-v1", "template-v2", "intent-zh-v1", "concise-zh-v1", "dialogue-zh-v1")


def decoder_supported(mode):
    return isinstance(mode, str) and (mode in DECODERS or
                                      len(mode.split(":")) == 2 and all(mode.split(":")))



def render_speech(mode, cmd, seat, players, role_names):
    if mode == "inline-v1":
        if cmd.kind == 'accuse':
            return f'我怀疑{cmd.target+1}号，希望大家核对他的发言。'
        if cmd.kind == 'defend':
            return f'我目前支持{cmd.target+1}号，仍然需要更多证据。'
        if cmd.kind == 'claim':
            return f'我声明自己的身份是{role_names[cmd.target]}，请结合发言判断。'
        return '我暂时没有更多可靠的信息。'
    if not decoder_supported(mode):
        raise ValueError(f"unknown deterministic decoder: {mode}")
    from werewolf_language.decoder import ControlledIntentDecoder, IntentChineseDecoder, TemplateDecoder
    from werewolf_language.schema import DecodeRequest, PlannedMove, SpeechPlan
    if cmd.kind in ('accuse', 'defend'):
        move = PlannedMove(cmd.kind, targets=(cmd.target,))
    elif cmd.kind == 'claim':
        move = PlannedMove('claim_role', role_claim=role_names[cmd.target])
    elif cmd.kind == 'say_pass':
        move = PlannedMove('pass')
    else:
        raise ValueError(f"not a speech command: {cmd.kind}")
    request = DecodeRequest(SpeechPlan((move,)), seat, players, {})
    if mode == "template-v2":
        return TemplateDecoder().render(request).text
    if mode == "intent-zh-v1":
        return IntentChineseDecoder().render(request).text
    if mode in ControlledIntentDecoder.templates:
        return ControlledIntentDecoder(mode).render(request).text
    # Explicitly trusted local deterministic function: DecodeRequest -> str.
    # It receives neither a Game/State nor any secret view fields.
    import importlib
    module, name = mode.split(":", 1)
    text = getattr(importlib.import_module(module), name)(request)
    if not isinstance(text, str) or not text.strip() or len(text) > request.plan.max_chars or "\x00" in text:
        raise ValueError("decoder must return a nonempty bounded string")
    return text


def decoder_seats(modes, players):
    result = tuple(modes) if modes is not None else ("inline-v1",) * players
    if len(result) != players or any(not decoder_supported(x) for x in result):
        raise ValueError("one supported deterministic decoder per seat is required")
    return result
