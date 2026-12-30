# LangChain 知识域

[首页](../README.md) · [244 题](../04-interview/questions/README.md)

## 主题清单

### 图解：LCEL 管道（声明式 vs 命令式）

```mermaid
flowchart LR
    P["PromptTemplate"] --> M["ChatModel<br>(GLM/GPT)"]
    M --> O["OutputParser<br>(JSON/文本)"]
    O --> R["Retriever 注入"]
    style P fill:#e8f4ff
    style M fill:#fff3e0
    style O fill:#d4edda
```

```python
# LCEL 用 | 管道符串联（声明式）
chain = prompt | model | parser
answer = chain.invoke({"question": "..."})
# 等价于命令式三层嵌套，但 LCEL 免费获得：
# 流式输出 / 并行 fan-out / 重试 / 异步——不用改一行代码
```

> 面试追问"为什么用 LCEL 而不是函数调用"：管道化后每环节可独立替换/测试，且流式/异步/重试是**框架层免费能力**。
- [ ] `01-core-abstracts.md` LLM/ChatModel/PromptTemplate/OutputParser 核心抽象
- [ ] `02-chains.md` LCEL 管道：为什么声明式优于命令式
- [ ] `03-memory.md` 会话记忆方案对比
- [ ] `04-agents-framework.md` LangGraph vs AgentExecutor（2024 后的架构演进）
- [ ] `05-vs-raw.md` 什么时候不用框架——纯 API 手搓的边界（本仓立场）
