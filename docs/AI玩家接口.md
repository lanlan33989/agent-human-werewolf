# AI 玩家接口（可插拔）

**一句话：** 引擎只认识 `agent_api.PlayerAgent` 的四个决策方法；提示词 AI、规则机器人、你的 Python/HTTP AI 都可以坐同一个座位。

协议版本：`werewolf-agent/v1`

---

## 1. 统一接口

实现下面 4 个方法即可（`agent_api.PlayerAgent`）：

```python
seat: int

def speak(view, history) -> Decision
def act_on_target(view, history, kind) -> Decision
def decide_yes(view, history, kind) -> Decision
def decide_target(view, history, kind) -> Decision
```

- `view`：**该座位**可见的完整视图（公开信息 + 该角色的私有信息，已由引擎隔离）
- `history`：本白天公开发言列表（字符串）
- `kind`：动作名
  - `kill` 狼刀
  - `investigate` 预言家验人
  - `heal` 女巫解药（是/否）
  - `poison` 女巫毒药（目标或“不毒”）
  - `guard` 守卫守人
  - `shoot` 猎人开枪
  - `vote` 白天投票

`Decision`（`agent_api.Decision`）：

| 字段 | 说明 |
|---|---|
| `text` | `speak` 的发言正文 |
| `target` | 目标座位，**0 基**（与 `view.players[].seat` 一致）；`None` = 没选 |
| `yes` | `decide_yes` 的是/否；`None` = 没听懂（驱动器兜底） |
| `raw` | 原始输出（可选，用于复盘 / 提取 `thought`） |
| `rejected` | 被拦下的理由（可选）。**空列表 = 干净**；非空且 `target` 为空表示“没答上来”，驱动器会走兜底 |
| `card` | 局势卡（可选，公开发言要点） |

**明确“不做”**：`decide_target` / `act_on_target` 返回 `Decision(target=None, rejected=[])` 表示主动放弃；这与“解析失败”是两件事（后者 `rejected` 非空，驱动器会随机兜底）。

可选能力（不实现也能上桌）：

- `prefetch`（属性）或 `chat_fn`：为真 ⇒ 夜间决策后台预跑（HTTP/模型类建议开）
- `follows_team()`：狼队夜间协商是否跟随队友，默认 `True`
- `kind` / `model` / `personality` / `level`：展示与复盘元信息
- `summarize` / `experiences`：提示词 AI 的压缩/跨局经验，自定义 AI 可忽略

---

## 2. 怎么选 AI

`.env`（或在服务端环境变量里）：

```ini
# 不设 / 空 = prompt（现有提示词 AI）
AI_PLAYER=

# 本地规则机器人
# AI_PLAYER=rule

# 用户自己的 Python 插件
# AI_PLAYER=agents_plugins.my_agent

# 任意语言的 HTTP AI
# AI_PLAYER=http
# AI_PLAYER_HTTP_URL=http://127.0.0.1:9000/decide
# AI_PLAYER_HTTP_KEY=可选
# AI_PLAYER_HTTP_TIMEOUT=20
```

改完**重启服务**生效。`/api/rules` 会返回当前选择与已登记的实现：

```json
{"agent_protocol": "werewolf-agent/v1", "ai_player": "prompt",
 "ai_players": [{"name": "http", "current": false},
                {"name": "prompt", "current": true},
                {"name": "rule", "current": false}]}
```

---

## 3. Python 插件

放 `backend/agents_plugins/my_agent.py`：

```python
from agent_api import Decision

class MyAgent:
    kind = "my-agent"
    prefetch = True          # 你的决策慢就开；规则型可设 False

    def __init__(self, seat, rng, config=None):
        self.seat = seat
        self.config = config or {}

    def speak(self, view, history):
        return Decision(text="我先听大家的。", raw='{"thought":"观察"}')

    def act_on_target(self, view, history, kind):
        # 只返回合法目标；0 基座位
        return Decision(target=1)

    def decide_yes(self, view, history, kind):
        return Decision(yes=None)       # 交给驱动器兜底

    def decide_target(self, view, history, kind):
        return Decision(target=2)       # 或 Decision(rejected=[]) 表示主动放弃

def create_agent(seat, rng, level="", config=None):
    return MyAgent(seat, rng, config)
```

启用：`AI_PLAYER=agents_plugins.my_agent`。也可以写完整工厂路径：
`AI_PLAYER=my_package.my_module:make_agent`（冒号后是工厂函数名）。

可选配置：`AI_PLAYER_CONFIG='{"foo": 1}'` 会作为 `config` 传给工厂。

仓库里有一个最小示例：`backend/agents_plugins/example_agent.py`。

---

## 4. HTTP AI（任意语言）

启动一个 HTTP 服务，接收 POST JSON，返回 JSON。

### 请求

```json
{
  "protocol": "werewolf-agent/v1",
  "request": "speak",
  "kind": null,
  "seat": 3,
  "view": {"seat": 3, "role": "seer", "players": [], "phase": "night"},
  "history": ["1号：……", "2号：……"]
}
```

`request` ∈ `speak` / `act_on_target` / `decide_yes` / `decide_target`；`kind` 见上表。

### 响应

推荐把决策放在 `decision` 里（也可以直接平铺）：

```json
{"decision": {
  "text": "我今天先听",
  "target": 2,
  "yes": true,
  "thought": "私有思考（可选）",
  "card": {"accuse": [2]},
  "rejected": []
}}
```

按请求类型：

| request | 返回 |
|---|---|
| `speak` | `{"text": "…"}` |
| `act_on_target` | `{"target": 0基座位}` |
| `decide_target` | `{"target": 0基座位}` 或 `{"pass": true}` |
| `decide_yes` | `{"yes": true/false}` |

失败（超时 / 非 2xx / 坏 JSON）不会卡局：适配器返回带 `rejected` 的 `Decision`，驱动器按原有规则随机兜底或默认放弃。建议服务端自己设置超时（默认 20 秒）。

安全边界：请求里只有**该座位可见**的视图；不要把 `AI_PLAYER_HTTP_KEY` 写进日志或响应。HTTP 适配器只应指向你信任的服务。

---

## 5. 自检

```powershell
.venv\Scripts\python.exe tests\_smoke-agent-plugin.py
```

覆盖：现有三种 AI 的接口一致性、Python 插件加载、HTTP 协议/错误退化、Session 按 `AI_PLAYER` 装配、夜间预跑能力识别。
