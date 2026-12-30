# 04 面试策略与加分话术

[首页](../README.md) · [专题目录](README.md) · [244 题](questions/README.md)

> 面试频率：★★★★★（贯穿全程的"元策略"）。

---

## 面试官在考什么（先搞清楚再答题）

AI 应用开发岗的面试官**不再只问概念定义**，而是追问三连：

1. "为什么这样设计？"（决策依据）
2. "你怎么权衡取舍？"（工程判断）
3. "你项目的真实边界在哪里？"（诚实与深度）

**一面不是在考你背书，是在考你有没有工程直觉**——能不能把技术翻译成产品语言，能不能在"检索质量不行"和"工具调用失败"时做出正确的工程决策。

## Java 经验类比话术（三大杀手锏）

### 杀手锏 1：RAG vs 微调

> "这就像**查数据库还是把数据写死到代码里**——前者灵活可更新、可溯源，后者性能好但不灵活。我项目里知识层全走 RAG，零微调成本支持任意文档。"

### 杀手锏 2：Spring AI vs LangChain4j

> "就像 **Spring Data JPA 和 MyBatis 的选择**——一个约定优于配置、开箱即用，一个灵活可控、需要更多手动编排。企业 CRUD+AI 场景我选 Spring AI，复杂链式编排我选 LangChain4j。"

### 杀手锏 3：Agent Memory 设计

> "就是**设计一个缓存系统**——本地缓存（工作记忆）+ Redis（会话记忆）+ 数据库/搜索（长期记忆）的分层设计。每层的过期策略和一致性权衡我做过。"

## 强调一手 AI 编程实战

持续 AI 编程近一年的经验，面试中讲清楚两件事：

1. **怎么嵌入交付流程**：AI 工具如何进入"需求→设计→编码→测试→复盘"的端到端流程（哪些环节 AI 提效明显、哪些环节必须人兜底）
2. **怎么判断 AI 产出的质量**：生成代码的审查标准、取舍原则（如"架构决策人来、样板代码 AI 来"）——**一手经验比背诵概念更有说服力**

## 刷题资源

[youngyangyang04/llm-master](https://github.com/youngyangyang04/llm-master)

**特点**　2026 年 Agent/大模型面试高频题汇总，覆盖 ReAct/Function Calling/MCP/RAG，配回答思路和追问要点

---

[SuperGODOG/ai-agent-interview-240](https://github.com/SuperGODOG/ai-agent-interview-240)

**特点**　300+ 道大厂真题 + 85 篇 Java 语言八股（含 66 篇体系化课件），每题带答题框架

---

[bcefghj/ai-agent-interview-guide](https://github.com/bcefghj/ai-agent-interview-guide)

**特点**　9 大模块 200+ 道面试题，含 Python/Java/Go 三版本企业级实战项目，配套简历模板和 STAR 面试稿
