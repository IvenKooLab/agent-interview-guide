# 05 结构化输出与参数可靠性（strict / 约束解码 / 校验修复）

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 结构化输出有三层保证，彼此不能背书：**JSON mode 只保证"能被解析"，strict / 约束解码保证"符合 schema"，业务校验才保证"语义正确"**。绝大多数线上事故发生在第二层到第三层之间——结构完美，值错了。
>
> 金额这类十进制字段尤其如此：schema 写 `number`、代码写 `float`，一分钱的差额可以在对账系统里藏两天。

**读完能回答**

- 三级保证各保证什么、各漏什么
- 约束解码怎么实现、代价在哪
- 为什么 strict 要求 `additionalProperties: false` 且属性全 required
- 校验失败的四条修复路径

<a id="part-1"></a>

## 1. 一个真实场景

财务对账 agent 每晚跑一次：把退款工单里的金额抽出来，写进 `refund_ledger`，再和支付网关的账单逐笔比对。schema 里金额是这么写的：

```json
{"amount": {"type": "number", "description": "退款金额"}}
```

上线第三天，对账报表出现 37 笔差异，每笔都是 0.01 元，方向一致：系统比账单少一分。先怀疑 OCR，再怀疑网关，最后在写库那一行找到原因——`amount_cents = int(amount * 100)`。

```
turn 2  tool_calls: extract_refunds(page=3)
        arguments: {"rows":[{"id":"R-88213","amount":19.99,"currency":"CNY"}, ...]}
turn 2  validate  ok    17 rows；amount 是 number，类型校验通过
turn 2  persist   ok    refund_ledger.amount_cents = int(19.99 * 100) = 1998
对账    diff      -0.01 R-88213  ledger=1998  gateway=1999
```

`float(19.99) * 100` 在 IEEE 754 下是 `1998.9999999999998`，`int()` 截断成 1998。只有部分金额会踩到（`19.99`、`1.15`、`4.35`、`8.20` 都踩，`1234.56` 不踩），所以它看起来像"偶发"。

同一份 schema 还制造了第二个坑：description 没写单位，模型有时给 `1280`（元），有时给 `128000`（分），100 倍错误。这次是业务校验里一条"金额小于 10 万"的范围检查挡住的——纯属运气。

三个根因：用 `number` 承载十进制金额；用 float 做十进制换算；校验只查类型、不查单位与精度。**这篇要解决的就是它：把"格式合法"和"数值正确"分开管，各自有着力点。**

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 JSON mode、strict、业务校验各保证什么？

**三级是三个不同的保证人：语法、结构、语义，任何一级都不能替下一级背书。**

JSON mode 只保证输出能被 `json.loads` 解析。字段名可以编、必填可以漏、类型可以错。`{"amount": "一千二", "note": "sorry"}` 在 JSON mode 下是完全合格的输出。

strict / 约束解码保证结构符合给定 schema：字段齐全、类型对、enum 在集合内。它仍然不管语义。`{"order_id": "R-00001", "amount": 1}` 可以完全符合 schema，同时是"别人的订单"和"一分钱的退款"。

业务校验才是语义层，而它的天花板是你能写出来的规则：订单存在、属于当前用户、状态可退、金额不超过原单、时间在窗口内。写不出来的规则（"这笔退款符不符合客服的口头承诺"）它管不了。

**JSON mode**

**保证什么**　输出可被解析

**不保证什么**　字段名、类型、必填、枚举

**典型实现**　厂商的 JSON 输出开关

---

**strict / 约束解码**

**保证什么**　结构符合 schema

**不保证什么**　值在业务上合法

**典型实现**　厂商 strict 模式、文法约束采样

---

**业务校验**

**保证什么**　语义与不变量

**不保证什么**　并发与时序带来的变化

**典型实现**　你自己的代码，没得替代

三层的关系不是"有了上面就不需要下面"，而是"每层漏的东西不同"。只做 JSON mode 的团队，参数错误率会高到不可用；只做 strict 的团队，会遇到"结构全对、业务全错"。

排错时这三层也是排查顺序：解析失败看第一层，字段缺失/类型错看第二层，值不对看第三层。顺序反了，你会花两天去查一个 `int()` 截断。

落到一个参数 schema 上，三个关键词各管一段（都是 JSON Schema 标准，不是厂商私有）：

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["order_id", "amount_cents", "reason"],
  "properties": {
    "order_id": {"type": "string", "description": "订单号，从 search_orders 结果里原样复制"},
    "amount_cents": {"type": "integer", "minimum": 1, "description": "退款金额，单位：分"},
    "reason": {"type": "string", "enum": ["damaged", "wrong_item", "late"]}
  }
}
```

`required` 管"在不在"，`enum` 管"取值合不合法"，`description` 管"模型知不知道这个字段从哪来、单位是什么"。三件事全塞进 description 是最常见的偷懒，也是最常见的 100 倍错误的来源。

还有一种情况：工具参数走的是 function calling 的 `arguments`，它本身是 JSON 字符串，你的 schema 只影响模型怎么生成，不保证客户端解析后一定对。所以校验必须放在**执行前**，而不是信任"模型说它按 schema 输出了"。

所以工程上：三层都要有，且职责写清楚——schema 负责让错误尽量少发生，校验器负责让错误不发生第二次，业务规则负责让错误不落库。

<a id="answer-2"></a>

### 2.2 约束解码是怎么实现的？代价是什么？

**把 schema 编译成文法（或等价的自动机），解码每一步先算出"当前位置允许哪些 token"，把集合外 token 的 logit 压到 `-inf` 再采样。**

因为 token 是子词，可能跨字段边界：`"amount":` 可能被切成 `"amo` + `unt":`。所以约束不能只看"下一个字符合不合法"，而要在 token 粒度上做部分匹配——这需要一个能回答"这个 token 的前缀是否还能走到合法状态"的结构。

工程上的通行做法是 schema → 正则/上下文无关文法（CFG）→ 有限状态机（FSM），再为词表建索引：每个 token 在自动机的哪些状态上是合法的。

outlines 走的是 JSON Schema → 正则 → FSM 索引这条路；XGrammar 用 CFG 加缓存；llama.cpp 用 GBNF 文法；vLLM 则把几种后端都接了进来（具体支持范围以各自文档为准）。

```mermaid
flowchart LR
    S["JSON Schema"] --> G["编译：正则 / CFG"]
    G --> A["自动机：状态 + 转移"]
    A --> I["词表索引：state → 合法 token"]
    I --> M["每步 mask logits"]
    M --> O["采样 → advance 到新状态"]
    O -->|"非接受态"| M
    O -->|"接受态"| D["合法 JSON"]
    style M fill:#e8f4ff
    style D fill:#d4edda
```

这张图的重点是"索引"那一层：运行时反复查的是"当前状态允许哪些 token"，编译只发生一次。所以约束解码的成本结构是**一次编译 + 每步查表**，缓存的不是输出，是自动机与索引。

```python
# 约束解码的核心循环（伪码，省略批处理与采样细节）
state = automaton.start(schema)
for step in range(max_tokens):
    allowed = vocab_index.allowed_tokens(state)      # 预编译产物：状态 → 合法 token 集合
    logits = [l if i in allowed else -inf for i, l in enumerate(model_logits)]
    tok = sample(logits, temperature)
    state = automaton.advance(state, tok)             # 走到新状态；不允许回溯到非法态
    if state.is_accepting():
        break
```

代价有四条，面试要能主动说。**第一是首 token 延迟**：首次使用要把 schema 编译成自动机并建词表索引，经验上是毫秒到秒级（经验区间，随 schema 复杂度与实现差异极大）；高并发下必须缓存编译产物，否则每个请求重编译一遍。

**第二是 schema 子集受限**：深层嵌套、`oneOf`/`anyOf`、递归结构、复杂 `pattern` 都会让状态空间爆炸，厂商要么直接拒绝，要么退化成"只校验不约束"。这也是为什么"strict 支持的 JSON Schema 子集比标准小"。

**第三是缓存收益变化**：mask 依赖当前生成位置与自动机状态，能复用的前缀比自由文本少；另一方面，前缀缓存（prompt caching）仍然有效，因为它作用在输入侧。这两件事常被混为一谈。

**第四是推理被压窄**：从第一个 token 就被按进 `{`，模型没有地方写"先想两步"。有实验观察到格式限制会降低推理类任务的表现（见延伸阅读里的 *Let Me Speak Freely?*），机制上并不神秘——mask 掉了本来概率高的 token，等于强制改道，长链推理的误差会累积。

所以工程上：schema 要小、要预编译、要按 schema 缓存；需要长推理的任务别指望一步到位，用两段式（先自由推理，再填结构）。

### 2.3 为什么 strict 常要求 `additionalProperties: false` 且属性全部 required？

**因为约束解码必须在生成前把"可能的输出集合"变成一个状态有限的自动机，而"可选字段"直接把这个集合变成 2 的幂。**

一个对象有 n 个字段，如果每个字段都可以出现或不出现，合法 key 组合就有 2^n 种；如果还允许任意顺序，就要再乘 n! 的排列。10 个可选字段是 1024 条路径，20 个是一百万条——编译时间与内存都不可控。

厂商的解法是把"可选"从**文法分支问题**改成**值域问题**：所有属性都进 `required`，用 `["string", "null"]` 这样的 union 表达"可能没有值"。这样自动机只有一条主路径，"缺省"变成某个位置允许 `null`，状态数从指数级回到线性级。

`additionalProperties: false` 同理：允许任意额外 key 等于把自动机彻底放开——它必须为"任何一个不在 schema 里的键"准备一条分支，约束就白做了。它同时也是防注入的一道闸：模型不能自己加一个 `"skip_validation": true` 之类的字段。

这条设计约束有代价，必须说清楚：它把"这个字段可以不填"的业务语义换成了"这个字段必须给值，只是值可能是 null"。于是下游要么处理 null，要么在代码里补默认值。**默认值应该由代码补，不该由模型补**——模型对"缺省"的理解是"随便填个看起来合理的"。

同理，`oneOf`/`anyOf` 让状态机在多个子 schema 之间维护并行状态，递归结构需要为递归深度设上界。这些是"能用但不便宜"的特性，schema 设计时应尽量避免。

所以工程上：全 required + nullable 表达可选，`additionalProperties: false` 兜底，业务默认值写在代码里，别写在 schema 的 description 里指望模型记住。

### 2.4 校验失败怎么修？

**四条路，代价递增：带差异重试、局部修复、降级默认值、转人工；先便宜后贵，但重试有硬上限。**

原样重试几乎必然复现：同一模型、同一提示、温度接近 0 时，采样路径基本一致，第二次错在同一个地方。更糟的是模型不知道"哪个字段错了"，它只能整体重写，可能把对的字段也改坏。

带差异重试的关键是"差异"要机器生成：字段路径、错误类型、期望什么、收到什么。pydantic 的 `ValidationError.errors()` 会给出 `loc` / `msg` / `type` / `input` 这类结构（字段名以版本文档为准），足够拼出一条可执行的修复指令。

局部修复适用于"大部分字段对、个别字段错"：把错误的字段单独拿出来让模型重填，再合并回去。代价是多一层合并逻辑，收益是模型不用重写长对象——长对象重写时，前面写对的字段被改错的概率不低。

降级默认值不产生模型调用，但会引入静默错误。它只对"错了也不致命"的字段开放，且必须打日志：静默默认值是线上最难查的一类 bug，因为它让"失败"看起来像"成功"。

转人工/直接报错适用于影响金额、权限、对外承诺的字段。判断标准很简单：**这个字段错了，业务能不能自己发现？** 发现不了就必须拦住。

**带差异重试**

**触发条件**　结构/类型/枚举错

**代价**　一次模型调用

**新增风险**　模型可能改对字段的同时改坏别的

---

**局部修复**

**触发条件**　大部分字段对、个别错

**代价**　一次调用 + 合并逻辑

**新增风险**　合并时字段路径对不上

---

**降级默认值**

**触发条件**　可选字段、有安全默认

**代价**　无调用

**新增风险**　静默错误，线上最难查

---

**转人工 / 报错**

**触发条件**　金额、权限、对外承诺

**代价**　打断流程

**新增风险**　需要有人接得住

所以工程上：重试预算 1–2 次；两次不成换策略（拆 schema、加示例、两段式、降级）；每次失败都记原始输出，否则你没法分析错误分布。

<a id="part-3"></a>

## 3. 最小可复现实验

实验用 Python 3.10+ 与 pydantic v2。A 段复现"类型校验通过、金额错一分"；B 段复现"校验失败后，无差异重试 vs 带差异重试"。mock 模拟的是**模型输出层**：它返回固定 JSON，不理解提示，只对"是否收到差异描述"做出不同反应——这一点在真实模型上对应的就是"上下文里有没有错误信息"。

```python
from decimal import Decimal
from pydantic import BaseModel, Field, ValidationError
from typing import Literal
import json

RAW = '{"order_id": "R-88213", "amount": 19.99, "reason": "damaged"}'

class V1(BaseModel):                       # 第一版：amount 是 float 元
    order_id: str
    amount: float
    reason: Literal["damaged", "wrong_item", "late"]

row = V1.model_validate_json(RAW)          # 类型校验通过
print("A1 float 路径:", int(row.amount * 100), "分")   # 1998，账单是 1999

class V2(BaseModel):                       # 第二版：金额走 Decimal，落库转整数分
    order_id: str
    amount: Decimal = Field(gt=0, decimal_places=2)
    reason: Literal["damaged", "wrong_item", "late"]

row2 = V2.model_validate_json(RAW)
cents = int((row2.amount * 100).to_integral_value())
print("A2 Decimal 路径:", cents, "分")                 # 1999，无损
```

A 段输出说明一件事：`float` 在十进制金额上是错的抽象，和模型无关。换成 `Decimal` 之后，同样的模型输出就无损了。

这里容易走偏的一点是"round 一下就好"：`round(19.99 * 100)` 确实给 1999，但 `round` 只是把误差挪到另一个方向，遇到 `.5` 边界和负数时行为并不稳定（银行家进位、截断方向）。金额的正确做法是全程十进制，而不是十进制转二进制再转回来。

B 段构造一个坏输出（枚举值不在集合内、金额为负），比较两种重试策略：

```python
BAD = '{"order_id": "R-88213", "amount": -1, "reason": "破损"}'

def describe(err: ValidationError) -> str:
    lines = []
    for e in err.errors():
        loc = ".".join(str(p) for p in e["loc"]) or "<root>"
        lines.append(f"- {loc}: {e['msg']}；收到 {e.get('input')!r}")
    return "参数校验未通过，只修正下列字段后重新输出完整 JSON：\n" + "\n".join(lines)

def repair_once(raw, feedback: str | None):
    """mock 模型：只有看到差异描述时才会改对"""
    if feedback is None:
        return BAD                                        # 原样重发 → 同一份坏输出
    fixed = json.loads(raw)
    fixed["amount"] = 19.99
    fixed["reason"] = "damaged"
    return json.dumps(fixed)

def run(strategy: str, attempts: int = 2):
    raw, feedback = BAD, None
    for i in range(1, attempts + 1):
        try:
            V2.model_validate_json(raw)
            print(f"[{strategy}] 第 {i} 次通过")
            return
        except ValidationError as e:
            print(f"[{strategy}] 第 {i} 次失败，字段数={len(e.errors())}")
            feedback = describe(e) if strategy == "repair" else None
            raw = repair_once(raw, feedback)
    print(f"[{strategy}] 放弃：{attempts} 次后仍未通过")

run("blind")
run("repair")
```

预期输出：

```
A1 float 路径: 1998 分
A2 Decimal 路径: 1999 分
[blind] 第 1 次失败，字段数=2
[blind] 第 2 次失败，字段数=2
[blind] 放弃：2 次后仍未通过
[repair] 第 1 次失败，字段数=2
[repair] 第 2 次通过
```

从输出能读出三件事。第一，`int(19.99 * 100) = 1998` 是纯代码问题，加 schema、换模型都救不了——这解释了为什么"金额用整数分"是数据形状问题，不是提示词问题。

第二，无差异重试两次都错在同样两个字段：模型没有新信息，只是在同一分布上再采一次。第三，带差异重试一次就过，因为差异描述把"错在哪"变成了可执行指令。

可以自己改一处验证边界：把 `describe` 换成只回 `"格式错误"`，重跑 `repair`，你会看到 mock 也修不好——真实模型同样只能瞎猜。修复信息的粒度决定重试是"一次修好"还是"两轮还在错"。

<a id="part-4"></a>

## 4. 生产实现

生产上要同时管住四件事：schema 的形状、校验的层次、失败的处理、审计的留痕。下面是骨架，省略与具体厂商绑定的调用细节。

第一，别让模型生成十进制。金额、税率、积分、汇率一律整数（分/万分位）或字符串十进制，并在 description 里写死单位：

```python
from decimal import Decimal
from pydantic import BaseModel, Field, field_validator
from typing import Literal
import re

class RefundArgs(BaseModel):
    order_id: str = Field(min_length=1, pattern=r"^R-\d{5,}$")
    amount_cents: int = Field(gt=0, le=100_000_00)          # 单位：分
    reason: Literal["damaged", "wrong_item", "late"]
    currency: Literal["CNY"] = "CNY"

    @field_validator("amount_cents")
    @classmethod
    def no_decimal_leak(cls, v: int) -> int:
        if isinstance(v, float):                             # 模型偶尔给小数字符串转成 float
            raise ValueError("金额必须是整数分，不要给元")
        return v
```

不写 `amount_cents: int` 会怎样：下游拿到 `1298.9999` 或 `"1,299.00"`，入库前要么抛错、要么被静默 round，两种都在对账时爆炸。

第二，日期用固定格式，且区分"格式对"和"日期存在"：

```python
from datetime import date
class BookingArgs(BaseModel):
    travel_date: date                                      # ISO 8601，模型输出 2026-11-09
    # schema 里写 "format": "date" 只约束形状；2026-02-30 这类不存在日期由 pydantic 拦
```

不写这层会怎样：`2026/11/9`、`Nov 9`、`2026年11月9日` 三种写法混进同一列；或者 `2026-02-30` 通过格式校验，在出票时被下游拒绝——错误从入口挪到了出口，排查成本翻倍。

第三，枚举用 `enum` 而不是 description，中文标签放 description 供理解：

```python
# 反例：description 写"取值：破损/错发/延迟" → 模型输出"破损""damaged_item""LATE"
# 正例：Literal 收口，标签写在注释或 description 里给人看
```

不写 `enum` 会怎样：模型自己发明同义词，校验必挂，然后进入重试循环，把一次可避免的失败放大成三次调用。

第四，校验器要分两层，错误要归一化，重试要有预算：

```python
class BizError(Exception):
    def __init__(self, code: str, detail: str, retryable: bool = False):
        self.code, self.detail, self.retryable = code, detail, retryable

def validate_refund(args: RefundArgs, store) -> None:
    order = store.get_order(args.order_id)
    if order is None:
        raise BizError("ORDER_NOT_FOUND", f"订单 {args.order_id} 不存在", retryable=True)
    if args.amount_cents > order.refundable_cents:
        raise BizError("AMOUNT_EXCEEDED", f"可退上限 {order.refundable_cents} 分")
    if order.status not in ("paid", "shipped"):
        raise BizError("STATE_INVALID", f"订单状态 {order.status} 不可退")

def call_with_repair(llm, messages, budget=2):
    for attempt in range(1, budget + 1):
        raw = llm.complete(messages, schema=RefundArgs)      # strict 或 json_schema
        audit.save_raw(raw, attempt)                          # 原文必须留
        try:
            args = RefundArgs.model_validate_json(raw)
            validate_refund(args, store)
            return args
        except (ValidationError, BizError) as e:
            if attempt == budget:
                raise
            messages = messages + [{"role": "assistant", "content": raw},
                                   {"role": "user", "content": normalize(e)}]
```

`normalize` 要做的事只有一件：把两种错误翻译成"模型能执行的动作"，并明确"这个字段不能靠改参数绕过"：

```python
def normalize(e) -> str:
    if isinstance(e, ValidationError):
        return "结构错误，只修正下列字段后重出完整 JSON：\n" + "\n".join(
            f"- {'.'.join(map(str, x['loc']))}: 期望 {x['type']}，收到 {x.get('input')!r}"
            for x in e.errors())
    return f"业务拒绝（{e.code}）：{e.detail}；不要靠改参数绕过，请改方案或转人工。"
```

不写 `normalize(e)`（把 `ValidationError` 与 `BizError` 归一成同一段人话 + 是否可重试）会怎样：模型分不清"结构错了该重写"和"业务拒绝了该放弃"，它会把 `AMOUNT_EXCEEDED` 当成格式问题，改小金额再试——从"退款被拒"变成"部分退款"，这是真实发生过的语义漂移。

还有一件容易漏的事：上线前对 schema 做一次"支持性自检"，把厂商不支持的字段在启动时就暴露出来，而不是等线上静默忽略：

```python
SUPPORTED = {"type", "properties", "required", "additionalProperties", "enum", "minimum", "maximum"}

def assert_supported(schema: dict) -> None:
    for k in schema:
        if k not in SUPPORTED:
            raise ValueError(f"strict 下可能被忽略的关键词：{k}")   # 启动即失败
```

第五，需要推理的任务用两段式：先让模型自由文本列出判断依据，再把结论喂给一次 strict 调用填空。多一次调用，换来推理不被压窄；对账单核对这类任务，这一步的准确率差异远大于省钱。

<a id="part-5"></a>

## 5. 边界与失效

**schema 嵌套三层以上或含 `oneOf`/递归**

**失效原因**　状态空间爆炸，编译慢、厂商可能直接拒绝；模型也容易把值填到错的层级

**替代做法**　压平成前缀命名（`shipping.city` → `shipping_city`），深层结构在代码里组装

---

**需要长链推理再给结论**

**失效原因**　约束解码从第一个 token 就压进结构，模型没有"想两步"的空间，推理质量下降

**替代做法**　两段式：自由文本推理 → strict 填充；或把 `reasoning` 字段放最前

---

**流式输出**

**失效原因**　部分厂商的约束解码与流式/增量返回兼容性有限，前端可能收到半截 JSON

**替代做法**　增量只用于展示态，最终以完整结构为准；流式解析用增量 JSON 解析器并容错

---

**金额之外的十进制（税率、汇率、积分）**

**失效原因**　同样的 float 陷阱，只是没人对账所以没被发现

**替代做法**　统一用整数最小单位或字符串十进制；换算集中在边界层

---

**厂商 strict 子集差异**

**失效原因**　`format`、部分数值/长度约束可能被忽略，甚至 schema 被拒

**替代做法**　业务约束单独校验；启动时对 schema 做一次"支持性自检"

---

**需要模型写长自由文本字段（说明、摘要）**

**失效原因**　约束解码对长文本没有收益，还可能截断

**替代做法**　自由文本字段单独一次调用，不塞进结构化对象

最容易被忽略的是最后一行：把长文本塞进结构化输出的某个字段，看似统一，实际让整份输出都被约束，长文本反而更容易被截断在半个句子上。

另一个常见误区是把"description 里写了要求"当成约束。description 是建议，`enum` 与 `required` 才是约束，业务规则是第三层——三者混为一谈，就会出现"明明写了金额单位是分，模型还是给了元"的争吵。

这张表也可以当上线前的检查单：每条问一句"我们线上遇到它会怎样"，答不上来的那条，就是下一个要补的闸。

<a id="part-6"></a>

## 6. 方案对比

**结构保证**

**纯 prompt + 正则**　无，靠运气

**JSON mode + 校验**　可解析

**strict / 约束解码**　符合 schema

**两段式（推理 + 填充）**　符合 schema

---

**语义保证**

**纯 prompt + 正则**　无

**JSON mode + 校验**　靠你的校验

**strict / 约束解码**　靠你的校验

**两段式（推理 + 填充）**　靠你的校验

---

**首 token 延迟**

**纯 prompt + 正则**　最低

**JSON mode + 校验**　低

**strict / 约束解码**　有编译/索引开销（经验值：毫秒到秒级）

**两段式（推理 + 填充）**　多一次调用

---

**兼容性**

**纯 prompt + 正则**　任何模型

**JSON mode + 校验**　多数模型

**strict / 约束解码**　取决于厂商支持的 schema 子集

**两段式（推理 + 填充）**　任何模型

---

**主要失败模式**

**纯 prompt + 正则**　解析失败、字段缺失

**JSON mode + 校验**　结构对但值错

**strict / 约束解码**　推理被压窄、复杂 schema 被拒

**两段式（推理 + 填充）**　成本翻倍、两段结论不一致

---

**适用规模**

**纯 prompt + 正则**　原型

**JSON mode + 校验**　中小流量、schema 简单

**strict / 约束解码**　参数填充、抽取、分类

**两段式（推理 + 填充）**　需要推理的高价值任务

选型的判断句：**抽取和参数填充用 strict，推理密集的任务用两段式**。第一列只在原型阶段成立；第二列是"没有 strict 时的兜底"，它靠校验器把结构问题挡回来，代价是重试率。

两段式的成本要单独算：它把一次调用变成两次，但第二次输出很短，实际增量往往远小于"翻倍"这个直觉；反过来，一次失败的 strict 调用要重试一到两次，总成本常常更高。

还有一条不属于这四列的形态：Tool Call 本身就是结构化输出（参数 schema 即输出 schema），此时约束解码作用在 `arguments` 上，校验仍然要在执行前做一遍——因为客户端解析后的对象才是你真正要用的东西。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能说出 JSON mode 和 strict 的区别（语法 vs 结构），知道要校验，知道金额别用 float。这一档是常识复述。

**良好**：能讲清三级保证各漏什么，能描述约束解码"每步只在合法 token 集合采样"，能解释 strict 为什么要求全 required（分支爆炸），能给出"带差异重试 + 预算 + 降级"的修复路径。

**优秀**：主动说约束解码的四个代价（首 token 延迟、schema 子集、缓存、推理被压窄），能解释 `additionalProperties: false` 的结构性原因与它顺带提供的注入防护，能给出两段式方案并说明"什么时候不该用 strict"，最后能指出这套方案的边界——深嵌套、流式、十进制之外的数值语义。

**三个常见错答**：

- "用了 strict 就不用校验了"——strict 保证结构，不保证语义；"别人的订单号 + 合法金额"照样能通过 schema。
- "重试几次总能对"——低温度下原样重试是同一分布再采样，两次不成就该换策略，否则只是烧钱。
- "金额用 float 没关系，最后 round 一下"——`int(19.99 * 100)` 是 1998，round 也只是把误差挪到另一个方向；十进制就该用十进制类型。

<a id="part-8"></a>

## 8. 延伸阅读

- OpenAI 结构化输出指南（`json_schema`、strict 要求与支持的 JSON Schema 子集）：<https://platform.openai.com/docs/guides/structured-outputs>
- JSON Schema 官方文档（`required` / `additionalProperties` / `enum` 的准确语义）：<https://json-schema.org>
- Willard & Louf, *Efficient Guided Generation for Large Language Models*（schema → FSM 索引的实现路径）：<https://arxiv.org/abs/2307.09702>
- XGrammar（CFG 约束解码与编译缓存）：<https://arxiv.org/abs/2411.15100>
- *Let Me Speak Freely? A Study on the Impact of Format Restrictions on Performance of LLMs*（格式约束对推理的影响）：<https://arxiv.org/abs/2408.02442>
- llama.cpp 的 GBNF 文法文档（手写文法的可运行示例）：<https://github.com/ggml-org/llama.cpp/blob/master/grammars/README.md>
- vLLM 结构化输出文档（多种约束解码后端的接线方式）：<https://docs.vllm.ai/en/latest/features/structured_outputs.html>
