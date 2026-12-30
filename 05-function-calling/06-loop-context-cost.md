# 06 多轮循环、上下文与成本

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 每一轮都把工具结果追加进历史，而每一轮都要重发全部历史——上下文单调增长，输入成本随轮数**近似平方增长**：轮数翻倍，输入 token 接近四倍。
>
> 更常见的不是"慢"，而是"撞墙"：跑到第 7 轮，`context_length_exceeded`，前面 6 轮的钱全白花。

**读完能回答**

- 一轮循环的消息序列逐条长什么样
- 成本为什么是平方级、固定开销占多少
- 截断/摘要/句柄各丢什么
- 什么时候必须让它停

<a id="part-1"></a>

## 1. 一个真实场景

客服工单处理 agent：读工单 → 查用户 → 查历史工单 → 判断责任方 → 生成处理建议 → 写回工单系统。工单列表工具一次返回 200 条，每条 12 个字段，平均 100 token 上下。

上线第五天，运营反馈"有些工单处理到一半就断了，工单状态还是待处理"。日志里：

```
turn 1  prompt=  6,021 tok  tool=list_tickets(status=open)  → 200 rows
turn 2  prompt= 26,140 tok  tool=get_user(...)              → 1 row
turn 3  prompt= 46,388 tok  tool=list_tickets(user=U-88213) → 200 rows   ← 又是一整份
turn 4  prompt= 66,502 tok  tool=get_sla(...)
turn 5  prompt= 86,731 tok  tool=list_tickets(tag=refund)   → 200 rows
turn 6  prompt=106,904 tok  tool=update_ticket(...)
turn 7  prompt=126,988 tok  → 400 context_length_exceeded（窗口 128k，还要留输出）
```

每一轮都把上一轮的 200 条工单原样留在历史里，而模型每次只需要其中一条。第 7 轮请求 12.7 万 token，加上输出预留直接超窗；客户端没有截断逻辑，直接把 400 抛给用户。

单看延迟，这个 agent 前几轮还算快；看账单才知道问题多大：单均累计输入 46 万 token，按示例单价折算，每天 800 单就是一笔能上头条的账单（数字是经验示例，不作为报价）。

三个根因：工具返回全量且不裁剪；历史只增不减；没有预算与终止条件。**这篇要解决的就是它：把上下文当成一个有限的预算来管，而不是一个只进不出的日志。**

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 一轮循环的消息序列长什么样？

**一轮循环是"追加两条消息"：assistant 带调用意图，tool 带结果；下一轮把整个数组原样重发。**

最小形状如下（字段名随厂商不同，以官方文档为准；这里用最常见的 OpenAI 风格）：

```python
messages = [
    {"role": "system", "content": "你是工单处理助手……可用的工具见 tools 字段"},
    {"role": "user",   "content": "帮我看下工单 T-7712，客户在催"},

    # ── 第 1 轮：模型只"说"，参数是它自己拼的 JSON 字符串
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function",
         "function": {"name": "list_tickets", "arguments": "{\"status\":\"open\"}"}}]},
    {"role": "tool", "tool_call_id": "c1", "content": "[{...200 条...}]"},   # ← Δ1

    # ── 第 2 轮：整个数组重发，prompt ≈ P0 + Δ1，然后追加 Δ2
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c2", "type": "function",
         "function": {"name": "get_user", "arguments": "{\"id\":\"U-88213\"}"}}]},
    {"role": "tool", "tool_call_id": "c2", "content": "{\"id\":\"U-88213\",...}"},  # ← Δ2

    # ── 第 n 轮：模型认为信息够了，给出自然语言答复（content 非空，无 tool_calls）
    {"role": "assistant", "content": "工单 T-7712 属于……建议……"},
]
```

四个细节决定后面所有的成本与正确性。第一，工具结果是**追加**，不是替换：模型没有"覆盖上一轮"的机制，历史是 append-only 的。

第二，调用意图在 `tool_calls` 里，assistant 的 `content` 通常是 `null`。所以"这一轮模型说了什么"和"它调了什么"是两处信息，做截断时只保 `content` 会把调用链丢掉。

第三，一个 assistant 消息可以带多个 `tool_calls`，那就要回填多条 tool 消息，按 `tool_call_id` 一一配对（见 04 篇）。少一条，严格的厂商直接 400。

第四，`arguments` 是字符串不是对象，它也算输出 token。参数写得很啰嗦（比如把 200 个 id 塞进数组）时，输出成本会明显上升。

<a id="answer-2"></a>

### 2.2 成本为什么是平方级？

**因为第 k 轮的 prompt 里包含前 k−1 轮的全部结果，而这些结果会一直被重发——每轮新增 Δ，但每轮都要为之前所有 Δ 付费。**

设 `P0` = system + 工具定义 + 初始任务（每轮固定重发），`Δ` = 每轮新增内容的平均 token 数：

- 第 k 轮 prompt ≈ `P0 + (k-1)·Δ`
- n 轮总输入 ≈ `Σ[P0 + (k-1)·Δ] = n·P0 + Δ·n(n-1)/2`

第一项线性（固定开销 × 轮数），第二项平方（历史累积 × 轮数）。轮数少时 `P0` 是主要成本；轮数一多，第二项吃掉一切。

```mermaid
flowchart TD
    subgraph R1["第 1 轮 prompt ≈ P0"]
        A1["assistant：tool_call c1"] --> B1["tool：Δ1"]
    end
    subgraph R2["第 2 轮 prompt ≈ P0 + Δ1"]
        A2["assistant：tool_call c2"] --> B2["tool：Δ2"]
    end
    subgraph RK["第 k 轮 prompt ≈ P0 + ΣΔ"]
        A3["assistant：…"] --> B3["tool：Δk"]
    end
    B1 --> A2
    B2 --> A3
    style RK fill:#ffd6d6
```

很多材料把这件事说成"指数增长"，严格算只是平方——每轮追加的是增量，不是上一轮的乘积。但结论一样：**不能靠加轮数换质量**。

把场景里的数字代进去（经验值，用于说明量级）：`P0 ≈ 6k`、`Δ ≈ 20k`、`n = 7`：

| 轮次 | prompt token | 该轮新增 | 累计输入 |
|---|---|---|---|
| 1 | 6k | 20k | 6k |
| 2 | 26k | 20k | 32k |
| 3 | 46k | 20k | 78k |
| 4 | 66k | 20k | 144k |
| 5 | 86k | 20k | 230k |
| 6 | 106k | 20k | 336k |
| 7 | 126k | — | 462k |

两个反直觉的结论。**一是固定开销占比不小**：7 轮里 `n·P0 = 42k`，约占总量的 9%，工具定义多的系统能到 20% 以上——它跟任务难度无关，纯属"挂了多少工具"。

**二是压 Δ 的杠杆极大**：`Δ` 从 20k 压到 1k，总量从 462k 降到 `42k + 1k×21 = 63k`，省 86%。而压 `P0` 的杠杆小得多，因为它只乘轮数、不乘累积。

这也是为什么"结果裁剪"是这类系统里投入产出比最高的一件事：它同时改善成本和上下文质量（模型不被无关字段淹没）。

<a id="answer-3"></a>

### 2.3 三种压缩各丢什么？

**不是三选一，是三层：先用不丢信息的，再用丢得少的，最后才用丢得多的。**

**截断（保头尾）**

**做法**　头部留任务与关键结论，尾部留最近 k 轮原文；单条结果保头 N 行 + 尾 M 行

**丢掉什么**　中间过程与因果链：模型知道结论，不知道为什么

**代价**　零模型成本；可能删掉后来才需要的细节

**适用**　长日志、长列表、探索型任务

---

**摘要（小模型压缩）**

**做法**　每条结果过一遍小模型或规则，压成固定字段的 3–5 行

**丢掉什么**　原文措辞、边界条件、可回溯性

**代价**　一次额外调用（延迟 + 钱），有损不可逆

**适用**　多轮调研、需要保留语义脉络

---

**引用句柄（id / 指针）**

**做法**　结果落外部存储，回填只给 id + 一行摘要 + 怎么取

**丢掉什么**　即时可见性：模型得再花一轮去取

**代价**　多一次往返；模型可能忘取或取错 id

**适用**　大结果、可重放的确定性数据

截断丢的是**因果**：模型留着结论却丢了路径，容易把已经失败过的尝试再来一遍。它的优点是便宜且可预测——你知道自己删了什么。

摘要丢的是**可核查性**：摘要里的一句概括无法回溯原文，出错时定位不到源头，审计也过不去。所以摘要必须带句柄，且模板要固定字段（对象 / 关键数值 + 单位 / 状态 / 错误码 / 一句话结论），别让模型自由发挥。

句柄丢的是**即时性**：多一轮往返，而且模型可能忘了取，或者取错 id。句柄策略必须配"取用提示"，例如在摘要里写"需要明细时调用 `fetch_tickets(cursor=...)`"，并且**真的注册那个工具**——否则句柄是死链，模型只能编。

组合顺序是固定的：头部任务 + 最近 1–2 轮原文 + 更早轮摘要（每条带句柄）+ 关键数值结构化单存。越靠前的越不该压缩。

成本要按"每轮省下的 token × 剩余轮数"算，而不是按单次压缩成本算：第 3 轮做的一次摘要，会在后面 4 轮里持续生效；第 6 轮才做的摘要，只能省一轮。

### 2.4 什么时候该结束？

**四道闸门，任一触顶就收束：步数、token 预算、墙钟时间、金额预算；再加一条"无进展检测"。**

只设步数不够——一步可能很贵（比如一次读了整份文档）。只设 token 预算也不够——它允许模型用 50 次廉价调用磨到预算上限，用户体验是"卡了十分钟"。

无进展检测是这四道闸里最容易被跳过的：连续 2–3 轮的工具名、参数哈希、结果哈希高度相似，就判定空转，收束成"没查到"。没有这条，模型会在一个不存在的工单号上查到预算耗尽。

终止判定也不能只听模型说 done。加一个结构化检查（任务 checklist 是否满足）+ 兜底回答模板，否则模型会在信息不足时强行宣布完成——它不是撒谎，是历史里没有反证。

收束本身也是产出：预算耗尽时输出"已知 / 未知 / 下一步建议"，比抛 500 或硬编一个答案体面得多，也更容易被用户接受。

反直觉的一条：**尽早失败比多跑 5 轮更省钱**。多跑的 5 轮里，往往有 4 轮在重复已经排除的路径，而每轮还比上一轮贵。

每次终止都记原因（完成 / 步数 / 预算 / 无进展 / 超时），否则你永远不知道该优化哪道闸；这也是评测集分层的依据。

| 终止原因 | 用户看到什么 | 系统该查什么 |
|---|---|---|
| max_steps | "已尽力，以下是已知信息" | 哪一步开始没有新增信息 |
| budget | "查询成本已达上限" | Δ 是否失控、工具是否返回全量 |
| no_progress | "没有查到相关记录" | 工具参数是否正确、数据源是否有该记录 |
| timeout | "处理超时" | 模型慢还是工具慢，超时值是否过小 |

<a id="part-3"></a>

## 3. 最小可复现实验

实验构造 6 轮对话，比较两条曲线：全部结果原样回填，和"截断 + 句柄"。用字符数近似 token（中英混排经验比例约 1 token ≈ 1.5–2 字符，这里取 1.7，只用于比较曲线形状，不作为计费依据）。

mock 模拟的是**消息组装层**：它不调用模型，只按两种策略构造每轮 prompt 并统计体积。

```python
import json

TOOL_DEFS = "x" * 6_000          # 工具定义 + system 的固定开销（字符）
FULL_ROWS = 200                  # 工单条数

def ticket_list(n=FULL_ROWS) -> str:
    row = ('{"id":"T-7712","status":"open","tag":"refund","owner":"U-88213",'
           '"sla":"2026-11-10T12:00:00+08:00","amount_cents":1999,"note":"客户催"}')
    return "[" + ",".join(row.replace("T-7712", f"T-{7700+i}") for i in range(n)) + "]"

def full_result() -> str:
    return ticket_list()          # 一次 200 条，约 2 万字

def clipped_result() -> str:
    first = ticket_list(1)        # 只回 1 条样本 + 句柄 + 分页提示
    return (f'{{"count":200,"sample":{first},'
            f'"handle":"tk_7f3a","next":"fetch_tickets(cursor=tk_7f3a,page=2)"}}')
```

两条策略都是"每轮把历史拼进 prompt"，区别只在结果回填的体积：

```python
def run(strategy: str, turns: int = 6) -> list[int]:
    history: list[str] = []
    prompts: list[int] = []
    for i in range(turns):
        result = full_result() if strategy == "full" else clipped_result()
        prompt = len(TOOL_DEFS) + sum(len(h) for h in history) + len(result)
        prompts.append(prompt)
        history.append(result)                    # append-only：这就是平方的来源
    return prompts

def tokens(chars: int) -> int:
    return round(chars / 1.7)                     # 经验近似，仅用于比较

for name in ("full", "clipped"):
    ps = run(name)
    total = sum(ps)
    print(f"{name:8s} 每轮 char={ps}")
    print(f"{name:8s} 累计 char={total}  ≈{tokens(total)} tok  "
          f"峰值 char={max(ps)} ≈{tokens(max(ps))} tok")
```

预期输出（数字由上面的常量决定，可直接复算；单条工单 133 字符，200 条约 2.64 万字符）：

```
full     每轮 char=[32401, 58802, 85203, 111604, 138005, 164406]
full     累计 char=590421  ≈347306 tok  峰值 char=164406 ≈96709 tok
clipped  每轮 char=[6221, 6442, 6663, 6884, 7105, 7326]
clipped  累计 char=40641  ≈23906 tok  峰值 char=7326 ≈4309 tok
```

从输出读三件事。第一，全量回填的每轮增量恒定（2.64 万字符），但**累计是三角形**：6 轮下来 59 万字符，是句柄策略的 14.5 倍。这就是平方项的直观形状。

第二，峰值决定"能不能跑完"：全量策略第 6 轮单次 prompt 就 16.4 万字符（≈9.7 万 token），再跑两轮就撞窗；句柄策略的峰值随轮数线性爬升，但每轮只加 221 字符，跑 20 轮也只有 1 万出头。

第三，句柄策略看起来"免费"，其实把成本挪到了别处：模型需要明细时得再调一次 `fetch_tickets`，多一次往返（多一轮 `P0 + Δ`），而且它可能忘取。所以真实系统是混合的：最近 1–2 轮给原文，更早的给句柄。

实验用的是短工单（每条 133 字符），真实场景里每条还带正文描述，绝对值会大一个量级，但两条曲线的**形状**一样——平方项来自"重发历史"，与单条多大无关。

再补一条曲线，看"摘要"处在什么位置：

```python
def summarize(result: str) -> str:
    rows = json.loads(result)
    return json.dumps({"count": len(rows), "ids": [r["id"] for r in rows][:5]},
                      ensure_ascii=False)

def run3(turns=6):
    for name, fn in (("full", full_result), ("clipped", clipped_result),
                     ("summary", lambda: summarize(full_result()))):
        hist, ps = [], []
        for _ in range(turns):
            r = fn()
            ps.append(len(TOOL_DEFS) + sum(map(len, hist)) + len(r))
            hist.append(r)
        print(f"{name:8s} 累计={sum(ps):>7} 峰值={max(ps):>7} 末轮增量={len(r):>6}")

run3()
```

输出（`summary` 每轮结果只有 73 字符）：

```
full     累计= 590421 峰值= 164406 末轮增量= 26401
clipped  累计=  40641 峰值=   7326 末轮增量=   221
summary  累计=  37533 峰值=   6438 末轮增量=    73
```

摘要和句柄在同一量级，差别不在成本而在**信息保真度**：摘要给你"有多少条、前几个 id"，句柄给你"样本原文 + 取明细的入口"。前者不可回溯，后者可按需展开。

可以自己改一处验证：把 `clipped_result()` 里的 sample 从 1 条改成 20 条，峰值从 7,326 涨到约 22,500，累计从 4.06 万涨到 9.37 万——**"样本条数"是句柄策略里唯一要调的旋钮**，它决定模型能直接看到多少，以及压不压得住。

<a id="part-4"></a>

## 4. 生产实现

生产上要同时管四件事：预算怎么分、历史怎么裁、结果怎么瘦、什么时候停。下面按这个顺序给骨架。

第一，先分预算再压缩。没有配额的上下文管理，最后一定变成"谁最后写谁赢"：

```python
BUDGET = {
    "system_tools": 0.12,     # system + 工具定义（经验配额）
    "recent_turns": 0.40,     # 最近 1–2 轮原文
    "history": 0.30,          # 压缩后的历史
    "output_reserve": 0.18,   # 输出也要占窗口
}
# 配额之和 < 1，剩余是安全边际；超了先动 history，最后才动 system_tools
```

不分配额会怎样：工具定义越加越多、历史越滚越长，两边互相挤，最后在某轮突然超窗；而此时你既不知道该删谁，也没有留输出空间。

第二，裁剪顺序不能反：先做无损的（字段白名单、去重），再做有损的（摘要、句柄）：

```python
KEEP = {"id", "status", "tag", "owner", "sla", "amount_cents"}   # 白名单，按任务定

def shrink(msg):
    """无损瘦身：只留下一步要用的字段；剥掉 note/附件/原始 payload"""
    if msg["role"] != "tool":
        return msg
    try:
        rows = json.loads(msg["content"])
    except Exception:
        return msg
    if isinstance(rows, list):
        rows = [{k: r[k] for k in KEEP if k in r} for r in rows]
    return {**msg, "content": json.dumps(rows, ensure_ascii=False)}

def fit_history(msgs, budget_tokens, policy):
    msgs = [shrink(m) for m in msgs]                  # ① 无损
    msgs = dedupe_by_tool_args(msgs)                  # ② 同参重复调用折叠
    while count_tokens(msgs) > budget_tokens:
        target = pick_compressible(msgs, skip_recent=2)   # 跳过最近 1–2 轮
        if target is None:
            return msgs, "cannot_fit"                 # 压不动就交回外层，别假装成功
        msgs = replace(msgs, target, policy.compress(target))
    return msgs, "ok"
```

计数与去重要放在裁剪之前，否则你在拿错误的数字做决策：

```python
def count_tokens(msgs) -> int:
    # 生产上换厂商计数接口或本地 tokenizer；不要用 len/2 估，误差会毁掉预算
    return sum(len(json.dumps(m, ensure_ascii=False)) for m in msgs) // 2

def dedupe_by_tool_args(msgs):
    seen, out = {}, []
    for m in msgs:
        if m["role"] == "assistant" and m.get("tool_calls"):
            key = json.dumps([[c["function"]["name"], c["function"]["arguments"]]
                              for c in m["tool_calls"]], sort_keys=True)
            if key in seen:                       # 同参重复调用 → 折叠成指针
                seen[key] += 1
                continue
            seen[key] = 1
        out.append(m)
    return out
```

不写 `shrink` 会怎样：`note`、附件 URL、原始 payload 全留在历史里，它们对下一步决策零贡献，却每轮都计费。不写 `dedupe_by_tool_args` 会怎样：同一个查询被"再确认一次"，两三份一样的结果永久留在历史里，模型还会开始自我引用。

第三，结果裁剪器放在工具出口，而不是上下文入口——出口裁一次，后面每轮都省：

```python
def clip_tool_result(name, rows, limit=20):
    if not isinstance(rows, list):
        return rows
    if len(rows) <= limit:
        return rows
    handle = store.put(name, rows)                    # 外部存储，可重放
    return {"count": len(rows), "sample": rows[:limit],
            "handle": handle, "next": f"fetch_{name}(cursor={handle})"}
```

不写这个裁剪器会怎样：工具"返回完整对象"的惯性会一直传到上下文里，一次列表查询就能吃掉半窗；而且下游没有 `fetch` 工具时，模型只能靠 sample 猜，猜错后你会以为是模型笨。

第四，终止判定要能说清"为什么停"：

```python
def should_stop(state, budget, k=2):
    if state.steps >= budget.max_steps:
        return "max_steps"
    if state.tokens >= budget.max_tokens or state.cost >= budget.max_cost:
        return "budget"
    if state.elapsed_s >= budget.max_seconds:
        return "timeout"
    sigs = [(s.tool, s.args_hash, s.result_hash) for s in state.recent[-k:]]
    if len(sigs) == k and len(set(sigs)) == 1:
        return "no_progress"                          # 同工具同参数同结果，重复 k 次
    if not state.has_new_information(window=3):
        return "stalled"                              # 更宽松的版本：结果集合无新增
    return None
```

`should_stop` 需要一个能回答"有没有新信息"的状态对象，否则你只能数轮数：

```python
@dataclass
class RunState:
    steps: int = 0
    tokens: int = 0
    cost: float = 0.0
    elapsed_s: float = 0.0
    recent: list = field(default_factory=list)     # (tool, args_hash, result_hash)
    seen: set = field(default_factory=set)

    def has_new_information(self, window=3) -> bool:
        return any(s.result_hash not in self.seen for s in self.recent[-window:])
```

不写 `no_progress` 会怎样：模型会在一个不存在的工单号上反复查，用 20 轮把预算烧完，最后输出"未找到"——它付出了 20 倍的价钱，得到一句它第 2 轮就该说的话。

第五，长任务要能跨会话续。把计划、已完成步骤、关键产物 id 写进外部存储，上下文里只放"当前要做什么 + 指针"；恢复时重建最小上下文（目标 + 进度摘要 + 未完成步骤 + 句柄），不要把上次全部历史灌回来——那等于把平方成本再付一遍。

外置状态要带 schema 版本和 TTL，否则问题会从"上下文爆炸"变成"状态库爆炸"。

<a id="part-5"></a>

## 5. 边界与失效

**摘要丢关键字段**

**失效原因**　否定（"未找到"被压成"查询完成"）、条件（"仅当 A 时"）、单位、错误码最容易被压掉

**替代做法**　摘要模板固定字段；关键数值不进摘要，单独结构化存；摘要带句柄

---

**工具定义本身就是大头**

**失效原因**　20 个工具的定义每轮都重发，且与当前任务无关；缓存只是打折，不减量

**替代做法**　按意图分组按需加载、description 压到一句话、长枚举挪到"需要时再取"的工具里

---

**跨会话续跑**

**失效原因**　上下文不跨请求保留，进程重启即失忆；把全部历史灌回来成本翻倍

**替代做法**　外置状态（计划/进度/句柄）+ 恢复时重建最小上下文 + 版本化

---

**结果本身是证据（法条、引用、代码 diff）**

**失效原因**　摘要后无法引用，截断后无法核对，错一个字就是事故

**替代做法**　句柄 + 原文存储；上下文里只放"已核对/未核对"的状态标记

---

**前缀缓存被中途改动**

**失效原因**　system 或工具顺序一变，缓存整段失效，成本瞬间翻倍

**替代做法**　冻结前缀，动态内容只追加在历史尾部；工具定义按稳定顺序序列化

---

**多 agent 共享上下文**

**失效原因**　每个子 agent 的结果都回填到主上下文，膨胀速度不是 1 条/轮而是 N 条/轮

**替代做法**　子 agent 只回传结论 + 句柄；明细留在子 agent 的存储里

这张表里最容易翻车的是"结果本身是证据"。压缩策略的默认假设是"信息可再生"，而引用、法条、合同条款恰恰不可再生——压错了不是效率问题，是正确性问题。

还有一条容易被忽略：**压缩会改变模型的推理路径**。同一份结果，全量给和摘要给，模型接下来的调用可能完全不同；所以在切换压缩策略时，必须跑一遍回归集，比较端到端成功率而不是只看 token 降了多少。

压缩率本身不是指标。压到 20% 但任务失败率翻倍的方案是负收益；反过来，把 Δ 压一半而成功率不变，才是真正的优化。

<a id="part-6"></a>

## 6. 方案对比

**每轮增量**

**全量回填**　原始大小

**截断（保头尾）**　常数（受 N/M 控制）

**摘要**　小且稳定

**句柄 + 按需取**　极小

---

**信息保真**

**全量回填**　完整

**截断（保头尾）**　丢中段因果

**摘要**　丢措辞与边界

**句柄 + 按需取**　丢即时性，可取回

---

**延迟**

**全量回填**　随轮数变慢

**截断（保头尾）**　稳定

**摘要**　多一次小模型调用

**句柄 + 按需取**　多一次往返

---

**实现复杂度**

**全量回填**　零

**截断（保头尾）**　低

**摘要**　中（模板 + 小模型）

**句柄 + 按需取**　中（存储 + fetch 工具）

---

**主要失败模式**

**全量回填**　撞窗、成本爆炸

**截断（保头尾）**　模型重复已排除的路径

**摘要**　摘要失真、审计断链

**句柄 + 按需取**　模型忘取/取错

---

**适用规模**

**全量回填**　3 轮以内的短任务

**截断（保头尾）**　长日志排查

**摘要**　多轮调研

**句柄 + 按需取**　大结果、可重放数据

选型的判断句：**3 轮以内不要做压缩**（协调成本大于收益）；**10 轮以上不做句柄一定撞窗**；**结果不可再生时必须句柄 + 原文**。

表里没列的第五种形态是"整轮状态外置 + 每次重建"：上下文里只放目标、进度摘要和句柄，明细全在外部存储。它的每轮增量最小、保真度最高，代价是要自己实现状态机、版本迁移与重放幂等——通常只有小时级长任务才值得。

四种形态不是互斥的。真实系统常见组合是"最近两轮全量 + 更早摘要 + 大结果句柄 + 长任务外置状态"，判断标准只有一个：这一步的信息，下一步真的会用到吗。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能说出工具结果会追加进历史、每轮重发，所以上下文会涨；知道要做截断或摘要；知道设步数上限。

**良好**：能写出 `n·P0 + Δ·n(n-1)/2` 并解释两项的来源，能说出三种压缩各丢什么，能给出"先无损后有损、跳过最近两轮"的顺序，能列出四道闸门。

**优秀**：主动指出固定开销（工具定义）在小轮数时占比很高、压 Δ 的杠杆远大于压 P0；能解释"历史 append-only 且没有组件负责删"是结构性原因；能给出无进展检测的判据与"收束也是产出"的处理方式；最后能说清边界——证据类结果不能摘要、跨会话要外置状态、前缀缓存怕改前缀。

**三个常见错答**：

- "上下文窗口够大就不用管"——窗口变大只是把撞墙的轮数往后推，平方项不变；而且长上下文本身会让模型抓错重点。
- "摘要一下就解决了"——摘要丢的常是否定、条件、单位这类要命信息，且不可回溯；没有模板和句柄的摘要是在制造新的 bug。
- "多跑几轮模型总能想出来"——边际成本随轮数线性上升、边际收益递减，多数任务在第 3–5 轮就已经收敛，多跑的是重复路径。

<a id="part-8"></a>

## 8. 延伸阅读

- Anthropic, *Effective context engineering for AI agents*（上下文预算、压缩与子 agent 的工程口径）：<https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents>
- Liu et al., *Lost in the Middle: How Language Models Use Long Contexts*（长上下文里中段信息被忽略的实证）：<https://arxiv.org/abs/2307.03172>
- Packer et al., *MemGPT: Towards LLMs as Operating Systems*（把上下文当内存管理、外置存储与换页思路）：<https://arxiv.org/abs/2310.08560>
- Yao et al., *ReAct: Synergizing Reasoning and Acting in Language Models*（多轮"想—做—看"循环的原型）：<https://arxiv.org/abs/2210.03629>
- OpenAI Prompt Caching 文档（前缀命中的条件与计费口径）：<https://platform.openai.com/docs/guides/prompt-caching>
- Model Context Protocol 规范（工具结果的结构与体积控制，跨实现参照）：<https://modelcontextprotocol.io/specification>
