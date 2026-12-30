# 02 工具 Schema 设计

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 工具调用是两段独立的下注：先用 `name + description` 选一个工具，再用 JSON Schema 填参数。两段的失败原因不同、可见指标不同、修法也不同，混在一起谈就一定谈不清。
>
> 对模型来说，`description` 不是文档，是 prompt——它和用户那句话处在同一个注意力场里，直接决定"下一次采样落在哪个工具名上"。两个工具都写"查询订单信息"，模型的输出就退化成一次接近抛硬币的采样：今天 48/52，明天 53/47。
>
> 对代码来说，`parameters` 不是注释，是接口契约——`city: string` 这种写法等于把开放生成塞进业务链路，模型只能编一个"最像"的值。

**读完能回答**

- 描述为什么能改变选择分布
- 参数为什么优先枚举而不是自由文本
- 工具该切多细、数量上限在哪

---

<a id="part-1"></a>

## 1. 一个真实场景

2026 年 9 月，一个客服中台的工具集里有这么两个工具：

```json
{"name": "search_order",     "description": "查询订单信息"}
{"name": "query_order_info", "description": "查询订单信息"}
```

名字略有差别，描述一模一样。背后是两个完全不同的实现：`search_order` 走 Elasticsearch，支持订单号模糊匹配和多条件筛选，单次 P99 约 180ms；`query_order_info` 走 MySQL 主库点查，只认精确订单号，P99 约 25ms，但会把订单、支付、发票三张表 join 出来。

上线两周后，现象是：同一句"帮我查一下订单 ord-20261109-8842 到哪了"，周一、周二走 `search_order`，周三开始走 `query_order_info`；某天下午 `search_order` 的 QPS 突然涨到平时的 3 倍，ES 集群 CPU 打满，而 MySQL 那边闲得发慌。

看 trace 更迷惑——两条路径都"成功"：

```text
turn=1 q="订单 ord-20261109-8842 到哪了" tool=search_order       ms=176 ok
turn=1 q="订单 ord-20261109-8842 到哪了" tool=query_order_info   ms=23  ok
turn=1 q="手机 138****0000 的单有哪些"   tool=query_order_info   ms=21  ok=false(不支持按手机号)
turn=2 q="手机 138****0000 的单有哪些"   tool=search_order       ms=190 ok   # 模型自己改道重试
```

端到端成功率还有 91%，因为模型会"试错重来"——第一次调错，工具返回空或报错，它换个工具再调一次，最后也答对了。

所以从业务指标上看不出问题，只有三样东西在报警：链路耗时方差、下游 QPS 分布、以及每次发布后的行为漂移（同一批回归样本，隔一天跑出来的工具选择不一致）。

更麻烦的是容量规划：两个下游的资源配比取决于"模型怎么选"，而这个比例每天都在变，SRE 没法定容。

这篇要解决的就是它——**为什么"描述同质化"会把选择变成抛硬币，以及怎么用 schema 把这个分布掰回来**。

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 工具描述到底是不是 prompt？

**是，而且是权重很高的一段 prompt——它和用户输入处在同一个注意力场里，直接参与"下一个 token 是不是某个工具名"的竞争。**

把生成过程摊开看：服务端把 `tools` 里的每一项按模板渲染成文本（名字、描述、参数 schema 都在里面），拼进上下文；模型在需要决定"要不要调、调哪个"的位置，实际是在一个受限词表上做分类——候选就是那几个工具名。

这个分类的分数来自两处：训练时形成的"这类请求该调工具"的先验，以及当前上下文与每个工具描述文本的匹配程度。

于是描述的作用就清楚了：**它是这个分类器的特征，不是给人看的说明书**。两个描述文本几乎相同，等于给分类器喂了两份一样的特征，输出分布自然接近 50/50；剩下的差别只来自工具名那一个 token 的微弱差异和采样噪声。

这不是"模型不稳定"，这是**结构性平局**——换任何模型，只要描述同质，抖动就会以某种形式出现，只是幅度不同。

这也解释了一个常见误判：团队看到"今天 A 明天 B"，第一反应是"模型能力不行，换个更强的"。

换模型后抖动可能变小（因为更强的模型对名字里的细微差别更敏感），但根源没动——**平局换了裁判还是平局**。正确动作是让两个候选在特征空间里明显分开。

由此得出第一条工程结论：**`description` 要按"能被区分"来写，不是按"准确"来写**。准确只保证"人能看懂"，区分才保证"模型选得对"。

而区分最有效的手段不是把描述写长，是写**负向路由**——直接点名"这种情况请改用另一个工具"。第 3 节的实验里，G3 组之所以把抖动从 6/6 压到 0/6，靠的就是这一句。

### 2.2 参数该定死还是放开？

**凡是有限集合就定死（`enum` / `const`），凡是用户原话才放开（自由字符串），中间地带要加兜底值而不是放任。**

原因在生成方式上：`{"type": "string"}` 给模型的是一个几乎无穷的输出空间，它只能按先验挑一个"最像"的值。

让它填城市，它会填"上海市浦东新区"——不是因为它理解"city 应该只到市级"，而是因为训练语料里"城市"后面接的常常是这种完整的行政区划串。

你的下游地理编码接口只认"上海"，于是报错；把报错回喂给它，它大概率换个更长的写法继续试，而不是变短。

`enum` 把这件事从"开放生成"降级成"分类"：候选从无穷变成 4 个，模型不需要理解业务语义，只需要在 4 个 token 里挑最匹配上下文的一个。

分类的准确率天然高于开放生成，而且错了能被校验器当场拦住——错误在本地暴露，不会穿透到业务层。

```jsonc
// 差：模型会自己发明值
{"properties": {"status": {"type": "string", "description": "订单状态"}}}

// 好：可选值写死，模型只能挑；新状态要改 schema 发版，这是必要成本
{"properties": {"status": {"type": "string",
                           "enum": ["pending", "paid", "shipped", "cancelled"]}}}
```

同样的道理适用于三类东西。**恒定值用 `const`**（比如某个工具只处理人民币，就写 `"currency": {"const": "CNY"}`，而不是带默认值的 string）；**单位写进字段名**（`amount_cents` 而不是 `amount`，`timeout_seconds` 而不是 `timeout`），因为只写在描述里，模型有一半概率读漏，写进字段名等于每次生成都要复述一遍单位；**金额用整数分**，浮点是二进制近似，`0.1 + 0.2` 这类累加和不同语言的序列化精度会让对账差几分钱。

有一类参数要特别小心：**模型填了也不会错、但填了就有安全含义的字段**。`user_id`、`tenant_id`、`operator` 属于这一类——它们不是"参数"，是"身份"。

这类字段不该出现在 schema 里，应该由服务端从会话上下文注入（原因见 [01 篇](01-what-is-function-calling.md)）。把它们放进 schema，等于把身份判断交给了概率。

最后是 `required` 与 `additionalProperties`。`required` 是强制模型给值的唯一手段：不标，它会"合理省略"，因为它倾向生成更短的 JSON；但也不能为了"看起来完整"把什么都标上——缺信息时它会编一个来满足约束（没给订单号就编 `ord-001`）。

`additionalProperties: false` 则是把"多填字段"变成校验错误，它挡住的是注入式的参数污染，而不是类型错误。

<a id="answer-3"></a>

### 2.3 工具粒度怎么切？

**按用户意图切，不要按后端接口切；一个后端模块的十几个接口，面向模型往往应该收敛成三五个工具。**

后端 API 是给程序用的：字段全、嵌套深、错误码多、职责单一。模型需要的是另一组属性：参数少、语义自解释、一次调用能回答一个完整问题。两者的映射关系不是一一对应，而是"多对一"。

反过来也不行。原子工具拼装（`get_user` + `get_order` + `get_logistics` 三连）看上去很干净，代价是：工具数膨胀（选择准确率下降）、往返次数上升（延迟和成本上升）、以及**中间态的失败组合爆炸**——查到了用户、查不到订单时该返回什么？模型要自己决定继续还是放弃，而这个决定每次都可能不一样。

```jsonc
// 细（原子）：三个工具，三次决策，三种失败组合
{"name": "get_user",      "description": "按用户 id 查询用户基本信息"}
{"name": "get_order",     "description": "按订单号查询订单状态"}
{"name": "get_logistics", "description": "按订单号查询物流轨迹"}

// 中（按意图）：一个工具，一次决策，语义就是用户那句话
{"name": "track_order",
 "description": "查询一个订单当前到哪了：订单状态 + 最新物流节点 + 预计送达时间。\n何时用：用户问'到哪了''什么时候到''发货了吗'，且能给出订单号。\n何时别用：用户要改地址/退款，用 modify_order / refund_order。\n返回：{status, latest_node, eta}；查不到返回空对象，不要猜测。"}
```

粗粒度也有代价，必须写清楚：参数变多（模型要一次填对）、返回体变大（回填要裁剪，见 [06](06-loop-context-cost.md)）、内部耦合（订单服务和物流服务挂一个，整体可用性取交集）。所以粒度不是越粗越好，而是**粗到"一次调用能回答一个用户问题"为止**。

一条实用的判据：**如果两个工具在同一个用户问题里几乎总是一起被调用，它们就该合并**；如果两个工具的参数几乎不重叠、回答的是不同问题，它们就该分开。

第 3 节的实验还会给出另一个信号：如果两个工具在评测集里频繁互相抢活，那不是粒度问题，是描述问题——先改描述，再考虑合并。

### 2.4 工具数量与选择准确率是什么关系？

**数量本身不是主因，混淆对的数量才是；而混淆对随数量平方增长，所以过了某个规模，治理是必须的。**

经验区间（这是估计值，不是基准数据，别当结论背）：10–20 个工具时选择还比较稳；20–30 个开始明显抖动；30 个以上不加治理基本不可用。

抖动的原因不是"上下文放不下"——30 个工具的 schema 大概几千 token，多数模型放得下；真正的原因是**注意力被稀释**：每个工具的描述都在争抢同一段概率质量，工具两两之间的语义距离越近，模型越容易在两个相邻候选之间摇摆。

三个对策，按成本从低到高。一是**命名空间**：名字加业务前缀（`crm_`、`billing_`、`order_`），让语义簇在名字这一层就可分——名字是模型最先看到的 token，前缀等于一次免费的路由提示。

二是**按场景裁剪**：每轮只给当前场景/角色需要的子集，这既是准确率手段也是权限手段。三是**工具检索**：先用一次轻量检索（embedding 或关键词）把候选从 N 缩到 5–8 个再喂给模型，检索错了还有一层兜底（[09](09-tool-ecosystem-mcp.md) 展开）。

反过来说，工具少也不等于没问题。两个工具、描述同质，就是本文开头那个场景——**区分度比数量重要一个数量级**。

<a id="part-3"></a>

## 3. 最小可复现实验

这个实验 mock 的是"描述 → 打分 → 选择"这一层：用一个词面重叠打分器近似"上下文与描述的匹配程度"，平局时随机选。

它不是模型，不能用来证明模型的准确率；它的价值是让你在没有 API 的情况下，把三组 schema 的**差异形状**跑出来，再拿真模型复核。

```python
import math
import random
import re
from collections import Counter

REQS = [
    ("q1", "订单 ord-20261109-8842 到哪了", "search_order"),
    ("q2", "我手机号 138****0000 名下的订单有哪些", "query_order_info"),
    ("q3", "帮我看看 ord-20261101-1203 发货没有", "search_order"),
    ("q4", "138****0000 这个号最近买过什么", "query_order_info"),
    ("q5", "订单号 ord-20261105-0031 现在什么状态", "search_order"),
    ("q6", "我账号下的订单列表拉一下", "query_order_info"),
]

GROUPS = {
    # G1：现状——两份一模一样的描述
    "G1 同质": {
        "search_order": ("查询订单信息", ""),
        "query_order_info": ("查询订单信息", ""),
    },
    # G2：只补了"做什么"，仍然没有负向路由
    "G2 只写做什么": {
        "search_order": ("按订单号查询订单状态与金额", ""),
        "query_order_info": ("查询订单的详细信息", ""),
    },
    # G3：四要素齐全，含"何时别用"
    "G3 四要素": {
        "search_order": (
            "按订单号查询单个订单的状态、金额和物流节点。"
            "何时用：用户给出一个具体订单号（形如 ord-YYYYMMDD-NNNN），问进度、金额、是否发货。",
            "何时别用：用户只给了手机号、姓名或账号、要查一批订单时，改用 query_order_info。",
        ),
        "query_order_info": (
            "按手机号或账号查询该客户名下的订单列表，可能返回多条。"
            "何时用：用户给了手机号或账号，问买过什么、有哪些单。",
            "何时别用：用户已给出具体订单号、只想看这一单时，改用 search_order。",
        ),
    },
}


def toks(s):
    s = s.lower()
    lat = re.findall(r"[a-z0-9_]+", s)
    han = "".join(re.findall(r"[\u4e00-\u9fa5]+", s))
    return set(lat) | {han[i:i + 2] for i in range(len(han) - 1)}


def score(req, name, pos, neg):
    r = toks(req)
    return round(1.2 * len(r & toks(pos)) + len(r & toks(name.replace("_", " ")))
                 - 1.5 * len(r & toks(neg)), 2)


def pick(group, req, seed):
    sc = {n: score(req, n, p, q) for n, (p, q) in group.items()}
    top = max(sc.values())
    return random.Random(seed).choice(sorted(n for n, v in sc.items() if v == top)), sc


def entropy(counts):
    tot = sum(counts.values())
    return abs(-sum(c / tot * math.log2(c / tot) for c in counts.values() if c))


for gname, g in GROUPS.items():
    print(f"== {gname} ==")
    hit = flip = 0
    for qid, req, want in REQS:
        picks = Counter(pick(g, req, s)[0] for s in range(100))   # 100 次采样 = 100 天
        hit += picks.most_common(1)[0][0] == want
        flip += len(picks) > 1
        print(f"  {qid} want={want:<16} dist={dict(picks)} H={entropy(picks):.2f}")
    print(f"  => 首选命中 {hit}/6，会摇摆的请求 {flip}/6\n")
```

预期输出：

```text
== G1 同质 ==
  q1 want=search_order     dist={'search_order': 47, 'query_order_info': 53} H=1.00
  q2 want=query_order_info dist={'search_order': 47, 'query_order_info': 53} H=1.00
  ...（q3–q6 同样是 47/53，H=1.00）
  => 首选命中 3/6，会摇摆的请求 6/6

== G2 只写做什么 ==
  q5 want=search_order     dist={'search_order': 100} H=0.00
  ...（其余 5 条仍是 47/53）
  => 首选命中 4/6，会摇摆的请求 5/6

== G3 四要素 ==
  q1 want=search_order     dist={'search_order': 100} H=0.00
  ...（6 条全部 100/0）
  => 首选命中 6/6，会摇摆的请求 0/6
```

三组结果的差别全在"熵"这一列。G1 的 H=1.00 是理论最大值（两个候选各占一半），意味着这个选择里**没有任何信息来自 schema**，全部来自噪声——这正好解释了"今天 A 明天 B"：不是模型变了，是你每次都在掷硬币。

G2 只救回了 1 条（q5 因为出现了"订单号"这个字面词），因为"做什么"只增加了匹配度，没有排除邻居。

G3 把 6 条全部压到 H=0，机制是负向路由：当请求里出现"手机号"时，`search_order` 的描述里那句"用户只给了手机号……改用 query_order_info"直接把它自己的分数打下去。

把这个 mock 换成真模型的做法（可执行方案）：准备 60 条真实用户问法（覆盖两类意图各 30 条），三组 schema 各跑 5 次、`temperature` 固定在默认值，统计**首选命中率**与**同一条问法在 5 次里出现过几种工具（翻转率）**。

预期现象：命中率提升幅度取决于描述区分度，但翻转率的下降通常比命中率更明显——因为平局被消掉了。

这个指标比"准确率"更能反映线上稳不稳定，值得单独建监控（见 [11](11-eval-observability.md)）。

<a id="part-4"></a>

## 4. 生产实现

Schema 的写法可以直接模板化。下面这套四要素描述 + 保守 schema 的组合，能覆盖大多数业务工具。

```python
DESC_TEMPLATE = """{what}
何时用：{when}
何时别用：{when_not}
返回：{returns}"""

TRACK_ORDER = {
    "name": "order_track_shipment",          # 域前缀 + 动词 + 对象，不含版本号
    "description": DESC_TEMPLATE.format(
        what="查询单个订单当前到哪了：订单状态、最新物流节点、预计送达时间。",
        when="用户给出具体订单号（形如 ord-YYYYMMDD-NNNN），问'到哪了''发货没''几号到'。",
        when_not="用户只给手机号或姓名时改用 order_list_by_customer；要改地址用 order_update_address。",
        returns="{status, latest_node, eta}；查不到返回空对象，不要基于空对象推断。",
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "order_id": {"type": "string",
                         "pattern": r"^ord-\d{8}-\d{4}$",
                         "description": "订单号，格式 ord-YYYYMMDD-NNNN"},
            "include_logistics": {"type": "boolean", "default": True},
        },
        "required": ["order_id"],
        "additionalProperties": False,       # 挡参数污染，不是挡类型错
    },
}
```

不写"何时别用"会发生什么：模型在两个相邻工具之间摇摆，你只能在评测集里看到 50% 左右的混淆率，却不知道原因。

不写"返回什么"会发生什么：工具返回 `{}` 时模型以为"还在处理中"，再查一遍（重复调用），或者干脆编一个答案。

不写 `additionalProperties: false` 会发生什么：多出来的字段不会报错，一路流到后端被人当真的用。

枚举必须来自单一事实源，不能手抄。下面这个生成函数把后端常量表直接变成 schema，改一处就够。

```python
ORDER_STATUS = ["pending", "paid", "shipped", "delivered", "cancelled", "refunding"]

def enum_of(values, desc):
    return {"type": "string", "enum": list(values), "description": desc}

REFUND_SCHEMA = {
    "type": "object",
    "properties": {
        "order_id": {"type": "string", "pattern": r"^ord-\d{8}-\d{4}$"},
        "amount_cents": {"type": "integer", "minimum": 1,
                         "description": "退款金额，单位：分（整数），不得超过订单实付"},
        "reason": enum_of(["quality", "late", "wrong_item", "other"], "退款原因，必须取枚举值"),
        "note": {"type": "string", "maxLength": 200},
    },
    "required": ["order_id", "amount_cents", "reason"],
    "additionalProperties": False,
}
```

不写 `enum` 会发生什么：模型把 `reason` 写成"质量问题"（中文自由文本），下游的状态机匹配不上，退款单卡在待审。

不写"单位：分"会发生什么：模型按"元"填 `199`，实际退了 1.99 元，对账时才炸。不写 `minimum` 会发生什么：负数金额通过 schema 校验，成了"反向退款"。

最后一道是 CI 检查——schema 是代码，就该被 lint。下面五条规则能拦住绝大多数低级错误。

```python
import re

BANNED_IN_NAME = re.compile(r"(_v\d+|_final|_tmp|_new)$")

def lint_tool(t):
    errs = []
    d, p = t["description"], t["parameters"]
    if "何时别用" not in d or "何时用" not in d:
        errs.append("description 缺'何时用/何时别用'")
    if len(d) > 600:
        errs.append("description 过长，边际收益递减且吃 token")
    if p.get("additionalProperties") is not False:
        errs.append("parameters 必须 additionalProperties:false")
    if BANNED_IN_NAME.search(t["name"]):
        errs.append("工具名含版本号/临时标记")
    for k, spec in p.get("properties", {}).items():
        if spec.get("type") in ("integer", "number") and not (
            k.endswith(("_cents", "_seconds", "_ms", "_count", "_id"))
            or "单位" in spec.get("description", "")
        ):
            errs.append(f"{k} 是数值但没写单位")
        if spec.get("type") == "string" and "enum" not in spec and k.endswith("status"):
            errs.append(f"{k} 看起来是枚举，却写成了自由字符串")
    return errs
```

不写这套 lint 会发生什么：schema 的质量完全取决于写的人当时有没有想起来——三个月后新加的工具一定是"描述一句话、参数全放开"的风格，而你在线上看到的是选择准确率缓慢下滑，找不到单点原因。

<a id="part-5"></a>

## 5. 边界与失效

Schema 能救的是"可被描述清楚的区分"和"有限集合的参数"。下面五种情况，再好的 schema 也救不了。

**工具本身语义重叠（同一能力两个入口，一个走缓存一个走主库）**

**失效原因**　这不是描述问题：两个工具对模型来说回答的是同一个问题，任何区分都是人为的，模型只能靠概率

**替代做法**　合并成一个工具，把"走缓存还是主库"降级为服务端内部策略；确需暴露时改成参数（`consistency: "fast" | "strong"`）

---

**模型能力不足（小参数、蒸馏、长上下文退化）**

**失效原因**　描述写对了它也读不进去：注意力分配和指令遵循同时不够，改描述只能小幅改善

**替代做法**　减少候选到 2–3 个、参数收敛到单字段、必要时用 `tool_choice` 直接指定；或在前面加一层规则路由

---

**需要多步推理才能判断该用哪个（先查订单状态才知道能不能退款）**

**失效原因**　选择发生在推理之前，schema 无法表达"先查再决定"的顺序依赖

**替代做法**　把顺序依赖写进工具本身（`refund_order` 内部校验状态），或用两步工具：`check_refundable` 与 `refund_order`，并在描述里写明前后关系

---

**业务规则本身无法一句话说清（折扣资格涉及会员等级、券叠加、风控名单）**

**失效原因**　描述里塞不下完整规则，塞了也没人（模型）能可靠执行

**替代做法**　规则留在代码里，工具只暴露"能不能"的查询接口（`check_discount_eligibility`），让模型查而不是算

---

**工具副作用需要授权（退款、改地址、发短信）**

**失效原因**　Schema 只能约束参数形状，不能约束"该不该做"

**替代做法**　权限标签 + 审批闸门：`side_effect: true` 的工具强制走人审或额度限制（[08](08-streaming-and-hitl.md)）

一条通用判断：**schema 能治"表达不清"，治不了"设计不清"**。工具切的粒度不对、能力边界重叠、业务规则复杂——这些问题在 schema 层面表现为"怎么写都摇摆"，正确的动作是回去改工具设计，而不是继续加形容词。

<a id="part-6"></a>

## 6. 方案对比

粒度是三选一，不是越多越好。下表按同一业务（订单查询）的三种切法对比。

**单次延迟**

**原子工具（get_user / get_order / get_logistics）**　高：N 次模型往返，串行累加

**业务工具（track_order / refund_order）**　中：1 次往返 + 1 次内部并行调用

**意图工具（handle_order_question，内部编排）**　低：1 次往返，内部全并行

---

**成本**

**原子工具（get_user / get_order / get_logistics）**　高：每轮都带完整工具集，往返多

**业务工具（track_order / refund_order）**　中

**意图工具（handle_order_question，内部编排）**　低（但工具内部逻辑变重）

---

**实现复杂度**

**原子工具（get_user / get_order / get_logistics）**　低：一个接口一个工具，映射直接

**业务工具（track_order / refund_order）**　中：要写聚合、裁剪、部分失败处理

**意图工具（handle_order_question，内部编排）**　高：意图识别、内部编排、错误归并都在工具里

---

**典型失败模式**

**原子工具（get_user / get_order / get_logistics）**　选错工具、跑到一半缺参数、多次往返后超步数

**业务工具（track_order / refund_order）**　参数多填错、返回体过大、内部耦合导致整体不可用

**意图工具（handle_order_question，内部编排）**　意图误判后整段跑偏，且难以在中间插手

---

**适用规模**

**原子工具（get_user / get_order / get_logistics）**　工具总数 < 10、接口本身语义清晰

**业务工具（track_order / refund_order）**　主流选择：10–30 个工具的业务系统

**意图工具（handle_order_question，内部编排）**　场景极固定（如只做"查订单"）、对延迟极敏感

我的默认选择是**业务工具为主、原子工具只在对精度有要求的写操作上保留**（比如退款要独立成一个工具，因为它的审批和审计路径与查询完全不同）。

判断依据不是优雅，是失败模式：业务工具的失败是"参数错"，能靠 schema 和校验兜；原子工具的失败是"组合错"，只能靠编排兜，而编排错了很难在 trace 上看出来。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能说出"描述决定选不选得对、schema 决定填不填得准"，知道参数优先用 `enum`，知道要标 `required`。

**良好**：能讲清描述与用户输入同处一个注意力场，同质描述会导致结构性平局（并用"熵"或"翻转率"描述这个现象）；能说出四要素（做什么/何时用/何时别用/返回什么），并指出"何时别用"是最少人写、收益最大的一条；能说出单位写进字段名、金额用整数分、`additionalProperties: false` 挡的是参数污染。

**优秀**：能把粒度、数量、区分度三件事串起来——工具数不是主因，混淆对数量才是，而混淆对随数量平方增长；能给出治理顺序（先改描述，再合并/裁剪，最后上工具检索）；能说清 schema 的边界：它能治"表达不清"，治不了"设计不清"，语义重叠的工具应该合并而不是硬写描述；最后能落到指标：选择准确率 + 混淆对矩阵 + 翻转率，三者一起看才知道是描述问题还是模型问题。

三个常见错答，以及为什么错：

- **"描述越长越详细越好"**：错在把"给人看的文档"和"给模型的分类特征"混为一谈。过长描述会稀释关键信号、多吃 token，还可能与邻居工具产生更多词面重叠，反而更容易混。判据不是字数，是"换个没看过代码的人能不能判断该不该用"。
- **"工具越原子越好，符合单一职责"**：错在把后端设计原则直接搬到模型侧。单一职责对代码是对的，对模型意味着更多次决策和更多失败组合；面向模型的接口应该按用户意图聚合。
- **"选择不准就换个更强的模型"**：错在把结构性问题当成能力问题。平局换裁判还是平局；先看描述是否有区分度、是否有负向路由，再谈换模型。

<a id="part-8"></a>

## 8. 延伸阅读

- [OpenAI — Function calling 指南](https://platform.openai.com/docs/guides/function-calling)：工具定义字段、`strict` 的 schema 子集限制，以及官方对描述写法的建议。
- [Anthropic — Tool use 概览](https://docs.anthropic.com/en/docs/agents-and-tools/tool-use/overview)：`input_schema` 的写法与"描述要说明何时使用"的官方口径（具体措辞与最佳实践页以官方文档为准）。
- [JSON Schema 2020-12](https://json-schema.org/draft/2020-12/json-schema-core)：`enum`、`const`、`pattern`、`additionalProperties` 的精确定义——写 schema 前值得过一遍关键字语义，尤其是 `additionalProperties` 与 `required` 的交互。
- [Gorilla (arXiv:2305.15334)](https://arxiv.org/abs/2305.15334)：检索 API 文档来提升调用准确率，论文里"文档质量决定调用准确率"的结论正好对应本文的"描述即 prompt"。
- [ToolLLM (arXiv:2307.16789)](https://arxiv.org/abs/2307.16789)：大规模真实 API 下的工具选择与多工具泛化，能看到工具数量上升时选择误差的变化趋势。
- [Berkeley Function Calling Leaderboard](https://gorilla.cs.berkeley.edu/leaderboard.html)：分项评测（选对工具 / 填对参数 / 多轮 / 并行），适合给你的评测集设计做参照。
- [Model Context Protocol 规范](https://modelcontextprotocol.io/specification)：`tools/list` 返回的 `inputSchema` 就是本文说的那层契约，看它在协议层怎么定义工具边界。
