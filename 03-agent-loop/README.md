# Agent Loop 知识域

[首页](../README.md) · [244 题](../04-interview/questions/README.md)

[面试练习 · Harness、Loop、Graph](../04-interview/agent-questions.md) — 从一次误报修复成功定位故障。

## 主题清单

### 图解：ReAct 循环（Agent 的心跳）

```mermaid
flowchart TD
    T["用户任务"] --> THOUGHT["Thought 思考<br>（LLM 判断下一步）"]
    THOUGHT --> ACTION["Action 行动<br>（调用工具）"]
    ACTION --> OBS["Observation 观察<br>（工具返回结果）"]
    OBS --> CHECK{"任务<br>完成了吗？"}
    CHECK -->|"否（信息不足）"| THOUGHT
    CHECK -->|"是"| ANS["Final Answer<br>汇总输出"]
    style THOUGHT fill:#e8f4ff
    style ACTION fill:#fff3e0
    style OBS fill:#d4edda
    style ANS fill:#90EE90
```

> 三个词首字母 T-A-O 循环，**直到 LLM 认为可以交付**。面试必问：①循环谁控制？（LLM 自己决定，不是代码 if-else）②什么时候停？（LLM 输出 Final Answer 或达到 max_iterations）③循环里最容易出什么事故？（工具报错导致 Observation 塞满 context → 爆 token；所以要做错误摘要和截断）

### 图解：Function Calling 一轮的完整时序

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as Agent(LLM)
    participant T as 工具(如 search_docs)
    U->>A: 问题+工具清单定义
    A->>A: 判断需要调工具<br>输出 tool_call(名称+参数JSON)
    A->>T: 执行工具（代码层）
    T-->>A: 返回结果(Observation)
    A->>A: 把 Observation 拼进上下文<br>再调一次 LLM
    A-->>U: 最终自然语言回答
```

> 关键认知：**LLM 不执行工具，它只输出"想调用什么"的 JSON**；执行在代码层，结果回填后再问 LLM。面试答"工具是 LLM 调的"直接暴露没写过。

## 继续阅读

- [ReAct](01-react.md)
- [工具调用](02-function-calling.md)
- [MCP](03-mcp.md)
- [记忆](04-agent-memory.md)
- [生产故障](05-production-pitfalls.md)
- [多 Agent 练习](../04-interview/questions/08.md)
