# Werewolf V5 高强度引擎设计与实施方案

## 1. 项目目标

在当前 Werewolf V5 Headless、OpenSpiel 和 Role League
Management 架构基础上，开发具有更强身份推断、
信息处理、策略决策和团队协作能力的狼人杀引擎。

以 Role League 的实际对抗成绩作为主要评估标准，
逐步形成各职业独立的冠军引擎。

本阶段不接入 LLM，不重写原始游戏规则，不重构
OpenSpiel 游戏适配层，不改变现有无撤回协议。

所有优化均通过可替换的 Encoder、Decoder、Policy
及训练算法实现。

## 2. 当前基础架构

当前项目已经具备：

- 6、9、12、15 人完整 Headless 对局。
- 原始狼人杀规则引擎与 OpenSpiel 接入。
- 独立的职业引擎注册及版本管理。
- PPO 强化学习与历史策略池。
- 可替换的 Encoder 和 Decoder。
- Speech GRU Encoder。
- Residual Actor-Critic 网络。
- Role League 配对对局及自动晋升机制。

现有初步训练只能证明训练链路可运行，
尚不足以判断不同模型的真实竞技强度。

## 3. 总体架构

下一代引擎采用以下结构：

```text
PlayerObservation
        |
        v
Event Encoder
        |
        v
Player Relation Encoder
        |
        +----------------------+
        |                      |
        v                      v
Belief Network          Game Representation
        |                      |
        +-----------+----------+
                    |
                    v
         Role-Specific Policy
                    |
         +----------+----------+
         |                     |
         v                     v
     Action Head           Value Head
         |
         v
  Legal Action Mask
         |
         +---------------------+
         |                     |
         v                     v
    Game Command          Speech Decoder
         |
         v
  OpenSpiel / Original Game
         |
         v
      Role League
```

各职业允许使用不同的 Encoder、Policy 和训练参数。

所有游戏规则和最终动作结算继续由原始 Game 执行。

## 4. 任务一：建立充分训练的基础引擎

在引入新结构之前，应首先确定现有 MLP、GRU 和
Residual 网络的能力上限。

### 4.1 对照模型

| 模型 | Encoder | Decoder | Policy |
|---|---|---|---|
| B0 | 原始规则 | 原始规则 | 启发式 |
| B1 | baseline | inline-v1 | mlp-v1 |
| B2 | speech-gru | inline-v1 | mlp-v1 |
| B3 | baseline | inline-v1 | residual-v1 |
| B4 | baseline | intent-zh-v1 | mlp-v1 |
| B5 | speech-gru | intent-zh-v1 | residual-v1 |

各模型使用相同的：

- 板子配置。
- Headless 协议。
- 训练对局数量。
- 对手池与队友池。
- 训练种子组。
- 评测场景及评测预算。

### 4.2 初期训练参数

| 参数 | 建议初始值 |
|---|---:|
| 玩家人数 | 9 |
| Iterations | 50 |
| Games per iteration | 64 |
| 总训练局数 | 3200 |
| Hidden dimension | 128 |
| PPO epochs | 3 |
| Batch size | 256 |
| Learning rate | 0.0003 |
| 独立训练种子 | 3 |
| 初步评测配对数 | 200 |
| 正式评测配对数 | 1000–2000 |

3000 局量级仅作为首轮实验预算，不视为收敛标准。
根据学习曲线以及实际采集的目标职业训练样本数，
决定是否扩大至 1 万、10 万局。

训练时同时记录：

- 实际环境交互步数。
- 目标职业有效决策样本数。
- 各阶段训练样本数。
- 训练时间。
- PPO loss、entropy、value loss。
- 对固定评测引擎的胜率曲线。

### 4.3 现有命令

从仓库根目录初始化独立联赛：

```bash
python train_headless.py league init \
  --root results/headless/league9_baseline \
  --players 9
```

训练联合模型：

```bash
python train_headless.py league train \
  --root results/headless/league9_baseline \
  --role seer \
  --encoder speech-gru \
  --decoder intent-zh-v1 \
  --network residual-v1 \
  --hidden 128 \
  --iterations 50 \
  --games-per-iter 64 \
  --ppo-epochs 3 \
  --batch-size 256 \
  --seed 41117
```

以实际注册的候选版本 ID 执行评测：

```bash
python train_headless.py league evaluate \
  --root results/headless/league9_baseline \
  --candidate seer:v2 \
  --pairs 200 \
  --seed 91001
```

不添加 --promote 时，仅评测而不替换冠军。

## 5. 任务二：Player Relation Encoder

### 5.1 设计目标

当前数值编码与 Speech GRU 尚未显式建模玩家之间
的投票、指控、支持和身份声明关系。

引入 Player Relation Encoder，将每个玩家视为
一个独立实体，在玩家维度执行注意力计算。

### 5.2 输入表示

设玩家数量为 N，职业数量为 R。

构造：

```text
player_features : [B, N, F]
relation_matrix : [B, N, N, E]
event_features  : [B, T, D]
global_features : [B, G]
```

其中：

- B：batch size。
- N：玩家人数。
- T：可见历史事件序列长度。
- F：玩家节点特征维数。
- E：玩家关系特征维数。
- D：事件特征维数。
- G：全局状态特征维数。

玩家节点特征：

- 当前是否存活。
- 是否为当前 Agent。
- 已知阵营或身份信息。
- 公开身份声明。
- 历史投票行为。
- 被怀疑、支持及指控次数。
- 最近发言特征。
- 公开死亡或翻牌信息。

玩家关系特征：

- i 是否曾投票给 j。
- i 是否指控 j。
- i 是否支持 j。
- i 是否公开声明查验 j。
- i 与 j 的投票一致性。
- 相互声明是否存在矛盾。

只允许从当前玩家合法可见的信息构造特征。

其他玩家的真实身份、未公布选票、未公开技能结果
不得进入 Encoder。

### 5.3 网络结构

初始版本建议采用轻量 Player Transformer：

```text
Player features
    -> Linear(64)
    -> Self-Attention, 4 heads
    -> Feed Forward
    -> Self-Attention, 4 heads
    -> Player embeddings [B, N, 64]
```

可以将关系矩阵作为注意力偏置或额外输入。

不要求初版使用复杂图神经网络。应先验证
普通 Self-Attention 是否带来可测量的胜率提升。

### 5.4 预期实现

新增模块：

```text
backend/werewolf_spiel/player_attention.py
```

通过现有 PolicyEncoder 工厂接口注册：

```text
player-attention-v1
```

保持现有：

- prepare()
- collate()
- forward()

接口语义。

初版仅更换 Encoder，复用现有 Actor-Critic、
合法动作掩码、PPO 和 Role League。

通过消融实验判断 Player Attention 是否优于
同等训练预算下的 baseline 与 speech-gru。

## 6. 任务三：Belief Network

### 6.1 设计目标

狼人杀属于不完全信息博弈。

引擎不仅需要判断下一步采取什么动作，还需要
根据当前观察推断其他玩家可能具有的身份。

设：

$$
B_{ij}(t)=P(r_i=j\mid h_t)
$$

其中：

- i：玩家。
- j：职业。
- h_t：当前 Agent 合法获得的历史信息。

Belief Network 输出：

$$
B(t)\in\mathbb{R}^{N\times R}
$$

每行表示一个玩家的职业概率分布。

### 6.2 基础实现

```text
Player Attention
        |
        v
Player embeddings [B, N, H]
        |
        v
Linear(H, R)
        |
        v
Masked Softmax
        |
        v
Role probabilities [B, N, R]
```

基础约束：

1. 本人真实身份概率固定为 1。
2. 狼人合法已知的队友身份或阵营受到约束。
3. 预言家已查验玩家的阵营概率受到约束。
4. 已经公开的身份受到约束。
5. 不存在于当前板子的职业概率为 0。

注意：预言家的普通查验结果通常只确定阵营，
不能直接提供好人的具体职业。

### 6.3 职业数量约束

当前板子的各职业人数是公开规则信息。

令职业 j 的配置人数为 n_j，则可加入：

$$
\sum_{i=1}^{N}B_{ij}\approx n_j
$$

初版可使用辅助损失或概率投影：

$$
\mathcal{L}_{count}
=
\sum_{j=1}^{R}
\left(\sum_{i=1}^{N}B_{ij}-n_j\right)^2
$$

只有在板子职业数量固定、游戏过程没有改变身份的
前提下使用该约束。

后续可研究满足角色数量与已知身份约束的联合
后验采样，而不是独立采样每名玩家的身份。

### 6.4 训练标签

训练过程中，裁判可以提供每名玩家的真实身份
作为监督标签。

定义交叉熵损失：

$$
\mathcal{L}_{belief}
=
-\frac{1}{|\Omega|}
\sum_{i\in\Omega}
\log B_{i,r_i^{true}}
$$

其中 Ω 优先选择当前 Agent 尚未确定身份的玩家，
避免网络仅通过已知身份降低损失。

真实身份仅允许进入训练监督标签。

严禁进入：

- Agent observation。
- Encoder 推理输入。
- Actor 输入。
- 合法动作计算以外的策略逻辑。
- Decoder。
- 搜索时的隐藏身份选择。

### 6.5 联合训练

采用 PPO 与身份预测辅助损失联合训练：

$$
\mathcal{L}
=
\mathcal{L}_{PPO}
+c_v\mathcal{L}_{value}
-c_e\mathcal{H}
+\lambda_b\mathcal{L}_{belief}
+\lambda_n\mathcal{L}_{count}
$$

如果现有 PPO 总损失已包含 value loss 和 entropy，
则只需在现有总损失上增加两个辅助损失，避免重复计算。

初始消融：

| 参数 | 候选值 |
|---|---|
| lambda_b | 0、0.01、0.1、0.3 |
| lambda_n | 0、0.01、0.1 |

辅助损失用于改善表征，不替代游戏终局胜负奖励。

### 6.6 验收标准

- Belief 概率归一化。
- 已知身份及阵营约束正确。
- 不存在真实身份输入泄露。
- 模型推理仅需要玩家合法观察。
- 网络梯度能够更新 Belief Head 及共享 Encoder。
- 与无 Belief 模型进行同预算 Role League 对抗。
- 记录身份预测 NLL、Brier Score 和校准情况。

辅助预测指标仅用于诊断。
最终是否接受网络，由 Role League 胜率决定。

## 7. 任务四：长期事件记忆

### 7.1 设计目标

不应只编码当前发言或累计投票次数。

应使用当前玩家可见的完整事件序列：

```text
Game started
Player speech
Role claim
Vote published
Day elimination
Night death
Private investigation
Private skill result
Wolf team proposal
...
```

每个事件包含：

```python
Event(
    round,
    phase,
    event_type,
    source_player,
    target_player,
    visible_payload
)
```

事件表示不得跨角色暴露私有信息。

### 7.2 网络候选

第一阶段使用 GRU：

```text
Event embeddings -> GRU -> History embedding
```

第二阶段使用轻量 Transformer：

```text
Event embeddings -> Temporal Transformer
                 -> History embedding
```

将历史表示与 Player Attention 和 Belief Network
融合。

本期不要求引入持久化跨对局 Agent 记忆。

每局游戏结束时清理隐藏状态。
克隆、回放和重复推理使用确定的合法历史。

## 8. 任务五：职业独立 Policy

### 8.1 核心原则

Role League 已支持各职业独立注册模型，
不要求所有职业共用完全相同的网络结构。

| 职业 | 重点优化目标 |
|---|---|
| 狼人 | 目标选择、内部协商、伪装与团队配合 |
| 村民 | 隐藏身份推断、投票和信息整合 |
| 预言家 | 查验价值与查验信息利用 |
| 女巫 | 解药、毒药的使用时机 |
| 守卫 | 对狼刀目标的预测 |
| 猎人 | 高价值开枪目标 |
| 白痴 | 发言及投票策略 |

### 8.2 Action Head

初版仍然使用当前统一动作表与合法动作掩码。

后续可考虑：

```text
Policy Representation
        |
        +-- Action Type Head
        |
        +-- Target Selection Head
```

例如：

- Action Type：查验、放弃查验。
- Target Selection：合法目标玩家。

必须保持现有 OpenSpiel 整数动作 ID 的语义。
不得通过 Factorized Head 产生非法动作组合。

若使用分解式动作概率，应正确计算联合概率，
并纳入 PPO 的 log probability 与 entropy。

## 9. 任务六：Decoder 优化

当前 Decoder 主要负责将已有策略动作转换成文本。

未来更强的发言策略需要区分：

1. Policy 决定表达什么信息。
2. Decoder 决定如何表达该信息。

可逐步引入结构化语言意图：

```python
SpeechIntent(
    intent_type,
    targets,
    role_claim,
    evidence_refs,
    confidence
)
```

候选意图包括：

- 指控。
- 支持。
- 身份声明。
- 公开查验声明。
- 建议投票。
- 反驳某项判断。

第一阶段应优先复用现有符号动作及确定性 Decoder。

只有在确实需要扩大沟通策略空间时，
才扩展动作协议并重新建立对照实验。

Decoder 的效果最终仍由 Role League 判断，
而不是根据生成文本的表面丰富程度判断。

## 10. 任务七：多版本联赛自博弈

### 10.1 训练循环

```text
选择目标职业
      |
      v
冻结当前联赛阵容
      |
      v
生成候选引擎
      |
      v
与冠军、历史策略及基础引擎自博弈
      |
      v
PPO / Auxiliary loss 更新
      |
      v
独立配对评测
      |
      +-- 通过标准 --> 晋升为冠军
      |
      +-- 未通过 --> 保留候选或重新优化
```

训练中不能同时无控制地更新所有对手模型。

每个训练阶段应固定对手快照，降低训练过程的
非平稳性。

正式评测必须冻结待比较的策略权重。

### 10.2 对手池设计

继续复用现有四种评测环境：

- random。
- rule。
- champions。
- history。

训练时保留一定比例的历史和启发式策略，
降低候选引擎对单一对手的过拟合风险。

当多人属于同一职业时，需要同时检查：

- Single：仅替换一个该职业玩家。
- All：替换该职业的所有玩家。

### 10.3 固定公共评测场景

当前 League 的评测种子计算包含 candidate ID。

为了严格比较多个独立候选，应增加固定评测场景
的机制，使所有候选使用相同的外部评测场景：

```python
EvaluationScenario(
    scenario_id,
    deal_seed,
    board,
    role_assignment,
    target_seats,
    opponent_lineup_versions,
    agent_seed_config
)
```

游戏分支随不同策略产生变化属于正常现象，
不要求强制所有后续游戏事件完全相同。

固定公共评测题库应与训练种子隔离。

开发期评测题库与最终保留测试题库也应分离，
避免反复选择模型导致对评测场景过拟合。

## 11. 引擎强度评估标准

对于职业 r，采用配对胜率差：

$$
\Delta W_r=
\frac{1}{N}
\sum_{i=1}^{N}
\left(
w_{r,i}^{candidate}
-
w_{r,i}^{champion}
\right)
$$

统计同一初始牌局、相同目标职业、相同其他引擎
条件下，仅替换目标引擎后产生的胜负变化。

### 11.1 现有晋升标准

| 指标 | 要求 |
|---|---|
| 有效配对 | 至少 200 对/评估范围 |
| Single 胜率提升 | 至少 2 个百分点 |
| Single 95% CI 下界 | 大于 0 |
| 各评测环境最大回退 | 不超过 5 个百分点 |
| All 95% CI 下界 | 不低于 -5 个百分点 |
| 失败或截断配对 | 0 |

200 对仅为最低门槛。

对差异较小的引擎，建议提高到 1000–5000 对，
并根据实际置信区间决定是否进一步扩大。

### 11.2 模块选择标准

比较 Encoder、Decoder 和 Policy 时：

- 仅改变一个待评估模块。
- 其他模块与训练预算保持一致。
- 使用多个独立训练种子。
- 在同一个冻结评测环境中比较。
- 保存所有实验结果，包括未晋升结果。

辅助指标，例如身份判断正确率、策略熵、
收敛速度和推理时间，仅用于解释胜率差异。

不得仅因训练 loss 降低就判定引擎更强。

## 12. 可选研究任务：Belief Search

在基础 Policy 和 Belief Network 已有明显提升后，
可以研究基于不完全信息的搜索。

基本流程：

1. 根据当前合法历史计算 Belief。
2. 采样满足板子职业数量及已知信息的隐藏身份分配。
3. 构造与可见历史一致的候选游戏状态。
4. 使用 OpenSpiel 模拟不同合法动作的后续结果。
5. 使用 Policy 与 Value 估计动作期望收益。
6. 选择期望效用较高的动作。

禁止直接使用原始 Game 中的真实隐藏身份进行搜索。

简单采样搜索可能出现策略融合等不完全信息问题，
因此本任务应作为后期独立研究，而非当前基础引擎
的必须组成部分。

## 13. 代码修改范围

| 现有模块 | 修改要求 |
|---|---|
| engine.py | 不修改 |
| night_script.py | 不修改 |
| full_train/env.py | 保持 Headless 协议 |
| werewolf_spiel/game.py | 复用现有 OpenSpiel 适配 |
| werewolf_spiel/policy_input.py | 必要时扩展合法历史输入 |
| werewolf_spiel/policy_encoder.py | 注册新 Encoder |
| werewolf_spiel/player_attention.py | 建议新增 |
| werewolf_spiel/belief.py | 建议新增 |
| werewolf_spiel/ppo.py | 增加可选辅助训练损失 |
| werewolf_spiel/checkpoint.py | 记录模型及辅助头配置 |
| role_league/manager.py | 扩展实验配置与固定评测场景 |
| role_league/registry.py | 复用现有版本管理 |
| tests/ | 增加模型、训练和隔离测试 |

新增训练能力应保持可选。

现有 baseline、speech-gru 和 residual-v1 应继续
正常工作，避免引入新模块后破坏原有实验路径。

## 14. 版本迭代计划

以下版本名称仅用于架构实验设计，
不等同于 Role League 自动分配的引擎版本号。

| 架构版本 | 主要任务 |
|---|---|
| B0 | 原始启发式基线 |
| A1 | 充分训练的基础 MLP |
| A2 | 充分训练的 GRU / Residual |
| A3 | Player Attention |
| A4 | Player Attention + Belief Network |
| A5 | 统一长期事件记忆 |
| A6 | 职业优化与多版本联赛自博弈 |
| A7 | 可选 Belief Search |

每次版本升级均保留上一版本作为冻结基线。

新结构不保证天然优于旧结构。
只有通过实际 Role League 评测才进入冠军版本。

## 15. 实施优先级及验收清单

### P0：基础模型充分训练

- [ ] 建立 MLP、GRU、Residual 公平对照。
- [ ] 每个方案完成首轮规模化训练。
- [ ] 使用多个训练种子。
- [ ] 输出 Role League 配对评测结果。
- [ ] 建立固定评测场景。

### P1：玩家关系与身份推断

- [ ] 接入 Player Attention Encoder。
- [ ] 接入 Belief Head。
- [ ] 接入身份监督辅助损失。
- [ ] 完成身份泄露检查。
- [ ] 执行结构及辅助损失消融实验。
- [ ] 根据 Role League 结果决定是否晋升。

### P2：职业独立优化

- [ ] 分别训练各职业引擎。
- [ ] 保留各职业独立冠军及历史版本。
- [ ] 扩大训练对手池。
- [ ] 测试同职业多 Agent 协作效果。

### P3：高级研究

- [ ] 扩展多轮事件记忆。
- [ ] 优化结构化通信策略。
- [ ] 研究不完全信息搜索。

## 16. 最终交付标准

1. 保持原有 Headless 规则和无撤回协议。
2. 保持 6、9、12、15 人完整对局可运行。
3. 模型不依赖 LLM 或外部网络服务。
4. 新旧模型能够通过同一 Role League 对抗。
5. 每个职业可以持有独立的冠军引擎。
6. 所有候选的训练、权重及评测结果可复现。
7. 最终以统计可靠的配对胜率提升确认引擎强度。

当前阶段的重点不是开发更复杂的游戏框架，
而是在固定游戏规则下逐步形成更强的智能体。