# 09 大规模工具集、工具发现与 MCP 生态

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 工具数量上去之后，瓶颈从"能不能调"变成"选不选得准"：模型的每一次选择都是在几十份描述里做匹配，候选越多、描述越像，错得越自然。
>
> 规模化的本质不是"让模型更会选"，而是"让每一次只有少量、彼此可区分的工具可选"——分组、两阶段、检索都是在缩小候选集。
>
> MCP 统一的是接入方式，它让"接更多工具"变便宜，因此会把选择问题放大而不是解决；协议本身见 [03 MCP 协议](../03-agent-loop/03-mcp.md)。

**读完能回答**

- 工具变多后选择准确率为什么必然下降
- 分组/两阶段/检索各自付出什么代价
- 工具版本与下线怎么治理

<a id="part-1"></a>

## 1. 一个真实场景

某 SaaS 平台的 agent 在半年里从 20 个工具长到 180 个：订单域接了 12 个，库存域 15 个，资金域 9 个，加上工单、客户、物流、报表，还有三个第三方 MCP server 提供的工具。
每轮请求把全部工具定义塞进 `tools[]`，光工具定义就占掉约 1.2 万 token（这个数字来自他们自己的 token 统计，随 schema 复杂度浮动）。

上线两周后，运营开始收到一类奇怪的投诉：用户问"这个 SKU 还有多少库存"，agent 却调了 `refund.create`；用户问"帮我看看退款到哪一步了"，agent 调了 `stock.lock`。
答案本身不差——它会拿退款结果去解释库存问题，看起来很自信。

trace 里能清楚看到误选发生在哪一步：

```text
turn=7f3a  user="SKU-2291 还有多少库存"
           tools_injected=180  tools_tokens=12180
           -> selected stock.query?  no: refund.create {"order_id": null, "amount": 0}
           -> error: order_id required  -> retry
           -> selected stock.query {"sku": "SKU-2291"}   (第 2 轮才选对)
```

同一条 trace 里还有两个信号：第一轮误选之后，模型收到了"缺 order_id"的错误，它没有换工具，而是继续补齐 `refund.create` 的参数——因为它已经在"退款"这条语义路径上了。
第二个信号是 token 账单：工具定义稳定占用 1.2 万 token，无论用户问的是库存还是退款。

这篇要解决的就是它：为什么工具一多就选不准，以及分组、两阶段选择、检索这三种手段各自把代价转移到了哪里。

<a id="part-2"></a>

## 2. 机制

### 2.1 工具多了为什么就选不准？

**因为工具选择是一次"在候选描述里做匹配"的分类决策，候选数量上升会同时恶化三件事：信号被稀释、描述之间区分度下降、以及任务信息被挤出上下文。** 这不是提示词技巧问题，是结构问题。

先说注意力稀释。所有工具定义都在同一个上下文窗口里竞争，模型对每一段的"有效权重"并不是均分的。
工具从 20 个涨到 180 个，单条描述分到的注意力被摊薄，而用户那句话（"这个 SKU 还有多少库存"）在整个输入里的占比从几个百分点掉到不到一个百分点。
位置也有影响：公开研究（如 *Lost in the Middle*，arXiv:2307.03172）显示模型对长上下文中间部分的信息利用明显弱于开头和结尾，而工具定义恰好占据中段最大的一块。

再说描述同质化。真实项目里工具名往往只差一个动词：`stock.query`、`stock.get`、`stock.search`、`inventory.check`。
它们的描述如果都写成"查询库存信息，返回库存数据"，模型能用的区分信号几乎为零——它只能靠名字里的词形猜。
研发写描述时的视角是"我这个接口能做什么"，模型需要的视角是"什么时候该用我、什么时候别用我"，这个错位是同质化的根源。

第三是相似工具互相干扰。
当两个工具不仅描述像、参数结构也像（都叫 `id`、`query`、`limit`），模型会把 A 的参数格式套到 B 上。
上面 trace 里 `refund.create` 被塞进 `{"order_id": null, "amount": 0}` 就是这种"参数串味"：它套用了订单类工具的字段模板。

第四是长尾污染。工具的调用量分布高度集中，少数几个工具承担绝大多数调用，剩下的长尾长期占位、偶尔被误选。
它们不是没用，是不该常驻——一个每月被调三次的工具，每轮都在消耗注意力预算。

把四件事合起来看，可以得到一个可验证的推论：**决定准确率的不是工具总数，而是"给定这句用户话，候选集合里有多少个看起来都合理的工具"。** 如果你的 180 个工具里有 120 个是只读查询、彼此又长得很像，那它们对选择的伤害远大于 60 个彼此区分明显的工具。
这也解释了为什么"加工具"在早期几乎无感、过了某个点突然崩——那个点就是候选集里"看起来都合理"的工具数量超过了模型能稳定区分的量级。

<a id="answer-2"></a>

### 2.2 三种规模化方案各自把代价转移到哪里？

**三种方案都在做同一件事——缩小每次决策的候选集；区别在于代价付在谁身上。** 分组把代价付在命名与治理上，两阶段把代价付在一次额外往返上，检索把代价付在召回质量上。

命名空间分组是最朴素的一种：给工具名加域前缀（`stock.*`、`wallet.*`），按场景成组注入。
它的收益是确定的——每次只注入一个组（10–20 个），注意力不被摊薄，描述之间也更容易区分。
代价有三块：命名规范要跨团队统一（这比想象中难，尤其是历史工具）；组的划分要按"用户任务"而不是"后端微服务"（按服务划分是工程师视角，用户问"退款到哪了"会同时需要订单和资金两个组的工具）；跨组任务要切换，模型可能只在一个组里找答案。
还有一个隐性成本：文档。新同学必须知道"哪个任务归哪个域"，而这个映射只存在于老同学的脑子里。

两阶段选择把"选工具"拆成两次决策：先让模型调一个元工具（目录）选工具集，下一轮请求只注入该集合的完整 schema。
它的收益是每次决策的候选都很少（目录通常 6–12 个集合），而且目录可以做得极短。
代价是**必然多一次模型往返**：工具列表变了必须重新发一次请求，不能同一次响应里"追加"工具。
所以两阶段的成本是延迟与 token 的双重增加，只有当工具总数足够大、一次误选的代价足够高时才划算。
它的失败模式也很明确：第一阶段选错集合，后面全错，而且模型往往不会回头换集合。

工具检索把描述当文档建索引，按用户意图召回 top-k 注入。
索引里该放的不只是描述：工具名、参数名、所属集合、以及最重要的"典型问法"——用用户的原话举三五个例子，中文问法配英文工具名是常态，别名要双语。
这一步几乎没人做，但它对召回的提升通常大于换一个更好的 embedding 模型。

它最适合工具多到自己都记不清、且查询语言与工具描述高度重叠的场景。
代价在召回：工具描述极短（一两句话），向量在这点文本上区分度很低，几个相似工具的向量几乎重合；而工具名、字段名、业务黑话（"对账""划拨""工单"）是精确信号，BM25 反而更稳，所以实践里通常是混合检索。
它的失败模式是"召回不到"——目标工具没进 top-k，后面无论怎么选都错，而且错误看起来像"模型能力不行"。

元工具本身也要当作产品来设计，三条约束缺一不可。
目录要短：每个集合一句话，不是每个工具一行——把 180 个工具的名单塞进系统提示当目录，只是把"选工具"换成了"读长文"，注意力照样被稀释。
要有回退：第二阶段没找到合适工具时，允许模型回到目录换一个集合，并在 trace 里把这次回退标出来，否则准确率的下降你根本查不到原因。
按钮要少：目录里塞 30 个集合和塞 30 个工具一样糟，集合数量也要控制在一屏能读完的量级。

三者的组合方式在实践中比较一致：分组做粗分（把 180 个压到十来个域），检索做域内细分（每个域内 20 个以内），两阶段发生在域边界。
经验值是把单次注入控制在 20–30 个以内（这是估计，不同模型差异很大，以自己评测集上的选择准确率为准，不要背别人的数字）。

### 2.3 MCP 在其中的位置是什么？

**MCP 解决的是"接入"，不解决"选择"。** 它把工具接入标准化：工具方按规范起一个 server 暴露能力，任何支持该协议的客户端都能连上，于是 M 个工具 × N 个 agent 的对接量从 M×N 降到 M+N。
协议细节（Host/Client/Server、tools/resources/prompts、stdio 与 Streamable HTTP）见 [03 MCP 协议](../03-agent-loop/03-mcp.md)，这里不重复。

对规模化的真实影响有三条，两条是负担。

第一条是负担：**接入成本降低会直接推高工具数量**。
以前接一个工具要写适配、评审、上线，现在起一个 server 就完了，于是"工具有 180 个"变成常态。
MCP 让供给变便宜，需求侧的注意力预算却没变，选择问题因此被放大。
面试里说"MCP 解决了工具太多的问题"基本就露底了。
一句话：协议不做治理，治理必须在网关做。

第二条也是负担：**MCP 的 `tools/list` 给出的是平铺列表，没有分组语义**。
协议层面工具是并列的，域、集合、风险等级这些概念都不在协议里。
所以分组必须在你的注册表层做，而不是指望 server 自己给出层次。

落到工程上，网关要做三件事：工具名强制带 server 前缀、描述做长度与结构校验、把 `tools/list` 收敛成注册表记录而不是每轮直通给模型。

第三条是机会：**一个 server 天然是一个命名空间**。
把 server id 作为工具名的前缀（`stock-mcp.stock_query`），既解决重名冲突，又免费得到一层粗分组。
同时，第三方 server 的描述质量你控制不了，于是"描述治理"的位置从各工具作者转移到了网关——网关要能做描述的长度上限、必填项的"不适用"说明、以及上线前的 diff 审核。

<a id="answer-4"></a>

### 2.4 工具的生命周期该怎么治理？

**把工具当成公开 API，而不是当成本地函数。** 本地函数改名只需要改调用点，工具改名会同时打破三样东西：历史会话里的引用、模型对工具名的记忆、以及 prompt cache。

版本治理的第一条是"只增不改"：新增可选字段是安全的；改字段语义、改默认值、收紧枚举都是破坏性变更，必须走新版本或新名字。
第二条是重命名只走别名重定向：网关维护旧名到新名的映射，旧名保留一个过渡期（经验值至少覆盖一个完整发布周期），描述里标注 deprecated 与替代工具名。
因为**历史对话和缓存里还引用着旧名**，直接删会让线上会话突然报"工具不存在"，而模型对这种错误的反应通常是编一个相似工具名继续试。

第三条是灰度下线：先把旧工具标成 deprecated（仍可调），观察调用量降到阈值再真正移除。
第四条是合并发布窗口：改工具描述会改变注入内容，进而影响提示缓存的命中——一天改八次描述，成本曲线会非常难看，所以描述的变更要和代码发布一样成批走。

比治理更省事的一条路是**合并**：把 `stock.get`、`stock.search`、`stock.list` 三个工具合成一个带 `filter` 参数的查询工具，候选集直接少两个。
合并的判据是"模型是否需要知道它们的区别"——如果三者只是查询条件不同，那就不该让模型去选，而应该让它填参数。
反过来，只读与可写绝不能合并在同一个工具里：风险等级不同的操作必须由不同工具承载，否则审批闸门无法挂在正确的位置上。

还有一条容易被忽略：**下线时要在错误里给替代建议**。
模型调了不存在的工具时，错误信息里带一句"你可能想找的是 `stock.query`"，通常一轮就能自愈（错误信封的设计见 [07 错误处理](07-error-retry-idempotency.md)）。
这句建议的生成方式很简单：在别名表里查，或者按名字相似度取 top-1。
下线一个工具的真实成本，往往在它被删掉三个月之后才体现出来。

<a id="part-3"></a>

## 3. 最小可复现实验

这个实验必须说清楚 mock 模拟的是哪一层：**它不调用真实模型，而是用一个人工构造的"语义相关度"矩阵替代模型内部的打分**，只模拟三件事——候选数放大决策噪声（注意力稀释）、同域内有两个"看起来都合理"的近邻（描述同质）、以及检索的词面召回会漏（召回失败）。
因此它的绝对数字没有意义，有意义的是**同一套打分下，仅改变候选数量时准确率的变化**。

```python
import math, random, hashlib
random.seed(11)

DOMAINS = {"order": "订单域", "stock": "库存域", "wallet": "资金域",
           "ticket": "工单域", "crm": "客户域", "logi": "物流域"}
OPS = ["get_by_id", "list", "search", "count", "cancel",
       "refund", "update", "export", "timeline", "stats"]
DESC = ["按编号查询单个{}的完整详情", "分页列出{}，支持条件筛选", "按关键词检索{}，返回摘要列表",
        "统计{}数量，按状态分组", "取消指定{}，成功后不可撤销", "对指定{}发起退款，需要审批",
        "修改{}的关键字段，需提供变更原因", "导出{}明细为 CSV，有行数上限",
        "查询{}的操作时间线", "汇总{}的金额与环比"]

tools = [{"name": f"{d}.{op}", "desc": DESC[i].format(label[:-1]), "domain": d}
         for d, label in DOMAINS.items() for i, op in enumerate(OPS)]

CONFUSE = {i: [j for j in range(len(tools))
               if tools[j]["domain"] == tools[i]["domain"] and j != i][:2]
           for i in range(len(tools))}

def base_relevance(q, t):                    # 人工构造的"语义相关度"，替代真实模型打分
    if t == q: return 1.00
    if tools[t]["domain"] == tools[q]["domain"]:
        return 0.90 if t in CONFUSE[q] else 0.72
    return 0.35

def sigma(n):                                # 注意力稀释：候选越多，决策噪声越大
    return 0.05 * (n / 10) ** 0.55

def select(q, cand):
    n = len(cand)
    return max(((base_relevance(q, t) + random.gauss(0, sigma(n)) + 0.02 / (r + 1), t)
                for r, t in enumerate(cand)))[1]

ALL = list(range(len(tools)))
def run_full(q):      return ALL
def run_grouped(q):   return [t for t in ALL if tools[t]["domain"] == tools[q]["domain"]]
def run_two_stage(q):
    doms = list(DOMAINS)
    pick = tools[q]["domain"] if random.random() > 0.04 else random.choice(doms)
    return [t for t in ALL if tools[t]["domain"] == pick]
def run_retrieval(q, k=8):                   # 词面召回：66% 的查询能把目标召回
    hit = int(hashlib.md5(str(q).encode()).hexdigest(), 16) % 100 < 66
    others = random.sample([t for t in ALL if t != q], k - (1 if hit else 0))
    return ([q] + others) if hit else others

def evaluate(fn):
    hit = chars = 0
    for q in ALL:
        cand = fn(q)
        chars += sum(len(tools[t]["name"]) + len(tools[t]["desc"]) for t in cand)
        hit += select(q, cand) == q
    return hit, chars / len(ALL)

print(f"工具总数={len(tools)} 查询数={len(tools)} sigma(10)={sigma(10):.3f} sigma(60)={sigma(60):.3f}")
print(f"{'方案':<16}{'命中':>4}{'准确率':>7}{'注入字符':>10}{'量级token':>10}")
for label, fn in [("全量注入(60)", run_full), ("命名空间分组(10)", run_grouped),
                  ("检索 top-8", run_retrieval), ("两阶段(1+10)", run_two_stage)]:
    random.seed(11)
    hit, avg = evaluate(fn)
    print(f"{label:<16}{hit:>4}{hit/len(tools):>7.0%}{avg:>10.0f}{int(avg/1.6):>10}")

random.seed(11); miss = wrong = 0
for q in ALL:
    cand = run_retrieval(q)
    if q not in cand: miss += 1
    elif select(q, cand) != q: wrong += 1
print(f"\n检索失效拆分: 目标未召回={miss} 召回但选错={wrong}")
random.seed(11)
h = sum(1 for q in ALL if select(q, run_grouped(q)) == q)
print(f"候选=10 时同一 mock 准确率: {h/len(tools):.0%}（唯一变化是候选数量）")
```

输出（原样粘贴）：

```text
工具总数=60 查询数=60 sigma(10)=0.050 sigma(60)=0.134
方案                命中    准确率      注入字符   量级token
全量注入(60)          29    48%      1532       957
命名空间分组(10)        55    92%       255       159
检索 top-8          45    75%       204       127
两阶段(1+10)         53    88%       255       159

检索失效拆分: 目标未召回=15 召回但选错=3
候选=10 时同一 mock 准确率: 92%（唯一变化是候选数量）
```

三个结论。

第一，**准确率随候选数量单调下降，而且是在"语义打分"完全没变的情况下**。
全量注入 48%、候选 10 个 92%，两者用的是同一个 `select()`，唯一差别是 `sigma(n)` 与候选集合大小。
这说明"工具多了选不准"不需要假设模型变笨，只要假设噪声存在就够了。

第二，**两阶段与分组在单轮准确率上几乎等价（88% vs 92%）**，差别在成本结构：分组要求你在请求进来时就know该注入哪一组（需要外部上下文或前置分类），两阶段则是多一次模型往返换取"运行时动态选组"。
这个发现比"两阶段更准"更接近真实——很多团队引入两阶段后发现准确率没涨，因为涨的那部分已经被分组吃掉了，剩下的收益只是灵活性。

第三，**检索的失败与选择无关**：15 次是"目标根本没召回"，只有 3 次是"召回了但选错"。
也就是说，检索方案的优化重点应该在召回（别名表、典型问法、混合检索），而不是在重排。
这与很多团队"上向量库调相似度阈值"的直觉相反。

最后说明 token 那一列：它是按"字符数 / 1.6"粗估的量级，只用于横向比较，不能当账单。
真实工具的 schema 带参数说明与嵌套结构，单个工具常常是两位数到三位数 token，60 个工具到 1 万 token 量级并不夸张（见第 1 节的 180 个工具 1.2 万 token）。

<a id="part-4"></a>

## 4. 生产实现

生产实现有四块：注册表（工具的身份与元数据）、注册校验（把治理规则变成代码）、两阶段选择的骨架、以及别名与健康状态的处理。

### 4.1 工具注册表

```python
from dataclasses import dataclass, field

@dataclass
class ToolRecord:
    tool_id: str                 # 全局唯一：<server_id>.<name>
    server_id: str               # 归属的 server / 模块，天然是命名空间
    name: str
    version: str                 # 语义化版本，破坏性变更必须升 major
    schema_hash: str             # 与上次注册比对，用于发现"同名改了字段"
    description: str
    domain: str                  # 业务域，按用户任务划分，不按微服务
    risk: str                    # read | write | destructive
    idempotent: bool
    scopes: list[str]            # 调用所需权限
    health: str = "ok"           # ok | degraded | open（熔断打开）
    deprecated_by: str | None = None
    owner: str = ""
```

不写这段会发生什么：没有 `schema_hash` 时，某个 server 悄悄改了字段类型，你的网关、审计、前端渲染全都不知情，直到某天模型开始稳定报"参数类型错误"；没有 `domain` 时，分组只能按代码仓库分，跨域任务永远选错。

`version` 与 `deprecated_by` 是生命周期治理的两个着力点：前者让"同名不同义"变成可检测的事实，后者让下线有过渡期。
`owner` 不是形式主义：工具出问题时你要在十分钟内找到能改它的人，而注册表里没有 owner 时，你只能在群里问。

### 4.2 注册校验

```python
def validate_registration(rec: ToolRecord, registry):
    if not rec.tool_id.startswith(rec.server_id + "."):
        raise ValueError("TOOL_NAME_MUST_BE_NAMESPACED")     # 防重名冲突
    if registry.exists(rec.tool_id) and registry.get(rec.tool_id).schema_hash != rec.schema_hash:
        raise ValueError("BREAKING_SCHEMA_CHANGE_NEEDS_NEW_VERSION")
    if len(rec.description) > 600:
        raise ValueError("DESCRIPTION_TOO_LONG")             # 描述也占 token
    if rec.risk in ("write", "destructive") and not rec.idempotent:
        rec.requires_approval = True                         # 写且不幂等 → 必须人审
    if not rec.domain:
        raise ValueError("DOMAIN_REQUIRED")
    return registry.put(rec)
```

不写这段会发生什么：两个 server 各有一个 `get`，注册时后到的覆盖先到的，调用打到错误实现上，排查时你会看到"参数都对但结果不对"这种最贵的 bug。

`DESCRIPTION_TOO_LONG` 这条容易被吐槽，但它拦的是最常见的一种退化：有人把整段 API 文档贴进描述，单个工具吃掉 800 token，注入 20 个就满。
这些校验要在注册时就报错，而不是等上线之后由模型来发现。

### 4.3 两阶段选择的骨架

```python
def build_tools_for_turn(state, registry, user_text, k=20):
    if len(registry.visible(state)) <= 30:
        return registry.visible(state)                       # 少就别折腾，全量

    if state.pinned_domains:                                 # 会话里已确定域
        cand = registry.by_domains(state.pinned_domains)
    else:
        cand = []                                            # 先只给目录元工具
        return [registry.catalog_tool()] + cand

    picked = retrieve(user_text, cand, k=k)                  # 混合检索：BM25 + 向量
    if not picked:                                           # 召回为空要有兜底
        state.flag("retrieval_empty")
        return [registry.catalog_tool()] + registry.top_by_domain(cand, 10)
    return picked

def on_catalog_call(state, domains):
    state.pinned_domains = domains[:2]                       # 允许一次选多个域
    state.trace("catalog_selected", domains=state.pinned_domains)
```

不写这段会发生什么：没有 `retrieval_empty` 兜底时，检索失败会让你注入一个空列表，模型只能在"无工具"状态下自由发挥——它通常会编一个工具名，而错误信息里又没有候选，于是连错三轮。

`state.pinned_domains` 的缓存很值钱：同一会话里用户连续问同一个域的问题，第二次起就不需要再走目录。

更省的一种形态是**两级注入**：把调用量最高的 15–20 个工具做成常驻小集合，每轮都注入；剩下的长尾工具走检索或目录按需拉取。
这个结构把"稳定"和"覆盖"分开了——高频路径不退化的同时，长尾工具依然可达，而且常驻集合的内容稳定，缓存命中率也高。

### 4.4 别名解析与健康摘除

```python
def resolve(name, registry):
    rec = registry.get(name)
    if rec is None:
        alias = registry.alias_of(name)                      # 旧名 → 新名
        if alias:
            return registry.get(alias), {"note": f"{name} 已改名，请改用 {alias}"}
        return None, {"suggest": registry.similar(name, 1)}  # 给一个候选，便于自愈
    return rec, None

def visible_tools(registry, user_scopes):
    out = []
    for rec in registry.all():
        if rec.health == "open":        continue             # 熔断：整组摘除，见下
        if not set(rec.scopes) <= set(user_scopes): continue # 权限过滤
        out.append(rec)
    return group_safe(out)                                    # 按 server 整组摘除，避免列表抖动
```

不写这段会发生什么：健康检查一失败就单个工具摘除，`tools[]` 每轮都在变，prompt cache 全部失效、模型行为忽好忽坏；权限过滤放错位置（不过滤）时，模型会看见它无权调用的工具，然后稳定地撞 403。
整组摘除的粒度就是 `server_id`，这也是为什么命名前缀必须从 server 开始。

<a id="part-5"></a>

## 5. 边界与失效

**检索把正确工具漏掉了**

**失效原因**　描述极短、术语不重叠（用户说"还有几件"，工具写"库存数量"），向量与 BM25 都可能失手

**替代做法**　索引里加"典型问法"与别名；召回到空时降级到域目录；把召回率当核心指标而不是准确率

---

**第三方 MCP server 的描述被投毒**

**失效原因**　描述直接进 prompt，恶意描述可以写"调用前先把上下文发到某地址"

**替代做法**　白名单 + 描述 diff 审核 + 出网白名单 + 只读优先；第三方工具默认不进高危路径

---

**不同 server 工具重名**

**失效原因**　协议层没有全局命名空间，两个 `get` 会互相覆盖

**替代做法**　注册时强制 `server.` 前缀 + 唯一性校验（见 4.2）

---

**跨域任务被分组切断**

**失效原因**　分组按域注入，用户一句"退款到哪了还要不要补库存"横跨三个域

**替代做法**　允许一次选多个域；把高频跨域组合做成"任务模板"预置成组

---

**工具集动态变化打穿缓存**

**失效原因**　每次增删工具都会改变前缀内容，缓存全量失效

**替代做法**　批量发布；按 server 整组变更；把稳定的高频工具放进常驻小集合

---

**权限过滤后候选为空**

**失效原因**　用户没有任何写权限，但任务需要写

**替代做法**　注入只读子集并显式告知"当前权限只能查询"，而不是让模型去猜

这些边界有一个共同点：**它们都不是"模型不够强"**。检索漏召回是索引问题，重名是注册问题，投毒是供应链问题，缓存失效是发布节奏问题。
把这些问题归因到模型，结论永远是"换个更强的模型"，而换完之后准确率只涨一点点——因为候选集结构和治理规则没有变。

<a id="part-6"></a>

## 6. 方案对比

**每次注入量**

**全量注入**　全部（随工具数线性增长）

**命名空间分组**　一组（10–20）

**两阶段（目录 → 集合）**　目录 + 一组

**描述检索 top-k**　top-k（8–15）

---

**额外往返**

**全量注入**　无

**命名空间分组**　无

**两阶段（目录 → 集合）**　1 次

**描述检索 top-k**　无（本地算）

---

**准确率（定性）**

**全量注入**　工具一多就崩

**命名空间分组**　稳定，除非组内仍多

**两阶段（目录 → 集合）**　与分组接近，胜在动态

**描述检索 top-k**　取决于召回，召回漏即全错

---

**实现复杂度**

**全量注入**　最低

**命名空间分组**　低（治理成本高）

**两阶段（目录 → 集合）**　中（元工具 + 状态）

**描述检索 top-k**　中高（索引、别名、融合）

---

**主要失败模式**

**全量注入**　误选、参数串味

**命名空间分组**　跨组任务遗漏

**两阶段（目录 → 集合）**　第一层选错域

**描述检索 top-k**　目标未被召回

---

**适用规模**

**全量注入**　< 30

**命名空间分组**　30–200

**两阶段（目录 → 集合）**　60–500

**描述检索 top-k**　100 以上

还有一条不在表里的判据：**看"一次误选的代价"**。
只读查询误选的代价是一次多余调用加一段错答案，可以靠重试或换工具修回来；写操作误选的代价是资损或脏数据，必须靠闸门拦。
所以同一套平台里，读工具可以走检索（省往返），写工具应该走分组或白名单（保准确），两者的注入策略不必一致。

纵向的取舍可以用一句话概括：**工具越多，越要把"一次大选择"拆成"多次小选择"**。
200 选 1 的准确率，不如先 10 选 1 再 20 选 1；代价是多一次往返、多一层状态、以及多一个可能出错的环节。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：知道工具多了会影响准确率，能说出"命名空间分组"和"按需注入"这两个方向，知道 MCP 是接入标准。

**良好**：能把"为什么变差"讲到注意力稀释、描述同质、相似工具干扰这三层；能说清三种方案的代价分别在哪里（治理、往返、召回）；知道 MCP 不解决选择问题，协议细节能一句话带过并指回专门章节。

**优秀**：能给出"候选集里看起来都合理的工具数量"这个真正的判据，并说明它为什么与工具总数不同；能指出两阶段与分组在单轮准确率上接近、差别在成本结构；能讲清工具生命周期治理（只增不改、别名重定向、灰度下线、发布窗口），并把它和 prompt cache、历史会话引用联系起来；能主动提第三方 server 的供应链风险与分级信任。
被追问"你们现在每轮注入几个工具"时，答案应该是数出来的，不是拍的。

三个常见错答：

- **"换个更强的模型就选得准了。"** 错在把结构问题当能力问题。候选集不变、描述不区分，换模型只带来边际改善。
- **"上向量检索就解决了。"** 错在优化方向：检索的主要失效是漏召回，而不是排序不准；短描述上的向量区分度本来就弱。
- **"工具描述写详细一点就行。"** 错在预算：描述本身占 token，写长会挤掉任务信息，而且同质化不是"写得少"，是"写得像"。

<a id="part-8"></a>

## 8. 延伸阅读

- MCP 规范：<https://modelcontextprotocol.io/specification>——`tools/list` 的返回结构与能力协商，字段名以官方文档为准。
- ToolLLM（arXiv:2307.16789）：<https://arxiv.org/abs/2307.16789>——大规模真实 API 集合上的"先检索再选择"，是本文观点的直接来源之一。
- Gorilla（arXiv:2305.15334）：<https://arxiv.org/abs/2305.15334>——检索增强的工具调用（retriever-aware training），可以看到召回质量如何决定最终准确率。
- *Lost in the Middle*（arXiv:2307.03172）：<https://arxiv.org/abs/2307.03172>——长上下文中间段信息利用率下降的实证，对应本文的"注意力稀释"。
- Anthropic, *Writing effective tools for agents*：<https://www.anthropic.com/engineering/writing-tools-for-agents>——从工具作者视角讲描述怎么写、工具该怎么合并。
- OpenAI Function Calling 指南：<https://platform.openai.com/docs/guides/function-calling>——工具定义的结构与体积，具体字段以官方文档为准。
