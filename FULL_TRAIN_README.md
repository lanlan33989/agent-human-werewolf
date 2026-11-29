# 原版狼人杀 Headless 多角色、多 Agent PPO 训练补丁

> 版本：2026-11-15 / `full_train` 研究集成包。**不包含也不重写原仓库的 `engine.py`、`night_script.py` 或 GUI。**

## 先看结论

本补丁在上一版 `werewolf_gameir_mvp` 上新增 `backend/full_train/`。它直接加载真实项目 `backend/engine.py` 中的 `Game`、`Role`、`make_board()`，并使用原项目 `night_script.build()` 获取夜间节点顺序；依次调用原游戏的 `night_guard`、`night_kill`、`settle_wolf_window`、`night_heal`、`night_poison`、`night_investigate`、`resolve_night`、`night_shoot`、`open_lastwords`、`open_discuss`、`cast_vote`、`resolve_vote` 等规则方法。**不提供第二套技能和胜负判定算法。**

支持按原板子自动创建 **6 / 9 / 12 / 15 人**游戏；当前适配了狼人、村民、女巫、预言家、猎人、守卫、白痴，其中白痴的翻牌由原 `Game.resolve_vote()` 自动处理。训练端支持全部座位由独立 Agent 控制、共享角色条件化 Policy/Value 网络、PPO、随机/规则基线、历史策略池、按角色统计、固定种子评测和模型权重保存。

**验证状态：当前容器没有真实原仓库文件，也没有 `pyspiel` 安装。** 完成的全部训练与测试使用了 `tests/full_train/stubs` 中标注为 **TEST DOUBLE** 的替身，模拟的是同名方法与阶段，而不是完整真实游戏的逻辑。要声称真实原版训练可用，必须先在原仓库中执行下面的集成烟测与差分检查。`results/full_train/mock*` 的策略权重**不能当作真实原版游戏已训练模型**。

## 目录与职责

```text
backend/full_train/
  actions.py       动作整数 ID ↔ Command（静态协议，不判规则）
  env.py           Headless 原版 Game 调度器，无 UI/墙钟/网络
  ir.py            FullGameIR / FullIRState（与旧版契约一致）
  observations.py  只使用玩家合法 view、公开发言与自己的决策阶段编码
  agents.py        RandomAgent / RuleAgent / NetworkAgent / ActorCritic
  runner.py        多 Agent 全局单局执行、逐玩家轨迹、按阵营评测
  train_ppo.py     共享参数 PPO + 历史策略快照 + 模型保存
  smoke.py         完整自动对局流程烟测
  trace.py         本地裁判专用对局事件与原文记录
```

已有 `backend/gameir_mvp/`、`backend/spiel_mvp/` 保留不变；旧四人 `gameir_mvp.train` 仍为简化实验，不会自动切换到本模块。**完整原版的 `pyspiel.State` 还没有集成或通过官方 OpenSpiel 验证。** 当前可直接训练的是 native GameIR + PyTorch PPO。

## 安装到真实项目

1. 获取你的 `agent-human-werewolf` 原仓库 `main` 分支，将本压缩包中的 `werewolf_gameir_mvp/backend/full_train/` 复制到原项目的 `backend/full_train/`。不覆盖 `engine.py`、`night_script.py`、`night_driver.py`、`game_api.py` 等任何原始文件。
2. 在原项目 `backend` 目录运行：

```bash
python -m pip install numpy torch pytest
python -c "import engine,night_script; print(engine.__file__, night_script.__file__)"
python -m full_train.smoke --players 6 --episodes 100
python -m full_train.smoke --players 9 --episodes 100
python -m full_train.smoke --players 12 --episodes 100
python -m full_train.smoke --players 15 --episodes 30
python -m full_train.trace --players 12 --seed 42 --out results/full_train/trace12.json
```

3. 若全流程通过，开始 PPO 初训（先 6 人）：

```bash
python -m full_train.train_ppo \
  --players 6 --iters 20 --episodes-per-iter 128 \
  --max-rounds 14 --eval-seeds 30 --seed 10 \
  --out results/full_train/original6
```

4. 九人（猎人）和十二人（守卫）使用**各自独立的模型与动作/观察协议**：

```bash
python -m full_train.train_ppo --players 9 --iters 20 --episodes-per-iter 128 \
  --eval-seeds 30 --out results/full_train/original9
python -m full_train.train_ppo --players 12 --iters 20 --episodes-per-iter 128 \
  --eval-seeds 30 --out results/full_train/original12
```

Windows PowerShell 请将 `\` 换为单行参数，或者使用反引号续行。

**非常重要：不要给这些真实训练命令设置包含 `tests/full_train/stubs` 或 `tests/stub_engine` 的 `PYTHONPATH`。** `smoke` 和 `training_log.json` 都会报告 `source_engine_file`。请确认它指向你的真实 `backend/engine.py`，且 `test_double=false`。

## 本压缩包的离线替身验证（非真实规则）

在解压后的包根目录：

```bash
python -m pip install numpy torch pytest
PYTHONPATH="$PWD/tests/full_train/stubs:$PWD/backend" \
  python -m pytest tests/full_train/test_full.py -q
PYTHONPATH="$PWD/tests/full_train/stubs:$PWD/backend" \
  python -m full_train.smoke --players 12 --episodes 30
PYTHONPATH="$PWD/tests/full_train/stubs:$PWD/backend" \
  python -m full_train.train_ppo --players 6 --iters 4 \
    --episodes-per-iter 16 --eval-seeds 8 \
    --out results/full_train/mock6
```

测试当前结果：**6/6** 接口测试通过；9 人 / 12 人各 30 局、15 人 20 局测试替身对局结束，无卡死；6 人 PPO 4×16 局，收集 **1,218** 条训练样本，权重成功更新；9 人 2×8 局也完成训练。精确日志见 `results/full_train/`。这些结果仅说明方法调用、阶段调度和优化器的基本闭环有效。

## 训练流程

```text
原 engine.Game  ──────>  Headless FullWerewolfEnv
  角色技能/胜负               │ 仅负责推进到下一个决策
                              ↓
                         FullIRState
                              ↓
          per-player observable view + legal action mask
                              ↓
        RandomAgent / RuleAgent / NetworkAgent（每座位一个）
                              ↓
                   原 Game 对应技能方法
                              ↓
                per-player Transition 缓冲
                              ↓
           team reward 终局写回每个自身轨迹
                              ↓
                     PPO 更新共享模型
                              ↓
                   历史策略池/对抗评测
```

Policy 的输入包含：本人身份 one-hot、可见存活、团队好友、已知验人结果、守护/药剂状态、狼人组内公开给狼的信息、公开票型、先前语义短句哈希、当前决策节点；未将其他玩家的真实身份或未结算票型输入 Actor。文本编码当前仍是确定性基线，**尚未接入真实 LLM Encoder/Decoder**，语言策略使用模板消息。

`GameIR` 与 `PolicyAgent` 仍然严格分离。当前每名 Agent 控制一个座位；共享网络通过自己的角色观察形成不同行为。对手池包含训练模型、启发式/随机 Agent 和冻结的旧策略快照，避免所有模型只与自身最新版本博弈。样本按本人角色记录，终局奖励仅由原 `Game.winner` 得到（胜 +1、负 -1）。超出回合上限的样本标记 `truncated`，不伪造输赢，也不纳入 PPO 更新。

## 兼容与无损边界

- 原项目夜间真人窗口允许**在倒计时内反复修改选择**，这是连续时间、多次动作的交互。当前训练抽象为每只狼 **一次提议 + 一次确认/修订**，预言家 **一次选择 + 一次确认/改验**，守卫和女巫每个窗口一次选择。所有最终结算继续调用原方法，但**行动次数和实时计时不是严格等价**；若研究这些行为，需要显式增加决策预算/窗口结束规则，并与实局对齐。
- 身份分配、发言顺序以及部分平票由原 `Game.rng` 根据 `seed` 产生，Native 训练可复现；**未编译为 OpenSpiel 显式 Chance 节点**。这阻止当前适配器直接用于严格的 CFR / Game Tree 完整枚举。
- 原 `Game.get_view_for` 当前 `players[].kind` 可能包含 AI/真人类型，本补丁向策略 Agent 暴露视图前会删除 `kind`。混编竞技还必须在 API 层提供座位鉴权，不能依靠过滤器保护服务器。
- 本模块的目标集合在适配器中仍有少量显式校验（如守卫不能连守、加时投票范围），但**动作最终由原 Game 严格校验执行**。正式项目长期应把完整合法目标枚举收归 `engine.Game.legal_commands()`，由 GameIR 直接消费，防止规则扩展时两处漂移。
- `full_train` 的 `FullIRState` 是独立 Native GameIR；旧 `gameir_mvp`/`spiel_mvp` 的四人版接口和 OpenSpiel 示例尚未迁移成完整游戏版本。
- 当前只有按角色共享的 MLP Policy/Value，尚无 GRU/Transformer、信念网络、LLM 语言编码或高性能并行环境；适合**首轮训练接通与对照基线**，还不是高强度竞技模型。

## 新角色/模式扩展

已有角色的技能直接复用原 `Game`。添加全新角色时：

1. 在原项目 `Role`、`make_board`/模式及技能方法中定义并测试规则。
2. 在 `night_script.build()` 声明新行动节点；该节点若未知，Headless 编译器会**明确抛出 `NotImplementedError`**，不静默跳过。通过 `stage_handlers={stage_id:handler}` 注册 `tasks(g)`, `commands(g,task)`, `apply(g,task,cmd)`, `settle(g)`。
3. 若该技能有全新动作类型，向 `extra_commands` 提供稳定动作定义，重新生成 GameIR schema；Actor 输入会自动包含扩展后的 `Role` Enum 类别。
4. 在真实原仓库完成该角色的至少一个完整自动对局、一组失败/通过边界动作、私有信息非干扰测试和规则差分测试。

**仅新增角色不会自动保证无损。** 例如在白天插入一个特殊投票节点或改变胜利条件，必须通过可扩展调度插件接入；当前调度器不自动识别所有未来白天事件。

## 真实仓库必须通过的验收关卡

- 6/9/12/15 人至少 100/100/100/30 局真实完整对局，零非法动作、零停机，非终局截断单独统计。
- 已验人结果不外泄；未结算票型不外泄；狼人仅能获取合法队友信息；所有模态依照访问控制。
- 猎人开枪在夜晚/投票出局后正确恢复阶段；遗言顺序、加时重投和白痴翻牌的资格检查正确。
- 相同规则、相同随机种子、相同最终行动序列与原 `night_driver` 的**规则边界**比较，差异均有解释；无限临场改点的差异必须单独列入抽象误差。
- 模型训练 checkpoint 与动作/观察/规则哈希一致，测试种子和训练种子隔离，并报告每角色胜率、样本数量及置信区间。
- **不满足以上验收，不应将模型标记为经过真实原版狼人杀正式训练。**
