# V5 上游规则与信息权限验收

**Gate A 未通过。** 上游规则和调度源文件一致。预言家的座位 API 与任务要求的发布时机存在可重放差异，其他实时窗口及混合人机规则也尚未完成差分覆盖。私有仓库未推送，正式 Role League 自博弈未启动。

## 基准

- 上游 `lanlan33989/agent-human-werewolf` 的 `main` 固定在 `15a8ebb63f80b4270d7f66679da48d3ae9f8f112`。本地 `HEAD` 和已确认的私有远端 `vanadiumD/agent-human-werewolf` 的 `main` 同样指向该提交。V5 文件位于本地工作树。
- 独立检出上游后，逐字节核对了 `engine.py`、`night_script.py`、`night_driver.py`、`steps.py`、`game_api.py` 和 `metrics.py`。六个文件均一致。
- 评测环境为 Windows、Python 3.11.6、OpenSpiel 2.0.2 和 PyTorch 2.7.1+cu118。表中 OpenSpiel 对局使用本地 Agent，无外部模型调用。

## 独立差分回放

固定 6 人板型、seed 17、座位身份与脚本化行动。上游侧在独立进程加载原 `Session`，调用真实 `Session.act`、`Session.seat_state` 和夜间窗口开闭回调。脚本推进边界，省略真实等待。Headless 侧通过 OpenSpiel chance 发放同一身份，并调用真实 `apply_action` 和观察接口。

座位编号从 0 开始。预言家为 4 号座位，首选 0 号狼人，可以改选 1 号村民。上游的座位 API 在首选后立即返回初步结果。Headless 修复后，发布边界前的观察、信息状态、合法动作和固定网络输出在两组隐藏身份世界中相同。

| 场景 | 上游座位 API 在发布后的查验记录 | Headless 在发布后的查验记录 |
| --- | --- | --- |
| 选择 0 后确认 | 0 为狼人 | 0 为狼人 |
| 改选 1 后确认 | 0 为狼人，1 为好人 | 1 为好人 |
| 选择 0 后等待窗口关闭 | 0 为狼人 | 0 为狼人 |
| 撤回 0 后等待窗口关闭 | 0 为狼人 | 空 |

四条轨迹的最终狼刀和查验目标一致。上游界面在确认或窗口结束时展示结果，座位 API 更早返回数据。Headless 按任务中的权限要求延后发布，只保留最终发布的目标。确认、超时、改选和撤回有独立回归测试。

## 测试与覆盖

| 验证 | 结果 |
| --- | --- |
| 全量 pytest | 70 通过。修复了合约测试替身跨测试污染 `engine` 和 `night_script` 的问题。 |
| 上游原版引擎、规则、指标、Agent 回归 | 147、16、29、129 项通过。 |
| 真实 OpenSpiel 随机验收 | 6/9/12/15 人各 100 局，共 400 局，0 截断，真实 pyspiel API 检查通过。 |
| 真实 OpenSpiel 混合 Agent 验收 | 6/9/12 人均为 100/100 局，15 人为 98/100 局，共 398/400 局完成。其余 2 局均达到默认轮数上限。 |
| 明确支持的规则开关 | 上游 API 提供猎人毒死能否开枪、守卫自守、守卫连续守护三项。 |
| 休眠规则 | 随机平票、挑战式发言仍在上游引擎中。上游设置 API 已移除这两项。 |
| 未完成的差分覆盖 | 多次狼刀改票和撤回、混合人机狼刀优先级、守卫与女巫窗口内改选、投票提交或撤回、全部规则变体、跨席位缓存及信息集搜索。现版本每个 Headless 席位均为 AI。 |

预言家适配改动已产生新的联赛规则指纹。原演示联赛保留原指纹，当前 registry 会拒绝打开它。机器记录见 `parity_report.json`。

15 人混合对局的种子 `35261157` 和 `35261205` 均在进入第 15 轮时截断，累计决策数分别为 280 和 360。以 28 轮上限重放，前者在进入第 29 轮时截断，累计 409 次决策。后者正常结束，好人获胜。

## 复现

```powershell
python -m pytest -q
python tests/_smoke-engine.py
python tests/_smoke-rules.py
python tests/_smoke-metrics.py
python tests/_smoke-agents.py
python train_headless.py gate --episodes 100 --api-check --out open_spiel_gate.json
python tests/headless_mixed_gate.py --episodes 100 --seed 20261129 --out mixed_gate.json
python tests/headless_mixed_gate.py --board 15 --episodes 1 --start-index 28 --max-rounds 28
python tests/headless_mixed_gate.py --board 15 --episodes 1 --start-index 76 --max-rounds 28
git clone https://github.com/lanlan33989/agent-human-werewolf.git upstream-checkout
git -C upstream-checkout checkout 15a8ebb63f80b4270d7f66679da48d3ae9f8f112
python tests/upstream_parity_trace.py --upstream upstream-checkout --out seer_window_trace.json
```

差分命令在有差异时返回状态码 1，同时保留两侧原始轨迹。
