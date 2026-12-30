# 07 向量数据库

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 向量库的性能问题几乎从来不是"ANN 太慢"，而是"过滤条件下 ANN 不成立"。先过滤会把图的连通性切碎，后过滤会让 k 缩水，两者都会让召回率在一次迭代里掉到不可用的水平，而延迟指标看起来一切正常。
>
> 本篇的判断先摆出来：**召回率是随"过滤选择性"变化的函数，不是一个常数**——选型的第一步不是选库，是量出你的选择性分布，然后按分布分段配置策略。

**读完能回答**

- HNSW / IVF / PQ 各自在牺牲什么
- 过滤为什么同时打崩前后两种朴素做法，业界怎么折中
- 一千万条的索引该占多少内存、QPS 与延迟怎么反推机器

<a id="part-1"></a>

## 1. 一个真实场景

内部知识平台要给三个业务线做文档问答，语料是产品手册、合同模板、工单归档，去重后约 1000 万条 chunk，768 维。需求写得清楚：QPS 200，P99 50ms，top-10，每条结果必须带原文片段和出处。检索必须支持按 `tenant_id`、`doc_type`、`effective_from` 过滤——前两个是权限和范围，第三个是"只查当时有效的版本"。

团队选了 HNSW，`M=16`、`ef_construction=200`、`ef_search=64`。离线评测 recall@10 = 0.94，P99 12ms，一切正常（本节的数字是假设的典型量级，用来说明失效形态）。上线两周后加了 `doc_type=合同 AND effective_from<=2025-06-01` 这两个条件，监控没报错，但用户开始说"搜出来的东西对不上"。查 trace：

```text
t+0.000  query    tenant=t_8842 doc_type=合同 effective_from<=2025-06-01 top_k=10
t+0.003  estimate 过滤命中率 0.4%（该租户的合同类 chunk 约 4 万条 / 总量 1000 万）
t+0.041  search   ef_search=64 → 候选 64 条 → 通过过滤 2 条 → 返回 2 条（不足 10）
t+0.042  resp     200 OK  hits=2  latency=42ms  ← 指标全绿
```

现象有三条叠在一起。第一，**返回条数不足**：k=10 只回 2 条，前端没报错，用户以为"库里就这些"。第二，**召回塌了**：拿暴力扫描做对照，过滤后的真值 top-10 只命中 3.8 条（recall@10 ≈ 0.38），而不过滤时是 0.94。第三，**over-fetch 之后延迟爆了**：候选从 64 提到 1000，召回回到 0.91，但 P99 从 12ms 涨到 180ms，直接违约。

团队的第一反应是"换个更好的向量库"，第二反应是"加机器"。两个方向都错：问题不在算力，而在 0.4% 的选择性下，图遍历几乎没有合法邻居可走，搜索几十跳内就"以为"自己到顶了。**这篇要解决的就是它：把过滤当成检索计划的一部分，而不是查询末尾的一个 where 条件。**

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 ANN 三大家族各自在牺牲什么？

**一句话：HNSW 用内存和构建时间换延迟，IVF 用边界精度换内存和构建速度，PQ 用向量精度换内存——三者的"牺牲项"不同，所以它们可以叠加，但不能互相替代。**

HNSW（Hierarchical Navigable Small World）是一张分层近邻图：每个点以指数衰减的概率被分到某一层，0 层包含所有点，越往上越稀疏，形成"高速公路"。查询从顶层入口贪心下降，到 0 层再做一次带宽度（`ef_search`）的束搜索。它牺牲的第一项是**内存**：图必须常驻，否则每次跳转都是随机磁盘 IO。第二项是**构建时间**：每插入一个点要在 `ef_construction` 个候选里选邻居，1000 万条建一次通常是小时级（经验值）。第三项最容易被忽略——**删除友好度**，见 2.4。

IVF（Inverted File）先用 k-means 把向量聚成 `nlist` 个簇，查询只扫最近的 `nprobe` 个簇。它牺牲的是**边界精度**：点落在簇 A、近邻在簇 B，只要 nprobe 没覆盖 B 就永远召不回——这不是随机近似误差，是系统性的边界误差。所以 IVF 的召回对 `nprobe` 极敏感，通常要 8–32 才接近 HNSW。好处是构建快、不存图、重建便宜。

PQ（Product Quantization）把 768 维切成 m 段（每段 768/m 维），每段用一个码本（通常 256 个中心）编码成 1 字节，于是 3072 字节的向量变成 96 字节。距离计算用查表（ADC，asymmetric distance computation）近似。它牺牲的是**精度**：码本是有损压缩，两个向量的真实距离和查表距离有偏差，偏差大小取决于数据分布和码本训练。IVF-PQ 是最常见的组合：IVF 减少扫描量，PQ 减少每条的内存，代价是两者误差叠加。

**内存**

**HNSW**　高（向量 + 图）

**IVF（Flat）**　中（向量 + 倒排表）

**PQ（常与 IVF 组合）**　低（压缩码，可低至原向量 1/32）

---

**构建成本**

**HNSW**　高，逐点插入

**IVF（Flat）**　中，需要先训练聚类

**PQ（常与 IVF 组合）**　高，需训练码本且依赖样本分布

---

**查询延迟**

**HNSW**　低（内存随机访问）

**IVF（Flat）**　中（扫多个簇）

**PQ（常与 IVF 组合）**　中低（查表快，但精度差）

---

**召回决定参数**

**HNSW**　`M` / `ef_search`

**IVF（Flat）**　`nlist` / `nprobe`

**PQ（常与 IVF 组合）**　`m`（子空间数）/ 码本大小

---

**更新友好度**

**HNSW**　插入可行，删除靠墓碑

**IVF（Flat）**　插入可行，簇会漂移，需定期重训

**PQ（常与 IVF 组合）**　分布漂移后码本失效，必须重训重编码

---

**主要失效场景**

**HNSW**　过滤、删除多、内存不足

**IVF（Flat）**　数据分布不均、nprobe 太小

**PQ（常与 IVF 组合）**　分布漂移、高精度要求

所以工程上：**HNSW 是默认选项，但它默认的是"无过滤 + 读多写少 + 内存充足"三个前提**。这三个前提里任何一个被打破，就要重新算账，而不是把参数调大。

<a id="answer-2"></a>

### 2.2 为什么"先过滤"和"后过滤"都会掉召回？

**因为图索引的搜索过程依赖"邻居可达"，而过滤条件把可达性破坏了；倒过来先在图上取 top-k 再过滤，则是把"k 条结果"这个前提消耗在了不满足条件的点上。**

先看先过滤（pre-filter，也常叫 in-graph filtering）。HNSW 的搜索是"只向更近的邻居移动"的过程。假设过滤命中率 0.4%，某节点的 32 个邻居里平均只有 0.13 个合法；搜索走到一个合法节点后邻居几乎全被滤掉，束搜索的候选集迅速枯竭，算法判定"收敛"并返回——但它收敛到的是**过滤后子图里的局部最优**。更糟的是入口点：入口点本身往往不合法，引擎只能从"随机一个合法点"开始，等于放弃了分层带来的对数级跳转。

后过滤（post-filter）的问题更直白。先在图上取 top-64，再按条件筛，0.4% 的选择性意味着期望只剩 0.26 条。想让最终有 10 条，需要 `64 / 0.004 = 16000` 个候选——这已经超过了很多实现的 `ef_search` 上限，而且把"k 条"变成了"扫描 16000 个点的束搜索"，延迟按 10 倍以上增长。这就是场景里 over-fetch 到 1000 仍然只能拿到 0.91 召回、且 P99 到 180ms 的原因。

业界的折中大概有四类，可以叠加使用：

第一类是**迭代式扩展**（iterative scan）。先按正常 ef 取一批，过滤后不够 k 条就继续在图上扩展，直到凑够 k 条或触达上限。它把"k 缩水"问题解决了，代价是延迟不再有上界保证——pgvector 0.8 起的 iterative index scan 就是这个思路（具体开关与默认值以 README 为准）。

第二类是**把过滤下推进图遍历**，让搜索能"跳过"不合法节点继续走，而不是被它挡住。代表工作是 ACORN（谓词无关的过滤检索），核心是允许在过滤后的图上做更宽的探索并配合谓词感知的邻居扩展。它的代价是每个查询要访问更多节点。

第三类是**分区**。如果过滤条件高度集中在某个字段上（租户、业务线），就不要在查询时过滤，而是在物理上分开：Milvus 的 partition key、Qdrant 的 collection 分片、或者干脆一个租户一个 collection。分区之后每个子索引都回到"无过滤"的舒适区，这是最省钱也最可靠的办法——前提是租户数量可控（几百个以内），且没有跨租户查询。

第四类是**按选择性切换策略**。命中率高（>10%）时内联过滤的图搜索完全够用；命中率低（<1%）时，直接在过滤后的子集上做暴力扫描往往又快又准——0.4% × 1000 万 = 4 万条，一次矩阵乘法在内存里是毫秒级。中间的灰区用 over-fetch + 迭代扩展。

```mermaid
flowchart TD
    A["query + filter"] --> B["估算 selectivity（元数据统计/采样）"]
    B -->|"< 1%"| C["倒排/主键定位 + 暴力扫描<br>（4 万条内，毫秒级）"]
    B -->|"1% - 10%"| D["over-fetch + 迭代扩展<br>或谓词感知遍历"]
    B -->|"> 10%"| E["图内内联过滤<br>（正常 ef_search）"]
    C --> F["按 score 排序 + 截断 top-k"]
    D --> F
    E --> F
    style C fill:#e8f4ff
    style D fill:#fff3e0
    style E fill:#d4edda
```

所以工程上：**过滤不是一个 where 子句，是一个执行计划**。你要能在查询前估出选择性，再决定走哪条路；估不出来（没有统计信息）就只能保守地走迭代扩展，并接受延迟上界不确定。

<a id="answer-3"></a>

### 2.3 内存到底怎么算？

**裸向量内存 = 条数 × 维度 × 每维字节数，这一步是乘法；真正决定采购的是后面两项：图的开销，以及实现层 1.2–1.6 倍的放大（经验值）。**

先算裸向量。1000 万 × 768 维：fp32 是 `1e7 × 768 × 4 B = 30.72 GB`，fp16 减半 15.36 GB，int8 再减半 7.68 GB。注意 30.72 GB 是十进制，折合 28.6 GiB——买内存按 GiB 算，别混着比。

再算图。HNSW 每个点在第 0 层最多 `2M` 条边（双向），上层以 `M` 条边、按 `1/M` 的概率衰减。每个点期望边数约为 `2M²/(M-1)`，M=16 时是 34.1 条边；每条边存一个 4 字节的 id，就是 136 字节/点。1000 万点合计约 1.37 GB。这部分看着小，但它是**随机访问**的，必须常驻内存，不能像冷数据那样换出。

**fp32**

**每维字节**　4

**裸向量**　30.7 GB

**+ HNSW 图（M=16）**　32.1 GB

**实际常驻估算（×1.3）**　~41.7 GB

---

**fp16**

**每维字节**　2

**裸向量**　15.4 GB

**+ HNSW 图（M=16）**　16.7 GB

**实际常驻估算（×1.3）**　~21.7 GB

---

**int8**

**每维字节**　1

**裸向量**　7.7 GB

**+ HNSW 图（M=16）**　9.1 GB

**实际常驻估算（×1.3）**　~11.8 GB

---

**PQ（96 子空间 × 1 B）**

**每维字节**　1/32

**裸向量**　0.96 GB

**+ HNSW 图（M=16）**　1.0 GB

**实际常驻估算（×1.3）**　~1.3 GB

最后一行是 PQ 的账：768 维切 96 段、每段 1 字节，压缩比 32 倍，误差在召回上体现。表里"×1.3"是经验值，来源是实现层的额外结构（段/分区元数据、删除标记、id 映射、内存分配器碎片、以及副本）。

真实采购按 1.2–1.6 估，别按裸向量买。

算完内存再算机器。200 QPS、P99 50ms 意味着**平均并发约 10 个查询**（200 × 0.05）。若单查询在目标 ef 下消耗 4ms CPU（HNSW 在 1000 万条上的常见量级，经验值），理论下限是 `200 × 4ms = 0.8` 个核，但把排队、合并、过滤、序列化算进去，实际要 3–5 倍余量。更要紧的是**内存带宽**：单查询触达上千个节点，每节点 768 维 fp32 是 3 KB，粗算读几 MB，200 QPS 就是每秒 GB 级随机读。这也解释了 int8/PQ 为什么能**提速**——它减少的正是这条带宽。

所以工程上：**先按 1.6 倍估内存，再按带宽估机器**；只按向量条数报预算的方案，上线三个月后一定因长尾抖动返工。

<a id="answer-4"></a>

### 2.4 增量更新与删除的真实代价是什么？

**插入不是免费追加，删除也不是真的删除：HNSW 的删除是墓碑（tombstone），代价会在查询侧慢慢显形。**

插入一个点的流程是：从顶层贪心找到它的位置，在每一层用 `ef_construction` 个候选选出 `M` 个邻居，然后**双向**连边。关键在双向：如果某个邻居已经满了（边数到上限），就要触发启发式裁剪（heuristic neighbor selection），把它的边集重新挑一遍。这个裁剪可能剪掉一条对别的区域很重要的"桥"，于是**插入会改变已有区域的连通性**，进而影响后续查询的召回。所以高频写入的索引，召回率会随时间缓慢漂移——不是因为数据变了，是因为图被改写了。

删除更麻烦。图索引没法安全地摘掉节点：邻居只通过它到达另一片区域，删掉就断路。所以主流实现是打删除标记、查询时跳过，但边还在、内存还在。后果三个：内存不释放；搜索要多走"死节点"才凑够候选，延迟上升；墓碑积累到一定比例后召回下降。

于是必须定期 compact（重建或合并段），而它是 CPU 与 IO 双高的后台任务，通常只能限速跑。

更新等于删 + 插，所以"每天全量重刷一遍 embedding"是最贵的操作——它会把整个图重写一遍。更常见的做法是**版本化 + 别名切换**：新索引在后台建好、评测通过后，把读写别名指过去，旧索引延迟下线。这样"更新"变成了一次原子切换，代价是双倍内存（切换窗口内）。

量化索引还有一层代价：PQ 的码本（以及 int8 的 scale/zero-point）要**用样本训练**。分布漂移（新业务线、新文档类型、换语言）之后码本与新数据不匹配，召回下降但不报错。所以"码本重训"必须排进例行维护，而不是建库时做一次。

所以工程上：**把"删除率"和"更新频率"当成选型的一等指标**。读多写少、删除少，HNSW 最舒服；每天大批量替换，就该考虑分代段 + 别名切换，或者退回 IVF 这类重建成本低的索引。

<a id="part-3"></a>

## 3. 最小可复现实验

实验只做索引行为这一半——内存与图上浮的算法在 2.3 已给出，这里不再重复。用纯 numpy 复现"过滤如何打崩图搜索"，不依赖任何向量库；规模缩到 3000 点 × 32 维，为的是单机秒级跑完，结论按比例读。mock 模拟的是**索引层**：单层 NSW 图（相当于 HNSW 的 0 层）+ 暴力真值。

```python
import numpy as np, time, heapq
rng = np.random.default_rng(7)

N, D, K, Q = 3000, 32, 10, 40
X = rng.standard_normal((N, D)).astype(np.float32)
X /= np.linalg.norm(X, axis=1, keepdims=True)
Qv = rng.standard_normal((Q, D)).astype(np.float32)
Qv /= np.linalg.norm(Qv, axis=1, keepdims=True)

M = 12                                   # 每点邻居数，对应 HNSW 的 M
sim = X @ X.T
np.fill_diagonal(sim, -2)
adj = [set(r.tolist()) for r in np.argsort(-sim, axis=1)[:, :M]]
for i in range(N):                       # 补 2 条长边：模拟上层长链接，保证单层图连通
    for _ in range(2):
        j = int(rng.integers(N))
        if j != i:
            adj[i].add(j); adj[j].add(i)
```

搜索用标准束搜索：候选堆按距离弹出，只有比"当前第 ef 名"更近的邻居才入堆。`allowed` 为 `None` 时不带过滤，否则只在合法集合内走——这就是"先过滤"的实现。这里有个最常见的实现 bug：堆里只存距离不存节点 id，弹出来之后不知道从谁往下走；下面把 `(负距离, 节点)` 一起压栈。

```python
def search(sc, ef=64, allowed=None):
    entry = 0 if (allowed is None or 0 in allowed) else next(iter(allowed))
    best = [(float(sc[entry]), entry)]
    cand = [(-float(sc[entry]), entry)]
    seen = {entry}
    while cand:
        negd, u = heapq.heappop(cand)
        if len(best) >= ef and -negd < best[0][0]:
            break
        for v in adj[u]:
            if v in seen or (allowed is not None and v not in allowed):
                continue
            seen.add(v)
            dv = float(sc[v])
            if len(best) < ef or dv > best[0][0]:
                heapq.heappush(best, (dv, v))
                if len(best) > ef:
                    heapq.heappop(best)
                heapq.heappush(cand, (-dv, v))
    return [v for _, v in sorted(best, key=lambda t: -t[0])]
```

四种策略并行对比：不过滤（基线）、先过滤（图内遍历）、后过滤（先取 top-64 再筛）、后过滤 + 过采样 20 倍。真值用"过滤子集上的精确 top-10"。

```python
def run(sel, mode, ef=64, over=20):
    recs, t0 = [], time.perf_counter()
    for qi in range(Q):
        sc = X @ Qv[qi]
        idx = np.fromiter((int(x) for x in rng.choice(N, max(3, int(N * sel)), replace=False)), dtype=int)
        keep, gt = set(idx.tolist()), None
        gt = idx[np.argsort(-sc[idx])[:K]].tolist()
        if mode == "none":   got = search(sc, ef)[:K]
        elif mode == "pre":  got = search(sc, ef, keep)[:K]
        elif mode == "post": got = [i for i in search(sc, ef) if i in keep][:K]
        elif mode == "over": got = [i for i in search(sc, ef * over) if i in keep][:K]
        elif mode == "exact": got = gt
        recs.append(len(set(got[:K]) & set(gt)) / K)
    return float(np.mean(recs)), (time.perf_counter() - t0) / Q * 1000
```

最后是驱动循环：四种策略 × 三档选择性，真值取"过滤子集上的精确 top-10"。

```python
print(f"{'策略':<16}{'sel':>7}{'recall':>9}{'ms':>8}")
rows = [("不过滤（基线）", 1.0, "none", 64, 1)]
for sel in (0.20, 0.05, 0.01):
    rows += [("先过滤：图内", sel, "pre", 64, 1), ("后过滤：top-64", sel, "post", 64, 1),
             ("后过滤+过采样×20", sel, "over", 64, 20), ("过滤后精确扫描", sel, "exact", 0, 1)]
for label, sel, mode, ef, over in rows:
    r, t = run(sel, mode, ef, over)
    print(f"{label:<16}{sel * 100:>6.1f}%{r:>9.3f}{t:>8.3f}")
```

跑出来的结果（单机 CPU；recall 与命中条数是确定性的，毫秒数每次跑会略有浮动）：

```text
策略                  sel   recall      ms
不过滤（基线）          100.0%    0.900   0.786
先过滤：图内            20.0%    0.547   0.286
后过滤：top-64        20.0%    0.805   0.342
后过滤+过采样×20        20.0%    1.000   2.705
过滤后精确扫描           20.0%    1.000   0.130
先过滤：图内             5.0%    0.022   0.060
后过滤：top-64         5.0%    0.330   0.285
后过滤+过采样×20         5.0%    1.000   2.606
过滤后精确扫描            5.0%    1.000   0.054
先过滤：图内             1.0%    0.043   0.034
后过滤：top-64         1.0%    0.060   0.242
后过滤+过采样×20         1.0%    0.993   2.725
过滤后精确扫描            1.0%    1.000   0.030
```

从输出能读出四件事。第一，**先过滤是按选择性崩塌的**：20% 时还有 0.547，5% 掉到 0.022，1% 是 0.043——不是缓慢退化，是断崖。原因就是 2.2 说的连通性：合法邻居太少，束搜索几跳就"收敛"，而且它不知道自己收敛错了。

第二，**后过滤是渐变的，但同样不可用**：0.805 → 0.330 → 0.060，几乎与选择性成正比。这正是 k 缩水的数学：top-64 乘上 1% 只剩 0.64 条。

第三，**过采样能救召回，但代价写得很清楚**：recall 到 1.000，单查询从 0.24ms 涨到 2.7ms，是过滤精确扫描的约 90 倍。在 1000 万条规模上这个比例大致保留——这就是场景里 P99 从 12ms 涨到 180ms 的来源。

第四，**在强过滤下，暴力扫描又快又准**：1% 选择性时精确扫描 0.030ms 拿到 1.000 召回。这条反直觉但有普适性：过滤后 10 万条以内的子集，一次矩阵乘法的成本远低于图遍历的开销。生产里"强过滤直接走暴力"是标配，不是降级方案。

<a id="part-4"></a>

## 4. 生产实现

生产的检索层要解决四件事：估选择性、选策略、可切换、可审计。下面按调用顺序给骨架，省略了连接池与序列化。

第一段，选择性估算。没有统计就只能拍脑袋，拍错的代价是延迟违约。用元数据的近似统计（每个字段的取值分布 + HyperLogLog 估基数），查询时把各条件的选择性相乘：

```python
def estimate_selectivity(filters, stats):
    sel = 1.0
    for f in filters:                       # f = {"field":..,"op":..,"value":..}
        s = stats.get(f["field"])
        if s is None:
            return None                     # 没有统计 → 交给迭代扩展兜底
        sel *= s.eq_ratio(f["value"]) if f["op"] == "eq" else s.range_ratio(f)
    return max(sel, 0.0)
```

不写这一步会怎样：所有查询都走同一条路径。要么全局 over-fetch（高选择性查询白白多算 20 倍），要么全局内联过滤（强过滤查询静默返回 2 条）。两种都表现为"偶发不准"，而且都不报错。

第二段，策略路由。三个区间，各自的参数要可配、可灰度：

```python
def plan(q, sel, cfg):
    if sel is None:
        return {"mode": "iterative", "ef": cfg.ef, "max_scan": cfg.max_scan}
    if sel < cfg.bruteforce_below:          # 经验值 0.01
        return {"mode": "exact_on_filter", "limit": cfg.exact_cap}
    if sel < cfg.inline_above:              # 经验值 0.10
        return {"mode": "iterative", "ef": int(cfg.ef / max(sel, 1e-4)), "max_scan": cfg.max_scan}
    return {"mode": "inline", "ef": cfg.ef}
```

不写 `max_scan` 会怎样：迭代扩展在"过滤条件几乎命中不了任何点"时会一直扩展下去，单查询把整个图走一遍，表现为 P99 偶发 1–2 秒，且只在脏数据（比如某租户的文档全被删了但索引没清）时出现——最难复现的那类故障。

第三段，索引生命周期。别名切换 + 双写，是"更新"唯一安全的方式：

```python
def publish(new_index, alias, eval_report):
    assert eval_report["recall_at_10"] >= 0.90, "评测不达标，禁止切换"
    assert eval_report["p99_ms"] <= 50, "延迟不达标，禁止切换"
    store.set_alias(alias, new_index)       # 原子切换
    store.keep_previous(alias, ttl_hours=24)  # 保留旧索引以便回滚
```

不写这一步（直接原地 upsert）会怎样：图在写入过程中被持续改写，召回率缓慢漂移；出问题时你既没有旧版本可回滚，也无法回答"昨天的召回是多少"——因为索引已经变了。

第四段，幂等写入与结果裁剪。chunk 的幂等键是 `(doc_id, chunk_index, content_hash)`，三者任一变化都要重建该 chunk 的向量；返回时只带必要字段：

```python
def upsert(chunks, embed_model, idx_version):
    for c in chunks:
        key = f"{c.doc_id}:{c.chunk_index}:{c.content_hash}"
        vec = embed(c.text, model=embed_model)
        store.upsert(id=key, vector=vec, payload={
            "doc_id": c.doc_id, "tenant_id": c.tenant_id, "doc_type": c.doc_type,
            "effective_from": c.effective_from, "idx_version": idx_version})
```

不写 `content_hash` 会怎样：文档改了一个字，你无法判断哪些 chunk 需要重算，只能全量重刷——那就是 2.4 里最贵的操作。不在 payload 里写 `idx_version` 会怎样：新旧两套 embedding 混在一个索引里，余弦相似度在两个语义空间之间计算，结果接近随机，而且**不报错**。

最后是审计与限流。每次检索记 `query / filter / selectivity 估计值 / 扫描数 / ef / 命中数 / 延迟 / index_version`。按租户令牌桶限流：检索开销与查询长度、过滤强度强相关，全局一把锁会让一个坏租户拖垮所有人。

<a id="part-5"></a>

## 5. 边界与失效

**强过滤（按单份合同、单条工单查）**

**失效原因**　选择性低于 0.01% 时图遍历无意义，迭代扩展也救不了延迟

**替代做法**　该字段直接做主键/KV 查询，或按文档分区；向量只在候选内做语义排序

---

**多租户共享一个大索引**

**失效原因**　租户数据互相影响召回与资源，A 租户的批量导入会抬高 B 的 P99

**替代做法**　租户数少→collection per tenant；租户多→partition key；跨租户检索需显式设计

---

**需要与业务数据强一致（删除即不可见）**

**失效原因**　向量库不在业务事务里，删除是异步的，会出现"已删文档仍被召回"

**替代做法**　检索后按业务库回查状态过滤；或用 pgvector 与业务表同库同事务

---

**高频更新（每分钟改写 10%）**

**失效原因**　墓碑 + 重建跟不上，召回持续衰减；compact 抢 CPU 拉高 P99

**替代做法**　分代段（小段可写、大段只读）+ 后台合并；更新走别名切换

---

**换 embedding 模型**

**失效原因**　新旧向量在不同语义空间，混用等于随机；维度不同甚至无法共存

**替代做法**　版本化字段 + 双写灰度 + 别名切换，评测通过再切

---

**内存不够，想放磁盘**

**失效原因**　磁盘图（DiskANN 类）能撑十亿级，但随机读放大，长尾变长

**替代做法**　冷热分层：热数据走内存 HNSW，冷数据走磁盘索引，接受 P99 抬到 200ms

这张表里最容易被低估的是第三行。向量库**不是数据库**：它没有跨系统事务，也没有"写入立即对所有读可见"的保证。凡是"删了就不能再被搜到"的需求，都必须在检索结果出来后加一次业务侧回查。

<a id="part-6"></a>

## 6. 方案对比

**典型 P99**

**HNSW 专用库（Milvus/Qdrant 等）**　最低（内存图）

**pgvector（Postgres 扩展）**　中（受 PG 连接与并发模型限制）

**Elasticsearch/OpenSearch kNN**　中（段合并期抖动）

**IVF-PQ + 对象存储**　较高（磁盘随机读）

---

**过滤能力**

**HNSW 专用库（Milvus/Qdrant 等）**　强，但需按选择性调策略

**pgvector（Postgres 扩展）**　强：SQL 优化器 + 事务

**Elasticsearch/OpenSearch kNN**　强：倒排索引是它的本行

**IVF-PQ + 对象存储**　弱，过滤常需先裁剪

---

**更新代价**

**HNSW 专用库（Milvus/Qdrant 等）**　中（墓碑 + 重建）

**pgvector（Postgres 扩展）**　低（行级更新，索引维护由 PG 管）

**Elasticsearch/OpenSearch kNN**　中（段合并）

**IVF-PQ + 对象存储**　高（重编码）

---

**一致性**

**HNSW 专用库（Milvus/Qdrant 等）**　最终一致

**pgvector（Postgres 扩展）**　**与业务表同事务**

**Elasticsearch/OpenSearch kNN**　近实时（refresh 间隔）

**IVF-PQ + 对象存储**　最终一致

---

**运维复杂度**

**HNSW 专用库（Milvus/Qdrant 等）**　高（独立集群、分片、扩缩容）

**pgvector（Postgres 扩展）**　低（复用现有 PG）

**Elasticsearch/OpenSearch kNN**　中（集群已有则低）

**IVF-PQ + 对象存储**　中

---

**成本**

**HNSW 专用库（Milvus/Qdrant 等）**　内存贵

**pgvector（Postgres 扩展）**　最省（复用现有实例）

**Elasticsearch/OpenSearch kNN**　中

**IVF-PQ + 对象存储**　存储便宜、算力贵

---

**适用规模**

**HNSW 专用库（Milvus/Qdrant 等）**　千万–十亿

**pgvector（Postgres 扩展）**　十万–千万（单表）

**Elasticsearch/OpenSearch kNN**　百万–亿

**IVF-PQ + 对象存储**　亿级以上

选型的判断句很短：**已有 Postgres、千万以内、要事务一致性，就选 pgvector，别自建集群；亿级且过滤选择性分布很宽，才值得上专用库；如果过滤才是主查询模式（先筛出几千条再语义排序），ES 的倒排 + kNN 更顺手。**

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：知道 HNSW 是图、IVF 是倒排、PQ 是量化，能说"牺牲精度换速度"，报得出项目用的库和规模。

**良好**：能算内存（条数 × 维度 × 字节数，再乘图上浮），说清 `M`/`ef_search` 与 `nlist`/`nprobe` 各影响什么；能指出过滤会让召回下降，并给出"先过滤断连通、后过滤 k 缩水"的解释；知道删除是墓碑。

**优秀**：把召回率当"选择性的函数"讲，给出按选择性分段的三条路径（暴力 / 迭代扩展 / 内联过滤），并解释强过滤下暴力为什么更快；指出内存带宽才是 QPS 的真瓶颈（也是 int8/PQ 提速的原因）；讲清更新策略（分代段 + 别名切换 + 版本化 payload）与"向量库不是数据库"的边界；最后指出换 embedding 模型必须全量重建，混用是静默错误。

**三个常见错答**：

- "HNSW 最好，直接上"——HNSW 的前提是无过滤、读多写少、内存充足；三个前提破一个，它的优势就变成负债。
- "千万级以下 MySQL 加个索引就能做向量检索"——关系库没有 ANN 索引，`ORDER BY 距离 LIMIT 10` 是每行算一次，百万级就不可用；但反过来说，十万级用 pgvector 或内存暴力完全够，不必上集群。
- "删除就删除，内存会释放"——图索引的删除是墓碑，内存不释放、边还在，查询要绕着走；不 compact 就会召回下降 + 延迟上升。

<a id="part-8"></a>

## 8. 延伸阅读

- Efficient and robust approximate nearest neighbor search using Hierarchical Navigable Small World graphs（HNSW 原始论文，`M`/`ef` 的语义与图构造细节）：<https://arxiv.org/abs/1603.09320>
- Product Quantization for Nearest Neighbor Search（PQ/ADC 的出处，理解压缩比与精度损失）：<https://ieeexplore.ieee.org/document/5432202>
- ACORN: Performant and Predicate-Agnostic Search Over Vector Embeddings and Structured Data（过滤与图遍历结合的代表工作）：<https://arxiv.org/abs/2403.04871>
- pgvector README（HNSW/IVF 参数、迭代式索引扫描的开关与默认值，以仓库 README 为准）：<https://github.com/pgvector/pgvector>
- DiskANN（单机十亿级磁盘索引，冷热分层的参照实现）：<https://github.com/microsoft/DiskANN>
- ANN Benchmarks（不同数据集上召回-延迟曲线的公开基准，选型时先看曲线形状再看绝对数字）：<https://github.com/erikbern/ann-benchmarks>
- Milvus 文档（Partition Key 与标量索引的设计，多租户隔离的参考做法）：<https://milvus.io/docs>
- Qdrant 文档（payload 索引与过滤检索的执行方式）：<https://qdrant.tech/documentation/concepts/filtering/>
