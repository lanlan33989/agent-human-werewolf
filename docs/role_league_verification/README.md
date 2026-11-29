# V5 真实环境验收记录

环境：Linux / Python 3.12.14 / PyTorch 2.6.0+cpu / OpenSpiel 2.0.2 / NumPy 2.3.5。
真实 pyspiel extension，未使用规则或 pyspiel 测试替身。当前验证为最小链路，不是正式强度实验或完整上游等价性证书。

| 验证项 | 实际结果 |
|---|---|
| 原 V4 pytest + V5 联赛新增测试 | 50 passed（其中新增 10 个收集项） |
| 原引擎 regression tests/_smoke-engine.py | 147 passed |
| 原规则 tests/_smoke-rules.py | 16/16 一致 |
| OpenSpiel gate --episodes 6 --api-check | 6/9/12/15 人各 6 局，共 24 局无截断，真实 API 检查通过 |
| 混合版本、不同人数 | 6/9/12/15 人实际规则对局均通过 |
| 6 人预言家可训练 Encoder 小测试 | 6 局；27 条目标角色样本；Encoder 与策略参数发生更新 |
| 自动迭代 CLI | 2 代 × 2 职业（预言家、狼人），共产生 4 个候选 |
| 自动迭代训练 | 12 局，73 条目标角色训练样本 |
| 自动迭代配对评测 | 24 对 = 48 局，0 截断；包含狼人 single/all |
| 自动晋升 | 4 个候选均因小样本未通过，原 champion 正确保留；合成统计单元测试验证正向通过与旧版本保留 |

`engine.py`、`night_script.py`、`metrics.py` 均与 V4 逐字节相同。原上游规则来源未被重写。

## 自动迭代实际运行

```bash
python train_headless.py league init --root results/league6 --players 6
python train_headless.py league iterate --root results/league6 --roles seer wolf \
  --generations 2 --iterations 1 --games-per-iter 3 --pairs 4 \
  --encoder baseline --hidden 32 --ppo-epochs 1 --batch-size 32 --decoder template-v2
```

| 候选 | 训练局 | 样本 | 独立配对 | 自动晋升 |
|---|---:|---:|---:|---|
| seer:v2 | 3 | 16 | 4 | 否 |
| wolf:v2 | 3 | 17 | 8 | 否 |
| seer:v3 | 3 | 22 | 4 | 否 |
| wolf:v3 | 3 | 18 | 8 | 否 |

原始机器可读记录：`init6.json`、`iterate6.json`、`status6.json`、`gate.json`、`training/*/*.json`、`evaluation/*/report.json`。

完整可加载的演示版本池（含四个实际训练 checkpoint）：`examples/role_league_demo6/`。均为短训测试模型，不应将其当作经过正式强度验收的引擎。可以在项目根目录运行：

```bash
python train_headless.py league status --root examples/role_league_demo6
python train_headless.py league evaluate --root examples/role_league_demo6 --candidate wolf:v3 --pairs 4 --seed 30001
```

建议复制该示例目录或新建自己的 root 后再正式实验。GPU、完整上游流程差分、全量权限审计及长期训练尚未验证。
