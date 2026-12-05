# -*- coding: utf-8 -*-
"""AI 玩家插件注册表（2026-11-04）。

`game_api` 只通过这里造 AI。内置三种：
  · `rule`   本地规则机器人（无模型、零延迟，测试/离线默认）
  · `prompt` 现有提示词 AI（server.py 注册；仍走原来的 LlmAgent/模型池）
  · `http`   任意 HTTP AI 服务（agent_http.HttpPlayerAgent）

自定义 Python 插件：
  · 放 `backend/agents_plugins/my_agent.py`，实现 `agent_api.PlayerAgent`，
    并提供 `create_agent(seat, rng, level="", config=None)`；
  · 启动时设 `AI_PLAYER=agents_plugins.my_agent`（或 `包.模块:工厂函数`）；
  · 可选 `AI_PLAYER_CONFIG='{"foo": 1}'` 把私有配置传给工厂。

HTTP AI：
  · `AI_PLAYER=http`
  · `AI_PLAYER_HTTP_URL=http://127.0.0.1:9000/decide`
  · 可选 `AI_PLAYER_HTTP_KEY` / `AI_PLAYER_HTTP_TIMEOUT`

选中的名字是**进程级**的（换 AI 重启服务生效）；单个 Session 也可以传
`agent_name` 给 `agent_registry.create(...)`（API 预留）。
"""
from __future__ import annotations

import importlib
import inspect
import json
import os
from typing import Any, Callable, Dict, List, Optional

from agent_api import validate_agent

AgentFactory = Callable[..., Any]

_FACTORIES: Dict[str, AgentFactory] = {}
_LOADED_PLUGINS: Dict[str, AgentFactory] = {}
_DEFAULT_NAME = "rule"


def register(name: str, factory: AgentFactory) -> None:
    """登记一个 AI 工厂（同名覆盖，便于测试/热换）。"""
    key = str(name or "").strip()
    if not key:
        raise ValueError("AI 玩家名字不能为空")
    if not callable(factory):
        raise TypeError(f"AI 玩家工厂不可调用：{key}")
    _FACTORIES[key] = factory


def set_default(name: str) -> None:
    """没有设 `AI_PLAYER` 时用哪个（server.py 启动时设为 prompt）。"""
    global _DEFAULT_NAME
    _DEFAULT_NAME = str(name or "rule")


def default_name() -> str:
    return _DEFAULT_NAME


def current_name() -> str:
    """本进程当前选中的 AI（环境变量优先）。"""
    return (os.environ.get("AI_PLAYER") or "").strip() or _DEFAULT_NAME


def available() -> List[Dict[str, Any]]:
    """已登记的名字 + 当前选择（给 /rules / 配置台展示）。"""
    return [{"name": n, "current": n == current_name()}
            for n in sorted(_FACTORIES)]


def _env_config() -> Dict[str, Any]:
    raw = os.environ.get("AI_PLAYER_CONFIG", "").strip()
    if not raw:
        return {}
    try:
        cfg = json.loads(raw)
    except Exception as e:              # noqa: BLE001
        raise RuntimeError(f"AI_PLAYER_CONFIG 不是合法 JSON：{e}") from None
    if not isinstance(cfg, dict):
        raise RuntimeError("AI_PLAYER_CONFIG 必须是 JSON 对象")
    return cfg


def _http_config() -> Dict[str, Any]:
    cfg = dict(_env_config())
    cfg.setdefault("url", os.environ.get("AI_PLAYER_HTTP_URL", ""))
    cfg.setdefault("api_key", os.environ.get("AI_PLAYER_HTTP_KEY", ""))
    cfg.setdefault("timeout", os.environ.get("AI_PLAYER_HTTP_TIMEOUT", "20"))
    return cfg


def _rule_factory(seat: int, rng):
    from agents import RuleAgent
    return RuleAgent(seat, rng)


def _http_factory(seat: int, rng, level: str = "", config: Optional[dict] = None):
    from agent_http import HttpPlayerAgent
    cfg = dict(config or {})
    cfg.setdefault("url", os.environ.get("AI_PLAYER_HTTP_URL", ""))
    cfg.setdefault("api_key", os.environ.get("AI_PLAYER_HTTP_KEY", ""))
    cfg.setdefault("timeout", os.environ.get("AI_PLAYER_HTTP_TIMEOUT", "20"))
    headers = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else None
    return HttpPlayerAgent(
        seat, str(cfg.get("url") or ""),
        api_key=cfg.get("api_key") or None,
        timeout=float(cfg.get("timeout") or 20),
        headers=headers, level=level)


register("rule", _rule_factory)
register("http", _http_factory)


def _call_factory(factory: AgentFactory, seat: int, rng,
                  level: str, config: Dict[str, Any]) -> Any:
    """兼容旧 2 参工厂与新的 4 参插件工厂（不改函数、不做 try/except 掩错）。"""
    try:
        sig = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory(seat, rng)
    params = list(sig.parameters.values())
    if any(p.kind == p.VAR_KEYWORD for p in params):
        return factory(seat, rng, level=level, config=config)
    positional = [p for p in params
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    n = len(positional)
    if n >= 4:
        return factory(seat, rng, level, config)
    if n == 3:
        return factory(seat, rng, level)
    if n == 2:
        return factory(seat, rng)
    if n == 1:
        return factory(seat)
    return factory()


def instantiate(factory: AgentFactory, seat: int, rng,
                level: str = "") -> Any:
    """按工厂签名决定传几个参数（兼容旧 2 参工厂 / 新的 3 参）。

    `Session` 用这个调用 `AI_AGENT_FACTORY`，所以自定义工厂能拿到档位；
    只接受 `(seat, rng)` 的旧工厂行为不变。
    """
    try:
        sig = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory(seat, rng)
    params = list(sig.parameters.values())
    if any(p.kind == p.VAR_KEYWORD for p in params):
        return factory(seat, rng, level=level)
    positional = [p for p in params
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    n = len(positional)
    if n >= 3:
        return factory(seat, rng, level)
    if n == 2:
        return factory(seat, rng)
    if n == 1:
        return factory(seat)
    return factory()


def _load_plugin(spec: str) -> AgentFactory:
    """加载 `模块` 或 `模块:工厂`；裸模块名也会尝试 `agents_plugins.<模块>`。"""
    spec = str(spec or "").strip()
    if not spec:
        raise RuntimeError("AI 玩家名字为空")
    if spec in _LOADED_PLUGINS:
        return _LOADED_PLUGINS[spec]
    module_name, _, attr = spec.partition(":")
    candidates = [module_name]
    if "." not in module_name:
        candidates.append("agents_plugins." + module_name)
    last_err: Optional[BaseException] = None
    mod = None
    for name in candidates:
        try:
            mod = importlib.import_module(name)
            break
        except ModuleNotFoundError as e:
            last_err = e
            # 只有“模块本身不存在”才继续尝试下一个候选；模块内部 import 失败要原样报错
            if e.name != name:
                raise
    if mod is None:
        raise RuntimeError(f"找不到 AI 玩家插件：{spec}") from last_err
    factory = getattr(mod, attr or "create_agent", None)
    if not callable(factory):
        raise TypeError(f"AI 玩家插件 {spec} 缺少可调用的 create_agent")
    _LOADED_PLUGINS[spec] = factory
    return factory


def _resolve(name: Optional[str]) -> AgentFactory:
    key = str(name or current_name()).strip()
    if key in _FACTORIES:
        return _FACTORIES[key]
    # 允许直接写 Python 模块路径；加载成功后缓存到本次进程。
    factory = _load_plugin(key)
    _FACTORIES.setdefault(key, factory)
    return factory


def create(seat: int, rng, level: Optional[str] = None,
           name: Optional[str] = None) -> Any:
    """按当前选择（或显式 name）造一个 AI 玩家，并在装配时校验接口。

    兼容 `game_api.AI_AGENT_FACTORY` 的旧调用方式 `create(seat, rng)`。
    """
    key = str(name or current_name()).strip()
    factory = _resolve(key)
    cfg = _http_config() if key == "http" else _env_config()
    agent = _call_factory(factory, int(seat), rng, str(level or ""), cfg)
    agent = validate_agent(agent, origin=f"AI 玩家[{key}]")
    if not getattr(agent, "kind", None):
        try:
            agent.kind = key
        except Exception:          # noqa: BLE001
            pass
    return agent
