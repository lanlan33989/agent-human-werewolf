# -*- coding: utf-8 -*-
"""相位驱动器：状态机推进、夜间流程播报、AI 夜间动作编排、摘要任务。

2026-10-06 P2（拆 Session 上帝类）：方法**原样搬移**自 game_api.Session，
首参 `self` 即 Session 实例（保留原名以免机械搬写出错）——
由 Session 的同名薄委托调用。不改任何行为。
"""
import os
import re
import random
import threading
import time
from typing import Any, Dict, List, Optional

from agents import JUDGE_VOICE, Decision, extract_control, voice_for_personality
from engine import Phase
import agent_api

from speech_io import NIGHT_GAP
import speech_io
import night_script
from night_pre import PrePool, WAIT as _PRE_WAIT, GIVEUP as _PRE_GIVEUP

# 人类夜间操作倒计时（2026-10-06 用户定）：窗口秒数**只在 night_script 那张表里**
# （`window_of` / `window_for_acts` / `window_for_act`）。
# 🔴 2026-10-07 第三期：这里原来还有一份窗口表（`kill`/`*` 两个键的字典），
#    和剧本表里的 `WIN_*` 是**同一个数字的两份拷贝** —— 两份必然漂移，已删。
# 超时由 drive() 注入默认动作 —— 排队、播报、超时全在服务端同一处裁决，
# 前端只渲染 seconds_left，**不做任何裁决**（这是"播报与操作同步"的结构保证）。

# 2026-10-07 用户定稿：夜间剧本表（night_script.py）—— 节点固定节拍：
#  · 节点只按初始板子过滤；药已用/已死**不跳过**（防泄露，女巫没药也走满毒药问 15s）
#  · AI 决策异步化（第二期）：天黑即后台并发预跑（守卫/狼/预言家），
#    收割点按定稿（狼刀开始收[守卫,狼]，预言家结束收[女巫,预言家]），
#    超时未完成 ⇒ 结果丢弃、默认放弃（见 night_pre.PrePool）
#  · 狼刀人类未决策 → 跟随 AI 狼（无脑跟随不触发 LLM）；全没操作 → 空刀
#  · 遗言接口：night_script.on_executed（占位）
ENABLE_DAY_PLANS = os.environ.get("DAY_PLANS", "0") == "1"  # (P2 随驱动器搬来；与 game_api 各自读 env，值一致)

import experience
import steps


# ================================================================ AI 决策后台预跑（第二期）
#
# 为什么：一次 AI 决策 = 一次 LLM（2~3s）。旧路径是"窗口开始触发、drive 预算内同步跑"，
# 一夜 = 狼刀 + 验人 + 用药 + 守人串行好几秒。用户定稿要的是**天黑即并发预跑**。
#
# 关键：**计算与写入解耦** —— 预跑线程只调 Agent（拿快照 view + speech 拷贝），
# 绝不碰引擎；结果由驱动器在收割点取出来，**在锁内**写进引擎。
# 本地规则 Agent（`prefetch=False`）不预跑：它零延迟，同步算就等于预跑（也让测试保持确定性）。

def _pre_kick(self, seat: int, kind: str, window: float) -> bool:
    """给一个 AI 提交一条后台决策（只在有真模型时）。"""
    pre = getattr(self, "_pre", None)
    ag = self.agents.get(seat)
    if pre is None or ag is None:
        return False
    if not agent_api.prefetches(ag):
        return False                       # 本地 Agent：不算延迟，同步即可
    view = self.game.get_view_for(seat)    # 快照（get_view_for 的返回值）
    speech = list(self.speech)             # 快照（拷贝）
    if kind == "investigate":
        fn = lambda: ag.act_on_target(view, speech, kind)      # noqa: E731
    elif kind == "heal":
        fn = lambda: ag.decide_yes(view, speech, kind)         # noqa: E731
    else:
        fn = lambda: ag.decide_target(view, speech, kind)      # noqa: E731
    win = night_script.window_for_act(kind, _table_size(self))   # 窗口只认剧本表
    if window:
        win = float(window)
    return pre.submit(seat, kind, fn, win)


def _pump_night_pre(self) -> None:
    """入夜（或换夜）时把该预跑的 AI 决策一次性发出去。

    顺序：守卫 → 狼 → 预言家（互不依赖，所以"安全顺序"= 可以同时跑）。
    女巫**不能**此刻跑：她的决策依赖"今晚谁被刀"，等刀口定下来（`_pump_witch_pre`）。
    """
    g = self.game
    if g.phase is not Phase.NIGHT:
        return
    if getattr(self, "_pre_round", None) != g.round:
        self._pre_round = g.round
        pre = getattr(self, "_pre", None)
        if pre is not None:
            pre.discard_all()              # 上一夜的残余一律作废
        self._pre = PrePool()
    ai = [p for p in g.players if p.kind == "ai" and p.alive]
    for p in ai:
        if p.role.mech == "guard":
            _pre_kick(self, p.seat, "guard", 0)
        if p.role.is_wolf:
            _pre_kick(self, p.seat, "kill", 0)
        if p.role.mech == "seer":
            _pre_kick(self, p.seat, "investigate", 0)


def _pump_witch_pre(self) -> None:
    """刀口定下来之后才给 AI 女巫预跑（她要看刀口）—— 解药问 yes、毒药问 target。"""
    g = self.game
    pre = getattr(self, "_pre", None)
    if pre is None or g.night.get("witch_asked"):
        return
    if g.knife_target() is None:
        return
    for p in g.players:
        if p.kind != "ai" or p.role.mech != "witch" or not p.alive:
            continue
        potions = g.private[p.seat].potions
        if potions["heal"]:
            _pre_kick(self, p.seat, "heal", 0)
        if potions["poison"]:
            _pre_kick(self, p.seat, "poison", 0)


# ================================================================ 夜间节点时钟（第三期：窗口节拍）
#
# 定稿（逐字）：每个角色段都是
#   【播报】XX请睁眼 →（念完 +2 秒）开始倒计时 W 秒 → 窗口结束的**同时**
#   面板消失 + **同时【播报】XX请闭眼** → 再等 3 秒 → 下一个节点的开眼句。
# 所以播报**不能**入夜时一次发完，必须按窗口增量补播：
#   · 节点开始 → 播 open 句；窗口结束 → 播 close 句 + 开下一个节点。
#   · 窗口结束的判据 = base + W，base = max(节点 open 发出时刻, 该节点人类的 arm 时刻)。
#     人类 arm 由前端在"那句念完 +2 秒"时 POST /arm 通知（服务端不知道播报进度）；
#     页面失联 30 秒没 arm 就强制起算（宁可空刀也不能整局卡死）。
#   · **没有人类参与的节点也走满窗口**（定稿：读秒不可跳过、固定节拍防泄露）。
#   · 全部节点走完之前，夜**不许结算** —— 否则先落定的一步会把后面的窗口截掉
#     （老实现是自由的：AI 秒刀后同一拍就能天亮）。
#
# 状态（都在 Session 上，随夜/随节点重置）：`_nn_round/_nn_nodes/_nn_i/_nn_at/_nn_hard`。

def _nn_cur(self) -> Optional[str]:
    """当前节点 id（None = 今夜还没开 / 已走完）。"""
    i = getattr(self, "_nn_i", -1)
    nodes = getattr(self, "_nn_nodes", None) or []
    if 0 <= i < len(nodes):
        return nodes[i]["id"]
    return None


def _nn_humans_of(self, node_id: str) -> List[int]:
    """这个节点上还挂着的人类座位。

    判据是"待办里含**本节点的动作**"（不是"待办所属节点 == 本节点"）——
    女巫没答解药时她的待办是 `[heal, poison, pass]`（属 witch_heal），
    但毒药窗口到点时也得能把她收口；`confirm` 跟着 `kill` 走，所以狼也收得到。
    """
    g = self.game
    na = set(night_script.acts_of(node_id))
    if not na:
        return []
    out: List[int] = []
    for p in g.players:
        if p.kind != "human" or not p.alive:
            continue
        acts = g.actions_for(p.seat)
        if not acts:
            continue
        if set(acts) & na:
            out.append(p.seat)
        elif acts == ["noop"] and night_script.accepts_noop(node_id):
            # 女巫的占位待办也归她这两个窗口（否则没人 arm、面板也没倒计时）
            out.append(p.seat)
    return out


def _nn_ready_mono(self, node_id: str) -> Optional[float]:
    """估算「本节点那句播完 + 2 秒」的时刻（**monotonic**）。

    🔴 2026-10-22 v4（参考队友局域网版架构，源码存 `_teammate_ref/`）：
    他们的状态机只认「phase + deadline」，客户端拿 deadline 自己渲染倒计时，
    **根本没有"前端说播完了才起算"这条链** —— 我们这几天修的 arm 兜底
    v2/v3、stall 放行、过期闸，全都是这条链上的补丁。
    v4 把"起算权"收回服务端：timeline 里每句都有 at/delay/文本，服务端自己
    按**本地合成口径**（rate 0.98 的中文 ≈ 每 3.4 字 1 秒 + 0.5s 起步）模拟
    客户端的逐句播放，推到本节点那句念完，再 +2s（用户定稿口径）。
      · 估算 ≤ 真实（音频慢/云 TTS 卡）：客户端 arm（真实念完）会把窗口
        往后延 —— `max(est, armed)`，谁晚听谁的；
      · 估算 ≥ 真实（本地合成正常）：面板与倒计时按估算同弹出，满窗起走。
    返回 None = 时间线里找不到该节点（老对局/无播报句），调用方自行兜底。
    """
    tl = self.timeline or []
    # 🔴 2026-10-30 第二起（用户实机："白天放逐投票后，法官喊完『第二夜，天黑请闭眼』
    #    之前，狼人界面就已经跳出来、倒计时还在走"）：
    #    这里原来是从**头**找第一条 `node == node_id` 的句子 —— 而第二夜起，
    #    第一夜的同名节点（"狼人请睁眼…"）永远排在前面 ⇒ 找到的是**上一夜**
    #    那条，`_queue_end_mono` 于是返回一个**已经过去**的时刻 ⇒
    #    `started` 立刻为真、倒计时从节点一开就跑满。第一夜正常、第二夜必现，
    #    与用户的现象逐字吻合。
    #    现在从**本节点开启的位置**（`_nn_tl0`，`_nn_open` 记的 timeline 长度）
    #    往后找；找不到（`seer_result` 的「他是这个」是在确认那一刻提前播的，
    #    位于节点开启之前）再退到"从后往前取最近一条"。
    _from = getattr(self, "_nn_tl0", 0) or 0
    idx = next((i for i in range(_from, len(tl)) if tl[i].get("node") == node_id), -1)
    if idx < 0:
        idx = next((i for i in range(len(tl) - 1, -1, -1)
                    if tl[i].get("node") == node_id), -1)
    if idx < 0:
        return None
    # ⚠️ 估算的每个成分（留白/字数时长/+2s 尾巴）都按 win_scale 缩放：
    #    测试把窗口缩到 2% 时没有真实语音，播报节奏必须跟着缩，
    #    否则"测试无客户端 → est 拖 3s/句 → 短跑测试直接超预算"（实测踩坑）。
    _sc = night_script.win_scale()
    # 🔴 2026-10-23 实机修复（用户："狼队、女巫毒药面板都没弹出"）：
    #    回溯累加只统计**夜间剧本句**（带 `node` 字段的）—— timeline 里还躺着
    #    上一个白天的玩家长发言（几百字/句，按 3.4 字/秒一算单句就虚增几十秒），
    #    把起算时刻推到一分钟后 ⇒ 面板/倒计时全被拖死。
    #    白天句不进夜间播报队列；万一真有队列积压（上一节点的闭眼句还没念完），
    #    它带 node，串行累加照样会算进去，客户端 arm（真实念完）再兜一层。
    # ★ 2026-10-29（用户定：「等法官念完投票结果和出局信息 → 喊完『天黑请闭眼』
    #   才进夜间页面」）：上面那条"只统计带 node 的句"**跳过头了** ——
    #   投票结果 / 出局信息 / 天黑请闭眼前面的死讯全都是 `engine.log()` 的产物
    #   （`t == "sys"`、**没有 node 字段**），却被当成"不在夜间队列里"直接跳过。
    #   后果：白天那几句还在播，守卫面板就已经弹出来了。
    #   现在把**法官句（t == "sys"）**也算进串行累加：它们短（十几字），
    #   而且 `max(t, start)` 会自动把"客户端积压"这一段如实并进估计值
    #   ⇒ 面板、读秒、播报三者仍然同拍，只是那一拍真的挪到了「天黑请闭眼」念完之后。
    #   ⚠️ **玩家发言（t == "say"）必须继续跳过**：那是几百字的正文，一句就虚增
    #      几十秒；而且白天的发言时长由驱动器的定时器裁决，跟客户端队列不同步，
    #      把积压串进来会把起算点推到一分钟后（2026-10-23 实机事故，见上）。
    _end = _queue_end_mono(self, idx)
    if _end is None:
        return None
    # ★ 2026-10-30：**不许早于本节点开启的时刻**。节点还没开就不可能"念完"——
    #   没有这一刀的话，任何"找错那一夜的句子"都会返回一个过去的时刻，
    #   `started` 立刻为真、倒计时当场从满窗起走（用户实机：第二夜狼人面板
    #   抢在「天黑请闭眼」之前弹出）。这是最后一道闸，代价为零。
    #   ⚠️ `_nn_at` 只有真 Session 才有（测试用 SimpleNamespace 造 timeline 时没有）——
    #      拿 0.0 当默认值会把墙上时间换算出来的负数夹成 0，口径就废了。
    _at = getattr(self, "_nn_at", None) or 0.0
    return max(_end, _at) if _at else _end


def _line_of_node(self, node_id: str) -> int:
    """**本夜**最后一次播到该节点的句子下标（-1 = 本夜还没播到）。

    为什么需要它：时间线是**整局**的，同名节点每夜都会再出现一次。
    "从后往前取最近一条"能对上大多数场景，但"本夜还没到这一节"时
    （比如第二夜刚验完人、`seer_close` 还没产生）会退化成**上一夜**的下标
    —— 前端拿它做"念完了没有"的比较，就会一直判成"早念完了"。
    这里用 `_night_tl0`（本夜起点）把搜索范围钉死。
    """
    tl = self.timeline or []
    start = int(getattr(self, "_night_tl0", 0) or 0)
    for i in range(len(tl) - 1, start - 1, -1):
        if tl[i].get("node") == node_id:
            return i
    return -1


def _queue_end_mono(self, idx: int, start: int = 0,
                    include_say: bool = False) -> Optional[float]:
    """timeline 第 `idx` 句**念完**的时刻（**monotonic**）。

    串行累加口径（夜间面板与白天发言共用同一份，绝不各写一套）：
      · 参与累加的：夜间剧本句（带 `node`）+ 法官句（`t == "sys"`）
      · `say` 默认**跳过** —— 白天几十句 AI 发言按合成口径累加能虚增一分多钟，
        夜间面板会被全部推后（2026-10-23 实机事故；2026-10-30 又复现一次：
        第二夜验人节点的 est 被推到 ~96 秒后、15 秒窗口整窗不弹）。
      · 只有**紧邻本次起算段**的 say 才计入（`include_say=True`，由
        `_speech_ready_mono` 从上一句「请发言/请留遗言」开始算）——
        这样「5 号遗言还在念、1 号麦克风已经开了」才能被挡住。
      · `max(t, start)` 把"客户端积压"如实并进来 —— 上一句没念完不能开下一句
      · 每句时长 = `0.5 + 字数/3.4`（rate 0.98 的中文本地合成口径）
      · 全部按 `win_scale` 缩放（测试缩窗时没有真实语音，节奏必须跟着缩）

    ★ 2026-10-30：从 `_nn_ready_mono` 里抽出来的。用户实机报
      「夜间还没结束就显示 4 号正在发言、倒计时还在减」——
      根因是**发言的 120 秒从"驱动推进到 DISCUSS 那一拍"起算**，
      而那一刻法官还在念「天亮了…昨夜 X 出局…4号请发言」。
      现在 `_sp_state` 也调这个函数，面板/读秒/播报同拍。
    """
    tl = self.timeline or []
    if idx < 0 or idx >= len(tl):
        return None
    _sc = night_script.win_scale()
    t = None
    start = max(0, min(int(start), idx))
    for j in range(start, idx + 1):
        x = tl[j]
        _t = x.get("t")
        if "node" not in x and _t not in ("sys", "say"):
            continue                  # 私有记录：不在法官播报队列里
        if _t == "say" and not include_say:
            continue
        at = (x.get("at") or x.get("ts") or 0.0) + _sc * (x.get("delay") or 0.0)
        if t is not None and t > at:
            at = t                    # 队列串行：上一句没念完不能开下一句
        if _t == "say":
            # ★ 2026-10-30（用户实机：5 号发遗言时圆盘显示 1 号发言、读秒在走）：
            #   **紧邻起算段的 say 也占队列**。人类的话客户端只停 0.4s（不复述），
            #   AI 的话按合成口径估时长。
            _seat = x.get("seat")
            _human = False
            try:
                _human = (_seat is not None
                          and self.game.player(int(_seat)).kind == "human")
            except Exception:          # noqa: BLE001  （老时间线条目没有 seat）
                _human = False
            _dur = 0.4 if _human else (0.5 + len(x.get("s") or "") / 3.4)
            t = at + (_dur if _human else _sc * _dur)
        else:
            t = at + _sc * (0.5 + len(x.get("s") or "") / 3.4)
    if t is None:
        return None
    # ★ 2026-10-29（用户定：「喊完XX请睁眼后**立即**弹出窗口」）：
    #   尾巴的 +2 秒去掉了 —— 那一截是 2026-10-06 "播报最后一个字后 2 秒起算"
    #   的旧口径，用户实机的观感就是"念完了面板还要愣两秒才出来"。
    #   现在起算点 = 那句**念完**的那一刻，面板、读秒、播报三者同拍。
    return time.monotonic() + (t - time.time())            # 墙钟 → monotonic


def _speech_ready_mono(self, kind: str, seat: int) -> Optional[float]:
    """「N 号请发言」/「N 号请留遗言」那句**念完**的时刻（monotonic）。

    找不到那条播报（老对局 / 语音关闭 / AI 发言没有开场句）时返回 None，
    调用方按"立刻开始"处理 —— 宁可早，不可把人的麦锁住。

    🔴 2026-10-30（用户实机："法官报天亮了之前，圆盘就显示 4 号正在发言、读秒还在掉"）：
       **绝不在这里夹"最多只等本句时长"的上限**。上一版为了防"积压时干等十几秒"，
       把结果夹成 `now + 本句时长`；而死者遗言的真实队列是
       「天亮了」+「昨夜 X 出局」+「4号请留遗言」三句串行 ⇒ 夹完 2 秒就判"念完了"，
       面板/大圆于是抢在法官报天亮之前亮起。法官**真的在念**，就该等它念完 ——
       队列末尾（`_queue_end_mono`）是唯一正确的口径，积压不是异常而是正常的播报排队。

    ⚠️ 从后往前找：同一个座位在一轮里可能说两次（平票加时），
       要找的是**刚刚这一条**，不是第一轮那条。
    """
    say = f"{seat + 1}号请留遗言" if kind == "lastword" else f"{seat + 1}号请发言"
    tl = self.timeline or []
    for i in range(len(tl) - 1, -1, -1):
        x = tl[i]
        if x.get("t") == "sys" and (x.get("s") or "") == say:
            # ★ 2026-10-30 第二修：只从**上一句「请发言/请留遗言」**开始累加。
            #   从 0 开始会把一整天的 AI 发言（每句十几秒）全算进来 ——
            #   轮到人类时 est 已被推到一分钟后，麦克风与读秒永远不开始。
            #   从上一句开场白起算，恰好覆盖「5 号遗言还在念 → 1 号请发言」
            #   这一个队列段（say 紧跟在遗言开场白之后）。
            _start = 0
            for j in range(i - 1, -1, -1):
                y = tl[j]
                _s = y.get("s") or ""
                if (y.get("t") == "sys"
                        and (_s.endswith("请发言") or _s.endswith("请留遗言"))):
                    _start = j
                    break
            return _queue_end_mono(self, i, start=_start, include_say=True)
    return None


# ================================================================ 白天/夜间交替门
# 2026-10-31 用户定：「白天和夜间是交替进行，不能并行」。
# 服务端推进本身不等播报（见 `_queue_end_mono` 的说明），但**翻相位**必须等
# 客户端真把上一相位的最后一句念完 —— 否则白天遗言还在播、狼人面板已经弹出，
# 两天的流程在听感上撞在一起。前端每次 /public 在 X-Played 头里报「已播完的
# 时间线行数」；这里只在两处拦：入夜前、天亮结算前。
#   · 老前端 / 无头测试不上报 ⇒ 直接放行（保持旧行为，不拖慢测试）
#   · 客户端 3 秒没来轮询（关页 / 切走）⇒ 放行，避免整局卡死
#   · 上报卡住（TTS 悬挂）⇒ 只有**游标停在当前行不动**才超时兜底；
#     游标每前进一行都会重新计时（遗言/AI 发言再长也先等它念完）
GATE_POLL_FRESH = 3.0


def _phase_audio_done(self) -> bool:
    """上一相位的播报是不是**真的播完**了（翻相位前的闸）。"""
    if not getattr(self, "client_seen", False):
        return True                        # 老前端 / 无头测试：没有回执链
    if time.monotonic() - getattr(self, "client_poll_at", 0.0) > GATE_POLL_FRESH:
        self._phase_gate = None
        return True                        # 页面关了 / 切走了：不能把整局卡死
    need = len(self.timeline)
    cp = int(getattr(self, "client_played", -1))
    if cp >= need:
        self._phase_gate = None
        return True
    now = time.monotonic()
    gate = getattr(self, "_phase_gate", None)
    if not gate or gate.get("need") != need or gate.get("cp") != cp:
        # ★ 2026-11-02（用户："遗言没结束就进黑夜"）：超时只兜**卡死**，
        #   不兜"这一句本来就长"—— 游标每前进一行就重新计时；正在播的那一行
        #   按它的应播时长（×2 + 15s）给上限，遗言/AI 发言再长也先等它念完。
        tl = self.timeline or []
        cur = tl[cp] if 0 <= cp < len(tl) else (tl[-1] if tl else None)
        _line = _line_play_secs(self, cur) if cur else 0.0
        gate = {"need": need, "cp": cp, "at": now,
                "deadline": now + min(180.0, max(20.0, _line * 2.0 + 15.0))}
        self._phase_gate = gate
    if now >= gate["deadline"]:
        self._phase_gate = None
        return True
    return False


# ★ 2026-11-02（用户实机："遗言还未结束，狼人刀人窗口就出来了"）：
#   夜间面板的 `started` 以前是**估算**（本节点那句念完的时刻）——
#   估算只看服务端产句时刻，不知道客户端前面还压着多长的遗言/发言；
#   于是"狼人请睁眼"还没念到，窗口就已经弹出来。现在有回执时只认
#   **客户端真的播完本节点的睁眼句**；只有回执卡死（或页面失联）才兜底。
NIGHT_QUEUE_DEAD_GRACE = 60.0


def _nn_queue_behind(self, cp: int) -> bool:
    """回执游标是不是一直没走到本节点的「XX请睁眼」。"""
    seen = getattr(self, "_nn_behind", None)
    if not seen or seen[0] != cp:
        self._nn_behind = (cp, time.monotonic())
        return False
    return (time.monotonic() - seen[1]
            > night_script._scaled(NIGHT_QUEUE_DEAD_GRACE))


def _nn_line_stalled(self, idx: int) -> bool:
    """游标已经停在「XX请睁眼」这一行，且停得远超它应播的时长。"""
    cp = int(getattr(self, "client_played", -1))
    seen = getattr(self, "_nn_cursor", None)
    if not seen or seen[0] != cp:
        self._nn_cursor = (cp, time.monotonic())
        return False
    tl = self.timeline or []
    if idx < 0 or idx >= len(tl):
        return False
    return (time.monotonic() - seen[1]
            > _line_play_secs(self, tl[idx])
            + night_script._scaled(SPEECH_CURSOR_GRACE))


def _nn_audio_done(self, node_id: str,
                   panel_line: Optional[int] = None) -> bool:
    """客户端是不是**真的播完**了本节点的「XX请睁眼」这一句。

    旧实现（`_nn_ready_mono`）是纯估算：它不知道客户端队列里还压着
    上一段遗言 / AI 发言，于是常常在"狼人请睁眼"还没念到时就把 `started`
    置真 —— 用户看到的就是"遗言还没完，狼刀窗口先出来了"。
    现在：
      · 有回执（新页面）：游标必须越过本节点那一行；停在那一行时按
        「该行时长 + 宽限」判 TTS 卡死；停在**更早**的行时最多等
        `NIGHT_QUEUE_DEAD_GRACE`（队列真死了才放行，放行后仍从满窗起算）。
      · 页面失联 / 老前端：保持原来的估算/立即行为，绝不把局卡死。
    """
    if not getattr(self, "client_seen", False):
        return True                    # 老前端 / 无头测试：沿用估算
    if time.monotonic() - getattr(self, "client_poll_at", 0.0) > GATE_POLL_FRESH:
        self._nn_cursor = None
        self._nn_behind = None
        return True                    # 页面关了 / 切走：不能锁死
    idx = (panel_line if panel_line is not None
           else _line_of_node(self, node_id))
    if idx < 0:
        return True                    # 没有睁眼句（老数据）：按立刻开始
    cp = int(getattr(self, "client_played", -1))
    if cp > idx:
        self._nn_cursor = None
        self._nn_behind = None
        return True                    # 睁眼句已经播完
    if cp < idx:
        self._nn_cursor = None
        if not _nn_queue_behind(self, cp):
            return False
        if getattr(self, "_nn_gate_late_node", None) != node_id:
            self._nn_gate_late_node = node_id
            print("[night] 队列未走到 %s 的睁眼句（client_played=%s < %s），"
                  "按卡死放行、从满窗起算" % (node_id, cp, idx), flush=True)
        return True
    self._nn_behind = None
    if not _nn_line_stalled(self, idx):
        return False
    if getattr(self, "_nn_gate_late_node", None) != node_id:
        self._nn_gate_late_node = node_id
        print("[night] 睁眼句播报卡住（client_played=%s），按已念完起算"
              % cp, flush=True)
    return True


def _table_size(self) -> int:
    """这一桌多少人（狼刀窗口按人数算：6→30s / 9→60s / 12→90s）。

    只读 `game.players`，不缓存 —— 人数在一局里不会变，但缓存一个
    "开局人数" 会让测试里临时拼的小局算错档位。
    """
    return len(getattr(self.game, "players", []) or [])


def _nn_deadline(self, node_id: str) -> float:
    """窗口结束时刻（monotonic 时间戳）。

    🔴 2026-10-07 第六起（用户实机："人狼操作面板未出现，AI 狼的决策直接作为了
    最终决策"）：**没 arm 时不许按 `open + 窗口` 到点收人** —— 那等于"面板没出来
    ⇒ 人类一次都没动 ⇒ 到点注入默认（狼刀 = 跟随 AI 狼）"。
    没有 arm 就把窗口**往后推半个窗口**再起算 ⇒ 不变式：**人类永远拿得到一个整窗**。

    ⚠️ 这条保证必须写在**这里**（只要看"armed 有没有"），不能写成"计数器攒够 N 秒"
    —— 那个计数会被 `pending` 在 `working`/`human_night` 之间来回切反复清零，
    实测**时灵时不灵**（预言家段生效、狼/女巫段不生效，正是这个原因）。

    ★ 2026-11-01（用户实机：语音关闭时四个窗口读成 42/22/23/16 秒）：
      窗口必须从**面板第一次可见**的那一刻起算，且只走满 W 秒。以前 base 取
      `max(节点开始, 播报估算)` —— 语音关闭时前端节点一开就 arm（面板立刻出现），
      而 base 仍钉在"法官念完那句"的估算上 ⇒ 读秒里白塞十几秒播报时长。
      现在 arm 与播报估算**谁先到谁起算**（= 窗口最早可显示的时刻），真正的
      锚点在 `now_state()` 第一次报告 `started` 时钉死（`_nn_pin_window`）：
      那一刻前端才拿得到面板，读秒从满窗 W 起走。
      · 锚点一旦钉死，之后迟到的 arm / 估算都不再改口径（读秒不回涨）；
      · 客户端一直不轮询（面板从没显示）⇒ 用这里的**临时 deadline** 收口，
        人类仍拿得到一整窗（`min(est, arm) + W`），不会整夜卡死。
    """
    win = night_script.window_of(node_id, _table_size(self))
    if getattr(self, "_nn_anchor_node", None) == node_id:
        anchor = getattr(self, "_nn_anchor", None)
        if anchor is not None:
            return anchor + win
    base = self._nn_at
    if getattr(self, "_nn_need_arm", False):
        est = _nn_ready_mono(self, node_id)
        armed = getattr(self, "human_wait_since", None)
        _starts = [x for x in (est, armed) if x is not None]
        if not _starts:
            base = base + win * 0.5     # 老对局 / 无播报：退回旧的半窗兜底
        else:
            base = max(base, min(_starts))
    return base + win


def _nn_pin_window(self, node_id: str) -> None:
    """钉死窗口锚点：`now_state()` 第一次报告 `started` 时调用。

    ★ 2026-11-01：arm（语音关时几乎立刻到）/ 播报估算先到，但**面板还没渲染**；
    若从 arm 起算，玩家看到的满窗会少掉一个轮询间隔（实测 29.1/30）。
    现在把锚点定在"服务端第一次告诉客户端窗口已开始"的这一拍 —— 前端拿到的
    第一份 `until_left` 就是满窗 W，面板可见时长也是 W。只对需要人类操作的
    节点生效（纯 AI 节点走固定窗口，不受轮询影响）。
    """
    if (getattr(self, "_nn_anchor_node", None) == node_id
            and getattr(self, "_nn_anchor", None) is not None):
        return
    # `now_state()` 的 wheel 分支已经确认"这一节有人要点"—— 就算 `_nn_need_arm`
    # 因为待办晚出现还没升级，也按"要人类操作"处理（否则首拍会少掉一点窗口）。
    self._nn_need_arm = True
    self._nn_anchor_node = node_id
    self._nn_anchor = time.monotonic()


def _already_answered(self, seat: int, node_id: Optional[str]) -> bool:
    """这个人是不是在**本节点**上已经表过态了（2026-10-29 窗口内可改）。

    用途只有一个：`_inject_default` 到点注入默认动作时**别把他改过的选择盖掉**。
    以前守卫/女巫/预言家"点了就从待办消失"，到点注入根本不会命中；
    现在窗口内一直可改，"到点注入"就有了覆盖用户选择的风险 —— 必须拦。
    """
    n = self.game.night
    act = night_script.action_of(node_id)
    if act == "kill":
        return seat in (n.get("wolf_points") or {})
    if act == "guard":
        return bool(n.get("guard_asked"))
    if act == "heal":
        return bool(n.get("heal_picked"))
    if act == "poison":
        return bool(n.get("poison_picked"))
    if act == "investigate":
        return n.get("investigate") is not None
    return False


def _inject_default(self, seat: int, acts: List[str],
                    node_id: Optional[str] = None) -> None:
    """到点未操作 ⇒ 注入默认动作（用户定）。**必须在 self.lock 内调用**。

    🔴 2026-10-08 表化①（用户定的「alarm 架构」）：**注入什么由剧本表的
    `default` 列说了算**，不再按 acts 猜 —— 第四起事故（解药到点注入 pass
    把毒药那一问掐死）的案发地就是原来那串分支。现在只有三种：
      · 'pass'        → 放弃（守卫 / 女巫毒药 / 预言家；猎人开枪兜底同此）
      · 'follow_kill' → 狼刀跟随任何已点过的狼（人/AI 都算），全没点过才空刀
      · None          → **什么都不注入**（女巫解药那一屏 —— 无论有没有刀口：
        注入 pass 会把毒药那一问掐死；解药的默认本来就是"不用"，引擎只认显式 heal）
    """
    if not acts or acts == ["noop"]:
        return          # noop 占位 = 没有可决策的东西（前端照常走满窗口，这里什么都不注入）
    # ★ 2026-10-29：他已经选过了 ⇒ 绝不注入（到点注入的意义是"什么都没做的兜底"，
    #   不是"把最后一秒改过的选择盖回去"）。
    if _already_answered(self, seat, node_id):
        return
    dflt = night_script.default_of(node_id)
    if dflt is None:
        return
    try:
        if dflt == "follow_kill":
            # 🔴 第八起（"轮到女巫显示无人被刀"）：到点默认**绝不注入空刀** ——
            #    跟**任何一只已经点过的狼**（人 / AI 都算，按座位序取第一个），
            #    用**它点的目标**、跳过空刀提议（-1）；真的谁都没点过才 -1。
            g = self.game
            pts = g.night.get("wolf_points") or {}
            # ★ 2026-10-30（用户定「真人选5号、AI 都选6号 ⇒ 刀5号」）：
            #   真人狼**整窗没点**就是"没表态"，绝不替他点刀。
            #   以前这里给他注入"跟随第一只已点的狼"，等于**伪造真人意志** ——
            #   新规则下"真人表态即定刀"，这一注入会让 AFK 的真人把 AI 的刀口
            #   抢成自己的（而且只跟随座位序第一只狼，未必是 AI 的多数）。
            #   未表态 ⇒ 结算时回落到 AI 多数决（`engine._settle_wolf_kill` ②）。
            if g.player(seat).kind != "ai":
                g.note(f"{seat + 1}号（真人狼）整窗没表态，刀口交给 AI 多数决。")
                return
            follow = None
            for pp in g.players:
                _is_wolf = getattr(pp.role, "is_wolf", None)
                if _is_wolf is None:               # 测试替身只给了 value
                    _is_wolf = str(getattr(pp.role, "value", pp.role)) == "wolf"
                if _is_wolf and pts.get(pp.seat) not in (None, -1):
                    follow = pts[pp.seat]
                    break
            self._act_locked(seat, "kill", follow if follow is not None else -1, None)
            if "confirm" in g.actions_for(seat):
                self._act_locked(seat, "confirm", None, None)
            return
        self._act_locked(seat, "pass", None, None)
    except Exception as e:                      # noqa: BLE001
        # 注入失败必须留痕（静默降级会让"到点没反应"变成查不出的谜）
        print(f"[night] 到点注入默认动作失败 seat={seat} acts={acts}：{e}", flush=True)


def _close_say_secs(nd: Dict) -> float:
    """闭眼句念完要多久（秒，已按 `win_scale` 缩放）。没有闭眼句 = 0。

    用它当"节点推进的延迟"：面板要活到这句话念完（2026-10-29 用户定），
    所以节点不能一关就跳。估算口径与 `_nn_ready_mono` 同源（0.5s 起步 + 3.4 字/秒），
    别再立第二个数字。
    """
    s = nd.get("close") or ""
    if not s:
        return 0.0
    return night_script._scaled(0.5 + len(s) / 3.4)


def _nn_open(self, i: int) -> None:
    """开一个节点：播 open 句 + 记窗口起点 + 收 `harvest_start` 的决策。"""
    nd = self._nn_nodes[i]
    nid = nd["id"]
    self._nn_i = i
    self._nn_at = time.monotonic()
    # ★ 2026-11-01：窗口锚点随节点重置 —— 面板第一次可见时钉死（见 `_nn_deadline`）。
    self._nn_anchor = None
    self._nn_anchor_node = None
    # ★ 2026-10-30：记下"本节点在 timeline 里从哪一条开始"—— `_nn_ready_mono`
    #   靠它区分**这一夜**的同名节点和上一夜的（否则第二夜起 started 会立刻为真）。
    self._nn_tl0 = len(self.timeline)
    # ★ 2026-10-29（用户定：「执行顺序与播报顺序一致」+ 窗口内可改）：
    #   把"现在问的是哪一问"写给引擎。引擎没有时钟、也不该有时钟，
    #   但它必须知道当前是解药窗口还是毒药窗口 —— 以前用一个 witch_asked
    #   糊两问，结果是用了解药就再也不会毒人。
    self.game.night["stage"] = nid
    # 节点动作（heal/poison/...）：引擎按它区分女巫两问 —— 节点 id 可以改名，
    # 动作语义不变（配置驱动）。
    self.game.night["stage_action"] = nd.get("action")
    self._nn_closing = None
    self._nn_need_arm = bool(_nn_humans_of(self, nid))
    self._nn_tick15 = False                  # 每个节点重置「还剩15秒」只喊一次
    self.human_wait_since = None            # 换节点 ⇒ 换窗口：旧 arm 一律作废
    self.human_wait_pending_since = None
    self._nn_cursor = None                  # 换节点：回执卡死探测从头计时
    self._nn_behind = None
    self._nn_gate_late_node = None
    if nd.get("say"):
        # ★ 2026-10-29：预言家确认的那一刻已经念过「他是这个」了 —— 这个节点
        #   再念一遍就是全场听两次。节点本身照旧留着走它的 3 秒留白。
        _already = (nid == "seer_result"
                    and self.game.night.get("seer_result_spoken"))
        # `at` = 这一行**产生**的时刻（墙上时间）—— 定稿的验收标准是
        # "闭眼句必须在倒计时归零之后才念出来"，能不能验收就看它能不能被量出来。
        if not _already:
            self.timeline.append({"t": "sys", "s": nd["say"], "voice": JUDGE_VOICE,
                                  "delay": nd.get("gap") or 0,
                                  "stage": night_script.stage_of(nid),
                                  "node": nid, "at": time.time()})
            # 🔴 2026-10-31（用户："验人窗口一闪而过"）：这一句已由**节点**念掉 ⇒ 记旗。
            #   否则真人晚一步点确认（窗口已关、这句已进队列）还会再追一句
            #   「他是这个」，而且排在「预言家请闭眼」之后 —— 结果屏等的就是闭眼句，
            #   于是刚摊开就被收掉，还多听一句重复播报。
            if nid == "seer_result":
                self.game.night["seer_result_spoken"] = True
    for kind in (nd.get("harvest_start") or ()):
        self._nn_hard.add(kind)             # 定稿：狼刀节点**开始**收 [守卫, 狼]


def _nn_close(self, nd: Dict) -> None:
    """结算一个节点：注入人类默认动作 → 播 close 句 → 收 `harvest_end`。

    🔴 2026-10-07 真机事故修复：注入默认动作走的是 `_act_locked`，而它内部会**回调
    `auto_advance`** ⇒ 又进 `_advance_night` ⇒ 又进本时钟 ⇒ 又"到点"收口同一个节点
    ⇒ **无限递归**（实测 124 层）。每一层解栈时都往 timeline 补一句「狼人请闭眼」
    ⇒ 真人那局听见的就是"狼人请闭眼穿插在很多节点里重复播报"，而且那堆句子把前端
    播报队列灌满 ⇒ 门控（念到该角色那句才放行面板）永远轮不到 ⇒ 人类（狼）面板
    不弹、也没读秒。
    ⇒ 注入期间立 `_nn_injecting` 旗，内层的 `_night_clock` 直接返回（不拨钟、不收口）。
    """
    nid = nd["id"]
    self._nn_injecting = True
    try:
        for seat in _nn_humans_of(self, nid):
            _inject_default(self, seat, self.game.actions_for(seat), nid)
    finally:
        self._nn_injecting = False
    # ★ 2026-10-28（用户定）：狼刀**在窗口结束的这一刻**结算 ——
    #   2026-10-30 起：真人狼表过态就以他为准（空刀也算表态），
    #   真人整窗没动才按 AI 刀口多数决、平票随机（见 engine._settle_wolf_kill）。
    #   顺序很重要：先注入人类默认动作（**只对没表态的 AI 狼**注入 follow_kill，
    #   真人狼不注入 —— 他"没点"就是没表态，不能替他伪造一票），再结算。
    # ★ 2026-12-05：结算按**节点动作**分派（配置里节点 id 可以改名/换位，
    #   动作语义不变）。顺序同样重要 —— 先注入人类默认动作，再结算。
    _settle = {"kill": self.game.settle_wolf_window,
               "guard": self.game.settle_guard_window,
               "heal": self.game.settle_witch_heal,
               "poison": self.game.settle_witch_poison,
               "investigate": self.game.settle_seer_window}
    _fn = _settle.get(str(nd.get("action") or ""))
    if _fn is not None:
        _fn()
    if nd.get("close"):
        self.timeline.append({"t": "sys", "s": nd["close"], "voice": JUDGE_VOICE,
                              "delay": nd.get("close_gap", night_script.GAP),
                              "node": nid, "at": time.time()})
    for kind in (nd.get("harvest_end") or ()):
        self._nn_hard.add(kind)             # 定稿：预言家节点**结束**收 [女巫, 预言家]


def _night_clock(self) -> bool:
    """按窗口把节点时钟往前拨（**必须在 self.lock 内**）。返回 True = 有播报产出。"""
    g = self.game
    if g.phase is not Phase.NIGHT:
        return False
    # 🔴 注入默认动作会回调 auto_advance 再进到这里（见 _nn_close 的注释）——
    #    里层一律不拨钟，否则同一个节点会被反复收口（真机事故：124 条「狼人请闭眼」）。
    if getattr(self, "_nn_injecting", False):
        return False
    if getattr(self, "_nn_round", None) != g.round:
        self._nn_round = g.round
        # ★ 2026-10-30：本夜在 timeline 里的起点。`_line_of_node` 靠它把"本夜的
        #   同一节点"和**上一夜**的分开（前端「预言家请闭眼念完就收结果屏」
        #   原来拿第一夜的下标，第二夜起结果屏一摊出来就被收掉）。
        self._night_tl0 = len(self.timeline)
        roles = {p.role.value for p in g.players}
        self._nn_nodes = [nd for nd in night_script.build(roles, g.round)
                          if nd["id"] not in night_script.SKIP_IN_ANNOUNCE]
        self._nn_i = -1
        self._nn_at = 0.0
        self._nn_anchor = None
        self._nn_anchor_node = None
        self._nn_need_arm = False
        self._nn_hard: set = set()
        self._nn_tick15 = False
        self.human_wait_since = None
        self.human_wait_pending_since = None
        self._nn_cursor = None
        self._nn_behind = None
        self._nn_gate_late_node = None
    out = False
    for _ in range(12):                     # 一拍最多连推 12 个节点（零窗口的收尾三连）
        if self._nn_i < 0:
            _nn_open(self, 0)
            # "天黑请闭眼"那一句是**引擎**自己喊的（表里的 `open` 节点由引擎承担，
            # 见 SKIP_IN_ANNOUNCE）—— 它的 3 秒留白只能在这儿补上：
            # 定稿「播报最后一个字之后等待 3 秒 → 【播报】守卫请睁眼」。
            # 判据 = 刚由 `_flush_log` 落进 timeline 的最后一条（文本含"天黑请闭眼"）。
            if self.timeline:
                _last = self.timeline[-1]
                if (_last.get("t") == "sys" and not _last.get("delay")
                        and "天黑请闭眼" in (_last.get("s") or "")):
                    _last["delay"] = night_script.GAP
            out = True
            continue
        if self._nn_i >= len(self._nn_nodes):
            break
        nd = self._nn_nodes[self._nn_i]
        # 🩹 2026-10-07（I9 的女巫两问）：`_nn_need_arm` 是**节点打开那一刻**算的 ——
        #    那时候女巫的待办可能还没出现（她的动作要等狼刀定案之后才有）⇒ 整段被当成
        #    "没有人类要点" ⇒ 没有整窗保证（I9 的女巫两问就是这么红的）。
        #    这里每拍补判一次：待办一出现，就把这一段升级成"要点"。
        if not self._nn_need_arm and _nn_humans_of(self, nd["id"]):
            self._nn_need_arm = True
            self.human_wait_pending_since = None
        # ★ 2026-10-28（用户定）：狼刀窗口**剩 15 秒**时法官喊一句「还剩15秒」。
        #   只对狼刀节点、只在窗口比 15 秒长的时候发；每个节点只发一次。
        #   ⚠️ 这一条**故意不带 `node` 字段**：前端的 `linePlayed(node)` 取的是
        #     "最后一条带该 node 的播报"，挂上 node 会让狼刀面板等到这句念完才弹
        #     （= 面板晚 15 秒出现）。它只是播报，不是门控。
        if (nd.get("action") == "kill" and not getattr(self, "_nn_tick15", False)
                and night_script.wolf_has_last_call(_table_size(self))):
            _size = _table_size(self)
            _dl15 = _nn_deadline(self, nd["id"])
            _win15 = night_script.window_of(nd["id"], _size)
            _off = night_script.wolf_last_call_offset(_size)
            _earliest = self._nn_at + max(0.0, _win15 - _off)
            if time.monotonic() >= _earliest and time.monotonic() >= _dl15 - _off:
                self._nn_tick15 = True
                self.timeline.append({"t": "sys", "s": night_script.WOLF_LAST_CALL_SAY,
                                      "voice": JUDGE_VOICE, "delay": 0,
                                      "tick": "wolf_15", "at": time.time()})
                out = True
        if time.monotonic() < _nn_deadline(self, nd["id"]):
            break
        # ★ 2026-10-29（用户定：「喊完『守卫请闭眼』后立即退出守卫窗口」）：
        #   闭眼句是窗口结束的**同一刻**产生的。以前这一刻就推进到下一节点
        #   ⇒ 面板先被收掉、闭眼句还在念，用户听到的是"窗口比闭眼句退得早"。
        #   现在：窗口结束 → 产生闭眼句 → **等它念完** → 才推进节点。
        #   这期间 `_nn_cur` 仍是本节点，`now_state` 会带上 `closing`，
        #   前端据此把面板留到这句话念完。
        if not getattr(self, "_nn_closing", None):
            _nn_close(self, nd)
            self._nn_closing = {"node": nd["id"],
                                "until": time.monotonic() + _close_say_secs(nd)}
            out = True
        if time.monotonic() < self._nn_closing["until"]:
            break
        self._nn_closing = None
        self._nn_i += 1
        self._nn_need_arm = False
        self._nn_tick15 = False
        self.human_wait_since = None
        self.human_wait_pending_since = None
        if self._nn_i < len(self._nn_nodes):
            _nn_open(self, self._nn_i)
        out = True
    return out


def _night_clock_done(self) -> bool:
    """今夜的节点都走完了没有（没走完 ⇒ 夜不许结算）。"""
    if getattr(self, "_nn_round", None) != self.game.round:
        return False
    return getattr(self, "_nn_i", -1) >= len(getattr(self, "_nn_nodes", None) or [])


def _harvest(self) -> None:
    """
    局末收割**经验候选**（G3），只做一次。

    为什么挂在"状态变化之后"而不是"判出胜负的那一刻"：一局可能从
    /act 里结束，也可能从 /public 的推进里结束（两条路都要覆盖），
    挂在两个入口各自调一次最省心，靠 _harvested 保证幂等。

    ⚠️ 收到的只是**候选**（pending），不是生效的经验 —— 必须复核入库后
    才会进下一局的 prompt（离线评审，不做自动进化）。
    """
    if getattr(self, "_harvested", False):
        return
    if self.game.winner not in ("wolf", "good"):
        return
    self._harvested = True
    experience.BANK.add_candidates(
        experience.generate_candidates(self.game, self.level, self.id))


def drive(self, budget: float = 1.5) -> str:
    """
    把 AI 的回合再往前推最多 budget 秒。由轮询（/public）调用。

    ⚠️ 闸门判据是「**现在还有没有该推进的事**」，不是 pending 这个字符串。
    这里以前写的是：

        if self.pending == "working" or (
                not self.pending.startswith("human_") and self.pending != "ended"):

    它造成过一个**真死锁**（用户实测报的「投票后归票卡住、归票没出」）：

        act() 里 cast_vote() 成功、紧接着的 auto_advance() 抛错
        ⇒ /act 返回 400，而 pending 就停在 "human_vote"。
        可票其实已经齐了 ⇒ 之后每一次 GET /public 都被这道闸门挡住
        ⇒ 永远不归票、不写 timeline、连票型都看不到（VOTE 阶段不公布票型）。

    现在改成**无条件推进**，安全理由：
      · auto_advance 内部只让 AI 出手（_run_one_ai_night / _run_one_ai_vote
        都按 kind == "ai" 筛人），所以「替人类那一步」不会发生；
      · 遇到人类待办它会**立刻**返回 human_*（不做事、不花模型调用）；
      · 于是 pending 过期时，这一行就是自愈点。
    """
    # ★ 收割要放在**提前返回之前**：局已经结束的局不会再往下推，
    #   如果收割排在 return 之后，那么"由 /act 结束的那一局"就永远收不到经验
    #   （前端结束时不会再来 /public 推进，而这里本来会提前返回）。
    self._harvest()
    if self.pending == "ended":
        return self.pending
    self.ensure_night_summaries()         # 🔴 天黑投票后：前几天压成逐日摘要
    # 🔴 天亮预盘：默认停用（见 ENABLE_DAY_PLANS 的说明），接口保留
    if ENABLE_DAY_PLANS:
        self.ensure_day_plans()
    _t_end = time.monotonic() + budget
    while True:
        with self.lock:
            _human_night_timeout(self)        # 🔴 失联兜底：arm 迟迟不来就强制起算窗口
            self.pending = self.auto_advance(deadline=_t_end)
        # 🔴 2026-10-07 第三期：夜间节点时钟走的是**墙上时间**（定稿：读秒不可跳过），
        #    窗口没走完时 auto_advance 只能报 working。既然"一次请求有一个预算"，
        #    就在这里把预算用掉 —— 但要**在锁外等**：捏着锁等 1.5 秒的话，
        #    人类按号码的 /act 会排在后面（手感上就是"点了没反应"）。
        if self.pending != "working" or time.monotonic() >= _t_end:
            break
        time.sleep(0.03)
    self._harvest()
    return self.pending


def _human_night_timeout(self) -> None:
    """人类待办的兜底裁决（**必须在 self.lock 内调用**）。

    🔴 2026-10-07 第三期：**夜间的窗口与"到点注入默认"搬到节点时钟了**
    （见 `_night_clock` / `_nn_close`）—— 因为闭眼句必须与窗口结束**同时**念，
    而"窗口什么时候结束"只能由节点时钟裁定（老实现按"第一个有动作的人类"算窗口，
    和播报节点对不上）。这里只剩两件事：

      · 夜间：**arm 失联兜底** —— 页面关了/网络断时 pending 挂 30 秒还没 arm，
        就强制起算窗口（宁可到点空刀，也不能让整局卡死）。
      · 开枪：猎人开枪**不在剧本节点里**（定稿没给猎人节点），仍按自己的 15 秒窗口
        到点注入"放弃开枪"。
    """
    g = self.game
    # 🔴 2026-10-07 第六起（用户实机："人狼操作面板未出现，AI 狼的决策直接作为了
    #    最终决策"）—— **真凶在这里**：下面这句"pending 不是 human_night/shoot 就清空
    #    arm 状态"，而夜里 `pending` 会在 **`working`（时钟在走/AI 在算）与
    #    `human_night`（该人类动）之间来回切** ⇒ `human_wait_pending_since` 被反复清零
    #    ⇒ 那条"arm 失联兜底"**从来没有真正累积到阈值** ⇒ 面板没出来（没人 arm）时，
    #    节点照样按 `open + 窗口` 到点收口 ⇒ 注入默认（狼刀 = 跟随 AI 狼）
    #    ⇒ 人类狼一次都没动，AI 的刀成了定案。
    _night_clocking = (g.phase is Phase.NIGHT
                       and bool(getattr(self, "_nn_need_arm", False)))
    if self.pending not in ("human_night", "human_shoot") and not _night_clocking:
        self.human_wait_since = None
        self.human_wait_pending_since = None
        return
    now = time.monotonic()
    if self.pending == "human_night" or _night_clocking:
        if not getattr(self, "_nn_need_arm", False):
            return
        if getattr(self, "human_wait_since", None) is None:
            # 未 arm：倒计时本该从「播报最后一个字后 2 秒」起算，由前端 POST /arm 通知
            #（服务端不知道播报进度，不能自己起算）。失联兜底见上。
            if getattr(self, "human_wait_pending_since", None) is None:
                self.human_wait_pending_since = now
            else:
                # 🔴 2026-10-07 第六起（用户实机："人狼操作面板未出现，AI 狼的决策直接
                #    作为了最终决策"）：这里原来是**固定的 30 秒** —— 而狼刀窗口只有 20 秒！
                #    ⇒ "面板没出来 ⇒ 前端不 arm ⇒ 窗口按 open+W 先跑完 ⇒ 到点注入默认"
                #    ⇒ 人类狼一次都没动，AI 的刀直接成了定案。
                #    病根不只是"30 太大"，而是**它是个定值**：窗口 15/20 秒，兜底必须
                #    比窗口**短**才来得及。现在改成 **半个窗口内必起算** ⇒
                #    不变式：**任何情况下人类都拿得到一个整窗**（arm 之后满 W，
                #    因为 `_nn_deadline` = max(节点开始, arm 时刻) + 窗口）。
                _win = night_script.window_of(_nn_cur(self) or "", _table_size(self))
                if now - self.human_wait_pending_since > min(8.0, _win * 0.5):
                    pass   # 🔴 2026-10-07 第九起：**绝不替前端 arm** —— 一置上
                    # `now.started` 就变真、前端立刻开始读秒（用户实机："倒计时开始
                    # 的时点不对，应该在『狼人请睁眼』播报完成后"）。"窗口别太短"
                    # 由 `_nn_deadline` 保证（没 arm 就往后推半个窗口）。
        return
    # ---- human_shoot：不在剧本节点里，自己管窗口 ----
    wait = None
    for p in g.players:
        if p.kind == "human" and g.actions_for(p.seat):
            wait = p
            break
    if wait is None:
        self.human_wait_since = None
        return
    if getattr(self, "human_wait_since", None) is None:
        if getattr(self, "human_wait_pending_since", None) is None:
            self.human_wait_pending_since = now
        elif now - self.human_wait_pending_since > 30:
            self.human_wait_since = now
        return
    acts = g.actions_for(wait.seat)
    if now - self.human_wait_since < night_script.window_for_acts(acts, _table_size(self)):
        return
    _inject_default(self, wait.seat, acts)
    self.human_wait_since = None

# ---------------------------------------------------------- 驱动器

def auto_advance(self, max_steps: int = 300,
                 deadline: Optional[float] = None) -> str:
    """
    把状态机推到下一个「需要人类输入」的点，途中自动跑完 AI 的动作。

    `deadline`（time.monotonic 的时间戳）是**单个 HTTP 请求的时间预算**：
    到点就返回 `"working"`（= 还在推进，接下来靠 /public 轮询接着推）。
    没有它的话，大人数局的一次构造会跑几十秒 —— 页面表现成"开局卡死"。
    """
    g = self.game
    # 2026-10-07 第二期：把本次推进的预算挂给"预跑收割"用 ——
    # AI 决策在后台跑时，收割点**在预算内等它**（不干等、也不无限等），
    # 超预算就返回 "working"，下一次轮询接着等（见 ai_behaviors._pre_decide）。
    self._adv_deadline = deadline
    try:
        # 🔴 胜负保险丝（2026-10-02 用户要求：狼人数 ≥ 好人数即狼胜，
        #    无论死在白天投票还是夜里刀/毒/带）。各死亡点本已判胜
        #    （夜结算 / 猎人开枪 / 投票结算），这里是兜底。
        # 🔴 2026-11-01（用户："最后一夜狼刀完、预言家还没查验就显示本局结束"）：
        #    NIGHT / SHOOT 期间**不许**由保险丝宣布终局 —— 当夜还有预言家等窗口，
        #    猎人也可能还没开枪。终局由 `resolve_night()`（所有夜间动作结束后）
        #    或 `night_shoot()`（开完枪后）裁决。以前这里每拍都查，狼数一旦够
        #    就在夜里直接 ENDED，把剩余神职的当夜行动整段吞掉。
        if (g.phase is not Phase.ENDED and g.winner is None
                and g.phase not in (Phase.NIGHT, Phase.SHOOT)):
            _w = g.check_winner()
            if _w:
                g.winner = _w
                g.phase = Phase.ENDED
                g.log("游戏结束，" + ("狼人胜利。" if _w == "wolf" else "好人胜利。"))
                self.pending = "ended"
                return self.pending
        for _ in range(max_steps):
            if deadline is not None and time.monotonic() > deadline:
                return "working"
            if g.phase is Phase.ENDED:
                return "ended"

            # ★ 提示词实验室的"门"（2026-10-26）：
            #   实验室按了暂停 ⇒ 这一步先不走，返回 "working"（= 还在推进，
            #   靠 /public 轮询接着推，是这个返回值的既有语义，不需要改调用方）。
            #   按了"单步"⇒ 放行一步，走完自动停住。
            #   没有控制文件时（默认）gate() 直接返回 False，行为完全不变。
            try:
                import lab_api as _lab
                _lab.set_ctx(round=getattr(g, "round", 0),
                             phase=getattr(getattr(g, "phase", None), "value", None)
                             or str(getattr(g, "phase", "") or ""))
                if _lab.gate():
                    return "working"
                # ★ 局面快照（2026-10-26）：gate 放行后、handler 动引擎之前 ——
                #   上一步已完整落定、下一步未动的干净点。回退=恢复到这里，
                #   重跑的是**整步**（一步可能含多次模型调用，如狼队协商）。
                _lab.maybe_snapshot(self)
            except Exception:
                pass

            # ★ 相位剧本（H1）：循环只问"这个相位交给谁"，具体逻辑在各段剧本里。
            #   以前这里是一串 `if g.phase is …`，加一个相位就要在循环里再插一段。
            handler = steps.handler_for(g.phase)
            if handler is None:
                # 没配剧本的相位：**明确报错**，不要静默转圈 ——
                # 静默转圈的表现是"这一局不动了"，而根因只是一个拼错的相位名。
                print(f"[phase] 没有配剧本的相位：{g.phase.value}", flush=True)
                return "stuck"
            res = getattr(self, handler)()
            # ★ 单步额度在**一步完整走完**后才扣（lab_api.gate 只放行不扣）。
            #   "working" = 这一步还没走完（预跑等待/夜钟补播中途交回轮询），
            #   不能算完成 —— 否则单步退化成半步（2026-10-26 回退重跑时暴露）。
            if res != "working":
                try:
                    import lab_api as _lab
                    _lab.step_done()
                except Exception:
                    pass
            if res == "continue":
                continue
            return res

        return "stuck"
    finally:
        self._adv_deadline = None


# ---- 相位剧本（steps.PHASE_STEPS 的 handler 字段指过来）----
# 每段都返回："continue" = 推进了一步继续循环；其它字符串 = 该谁出手了（pending 值）

# 🔴 2026-10-07 第三期：`_announce_night()` **已删除**。
#    老实现（第二期）是"入夜时把整夜的开眼句 + 闭眼句一次性塞进 timeline"，
#    它结构上做不到定稿要求的"闭眼句在**窗口结束的同时**念"——闭眼句必须等到
#    窗口真的走完那一刻才产生。现在整夜播报由 `_night_clock()` 增量补播，
#    防重标记 `night["night_announced"]` 随之退休（改由 `_nn_round` 管）。


def _advance_night(self) -> str:
    g = self.game
    # ① 节点时钟：按窗口增量补播。有产出就交回循环（下一拍接着算 pending）。
    if _night_clock(self):
        self._flush_log()
        return "continue"
    # ② 夜**结算的前提**：步骤做完 **且** 节点时钟走完。
    #    只判前者的话，先落定的一步（如 AI 秒刀）会把后面几个角色的窗口截掉
    #    —— 那正是定稿要防的"读秒可跳过、玩家能加速夜间进程"。
    if self._night_done():
        if _night_clock_done(self):
            # ★ 2026-10-31：夜间播报没播完不许进白天（用户定：昼夜交替，不并行）
            if not _phase_audio_done(self):
                return "working"
            g.resolve_night()
            self._flush_log()
            return "continue"
        return "working"                 # 固定节拍：等窗口走完（前端继续轮询）
    _pump_night_pre(self)
    _pump_witch_pre(self)
    r = self._run_one_ai_night()
    if r is True:
        self._flush_log()
        return "continue"
    if r == "wait":
        # AI 决策还在后台跑（预跑没到收割点）⇒ 报 working，让前端继续轮询。
        return "working"
    # ★ 2026-10-28：狼刀窗口拉长之后会出现「**没人该动，纯粹在等窗口**」的时刻
    #   （全 AI 狼队：点子都点完了，但要等 30~90 秒的窗口才闭眼结算）。
    #   这时若仍报 `human_night`，调用方会以为"该递手机了"而立刻返回 ⇒
    #   墙上时间不再流逝（drive 只在 working 时才睡），窗口就永远走不完。
    #   报 working 才是实话：服务端还在推进，只是没有人类待办。
    if not any(_human_blocking(g, p) for p in g.players
               if p.kind == "human" and p.alive):
        return "working"
    return "human_night"


def _human_blocking(g, p) -> bool:
    """这位人类是不是**真的卡住了流程**（决定要不要报 human_night）。

    🔴 2026-10-28（狼刀整窗可改的连带修正）：按用户定的「这期间可任意修改刀口，
    以窗口结束时的选择为准」，`kill` 会在**整个窗口**里一直挂在待办列表上 ——
    它是"随时可改"，不是"还没交"。

    可 `_advance_night` 的老判据只看"待办列表空不空"，于是人类狼一睁眼 pending
    就整窗停在 `human_night`：调用方把它读成"该递手机了"⇒ 立刻返回 ⇒ 墙上时间
    不再流逝（`drive()` 只在 `working` 时才在锁外 sleep）⇒ 30/60/90 秒的窗口
    永远走不完，局面卡死在第一夜。

    所以这里把"只剩 kill/confirm、且这位狼**已经交过点子**"判为**不阻塞**：
    面板照旧开着（前端靠 `/pending_seats` 决定画不画，不看 pending），
    但消费者知道服务端还在推进，该等窗口就等窗口。

    ⚠️ 只判 kill/confirm —— 女巫的 heal/poison/pass、预言家的 investigate
    都是"交了就消失"的一次性待办，它们留在列表里就是**真待办**，不能放行。
    """
    acts = g.actions_for(p.seat)
    if not acts:
        return False
    # ★ 2026-10-29（窗口内可改的必然代价）：点了之后 `actions_for` 仍然挂着这个动作
    #   （否则面板当场消失、改都没法改），但那**不等于他在卡流程** ——
    #   不把这条判出来的话，pending 会整窗停在 human_night，`drive()` 就不再
    #   在锁外 sleep，墙钟不流逝 ⇒ 15/90 秒的窗口永远走不完，局面卡死在第一夜。
    n = g.night
    if set(acts) <= {"kill", "confirm"}:
        if p.seat in (n.get("wolf_points") or {}):   # -1（空刀）也算交过了
            return False
    if set(acts) <= {"guard"} and n.get("guard_asked"):
        return False
    if set(acts) <= {"heal", "pass"} and n.get("heal_picked"):
        return False
    if set(acts) <= {"poison", "pass"} and n.get("poison_picked"):
        return False
    # ★ 2026-10-29：预言家同理 —— `investigate` 现在也是"窗口内随时可改"的，
    #   点完人待办不会消失。判据看**有没有交过**（investigate is not None），
    #   不是看确认过没有：点了没确认的这段也算"已经出手"，窗口该照走。
    #   （只看 seer_confirmed 的话，人一点号码 pending 就整窗停在 human_night，
    #    泵线程会空转到窗口结束 —— 守卫/女巫那两条没有这个洞，口径必须一致。）
    if set(acts) <= {"investigate", "confirm"} and n.get("investigate") is not None:
        return False
    return True


def _advance_shoot(self) -> str:
    """猎人开枪。它会从两处进来：夜里死讯之后（DAWN 之前）、投票结算之后。"""
    g = self.game
    if g.shooter is not None and not g.night.get("ann_hunter_open"):
        g.night["ann_hunter_open"] = True
        # stage 标记：同 _announce_night（P1 夜间单一时间源）
        self.timeline.append({"t": "sys", "s": "猎人请睁眼，请选择你要带走的目标",
                              "voice": JUDGE_VOICE, "delay": NIGHT_GAP,
                              "stage": "hunter"})
    if self._run_one_ai_shoot():
        self._flush_log()
        return "continue"
    return "human_shoot"


def _advance_exile(self) -> str:
    """投票结算后的收尾：被投出的猎人开完枪（shoot_from=EXILE）⇒ 进下一夜。

    🔴 2026-10-05 之前这里不存在：EXILE 是"瞬时态"（resolve_vote 之后
    _advance_vote 直接 next_night）。猎人开枪相位引入后，开完枪回到 EXILE
    必须有人接住 —— 否则 auto_advance 报"没有配剧本的相位"然后 stuck。

    ★ 2026-10-28（用户定）：白天被投出的、以及被这个猎人带走的人都要留遗言 ——
    所以进夜之前先过一遍遗言相位。
    """
    g = self.game
    _lw = g.pending_lastwords()
    if _lw:
        g.open_lastwords(_lw, "night")
        self._flush_log()
        return "continue"
    # ★ 2026-10-31：白天播报没播完不许入夜（用户定：昼夜交替，不并行）。
    #   在 EXILE 相位等：遗言、投票结果、死讯都还留在白天的队列里。
    if not _phase_audio_done(self):
        return "working"
    g.next_night()
    self._flush_log()
    return "continue"


def _advance_dawn(self) -> str:
    g = self.game
    # ★ 遗言（2026-10-28 用户定）：第一夜死的人，死讯播报之后**先留遗言**，
    #   再开始白天的轮流发言。判据全在 `engine.pending_lastwords()` 里
    #   （死因记录上已经按规则算好了"该不该留"）。
    _lw = g.pending_lastwords()
    if _lw:
        g.open_lastwords(_lw, "discuss")
        self._flush_log()
        return "continue"
    g.open_discuss()
    self._flush_log()
    return "continue"


# ================================================================ 发言时限（2026-10-28 用户定）
#
# 用户逐字：「限制每人发言时间最长为120秒，在还剩30秒时法官喊"还剩30秒"，
#   倒计时120秒结束后直接进入下一个人发言。（仍保留可以提前结束发言）」
# 遗言同构（同一上限、同一句提醒）。
#
# 为什么放在驱动器而不是引擎：引擎是规则（谁能说、说完轮到谁），
# 而"说了多久"是时间，不是规则 —— 引擎里没有任何墙钟，也不该有
# （它要能在一秒内把整局重算一遍给回放/评测用）。
#
# 状态放在 Session 上（`_sp_state`），键 = (种类, 轮次, 加时阶段, 座位)：
#   · 同一轮里同一个人可能说两次（平票加时那一轮），所以键里必须有加时阶段；
#   · 换人/换轮 ⇒ 键一变 ⇒ 时钟自动重起，不需要额外的"重置"调用点。

# ★ 2026-11-01（用户实机："真人无法正常发言"）：
#   「N号请发言」的**播收回执**（X-Played）只是"可以提前放行"的信号，绝不是放行
#   的唯一条件。队列一旦卡住（TTS 悬挂 / 浏览器切后台节流 / 音频 ended 不来），
#   回执就永远停在那一条 ⇒ 麦克风屏整局不弹、看门狗又不启动（时钟为 None）
#   ⇒ **真人这一回合永远结束不了**。这里给回执链一个上限：当前正在播的那一行
#   超过"它该播多久 + 这个宽限"还没播完 ⇒ 判卡死，按已念完处理 ——
#   宁可早一点，也绝不把人的麦锁死。
SPEECH_CURSOR_GRACE = 10.0


def _sp_key(self, kind: str, seat: int) -> tuple:
    g = self.game
    return (kind, int(g.round), int(getattr(g, "runoff_stage", 0) or 0), int(seat))


def _sp_state(self, kind: str, seat: int) -> Dict:
    """这一位这一次发言的计时状态（换人/换轮自动重起）。

    ★ 2026-10-30（用户实机：「夜间还没结束、其他玩家还没发言，圆盘就显示
      4 号正在发言中，倒计时还在减」）：
      `at` 以前取 `time.monotonic()` —— 也就是**驱动推进到 DISCUSS 的那一拍**。
      可服务端推进**不等播报**：那一拍法官还在念「天亮了」「昨夜 X 出局」
      「4号请发言」，于是 120 秒在一句都还没念的时候就开始扣，
      前端（拿到 `current_speaker` 就画大圆）看起来就是"夜里有人正在发言"。
      现在 `at` = 「N 号请发言」**念完**的时刻（与夜间面板同一个估算器）；
      估算不出来（无播报 / 老数据）才退回"立刻开始" —— 宁可早，不可锁麦。
    """
    key = _sp_key(self, kind, seat)
    st = getattr(self, "_sp_state", None)
    if not st or st.get("key") != key:
        self._sp_cursor = None          # 换人/换轮：卡死探测从头计时
        self._sp_behind = None          # 队列还没走到「请发言」的计时也归零
        _ready = _speech_ready_mono(self, kind, seat)
        st = {"key": key, "at": _ready if _ready is not None else time.monotonic(),
              "play_at": None, "warned": False}
        self._sp_state = st
    return st


def _speech_announce_idx(self, kind: str, seat: int) -> int:
    """「N号请发言」/「N号请留遗言」在本局时间线里的下标（找不到 = -1）。"""
    say = f"{seat + 1}号请留遗言" if kind == "lastword" else f"{seat + 1}号请发言"
    tl = self.timeline or []
    for i in range(len(tl) - 1, -1, -1):
        x = tl[i]
        if x.get("t") == "sys" and (x.get("s") or "") == say:
            return i
    return -1


def _speech_audio_done(self, kind: str, seat: int) -> bool:
    """客户端是不是已经播完「N号请发言」这一句（含它前面的上一位发言）。

    关键在“含前面”：这一句在时间线里排在**上一位 AI 的整个发言之后**，
    所以它播完 ⇒ 上一位一定早播完了。用户实机「3 号 AI 正在说、1 号已经被
    高亮并开始读秒」就是服务端只按估算翻到了 1 号、没等 3 号那句播完。
    """
    if not getattr(self, "client_seen", False):
        return True                    # 老前端 / 无头测试
    if time.monotonic() - getattr(self, "client_poll_at", 0.0) > GATE_POLL_FRESH:
        return True                    # 页面关了 / 切走：不能锁死
    idx = _speech_announce_idx(self, kind, seat)
    if idx < 0:
        return True                    # 没有开场白（老数据/语音关闭）：按立刻开始
    return getattr(self, "client_played", -1) > idx


def _line_play_secs(self, x: Dict) -> float:
    """时间线上这一行在客户端播报队列里大致占多久（秒，已按 win_scale 缩放）。

    与 `_queue_end_mono` 的时长口径**必须一致**（0.5 + 字数/3.4，人类发言固定 0.4）。
    用途：判断"回执游标停在这一行多久算卡死"（见 `_speech_clock`）。
    """
    _sc = night_script.win_scale()
    _dur = 0.5 + len(x.get("s") or "") / 3.4
    if x.get("t") == "say":
        _seat = x.get("seat")
        _human = False
        try:
            _human = (_seat is not None
                      and self.game.player(int(_seat)).kind == "human")
        except Exception:              # noqa: BLE001  （老时间线条目没有 seat）
            _human = False
        _dur = 0.4 if _human else _sc * _dur
    else:
        _dur = _sc * _dur
    return _dur + _sc * (x.get("delay") or 0.0)


def _speech_cursor_stalled(self) -> bool:
    """客户端的播报游标是不是**卡死**了（同一行停了远超它该播的时长）。

    · `client_played` = 已播完的行数 ⇒ 当前正在播的是第 `client_played` 行。
    · 游标每涨一次就重置计时 —— 只要队列在动就不算卡死（哪怕它落后很多）。
    · 超过"当前行应播时长 + SPEECH_CURSOR_GRACE"还没动 ⇒ 判卡死：
      TTS 悬挂 / audio ended 不来 / 页面被节流。此时**不能**再等回执。
    """
    cp = int(getattr(self, "client_played", -1))
    if cp < 0:
        return False
    seen = getattr(self, "_sp_cursor", None)
    if not seen or seen[0] != cp:
        self._sp_cursor = (cp, time.monotonic())
        return False
    tl = self.timeline or []
    if cp >= len(tl):
        return False
    return (time.monotonic() - seen[1]
            > _line_play_secs(self, tl[cp])
            + night_script._scaled(SPEECH_CURSOR_GRACE))


# ★ 2026-11-02（用户实机："AI 发言占用了真人发言时长"）：
#   游标停在**更早的 AI 发言**上时，绝不能按"这一行停太久"放行 ——
#   那会把 AI 还没播完的那一截算进真人的 120 秒里。只有游标已经走到
#   「N号请发言」这一行，卡死兜底才允许启动真人时钟；之前最多等这么久
#   （队列真的死了才放行，且放行后仍从**满窗**起算）。
SPEECH_QUEUE_DEAD_GRACE = 60.0


def _speech_queue_behind(self, cp: int) -> bool:
    """回执游标是不是**一直没走到**真人那句开场白（AI/法官还在前面排队）。

    ★ 2026-11-03（用户实机：加时发言里 AI 说完，轮到真人时倒计时只剩不到 10 秒）：
      游标停着的行可能是一段**很长的 AI 发言**——TTS 真实播放时常超过估算，
      游标在它上面停 60 秒是**正常**的。宽限必须 ≥「当前这一行按估算播完的
      时长 × 1.5」，否则长 AI 发言播到一半就被判"队列死了"，真人的 120 秒
      从 AI 还在说话时就开始扣——AI 说得越久扣得越多，轮到真人只剩个位数。
      队列真死了（这一行远超估算时长还没播完）仍会兜底放行，不会锁死对局。
    """
    seen = getattr(self, "_sp_behind", None)
    if not seen or seen[0] != cp:
        self._sp_behind = (cp, time.monotonic())
        return False
    _grace = night_script._scaled(SPEECH_QUEUE_DEAD_GRACE)
    tl = self.timeline or []
    if 0 <= cp < len(tl):
        _grace = max(_grace, 1.5 * _line_play_secs(self, tl[cp]))
    return (time.monotonic() - seen[1] > _grace)


def _speech_clock(self, kind: str, seat: int) -> Optional[float]:
    """这一位发言的**真正起算时刻**（monotonic）；None = 开场白还没播完。

    · 新前端：回执确认「N号请发言」播完的那一刻才起算（`play_at`），
      不拿估算时刻充当起点 —— 否则 AI 还在说、真人读秒已经先走了一截。
    · 老前端 / 无头测试：没有回执链，沿用原来的估算 `at`。
    · ★ 2026-11-01：回执链**卡住**时不能无限等（用户实机："真人无法正常发言"）——
      游标在同一行停得远超该行应播时长 ⇒ 判卡死，按已念完起算。
      真人这一回合必须能开始、也必须要能被看门狗收尾。
    · ★ 2026-11-02（用户实机："AI 发言占用了真人发言时长"）：
      游标还停在**更早的一行**（AI 的 say / 法官句）时**不许**放行 ——
      先等它走到「N号请发言」；只有队列真的死了（这段时间一直没动）才兜底，
      兜底也照样给满窗。AI 的发言时长从此不再从真人这里扣。
    """
    st = _sp_state(self, kind, seat)
    if getattr(self, "client_seen", False):
        if not _speech_audio_done(self, kind, seat):
            cp = int(getattr(self, "client_played", -1))
            idx = _speech_announce_idx(self, kind, seat)
            if idx >= 0 and cp < idx:
                if not _speech_queue_behind(self, cp):
                    return None
                if not getattr(self, "_speech_gate_late", False):
                    self._speech_gate_late = True
                    print("[speech] 队列未走到「%d号请%s」（client_played=%s < %s），"
                          "按卡死放行、从满窗起算"
                          % (seat + 1, "留遗言" if kind == "lastword" else "发言",
                             cp, idx), flush=True)
            else:
                if not _speech_cursor_stalled(self):
                    return None
                if not getattr(self, "_speech_gate_late", False):
                    self._speech_gate_late = True
                    print("[speech] 播报游标卡住（client_played=%s），按已念完起算"
                          % cp, flush=True)
        if not st.get("play_at"):
            st["play_at"] = time.monotonic()
        return st["play_at"]
    return st["at"]


def _speech_started(self, kind: str, seat: int) -> bool:
    """这一位的话**现在能不能开口**（=「N 号请发言」那句念完了没有）。"""
    t = _speech_clock(self, kind, seat)
    return t is not None and time.monotonic() >= t


def _speech_left(self, kind: str, seat: int) -> float:
    """还剩多少秒；开场白没播完时显示满窗（前端同时把 started 置 false）。"""
    t = _speech_clock(self, kind, seat)
    if t is None:
        return speech_io.speech_window()
    return min(speech_io.speech_window(),
               speech_io.speech_window() - (time.monotonic() - t))


def _speech_guard(self, kind: str, seat: int, end_fn) -> str:
    """人话发言的看门狗：到 30 秒提醒一句，到 120 秒**替他结束**。

    ★ 2026-10-31：计时起点也听 `_speech_clock` —— 「N号请发言」还没播完时
      不启动 120 秒，否则上一位 AI 还在说、真人这一侧已经被看门狗结束。
    返回 "continue" = 这一拍有产出（刚提醒过 / 刚替他结束），调用方回到循环；
    返回 "human_speak" = 继续等他（前端照常显示发言屏，仍可提前结束）。
    """
    st = _sp_state(self, kind, seat)
    t = _speech_clock(self, kind, seat)
    if t is None:
        return "human_speak"
    left = speech_io.speech_window() - (time.monotonic() - t)
    if left <= 0:
        # 到点：**直接进下一个人**（用户定）。提前结束的通道照旧有效
        # （玩家自己点一下关麦 / 点「过」就走 act 的 speak 分支）。
        end_fn()
        self._sp_state = None
        self._flush_log()
        return "continue"
    if (not st["warned"] and speech_io.speech_has_last_call()
            and left <= speech_io.speech_last_call()):
        st["warned"] = True
        # ⚠️ 与夜间「还剩15秒」同一条纪律：这句**故意不带 node** ——
        #    它只是播报，不是门控；带上 node 会让前端的播报门把它当成本段的
        #    "开眼句"重新计时（夜间那次的教训，见 _night_clock 的注释）。
        self.timeline.append({"t": "sys", "s": speech_io.SPEECH_LAST_CALL_SAY,
                              "voice": JUDGE_VOICE, "delay": 0,
                              "tick": "speech_30", "at": time.time()})
        return "continue"
    return "human_speak"


def _advance_lastword(self) -> str:
    """遗言相位（2026-10-28 用户定）。

    · 第一夜死的人 / 白天被投出的人 / 被同命猎人带走的人 —— 依次留遗言
    · 遗言与发言**同构**：同一套 120 秒上限、同一句「还剩30秒」
    · 说完回 `lastword_back` 说的那个地方（接着白天发言 / 接着进黑夜）
    """
    g = self.game
    spk = g.current_lastword()
    if spk is None:
        # ★ 2026-10-31：遗言也属于白天；它没播完不许进黑夜（昼夜交替，不并行）。
        #   先看 `lastword_back` 再落相位，避免"已经进了 EXILE 却还在等"的中间态。
        if (getattr(g, "lastword_back", "discuss") == "night"
                and not _phase_audio_done(self)):
            return "working"
        back = g.end_lastwords()
        if back == "discuss":
            g.open_discuss()               # 遗言说完 ⇒ 从锚点开始轮流发言
        else:
            g.next_night()                 # 遗言说完 ⇒ 进黑夜
        self._flush_log()
        return "continue"
    if g.player(spk).kind == "ai":
        # ★ AI 的遗言也要有「N号请留遗言」开场：
        #   人类分支靠 `_announce_lastword` 播，AI 分支若漏了，时间线上就会出现
        #   一条"没有开场白"的 say（`speech_io._announce_speaker` 只在 DISCUSS
        #   相位播「请发言」，遗言相位直接 return）。幂等由 `_announced` 保证。
        self._announce_lastword(spk)
        self._ai_speak(spk, lastword=True)
        g.end_lastword()
        return "continue"
    self._announce_lastword(spk)
    return _speech_guard(self, "lastword", spk, g.end_lastword)


def _advance_discuss(self) -> str:
    g = self.game
    spk = g.current_speaker()
    if spk is None:
        g.open_vote()
        self._flush_log()
        return "continue"
    if g.player(spk).kind == "ai":
        self._ai_speak(spk)
        g.end_speech()
        return "continue"
    self._announce_speaker(spk)           # 🔴 轮到人类发言：先报「N号请发言」
    # ★ 2026-10-28（用户定）：每人发言最长 120 秒，剩 30 秒法官提醒，
    #   到点**直接进下一个人**（提前结束照旧 —— 点一下关麦 / 「过」）。
    return _speech_guard(self, "speak", spk, g.end_speech)


def _advance_vote(self) -> str:
    g = self.game
    if self._all_voted():
        g.resolve_vote()
        self._flush_log()
        # 🔴 2026-10-05 实局（死猎人第二晚开枪）：resolve_vote 后可能是 SHOOT
        #    （猎人被投出，等他开枪）。原来只挡 ENDED ⇒ next_night 把枪跳过、
        #    shooter 残留 ⇒ 下一晚结算时死人开枪。现在交回循环：
        #    下一拍 dispatch 到 _advance_shoot，开完枪回 EXILE 由 _advance_exile 进夜。
        if g.phase is Phase.SHOOT:
            return "continue"
        # ★ 平票加时（2026-10-28 用户定）：resolve_vote 在第一轮平票时把相位切回
        #   DISCUSS（= 平票者再发一轮言）。这里必须**放手让循环走发言**，
        #   不能像原来那样一律 next_night —— 那等于把加时整段跳过。
        if g.phase is Phase.DISCUSS:
            return "continue"
        # ★ 遗言（2026-10-28 用户定）：白天被投出的人（以及被这个猎人带走的人）
        #   要先留遗言，再进黑夜。交给 `_advance_lastword` 走完，
        #   它结束时会调 next_night。
        if g.phase is Phase.EXILE:
            _lw = g.pending_lastwords()
            if _lw:
                g.open_lastwords(_lw, "night")
                self._flush_log()
                return "continue"
        if g.phase is not Phase.ENDED:
            # ★ 2026-10-31：投票结果 / 死讯播完才入夜（昼夜交替，不并行）
            if not _phase_audio_done(self):
                return "working"
            g.next_night()
            self._flush_log()
        return "continue"
    _pump_vote_pre(self)
    if _grace_fill_votes(self):
        return "continue"          # 兜底补齐了票 ⇒ 下一拍就归票（同一次推进里）
    r = self._run_one_ai_vote()
    if r is True:
        return "continue"
    if r == "wait":
        # AI 票还在后台跑；只要还有人类要投，就先把手机给人（别显示"AI 正在想"）
        humans_left = any(p.kind == "human" and p.alive and g.can_vote(p.seat)
                          and p.seat not in g.votes for p in g.players)
        return "human_vote" if humans_left else "working"
    return "human_vote"


def _pump_vote_pre(self) -> None:
    """进入一轮投票时，把 AI 的投票决策一次性发到后台（用户定：最后发言结束即触发）。

    换轮（`g.round` 变）就换一个新池并把兜底计时清零。

    ★ 2026-10-28 平票加时：加时投票**不换轮**（同一天），但它是另一次投票 ——
      决策输入完全不同（候选被收窄到平票者、自己可能没有投票权）。
      所以池子的键必须带上 `runoff_stage`，否则会直接收割第一轮的预跑结果：
      表现是"加时投票里 AI 投了一个不在候选里的号"，引擎拒绝、整局卡住。
    """
    g = self.game
    _key = (g.round, int(getattr(g, "runoff_stage", 0) or 0))
    if getattr(self, "_pre_vote_key", None) != _key:
        self._pre_vote_key = _key
        pre = getattr(self, "_pre", None)
        if pre is not None:
            pre.discard_all()
        self._pre = PrePool()
        self._vote_grace_at = None
    order = g.vote_order or [p.seat for p in g.alive]
    for s in order:
        p = g.player(s)
        if p.kind != "ai" or not p.alive or not g.can_vote(s):
            continue
        if s in g.votes:
            continue
        # 预跑上限借狼刀那一档（20s）：投票本身**没有**窗口/闭眼句（定稿只给了
        # 5s 弃票兜底），这个数只用来决定"多少次轮询后放弃这次预跑"。
        _pre_kick(self, s, "vote", night_script.WIN_WOLF)


def _grace_fill_votes(self) -> bool:
    """AI 投票 5 秒弃票兜底（2026-10-07 用户定稿）。返回 True = 这一拍补了票。

    定稿：「最后一个人类投票完成后，检查所有 AI 玩家是否投票，若有没投票的，
    等待 5 秒，若 5 秒后该 AI 玩家还未决策，直接视为弃票」。
    计时从"所有该投的人类都投完"那一刻起算；任何一次还有人类没投就清零。
    """
    g = self.game
    humans_left = any(p.kind == "human" and p.alive and g.can_vote(p.seat)
                      and p.seat not in g.votes for p in g.players)
    if humans_left:
        self._vote_grace_at = None
        return False
    now = time.monotonic()
    # 🔴 2026-10-12（用户实机·重大：唯一人类死后，每轮投票全体 AI 弃票）：
    #    定稿的"5 秒兜底"语义是「**最后一个人类投完**后再等 5 秒」—— 场上没有
    #    人类时这个前置根本不成立，而预跑的 AI 票（真 LLM 每张 3~8 秒）远没到
    #    收割点 ⇒ 5 秒一到全体记弃票（战报里连续三轮全员弃票就是这个）。
    #    修：没有活着且有投票权的人类时，兜底从投票相位开始给足**预跑窗口**
    #    （WIN_WOLF，与 _pump_vote_pre 的预跑上限同源），AI 票来得及落地。
    _wait = night_script.AI_VOTE_GRACE
    if not any(p.kind == "human" and p.alive and g.can_vote(p.seat)
               for p in g.players):
        _wait = max(_wait, night_script.WIN_WOLF)
    if getattr(self, "_vote_grace_at", None) is None:
        self._vote_grace_at = now
        return False
    if now - self._vote_grace_at < _wait:
        return False
    filled = 0
    for p in g.players:
        if (p.kind == "ai" and p.alive and g.can_vote(p.seat)
                and p.seat not in g.votes):
            g.cast_vote(p.seat, -1)                 # 弃票（-1）
            filled += 1
    self._vote_grace_at = None
    if filled:
        print(f"[vote] 5s 兜底：{filled} 个 AI 未决策 ⇒ 记弃票", flush=True)
    return bool(filled)


# ---- 夜晚（**剧本驱动**：顺序与完成条件都在 steps.py 那张表里）----

def _night_done(self) -> bool:
    """
    夜晚该做的都做了没有（H1）。

    ⚠️ 判据**完全来自** `steps.NIGHT_STEPS`：以前这里是一串手写 if
    （狼 / 预言家 / 女巫 / 守卫各一条），**加一个角色就要再加一条** ——
    三神当年就是这么加进来的。现在加步骤 = 加一行数据，
    而且"场上没狼时这一步天然算做完"这类兜底也写在数据里
    （那条兜底治的是一个真卡死：最后一狼被毒死后，夜晚再也结束不了）。
    """
    return steps.night_done(self.game)


def _run_one_ai_night(self):
    """
    替 AI 做掉**第一个还没做完**的夜间步骤；

    返回值（2026-10-07 第二期扩成三态）：
      · True   = 推进了一步（驱动器 continue）
      · "wait" = 有 AI 决策还在**后台预跑**里跑（驱动器报 working，继续轮询）
      · False  = 该等人了（驱动器报 human_night）

    ⚠️ 有个**容易写错**的地方：某一步只能等人类时，必须**继续看后面的步骤** ——
    预言家验人和狼刀互不依赖，不该因为"人类狼还没点"就跟着一起等
    （老代码靠分支 fall-through 正好是这个语义，换成表之后必须显式保住）。
    女巫那一步不一样：它的 `run` 自带"刀口已定"的前置门，靠表里的**顺序**保证。

    ⚠️ 人类优先：**只要还有人类待办，就一律报 human_night**，
    绝不报 "wait" —— 否则前端会显示"AI 正在想"，而实际上该递手机了。
    """
    g = self.game
    human_pending = any(p.kind == "human" and g.actions_for(p.seat)
                        for p in g.players)
    waited = False
    for step in steps.NIGHT_STEPS:
        if step.done(g):
            continue
        if not step.run:                     # 纯人类步骤（配置里没配 AI 方法）
            continue
        r = getattr(self, step.run)()
        if r is True:
            return True
        if r == "wait":
            waited = True
    if human_pending:
        return False
    return "wait" if waited else False


def _all_voted(self) -> bool:
    """
    归票判据：**所有"有投票权"的活人**都投过了。

    ⚠️ 不能用 alive 代替 can_vote：翻牌的白痴活着但永远投不了，
    照旧写法（活人都在 votes 里）会**永远等不到他** ⇒ 归票死锁（D5）。
    """
    g = self.game
    return all(p.seat in g.votes for p in g.alive if g.can_vote(p.seat))


def ensure_night_summaries(self) -> None:
    """天黑投票后，把「今晚之前」的每一天压成逐日摘要（2026-10-02 用户定）。

    为什么在夜里做：压缩是每段一次模型调用，白天做会让发言干等；
    夜里大家本来就在等狼/神行动，过渡期最不心疼。摘要按**天**缓存，
    只压一次；注入时带「第 N 天」标注。用主 LLM（flash 档）压缩，
    不要求配 SUMMARY_MODEL。失败跳过（下一天晚上还会补试）。

    🔴 2026-12-05（夜晚流程偶发卡死 · 女巫毒药窗口现场）：这里原来是
    **同步**调模型，而它挂在三条关键路径上 —— `drive()`、`act()`（持锁）、
    以及节点时钟到点注入默认动作时走的 `_act_locked`（也持锁）。
    模型网络一挂（实测 577s / 685s），整个夜晚就冻在毒药问的收口那一刻：
    面板不走、闭眼句不念、下一节点不开。摘要只是**锦上添花**，绝不该
    卡住规则推进 —— 现在改为后台线程，调用方立即返回；结果写回
    `day_summaries`，下一拍发言/投票自然可用。线程挂了也只泄漏一个
    daemon 线程，不会再有第二发（防止每拍重试）。
    """
    g = self.game
    if g.phase.value != "night":
        return
    if time.monotonic() < getattr(self, "_summary_fail_until", 0.0):
        return
    chat = None
    for ag in self.agents.values():
        cf = getattr(ag, "chat_fn", None)
        if cf is not None:
            chat = cf
            break
    if chat is None:                       # 全 RuleAgent（mock/评测）：没有真模型
        return
    missing = [d for d in range(1, g.round) if d not in self.day_summaries]
    if not missing:
        return
    key = (int(g.round), tuple(missing), len(g.speeches))
    if getattr(self, "_summary_job", None) == key:
        return                             # 同一批摘要已经在后台跑（含跑挂的）
    self._summary_job = key
    speeches = [dict(rec) for rec in g.speeches]

    def _worker() -> None:
        try:
            for d in missing:
                lines = [f"{int(rec['seat']) + 1}号：{rec['text']}"
                         for rec in speeches
                         if int(rec.get("round", 0)) == d]
                if not lines:
                    continue
                prompt = ("你是狼人杀对局的记录员。把下面第 " + str(d) + " 天的公开发言"
                          "压成一段不超过 120 字的摘要，必须保留：谁跳了什么身份、"
                          "谁点了谁/保了谁、票投给了谁、关键矛盾。只回摘要正文。\n\n"
                          + "\n".join(lines))
                text = str(chat(
                    [{"role": "user", "content": prompt}])).strip()[:400]
                if text:
                    self.day_summaries[d] = text
        except Exception as e:                     # noqa: BLE001
            self._summary_fail_until = time.monotonic() + 60.0
            print(f"[summary] 第{','.join(str(d) for d in missing)}天摘要失败"
                  f"（60s 内不再重试）：{e}", flush=True)
        finally:
            if getattr(self, "_summary_job", None) == key:
                self._summary_job = None

    threading.Thread(target=_worker, name="summary-%s" % getattr(self, "id", "?"),
                     daemon=True).start()


def ensure_day_plans(self) -> None:
    """天亮那一刻（discuss 刚开始、还没轮到任何人发言），给每个 AI 预盘今天的战术。

    用户 2026-10-02 定：发言前的内心活动会造成发言延迟 ⇒ 挪到「夜晚所有
    行动结束的那一刻」集中做。预案是**私有**的，发言/投票时注入；
    局势随时会变 ⇒ 它只是参考，照不照打由模型自己判断。
    失败的座位预案留空 —— 发言链路自己会现想（老路径），一局不能卡。
    """
    g = self.game
    if g.phase.value != "discuss" or self._planned_round == g.round:
        return
    self._planned_round = g.round
    for p in g.players:
        if p.kind != "ai" or not p.alive:
            continue
        ag = self.agents.get(p.seat)
        if ag is None or getattr(ag, "chat_fn", None) is None:
            continue          # RuleAgent / 评测桩：没有真模型，预案无意义
        try:
            v = g.get_view_for(p.seat)
            v["my_tactics"] = self.tactics.get(p.seat) or []
            v["day_summaries"] = dict(self.day_summaries)
            raw = ag._ask(ag._build(v, self._round_speech(g), "plan"))
            _t = extract_control(raw or "").get("thought") or ""
            self.day_plans[p.seat] = str(_t).strip()[:400]
        except Exception as e:                         # noqa: BLE001
            print(f"[plan] {p.display} 预盘失败（发言时现想）：{e}", flush=True)
            self.day_plans[p.seat] = ""

