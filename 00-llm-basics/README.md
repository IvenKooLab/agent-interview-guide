# 00 LLM 基础（面试必问，Java 程序员的加分项）

[首页](../README.md) · [244 题](../04-interview/questions/README.md)

> 这部分不需要像算法岗那样深入到数学推导，但需要理解核心原理，并能用工程视角回答。
> 面试频率：★★★★（AI 应用开发岗开场必问，用于校准候选人层次）

## 本目录主题（建议学习顺序）

[Transformer 与 Attention](01-transformer-attention.md)

为什么 Attention 比 RNN 更适合长序列

---

[KV Cache](02-kv-cache.md)

为什么能显著降低推理延迟

---

[RoPE 位置编码](03-rope.md)

怎么编码相对位置信息，主流长上下文方案

---

[MHA vs MQA vs GQA](04-mha-mqa-gqa.md)

推理效率和模型质量的平衡，高频考点

---

[Fine-Tuning vs RAG vs LoRA](05-finetune-rag-lora.md)

AI 应用开发必考的场景选型题

## 学习心法（Java 程序员专属）

核心思路：**用 Java 生产经验去类比理解 AI 工程问题，把 AI 概念翻译成熟悉的工程语言**。

- KV Cache ≈ 方法区缓存/连接池复用（算过的别重算）
- Attention 的 Q/K/V ≈ 倒排索引的查询/文档/权重三件套
- LoRA ≈ 不改主表、加一张小映射表做领域适配
- RAG ≈ 查数据库而不是把数据写死在代码里
