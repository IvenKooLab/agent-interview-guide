# 01 Transformer 与 Attention

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> 上下文从 8K 扩到 128K 时，显存和延迟的涨幅远超 16 倍——因为注意力机制里同时藏着两个"平方"：注意力分数矩阵是 n×n，而生成阶段的累计读取量也是 n²。
>
> 大部分线上事故不是"模型不会算"，而是工程师把这条曲线当成了线性曲线去做容量规划：按 8K 的 batch 推 128K 的配置，OOM 是必然的。

**读完能回答**

- QKV 到底在算什么、为什么除以 √d
- 为什么复杂度是 O(n²)，n 多大时它超过 MLP
- 多头在并行什么、为什么头数不能随便加
- FlashAttention 优化了什么、没优化什么

<a id="part-1"></a>

## 1. 一个真实场景

某团队的文档问答服务原本限制输入 8K token，单卡 80G 上 batch 开到 32，
P99 首 token 延迟 900ms，一切正常。产品要求支持"整本标准操作手册提问"，
把上限提到 128K。上线后监控出现三个症状：显存使用率从 62% 直接顶到 99% 并触发 OOM
Killer；单请求 prefill 延迟从 0.9s 涨到 21s；吞吐从 40 req/s 掉到
1.2 req/s。SRE 的第一反应是"并发没限住"，于是把并发从 32 降到 4——显存确实不炸
了，但吞吐掉到 1.5 req/s，等于把服务打回不可用状态。

trace 里能看清真正的原因。一个 128K 输入的请求，prefill 阶段的注意力分数矩阵形状
是 `[batch, heads, 131072, 131072]`——单头单样本就是 171 亿个
元素，fp16 下 32GB。即使框架用了分块计算不真存这个矩阵，计算量本身也没变：
注意力部分的 FLOPs 从 8K 时的 `4·L·n·d` 变成 128K 时的 16 倍每
token、总计 256 倍。排障时最误导人的一点是"GPU 利用率只有 35%"，
让人以为是调度问题，实际上是显存带宽被打满、SM 在等数据。

这篇要解决的就是它：把注意力这一步的计算、显存、IO 三笔账分别算清楚，你才能在容量规划时说出"
128K 需要几张卡、batch 只能开几"，而不是靠试。

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 QKV 到底在算什么，为什么内积就代表"相关"？

**一句话：注意力是一次可微的软查表——用 query 去和所有 key 做内积得到匹配分数，softmax 把分数变成权重，再用权重对所有 value 加权求和。**

先看形状。输入 `X` 是 `[n, d_model]`，三个投影矩阵 `W_Q`、`W_K`、
`W_V` 各自是 `[d_model, d_head]`，于是 `Q = X·W_Q` 得到
`[n, d_head]`。第 i 个 token 的查询向量 `q_i` 与第 j 个 token
的键向量 `k_j` 做内积，得到一个标量分数。这个分数不是"语义相似度"这种玄学概念，
而是一个**双线性型**：`q_i·k_j = x_iᵀ W_Q W_Kᵀ x_j`。
中间那个 `W_Q W_Kᵀ` 是模型学出来的度量矩阵，它一般不对称，所以"i 关注 j"和"j 关
注 i"的分数本来就可以不同。理解这一点很重要：如果你把注意力当成余弦相似度，
就会错误地以为注意力矩阵应该对称，进而误判某些可视化结果。

softmax 沿 key 维度做归一化，使每一行的权重非负且和为 1。这一步决定了注意力的表达能力
边界：输出 `o_i = Σ_j P_ij v_j` 是 value 向量的**凸组合**，
只能落在所有 `v_j` 张成的凸包内部。换句话说，注意力只能"按比例混合已有的信息"，
不能凭空造出训练时没出现过的表示——这正是它在需要精确算术、需要严格复制长字符串时会失效的结构性原因
。工程上你看到模型抄错一个 16 位订单号，往往不是"没注意"，而是它把若干个相似 token 的
value 混合了。

再看那个除号。假设 `q` 和 `k` 的每个分量独立、均值 0、方差 1，
那么内积是 d 个独立乘积之和，每个乘积的方差是 1，于是内积的方差是 d、标准差是 √d。
维度越高，logits 的绝对值越大，softmax 越接近 one-hot。
one-hot 的 softmax 有两个后果：梯度接近 0（训练不动），以及 fp16 下
`exp` 直接溢出。除以 `√d_head` 把方差拉回 1，logits 落在 softmax
的"线性区"。注意分母是**每个头的维度** `d_head`，不是 `d_model`——这是面试
里最常见的口误，32 头、d_model=4096 时 `d_head=128`，两者差 32 倍，
缩放系数差 5.6 倍，数值行为完全不同。

所以工程上：任何自己手写注意力（自定义 kernel、自定义推理框架、教学实现）的地方，
第一步就是检查缩放因子用的是不是 `d_head`，第二步是检查 softmax 是否在 fp32
里做。

<a id="answer-2"></a>

### 2.2 为什么复杂度是 O(n²)，n 多大时它真的成为瓶颈？

**一句话：因为要构造 n×n 的分数矩阵，时间和显存都随序列长度平方增长；但因为 MLP 是 O(n·d²)，在 n 超过约 4 倍 d_model 之前，注意力其实还不是主要开销。**

推导只需要数乘法。单个头、单层：`Q·Kᵀ` 是 `[n,d]×[d,n]`，
输出 `n²` 个元素，每个元素 d 次乘加，共 `n²d` 次 MAC；softmax 在
`n²` 个元素上做，约 `4n²` 次标量运算；`P·V` 再把 `n²` 个权重乘回 d 维，
又是 `n²d`。合计约 `2n²d` MAC，换成 FLOPs（一次 MAC 算两次）
是 `4n²d`。h 个头合并起来是 `4n²·(h·d_head) = 4n²·d_model`，
L 层再乘 L。显存侧更直接：如果不做分块，分数矩阵就是 `b·h·n²` 个元素，
`n=128K`、`h=32` 时单样本 5.5×10¹¹ 个元素，任何显存都放不下——这就是必须做
分块（tiling）的原因，不是优化，是可行性问题。

生成阶段还有第二个平方。自回归解码第 t 步时，新的 query 要和 t 个历史 key 做内积，
单步成本 `4·t·d_model`。从 t=1 加到 t=n，总成本 `2n²d_model·L`
——和 prefill 同阶。所以"生成 128K 和生成 8K"的注意力计算量差
`(128/8)² = 256` 倍，而不是 16 倍。这句话可以直接放进容量评审：
长上下文不是"多花一点"，是"多花两个数量级"。

但注意力不是唯一开销。每层还有一个 MLP，参数量约 `8d_model²`（升维 4 倍再降回），
每 token 的 FLOPs 约 `16d_model²`，与序列长度**线性**相关。
把两者相等：`4n·d_model = 16d_model²`，得到 `n = 4·d_model`
。d_model=4096 时这个交叉点在 16384 token 左右。这个估算解释了为什么 8K
时代大家不太关心注意力优化（MLP 才是大头），而 32K 之后所有推理框架都在做注意力
kernel——曲线的斜率变了。

所以工程上：做容量规划时分两段算，n < 4·d_model 时按参数量估算力，
n > 4·d_model 时按 n² 估算力和带宽，两段用不同的扩容策略。

<a id="answer-3"></a>

### 2.3 多头到底在并行什么，头数越多表达能力越强吗？

**一句话：多头把 d_model 切成 h 个低维子空间，每个子空间独立学一套"度量矩阵"，最后拼接再用 W_O 混合；它增加的是结构多样性，不是参数量，也不是并行度。**

标准实现里，每个头有自己的 `W_Q^i`、`W_K^i`、`W_V^i`，
维度都是 `[d_model, d_head]`，`d_head = d_model/h`。参数量：
`3·h·d_model·d_head = 3·d_model²`，加上输出投影 `W_O` 的
`d_model²`，共 `4d_model²`——**与 h 无关**。也就是说，
1 个头和 32 个头的参数量完全一样。多头不是"多几套参数"，而是给 QK 双线性型加了一个块对角
约束：单头时 `W_Q W_Kᵀ` 是满秩的 `d_model×d_model` 矩阵；
多头时它被限制成 h 个 `d_head×d_head` 块的直和（在拼接基下），
再被 `W_O` 混合一次。约束更强，但每个块可以 specialize。

"子空间假设"的实证来自可解释性研究：不同头确实会分化出不同功能，有的头专门看前一个 token（
previous-token head），有的头实现" induction"——如果上文出现过
`A ... B`，那么再次看到 `A` 时把注意力放到 `B` 上。后者是 in-context
learning 和"照抄格式"的机制基础，也解释了为什么 few-shot 示例的顺序会影响输出。
这一点对做 prompt 工程的人有直接价值：示例的排列不是中性的。

头数不能随便加，原因也在参数守恒里。h 翻倍，`d_head` 减半，每个头的表示维度变窄，
能编码的"模式"变粗。经验上 `d_head` 落在 64–128 之间比较稳，
这也是为什么 d_model=4096 的模型普遍用 32 头（4096/32=128）。
更硬的证据是头剪枝实验（Michel et al., 2019）：在很多层里，
删掉大部分头对精度影响很小，说明头之间存在大量冗余，表达能力并不随头数线性增长。工程含义是：
**不要指望通过加头来提升长上下文能力**，那是数据和位置编码的问题。

所以工程上：读模型 config 时关注 `num_attention_heads` 与
`num_key_value_heads` 的比值，它决定 KV cache 大小（见 02、
04 篇），而不是关注"头多所以强"。

<a id="answer-4"></a>

### 2.4 FlashAttention 优化了什么，没优化什么？

**一句话：它优化的是 HBM 与 SRAM 之间的数据搬运量，把 n² 次显存读写压到接近 O(n)；它没有把 O(n²) 的计算变成 O(n)，也没有减少 KV cache。**

先看标准实现的内存轨迹。`S = QKᵀ` 算出来要写回 HBM（n² 个元素），
softmax 要把它读回来、算完再写回（又一轮 n² 读写），最后 `P·V` 再读一次。
以第 3 节的实测为例，`b=8, h=8, n=2048, fp32` 的分数矩阵是 1024MB
，一轮"写+读+写+读"就是 4GB 的 HBM 流量，而这只是单层单次前向。
GPU 的算力（~300 TFLOPS 级）远大于带宽（~2–3 TB/s 级），
所以这类 kernel 的瓶颈从来不是 FLOPs，而是"算一个数要搬几次"。

FlashAttention 的做法是把 Q 按行切成 `B_r` 的块，K/V 按列切成
`B_c` 的块，块大小选到能塞进 SRAM（片上约 100–200KB 级），
在片上算完一个块的分数、用 online softmax 增量更新"运行最大值 m 和运行分母 l"
，然后立刻乘 V 累加，**从不把完整的 n×n 矩阵写回 HBM**。online softmax
的关键恒等式是：新块的贡献可以按 `exp(m_old - m_new)` 重新缩放后并入旧的累加器
，因此结果与全局 softmax 完全等价——它是精确算法，不是近似。HBM 访问量从
`Θ(n²)` 降到 `Θ(n²d²/M)`（M 为 SRAM 大小），在 d=128、
M≈100KB 量级下相当于降一到两个数量级。

```mermaid
flowchart LR
    subgraph HBM["HBM（大、慢，~2TB/s）"]
        Q["Q  n x d"]
        K["K  n x d"]
        V["V  n x d"]
        O["O  n x d"]
    end
    subgraph SRAM["SRAM（小、快，百 KB 级）"]
        T["一个 Br x Bc tile<br/>+ running max m / running sum l"]
    end
    Q --> T
    K --> T
    V --> T
    T --> O
    T -. "不再写回 n x n" .-> HBM
```

没优化的部分必须说清楚，否则会得出错误结论。第一，FLOPs 一点没少，仍是 `4n²d`，
所以"128K 上下文很慢"这件事 FlashAttention 只缓解不解决；
真正的算力账要靠稀疏注意力、滑窗、或者干脆不上全量上下文。第二，它不减少 KV cache 的显存占
用——那是 02 篇的主题，靠 GQA 和分页解决。第三，decode 阶段收益有限：
decode 时 query 只有 1 行，n×n 矩阵根本不存在，瓶颈变成"每步把整个 KV
cache 从 HBM 读一遍"，那是带宽问题，需要的是 PagedAttention /
FlashDecoding 这类把 KV 读取切分到多个 SM 的方案。

所以工程上：看到"用了 FlashAttention 所以长上下文便宜"这种说法要立刻反驳——它省的
是 IO 和显存峰值，不是算力。

<a id="part-3"></a>

## 3. 最小可复现实验

两个实验：A 验证 n² 的时间与显存曲线；B 验证 √d 缩放的必要性（含 fp16 溢出）。
都用 numpy，不需要 GPU。

```python
# exp_attention.py
import numpy as np, time

def attention(Q, K, V, causal=False):
    d = Q.shape[-1]
    S = Q @ K.transpose(0, 1, 3, 2) / np.sqrt(d)      # [B,H,n,n]
    if causal:
        n = S.shape[-1]
        S = np.where(np.triu(np.ones((n, n), bool), 1), -np.inf, S)
    S = S - S.max(-1, keepdims=True)                   # 数值稳定：减最大值
    P = np.exp(S)
    P /= P.sum(-1, keepdims=True)
    return P @ V

rng = np.random.default_rng(0)
B, H, d = 8, 8, 64
print(f"{'n':>5} {'time(ms)':>9} {'score_MB':>9} {'us/n^2':>8}")
for n in (128, 512, 1024, 2048):
    Q, K, V = (rng.standard_normal((B, H, n, d), dtype=np.float32) for _ in range(3))
    attention(Q, K, V)                                  # 预热
    t0 = time.perf_counter()
    for _ in range(5):
        attention(Q, K, V)
    t = (time.perf_counter() - t0) / 5 * 1000
    mb = B * H * n * n * 4 / 2**20
    print(f"{n:5d} {t:9.2f} {mb:9.1f} {t * 1000 / n**2:8.3f}")
```

在一台普通笔记本（CPU、float32、numpy 2.x）上的实测输出：

```
    n  time(ms)  score_MB    us/n^2
  128      8.25       4.0     0.504
  512    198.22      64.0     0.756
 1024    712.18     256.0     0.679
 2048   2041.05    1024.0     0.487
```

怎么读这张表。第一列到第二列：n 从 512 到 2048 是 4 倍，耗时从 198ms 到
2041ms 是 10.3 倍；看起来不到 16 倍，但最后一列"每 n² 的微秒数"基本恒定在
0.5–0.76 之间——这正是 O(n²) 的签名，波动来自缓存命中率（n=128 时 4MB 还
能进 L3，n=2048 时 1GB 完全落在主存）。第三列是硬约束：每翻倍 4 倍，
因为 `n²` 就是 16 倍。2048 时单层单次前向就要 1GB 中间矩阵；换成 32 头、
batch 8、32 层，如果框架老老实实materialize，峰值是
`32×8×1024MB ≈ 256GB`。这就是"必须分块"的量化理由。

```python
# exp_scaling.py
import numpy as np
rng = np.random.default_rng(1)

def softmax(x):
    x = x - x.max(-1, keepdims=True)
    e = np.exp(x)
    return e / e.sum(-1, keepdims=True)

print(f"{'d':>5} {'std(q.k)':>9} {'std/sqrt(d)':>12} {'maxP_unscaled':>14} {'maxP_scaled':>12}")
for d in (8, 64, 256, 1024):
    q = rng.standard_normal((20000, d)); k = rng.standard_normal((20000, d))
    s = (q * k).sum(-1)
    L = s[:200 * 100].reshape(200, 100)          # 200 行 x 100 个候选
    pu = softmax(L).max(-1).mean()
    ps = softmax(L / np.sqrt(d)).max(-1).mean()
    print(f"{d:5d} {s.std():9.2f} {s.std()/np.sqrt(d):12.3f} {pu:14.4f} {ps:12.4f}")

for d in (64, 1024):                              # fp16 溢出演示
    q = rng.standard_normal((1, 1, 64, d)).astype(np.float16)
    k = rng.standard_normal((1, 1, 64, d)).astype(np.float16)
    s = q @ k.transpose(0, 1, 3, 2)               # 不缩放
    e = np.exp(s.astype(np.float16))
    print(f"d={d}: logits 范围 [{float(s.min()):.1f}, {float(s.max()):.1f}], "
          f"fp16 exp 溢出 {int(np.isinf(e).sum())}/{e.size}")
```

输出：

```
    d  std(q.k)  std/sqrt(d)  maxP_unscaled  maxP_scaled
    8      2.82        0.997         0.5281       0.1162
   64      7.98        0.997         0.7816       0.0811
  256     15.96        0.998         0.9021       0.0800
 1024     32.04        1.001         0.9355       0.0826
d=64: logits 范围 [-27.4, 27.3], fp16 exp 溢出 344/4096
d=1024: logits 范围 [-115.8, 113.0], fp16 exp 溢出 1466/4096
```

结论有三条。第一，`std(q·k)` 精确地按 `√d` 增长，`std/√d` 稳定在 1.0
左右，这就是缩放因子的理论依据，实测与推导吻合。第二，不缩放时最大注意力概率随维度上升（0.53 →
0.94），softmax 越来越像 one-hot，梯度被压平；缩放后稳定在 0.08 左右。
第三（最实用的一条），fp16 下 `exp` 的溢出是真实发生的：d=1024 时 4096 个元
素里 1466 个变成 `inf`，随后 `inf/inf` 得到 `NaN`，
整个 batch 的输出全废。这解释了为什么很多推理框架会强制把 softmax 的归约放到
fp32——不是保守，是必须。

<a id="part-4"></a>

## 4. 生产实现

下面是"最小但正确"的注意力前向，重点标注三个数值稳定性与掩码的坑。真实推理走
`torch.nn.functional.scaled_dot_product_attention`
（SDPA），它会自动选 Flash / Memory-Efficient / Math 后端，
但**语义必须和这段等价**，否则换后端时结果会漂移。

```python
import numpy as np

NEG = -1e9   # 不要用 -inf：整行被 mask 时会产生 NaN

def attention_forward(Q, K, V, key_mask=None, causal=False, scale=None):
    """Q:[b,h,n,d] K/V:[b,h,m,d] 返回 [b,h,n,d]。
    key_mask:[b,m] bool，True 表示有效 token。"""
    d = Q.shape[-1]
    scale = scale or 1.0 / np.sqrt(d)          # 坑 1：必须用 d_head
    S = (Q @ K.transpose(0, 1, 3, 2)) * scale   # [b,h,n,m]

    if causal:
        n, m = S.shape[-2], S.shape[-1]
        S = np.where(np.triu(np.ones((n, m), bool), k=m - n + 1), NEG, S)

    if key_mask is not None:                    # 坑 2：mask 要在 softmax 之前加
        S = np.where(key_mask[:, None, None, :], S, NEG)

    S = S - S.max(-1, keepdims=True)            # 坑 3：先减最大值再 exp
    P = np.exp(S.astype(np.float32))            # 归约在 fp32 里做
    denom = P.sum(-1, keepdims=True)
    P = P / np.maximum(denom, 1e-9)             # 全 mask 行兜底
    return (P.astype(V.dtype) @ V)
```

坑 1，缩放用 `d_head`：如果用 `d_model`，32 头模型的实际缩放系数会偏小
5.6 倍，logits 方差大 32 倍，训练时 loss 抖动、推理时 fp16 溢出，
而现象是"偶发 NaN"，极难定位。

坑 2，mask 必须在 softmax **之前**以加法方式加入（`-1e9`），
不能 softmax 之后乘 0 再重新归一化。后者看起来等价，实际在 batch 内变长
padding 时会让分母包含本应排除的项，导致同一个请求在不同 batch 组合下输出不同——这就
是"离线评测正常、线上结果漂移"的常见根因。

坑 3，`-inf` 与全 mask 行。左 padding 时如果某个 query 位置之前没有任
何有效 token，整行都是 `-inf`，`max` 得 `-inf`，
`-inf - (-inf)` 是 `NaN`，一路污染整个 batch。用 `-1e9` 并在分母
上取 `max(denom, eps)` 是工程上的标准兜底；
`torch.finfo(dtype).min` 也是常见写法，但同样需要分母兜底。

```python
# PyTorch 生产写法（语义等价，走融合 kernel）
import torch, torch.nn.functional as F

def attn_torch(q, k, v, key_mask=None, causal=True):
    # q,k,v: [b, h, n, d]  fp16/bf16
    attn_mask = None
    if key_mask is not None:
        attn_mask = torch.zeros(key_mask.shape, dtype=q.dtype, device=q.device)
        attn_mask.masked_fill_(~key_mask, torch.finfo(q.dtype).min)
        attn_mask = attn_mask[:, None, None, :]
    return F.scaled_dot_product_attention(
        q, k, v, attn_mask=attn_mask, is_causal=causal,
        scale=1.0 / q.shape[-1] ** 0.5)
```

不写 `scale` 显式参数、依赖默认值也可以，但一旦你换了自己的 kernel 或做了
QK-norm（Qwen 系模型在 QK 上做 RMSNorm），缩放语义就变了，必须显式对齐，
否则和训练时的数值分布不一致。

还有一段工程上必须有的"结果裁剪与限流"，它不属于注意力本身，但决定了长上下文请求会不会把整个服务拖
垮：prefill 的 token 数要单独计量、单独限流（因为它的成本是 decode 的 n 倍
），超长请求走独立的队列和超时。不写这段的后果是：一个 128K 的请求排在队列头部，
后面 200 个短请求一起等 20 秒，P99 直接爆表。

<a id="part-5"></a>

## 5. 边界与失效

**128K 上下文 + batch 8**

**失效原因**　瓶颈不是注意力 FLOPs 而是 KV cache 显存与带宽，FlashAttention 完全不解决

**替代做法**　GQA/MQA 降 KV 头数 + PagedAttention 分页 + prefix cache

---

**短请求高并发（n<512）**

**失效原因**　注意力计算占比很小，kernel launch 与调度开销才是主因

**替代做法**　continuous batching、CUDA graph、把多个短请求拼成一个 batch

---

**需要"注意力权重即解释"的合规场景**

**失效原因**　注意力权重与梯度重要性相关性很弱，高权重不等于因果贡献

**替代做法**　梯度×输入、消融、或直接给检索引用（RAG 的 citation）

---

**超长文档问答但只有少数段落相关**

**失效原因**　全注意力把 n² 花在与问题无关的 token 上

**替代做法**　先检索再拼上下文（RAG）、滑窗 + 全局 token、稀疏注意力

---

**训练时把 seq 从 4K 拉到 32K**

**失效原因**　显存峰值由激活值决定，不是参数；OOM 出现在 backward

**替代做法**　gradient checkpointing、序列并行、FlashAttention 的反向重算

---

**变长 batch 混排（有的 200 token 有的 8K）**

**失效原因**　按最长 padding 会把算力浪费 10 倍以上

**替代做法**　varlen 注意力（cu_seqlens 接口），按真实长度打包

最后一行值得展开：很多人以为 padding 只是浪费一点显存，实际上在 n² 的注意力里，
padding 是**按最长序列的平方**计费的。一个 batch 里 7 条 200 token、
1 条 8000 token，全部按 8000 算，浪费 40 倍算力。这也是 vLLM 这类框架坚
持"按 token 打包"而不是"按 batch padding"的原因。

<a id="part-6"></a>

## 6. 方案对比

**时间**

**标准注意力（materialize）**　O(n²d)

**FlashAttention**　O(n²d)，常数更小

**滑窗/稀疏注意力**　O(n·w·d)

**线性注意力**　O(n·d²)

---

**峰值显存**

**标准注意力（materialize）**　O(b·h·n²)

**FlashAttention**　O(b·h·n)

**滑窗/稀疏注意力**　O(b·h·n·w)

**线性注意力**　O(b·h·d)

---

**结果是否精确**

**标准注意力（materialize）**　精确

**FlashAttention**　精确（仅浮点误差）

**滑窗/稀疏注意力**　近似，丢远距离

**线性注意力**　近似，表达力受限

---

**实现复杂度**

**标准注意力（materialize）**　低（一行 matmul）

**FlashAttention**　中（需专用 kernel）

**滑窗/稀疏注意力**　中（需设计窗口与全局 token）

**线性注意力**　高，且训练不稳定

---

**典型失败模式**

**标准注意力（materialize）**　长序列 OOM

**FlashAttention**　不减少算力，长序列仍慢

**滑窗/稀疏注意力**　需要跨窗口的全局信息时答错

**线性注意力**　检索/复制类任务明显退化

---

**适用规模**

**标准注意力（materialize）**　<8K，教学/调试

**FlashAttention**　8K–128K 通用

**滑窗/稀疏注意力**　超长文档、流式日志

**线性注意力**　特定长序列（音频、基因）

选型上有个实用判据：如果 n < 4·d_model（7B 模型约 16K），注意力还不是主要成本，
直接上 FlashAttention 就够；如果 n 再大一个数量级，就必须引入"减少参与计算的
token 数"的手段（检索、滑窗、压缩），否则算力账算不平。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能说出 QKV 的含义、softmax 归一化、多头是"不同子空间"、复杂度 O(n²)、FlashAttention 是"更快的注意力"。这一档能把名词串起来，但数字都是背的。

**良好**：能推导 n² 的来源（n²d 的乘法计数），能说清除以 √d 是方差控制而非归一化，能指出 FlashAttention 不改变 FLOPs 只改变 IO，能说出多头参数量与头数无关。这一档说明你真的读过实现，不只是读过博客。

**优秀**：会把三笔账分开算——算力（4n²d 对比 MLP 的 16nd²，交叉点在 4d_model）、显存（b·h·n² 的中间矩阵）、带宽（decode 每步读整个 KV）；会指出长上下文的真实瓶颈在 KV cache 和调度而不是注意力；会给出数字（128K vs 8K 的注意力计算差 256 倍）；会主动提"精度上 softmax 必须 fp32 归约"这种只有踩过坑才知道的细节。

**常见错答一**："多头是为了并行计算，所以更快。" 错在因果倒置：头数不改变总 FLOPs，也不改变并行度（GPU 上 batch 和序列维度才是并行的来源）；多头增加的是每个头独立的度量矩阵这种结构约束。

**常见错答二**："FlashAttention 把 O(n²) 降到了 O(n)。" 错在把 IO 复杂度和计算复杂度混为一谈。它把 HBM 访问从 Θ(n²) 降到 Θ(n²d²/M)，FLOPs 一点没变，所以 128K 依然慢，只是不再 OOM。

**常见错答三**："除以 √d 是为了把数值归一化到 0 到 1。" 错在两点：softmax 的输出才归一化到 0–1，缩放作用在 logits 上；而且分母是 `d_head` 的平方根，不是 `d_model`。

<a id="part-8"></a>

## 8. 延伸阅读

- *Attention Is All You Need*（Vaswani et al., 2017）：https://arxiv.org/abs/1706.03762 —— 缩放点积注意力与多头的原始定义，第 3.2.1 节就是 √d 的那段说明。
- *FlashAttention: Fast and Memory-Efficient Exact Attention with IO-Awareness*（Dao et al., 2022）：https://arxiv.org/abs/2205.14135 —— 重点读第 3 节的 IO 复杂度分析和 online softmax 的递推式。
- *Are Sixteen Heads Really Better than One?*（Michel et al., 2019）：https://arxiv.org/abs/1905.10650 —— 头剪枝实验，"头数不等于表达能力"的实证。
- *Attention is not Explanation*（Jain & Wallace, 2019）：https://arxiv.org/abs/1907.10786 —— 解释为什么不能拿注意力权重当归因。
- PyTorch SDPA 文档：https://pytorch.org/docs/stable/generated/torch.nn.functional.scaled_dot_product_attention.html —— 后端选择与 mask 语义，注意 `is_causal` 与显式 mask 不能混用的限制。
- vLLM 的注意力算子实现：`vllm-project/vllm` 仓库中 `csrc/attention/` 目录（FlashAttention、FlashInfer、PagedAttention 的 C++/CUDA 入口），以及 `vllm/attention/layer.py`（后端选择逻辑）。
- *The Illustrated Transformer*（Jay Alammar）：https://jalammar.github.io/illustrated-transformer/ —— 形状与流程的直观图，适合面试前快速回忆。
