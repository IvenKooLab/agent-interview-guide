# 03 调用协议与厂商差异

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 把 OpenAI 的实现迁到 Anthropic，第一天最常见的 500 不是模型报的，是你的代码报的：`input` 已经是对象，你还在 `json.loads`；回填时你把结果拼成一条 `role:"user"` 的普通消息，而协议要求它是 `tool_result` block；你盯着 `finish_reason` 判断要不要执行，而对面叫 `stop_reason`，值是 `tool_use`。
>
> 三家协议**同构不同形**：定义工具 → 输出调用意图 → 代码执行 → 结果回填，四段一样。差异只来自底座——扁平消息数组、content block、proto Struct——于是参数形态是"字符串/对象/Struct"，配对键是"id/id/name"，停止判据是 `finish_reason` / `stop_reason` / `parts`。

**读完能回答**

- 差异为什么长成这样
- 参数形态差异怎么用一层归一化吃掉
- 为什么停止判据不能只看一个字段

---

<a id="part-1"></a>

## 1. 一个真实场景

2026 年 3 月，一个客服助手要从 OpenAI 迁到 Anthropic（成本与合规），双写灰度。

迁移本身不难：`tools` 换个位置、`system` 从 messages 里拎出来、模型名换掉。灰度 5%，本地和测试环境都跑通了。

09:40 全量发布，09:42 全线告警：

```text
TypeError: the JSON object must be str, bytes or bytearray, not dict
  at normalize_tool_calls (llm/adapter.py:88)
  at handle_turn (agent/loop.py:141)
```

5 分钟内 1,300 次 500。回滚用 4 分钟，事后摊出三条根因。

第一，参数形态。OpenAI 的 `function.arguments` 是**字符串**（"JSON 里的 JSON"），代码里 `json.loads(arguments)` 跑了两年；Anthropic 的 `input` 直接就是**对象**，`json.loads` 拿到 dict 立刻抛异常。而且这个异常发生在"解析响应"这一步——在最外层，整轮对话直接失败。

第二，回填形态。原代码把结果当普通文本追加：`{"role": "user", "content": "工具返回：{...}"}`；Anthropic 要求它是一条 `user` 消息里的 `tool_result` block，且必须带回 `tool_use_id`，顺序错了或漏了直接 400。

第三，停止判据。原逻辑是 `if resp.finish_reason == "tool_calls"`，而 Anthropic 叫 `stop_reason`、值是 `tool_use`；取不到字段就走进"正常回答"分支——**模型只想调工具，UI 上却是一句空白**。

这三条都不是"模型能力"问题，全是**协议形状**问题；能躲过本地测试和 5% 灰度，是因为灰度期恰好没触发带工具调用的长尾请求——灰度只验证了"能通"，没验证"每条分支都走到"。这篇把三条拆开：差异从哪来、怎么归一、边界在哪。

<a id="part-2"></a>

## 2. 机制

### 2.1 为什么各家结构同构、字段却不同？

**因为约束是共同的，而数据结构是历史形成的：模型只能生成 token、执行必须在进程外、结果必须回到上下文；但"上下文"这个东西在每家的底座里长得不一样。**

共同约束是硬性的：模型没有执行能力，协议必须有一个"意图"载体；执行在你的进程里，必须有"回填"载体；回填要和多轮历史共存，必须能放进消息序列。

三条推出来的形状只有一种：定义 → 意图 → 回填 → 再问，谁也长不出第四种。

差异来自"消息"这个底座的数据结构。

```mermaid
flowchart LR
    B1["扁平消息数组（OpenAI）"] --> A1["参数只能编码成字符串"]
    B2["content block 数组（Anthropic）"] --> A2["参数可以是对象"]
    B3["proto / Struct（Gemini）"] --> A3["args 是 Struct，按函数名配对"]
```

看懂了它，"OpenAI 的 `arguments` 为什么是字符串"就不再是怪癖：`content` 是字符串字段，消息里没有位置放嵌套对象。

Anthropic 的 `content` 本来就是 block 数组，`tool_use` 是一个 block，`input` 自然可以是对象。

Gemini 从 protobuf 世界长出来，一切是结构化字段，配对靠函数名——proto 里当初没规划"调用 id"。

两个衍生差异也归位。**停止判据**：OpenAI 用 `finish_reason` 表达"停是因为要调工具"，因为它的消息结构里没别的地方能放这个语义；Anthropic 有 `stop_reason`，因为 block 数组需要额外信号说明"我停在这批 tool_use 上"；Gemini 没有专用值（常见仍是 `STOP`），只能看 `parts` 里有没有 `functionCall`。

**配对键**：OpenAI/Anthropic 用 id，因为历史线性、可能并行多个调用；Gemini 用 name。

所以两句话：**不要指望统一，把差异当常量**；**差异可枚举**——只有三类（参数形态、配对键、停止判据）。认识到这一点，适配层是几十行代码，不是一个框架。

### 2.2 三种参数形态带来什么代码分支？

**字符串、对象、Struct 落到代码里只该有一个入口：`load_args(x) -> dict`，其余代码永远只见 dict。**

三者差别：OpenAI 的 `arguments` 是字符串（可能是空串、合法 JSON、或截断的半截 JSON）；Anthropic 的 `input` 是对象；Gemini 的 `args` 是 Struct，空参数时字段可能整个缺省。

同一个 `load_args` 要处理 dict、str、None、以及"字符串里又是一个 JSON 字符串"四种输入，这段代码必须自己写：

```python
import json

class ArgsError(ValueError):
    """empty / bad_json / double_encoded 三类必须分开，回喂策略不同。"""

def load_args(raw):
    if raw is None:
        return {}, "empty"
    if isinstance(raw, dict):
        return raw, "ok"
    if not isinstance(raw, str):
        raise ArgsError(f"unsupported type: {type(raw)!r}")
    if not raw.strip():
        return {}, "empty"
    try:
        val = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ArgsError(f"bad_json: {e.msg}@{e.pos}") from e
    if isinstance(val, str):                  # 双序列化，再解一层
        val = json.loads(val)
    if not isinstance(val, dict):
        raise ArgsError("args_not_object")
    return val, "ok"
```

不写这层的第一个后果就是开头那个 `TypeError`，但它只是表象。真正的坑在**错误分类**：`empty` 是正常情况，`bad_json` 是模型写坏了（可回喂重写），`double_encoded` 是脏数据（重试没用）。三种都当异常抛，重试策略会把"修数据"干成"疯狂重试"。

还有一个隐蔽差异：**Struct 里没有 null**。Gemini 的 `args` 走 protobuf Struct，模型想表达"字段为空"时通常是整个字段不出现。

业务代码用 `args["x"] is None` 判断"用户没给"，在这里会 `KeyError`；统一用 `args.get("x")`。

<a id="answer-3"></a>

### 2.3 停止判据为什么不能只看文本？

**因为"模型说要调"和"真的调了"是两件事，"字段存在"和"字段可用"也是两件事；判据必须是结构化的、可解析的、通过校验的三层叠加。**

四个真实反例。一是**文本是解释不是意图**：模型输出"我将调用 `get_order` 查询"然后正常结束，没有 `tool_calls`；用户问"你们怎么调工具"时它复述这句也合理，按文本判断就会执行一次用户没要求的查询。

二是**停止原因被兼容层写错**：常见 `finish_reason: "stop"` 却带着 `tool_calls`，只判停止原因的代码会把工具调用当文本吐给用户。

三是**Gemini 没有专用停止值**，`finishReason` 常是 `STOP`，只能看 `parts` 里有没有 `functionCall`。

四是**截断伪装成调用**：`max_tokens` 打满时字段可能是半截 JSON，必须靠解析 + 校验兜住，并把 `truncated` 当独立状态——不重试。

所以判据是一段函数，不是一个 if：

```python
def decide(turn, registry):
    """返回 ok / execute / retry / stop 四态。retry 指"错误回填后继续"，不是重发请求。"""
    if turn.stop == "truncated":
        return "stop", "参数可能不完整，不执行任何工具"
    if turn.stop == "blocked":
        return "stop", "被安全策略拦截"
    if not turn.calls:
        return "ok", turn.text or "（空回答）"
    for call in turn.calls:
        if call.name not in registry:
            return "retry", f"unknown_tool: {call.name}"
        if call.args_error:
            return "retry", f"args_invalid: {call.args_error}"
    return "execute", ""
```

注意 `retry` 的语义：**不是重发请求，是把错误当结果回填后继续**。前者会重复计费、可能重复副作用，后者让模型自己改参数（见 [07](07-error-retry-idempotency.md)）。

`unknown_tool` 一定要拦——模型幻觉出不存在的工具名很常见，直接执行等于把 `getattr` 当路由。

### 2.4 并行调用的表达与关闭方式？

**"这一轮返回几个"是模型的决定，"这几个能不能真并行"是你的决定；两件事不要混。**

表达上三家一致：多个调用放进同一个数组/block 列表。所以解析端必须能处理 N=0/1/N——很多代码默认"这一轮只有一个调用"，并行一开只执行第一个，其余静默丢弃，而模型以为都执行了。

关闭方式有两个坑。OpenAI 是 `parallel_tool_calls: false`（正向开关）；Anthropic 是 `tool_choice` 里的 `disable_parallel_tool_use`（**反向**开关，字段名以官方文档为准）。

照抄过去轻则参数错误，重则被静默忽略——你以为关了，模型还是返回三个。Gemini 侧没有独立开关（以文档为准），只能在代码里串行化。

工程判断：**只读工具可以真并行，有副作用的必须串行**。哪怕模型一次返回三个写操作，也要按顺序执行并检查前一个结果——并行写打破顺序假设，而模型的排序不保证因果（它可能先"取消订单"再"退款"，也可能反过来）。

这条规则不该交给模型理解，应在执行器里按 `side_effect` 标签强制。

Gemini 还有个特有细节：按**函数名**配对、没有 id。同一轮两次调同名函数（不同参数），回填时两条 `functionResponse` 同名，无法区分。

做法是归一化时自造复合 key（`name#index`），并**限制同名并行**：超过一个同名调用就退化成串行。

<a id="part-3"></a>

## 3. 最小可复现实验

三段真实形状，逐字段标注"这一行在另一家对应什么"；字段名以官方文档为准。

```jsonc
// ① 请求（OpenAI 形状，注释标出另外两家）
{"model": "…", "messages": [{"role": "user", "content": "ord-20261109-8842 到哪了"}],
 "tools": [{"type": "function",                    // → Anthropic 无外壳；Gemini 包进 functionDeclarations
   "function": {"name": "get_order",               // → input_schema 兄弟字段 / declarations[].name
     "description": "按订单号查状态",
     "parameters": {"type": "object",              // → Anthropic: input_schema；Gemini: parameters
       "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
     "strict": true}}],                            // → 无同名开关
 "tool_choice": "auto",                            // → {"type":"auto"} / toolConfig…mode
 "parallel_tool_calls": false}                     // → disable_parallel_tool_use（反向）/ 无开关

// ② 响应
{"choices": [{"message": {"content": null,
   "tool_calls": [{"id": "call_a1",                // → tool_use.id；Gemini 无 id
     "function": {"name": "get_order",
       "arguments": "{\"order_id\":\"ord-20261109-8842\"}"}}]},
   //  ↑ arguments 是字符串                      → Anthropic: input 对象 / Gemini: args Struct
  "finish_reason": "tool_calls"}]}                 // → stop_reason:"tool_use" / finishReason 仍是 STOP

{"stop_reason": "tool_use",                        // Anthropic：明确"停是因为要调工具"
 "content": [{"type": "text", "text": "我查一下。"},   // → OpenAI: message.content
   {"type": "tool_use", "id": "toolu_01", "name": "get_order", "input": {...}}]}

{"candidates": [{"content": {"parts": [
   {"functionCall": {"name": "get_order",          // Gemini：没有调用 id
     "args": {"order_id": "ord-20261109-8842"}}}]},
   "finishReason": "STOP"}]}                       // → 不能用来判断是否要调工具

// ③ 回填
{"role": "tool", "tool_call_id": "call_a1", "content": "{\"status\":\"shipped\"}"}   // OpenAI
{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_01",          // Anthropic
  "content": "{\"status\":\"shipped\"}", "is_error": false}]}
{"role": "user", "parts": [{"functionResponse": {"name": "get_order",                   // Gemini：按 name 配对
  "response": {"status": "shipped"}}}]}          // response 是对象，不是字符串
```

让三个响应过同一套归一化代码，看它们是否收敛成同一个结构：

```python
import json
from collections import namedtuple

Call = namedtuple("Call", "id name args")     # id 是归一化后的标识，Gemini 侧自造

def _obj(x):
    return x if isinstance(x, dict) else json.loads(x or "{}")

def adapt_openai(raw):
    ch = raw["choices"][0]
    calls = [Call(c["id"], c["function"]["name"], _obj(c["function"].get("arguments")))
             for c in ch["message"].get("tool_calls") or []]
    stop = {"tool_calls": "needs_tool", "stop": "done", "length": "truncated"}.get(
        ch.get("finish_reason"), "done")
    if calls and stop == "done":           # 兼容层常把 finish_reason 写成 stop
        stop = "needs_tool"
    return calls, ch["message"].get("content") or "", stop

def adapt_anthropic(raw):
    calls, text = [], []
    for b in raw.get("content") or []:
        if b.get("type") == "tool_use":
            calls.append(Call(b["id"], b["name"], _obj(b.get("input"))))
        elif b.get("type") == "text":
            text.append(b.get("text") or "")
    stop = {"tool_use": "needs_tool", "end_turn": "done",
            "max_tokens": "truncated", "refusal": "blocked"}.get(raw.get("stop_reason"), "done")
    return calls, "".join(text), stop

def adapt_gemini(raw):
    cand = raw["candidates"][0]
    calls, text = [], []
    for i, p in enumerate(cand.get("content", {}).get("parts") or []):
        if "functionCall" in p:
            fc = p["functionCall"]
            calls.append(Call(fc.get("id") or f"{fc['name']}#{i}", fc["name"], _obj(fc.get("args"))))
        elif "text" in p:
            text.append(p["text"])
    stop = "needs_tool" if calls else {"STOP": "done", "MAX_TOKENS": "truncated",
                                       "SAFETY": "blocked"}.get(cand.get("finishReason"), "done")
    return calls, "".join(text), stop
```

预期输出：

```text
openai     stop=needs_tool  text=''          calls=[('call_a1',   'get_order', {'order_id': 'ord-20261109-8842'})]
anthropic  stop=needs_tool  text='我查一下。' calls=[('toolu_01',  'get_order', {'order_id': 'ord-20261109-8842'})]
gemini     stop=needs_tool  text=''          calls=[('get_order#0','get_order', {'order_id': 'ord-20261109-8842'})]
```

三行 `calls` 已经一模一样；差别只剩两处：`id`（Gemini 自造）和 `text`（Anthropic 会在同一轮混一段文字），这正好是回填与 UI 要处理的。

再验证"文本不能当判据"：

```text
输入：{"finish_reason":"stop","message":{"content":"我会调用 get_order 查询订单状态。"}}
旧代码（正则找"调用 xxx"）→ 执行 1 次工具（错）；adapt_openai → stop=done、calls=0
```

<a id="part-4"></a>

## 4. 生产实现

目标一句话：**业务代码里不允许出现 `tool_calls`、`tool_use`、`functionCall` 这三个词**。出现了，换模型就要改一处，而"改一处"通常会变成改七处。

第一层是中间的规范结构。它要窄，只描述"一次调用需要什么"，不试图表达厂商特性。

```python
from dataclasses import dataclass
from typing import Any

@dataclass(frozen=True)
class ToolCall:
    id: str           # 归一化标识，Gemini 侧自造
    name: str
    args: dict        # 永远是已解析的 dict
    raw: dict         # 原始片段，只用于排查

@dataclass(frozen=True)
class ToolResult:
    call_id: str
    ok: bool
    data: Any = None
    error_code: str | None = None
    message: str = ""
    retryable: bool = False

    def wire(self):   # 统一错误语义，由适配器翻译成各家结构
        return {"ok": self.ok, "data": self.data, "error_code": self.error_code,
                "message": self.message, "retryable": self.retryable}
```

不写 `raw` 会发生什么：排查"模型到底调了什么"时，归一化结构已经丢了信息（Gemini 的 part 顺序、Anthropic 文本与 tool_use 的穿插）。

不写 `retryable` 会发生什么：超时和参数错误被一视同仁地重试，而前者该退避、后者该回喂让模型改参数。

第二层是适配器，四个动作：编译请求、解析响应、编译回填、映射停止原因。

```python
class Adapter:
    allow_parallel = False      # 默认串行，只读场景再打开

class OpenAIAdapter(Adapter):
    def build_request(self, messages, tools, choice="auto"):
        return {"model": self.model, "messages": messages,
                "tools": [{"type": "function", "function": t} for t in tools],
                "tool_choice": choice, "parallel_tool_calls": self.allow_parallel}

    def build_tool_result(self, results):
        return [{"role": "tool", "tool_call_id": r.call_id,
                 "content": json.dumps(r.wire(), ensure_ascii=False)} for r in results]

class AnthropicAdapter(Adapter):
    def build_request(self, messages, tools, choice="auto"):
        return {"model": self.model, "max_tokens": self.max_tokens,
                "system": self.system,                      # system 是顶层字段，不在 messages 里
                "messages": messages,
                "tools": [{"name": t["name"], "description": t["description"],
                           "input_schema": t["parameters"]} for t in tools],
                "tool_choice": {"type": choice,
                                "disable_parallel_tool_use": not self.allow_parallel}}

    def build_tool_result(self, results):
        return [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": r.call_id, "is_error": not r.ok,
             "content": json.dumps(r.wire(), ensure_ascii=False)} for r in results]}]

class GeminiAdapter(Adapter):
    def build_tool_result(self, results):
        return [{"role": "user", "parts": [
            {"functionResponse": {"name": r.name, "response": r.wire()}}   # 对象，不是字符串
            for r in results]}]
```

不写 `wire()` 会发生什么：三家错误回填结构不同，模型对"什么算失败"的理解也不一致——`is_error: true` 的内容块模型更当回事，而 OpenAI 里同一段错误只是普通文本，模型常当成"结果不理想"继续追问。统一结构再交给适配器翻译，行为才可比。

第三层是两个必须做的防护。能力探测——兼容层"实现了形状、没实现语义"，必须用探针确认。

```python
def probe(adapter, parse):
    """探针请求：确认 required / 并行 是否真的生效（strict 看参数是否被约束）。"""
    raw = adapter.build_request([{"role": "user", "content": "ping"}], [PROBE_TOOL],
                                choice="required")
    gen = parse(adapter, call_api(adapter, raw))
    return {"forced_call": bool(gen.calls), "parallel": len(gen.calls) > 1}
```

不写探测会发生什么：`strict` 被忽略、`required` 降级成 `auto` 都不报错，线上只表现为"参数偶尔类型错""该调不调"，你会先怀疑模型。探针应该进 CI，每次升级模型或换网关都跑。

<a id="part-5"></a>

## 5. 边界与失效

适配层能吃掉形状差异，吃不掉语义差异。下面四种情况，兼容层会让你以为"都一样"。

**依赖 `strict` 保证参数类型**

**失效原因**　兼容层普遍只实现形状，`strict` 被静默忽略；支持的也只覆盖 schema 子集

**替代做法**　本地 schema 校验必做，`strict` 当优化项而非契约

---

**依赖并行开关做限流**

**失效原因**　一个正向开关、一个反向、一个没有，默认值也不同；兼容层常静默忽略

**替代做法**　在执行器里串行化，按 `side_effect` 标签强制

---

**需要精确错误语义（可重试/不可重试/需人工）**

**失效原因**　三家错误结构不同（HTTP+error.type / 内容块 `is_error` / 结构化 status），兼容层常抹平成一句 message

**替代做法**　适配器里建错误码映射表，不确定的按不可重试

---

**流式工具调用（参数增量到达）**

**失效原因**　各家增量事件形状差别很大，兼容层常只支持非流式

**替代做法**　直连 SDK，UI 只依赖归一化后的事件

---

**依赖厂商特有能力（缓存命中工具定义、细粒度工具流式、computer use 类工具）**

**失效原因**　这些能力与请求结构强绑定（缓存断点、工具类型、thinking 预算），兼容层表达不出来

**替代做法**　特性直连 SDK，适配层只管"通用工具调用"

判断标准：**兼容层适合"形状"，不适合"语义与特性"**。当你需要保证某个语义（严格模式、并行、错误分类）或用到某个特性（缓存、流式、特殊工具类型）时，这一层必须直连。

<a id="part-6"></a>

## 6. 方案对比

四种接法都能跑，选哪个取决于你要不要跨厂商。

**延迟**

**直连厂商 SDK**　最低（少一跳）

**自建 ToolSpec 适配层**　低（进程内映射）

**OpenAI 兼容网关（自建或第三方）**　中（多一次网络跳转）

**框架抽象（LangChain 等）**　中（多一层封装）

---

**成本**

**直连厂商 SDK**　最低

**自建 ToolSpec 适配层**　低

**OpenAI 兼容网关（自建或第三方）**　中：网关自身要资源，且可能重复计费统计

**框架抽象（LangChain 等）**　中：封装层常带来额外 token（提示模板、格式化）

---

**实现复杂度**

**直连厂商 SDK**　每家一套，换模型重写

**自建 ToolSpec 适配层**　中：一次投入三家复用

**OpenAI 兼容网关（自建或第三方）**　低（业务侧无感）

**框架抽象（LangChain 等）**　低起步、高维护

---

**典型失败模式**

**直连厂商 SDK**　换厂商要改业务代码

**自建 ToolSpec 适配层**　映射漏字段、`raw` 丢失难排查

**OpenAI 兼容网关（自建或第三方）**　`strict`/并行/错误语义被静默丢弃

**框架抽象（LangChain 等）**　抽象泄漏：要用特性只能绕开框架

---

**适用规模**

**直连厂商 SDK**　单厂商、深度用特性

**自建 ToolSpec 适配层**　多厂商对比、灰度切换、客户自带模型

**OpenAI 兼容网关（自建或第三方）**　存量工具链全在 OpenAI 形状上，短期接入

**框架抽象（LangChain 等）**　原型、教学、内部工具

我的默认选择是"自建 ToolSpec 适配层 + 特性走旁路"：通用工具调用走归一化，流式增量、缓存、特殊工具类型这些直连。

理由是失败模式可控——适配层的 bug 是"映射错"，能被契约测试抓住；兼容层的 bug 是"语义没实现"，只能靠线上发现。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能说出三家字段名不同（`tool_calls` / `tool_use` / `functionCall`），知道 `arguments` 是字符串要二次解析，知道回填要带 id。

**良好**：能解释差异来源（消息数组 → 参数字符串化；content block → 参数对象化；proto → 按名配对）；能说出停止判据不能只看 `finish_reason`，并行开关一个正向一个反向。

**优秀**：能把差异归成三类并给出归一化设计（`ToolCall` / `stop` 枚举 / `raw`）；能指出兼容层会丢什么（`strict`、并行开关、错误语义、流式增量）以及何时必须直连 SDK；能说出"并行是模型的决定、串行是你的决定"，并给出 Gemini 同名并行的配对方案。

三个常见错答，以及为什么错：

- **"各家只是字段名不同，改个 key 就行"**：错在忽略参数形态与配对键，`arguments` 是字符串、`input` 是对象，改了 key 照样 500。
- **"用 OpenAI 兼容层就够了"**：错在把形状兼容当语义兼容。`strict` 被忽略、`required` 降级都不报错，只表现为"模型不稳定"。
- **"停止判据看文本里有没有'调用'最稳"**：错在文本是解释不是意图，模型可以说而不做；判据必须是结构化字段 + 可解析 + 校验通过。

<a id="part-8"></a>

## 8. 延伸阅读

- [OpenAI — Function calling](https://platform.openai.com/docs/guides/function-calling) / [Anthropic — Tool use](https://docs.anthropic.com/en/docs/agents-and-tools/tool-use/overview) / [Gemini — Function calling](https://ai.google.dev/gemini-api/docs/function-calling)：字段、`tool_choice` 档位与并行开关，对照读一遍胜过读本文表格。
- [Model Context Protocol 规范](https://modelcontextprotocol.io/specification)：`tools/list` 与 `tools/call`——MCP 统一的是"工具怎么接入"，不是"模型怎么表达意图"，两层常被混为一谈。
- [vllm-project/vllm](https://github.com/vllm-project/vllm)：OpenAI 兼容 server 是"形状兼容"的典型实现，可对照看哪些语义被实现了。
