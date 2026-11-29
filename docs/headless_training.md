# Werewolf Headless / OpenSpiel V4：通用 Encoder 强化学习框架

本版本直接基于原始面杀项目 `agent-human-werewolf`，复用原始规则引擎。
不需要运行 Web 服务、ASR、TTS 或连接 LLM，即可多角色、多玩家地训练对抗策略。

## 1. 快速启动（独立于前后端环境）

已在 Linux / Python 3.12 / OpenSpiel 2.0.2 / PyTorch 2.6.0 CPU 实测。
Windows 建议使用 WSL2 中的 Python 环境（Windows 原生 OpenSpiel wheel 可用性未验收）。

在仓库根目录执行：

```bash
python -m venv .venv-headless
source .venv-headless/bin/activate
# CPU 训练，避免无意下载 GPU 版 PyTorch；也可依本机 CUDA 安装相应 PyTorch
python -m pip install 'torch==2.6.0' --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r backend/requirements-headless.txt

# 不训练，先跑原始规则的完整对局
python train_headless.py smoke --players 12 --episodes 10

# 训练原有数值编码的策略
python train_headless.py train --players 9 --encoder baseline --iterations 4 --games-per-iter 24 --out results/headless/baseline9

# 同一流程，复用现有 Language V2 编码器（默认规则版，无外部服务）
python train_headless.py train --players 9 --encoder language-v2 --encoder-config '{"embedding_dim":16}' --iterations 4 --games-per-iter 24 --out results/headless/language9

# 验证可训练的变长 Encoder 接口（纯测试用，不是强策略设计）
python train_headless.py train --players 9 --encoder example-sequence --encoder-config '{"dim":64}' --iterations 4 --games-per-iter 24 --out results/headless/sequence9

# 独立评测：逐席位对抗规则 Agent
python train_headless.py evaluate --checkpoint results/headless/baseline9/policy_latest.pt --seeds 20 --seed 10001 --opponent rule --out results/headless/baseline_eval.json

# 不同 Encoder 的训练后网络直接对抗，允许不同输入维度
python train_headless.py evaluate --checkpoint results/headless/sequence9/policy_latest.pt --opponent-checkpoint results/headless/language9/policy_latest.pt --seeds 20 --seed 20001 --out results/headless/cross_encoder_eval.json

# 验收，拒绝任何测试替身
python train_headless.py gate --episodes 12 --api-check --out results/headless/gate.json
python -m pytest -q
```

所有子命令支持 `--help`。训练支持 `--device cpu/auto/cuda/cuda:N`、学习率、PPO epoch、
batch size、策略隐藏层维数和游戏轮数上限。GPU 路径已实现设备搬运，但此次无 GPU 实测。
训练输出存在时拒绝覆盖；每次实验使用独立目录。没有实现精确断点续训；当前 checkpoint 用于完整策略恢复和评估。

## 2. 架构与模块边界

```
原始 Game / night_script / metrics    (保持原样)
      ↓
full_train.FullWerewolfEnv            (Headless 调度与有限动作切点)
      ↓
werewolf_spiel.WerewolfSpielGame / State / Observer
      ↓ 仅当前玩家可见信息
PlayerObservation
      ↓
PolicyEncoder.prepare → detached payload
PolicyEncoder.collate → batch
PolicyEncoder.forward → Tensor[B, H]
      ↓
ActorCritic → policy logits + value
      ↓ 合法动作掩码
OpenSpiel State.apply_action
      ↓ 原规则胜负 → terminal team returns
PPO → 优化 Encoder + ActorCritic 参数
```

| 部分 | 文件 | 边界 |
|---|---|---|
| 游戏规则 | engine.py / night_script.py | 原始版本，未改动 |
| Headless | full_train/env.py | 每个角色的合法决策窗口，规则效果交给 Game |
| OpenSpiel | werewolf_spiel/game.py / chance.py | 显式 chance、状态克隆、合法动作、奖励 |
| 训练输入 | werewolf_spiel/policy_input.py | 当前玩家的可见结构与真实发言原文 |
| Encoder 接口 | werewolf_spiel/policy_encoder.py | 三阶段定义、工厂、输出维度由模块决定 |
| 语言接入 | werewolf_spiel/language_adapter.py | 复用 werewolf_language；仅可选适配，不强制事件词表 |
| 模型与采样 | policy_encoder.py / encoded_agent.py | Encoder 是 nn.Module 的一部分，输出掩码化 |
| 多 Agent 学习 | train_ppo.py / ppo.py | 同一共享角色条件策略、历史策略、规则和随机对手 |
| 模型恢复与评测 | checkpoint.py / arena.py | 可核对规则和 Encoder schema；独立对抗 |
| 统一入口 | train_headless.py | train / smoke / evaluate / gate |

OpenSpiel 已成为主训练路径；早期 FullGameIR 是旧 Native 接口，仅兼容保留，
不参与 OpenSpiel 的状态、训练或默认 import。OpenSpiel Observer 的固定张量也继续保留供标准算法，
但 PPO 的模型输入不再要求使用该张量。

### PlayerObservation 是训练的唯一输入边界

- 当前座位、人数、原 `Game.get_view_for(seat)` 可见状态；
- 已提交的公开发言（按顺序保留 seat、round、text）；
- 本座位的可见状态快照序列、本人动作历史；
- 当前合法行动编号及语义描述 kind/target。

不传全局 God-view、其他人的私有状态、真实全桌身份、全局 chance history。
全局身份只用于终局评估与奖励记录，不作为策略网络特征。可见快照是 V3 的近似记忆，而非完整 perfect-recall 证明。
目前发言均由 Headless 的有限动作模板生成；不是可自由生成任意文本的游戏树。

### Chance 与原规则对齐

角色分配是 OpenSpiel 逐座位显式 chance。原始引擎其余离散随机操作经
ChanceTape 事务重放，只有完成随机决议才 commit。适配器不自行实现狼刀、投票、毒药、查验、
猎人开枪、白痴翻牌或胜负结算。V4 修复了小人数局 role vocabulary 比人数大时 chance ID 上界的错误。

多人实时规则被抽象为有限的 Headless 决策窗口（如狼刀提议、最终确认/重选）。
这不是不限时/不限次真人 UI 交互的完全等价证明。新增原始职业的 night stage 必须注册调度处理器；
未知阶段会直接报错而不是跳过。

## 3. 新 Encoder 不需要改训练器

PolicyEncoder 是一个 `torch.nn.Module`。同一次实验内输出 H 固定；不同 Encoder 的 H 可以不同。
不需要兼容之前网络权重。Encoder 可以支持固定向量、外部 LLM 分析/Embedding、时序网络、
Transformer、图神经网络等，但项目不预设这些策略的具体语义表示。

新建 `my_encoder.py`（仓库根目录或 backend 中），按照自己模型实现：

```python
from werewolf_spiel.policy_encoder import PolicyEncoder

class MyEncoder(PolicyEncoder):
    name = "my-encoder"
    version = "1"

    def __init__(self, context, config):
        super().__init__(int(config["dim"]))
        # 注册任何可训练子模块；或在这里构建固定外部模型客户端

    def prepare(self, observation):
        # 非可训练处理。可返回 token、结构化事件、图节点/边、固定 embedding 等
        # 返回对象必须是可复制的数据，不能带 Game、State、API 客户端或 autograd graph
        raise NotImplementedError

    def collate(self, samples):
        # 自定义批处理：pad/attention mask、图合并、dict 多分支等
        raise NotImplementedError

    def forward(self, batch):
        # 返回浮点 Tensor [batch, self.output_dim]
        # 能包含可训练 PyTorch 子网络
        raise NotImplementedError

def build(context, config):
    return MyEncoder(context, config)
```

完成自己的实现后：

```bash
python train_headless.py train --players 12 --encoder my_encoder:build --encoder-config '{"dim":256}' --iterations 30 --games-per-iter 128 --out results/headless/custom12
```

`EncoderContext` 给出人数、角色词表、默认 baseline 维度及动作数，不含当前身份分配。
`prepare` 可调用外部冻结模型；每个决策只调用一次，payload 被复制、detach 到 CPU 保存。
PPO 每个 epoch 重新 collate/forward，梯度穿过 trainable Encoder。不要在 forward 中调用 LLM；
不要在 prepare 中使用不断变化的可训练参数（否则 PPO 更新时无法重算）。Encoder 必须从观察历史重建输入，
不应在共享实例中保存跨座位的隐式私有记忆。样本不能被 collate 修改。
默认支持嵌套 tensor/dict/list/tuple 批次设备搬运，特殊图对象可重写 `move_batch`。
模型以 eval 模式执行前向以保持 PPO 采样和重算一致，仍然启用梯度；自定义模块不应依赖随机 dropout 或 BN 更新。

`schema()` 应表明模型版本和维数。若外部模型/权重、词表或数据协议改变，应更新 schema 并重新训练。
工厂需每次返回独立 module，历史对手通过工厂重建再加载权重；避免复制 LLM 客户端。
每次实验输出 `experiment.json`、`training_log.json`、`policy_latest.pt`。checkpoint 验证人数、
角色/动作词表、规则、板子、Encoder schema 与网络维数后再恢复。
仅加载自己信任的 checkpoint 和 Python 工厂（工厂是可执行代码）；不把 API key 写入 config。

## 4. 可选 Language V2 和原 LLM 后端

保留 Language V2 的独立 Encoder/Decoder 协议及结构化事件格式，**没有将它规定为所有 Encoder 的必须模式**。
`language-v2` 复用已有 RuleEncoder + FeatureProjector，与 V3 数值输入组合；可不用 LLM 即执行。
`example-sequence` 只是测试 ragged 序列及梯度通路，不能当作正式战略 Encoder。
`speech-gru` 在本地学习公开发言的词元、发言者和时间顺序，并与当前席位可见的结构化事实融合。可用 `--network residual-v1` 将默认的 `mlp-v1` 换为带残差层的 Actor-Critic。两个网络都使用原有合法动作掩码。
已有 `StructuredLLMEncoder` 可选复用原项目的 `layers_llm.OpenAICompatLlm.chat_messages`：

```bash
# 自行安全设置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL；不在 checkpoint 保存密钥
python train_headless.py train --players 6 --encoder language-v2 --encoder-config '{"backend":"original-llm","embedding_dim":32}' --iterations 2 --games-per-iter 3 --out results/headless/llm6
```

仅显式选此模式才调用真实外部模型，调用发生在真实对局采样准备阶段，不在状态推进、clone、搜索或 PPO epoch。
语言适配器只发送已公开发言及其历史前缀，不发送 view 的私有角色信息；以公共历史内容做有界缓存；
默认编码失败报错，若明确配置 `"failure":"fallback"` 才允许已有的规则降级，且诊断计数可见。
目前此适配器使用固定 lexical embedding 与可选 LLM 语义事件提取，实际 provider embedding 或自定义
contextual representation 可通过新的 PolicyEncoder 自由实现，不受 V2 投影器限制。

未发送任何真实在线模型请求进行本次验收，原 LLM 后端用 mock 注入验证。
当前 Decoder 接口已随 V2 模块保留，但未把自由自然语言生成作为 OpenSpiel 行动的一部分；
未来要引入开放式发言，须设计可重放且受控的内容提交/行动空间，而不能直接在 State.apply_action 中调 LLM。

## 5. 多 Agent 与训练边界

当前每局所有席位都可由 Agent 控制；原始角色经 chance 分配，座位只获得自己的合法观察。
单次实验共享一个 role-conditioned 策略（可由 Encoder 利用角色信息），采样混合当前策略、规则、
随机和历史策略对手。只有当前策略的 on-policy 轨迹参加 PPO；按原规则终局阵营回报训练。
不是每个角色独立网络训练，也不是 CFR/搜索或通用策略头；未来可以扩展单独策略、更多算法和动态动作头。
截断局不伪造胜负，不作为 PPO 训练样本。评测按座位轮换、阵营与角色报告对抗胜率，使用独立 seed；
支持同规则动作空间下两种不同 Encoder 维度的模型直接对抗。
小样本对抗只能证明可运行，不能证明模型已经比原始玩家更强。

大规模训练尚缺高吞吐并行/GPU 性能测试、增量历史存储、精确恢复优化器与随机数/对手池状态、
严格实时规则覆盖以及正式训练/超参数与公平强度评估。原始前后端继续按原项目 README 工作。

## 6. 本次验证与增量应用

[验收报告及原始日志](headless_verification/README.md) 随代码交付。
完整项目 ZIP 可直接解压执行。对之前的原始仓库 commit
`15a8ebb63f80b4270d7f66679da48d3ae9f8f112`，压缩包根目录另附
`headless_v4_from_original.patch`，可在未叠加 V3/Language V2 的原始项目中先运行
`git apply --check /path/to/headless_v4_from_original.patch`，通过再应用。
已自行合并旧训练补丁的分支请以完整 V4 项目代码逐文件合并，勿将同名新增文件强行覆盖。
