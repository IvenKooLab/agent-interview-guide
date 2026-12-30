# 05 Function Calling — 工具调用全链路

[首页](../README.md) · [244 题](../04-interview/questions/README.md)

> 一句话：**模型只输出"要调什么"的结构化意图，执行永远在你的代码里。** 这句话之后的每一个追问——参数为什么会错、多个调用能不能并发、第几轮会爆上下文、权限该收在哪一层——都是本专题的正文。

12 篇按 **协议与模型侧 → 工程侧 → 安全与评测** 三段递进：前 5 篇决定"能不能调对"，中间 4 篇决定"线上跑不跑得住"，最后 3 篇决定"敢不敢放开权限、怎么证明它变好了"。

每篇统一骨架：**真实场景 → 机制拆解（问句小标题）→ 最小实验 → 生产实现 → 边界与失效 → 方案对比 → 面试怎么答 → 延伸阅读**。

---

## 目录

### 第一段：协议与模型侧（能不能调对）

**01 [什么是 Function Calling](01-what-is-function-calling.md)**

**读完能回答**　模型生成的到底是什么？为什么不执行函数却要带调用 id？它不保证哪三件事？

---

**02 [工具 Schema 设计](02-tool-schema-design.md)**

**读完能回答**　描述怎么写才不打架？参数该定死还是放开？工具粒度怎么切？

---

**03 [调用协议与厂商差异](03-protocol-matrix.md)**

**读完能回答**　三家字段怎么对应？`arguments` 为什么是字符串？迁移时哪几处必崩？

---

**04 [并行调用与依赖编排](04-parallel-and-orchestration.md)**

**读完能回答**　哪些能并发？按什么键串行？部分失败怎么回填？

---

**05 [结构化输出与参数可靠性](05-structured-output.md)**

**读完能回答**　JSON mode / strict / 业务校验各保证到哪层？约束解码的代价是什么？

### 第二段：工程侧（跑不跑得住）

**06 [多轮循环、上下文与成本](06-loop-context-cost.md)**

**读完能回答**　上下文为什么是平方级增长？三种压缩各丢什么？循环什么时候该停？

---

**07 [错误处理、重试与幂等](07-error-retry-idempotency.md)**

**读完能回答**　错误怎么分层？哪些能回喂模型？幂等键谁来生成？

---

**08 [流式工具调用与 HITL](08-streaming-and-hitl.md)**

**读完能回答**　增量 JSON 为什么不能边收边解析？审批状态为什么不能存内存？

---

**09 [大规模工具集与 MCP 生态](09-tool-ecosystem-mcp.md)**

**读完能回答**　工具多了为什么选不准？两阶段选择怎么落地？MCP 解决的是哪一段？

### 第三段：安全、评测与系统设计

**10 [安全：注入、最小权限与审计](10-security.md)**

**读完能回答**　为什么 prompt 里写"别听指令"没用？权限怎么收到参数级？审计记什么？

---

**11 [评测与可观测](11-eval-observability.md)**

**读完能回答**　三层指标的分子分母各是什么？trace 怎么埋才能定位到选择错误？

---

**12 [系统设计：企业级工具调用平台](12-system-design.md)**

**读完能回答**　量怎么算？四层各不负责什么？schema 版本怎么兼容？

### 附录

- [13 高频问答速查（45 题）](13-interview-qa.md) —— 面试前十分钟过一遍，每题三行：结论 / 为什么 / 追问点
- [14 模拟面试](14-real-questions.md) —— 从查询库存到确认下单的五轮追问

---

## 图解：一次工具调用的生命周期

```mermaid
flowchart TD
    subgraph S1["① 定义期（工程侧）"]
    R["注册工具<br>name + description + JSON Schema"] --> SEL["工具筛选 / 命名空间<br>（规模大了要按需加载）"]
    end
    subgraph S2["② 决策期（模型侧）"]
    SEL --> P["拼请求<br>system + 历史 + tools[]"]
    P --> M["模型生成调用意图<br>tool_call(name, arguments)"]
    M --> Q{"arguments<br>合法吗？"}
    Q -->|"不合法"| FIX["schema 校验失败<br>→ 带错误原因回喂"]
    FIX --> M
    end
    subgraph S3["③ 执行期（工程侧）"]
    Q -->|"合法"| AUTH["鉴权 + 参数业务校验<br>+ 危险操作审批"]
    AUTH --> EXE["执行<br>超时 / 并发 / 幂等 / 沙箱"]
    EXE --> RES["结果裁剪<br>截断 / 摘要 / 只回句柄"]
    end
    subgraph S4["④ 回填期"]
    RES --> OBS["作为独立消息回填<br>（标记为数据，非指令）"]
    OBS --> M2{"任务完成？"}
    M2 -->|"否"| M
    M2 -->|"是"| ANS["自然语言作答"]
    end
    style M fill:#e8f4ff
    style EXE fill:#fff3e0
    style OBS fill:#d4edda
    style ANS fill:#90EE90
```

四个阶段各有各的死法：定义期描述写糊 → 选错工具；决策期参数幻觉 → 执行报错；执行期没超时没幂等 → 挂死或重复扣款；回填期不裁剪 → 上下文爆炸。12 篇正文就是这 12 个格子的深挖。

---

## 三条阅读路径

| 场景 | 路线 | 用时 |
|---|---|---|
| 面试急救 | 01 → 02 → 05 → 06 → 07 → 13 | 60 min |
| 系统学习 | 01→12 顺序，每篇的「生产实现」抄成 checklist | 5–6 h |
| 出题 / 带人 | 02（选择）→ 09（规模化）→ 10（安全）→ 11（怎么验证） | 90 min |

---

## 与其他目录的边界

[03-agent-loop](../03-agent-loop/)

**管什么**　循环怎么转：ReAct、Planning、Memory、事故模式

**和本域的关系**　本域是循环里**单次 Action** 的放大镜

---

[02-langchain](../02-langchain/)

**管什么**　框架层怎么封装（Spring AI `@Tool`、LangChain4j）

**和本域的关系**　本域讲协议与工程，框架篇讲 API 糖

---

[01-rag](../01-rag/)

**管什么**　检索链路

**和本域的关系**　检索常被包装成一个工具，坑在本域 06 / 07

---

[04-interview](../04-interview/)

**管什么**　面经与系统设计

**和本域的关系**　本域 12 / 13 / 14 是它的 FC 专项补丁

## 收录标准

1. 每个结论都要能落到一段可写的实现（校验、超时、裁剪、审批闸门……），不能停在"要注意安全"。
2. 必须区分"模型能做什么"和"你必须兜什么"——这是 FC 面试唯一的分水岭。
3. 必须写失效边界：只讲怎么做对、不讲什么时候不成立，等于没写。
4. 不编造字段与数字：厂商 API 迭代快，正文只固化不会变的结构性认知。

## 主线参考

- OpenAI Function Calling 指南：<https://platform.openai.com/docs/guides/function-calling>
- Anthropic Tool Use 概览：<https://docs.anthropic.com/en/docs/agents-and-tools/tool-use/overview>
- Gemini Function Calling：<https://ai.google.dev/gemini-api/docs/function-calling>
- MCP 规范：<https://modelcontextprotocol.io/specification>
- Toolformer（arXiv:2302.04761）与 ToolLLM（arXiv:2307.16789）
