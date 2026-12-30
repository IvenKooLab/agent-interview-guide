# 03 Function Calling 的 Java 实现：注解、反射与异常回填

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> Java 侧的 Function Calling 只有三件事：把方法**反射**成 schema、把模型的调用意图**反序列化**回方法参数、把执行结果**序列化**成一条消息回填。三件事都不难，难的是每一段的失败都不会以异常形式出现。
> 最常见的一种失败是：`@Tool` 方法抛了业务异常，异常一路穿到 Controller，模型收到一段 500 错误页，于是它认定"这次调用失败了，换个参数再试"——连撞五次，用户等了 40 秒。
> 面试里能被追问到底的，不是"怎么写 `@Tool`"，而是"**异常怎么变成模型能读、且知道下一步该干什么的字符串**"。

**读完能回答**

- `@Tool` 的 name/description/参数名分别从哪来，为什么描述必须显式写
- 参数反序列化在哪些类型上必炸
- 工具循环到底由框架还是你的代码控制
>
> 本篇只讲 Java 框架层的写法。协议字段、厂商差异、并行编排等跨语言通用部分见 [05-function-calling](../05-function-calling/)。

---

<a id="part-1"></a>

## 1. 一个真实场景

2026 年 9 月，一个订单中台给客服系统接了一个查单工具：

```java
@Tool(description = "按订单号查询订单")
public OrderVO getOrder(@ToolParam(description = "订单号") String orderId) {
    return orderService.getByNo(orderId);   // 查不到时抛 OrderNotFoundException
}
```

上线第三天，一个用户报了不存在的单号。模型第一次调用，`OrderNotFoundException` 从 `getOrder` 里抛出来，穿过框架的工具执行器，穿过 `ChatClient`，落到 Spring MVC 的全局异常处理器，返回 500。模型收到的"工具结果"是一整页 HTML 错误页（网关的默认错误页），里面唯一的有效信息是 `<title>500 Internal Server Error</title>`。

模型的反应完全符合它的训练目标：它把"500"理解成"这次请求出错了，可能参数不对"，于是换了单号——先试 `T-8842`，再试 `8842`，再试 `T8842`，再试用户上一条消息里出现过的另一个单号。五次全部 500。trace 里是这样的：

```text
tool=getOrder args={"orderId":"T-8842"}  error=OrderNotFoundException 500
tool=getOrder args={"orderId":"8842"}    error=OrderNotFoundException 500
tool=getOrder args={"orderId":"T8842"}   error=OrderNotFoundException 500
tool=getOrder args={"orderId":"T-7719"}  error=OrderNotFoundException 500
tool=getOrder args={"orderId":"T-8842 "} error=OrderNotFoundException 500
```

五次里有一次的参数带了一个尾随空格——模型在"微调"参数，因为它唯一能控制的变量就是参数本身。40 秒后它放弃了，回了句"抱歉，系统繁忙，请稍后再试"。用户的单号本来就不存在，正确回答只需要一句话："没有找到这个订单，请确认单号。"

这个事故的成本不是 40 秒延迟，而是**排查方向被带偏**：值班同学先怀疑订单服务，再怀疑网关，最后才发现模型根本不知道"订单不存在"和"服务挂了"是两件事。这篇要解决的就是：怎么让工具把"我失败了、为什么失败、你下一步该干什么"这三件事，以模型能读的形式写回去。

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 `@Tool` 是怎么变成 schema 的？

**三样东西都靠反射拿：name 来自方法名或注解、description 只来自注解、参数名来自编译期保留的调试信息；缺任何一样，schema 就是残缺的。**

框架在注册工具时会做一次"方法 → `ToolDefinition`"的转换。name 优先取 `@Tool(name = "...")`，没写就用方法名；description 只取 `@Tool(description = "...")`；每个参数的描述取 `@ToolParam(description = "...")`，是否必填由 `required` 属性或类型本身（如 `Optional`）推断（细节以官方文档为准）。参数的**名字**是这里唯一的隐式依赖：Java 反射的 `Parameter.getName()` 默认返回 `arg0`、`arg1`，只有编译时加了 `-parameters` 才会保留真实名字。Spring Boot 的父 POM 默认开了这个编译参数，所以多数项目"碰巧是对的"——但自己写的 Gradle 构建、或某个模块覆盖了 `compilerArgs`，就会退化成 `arg0`，模型只能靠描述猜，参数错误率立刻上升。

description 为什么必须显式写？因为**Java 的注释不进 class 文件**。`// 按订单号查订单` 和 `/** ... */` 都只存在于源码，运行时反射看不到（`-g` 保留的也只是行号、局部变量名，不含注释内容）。所以框架没有任何办法"读取你的注释生成描述"。这一点和 Python 的 docstring（运行时可读）有本质区别，也是 Java 转过来的同学最常问的问题。

生成出来的 schema 大致长这样（结构示意，字段名以官方文档为准）：

```json
{
  "type": "object",
  "properties": {
    "orderId": { "type": "string", "description": "订单号，形如 T-8842" }
  },
  "required": ["orderId"],
  "additionalProperties": false
}
```

三个细节值得盯。第一，`type` 是从 Java 类型推出来的：`String` → `string`，`Integer`/`int` → `integer`，`boolean` → `boolean`，枚举会展开成 `enum` 列表。第二，`required` 的判定逻辑是"没有默认值、不是 `Optional`、注解没标 `required = false`"，所以把一个参数改成 `Optional<String>` 会静默地把它从必填里去掉——这是很多人无意的行为变更。第三，嵌套对象（比如参数是一个 `OrderQuery` record）会被递归展开成子 `object`，展开的深度取决于 schema 生成器的配置，太深会让描述变长、token 变贵、模型更容易填错。

所以工程上：**把工具描述当 API 文档写，而不是当注释写**。至少要写清三件事：这个工具做什么、参数长什么样（给一个例子）、什么时候**不该**用它。第三件最容易被漏掉，而它恰恰是减少无效调用的关键——比如"订单不存在时不要换单号重试，直接告知用户"。

<a id="answer-2"></a>

### 2.2 模型给出调用意图后，框架怎么路由到方法？

**按 name 查注册表，用 Jackson 把参数 JSON 反序列化成方法参数，反射 `invoke`，再把返回值序列化成一条工具消息。**

这条链上有四个环节会出问题，而且都不抛"你能看懂"的异常。

第一是**查表**。注册表的 key 是工具名，所以两个同名工具（不同类、同名方法、或者重载方法）会互相覆盖。方法重载在 Java 里很自然，在工具注册表里是灾难：`getOrder(String)` 和 `getOrder(String, boolean)` 的 name 都是 `getOrder`，最终只有一个生效，另一个静默消失。

第二是**反序列化**。模型给的是 JSON，Jackson 要把它变成 Java 参数。这里有一串必炸的类型：基本类型 `int` 收到 `null` 时要么报错要么被填 0（取决于配置，两种都危险）；枚举收到 `"已退款"` 或 `"refunded"` 而 `valueOf` 只认 `REFUNDED`；嵌套对象要求有无参构造 + setter，record 则要求参数名与 JSON 字段名完全对上；字段名大小写风格不一致（模型倾向生成 schema 里的名字，而如果你在别处配了 snake_case 策略就会错位）；`Map<String, Object>` 什么都能收，但收完之后你没有类型校验。最隐蔽的是泛型：`List<Long>` 在运行时被擦除，反序列化可能给出 `List<Integer>`，你在 `for (Long id : list)` 上直接 `ClassCastException`。

第三是**返回值序列化**。工具返回 `OrderVO` 时框架用 Jackson 写成 JSON 回填，返回对象太大（几十条明细、每条十几个字段）会把上下文撑爆，而模型只需要三五个字段。

第四是**配平**。回填必须和调用意图成对（带 id 的那条 assistant 消息 + 一条工具结果消息），这是协议层的事，框架通常替你做了；但如果你自己接管循环（见 2.4），配平就成了你的责任，漏一半在多数 API 上直接 400。

```java
@Tool(description = """
        按订单号查询订单状态与金额。
        查不到时返回 found=false，不要换单号重试，直接告知用户核对单号。
        """)
public OrderBrief getOrder(
        @ToolParam(description = "订单号，形如 T-8842，只含大写字母、数字和连字符") String orderId,
        ToolContext ctx) {          // ToolContext 由框架注入，不进 schema
    return orderService.brief(orderId);
}
```

注意 `ToolContext` 这个参数：它是框架提供的旁路通道，**不会出现在 schema 里**，模型既看不到也填不了。这一点在第 4 节的幂等键设计里会再用到。

所以工程上：**工具方法的参数类型要收敛**，只用 `String`、`Integer`、`Boolean`、枚举（带 `@JsonValue` 明确取值）、以及字段都是简单类型的 record。参数一复杂，错误率就上去，而错误率上去之后模型会用"换参数再试"来补偿，形成 2.1 节那种连撞。

<a id="answer-3"></a>

### 2.3 异常怎么变成模型能读的工具结果？

**因为模型唯一的信息来源是回填的那段字符串：它读不到异常类型、读不到栈、也读不到你的日志。你回填什么，它就以为发生了什么。**

裸抛的问题有三层。表层是"模型收到 500 页"——技术栈的错误页对模型是噪声，它唯一能提取的信号是"失败"，于是它去改它唯一能改的东西：参数。中层是"错误语义丢失"——`OrderNotFoundException` 意味着"这个单号不存在，重试无用"，而 500 意味着"服务端出问题了，也许重试有用"，这两件事在模型眼里被压成了同一个信号。深层是"责任错位"——工具抛异常本该由代码处理边界，结果边界被推给了模型，而模型没有能力处理（它不知道订单表里有什么）。

正确的形状是一个**结构化的错误对象**，至少带四个字段：是否成功、错误码、人类可读的原因、以及**可行动提示**（下一步该做什么）。再加一个 `retryable` 让模型知道"要不要换个参数重试"。

```java
public record ToolError(String error_code, String message, boolean retryable, String hint) {}

@Tool(description = "按订单号查询订单状态与金额。查不到返回 found=false。")
public Object getOrder(@ToolParam(description = "订单号，形如 T-8842") String orderId) {
    try {
        return orderService.brief(orderId);
    } catch (OrderNotFoundException e) {
        return new ToolError("ORDER_NOT_FOUND",
                "没有找到订单 " + orderId,
                false,
                "不要换单号重试。请让用户确认单号，或调用 searchOrders 按手机号后四位搜索。");
    } catch (DownstreamTimeoutException e) {
        return new ToolError("DOWNSTREAM_TIMEOUT",
                "订单服务超时",
                true,
                "可以在 2 秒后重试一次；仍失败就告知用户稍后再试。");
    }
}
```

这里有个设计取舍要讲清楚：**返回错误对象**意味着工具"永远成功返回"，异常不再往上抛。好处是错误信息一定能回填给模型、且不会污染 HTTP 状态码；坏处是代码侧失去了异常信号，监控看不到错误率。所以生产上要两个都做：工具内部**捕获并回填**，同时在 catch 里打一条结构化日志 / 计数器——**回填是给模型的，指标是给人的**，两者不能互相替代。

另一个方向是交给框架：Spring AI 有专门的工具异常处理器（`ToolExecutionExceptionProcessor` 一类，名字以官方文档为准），可配置成"把异常消息回填"或"直接抛出"。它能少写重复的 try/catch，但只给异常消息，给不出"下一步该干什么"。所以：**框架处理器兜底，业务语义自己回填**。

还有一个反模式值得点名：捕获后返回 `null` 或 `{}`。模型看到空对象，会认为"查到了但没数据"，然后开始编——"您的订单目前处于待发货状态"。这比 500 更危险，因为用户会信。

所以工程上：**每个工具的失败路径都要有一种"可行动"的表达**。判断标准很简单：把回填的字符串给一个新人看，他能不能据此做出正确决策；模型的能力上限大致等于这个新人的水平。

<a id="answer-4"></a>

### 2.4 工具循环到底由谁控制？

**默认由框架控制：你调一次 `ChatClient`，框架内部可能调了五次模型。这个事实决定了 Advisor 能插在哪、日志会漏掉什么。**

Spring AI 的做法是：`ChatModel` 层内置工具执行循环——模型返回带工具调用的响应时，框架执行工具、把结果拼回消息、再调模型，直到模型给出不带工具调用的响应或达到上限。对 `ChatClient` 的调用方来说这是一次调用，但链路上模型被调了 N 次，带来三个后果。第一，**Advisor 只执行一次**（包住整个循环），所以你在 Advisor 里看不到中间轮次的请求与响应。第二，**`usage` 是累计的**，五次模型调用的 token 都算在这次调用里，成本核算要按累计值做。第三，**任何"每轮都要做的事"（预算递减、逐轮审计、逐轮人工确认）都不能靠 Advisor 实现**，只能自己接管循环。

接管的方式是关掉框架的内部执行（`ToolCallingChatOptions` 上的开关，名字以官方文档为准），然后自己写循环：调模型 → 若响应里带工具调用 → 自己执行 → 自己拼消息 → 再调。Spring AI 提供了 `ToolCallingManager` 之类的组件来分担"执行 + 回填"这部分（以官方文档为准），你可以只接管调度。LangChain4j 的对应能力在 `AiServices` 代理里，也有轮次上限配置（以官方文档为准），同样是"框架跑循环、你只能配上限"。

```java
// 伪码：自己控循环时你能插入的东西
while (round++ < maxRounds) {
    ChatResponse resp = chatModel.call(prompt);
    if (!resp.hasToolCalls()) return resp;
    if (spentTokens + estimate(resp) > budget) return bail("预算不足");
    for (ToolCall call : resp.getToolCalls()) {
        audit.record(round, call);              // 逐轮审计：Advisor 做不到
        ToolResponseMessage r = toolCallingManager.executeToolCall(call);
        prompt = append(prompt, call, r);       // 配对：意图 + 结果必须成对
    }
}
```

所以工程上：**先决定"循环归谁"，再决定"逻辑写哪"**。归框架，就用 Advisor 做横切、用工具的返回值做语义；归自己，就要自己保证配对、上限、预算、幂等这四件事——换来的是逐轮可控。

<a id="part-3"></a>

## 3. 最小可复现实验

实验不接真实模型：直接调工具回调，观察工具这一侧发生了什么、模型那侧会收到什么字符串。mock 的是模型层；工具注册、反射调用、反序列化、返回值序列化都是框架真实行为。

```java
public class ToolErrorExperiment {

    static class OrderTools {
        // 版本 A：裸抛
        @Tool(description = "按订单号查询订单")
        public String getOrderRaw(@ToolParam(description = "订单号") String orderId) {
            throw new OrderNotFoundException("order not found: " + orderId);
        }

        // 版本 B：捕获并回填可行动信息
        @Tool(description = "按订单号查询订单。查不到返回 error_code=ORDER_NOT_FOUND。")
        public Object getOrderSafe(@ToolParam(description = "订单号") String orderId) {
            try {
                throw new OrderNotFoundException("order not found: " + orderId);
            } catch (OrderNotFoundException e) {
                return new ToolError("ORDER_NOT_FOUND", "没有找到订单 " + orderId,
                        false, "不要换单号重试，请让用户确认单号");
            }
        }
    }

    public static void main(String[] args) {
        var tools = ToolCallbacks.from(new OrderTools());
        for (ToolCallback cb : tools) {
            System.out.println("== " + cb.getToolDefinition().name()
                    + " schema=" + cb.getToolDefinition().inputSchema());
            try {
                String out = cb.call("{\"orderId\":\"T-8842\"}");
                System.out.println("   model sees: " + out);
            } catch (Exception e) {
                System.out.println("   model sees: <500 error page> (" + e.getClass().getSimpleName() + ")");
            }
        }
    }
}
```

**预期输出（示意）：**

```text
== getOrderRaw schema={"type":"object","properties":{"orderId":{...}},"required":["orderId"]}
   model sees: <500 error page> (ToolExecutionException)

== getOrderSafe schema={"type":"object","properties":{"orderId":{...}},"required":["orderId"]}
   model sees: {"error_code":"ORDER_NOT_FOUND","message":"没有找到订单 T-8842",
                "retryable":false,"hint":"不要换单号重试，请让用户确认单号"}
```

从输出能读出三件事。第一，两个工具的 schema **完全一样**——模型看到的"能力"没变，变的是失败时它拿到的信息。这说明修这个问题不需要改描述，只需要改返回。第二，裸抛时模型拿到的是一个异常类名加一段错误页，它能提取的信号只有"失败"；而失败之后它唯一能操作的变量是参数，于是就出现了第 1 节的换单号连撞。第三，版本 B 回填里同时有 `retryable=false` 和 `hint`，这两项一起才构成"可行动"——只给错误码，模型仍可能试一次；只给 hint 不给码，模型没法在多次失败之间做区分。

<a id="part-4"></a>

## 4. 生产实现

工具类的生产要求可以归成"四件套 + 一个铁律"：白名单注册、参数校验、超时、审计日志，以及**幂等键从上下文取、不从模型参数取**。

**第一件：白名单注册。** 不要扫包注册，不要在 `ChatClient` 上 `tools(new Object())` 一把梭。用一个显式的注册表，把"这个场景允许哪些工具"写成配置，注册时按名字解析。

```java
@Component
class TicketToolRegistry {
    private final Map<String, ToolCallback> byName;   // 启动时构建，name 冲突直接启动失败

    TicketToolRegistry(TicketTools tools, OrderTools orders,
                       @Value("${app.tools.enabled}") List<String> enabled) {
        Map<String, ToolCallback> map = new HashMap<>();
        Stream.concat(ToolCallbacks.from(tools).stream(), ToolCallbacks.from(orders).stream())
              .forEach(cb -> {
                  String n = cb.getToolDefinition().name();
                  if (map.put(n, cb) != null) throw new IllegalStateException("duplicate tool: " + n);
              });
        this.byName = map;
        Set<String> missing = new HashSet<>(enabled);
        missing.removeAll(map.keySet());
        if (!missing.isEmpty()) throw new IllegalStateException("unknown tools: " + missing);
    }
}
```

不写这段会发生什么：任何加了 `@Tool` 的 bean 都会自动变成模型可调用的能力，包括你半年前写的、本该只给内部运维用的"重置密码"。

**第二件：参数校验。** JSON Schema 只保证形状（类型、必填），不保证业务合法。`@Valid` 在反射调用里不会自动生效（没有经过 Spring MVC 的参数解析链），所以要显式调 `Validator`，再叠加业务校验（这个单号属于这个租户吗、这个状态允许退款吗）。

```java
private void validate(OrderQuery q, ToolContext ctx) {
    Set<ConstraintViolation<OrderQuery>> v = validator.validate(q);
    if (!v.isEmpty()) throw new ToolArgumentException(v.iterator().next().getMessage());
    if (!q.tenantId().equals(ctx.getContext().get("tenant_id"))) {   // 归属校验用上下文
        throw new ToolDeniedException("order not in tenant");
    }
}
```

不写这段会发生什么：模型传 `orderId="../../etc/passwd"` 或超长字符串直接进下游 SQL/HTTP 客户端；更常见的是把别的租户的单号传进来（模型从历史里抄的），于是出现越权读。

**第三件：超时。** `@Tool` 注解上没有 timeout 属性（属性清单以官方文档为准），超时必须写在工具实现里，或者包一层装饰器。而且超时要配"取消"，否则线程还在跑、副作用还会落地。

```java
public Object getOrder(String orderId) {
    Future<OrderBrief> f = executor.submit(() -> orderService.brief(orderId));
    try {
        return f.get(1500, TimeUnit.MILLISECONDS);
    } catch (TimeoutException e) {
        f.cancel(true);
        return new ToolError("TIMEOUT", "查询超时", true, "2 秒后最多重试一次");
    } catch (Exception e) {
        return new ToolError("ERROR", "查询失败", false, "告知用户稍后再试");
    }
}
```

不写这段会发生什么：下游抖动时工具线程被挂住，模型的工具循环一直在等，用户的请求在网关侧超时，但服务端线程还在跑——一次故障变成两次（用户体验 + 线程池耗尽）。

**第四件：审计。** 用装饰器包 `ToolCallback`，记录工具名、参数的**哈希**（不是原文，避免 PII 进日志）、耗时、结果状态、轮次。不要记录完整返回体，日志体积会失控。

```java
class AuditedToolCallback implements ToolCallback {
    public String call(String input) {
        String fingerprint = sha256(input);
        long t0 = System.nanoTime();
        try {
            String out = delegate.call(input);
            audit.ok(name, fingerprint, ms(t0));
            return out;
        } catch (RuntimeException e) {
            audit.fail(name, fingerprint, ms(t0), e.getClass().getSimpleName());
            throw e;
        }
    }
}
```

不写这段会发生什么：出事后只看到"模型答错了"，看不到调了什么、传了什么，复盘只能靠猜。

**铁律：幂等键从上下文取，不从模型参数取。** 模型能生成 `idempotency_key` 这个字段，但它生成的值是随机的——同一个用户重试两次，键变了，幂等就失效了。正确做法是让网关层生成键（会话 id + 本轮请求 id），通过 `ToolContext` 传进来；工具方法从 `ctx` 里取，并且这个参数不进 schema。

```java
@Tool(description = "给订单发起退款。幂等：同一请求重复调用不会重复退款。")
public RefundResult refund(@ToolParam(description = "订单号") String orderId,
                           @ToolParam(description = "退款金额，单位分") long amountFen,
                           ToolContext ctx) {
    String key = (String) ctx.getContext().get("idempotency_key");   // 来自网关注入
    return refundService.refund(orderId, amountFen, key);            // 唯一索引兜底
}
```

不写这段会发生什么：模型在超时后重试、或者用户连点两次，产生两笔退款。这类事故在财务对账时才发现，而那时已经过去一周。

<a id="part-5"></a>

## 5. 边界与失效

**工具参数是泛型集合（`List<Long>`、`Map<String, Foo>`）**

**失效原因**　运行时类型擦除，反序列化可能给出 `List<Integer>` 或 `List<Map>`，`forEach` 时 `ClassCastException`

**替代做法**　参数收敛到具体类型；必须传集合时用 `List<String>` 并在方法内自行解析

---

**参数是深嵌套对象或多态类型**

**失效原因**　schema 生成器展开深度有限，`oneOf`/多态支持度差，模型更容易填错

**替代做法**　拆成多个扁平的简单参数，或用"扁平 DTO + 显式字段"代替继承

---

**需要控制单次工具执行时长**

**失效原因**　`@Tool` 没有 timeout 属性，注解管不到执行

**替代做法**　超时写在方法内（`Future.get(timeout)` + 取消）或装饰器里

---

**两个同名/重载工具方法**

**失效原因**　注册表按 name 索引，后者覆盖前者且不报错

**替代做法**　显式 `@Tool(name=...)` 唯一命名，启动时查重

<a id="part-6"></a>

## 6. 方案对比

**实现复杂度**

**`@Tool` 注解**　最低（注解即注册）

**手写 `ToolCallback`**　中（自己管 schema 与执行）

**MCP server**　高（独立进程 + 协议）

**代码内 if/else 路由**　最低，但每加一个工具改一处

---

**延迟**

**`@Tool` 注解**　最低

**手写 `ToolCallback`**　最低

**MCP server**　最高（多一跳进程/网络）

**代码内 if/else 路由**　最低

---

**参数校验**

**`@Tool` 注解**　需自己补

**手写 `ToolCallback`**　可内建

**MCP server**　可在 server 侧内建

**代码内 if/else 路由**　天然强类型

---

**成本（人力 + token）**

**`@Tool` 注解**　人力最低；工具描述占 token

**手写 `ToolCallback`**　人力中；schema 手写可压缩

**MCP server**　人力最高；工具可复用

**代码内 if/else 路由**　人力低；无描述开销

---

**典型失败模式**

**`@Tool` 注解**　描述缺失、泛型/嵌套参数崩

**手写 `ToolCallback`**　容易漏配平、漏审计

**MCP server**　网络与生命周期管理复杂

**代码内 if/else 路由**　模型无法自主选择工具

---

**适用规模**

**`@Tool` 注解**　单服务、工具数 < 20

**手写 `ToolCallback`**　工具少但要求强约束

**MCP server**　多团队共享工具、工具数多

**代码内 if/else 路由**　固定流程、无需模型决策

判断点是"工具由谁维护"。工具在本服务里、同一团队写，注解最省；要跨团队共享、给非 Java 的 agent 用，MCP 那层成本才值；调用顺序完全确定、模型只需填参数，if/else 反而最稳——那时你要的不是 Function Calling，是参数抽取。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能写出 `@Tool` + `@ToolParam` 的最小示例，说清"模型只决定调什么，执行在自己的代码里"，知道异常别冒到 HTTP 层。

**良好**：能说清 schema 的三样来源（方法名/注解描述/参数名与 `-parameters`），能说出描述必须显式写的原因（注释不进 class 文件），能说出反序列化的两三个坑，能给出结构化错误对象的四个字段。

**优秀**：能指出"裸抛的代价是模型把 500 读成可重试，于是换参数连撞"，并给出带 `retryable` 与 `hint` 的回填；能说清工具循环默认由框架控制，因此 Advisor 只跑一次、`usage` 累计、逐轮逻辑必须自己接管；能说出幂等键从 `ToolContext` 注入而非模型填；能指出超时不在注解上、且超时必须配取消。

**三个常见错答：**

1. "异常直接抛出去，框架会处理。" —— 框架最多把异常消息回填成一句 `"OrderNotFoundException: ..."`，既没有 `retryable` 也没有下一步提示。模型读到的仍然只是"失败了"，而它对失败的默认反应是改参数重试。
2. "参数加 `@Valid` 就会校验。" —— 反射调用不经过 Spring MVC 的参数解析链，`@Valid` 不会自动触发。必须显式调 `Validator`，而且 JSON Schema 只保证形状，业务合法性（归属、状态机）永远要自己校验。
3. "幂等键让模型传就行，schema 里加个字段。" —— 模型生成的键每次都不一样，等于没有幂等；键必须来自服务端上下文（会话 id + 请求 id）。

<a id="part-8"></a>

## 8. 延伸阅读

- [Spring AI Reference：Tool Calling](https://docs.spring.io/spring-ai/reference/api/tools.html)——`@Tool`/`@ToolParam` 的属性清单、`ToolCallback` 的注册方式、`ToolContext` 的注入规则，以此处为准
- [Spring AI Reference：ChatClient](https://docs.spring.io/spring-ai/reference/api/chatclient.html)——`.tools(...)` 在链上的位置，以及它与 Advisor 的先后关系
- `spring-projects/spring-ai` 仓库：`spring-ai-model/src/main/java/org/springframework/ai/tool/`（`@Tool` 注解、方法反射转 `ToolDefinition`、`MethodToolCallback` 的调用路径）；执行与回填在相邻的 model/tool 包，路径以仓库当前结构为准
- [LangChain4j：Tools](https://docs.langchain4j.dev/tutorials/tools)——`@Tool`/`@P` 的写法与 `ToolSpecifications` 的生成逻辑，可对照 Java 两种注解风格
