# RAG 知识域

[首页](../README.md) · [244 题](../04-interview/questions/README.md)

> 本目录按链路顺序组织，每篇含面试追问链。

## 主题清单

### 图解：RAG 全链路（面试开场画这张图）

```mermaid
flowchart LR
    subgraph OFFLINE["离线索引（Ingest）"]
    D["文档源<br>PDF/HTML/wiki"] --> C["切分 Chunking<br>标题感知+滑窗"]
    C --> E["向量化 Embedding"]
    E --> V[("向量库<br>Chroma/Milvus")]
    end
    subgraph ONLINE["在线检索（Query）"]
    Q["用户问题"] --> QR["查询改写<br>多查询/ HyDE"]
    QR --> R["混合检索<br>向量+BM25 → RRF 融合"]
    R --> RR["重排 Rerank<br>cross-encoder 精排"]
    RR --> G["组装 Prompt<br>片段+引用来源"]
    G --> LLM["LLM 生成"]
    LLM --> A["回答 + 引用"]
    end
    V -.->|检索| R
    style A fill:#d4edda
```

> 面试官说"讲讲 RAG"就是让你画这张图。**每条边都能追问**：切分怎么切的？为什么混合检索？重排为什么必要？——本目录每篇就是一条边的深挖。

### 图解：为什么必须混合检索（单路召回的死穴）

```mermaid
flowchart TD
    Q["查询：'苹果发布会'"] --> CASE{"检索困难案例"}
    CASE -->|"纯向量检索"| F1["语义近但错：<br>召回'水果栽培'文档<br>（'苹果'的语义漂移）"]
    CASE -->|"纯 BM25 关键词"| F2["字面对但空：<br>只匹配'发布'字眼<br>漏掉同义表述"]
    F1 --> HY["混合检索：<br>两路都召回<br>→ RRF 倒数排名融合"]
    F2 --> HY
    HY --> R["重排器精排<br>（cross-encoder 打分）"]
    R --> GOOD["两边的坑都被对方填上"]
    style HY fill:#d4edda
    style GOOD fill:#90EE90
```

> **面试三连**：①为什么 BM25 和向量互补？（词面 vs 语义）②RRF 是什么？（1/(k+rank) 融合排名，不需要分数归一）③为什么不直接上 rerank？（先召回后精排是漏斗架构，rerank 慢但准，用在短名单上）
- [ ] `01-chunking.md` 切分策略：固定窗口/递归/标题感知/语义切分——为什么没有万能参数
- [ ] `02-embedding.md` 模型选择/微调必要吗/维度与成本
- [ ] `03-retrieval.md` 向量检索/混合检索(BM25+向量+RRF)/元数据过滤
- [ ] `04-rerank.md` 为什么必须重排/cross-encoder vs bi-encoder
- [ ] `05-eval.md` RAG 评估：忠实度/相关性/召回率，RAGAS 类框架
- [ ] `06-advanced.md` GraphRAG/多跳/Agentic RAG
- [ ] `07-production.md` 增量索引/缓存/权限/成本——工程化坑
