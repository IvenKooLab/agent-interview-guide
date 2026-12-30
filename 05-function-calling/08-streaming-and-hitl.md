# 08 流式工具调用与 Human-in-the-Loop

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 流式下 arguments 是一段被任意切开的字符串，不是对象；在结束信号到达前解析或执行，都是在赌这次切分恰好落在边界上。
>
> 前端不应该推断状态，只应该投影服务端的状态机——否则"思考/调工具/生成"三态卡片迟早和后端对不上，用户看到的是卡在"正在调用"。
>
> 人审闸门只有一个正确位置：参数校验通过之后、执行之前；并且必须落库，因为审批会跨进程、跨副本、跨夜。
>
> 断 HTTP 不等于停工具。取消信号要一路传到执行层，否则用户看到"已取消"，钱已经扣了。

**读完能回答**

- 为什么 arguments 只能累积不能解析
- 三态卡片怎么与后端事件对齐、为什么状态不能存内存
- 取消与审批在状态机里怎么收敛

<a id="part-1"></a>

## 1. 一个真实场景

某电商客服台的对话前端接了一个 agent，工具里有 `order.cancel`。
前端同学为了"边流边渲染"，在 `onmessage` 里对每个 arguments 增量直接调 `JSON.parse(delta.arguments)`，解析成功就把参数填进卡片。

平峰期一切正常，因为大多数工具调用只有一个参数、模型常常一口气吐完。
直到有用户说"帮我取消订单 8842，理由是我不想要了，别通知我"——模型这次多吐了 `reason` 和 `notify` 两个字段，arguments 被切成 5 段到达。

第一段到达时 `JSON.parse` 抛 `Unexpected end of JSON input`，异常冒泡到 React 的渲染函数，整个对话组件卸载，页面白屏。
用户以为没提交成功，刷新页面又点了一次"取消订单"，第二次倒是成功了——但这是在没看到任何确认信息的情况下发生的。

同一周还有第二件事。
另一个链路里 agent 判断"用户要退款"，直接调了 `refund.create`，参数 `{"order_id": "ORD-8842", "amount": 5000}`，没有任何审批，钱当场退出去了。
运营是第二天对账时发现的。

日志里两件事长这样：

```text
14:22:07.110 sse  content_block_start  tool_use  name=order.cancel
14:22:07.128 sse  input_json_delta     '{"order_'
14:22:07.129 web  Uncaught SyntaxError: Unexpected end of JSON input
14:22:07.131 sse  input_json_delta     'id":"8842","rea'
14:22:07.160 sse  input_json_delta     'son":"不想要了","noti'
14:22:07.201 sse  content_block_stop
```

这两件事看着无关，其实是同一个问题的两面：**执行所需的信息什么时候才算齐备**。
前端太早认为齐备（参数还没收完就去解析），后端太晚确认齐备（根本没确认人就执行了）。
这篇要解决的就是它：把"参数装配"和"执行许可"各自做成一个明确的状态，界面上看得见，代码里卡得住。

<a id="part-2"></a>

## 2. 机制

### 2.1 tool_call 在流里到底长什么样？为什么不能边收边执行？

**一个工具调用在流里不是"一次事件"，而是"三段事件"：开始（带调用 id 与工具名）、若干段 arguments 增量、结束（带停止原因）。** 只有第三段到达，你才拥有一次完整的调用；在此之前你拿到的是被切开的字符串片段。

各家字段名不同（如 `tool_calls[].function.arguments` 或 `input_json_delta.partial_json`，以官方文档为准）。
但结构是共通的：

**调用开始**

**携带什么**　调用 id、工具名（也可能分片到达）

**能做什么**　渲染"正在调用「取消订单」"卡片、做权限预检、提前建连接

**不能做什么**　不能执行，参数一个字节都还没有

---

**arguments 增量**

**携带什么**　一段字符串，通常不是合法 JSON

**能做什么**　累积、估算长度、生成只读的参数摘要给 UI

**不能做什么**　不能 `json.loads`，不能校验，不能执行

---

**调用块结束**

**携带什么**　该块的收尾标记

**能做什么**　标记"这个调用收完了"

**不能做什么**　不能单独作为"可执行"的判据

---

**停止原因**

**携带什么**　正常结束 / 要调工具 / 长度截断 / 内容过滤

**能做什么**　判定这次是"说完"还是"被打断"

**不能做什么**　不能忽略，`length` 与过滤必须当失败处理

关键在于"切在哪"完全不可控。
流是按缓冲区切帧的，不是按 JSON 语法切：一个中文引号可能被切成两个 UTF-8 字节分两帧到达，一个 `\"` 转义可能被切成反斜杠和一帧、引号与下一帧，一个 emoji 的代理对也可能被劈开。
所以你拿到的每一段，都可能是"半截字符串"，`json.loads` 能否成功纯属巧合。

由此得出三条不能边收边执行的理由，它们不是洁癖，各自对应一类事故。

第一，**语法不完整**。绝大多数中间片段不是合法 JSON，解析会抛异常。
前端如果没接住，异常会冒泡到渲染层，就是第 1 节里的白屏；后端如果没接住，一次工具调用会变成一条 500 并让整个回合失败。

第二，**语义未定**。JSON 允许后面追加字段，也允许出现同名键（后到的覆盖先到的）。
你在一半的时候执行，执行的是模型还没说完的意图——它可能正准备把 `amount` 从 5000 改成 500，而你已经按 5000 退了出去。

第三，**无法校验**。schema 校验需要完整对象；跳过校验就等于跳过唯一能挡住"参数幻觉"的关口。
而写操作的副作用不可撤销，省下几百毫秒不值得冒这个险。

还有一个更隐蔽的坑：**合法 ≠ 完整**。
`{"order_id":"8842"}` 是合法 JSON，但当 `stop_reason` 是 `length`（打满 token）时，它就是一个被截断的对象——`reason` 和 `amount` 还没吐出来。
如果只判断"能不能 parse"，你会拿一个残缺参数去执行，副作用照样产生。

那能不能"边收边做点别的"？可以，但只能做**无副作用的预热**：提前建下游连接、取短时凭据、预取权限与配额（经验上这是首字节延迟里最大的一块）、把可能用到的只读数据拉到缓存、把卡片骨架渲染出来让用户看到"在动"。
参数摘要可以实时生成（收到 `order_id` 就显示"订单 8842"），但摘要只是展示，不是执行。

<a id="answer-2"></a>

### 2.2 前端三态卡片怎么和后端事件对齐？

**状态的唯一来源必须是服务端的状态机，前端只是它的一个投影。** 这条如果反过来——让前端根据"收到的最后一个事件"推断当前状态——你会在丢帧、乱序、重连这三种情况下同时失去正确性。

三态指的是用户在界面上能感知的三件事：思考（模型在生成、还没决定用不用工具）、调工具（参数在装配或工具在执行）、生成（有内容在往外出）。
真实系统里还要加三态：等待审批、出错、已取消。这六种状态里，只有"生成"是纯前端行为（打字机效果），其余五种都必须由后端事件驱动。

```mermaid
stateDiagram-v2
    [*] --> thinking
    thinking --> assembling: 决定调用工具
    assembling --> assembling: arguments 增量（只累积）
    assembling --> pending_approval: 收完 + 校验 + 高危
    assembling --> running: 收完 + 校验 + 低危
    pending_approval --> running: 批准（CAS 抢占）
    pending_approval --> cancelled: 拒绝 / 超时 / 撤回
    running --> generating: 结果回填
    running --> cancelled: 取消令牌生效
    generating --> [*]
```

对齐的做法是让每个事件都携带**当前状态的快照**，而不只携带增量。
事件信封至少要有：连接/回合 id、单调递增的序号、事件类型、该事件所属的工具调用 id、以及一个 `state` 字段。
`state` 看起来冗余（客户端完全可以从事件序列推导），但它解决的是"客户端错过了中间几帧"这个必然会发生的问题——重连后客户端只要读最新事件的 `state` 就能自愈，不需要重放全部历史。

重连还有一层：SSE 断线重连时浏览器会带 `Last-Event-ID` 头，服务端据此从断点续发。
但增量事件是不可重放的——你没法把"第 3 段 arguments"补发给一个已经丢了第 2 段的客户端。
所以续传的正确形态是：**增量用于同连接内的实时渲染，断线后改用快照 + 后续增量**。
工具参数在服务端是有完整副本的，直接用快照覆盖即可。

卡片渲染有三条经验规则，每条都来自具体的用户投诉。

参数摘要要**按 schema 渲染**，不要 dump JSON。
`search_orders(status="pending", limit=20)` 渲染成"查询待处理订单（最多 20 条）"，用户看的是意图；把 `{"status":"pending","limit":20}` 直接摆出来，等于让用户读代码。

结果要**默认折叠**，只显示条数与关键字段。
工具结果可能很长（一页 200 条记录），全量渲染既撑爆 DOM 也撑爆耐心；展开是用户的主动动作，不是默认动作。

并行调用要**按调用 id 分别出卡**，不要合并成一张。合并之后"哪个失败了"说不清，用户也无法对某一个具体调用点"取消"。

<a id="answer-3"></a>

### 2.3 取消如何传播？

**断开 HTTP 连接只是让浏览器不再接收数据，它对正在跑的工具没有任何影响。** 这是"我点了取消但订单还是被取消了"这类工单的全部原因。

取消要穿透四层，缺一层就等于没取消。第一层是连接：断 SSE/WebSocket，停止向浏览器推送。
第二层是模型流：取消上游请求，否则模型继续生成、继续计费（大参数场景下这一层的成本很实在）。
第三层是工具执行：把取消令牌传到每个工具实现内部，工具在检查点主动检查。第四层是下游副作用：事务回滚、预占释放、消息撤回。

第三层是绝大多数系统缺的那一层，也是最难的一层，因为**取消是协作式的，不是抢占式的**。
令牌只是一个标志位，工具必须自己去看：HTTP 客户端要能 abort（把令牌接到请求上下文的取消信号上）、数据库查询要设语句超时或支持 cancel、循环处理一批记录时每轮检查一次、调第三方 SDK 时看它是否支持传入中断信号。
工具作者不检查，令牌就是个摆设。

还有一类**不可取消点**：事务已经提交、第三方请求已经发出、消息已经投递。
这些点之后，"取消"在物理上不可能，只能"补偿"——删草稿、撤预占、发一条冲正。
所以要按"可取消 / 可补偿 / 都不可"给工具分级，并在 UI 上如实告诉用户：能取消的给取消按钮，只能补偿的写"将撤销"，都不能的写"此操作已提交，请联系客服"。

取消与审批之间还有一个容易被忽略的竞态：用户在"等待审批"时点了取消，而审批人几乎同时点了批准。
这时状态机必须用一次原子转移（比较并交换）决定谁赢，输的一方收到明确的"已被取消/已被批准"事件，而不是两个动作都执行。
这类竞态在测试里几乎不会出现，在多端的真实系统里却每天都有。

### 2.4 审批闸门的状态机为什么不能存内存？

**因为审批天生跨越进程边界：它可能等 10 秒，也可能等 10 小时；期间进程会重启、副本会扩缩、部署会滚动。** 内存里的 `pending` 状态在这三件事面前全部失效，而失效的表现不是报错，是任务永久挂起——用户看不到任何错误，只知道"没反应"。

闸门的位置只有一个正确答案：**参数校验通过之后、执行之前**。
放早了，审批界面没有参数可展示，用户只能盲批；放晚了，副作用已经发生，审批变成事故通报。

状态机大致是这样：调用被判定为高危 → 写入 `pending_approval`（含会话 id、工具调用 id、完整参数快照、参数哈希、发起人、风险等级、过期时间）→ 通知（站内信/IM/工单）→ 人工批准或拒绝 → 恢复执行 → 写审计。
中间还有 `expired`（超时）与 `cancelled`（发起人撤回）两个终态。

四个"必须"，每一个都对应一类真实事故。

**必须落库。** 内存态在多副本部署下更糟：审批请求可能被负载均衡打到另一个副本，那个副本根本不知道有这个待审批项。

**恢复时不能重新让模型生成参数。** 恢复要用持久化的那份参数快照，否则你批准的和执行的不是同一件事——这是典型的 TOCTOU（time-of-check to time-of-use）。
做法是执行前比对参数哈希，不一致就退回重新审批。

**审批必须绑定"这一次调用"，不是"这个权限"。** 用户能判断的是"是否允许把订单 ORD-8842 退 5000 元"，不是"是否允许这个 agent 使用退款能力"。
前者可追责，后者只能盲签。

**恢复接口必须幂等。** 审批按钮会被连点、通知会被重投、网关会重试。
恢复动作要靠状态机的原子转移（`pending → approved` 只能成功一次）加唯一约束，重复请求返回"已处理"而不是再执行一遍。

还要说清审批人这一维：谁有权批、批的人自己有没有这个权限、离职了怎么办——这些问题在上线第一周就会遇到。

<a id="part-3"></a>

## 3. 最小可复现实验

mock 模拟的是**厂商的流式协议这一层**：它按我手写的切片位置把一个工具调用切成 5 段 arguments 增量，模拟"切点任意"。
真实切片位置由 tokenizer 与缓冲区决定，但形态相同：每段都不是合法 JSON。

```python
import json

EVENTS = [                                   # 一个 tool_use 被切成 5 段
    ("content_block_start", {"index": 0, "id": "toolu_01", "name": "cancel_order"}),
    ("input_json_delta", {"index": 0, "partial_json": '{"order_'}),
    ("input_json_delta", {"index": 0, "partial_json": 'id":"8842","rea'}),
    ("input_json_delta", {"index": 0, "partial_json": 'son":"不想要了","noti'}),
    ("input_json_delta", {"index": 0, "partial_json": 'fy":true'}),
    ("input_json_delta", {"index": 0, "partial_json": '}'}),
    ("content_block_stop", {"index": 0}),
    ("message_delta", {"stop_reason": "tool_use"}),
]

print("A. 逐段 parse（把每个片段当完整 JSON）")
crash = 0
for kind, ev in EVENTS:
    if kind != "input_json_delta": continue
    try:
        json.loads(ev["partial_json"])
    except json.JSONDecodeError as e:
        crash += 1
        print(f"  {ev['partial_json']!r:32} -> {e.msg} (char {e.pos})")
print(f"  结论：{crash}/5 片段解析失败")

print("\nB. 只累积 + 等结束信号")
buf, closed, reason = "", False, None
for kind, ev in EVENTS:
    if kind == "input_json_delta":
        buf += ev["partial_json"]
        print(f"  累积 {len(buf):2d} 字符")
    elif kind == "content_block_stop":
        closed = True
    elif kind == "message_delta":
        reason = ev["stop_reason"]
print(f"  closed={closed} stop_reason={reason} -> {json.loads(buf)}")

print("\nC. 两个坑")
try:
    json.loads('{"order_id":"8842","reason":"不想要了","notify":')
except json.JSONDecodeError as e:
    print(f"  [截断] {e.msg} (char {e.pos})   <- stop_reason=length 时必须丢弃")

payload = '{"note":"已取消 } 订单","order_id":"8842"}'
depth = 0
for i, ch in enumerate(payload):                 # 朴素括号计数（不认字符串）
    depth += (ch == "{") - (ch == "}")
    if depth == 0: break
print(f"  [括号计数] 在第 {i} 字符判定结束 -> {payload[:i+1]!r} -> parse 崩溃")
print(f"  [正确] 感知字符串后得到字段 {list(json.loads(payload).keys())}")
print('  [合法≠完整] {"order_id":"8842"} 能 parse，但缺 reason/amount')
```

输出（原样粘贴）：

```text
A. 逐段 parse（把每个片段当完整 JSON）
  '{"order_'                       -> Unterminated string starting at (char 1)
  'id":"8842","rea'                -> Expecting value (char 0)
  'son":"不想要了","noti'              -> Expecting value (char 0)
  'fy":true'                       -> Expecting value (char 0)
  '}'                              -> Expecting value (char 0)
  结论：5/5 片段解析失败

B. 只累积 + 等结束信号
  累积  8 字符
  累积 23 字符
  累积 40 字符
  累积 48 字符
  累积 49 字符
  closed=True stop_reason=tool_use -> {'order_id': '8842', 'reason': '不想要了', 'notify': True}

C. 两个坑
  [截断] Expecting value (char 44)   <- stop_reason=length 时必须丢弃
  [括号计数] 在第 13 字符判定结束 -> '{"note":"已取消 }' -> parse 崩溃
  [正确] 感知字符串后得到字段 ['note', 'order_id']
  [合法≠完整] {"order_id":"8842"} 能 parse，但缺 reason/amount
```

三个结论。

第一，**逐段解析的失败率是 5/5，不是"偶发"**。
注意第一条报错是 `Unterminated string starting at (char 1)`——它在第 1 个字符就发现字符串没闭合，这正说明片段被切在了字符串内部。
生产环境里之所以"偶发"，只是因为很多工具的参数恰好一帧到达。

第二，**累积到 49 个字符后才第一次成功**，而这个成功必须由结束信号（`content_block_stop` + `stop_reason=tool_use`）触发，不能由"这一帧恰好能 parse"触发。
两者的差别在 `length` 场景下会立刻显现。

第三，**两个坑都不是"写错代码"，而是"用错了判据"**。
括号计数把字符串里的 `}` 当成结构边界，在第 13 个字符就宣称结束；而"能 parse"这个判据对截断对象完全不设防——`{"order_id":"8842"}` 解析成功，但它缺了两个必填字段。

<a id="part-4"></a>

## 4. 生产实现

生产实现有四块：事件协议（决定前后端怎么对齐）、累积器与校验（决定什么时候可以解析）、审批落库与幂等恢复（决定人闸门可不可靠）、取消令牌透传（决定"取消"是不是真的）。

### 4.1 事件协议

```python
from dataclasses import dataclass, asdict

@dataclass
class Event:
    seq: int                 # 单调递增，客户端据此丢弃过期事件
    turn_id: str             # 一轮用户请求
    type: str                # state | args_delta | call_ready | approval | result | error | done
    call_id: str | None = None
    state: str | None = None # 冗余的状态快照：thinking|assembling|running|pending_approval|generating|done|cancelled
    payload: dict | None = None

def emit_snapshot(seq, turn_id, state, **kw):
    return Event(seq=seq, turn_id=turn_id, type="state", state=state, **kw)
```

不写这段会发生什么：没有状态快照时，客户端只能靠"最后收到的事件类型"猜状态；一次丢帧之后，卡片会永久停在"正在调用"，而服务端早就返回了。

`state` 与 `type` 分开是有意的：`type` 描述"这一帧是什么"，`state` 描述"现在处在哪"。
前者驱动渲染动作，后者驱动渲染结果，两者混在一起时，重连补帧会写出非常难维护的分支。

### 4.2 累积器与校验

```python
class CallAssembler:
    def __init__(self):
        self.calls = {}          # call_id -> {"name", "buf", "closed"}

    def on_event(self, ev: Event, stop_reason: str | None):
        if ev.type == "args_delta":
            c = self.calls.setdefault(ev.call_id, {"name": None, "buf": "", "closed": False})
            c["buf"] += ev.payload["partial_json"]       # 只拼接，不解析
            return None
        if ev.type == "call_ready":
            c = self.calls.get(ev.call_id)
            if c: c["closed"] = True
            return None
        if ev.type == "done":
            return self.finalize(stop_reason)
        return None

    def finalize(self, stop_reason):
        out = []
        for cid, c in self.calls.items():
            if not c["closed"] or stop_reason not in ("tool_use", None):
                raise RuntimeError(f"truncated tool call {cid}: stop_reason={stop_reason}")
            args = json.loads(c["buf"])                  # 全流程唯一一次 parse
            out.append((c["name"], args))
        return out
```

不写这段会发生什么：把"能 parse"当完成判据的系统，会在 `stop_reason=length` 时执行一个缺字段的对象；而缺字段的写操作往往不会报错——下游会把 `amount=None` 当成"全额"，这是真实发生过的资损路径。

`finalize` 里那次 raise 是刻意的：截断的调用必须显式失败，让上层回喂一条协议错误（见 07 篇），而不是"尽力而为"地执行半截参数。

### 4.3 审批落库与幂等恢复

```python
def request_approval(db, call, args, risk):
    key = f"{call.turn_id}:{call.call_id}"
    row = {"id": key, "state": "pending_approval", "tool": call.name,
           "args": args, "args_hash": sha256_json(args),
           "risk": risk, "expires_at": now() + ttl_for(risk), "by": None}
    db.put_if_absent(key, row)                 # 同一调用只允许一条待审批
    return row

def resolve(db, approval_id, decision, actor, args_now=None):
    row = db.get(approval_id)
    if row is None or row["state"] != "pending_approval":
        return {"status": "noop", "state": row and row["state"]}   # 幂等：重复点击不报错
    if decision == "approve" and args_now and sha256_json(args_now) != row["args_hash"]:
        return {"status": "rejected", "reason": "ARGS_CHANGED"}     # 防 TOCTOU
    ok = db.compare_and_set(approval_id, "pending_approval", decision)
    if not ok:
        return {"status": "noop", "state": db.get(approval_id)["state"]}
    db.audit(approval_id, actor, decision, at=now())
    return {"status": decision, "args": row["args"]}               # 用快照恢复，不重新生成
```

不写这段会发生什么：没有 `compare_and_set` 时，连点两个"批准"会执行两次；不校验参数哈希时，批准的是一份参数、执行的是另一份；用"内存字典 + 定时器"实现时，滚动发布期间所有待审批项都会消失，而用户只看到"提交后没反应"。

还有一个细节：`resolve` 返回的是**快照参数**。
恢复时拿它去执行，而不是让模型"再生成一次"——后者会让审批变成一个形式。

### 4.4 取消令牌透传

```python
import asyncio, contextvars

CANCEL: contextvars.ContextVar[asyncio.Event] = contextvars.ContextVar("cancel")

async def run_tool(fn, args, call_id, cancel: asyncio.Event):
    CANCEL.set(cancel)
    try:
        return await asyncio.wait_for(fn(**args), timeout=tool_timeout(call_id))
    except asyncio.CancelledError:
        await compensate(call_id, args)       # 已发生的副作用走补偿，不是"回滚"
        raise

async def cancel_turn(turn_id, call_id):
    CANCEL.get().set()                        # 1) 通知工具检查点
    await astream.cancel(turn_id)             # 2) 停模型流，停止计费
    await broker.publish(f"cancel:{call_id}") # 3) 广播给可能持有该调用的副本
```

不写这段会发生什么：只做 `response.close()` 的实现，会让工具继续跑完并把结果写库，用户看到"已取消"但订单已经取消；没有 `compensate` 的实现，取消之后留下"预占未释放""草稿未删除"的脏数据。

`contextvars` 的作用是让取消令牌自动流到工具内部的每一层，而不必把它当参数一层层传——工具作者只需要在检查点 `CANCEL.get().is_set()`。

<a id="part-5"></a>

## 5. 边界与失效

**审批迟迟没人处理**

**失效原因**　挂着的任务占资源，过期策略写错会变成"事实上的默认放行"

**替代做法**　按风险分级：高危默认拒绝并通知，低危可默认放行但要留审计；过期时间进配置

---

**工具耗时几分钟（导出、跑批）**

**失效原因**　把连接挂在一次工具调用上，任何一跳超时都会让结果丢失

**替代做法**　改成异步：立即返回 task_id，用轮询或回调取结果；进度只推 UI，不回喂模型

---

**流中断后要续传**

**失效原因**　增量事件不可重放，丢一帧就无法复原

**替代做法**　断线后改用快照 + 后续增量；服务端保留参数完整副本，按 `Last-Event-ID` 对齐

---

**多端同时审批（Web + IM）**

**失效原因**　两个入口各自以为自己是唯一决策者

**替代做法**　审批状态以库为准，所有入口走同一个 CAS 接口，输的一方收到"已被处理"

---

**等待审批期间模型又发起其它工具调用**

**失效原因**　状态机只有一个 `pending` 位时，后一个调用会覆盖前一个

**替代做法**　审批项按 `call_id` 建索引，允许同一回合多个待审批；恢复时按序执行

---

**审批 UI 展示原始参数**

**失效原因**　手机号、卡号、地址被完整展示并留在截图里

**替代做法**　按字段脱敏展示，执行时用库里的原值；审计日志同样脱敏

---

**取消后工具仍然返回结果**

**失效原因**　迟到的结果被当成正常结果写库或回填给模型

**替代做法**　结果落库前校验 `call_id` 的状态，非 `running` 的结果丢弃并计数告警

这些边界的共同点是：**它们都发生在"人"与"机器"的时间尺度不匹配之处**。
机器 200 毫秒就超时，人 20 分钟才回消息，而状态机必须同时服务这两种节奏。

<a id="part-6"></a>

## 6. 方案对比

**用户感知延迟**

**内存态审批**　最低（同一请求内等待）

**落库 + 恢复接口（推荐）**　低（挂起后异步通知）

**策略引擎预授权**　最低（不需要等人）

---

**实现复杂度**

**内存态审批**　低

**落库 + 恢复接口（推荐）**　中：状态表、恢复接口、通知

**策略引擎预授权**　高：策略语言、规则评审、灰度

---

**跨进程/多副本**

**内存态审批**　不支持

**落库 + 恢复接口（推荐）**　支持

**策略引擎预授权**　支持

---

**失败模式**

**内存态审批**　重启丢任务、连点执行两次

**落库 + 恢复接口（推荐）**　通知丢失导致长期挂起

**策略引擎预授权**　规则写错导致该拦的没拦

---

**适用规模**

**内存态审批**　单机 demo

**落库 + 恢复接口（推荐）**　绝大多数生产系统

**策略引擎预授权**　高频、低风险、可枚举的操作

长任务的三种形态也可以横向比：把连接挂住等结果（实现最简单，任一跳超时即全丢，只适合秒级工具）；提交任务 + 轮询（多一次往返、需要任务表，适合分钟级）；提交任务 + 回调（最省资源，但要处理回调丢失与重复投递，适合分钟到小时级）。

取舍是清楚的：**同一次请求里等待的时间越长，需要持久化的状态就越多**。
这条规律决定了"什么时候该异步"，也解释了为什么审批几乎必然走向落库。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：知道流式下 arguments 是分片到达的，要等结束再解析；知道危险操作要加人工确认；能说出"取消要传到工具层"。

**良好**：能说清三段事件（开始/增量/结束）与停止原因的分类处理，能指出"合法 ≠ 完整"和 `length` 截断；知道审批要落在校验之后、执行之前，且状态不能放内存；能画出 `thinking → assembling → running → pending_approval → done` 的状态机。

**优秀**：能主动指出前端只该做投影、`state` 快照是为了自愈；能讲清取消是协作式的、有不可取消点、取消不等于回滚；能把审批讲成"持久化的两阶段提交"，并提到 TOCTOU（恢复必须用参数快照+哈希）与恢复接口的幂等；还能补一句"迟到结果要按状态丢弃"。

三个常见错答：

- **"边收边解析，能 parse 就先渲染。"** 错在判据：能 parse 只说明"这一刻恰好闭合"，与"模型说完了"无关。
- **"审批弹窗点一下就行，不用存库。"** 错在时间尺度：审批会跨重启、跨副本、跨夜，内存态的失败方式是任务静默挂起。
- **"取消就是把连接关掉。"** 错在传播：断连接只停了推送，工具、模型流、下游副作用都还在跑。

<a id="part-8"></a>

## 8. 延伸阅读

- Anthropic, *Streaming Messages*：<https://docs.anthropic.com/en/docs/build-with-claude/streaming>——事件序列（message_start / content_block_delta / message_delta）的官方描述，字段名以此为准。
- OpenAI, *Streaming responses*：<https://platform.openai.com/docs/guides/streaming-responses>——增量 chunk 的形态与 `finish_reason`。
- WHATWG HTML Standard, *Server-sent events*：<https://html.spec.whatwg.org/multipage/server-sent-events.html>——`Last-Event-ID` 与重连语义的规范来源。
- MCP 规范：<https://modelcontextprotocol.io/specification>——其中的 elicitation 能力用于在执行过程中向用户索取输入，字段与流程以官方文档为准。
- LangGraph, *Human-in-the-loop*：<https://langchain-ai.github.io/langgraph/concepts/human_in_the_loop/>——用中断点（interrupt）实现审批与恢复的开源参考。
- Temporal 文档：<https://docs.temporal.io/>——把"长时间等待人类输入"建模成持久化工作流状态的做法。
