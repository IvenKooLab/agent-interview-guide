# Agent Interview Guide

**360 道面试题** · [MySQL、Redis、MQ 60 题](09-backend/README.md) · [Agent 主线 244 题](04-interview/questions/README.md) · [Java 40 题](08-java/README.md) · [Python 与 Vue 16 题](07-python-vue/README.md)

写给准备 Agent 应用开发面试的软件工程师。沿着一次请求，从模型推理、检索和工具调用，读到多 Agent 协作、故障恢复与评测。

[系统设计](04-interview/system-design-index.md)　·　[Java 实验案例](04-interview/agent-questions.md)

[Python 与 Vue 加练](07-python-vue/README.md) · [AI 交付效果怎么算](06-observability/03-outcomes.md)

## 从一个问题开始

- **刚接触 Agent**　先读 [ReAct](03-agent-loop/01-react.md)，再看 [模型如何调用工具](05-function-calling/01-what-is-function-calling.md)。
- **准备技术面试**　先做 [24 道综合题](04-interview/questions/01.md)，再按薄弱项选专题。每五题一组，适合分次练习。
- **排查线上故障**　从 [生产事故模式](03-agent-loop/05-production-pitfalls.md) 找症状，再核对 [重试与幂等](05-function-calling/07-error-retry-idempotency.md) 和 [评测指标](05-function-calling/11-eval-observability.md)。

## 12 个练习专题

### 基础与接入

- [01　Harness、Loop 与 Graph](04-interview/questions/01.md) · 001–024
- [02　Transformer、Token 与 KV Cache](04-interview/questions/02.md) · 025–044
- [03　提示词与上下文工程](04-interview/questions/03.md) · 045–064
- [04　Function Calling、MCP 与 Skills](04-interview/questions/04.md) · 065–084

### 检索与决策

- [05　RAG、Embedding 与重排](04-interview/questions/05.md) · 085–114
- [06　Agent Memory 与长期记忆](04-interview/questions/06.md) · 115–134
- [07　ReAct、规划与反思](04-interview/questions/07.md) · 135–154
- [08　多 Agent 协作](04-interview/questions/08.md) · 155–174

### 生产与答辩

- [09　安全、权限与沙箱](04-interview/questions/09.md) · 175–189
- [10　Evals、Tracing 与可观测性](04-interview/questions/10.md) · 190–209
- [11　推理性能与成本](04-interview/questions/11.md) · 210–224
- [12　系统设计与项目答辩](04-interview/questions/12.md) · 225–244

## 专题文章

按主题浏览全部文章，点击标题即可阅读。

### [00 LLM 基础](00-llm-basics/)

- [01 Transformer 与 Attention](00-llm-basics/01-transformer-attention.md)
- [02 KV Cache](00-llm-basics/02-kv-cache.md)
- [03 RoPE 位置编码](00-llm-basics/03-rope.md)
- [04 MHA / MQA / GQA](00-llm-basics/04-mha-mqa-gqa.md)
- [05 Fine-Tuning vs RAG vs LoRA](00-llm-basics/05-finetune-rag-lora.md)

### [01 RAG](01-rag/)

- [01 Chunking](01-rag/01-chunking.md)
- [03 混合检索与 RRF](01-rag/03-retrieval.md)
- [04 Rerank](01-rag/04-rerank.md)
- [05 向量数据库](01-rag/07-vector-db.md)
- [06 幻觉处理](01-rag/06-hallucination.md)
- [07 RAG vs SFT](01-rag/08-rag-vs-sft.md)

### [02 LangChain / Spring AI](02-langchain/)

- [01 Spring AI vs LangChain4j](02-langchain/01-spring-ai-vs-langchain4j.md)
- [02 Spring AI 核心](02-langchain/02-spring-ai-core.md)
- [03 Function Calling（Java）](02-langchain/03-function-calling-java.md)

### [03 Agent Loop](03-agent-loop/)

- [01 ReAct](03-agent-loop/01-react.md)
- [02 Function Calling（循环视角）](03-agent-loop/02-function-calling.md)
- [03 MCP 协议](03-agent-loop/03-mcp.md)
- [04 Agent Memory](03-agent-loop/04-agent-memory.md)
- [05 生产事故模式](03-agent-loop/05-production-pitfalls.md)

### [04 面试](04-interview/)

- [Agent 工程 24 问](04-interview/agent-questions.md)
- [面试策略](04-interview/interview-strategy.md)
- [系统设计要点卡](04-interview/system-design-index.md)
- [系统设计：企业级 RAG](04-interview/system-design.md)
- [刷题资源](04-interview/resources.md)

### [05 Function Calling](05-function-calling/)

- [什么是 Function Calling](05-function-calling/01-what-is-function-calling.md)
- [工具 Schema 设计](05-function-calling/02-tool-schema-design.md)
- [调用协议与厂商差异](05-function-calling/03-protocol-matrix.md)
- [并行调用与依赖编排](05-function-calling/04-parallel-and-orchestration.md)
- [结构化输出与参数可靠性](05-function-calling/05-structured-output.md)
- [多轮循环、上下文与成本](05-function-calling/06-loop-context-cost.md)
- [错误处理、重试与幂等](05-function-calling/07-error-retry-idempotency.md)
- [流式工具调用与 HITL](05-function-calling/08-streaming-and-hitl.md)
- [大规模工具集与 MCP 生态](05-function-calling/09-tool-ecosystem-mcp.md)
- [安全：注入、最小权限与审计](05-function-calling/10-security.md)
- [评测与可观测](05-function-calling/11-eval-observability.md)
- [系统设计：企业级工具调用平台](05-function-calling/12-system-design.md)
- [高频问答速查（45 题）](05-function-calling/13-interview-qa.md)
- [工具调用模拟面试](05-function-calling/14-real-questions.md)

### [06 Agent 可观测性](06-observability/)

- [任务进度与卡点诊断](06-observability/01-progress.md)
- [Java、OpenTelemetry 和 Langfuse 实验](06-observability/02-java.md)
- [AI 产出、采纳率、留存率与真实交付](06-observability/03-outcomes.md)

### [07 Python 与 Vue 面试加练](07-python-vue/)

- [Python 并发与 FastAPI · 8 题](07-python-vue/README.md#python-lab)
- [Vue 3 响应式与异步竞态 · 8 题](07-python-vue/README.md#vue-lab)

### [08 Java 后端面试 40 题](08-java/)

- [语言、集合与对象语义](08-java/01-core.md)
- [并发、线程池与异步任务](08-java/02-concurrency.md)
- [JVM、GC 与生产诊断](08-java/03-jvm.md)
- [Spring、事务与数据库](08-java/04-spring.md)

### [09 后端基础与 Agent 调度 60 题](09-backend/)

- [MySQL · 20 题](09-backend/01-mysql.md)
- [Redis · 20 题](09-backend/02-redis.md)
- [MQ · 20 题](09-backend/03-mq.md)
- [动手实验 · 确认丢失与重复记账](09-backend/redelivery.py)

## 如何使用这些材料

本文集用于学习与面试演练。场景和数字按教学示例理解，未经来源核实的案例不能当作生产事故报告或性能基准。

题目用于自测，案例中的容量和成本需按实际环境复核。文中示意代码用于解释机制，接入生产前请检查版本、权限和异常处理。

发现问题时，欢迎附上文章路径、复现步骤和参考来源。提交前可在仓库根目录运行以下检查。

```sh
python3 tools/check_wiki.py
python3 tools/check_depth.py
python3 tools/check_questions.py
```
