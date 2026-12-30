# 02 Spring AI 核心模块：ChatClient、Advisor 与记忆

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> `ChatClient` 上挂 6 个 Advisor，系统的行为就不再由某一行代码决定，而由**这 6 个 Advisor 的 order 排列**决定。请求方向按 order 升序进入，响应方向按相反顺序退出，于是"谁先看到请求、谁先看到响应"是两件不同的事。
> 记忆被截断、日志顺序错乱、RAG 检索到错误的指代，这三个线上问题通常不是模型的问题，而是 Advisor 的相对位置问题。
> 这一篇要建立的判断是：**Advisor 链是一组嵌套的环绕通知，order 决定嵌套深度，深度决定它能看到什么、能改什么。**

**读完能回答**

- 一次 `ChatClient` 调用的完整链路有哪几段，`context` 为什么不进 prompt
- order 的升序在请求与响应两个方向上分别意味着什么
- 记忆窗口按条数和按 token 计，各自会在什么场景下崩

---

<a id="part-1"></a>

## 1. 一个真实场景

2026 年 6 月，一个客服工单助手（Spring Boot 3.3 + Spring AI，单实例 8 核，日均 3.2 万次对话）在灰度第二天出了三个"玄学"问题。这个 `ChatClient` 上挂了 6 个 Advisor：审计日志、计时、输入护栏、会话记忆、RAG 检索、输出护栏。

第一个现象是记忆"丢"。用户第一轮说"帮我查一下 T-8842 这单，客户说要退"，第二轮只问"那能退吗"，模型反问"您指的是哪个订单"。可 `MessageWindowChatMemory` 明明设了 `maxMessages(20)`，两轮对话怎么可能超过 20 条。翻日志才发现，第一轮里模型调了 3 次工具（查单、查退款政策、写备注），每次工具调用在历史里都要占两条消息（一条带调用意图的 assistant、一条工具结果），一次工具循环就把窗口吃掉 6–8 条，20 条的窗口实际只装得下两轮半。

第二个现象是日志顺序"乱"。审计 Advisor 的 order 是 10，计时 Advisor 的 order 是 20，可 trace 里打印出来的是先"response 3200ms"、后"request prompt=..."。值班同学以为是异步日志串了线程，排查了两小时才发现：在这套链里，**order 小的在外层，请求先经过它，响应最后才回到它**——两条日志写在同一个 Advisor 的不同阶段时没有这个问题，但这两个 Advisor 一个是"进门打一条"，一个是"出门打一条"，时间线自然对不上。

第三个现象最隐蔽：RAG 检索召回率低。用户说"那能退吗"，检索 query 只有这五个字，向量库里当然找不到退款政策。原因是 RAG Advisor 的 order 比记忆 Advisor 小，它先跑，此时历史还没注入，模型看到的检索片段与"指代"无关。

三个现象一个根因：**没人画出过这 6 个 Advisor 的嵌套顺序**。这篇就是把这张图补上，并给出可验证的实验。

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 ChatClient 的一次调用到底经过了什么？

**五段：组装请求 → Advisor 前置 → 模型调用 → Advisor 后置 → 输出解析；中间那三段构成一个可嵌套的栈，前后两段由你写的业务代码控制。**

`ChatClient.prompt()` 不是一次网络请求，它开始构造一个 `ChatClientRequest`：消息列表（system / user / 历史）、`ChatOptions`（模型名、temperature、maxTokens 等）、以及一个 `context` map。这个 map 是最容易被忽略的设计——**它不参与 prompt 渲染，只在 Advisor 之间传递**。计时 Advisor 把开始时间放进去，审计 Advisor 从里面取 traceId，token 预算 Advisor 把剩余额度写进去给后面的 RAG 用。如果没有它，这些横切信息只能塞进 prompt，模型会看见"traceId=abc123"这种噪声，而且会被注入攻击利用。

构造完成之后进入 Advisor 链。每个 Advisor 拿到同一个 `ChatClientRequest`，可以选择修改它（追加消息、替换 options、裁剪历史）后调用 `chain.nextCall(request)`，也可以直接返回一个响应把后面的整条链短路掉。链的最后一段才是真正的 `ChatModel.call(Prompt)`，返回 `ChatResponse`（含 `Generation`、`finishReason`、`usage`）。响应再沿链往回走，每个 Advisor 都有机会读它、改它、或者替换它。

最后一环是输出解析，由终结方法决定形状：`.content()` 取纯文本，`.entity(Class)` 让框架按目标类型的 schema 反序列化，`.chatResponse()` 拿原始响应（想看 `finishReason` 或 token 用量时必须用这个），`.chatClientResponse()` 连 `context` 一起拿。这四种形状不是四个不同的调用，是同一个响应对象的四种视图——**Advisor 改的是响应对象本身，所以你在 `.content()` 里看到的内容已经是护栏改过的版本**。

```java
ChatClientResponse resp = chatClient.prompt()
    .system(systemPrompt)
    .user(question)
    .advisors(a -> a.param("trace_id", traceId)
                    .param(ChatMemory.CONVERSATION_ID, conversationId))  // 键名以官方文档为准
    .call()
    .chatClientResponse();          // 要 finishReason / usage / context 时必须用这个

String text = resp.chatResponse().getResult().getOutput().getText();
```

所以工程上：**把 `context` 当成请求作用域的"旁路通道"来用**，凡是"Advisor 之间要共享、但模型不该看见"的东西都走它；凡是模型该看见的，才进 messages。

<a id="answer-2"></a>

### 2.2 为什么 order 在请求和响应两个方向上含义相反？

**因为链是嵌套的，不是排队。order 小的在最外层：它最先看到请求，最后看到响应。**

用一张图把嵌套关系画出来，比记"升序还是降序"可靠：

```mermaid
flowchart TD
    A["审计 Advisor order=10（最外层）"] --> B["计时 Advisor order=20"]
    B --> C["输入护栏 order=200"]
    C --> D["记忆 Advisor order=300"]
    D --> E["RAG Advisor order=400"]
    E --> F["输出护栏 order=500（最内层）"]
    F --> G["ChatModel.call()"]
    G --> H["输出护栏 后置：检查最终答案"]
    H --> I["RAG 后置：补引用标注"]
    I --> J["记忆 后置：本轮问答写回"]
    J --> K["输入护栏 后置"]
    K --> L["计时 后置：total=3200ms"]
    L --> M["审计 后置：落盘"]
```

这张图画的是修好后的顺序，能直接解释三个高频困惑。第一，"response 日志打在 request 日志前面"不是并发问题，而是打这两条日志的两个 Advisor 分处不同深度：内层（order 大）的响应先返回。第二，`order=500` 的输出护栏看到的是**最终答案**，而 `order=200` 的输入护栏看到的是**还没注入历史和检索片段的原始请求**——同样是"护栏"，一个守入口一个守出口，深度必须不同。第三，计时 Advisor 在 `order=20`，它包住了记忆、RAG、护栏和模型，所以它报的 3200ms 是"这一整条链路"，而不是"模型耗时"；想看模型耗时，得把计时器放到最内层或者读 `usage`/观测数据。

短路是这套机制的另一半。任何一层不调用 `chain.nextCall(request)` 而直接返回响应，后面的所有层（包括模型）都不会执行，但**已经进入的外层 Advisor 的后置代码仍会执行**（它们拿到的是你伪造的那个响应）。这带来一个很实用的模式：输入护栏发现违规时，不抛异常，而是返回一条"抱歉，这个请求我不能处理"的 `ChatClientResponse`，外层计时和审计照常记录，用户看到的是正常文本而不是 500。反过来，如果护栏抛异常，外层 Advisor 的后置代码就走 `catch` 分支，容易漏记审计。

order 的取值还有两个工程细节。一是同 order 的 Advisor 之间顺序不确定（排序稳定性依赖实现），**不要让两个 Advisor 用同一个 order**；二是 `getOrder()` 可以直接实现 `Ordered` 接口或标 `@Order`，但注册顺序与 order 值冲突时以 order 为准——这也是为什么"注册时写在前面"不等于"先执行"。接口形态在 1.0 前后变过（早期是 `BaseAdvisor` 的 `before`/`after` 回调，1.0 是 `CallAdvisor`/`StreamAdvisor` 的环绕方法），迁移时以官方文档为准。

所以工程上：**order 不是"优先级"，是"嵌套深度"**。想让它包住更多东西（计时、审计、总开关）就往外挪（更小），想让它看到最终产物（prompt 快照、输出护栏）就往里挪（更大）。

<a id="answer-3"></a>

### 2.3 记忆窗口按条数还是按 token 计？会话怎么隔离？

**按条数计的窗口会被工具循环吃穿，按 token 计的窗口要自己提供估算器；会话隔离只靠一个 id，而 id 的默认值会让所有会话共享同一个桶。**

`ChatMemory` 的接口很小：`add(conversationId, messages)`、`get(conversationId)`、`clear(conversationId)`。真正决定行为的是三个实现细节。第一是**窗口单位**：`MessageWindowChatMemory` 数条数（常见默认 20 条，以官方文档为准），`TokenWindowChatMemory` 数 token 并需要你提供一个 `TokenCountEstimator`。条数窗口的问题在上一节已经演过：一次工具循环写 6–8 条，20 条只够两轮半；token 窗口更贴近真实约束，但估算器与厂商 tokenizer 之间通常有几个百分点的偏差（经验值 5%–10%），所以预算要留余量。第二是**保留策略**：窗口满时通常从最老的消息开始淘汰，但 system 消息一般被保留；如果你的关键上下文是"用户第一句话里给的订单号"，它恰恰是最老的，会被优先淘汰——这类信息应该抽成结构化槽位单独存，不要指望记忆窗口。第三是**存储介质**：`ChatMemory` 本身是策略，持久化交给 `ChatMemoryRepository`（内存、JDBC、Cassandra、Neo4j 等实现，可用性以官方文档为准），内存实现重启即失、多实例之间不共享。

会话隔离靠 `conversationId`。它不是一个"业务概念"，而是一个**分桶键**：同一个 id 的请求共享一份历史，不同 id 互不可见。这里有两个必须写进代码规范的约定。一是**每个会话必须有稳定且唯一的 id**（工单号、会话 id、用户 id + 渠道），不能用"当前用户 id"这种会跨会话复用的值；二是**没有传 id 时框架会用默认键**，结果就是所有匿名请求共享同一个桶——这在压测时表现为"回答越来越长、越来越跑题"，在线上表现为串号。第三个约定更隐蔽：同一个 conversationId 的并发请求会同时读改写同一份历史，必须按 id 串行化（本地锁只对单实例有效，多实例要靠存储层的条件写或分布式锁）。

```java
@Bean
ChatMemory chatMemory(ChatMemoryRepository repository) {
    return MessageWindowChatMemory.builder()
        .maxMessages(20)
        .chatMemoryRepository(repository)     // 生产用 JDBC/Redis 实现，别用默认内存
        .build();
}

// 调用侧：id 来自业务，不来自模型
.advisors(a -> a.param(ChatMemory.CONVERSATION_ID, "ticket:" + ticketId))
```

所以工程上：**记忆不是"存对话"，是"按预算裁剪上下文"**。先定预算（token），再定策略（保留 system、保留最近 N 轮、关键事实抽槽位），最后定存储（多实例必须外部化）。

<a id="answer-4"></a>

### 2.4 多模型路由与降级怎么接？

**在 `ChatModel` 这一层做选择，在 `ChatClient` 这一层做策略；降级不是换一个 URL，是换一套能力集。**

Spring AI 的 `ChatModel` 是 portable API：`call(Prompt)` 返回 `ChatResponse`，所有供应商实现同一个接口。于是"多模型"天然有两种接法。第一种是**多个 bean + 条件装配**：按 `app.llm.scene` 或 `spring.ai.model.chat` 这类属性决定容器里装配哪个实现（属性名以官方文档为准），适合"一个场景一个模型"的简单划分。第二种是**一个路由实现**：自己实现 `ChatModel`，内部持有一个 `Map<String, ChatModel>`，按请求里的模型名或租户分流——好处是路由逻辑可测试、可埋点、可按比例灰度。

降级的坑几乎都来自"能力集不同"。主模型支持工具调用、上下文 128k、结构化输出稳；备用模型可能不支持工具、上下文只有 32k、对 JSON Schema 的支持更弱。直接切过去的结果是：工具调用静默失效（模型开始编答案）、历史被截断（长对话直接报超长）、结构化输出解析失败（`entity()` 抛异常）。所以降级要跟着三件事一起降：**工具白名单收窄（不支持就置空，退化成纯问答）、历史裁剪策略变激进、输出解析放宽（失败时退回纯文本而不是抛错）**。

```java
@Component
class RoutingChatModel implements ChatModel {
    private final Map<String, ChatModel> models;      // key: 模型别名
    private final MeterRegistry meters;

    @Override
    public ChatResponse call(Prompt prompt) {
        String alias = aliasOf(prompt);               // 从 options 或 context 取
        try {
            return models.get(alias).call(prompt);
        } catch (RetryableException | TimeoutException e) {
            meters.counter("llm.fallback", "from", alias).increment();
            return models.get("fallback").call(degrade(prompt));   // degrade：裁历史、去工具
        }
    }
}
```

所以工程上：**把"模型"当成一组能力（工具、上下文长度、结构化输出、多模态）的集合，而不是一个名字**。路由和降级都以能力集为单位做兼容性检查，才能避免"切过去能用但答错"这种最贵的失败。

<a id="part-3"></a>

## 3. 最小可复现实验

实验只测一件事：Advisor 的执行顺序。为了避免依赖真实 API，用一个假的 `ChatModel` 顶掉模型层——`call()` 里打一行日志并返回固定响应。也就是说，我们 mock 的是"模型调用"这一层，Advisor 链、请求组装、响应回传都是框架真实行为。

```java
public class AdvisorOrderExperiment {

    // ① 假模型：只实现 call，够本实验用
    static class FakeChatModel implements ChatModel {
        @Override
        public ChatResponse call(Prompt prompt) {
            System.out.println("    [model] called, messages=" + prompt.getInstructions().size());
            return new ChatResponse(List.of(new Generation(new AssistantMessage("ok"))));
        }
        @Override
        public ChatOptions getDefaultOptions() { return ChatOptions.builder().build(); }
    }

    // ② 可打印的 Advisor：进入打一行，退出打一行
    record TraceAdvisor(String name, int order) implements CallAdvisor {
        @Override
        public ChatClientResponse adviseCall(ChatClientRequest req, ChatAdvisorChain chain) {
            System.out.println("→ " + name + " (order=" + order + ")");
            ChatClientResponse resp = chain.nextCall(req);
            System.out.println("← " + name + " (order=" + order + ")");
            return resp;
        }
        @Override public String getName() { return name; }
        @Override public int getOrder() { return order; }
    }

    public static void main(String[] args) {
        ChatClient client = ChatClient.builder(new FakeChatModel())
            .defaultAdvisors(
                new TraceAdvisor("C", 30),      // 故意打乱注册顺序
                new TraceAdvisor("A", 10),
                new TraceAdvisor("B", 20))
            .build();

        client.prompt().user("查一下 T-8842").call().content();
    }
}
```

**预期输出：**

```text
→ A (order=10)
→ B (order=20)
→ C (order=30)
    [model] called, messages=1
← C (order=30)
← B (order=20)
← A (order=10)
```

从这 7 行能读出三件事。第一，**注册顺序无关，order 决定一切**：注册时写的是 C、A、B，执行是 A、B、C——面试里"我把日志 Advisor 写在第一个"这种答法直接错。第二，**请求正序、响应倒序**，`←` 的顺序就是 `→` 的镜像，这就是嵌套的指纹。第三，中间那行 `[model]` 只出现一次，夹在最内层，说明模型调用在链的最深处。

把 `C` 改成短路版本（不调 `chain.nextCall`，直接返回一个伪造响应），输出会变成：

```text
→ A (order=10)
→ B (order=20)
→ C (order=30)
← C (order=30)      ← 伪造的响应
← B (order=20)
← A (order=10)
```

模型那一行不见了，但 A、B 的退出日志仍在。这正是"护栏短路 + 外层计时/审计正常工作"的机制来源：**短路只切断内层，不外层**。反过来说，如果 A（最外层）抛异常，B、C 的进入日志都不会出现，你已经写进 `context` 的东西也传不下去——所以外层的代码要最保守，它一出错就是整条链路不可用。

最后把窗口策略也验一遍：`maxMessages` 设成 4，先写 3 条历史，再跑一次带两次工具调用的请求，然后在下一轮 `get()` 里数消息条数——你会看到最早那条含订单号的 user 消息已经不在，而 system 消息还在。这就是"记忆被截断"的最小复现，不需要任何真实 API。

<a id="part-4"></a>

## 4. 生产实现

生产的核心是**给每条 Advisor 一个位置，并说明为什么是那个位置**。下面这张表是本文最该背下来的一张，也是我建议直接抄进团队规范的一张。

**计量 / 计时 / 审计**

**建议 order**　0–100（最外层）

**为什么在这里**　包住一切，含所有 Advisor 自身耗时

**放错位置会怎样**　放内层：分不清慢在检索、护栏还是模型

---

**输入护栏**

**建议 order**　200

**为什么在这里**　在记忆与检索注入前先挡明显违规

**放错位置会怎样**　放最内层：违规内容已经进检索，白花 token

---

**记忆**

**建议 order**　300

**为什么在这里**　先把历史补上，后面的检索才有指代可解

**放错位置会怎样**　放在 RAG 之后："那单子能退吗"检索不到退款政策

---

**RAG / 检索增强**

**建议 order**　400

**为什么在这里**　依赖记忆补全后的上下文

**放错位置会怎样**　放在记忆之前：检索 query 缺指代，召回率断崖

---

**输出护栏**

**建议 order**　500

**为什么在这里**　见最终答案，替换的是模型文本

**放错位置会怎样**　放太早：检查的是半成品，改完又被后续覆盖

---

**prompt 快照**

**建议 order**　900（最内层）

**为什么在这里**　紧贴模型，看到真正发出去的 prompt

**放错位置会怎样**　放外层：dump 出的 prompt 少历史、少检索片段

表里最反直觉的是第一行和最后一行"看起来矛盾"：审计在最外层，prompt 快照在最内层。原因是它们看的东西不同——**审计要的是"这次调用发生了什么、花了多久、成功没有"，快照要的是"模型到底收到了什么"**。把两者塞进一个 Advisor，就会重演第 1 节的"日志顺序错乱"：你既想要最外层的总耗时，又想要最内层的完整 prompt，只能拆成两层。生产里最常见的做法是一个 `MeteringAdvisor`（order 0）+ 一个 `PromptSnapshotAdvisor`（order 900，且只在采样开关打开时才 dump，避免日志量爆炸）。

```java
@Bean
ChatClient ticketClient(ChatClient.Builder builder,
                        ChatMemory memory,
                        Retriever retriever,
                        MeterRegistry meters,
                        TicketTools tools) {
    return builder
        .defaultSystem(SYSTEM_PROMPT)
        .defaultAdvisors(
            new MeteringAdvisor(meters),                              // 0    最外层计时
            new InputGuardAdvisor(),                                  // 200
            MessageChatMemoryAdvisor.builder(memory).build(),          // 300
            QuestionAnswerAdvisor.builder(retriever).build(),          // 400
            new OutputGuardAdvisor(),                                  // 500
            new PromptSnapshotAdvisor(sampling))                       // 900  最内层
        .defaultTools(tools)
        .build();
}
```

不写这段会发生什么：Advisor 的 order 靠默认值（多数实现给 `Ordered.LOWEST_PRECEDENCE` 或 0），于是所有 Advisor 挤在同一深度，行为取决于注册顺序这种"实现细节"。某次升级把排序从稳定改成不稳定，行为就变了，而且没有任何编译错误。

**token 预算要显式分配，不能靠"记忆 + RAG 都用默认值"。** 一个可用的分配方式是：system 与工具 schema 先占固定份额（工具描述多时能到 1–2k token），记忆拿 40%，检索片段拿 40%，留 20% 给输出和重试。实现上，记忆用 `TokenWindowChatMemory` 并在注入后估算实际占用，RAG 用 topK + 片段长度上限控制——两处都按"预算"而不是"默认值"配置。

```java
class BudgetAdvisor implements CallAdvisor {           // order 150，排在记忆之前
    public ChatClientResponse adviseCall(ChatClientRequest req, ChatAdvisorChain chain) {
        int used = estimator.estimate(req.prompt().getInstructions());
        int remain = budget - used - reservedForOutput;
        req.context().put("token_budget", Math.max(remain, 0));   // 后面 RAG 按这个裁剪
        return chain.nextCall(req);
    }
}
```

不写这段会发生什么：记忆和 RAG 各自"合理地"取默认值，叠加起来超过模型上下文，厂商侧直接报超长（或静默截断最老的消息，表现是"答得对但少了关键约束"）。

**流式链路要单独设计一遍。** `StreamAdvisor` 拿到的是响应流（`Flux`），你没法像非流式那样"读完整段文本再判断"。可行的做法是：记录类 Advisor 在流上 `doOnNext` 累计、`doOnComplete` 落盘；护栏类 Advisor 只能做"流结束后事后检查 + 前端可撤回"，或者改成"首包前检查输入、输出不做完整校验"。想要"输出护栏阻止不当内容，用户一个字都看不到"，只能在非流式链路上做。

```java
class StreamMeteringAdvisor implements StreamAdvisor {
    public Flux<ChatClientResponse> adviseStream(ChatClientRequest req, StreamAdvisorChain chain) {
        long start = System.nanoTime();
        return chain.nextStream(req)
            .doOnComplete(() -> meters.timer("llm.stream").record(System.nanoTime() - start, NANOSECONDS))
            .doOnError(e -> meters.counter("llm.stream.error").increment());
    }
}
```

不写这段会发生什么：流式请求的耗时统计全靠前端 `EventSource` 的 `onclose`，一旦用户提前关页面，服务端就永远缺一条记录；错误也只在客户端可见，服务端监控上看是"零错误、零延迟"。

<a id="part-5"></a>

## 5. 边界与失效

**流式响应 + 需要基于完整文本的护栏**

**失效原因**　流式下 Advisor 拿到的是增量，判断"整段是否合规"要等到结束，而用户已经看到了

**替代做法**　输出护栏只做流后审计与撤回；强约束内容走非流式

---

**记忆与 RAG 同时注入**

**失效原因**　两者都按"默认值"取，叠加后超上下文，表现为静默截断最老消息

**替代做法**　显式 token 预算 + 按预算裁剪，记忆与检索各设上限

---

**同一会话并发请求**

**失效原因**　`ChatMemory` 的读改写不是原子的，两个请求交错会丢消息或顺序错乱

**替代做法**　按 conversationId 串行化；多实例用存储层条件写或分布式锁

---

**Advisor 重试**

**失效原因**　重试会再次执行内层链路，记忆被写两遍、工具被调两次

**替代做法**　重试只包住模型调用（最内层），记忆写入放在链外做幂等

---

**多实例部署 + 内存记忆**

**失效原因**　每个实例一份历史，用户请求被负载均衡到另一台就"失忆"

**替代做法**　`ChatMemoryRepository` 换 JDBC/Redis 等共享存储

---

**6 个以上 Advisor 叠加**

**失效原因**　延迟线性叠加（每次 RAG 检索 30–80ms、rerank 100ms+），排查路径变长

**替代做法**　按场景裁剪 Advisor 集合，不要一套链打天下

表里第四行最容易被忽略。很多人把重试做成"整个 `chatClient` 调用包一层 `@Retryable`"，看起来省事，实际上把记忆写入和工具副作用一起重放了。正确的位置是"只重试最内层的模型调用"，而记忆、审计、工具这些有副作用的动作要么放链外，要么带幂等键。

<a id="part-6"></a>

## 6. 方案对比

**实现复杂度**

**手写编排（自己 if/else）**　低起步、高维护

**Advisor 链**　中（要理解 order 语义）

**LangChain4j AiServices**　低（注解声明）

**网关层做（LLM proxy）**　高（多一个服务）

---

**成本（人力 + token）**

**手写编排（自己 if/else）**　人力低；token 全自己控

**Advisor 链**　人力中；Advisor 本身不耗 token

**LangChain4j AiServices**　人力中；RAG 零件全，省 token

**网关层做（LLM proxy）**　人力最高；多一跳网络开销

---

**顺序可见性**

**手写编排（自己 if/else）**　代码即顺序，最直观

**Advisor 链**　需读 order 值，易误判

**LangChain4j AiServices**　固定，无需理解

**网关层做（LLM proxy）**　配置即顺序

---

**额外延迟**

**手写编排（自己 if/else）**　最低

**Advisor 链**　每个 Advisor 亚毫秒 + 内部动作

**LangChain4j AiServices**　动态代理，亚毫秒

**网关层做（LLM proxy）**　多一跳（1–5ms）

---

**典型失败模式**

**手写编排（自己 if/else）**　越写越乱，横切逻辑散落

**Advisor 链**　order 配错、短路吞掉后置

**LangChain4j AiServices**　默认值不透明

**网关层做（LLM proxy）**　业务上下文传不进网关

---

**适用规模**

**手写编排（自己 if/else）**　单场景脚本

**Advisor 链**　中大型业务系统

**LangChain4j AiServices**　中小型、非 Spring 栈

**网关层做（LLM proxy）**　多团队、多语言、统一治理

选择的关键不是"哪个更强"，而是"横切逻辑要不要被非作者修改"。安全要加脱敏、财务要加计量、SRE 要加熔断，如果这些都改业务代码，Advisor 链的价值就体现出来了；只有一个人维护、半年不动一次时，手写编排更透明。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能说出 `ChatClient` 是入口、Advisor 是拦截器、`ChatMemory` 按 conversationId 隔离，`MessageWindowChatMemory` 默认保留最近若干条，生产要用外部存储。

**良好**：能画出"组装 → Advisor 前置 → 模型 → Advisor 后置 → 解析"五段，说清请求正序、响应倒序，order 决定嵌套深度；能说出记忆按条数计会被工具循环吃穿、按 token 计需要估算器；能说出多模型靠 `ChatModel` 抽象 + 条件装配。

**优秀**：能指出"审计放最外层、prompt 快照放最内层"这对看似矛盾、实则必须拆开的安排，并解释为什么；能指出短路只切内层、外层 `finally` 仍执行，所以护栏应短路而不是抛异常；能说出并发同会话、重试重放、流式护栏三个失效面；能给出 token 预算分配的具体比例和"记忆与 RAG 各设上限"的做法。

**三个常见错答：**

1. "Advisor 就是过滤器，顺序无所谓。" —— 过滤器是单向的，Advisor 是环绕的：它既能改请求也能改响应，还能短路。顺序决定了它看到的是"注入历史前的请求"还是"最终 prompt"，这直接改变功能正确性。
2. "order 越大越先执行，因为优先级高。" —— 反了。order 小的是外层，最先看到请求、最后看到响应。记不住就用"洋葱"记：最外层是最小的 order。
3. "记忆窗口开大一点就不会丢上下文了。" —— 窗口受三件事约束：模型上下文长度、成本、以及"最老的消息恰恰可能是最重要的约束"。开大窗口只是把丢消息的位置往后推，正确做法是把关键事实抽成结构化槽位。

<a id="part-8"></a>

## 8. 延伸阅读

- [Spring AI Reference：ChatClient](https://docs.spring.io/spring-ai/reference/api/chatclient.html)——fluent API、Advisor 链、`context` 的用法
- [Spring AI Reference：Chat Memory](https://docs.spring.io/spring-ai/reference/api/chat-memory.html)——`ChatMemory` 与 `ChatMemoryRepository` 的实现清单、窗口策略
- [Spring AI Reference：Advisors](https://docs.spring.io/spring-ai/reference/api/advisors.html)——内置 Advisor（记忆、RAG、日志、护栏）与 order 的官方说明
- `spring-projects/spring-ai` 仓库：`spring-ai-client-chat/src/main/java/org/springframework/ai/chat/client/advisor/`（链的构建与 `nextCall` 实现，验证"嵌套"最直接）、`spring-ai-model/src/main/java/org/springframework/ai/chat/memory/`（窗口策略与仓储接口）。路径以仓库当前结构为准
- [Project Reactor 参考文档](https://projectreactor.io/docs/core/release/reference/)——`doOnNext`/`doOnComplete`/`doOnError` 的语义，写 `StreamAdvisor` 必读
- [Micrometer Observation](https://docs.micrometer.io/micrometer/reference/observation.html)——`ChatClient` 的 span 是怎么产生的，接 OTel 时看这里
