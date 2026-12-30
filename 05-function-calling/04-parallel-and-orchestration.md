# 04 并行调用与依赖编排

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 模型一次返回三个 `tool_call`，不代表这三个调用能同时发出去——它只做了语义联想，没有做依赖分析。真正决定并发形状的是你的资源模型：读写性质、资源键、事务边界。
>
> 本篇的判断：**默认串行；只有"全部只读 + 资源键互斥 + 无数据依赖"三条同时成立才并发；写调用按资源键分组；超时的写调用要标成"结果未知"，而不是"失败"。**

**读完能回答**

- 模型凭什么判断两个调用独立
- 读写幂等的并发矩阵长什么样
- 部分失败怎么回填

<a id="part-1"></a>

## 1. 一个真实场景

机票预订 agent 上线第二周，客服转来一条投诉：用户被扣了 1280 元，订单却停在"未出票"。模型一轮里同时给了三个调用——`search_flights`（查航班）、`check_seats`（查余票）、`charge`（扣款），开发者图省事，一句 `asyncio.gather(*tasks)` 全并发了。

```
t+0.00  dispatch     3 calls → search_flights / check_seats / charge
t+0.41  charge       ok       order=A8831 amount=1280.00 txn=T-77120
t+3.02  check_seats  Timeout  GDS 余票接口 p99=2.8s（第三方整点批量同步时到 6s）
t+3.02  gather       raised   TimeoutError 被外层循环捕获，回填"工具调用失败"
t+3.02  loop         判定本批失败 → 向用户返回"预订失败，请重试"
```

链路上有三个独立的错误叠在一起。第一，`gather` 是 fail-fast：一个任务抛异常，异常立刻抛给 `await` 方，**其余任务不会被取消，会继续在后台跑完**——循环以为整批失败，扣款却在 200ms 后提交成功。

第二，整批结果被丢掉，一条都没回填；用户看到"失败"重试一次，`charge` 又没带幂等键，于是再扣 1280。第三，`check_seats` 超时只意味着"没执行"，`charge` 超时却可能是"执行了但结果未知"，代码把两者压进同一个 `except`。

两周内 3 起，金额不到 4 千，但每一单都要人工对账退款。三个根因正好对应本篇四节机制：并发判定、读写矩阵、资源键、失败回填。**这篇要解决的就是它：把"并行"从模型的一句话变成工程侧一张可解释、可回滚的执行计划。**

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 模型凭什么判断"这两个调用互不依赖"？

**它什么都没判断——独立性是训练出来的语义联想，不是对你这套系统做的依赖分析。**

模型的输出是一次前向解码：它在一个 assistant 消息里连续生成 N 个 `tool_call` 块，生成第 2 个块时，第 1 个块的结果还不存在（要等你的代码执行完、再作为 tool 消息进下一轮）。所以它没机会"看过 A 的返回再决定 B 的参数"。

它能依据的只有三样：工具名与描述的语义关系、参数是否来自用户原话、训练数据里这些调用成对出现的统计规律。`search_flights` 和 `check_seats` 都吃 `flight_no`，语料里几乎总成对出现，它就一起发。这是模式补全，不是约束求解。

证据在协议层：一次响应里的 `tool_calls` 是数组，元素之间没有任何"依赖"字段的位置。

厂商开关（OpenAI 的 `parallel_tool_calls`、Anthropic 的 `tool_choice.disable_parallel_tool_use`，以官方文档为准）只控制"允不允许一次给多个"，不控制"哪几个能一起跑"——协议里没有表达依赖的位置，填空的人是你。

由此三条推论。一，模型的并行意图只是**候选**，删改不必征得它同意。二，依赖信息全在你的系统里（读写标注、资源键、事务边界），必须外置成元数据。三，若某调用参数必须来自另一调用的返回，模型单轮做不到，只会**编一个合理的值**，而这种"假独立"比串行危险得多。

所以工程上：把"并行"实现成一个 planner，输入是调用列表、工具元数据、参数里的引用占位符，输出是分层计划；模型只提议调用，不负责排序。

```mermaid
flowchart TD
    A["assistant 返回 N 个 tool_call"] --> B["planner：读元数据 + 扫参数引用"]
    B --> C{"三条成立？<br>只读 / 键不重叠 / 无 ref"}
    C -->|"是"| D["并发层：每个工具一份信号量<br>单调用超时 + 异常隔离"]
    C -->|"否"| E["按资源键分组 + 拓扑分层<br>同键串行，异键同层"]
    D --> F["Outcome(call_id, status, content)"]
    E --> F
    F --> G["按 tool_call_id 逐条回填<br>顺序还原"]
    G --> H["下一轮请求"]
    style D fill:#e8f4ff
    style E fill:#fff3e0
    style G fill:#d4edda
```

<a id="answer-2"></a>

### 2.2 读、写、幂等三类调用，哪些能并发？

**判定不看工具叫什么名字，看三件事：会不会改变状态、改的是哪个资源、重复执行会不会多一次副作用。**

读读并发最安全，但两个前提常被忽略。

一是读不能有资源独占：同一浏览器实例、同一游标式数据库连接、同一 REPL 会话，两个"读"并发也会互相踩，因为中间状态共享。

二是业务上要能接受快照不一致：两个读并发，一个看到扣款前、一个看到扣款后，合并出的报表自相矛盾——这在财务类 agent 里不是理论问题，是每周都会出现的。

读写并发是最常见的隐性错误。读落在写前还是写后取决于调度，业务上表现为"偶发查到旧值"，复现不了，两条调用都显示 success。写写并发是数据问题：后写覆盖前写、乐观锁冲突，或两条写各自成功却合起来违反不变量——两笔退款加起来超过订单金额。

幂等写是唯一"有条件并发"的一类，但条件比多数人以为的窄。

两个调用带同一幂等键（idempotency key），下游保证同键只生效一次，并发重复不会多扣钱；可幂等只保证"不重复"，不保证"顺序"，也不保证中间态一致。幂等键不同却改同一对象时，并发依然危险——把幂等当并发安全的充分条件，是常见失分点。

**只读**

**只读**　✅ 可并发（需快照容忍 + 无独占资源）

**幂等写（同键）**　⚠️ 可并发，结果不确定（读到前后皆可能）

**幂等写（不同键 / 无键）**　❌ 串行，或接受脏读并显式标注

**非幂等写**　❌ 串行

---

**幂等写（同键）**

**只读**　⚠️ 同上

**幂等写（同键）**　✅ 可并发（依赖下游去重窗口）

**幂等写（不同键 / 无键）**　❌ 串行

**非幂等写**　❌ 串行

---

**幂等写（不同键）**

**只读**　❌ 串行

**幂等写（同键）**　❌ 串行

**幂等写（不同键 / 无键）**　⚠️ 仅当资源键不同才可并发

**非幂等写**　❌ 串行

---

**非幂等写**

**只读**　❌ 串行

**幂等写（同键）**　❌ 串行

**幂等写（不同键 / 无键）**　❌ 串行

**非幂等写**　❌ 串行（异资源键可并发，需业务确认）

读法只有一句：**左上角那一格是无条件安全的，其余每格都带条件**，条件写不进表格，就得写进代码。注意"幂等写（不同键）"这一行：它跟只读并发也要串行，因为两个不同键改同一行时，下游去重帮不上忙，最终值取决于谁后写。

所以工程上：工具注册时标注 `read_only` 与 `resource`（资源键模板），planner 只给"同层 + 键不相交 + 全部只读"的调用开并发；写调用按资源键分组、组内串行；幂等键在**调用前**生成并落进调用记录——事后补的键对不上，等于没有。

<a id="answer-3"></a>

### 2.3 按资源键串行是怎么做的？

**并发单位既不是工具，也不是调用，而是资源：同键串行、异键并行，键由参数渲染得到。**

"写操作不能并发"这条规则太粗，粗到会让 agent 退化成单线程队列：三个不同订单的退款互不相干，串行纯属白等。

资源键（resource key）把"写"切成互不重叠的桶：`refund_order` 的键是 `order:{order_id}`，`write_file` 是 `file:{path}`，`transfer` 要两个——`account:{from}` 与 `account:{to}`，因为转账同时改两个账户。

同桶串行、跨桶并行，这就是锁条带化（lock striping）在 agent 执行器里的用法。实现分三层：进程内用 `asyncio.Lock` 的字典，键不存在就建；多实例用 Redis `SET key NX PX ttl` 做租约锁，**必须带过期时间**，否则进程被 kill 就把订单永久锁死。

要跟人工后台共用锁时，只能落到数据库行锁或业务侧悲观锁，因为锁的边界必须覆盖所有写入者，而不只是你的 agent。三层都要处理同一个问题：多把锁的获取顺序——甲先要 `order:A` 再要 `order:B`，乙反过来，就死锁。

办法是获取前对键排序、按序申请；或更省事——一个调用要两把锁时整段视为不可并行，直接排队尾。死锁在 agent 里更隐蔽：两个调用来自同一轮，是调度器主动并发的，冲突概率随会话数上升，现场却只显示"任务卡住"。

```python
import asyncio
_locks: dict[str, asyncio.Lock] = {}

async def with_keys(keys: list[str], fn):
    keys = sorted(set(keys))                    # ① 排序：固定顺序，消除环路
    locks = [_locks.setdefault(k, asyncio.Lock()) for k in keys]
    for lk in locks:                            # ② 按序逐个拿，中间不 await 别的资源
        await lk.acquire()
    try:
        return await fn()
    finally:
        for lk in reversed(locks):
            lk.release()
```

这段代码故意没做超时和引用计数，而这两样生产里都不能省。不写超时，一个卡住的下游会让整条资源键永久不可用；不做引用计数，`_locks` 会随订单号无限增长。生产版要么给锁加 TTL，要么用 `WeakValueDictionary` + LRU。

所以工程上：渲染函数必须能处理参数缺失——缺了就退化成全局键，宁可串行；键的粒度要跟业务不变量对齐，业务保证"同一订单的写必须有序"，键就必须是订单号，不能是"退款"这个工具名。

<a id="answer-4"></a>

### 2.4 部分失败为什么必须逐个回填？

**因为模型是根据"历史里有没有结果"来决定下一步的：整批失败等于告诉它"什么都没发生"，它就会把已经生效的副作用再执行一遍。**

一个写调用超时，实际有三种状态：没执行；执行了但结果没回来；执行了且部分生效（扣款成功、出票失败）。这三种状态对下一步的要求完全不同——第一种可安全重试，第二种必须先查再决定，第三种要走补偿（退款、冲正）。

执行器如果把三者压成"失败"，模型拿到的就是语义错误的世界模型，而它唯一能做的合理动作是重试。

逐个回填（per-call backfill）补的正是这个损失：每个 `tool_call_id` 配一条结果消息，失败也给结构化错误——错误码、人话、是否可重试、**副作用状态**（`not_executed` / `committed` / `unknown`）。

模型下一轮看到"扣款已成功 txn=T-77120，余票查询超时未执行"，只会去重查余票，而不是重扣一次款。这比任何提示词技巧都有效，因为它把真相放进了上下文。

回填还有两个细节。一是**顺序**：消息按原始下发顺序排，而不是按完成顺序；完成顺序是运行时偶然，提示词顺序是稳定输入，顺序稳定前缀缓存才容易命中（见 06 篇）。

第二是**完整性**：一批 N 个调用必须回填 N 条结果。有的厂商校验"每个 tool_call 都有对应的 tool 消息"，少一条直接 400；有的静默接受，然后模型在缺条的历史上**编造**那条结果——后者难查一个量级。

所以工程上：执行器的返回类型不是"结果或异常"，而是"每个 call_id 一个 Outcome"，异常在单任务边界内被吸收；回填前断言 id 集合相等，缺的补一条 `status=not_executed`。

<a id="part-3"></a>

## 3. 最小可复现实验

实验模拟三个工具：慢查询（2.0s）、必抛错的上游（0.3s）、带幂等键的写（0.5s，记进内存台账）。对比直接 `gather` 与"按资源分组 + 单调用超时 + 异常隔离"。mock 只模拟**工具执行层**，不涉及模型。

```python
import asyncio, time, uuid

LEDGER: list[tuple[str, str, float]] = []      # (idem_key, order_id, amount)
CALLS = [
    {"id": "c1", "name": "search_seats", "args": {"flight": "CA1831"}},
    {"id": "c2", "name": "check_rate",   "args": {"flight": "CA1831"}},
    {"id": "c3", "name": "charge",       "args": {"order": "A8831", "amount": 1280.0}},
]

async def search_seats(flight):                 # 慢：2s，模拟 GDS 余票接口
    await asyncio.sleep(2.0)
    return {"seats": 3}

async def check_rate(flight):                   # 快但必炸：模拟上游 502
    await asyncio.sleep(0.3)
    raise RuntimeError("upstream 502 from fare-service")

async def charge(order, amount, idem_key):      # 幂等写：同键只记一次
    await asyncio.sleep(0.5)
    if not any(k == idem_key for k, *_ in LEDGER):
        LEDGER.append((idem_key, order, amount))
    return {"txn": "T-77120"}

TOOLS = {"search_seats": search_seats, "check_rate": check_rate, "charge": charge}


async def naive(batch):
    async def call(c):                     # 每次尝试都新生成幂等键 ← 这就是 bug
        args = {**c["args"], "idem_key": str(uuid.uuid4())} if c["name"] == "charge" else c["args"]
        return await TOOLS[c["name"]](**args)
    return await asyncio.gather(*[call(c) for c in batch])   # 默认 fail-fast，其余不取消
```

第一版要复现"异常抛了、副作用还在跑"，所以 `naive` 抛异常后不能立刻退出进程，要等 1 秒再查台账——这正是真实服务的形态：请求线程抛了，事件循环还在转。

```python
async def exp_naive():
    t0 = time.perf_counter()
    try:
        await naive(CALLS)
    except Exception as e:
        print(f"[naive] t+{time.perf_counter()-t0:.2f}s raised {type(e).__name__}: {e}")
    print("[naive] 回填条数 = 0（整批丢弃）")
    await asyncio.sleep(1.0)                    # 等后台的 charge 跑完
    print("[naive] 用户看到\"失败\"，重试同一批 → 再发一次 charge")
    await naive([CALLS[2]])
    print(f"[naive] t+{time.perf_counter()-t0:.2f}s ledger={[(o, a) for _, o, a in LEDGER]}")

async def exp_guarded():
    t0 = time.perf_counter()
    layer = [asyncio.create_task(run_one(c, timeout_s=1.5)) for c in CALLS]
    outs = await asyncio.gather(*layer, return_exceptions=True)
    print(f"[guarded] t+{time.perf_counter()-t0:.2f}s outcomes={len(outs)}")
    for o in outs:
        print(f"  {o}")
    return outs

async def run_one(call, timeout_s):
    name = call["name"]; write = name == "charge"
    args = {**call["args"], "idem_key": "c3:charge"} if write else call["args"]  # 调用前定死
    try:
        raw = await asyncio.wait_for(TOOLS[name](**args), timeout_s)
        return f"{call['id']} ok {raw}"
    except Exception as e:                 # 超时也走这里：失败照样回填，不整批丢
        return f"{call['id']} fail {type(e).__name__} side_effect={'unknown' if write else 'not_executed'}"
```

```python
async def main():
    print("=== A. 直接 gather ===")
    await exp_naive()
    LEDGER.clear()
    print("=== B. 分组 + 单调用超时 + 异常隔离 ===")
    outs = await exp_guarded()
    todo = [c for c, o in zip(CALLS, outs) if " fail " in o]
    print(f"[guarded] 只需重跑 {len(todo)} 个：{[c['id'] for c in todo]}")
    retried = await run_one(CALLS[0], timeout_s=2.5)     # 只补未执行的那条
    print(f"[guarded] retry c1 → {retried}")
    print(f"[guarded] ledger={[(o, a) for _, o, a in LEDGER]}")

asyncio.run(main())
```

预期输出（耗时随机器浮动）：

```
=== A. 直接 gather ===
[naive] t+0.30s raised RuntimeError: upstream 502 from fare-service
[naive] 回填条数 = 0（整批丢弃）
[naive] 用户看到"失败"，重试同一批 → 再发一次 charge
[naive] t+1.80s ledger=[('A8831', 1280.0), ('A8831', 1280.0)]   # 扣了两次
=== B. 分组 + 单调用超时 + 异常隔离 ===
[guarded] t+1.50s outcomes=3
  c1 fail TimeoutError side_effect=not_executed
  c2 fail RuntimeError side_effect=not_executed
  c3 ok {'txn': 'T-77120'}
[guarded] 只需重跑 2 个：['c1', 'c2']
[guarded] retry c1 → c1 ok {'seats': 3}
[guarded] ledger=[('A8831', 1280.0)]                              # 仍是一条
```

从输出能读出三件事。第一，`naive` 在 0.30s 把异常抛给调用方，`charge` 却在 0.50s 完成并写进台账——**异常传播和任务取消是两件事**。循环若此时已向用户返回"失败"，重试就是第二次扣款。

第二，1.5s 超时在 1.5s 掐断 `search_seats`，但**取消不等于没发生**：写调用被取消时可能正落在"请求已发出、响应未收到"的窗口里。

所以超时的写必须标 `side_effect=unknown`，下一步先查台账；把超时压到 0.3s 会看到 `unknown` 与真实台账不一致，这就是要加"写前查、写后对账"的原因。

第三，`guarded` 回填 3 条、`naive` 回填 0 条；重试只重跑失败的两条（`c1`、`c2`），`c3` 因历史里已是 `committed` 不再重跑。整批丢弃的代价，是模型把已生效的扣款再执行一次。

<a id="part-4"></a>

## 4. 生产实现

生产执行器要同时解决四件事：判依赖、限并发、隔离失败、可审计。下面省略注册与序列化，只留决定正确性的部分。先定元数据——没有它，执行器只能靠工具名猜，猜错的代价是脏数据：

```python
from dataclasses import dataclass, field

@dataclass
class ToolSpec:
    name: str
    fn: callable
    read_only: bool
    resource: str | None = None        # "order:{order_id}" / "file:{path}" / None
    idempotent: bool = False
    timeout_s: float = 3.0            # 由下游 p99 反推，不是拍的
    max_concurrency: int = 8          # 按下游配额反推

def resource_keys(spec, args) -> list[str]:
    if not spec.resource:
        return ["*"]                   # 无键视为全局独占：宁可串行
    try:
        return [spec.resource.format(**args)]
    except KeyError:
        return ["*"]
```

不写 `resource_keys` 的降级分支会怎样：模型少给一个 `order_id`，渲染抛 `KeyError`，整批失败；或在 `except` 返回空列表，写调用拿到"无资源键"，跟任何调用都能并发——一个字段缺失静默变成并发漏洞。

接着分层。数据依赖要有显式表达：参数里出现 `{"$ref": "c1"}` 就说明这个调用在等 `c1`；同一资源键上有写，就把该资源的后续调用排到写之后：

```python
def plan_layers(calls, specs) -> list[list[dict]]:
    layers, done, pending = [], set(), list(calls)
    while pending:
        layer = []
        for c in pending:
            deps = refs_in(c["args"])                      # {"$ref": "c1"} → {"c1"}
            if not deps <= done:
                continue
            if blocks_on_write(c, layer, specs):           # 同键已有写 → 本层不收
                continue
            layer.append(c)
        if not layer:                                      # 有环或依赖缺失
            layer = [pending[0]]                           # 退化：强制串行推进
        for c in layer:
            pending.remove(c)
            done.add(c["id"])
        layers.append(layer)
    return layers
```

不写 planner、直接把模型的数组丢进 `gather`：模型在参数里填了 `{"$ref": "c1"}`（它理解协议是对的），执行器不认识占位符，原样透传，下游返回 422，于是模型被"教育"成不要引用——从此开始编 id。

执行单个调用时，限流按工具粒度而不是全局一把锁，超时按调用而不是按批：

```python
import asyncio
from collections import defaultdict

SEM = defaultdict(lambda: asyncio.Semaphore(8))


async def run_call(call, specs, audit):
    spec = specs[call["name"]]
    key = resource_keys(spec, call["args"])[0]
    async with SEM[call["name"]]:                          # 慢工具不占快工具的额度
        t0 = time.perf_counter()
        try:
            raw = await asyncio.wait_for(spec.fn(**call["args"]), spec.timeout_s)
            out = Outcome(call["id"], "ok", clip(raw), side_effect="committed" if not spec.read_only else "none")
        except Exception as e:                             # 超时与异常同一处理
            state = "not_executed" if spec.read_only else "unknown"
            out = Outcome(call["id"], "fail", f"{type(e).__name__}: {e}", side_effect=state)
        audit.log(call, key, out, time.perf_counter() - t0)  # 键、耗时、副作用状态
        return out
```

不写 `side_effect` 会怎样：模型看到 `"timeout"` 只知道"失败"，下一步要么重试（可能重复扣款），要么放弃（可能漏单）；对账脚本也没依据判断哪些调用要人工核。审计日志不带资源键，就答不出"这两个调用是否撞在同一订单上"。

回填要做 id 集合断言，缺条补占位，失败也回填：

```python
def backfill(calls, outcomes):
    by_id = {o.call_id: o for o in outcomes}
    assert set(by_id) == {c["id"] for c in calls}, "结果与调用不配对"
    msgs = []
    for c in calls:                                        # 顺序 = 下发顺序
        o = by_id[c["id"]]
        err = f'{{"error":"{o.status}","side_effect":"{o.side_effect}"}}'
        msgs.append({"role": "tool", "tool_call_id": c["id"],
                     "content": o.content if o.ok else err})
    return msgs
```

不写断言会怎样：调用因框架 bug 没产出 Outcome，回填少一条，厂商返回 400 还算好；静默接受的那种，模型会自己补一条"成功"，再基于假数据推理。

最后是幂等与对账。写调用发起前把 `idempotency_key` 写进调用记录（由任务 id + 调用 id 派生，稳定可复现），执行后记录下游外部 id；重试复用同一键，遇到 `side_effect=unknown` 先"按幂等键查状态"再决定。这是唯一能兜住"超时但已生效"的机制。

<a id="part-5"></a>

## 5. 边界与失效

**一次 fan-out 打爆下游配额**

**失效原因**　单会话并发 3 个看不出问题，200 个会话同时进来就是瞬时 600 QPS；模型看不到你的配额，只看到自己的上下文

**替代做法**　按工具令牌桶 + 全局连接池上限；429 时指数退避并**把限流作为结果回填**，让模型自己减调用

---

**业务要求跨工具事务（扣款与出票必须同生共死）**

**失效原因**　两个工具各自独立事务，"先扣后出"失败时只能补偿；并行 + 重试会让补偿逻辑失去顺序前提

**替代做法**　合成一个工具（服务端一个事务里做完），或引入 saga 与显式补偿步骤；此类链路整段串行

---

**重试放大**

**失效原因**　每个调用重试 3 次 × 并发 5 × 会话 50 = 下游看到 750 次请求；失败越集中，放大越猛

**替代做法**　重试预算按任务分配而不是按调用；只对可重试错误重试；熔断后直接回填"服务不可用"

---

**共享可变会话（浏览器、REPL、单连接 DB）**

**失效原因**　这类资源没有可渲染的资源键，任何两个调用都互相污染

**替代做法**　整个会话一把锁、串行执行；或每个调用开独立会话（成本换正确性）

---

**依赖判错（模型编了 id，planner 当成独立调用）**

**失效原因**　planner 只认显式占位符，认不出"语义上应该来自上一步"的参数

**替代做法**　schema 要求 id 类参数必须来自工具返回（描述 + 校验双保险）；关键链路加参数溯源检查

---

**长尾 p99：一个慢调用拖住整层**

**失效原因**　层内是 barrier 语义，最慢的那个决定整层耗时；p99 抖动直接变成用户等待

**替代做法**　层内不做整层等待，改成"完成即回填、未完成回填 pending"；或把慢调用异步化 + 轮询

这六条的共同点不是"并发写错了"，而是"边界没定义"：下游容量、事务范围、重试预算、会话独占、参数来源、长尾分布——每条都要在执行器里有个显式答案，缺一条就会在流量高峰上暴露。

最容易被低估的是"重试放大"：单看一次调用，重试 3 次很合理；乘上并发和会话数，agent 在下游眼里就是一台 DDoS 机器。

任何并行方案都要回答一个问题：最坏情况下一秒向下游发多少请求。答不出这个数，就别开并行。

<a id="part-6"></a>

## 6. 方案对比

**典型延迟**

**全并发 `gather`**　`max(t)`，最快

**分层 DAG（本篇）**　层数 × 层内 `max(t)`

**全串行**　`Σt`，最慢

**单写队列**　读并行、写排队，居中

---

**实现复杂度**

**全并发 `gather`**　一行

**分层 DAG（本篇）**　中：元数据 + planner + 锁

**全串行**　最低

**单写队列**　高：队列、去重、幂等、回调

---

**主要失败模式**

**全并发 `gather`**　脏数据、重复副作用、异常吞掉兄弟任务

**分层 DAG（本篇）**　依赖判错导致整层重跑；锁粒度选错导致退化为串行

**全串行**　超时累积、用户等待不可接受

**单写队列**　队列积压、顺序与超时语义难对齐

---

**成本**

**全并发 `gather`**　最低（返工成本最高）

**分层 DAG（本篇）**　中（多一次规划，几乎不花钱）

**全串行**　低

**单写队列**　最高（要维护一套异步基础设施）

---

**适用规模**

**全并发 `gather`**　单机 demo、纯只读检索

**分层 DAG（本篇）**　绝大多数生产 agent

**全串行**　写密集、强一致要求

**单写队列**　高并发写、需要跨请求排序

第三列和第四列不是"更保守的版本"，而是不同的失败模式：串行的失败是超时与等待，队列的失败是积压与顺序错乱。选型时先问"我最不能接受哪种失败"，再问"延迟预算是多少"。

选型的判断句：**这批调用只要有一个会改状态，就别用第一列**。

第三列在写密集场景不是保守，是正确；第四列把"这一轮发生了什么"从同步返回值变成异步事件，模型侧还要处理 pending，只在必须削峰时才值得。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能说出"模型可以一次返回多个 tool_call，并行与否由工程侧决定"，提到只读可并行、写要串行、用 `tool_call_id` 配对回填。

**良好**：把独立性拆成三条判据（读写性质、数据依赖、资源独占），说清 `gather` 默认 fail-fast 且不取消兄弟任务，给出"按资源键分组 + 单调用超时 + 失败也回填"。

**优秀**：指出模型没有依赖分析能力、依赖只能来自系统元数据；画出并发矩阵并说明"幂等只保证不重复、不保证顺序"；解释整批丢弃为何让模型重跑全部（历史里没有反证），给出"副作用三态 + 幂等键前置 + 未知先查后试"的完整处置链。

**三个常见错答**：

- "给所有工具加锁就不会有问题"——全局一把锁等于关掉并行，延迟回到串行，还多一层协调开销；正确粒度是资源键。
- "模型会自己判断依赖，它比我们懂业务"——它连上一轮的结果都没见过，依据是语料里的共现频率；让它定执行顺序，等于把正确性交给采样。
- "幂等键加上就安全了，可以并发重试"——幂等只去重副作用，不去重顺序；两个不同键改同一行时，最终值仍取决于谁后写。

<a id="part-8"></a>

## 8. 延伸阅读

- OpenAI Function Calling 指南（并行开关、回填形状、`tool_call_id` 配对）：<https://platform.openai.com/docs/guides/function-calling>
- Anthropic Tool Use 文档（并行调用与回填结构）：<https://docs.anthropic.com/en/docs/agents-and-tools/tool-use/overview>
- MCP 规范（工具注解的 `readOnlyHint` / `idempotentHint`，字段名以规范为准）：<https://modelcontextprotocol.io/specification>
- Python `asyncio` 文档（`gather` 的 `return_exceptions` 与"异常不取消其余任务"）：<https://docs.python.org/3/library/asyncio-task.html>
- Stripe 幂等请求文档（幂等键语义与冲突返回）：<https://docs.stripe.com/api/idempotent_requests>
- AWS Builders' Library：*Timeouts, retries, and backoff with jitter*：<https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/>
