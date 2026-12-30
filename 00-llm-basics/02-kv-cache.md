# 02 KV Cache

[首页](../README.md) · [专题目录](README.md) · [244 题](../04-interview/questions/README.md)

[机制](#part-2) · [实验](#part-3) · [边界](#part-5) · [面试答法](#part-7)

> KV cache 不是"缓存加速"，它是"用显存换掉重复计算"的必然产物：自回归解码每一步都要看全部历史，历史 token 的 K/V 算过一次就再也不变，所以必须存下来。
>
> 代价是显存按 token 线性增长，且这批显存必须**在请求进入时就按最长可能长度预留**——于是它决定了你的 batch 上限，也决定了 24G 卡上 32B 模型到底能并发几个用户。

**读完能回答**

- 为什么只缓存 K/V 不缓存 Q
- 显存公式每一项的物理含义，一个 token 到底吃多少
- prefill 和 decode 为什么瓶颈完全不同
- PagedAttention 解决的是碎片还是别的东西

<a id="part-1"></a>

## 1. 一个真实场景

一台 24G 消费级卡（4090）上部署 32B 的 4-bit 量化模型，权重大约 17.5GB，
留给 KV cache 和激活的余量不到 6GB。按官方示例脚本启动，
`--max-model-len 4096`，为了"提高吞吐"把并发调到 8。
压测时第 8 个请求一进来，进程直接被 OOM Killer 干掉，日志最后一行是 CUDA 的
`out of memory`，报的分配大小是 128MB——注意，不是 8GB，是 128MB：
显存不是"一次要不够"，而是"最后一块拼图放不下"，前面 7 个请求已经把池子吃干。

调成 `--max-num-seqs 2` 之后服务能跑，但吞吐从 380 tok/s 掉到 105
tok/s，掉了将近 4 倍。产品侧的感受是"每个用户都变慢了 3 倍"，而监控上 GPU 利用率只
有 30% 出头，SM 大多数时间在等显存。运维的直觉是"加卡"，但他们算不清要加几张——因为不知道
8 并发到底需要多少显存，也不知道把 seq 从 4096 降到 2048 能换回多少并发。

trace 里能读出的信息很有限，只有每个请求的 `prompt_len`、
`generated_len` 和 `kv_blocks` 三个字段。把这三个字段按公式展开，
账立刻清楚：这个模型的 KV 是 256 KiB/token（64 层 × 8 个 KV 头 ×
128 维 × 2 × fp16，下面会逐项拆），4K 上下文一个请求就是 1GB，
8 个请求 8GB，加上 17.5GB 权重和约 1.5GB 的激活/工作区，
25GB 明显超过 24GB。**真正的容量单位不是"并发数"，是"在飞 token 数"。**

这篇要解决的就是它：把 KV cache 的显存公式、prefill 与 decode 的瓶颈差异、
以及分页管理到底解决了什么，一次算清楚。

<a id="part-2"></a>

## 2. 机制

<a id="answer-1"></a>

### 2.1 为什么只缓存 K/V，不缓存 Q？

**一句话：解码第 t 步的输出只依赖 `q_t` 和全部历史的 `K/V`，`q_t` 用过就扔，而历史的 `K/V` 每一步都要被重新读取——所以只有后者值得存。**

把一步注意力写开：`o_t = softmax(q_t K_{≤t}ᵀ / √d) V_{≤t}`。
右边出现的 `q` 只有 `q_t` 一个，它由当前 token 的隐状态乘 `W_Q` 得到，
算完这一步就再也不参与任何计算。而 `K_{≤t}` 和 `V_{≤t}` 是 t 个向量，
第 t+1 步还要用它们，第 t+2 步还要用……直到序列结束。缓存 Q 等于存一堆永远不会被读第二
次的数据，纯浪费。

更本质的一层是**可变性**。`k_i` 一旦算出，就只取决于第 i 个 token 的内容和它的位
置（RoPE 会把位置旋转进去，见 03 篇），与后面生成什么无关——它是**不可变的、只追加的**
。这个性质非常值钱：只追加意味着可以用链表/分页管理、可以跨请求共享前缀、可以在 beam
search 里做写时复制。Q 每步都变，是纯瞬态的，只能活在寄存器/共享内存里。

由此还能推出一个反直觉的结论：**KV cache 的数据结构决定了推理引擎的上限**。
连续数组实现（早期 HF `past_key_values`）无法共享、无法换页，
碎片率高达六到八成；分页实现（vLLM）能把同一段前缀的物理块挂在多个请求上。同样一张卡，
前者只能跑 2 个并发，后者能跑 5 个，差别不在模型，在 allocator。

顺带说一个"缓存对象可以被重新定义"的例子：DeepSeek 系的 MLA（Multi-head
Latent Attention）不缓存每个头的 K/V，而是缓存一个低秩压缩后的隐向量，
推理时再上投影还原。这让每 token 的缓存从"头数 × 头维度"降到"一个秩"，
代价是每次都要做额外的矩阵乘。所以"KV cache"这个词在 2024 年之后已经不严格等于"K
和 V 两个张量"，面试时能提一句会显得你读过实现而不只是读过博客。

所以工程上：看到框架里 `past_key_values`、`kv_cache`、
`cache_engine` 这些命名，第一反应应该是"增长策略是什么、能不能共享、满了怎么办"，
而不是"能省多少延迟"。

<a id="answer-2"></a>

### 2.2 显存公式里每一项是什么，一个 token 到底吃多少？

**一句话：`bytes = 2 × L × H_kv × d_head × S × B × b`，其中 2 是 K 和 V 两份，L 是层数（每层一套，不能跨层共享），`H_kv × d_head` 是每层每个 token 的向量宽度，S 是序列长度，B 是并发数，b 是每个元素的字节数。**

逐项解释，因为面试里报错一项就说明没真算过。

`2`：K 和 V 是两个独立的张量，各存一份，不能合并。有些人会把它和 GQA 的"共享"搞混，
共享发生在头之间，不发生在 K 与 V 之间。

`L`：每一层都有自己的 `W_K`、`W_V`，第 3 层的 K 和第 4 层的 K 完全是两个东
西，所以要乘层数。层数是公式里最大的一项，32 层和 64 层差一倍——这也是为什么 70B 模型（
80 层）的 KV 比 7B（32 层）贵得多，不只是因为参数多。

`H_kv × d_head`：每层每个 token 的 K 向量总宽度。用 `H_kv`（KV 头
数）而不是 `H`（Q 头数）是关键——GQA 模型里两者相差一个分组倍数，
7B 的 MHA 是 32，32B 的 GQA-8 是 8，差 4 倍。这个下标写错，
整个容量规划错 4 倍。

`S`：**当前**序列长度。这里有个容易踩的坑：显存是按 `S_max`（
`max_model_len`）预留的，不是按当前长度。早期实现里一个
`max_model_len=32K` 的请求，哪怕只有 200 token，
也要先占 32K 的位置，浪费 99%。这就是分页要解决的问题。

`B`：同时在飞的序列数。beam search 时 `B` 要乘 beam width，
`n=4` 的并行采样要乘 4。

`b`：元素字节数。fp16/bf16 是 2，fp8 是 1，int8 是 1。
量化 KV 是少数"线性省显存且几乎不改架构"的手段。

代入两组典型配置。7B 级、32 层、32 头、d_head=128、MHA、fp16：
每 token 每层 `2×32×128×2 = 16KB`，乘 32 层 =
**512 KiB/token**。也就是说 1000 token 的 prompt 就要
0.5GB，128K 上下文单请求要 **64GB**——比模型权重（13GB）大 5 倍。
这句话足以解释"为什么长上下文服务贵"：贵在缓存，不在参数。

32B 级、64 层、8 个 KV 头（GQA）、d_head=128、fp16：
每 token 每层 `2×8×128×2 = 4KB`，乘 64 层 =
**256 KiB/token**。4K 请求 1GB，正好对上第 1 节的事故数字。

所以工程上：拿到任何模型，先算
`每 token 字节数 = 2 × L × H_kv × d_head × b`，再除以可用显存，
得到"最多能同时容纳多少 token"，这才是真正的容量指标。

<a id="answer-3"></a>

### 2.3 prefill 和 decode 的瓶颈为什么完全不同？

**一句话：prefill 是"一次算 n 个 token"，每个权重被复用 n 次，属于算力密集；decode 是"一次算 1 个 token"，每个权重只用一次，属于显存带宽密集——所以两者的优化手段几乎不重叠。**

看算术强度（arithmetic intensity，每读一字节能换来多少次浮点运算）。
prefill 时权重读一遍、被 n 个 token 复用，强度约 `2n` FLOP/byte，
n=4096 时是 8192，远高于 GPU 的机器平衡点（H100 fp16 约 990
TFLOPS / 3.35 TB/s ≈ 295 FLOP/byte），所以 prefill 能跑满
算力，GPU 利用率 60–90%。

decode 时每一步只有 1 个 token，权重读一遍只用一次，强度约 `2`
FLOP/byte（读 2 字节的 fp16 权重做 2 次浮点运算）。这比平衡点低了两个数量级，
意味着无论 GPU 多强，decode 都被 HBM 带宽钉死，SM 大部分时间在等数据。
这就是"GPU 利用率只有 5–25%"的物理原因，不是框架写得烂。

把这条写成吞吐模型。设权重 `W` 字节、每 token KV `k` 字节、并发 `B`、
序列长 `S`、带宽 `BW`，则单步读取量 `W + B·S·k`，吞吐
`tok/s ≈ B / ((W + B·S·k) / BW)`。这个公式一眼能看出两件事：第一，
batch 越大，`W` 被摊得越薄，吞吐越高，直到 `B·S·k` 超过 `W`；第二，
一旦 KV 项占主导，继续加 batch 的边际收益迅速衰减——你只是在把带宽从"读权重"挪到"读缓
存"。

用第 1 节的配置代入（W=17.5GB、k=256KiB、S=4096、BW≈1008GB/s）：
B=1 时单步 18.5GB、18.4ms、54 tok/s；B=5 时单步 22.5GB、
22.3ms、224 tok/s；B=8 时 25.5GB——已经超过 24GB 显存，OOM。
注意 B 从 1 到 5，步长只涨了 21%，吞吐涨了 4 倍：这就是"batch 摊薄权重重读"的
威力，也是为什么 decode 阶段必须凑 batch。

prefill 和 decode 放在同一个 batch 里会互相伤害：一个 8K 的
prefill 插进正在 decode 的 batch，会让所有 decode 请求的 TPOT（每
token 输出时间）出现一次几十毫秒的尖刺。工程上的解法是 chunked prefill（把长
prefill 切块混入）或 PD 分离（prefill 与 decode 用不同实例），
本质都是承认"这两种负载的瓶颈不在同一个资源上"。

所以工程上：调优 prefill 看算力利用率和 attention kernel，
调优 decode 看显存带宽和 batch 大小，两套指标不要混在一张看板上。

<a id="answer-4"></a>

### 2.4 PagedAttention 解决的是碎片，还是别的东西？

**一句话：它解决的是"预留式分配导致的内部碎片 + 无法共享"，本质是把 KV 从"每请求一段连续内存"改成"按固定大小块分配 + 块表映射"，收益体现在能开更大 batch，而不是单请求更快。**

先看它替代的方案错在哪。连续分配要为每个请求预留 `max_model_len` 大小的空间，
实际只用到 `prompt_len + generated_len`。vLLM 论文测到的浪费是
60–80%（其中大部分是"预留了但没用"的内部碎片，以及不同请求大小不一造成的外部碎片）。
在 24G 卡上，浪费 60% 意味着本来能跑 5 个并发，实际只能跑 2 个。
**碎片在这里不是"内存利用率"问题，是"吞吐"问题。**

PagedAttention 的做法照搬操作系统虚拟内存：把 KV 切成固定大小的块（典型 16 个
token 一块），物理块不连续，用一张 `block_table`（逻辑块号 → 物理块号）
做映射。分配按需进行：prefill 时按实际长度分配，decode 每满一块再分配一块。
因为最小分配单位是 16 token，浪费上限就是"最后一块没填满"，论文报告低于 4%。

```mermaid
flowchart LR
    subgraph L["请求 A 的逻辑视图"]
        A0["逻辑块 0 (token 0-15)"]
        A1["逻辑块 1 (token 16-31)"]
        A2["逻辑块 2 (token 32-47)"]
    end
    subgraph T["block_table[A]"]
        T0["7"]
        T1["12"]
        T2["31"]
    end
    subgraph P["物理块池（不连续）"]
        P7["块 7"]
        P12["块 12"]
        P31["块 31"]
        P9["块 9（被 B 共享）"]
    end
    A0 --> T0 --> P7
    A1 --> T1 --> P12
    A2 --> T2 --> P31
```

块表带来的第二个收益比碎片更大：**共享**。如果两个请求的前缀 token 完全一致（同一个
system prompt + 同一份检索文档），它们的逻辑块 0 可以指向同一个物理块，
引用计数加一。这就是 prefix cache（前缀缓存）的实现基础。第三个收益是写时复制：
beam search 的多个分支共享前缀，某分支要写新 token 时才复制那一块，
省掉 N 倍显存。

但它没有解决什么，这点更重要。第一，它不减少 KV 的总字节数——32B 模型 4K 上下文仍是
1GB/请求，分页只是让这 1GB 不浪费。第二，它不加快单请求的注意力计算，
反而因为多一层间接寻址，在极短序列上可能略慢。第三，块大小是权衡：块小则碎片少但块表大、寻址开销高；
块大则相反，16 是常见折中。第四，它救不了"单个 128K 请求"——7B MHA 单请求
64GB，怎么分页都放不下，那要靠 GQA、KV 量化或干脆不上全量上下文。

所以工程上：分页是"让同样的显存跑更多并发"的手段，收益出现在吞吐曲线上；如果老板问"为什么加了
PagedAttention 单请求没变快"，答案是它本来就不该变快。

<a id="part-3"></a>

## 3. 最小可复现实验

三段：A 算每 token 的 KV 字节数并给出容量表；B 用 roofline 模型算
batch 与吞吐的关系，验证"batch 摊薄权重"和"KV 反噬"；C 验证"同样的 KV 预算
，4K×8 与 32K×1 是同一笔账"。

```python
# exp_kv.py
KiB, GiB = 1024, 2**30

def kv_per_token(layers, kv_heads, head_dim, bytes_=2):
    return 2 * layers * kv_heads * head_dim * bytes_

cfg_7b  = dict(layers=32, kv_heads=32, head_dim=128)   # MHA
cfg_32b = dict(layers=64, kv_heads=8,  head_dim=128)   # GQA-8
for name, c in (("7B MHA", cfg_7b), ("32B GQA-8", cfg_32b)):
    k = kv_per_token(**c)
    print(f"{name}: {k/KiB:.0f} KiB/token, 4K 请求 {k*4096/GiB:.2f} GB, "
          f"32K 请求 {k*32768/GiB:.2f} GB, 128K 请求 {k*131072/GiB:.2f} GB")

print("\n== 24G 卡 / 32B 4bit：能开几个 4K 请求 ==")
W, TOTAL, ACT = 17.5, 24.0, 1.5                 # 权重、卡容量、激活预留（GB）
budget = TOTAL - W - ACT
k = kv_per_token(**cfg_32b) / GiB
print(f"KV 预算 {budget:.1f} GB -> {int(budget/k*1024)} tokens, "
      f"约 {budget/(k*4096):.1f} 个 4K 请求")

print("\n== decode roofline：BW=1008GB/s ==")
BW = 1008.0
def tps(B, S):
    per_step = W + B * S * k
    return B / (per_step / BW), per_step
print(f"{'B':>2} {'S':>5} {'GB/step':>8} {'ms/step':>8} {'tok/s':>7}")
for S in (2048, 4096):
    for B in (1, 2, 4, 5, 8):
        r, per = tps(B, S)
        flag = "  <- OOM" if per > TOTAL else ""
        print(f"{B:2d} {S:5d} {per:8.1f} {per/BW*1000:8.2f} {r:7.1f}{flag}")

print("\nbatch8/batch2 吞吐比 =", round(tps(8,4096)[0]/tps(2,4096)[0], 2))
```

实测输出：

```
7B MHA: 512 KiB/token, 4K 请求 2.00 GB, 32K 请求 16.00 GB, 128K 请求 64.00 GB
32B GQA-8: 256 KiB/token, 4K 请求 1.00 GB, 32K 请求 8.00 GB, 128K 请求 32.00 GB

== 24G 卡 / 32B 4bit：能开几个 4K 请求 ==
KV 预算 5.0 GB -> 20480 tokens, 约 5.0 个 4K 请求

== decode roofline：BW=1008GB/s ==
 B     S GB/step  ms/step   tok/s
 1  2048    18.0    17.86    56.0
 2  2048    18.5    18.35   109.0
 4  2048    19.5    19.35   206.8
 5  2048    20.0    19.84   252.0
 8  2048    21.5    21.33   375.1
 1  4096    18.5    18.35    54.5
 2  4096    19.5    19.35   103.4
 4  4096    21.5    21.33   187.5
 5  4096    22.5    22.32   224.0
 8  4096    25.5    25.30   316.2  <- OOM

batch8/batch2 吞吐比 = 3.06
```

三条结论。第一，容量单位是 token 不是请求：24G 卡上 32B 模型的 KV 预算是 5GB
，也就是 20480 个 token——5 个 4K 请求，或者 1 个 20K 长文档请求，
二选一。第二，roofline 说 batch 从 2 到 8 能带来 3.06 倍吞吐，
但 8 个请求的显存需求 25.5GB 已经越过 24GB 红线，**理论最优解在物理上不可达**—
—这就是"参数调到能跑就行"和"知道边界在哪"的区别。第三，实测吞吐比（第 1 节的 3.6 倍差距
）通常比 roofline 更差，因为模型没算 SM 占用率不足、kernel launch 开销、
以及 attention 在 batch 小时的开销占比；roofline 是上界，不是承诺。

<a id="part-4"></a>

## 4. 生产实现

真实引擎里 KV 管理由三部分组成：块分配器、前缀缓存、准入控制。下面是骨架，
重点是三个"不写就会出事"的地方。

```python
from collections import deque

BLOCK = 16   # 每块 16 个 token

class KVPool:
    def __init__(self, num_blocks):
        self.free = deque(range(num_blocks))
        self.ref = [0] * num_blocks
        self.hash2blk = {}                     # 前缀哈希 -> 物理块

    def alloc(self, n_blocks):
        if len(self.free) < n_blocks:
            raise OutOfKV(f"need {n_blocks}, free {len(self.free)}")  # 不许静默等待
        out = [self.free.popleft() for _ in range(n_blocks)]
        for b in out:
            self.ref[b] = 1
        return out

    def fork(self, blocks):                    # beam search / 并行采样共享
        for b in blocks:
            self.ref[b] += 1
        return list(blocks)

    def free_blocks(self, blocks):
        for b in blocks:
            self.ref[b] -= 1
            if self.ref[b] == 0:
                self.free.append(b)
```

不写 `ref` 引用计数会发生什么：两个请求共享前缀块，先结束的那个把块还回池子，
另一个请求读到的就是已经被新请求覆写的 KV——输出变成乱码，而且只在并发下偶发。

```python
def prefix_lookup(pool, token_ids, model_id, pos_ids):
    """只有 token 前缀 + 位置 + 模型完全一致才能命中。"""
    key = hash((model_id, tuple(token_ids), tuple(pos_ids)))
    blk = pool.hash2blk.get(key)
    if blk is None:
        return None
    pool.ref[blk] += 1                        # 命中即加引用
    return blk
```

不校验 `model_id` 和 `pos_ids` 会发生什么：两个不同 LoRA 适配器（或不同
system prompt 但 token 相同、位置不同的请求）共用同一份 KV，
前者是"另一个模型算出来的 K/V 被当成自己的"，后者在 RoPE 下更隐蔽——同一串 token
出现在第 100 位和第 5000 位，旋转角度不同，K 本来就不同，命中就是错的。
命中率看着很漂亮，答案却是错的。

```python
def admit(req, pool, max_model_len, kv_per_token):
    need_tokens = min(req.prompt_len + req.max_new_tokens, max_model_len)
    need_blocks = -(-need_tokens // BLOCK)     # 向上取整
    if len(pool.free) < need_blocks:
        return Reject(reason="kv_exhausted", retry_after_ms=200)
    return Accept(blocks=pool.alloc(need_blocks))
```

不写准入控制、靠"先跑起来再看"会发生什么：就是第 1 节的 OOM。更糟的是有些框架的 OOM 发
生在 decode 中途，此时请求已经吐了 300 个 token 给用户，前端拿到半截回答，
还得重试一次、再付一次 prefill 的钱。

准入之后的策略选择——"降 batch 还是降 seq"——有一条可操作的判据：
**先看 seq 是不是产品硬需求**。如果 seq 是被检索拼出来的（RAG 的 top-k 文档
），那就降 seq：从 8 篇降到 4 篇，KV 直接减半，质量损失可以用评测量化（见 01-rag
的 rerank 篇）；如果 seq 是用户上传的整本手册，降 seq 等于砍功能，
那就只能降 batch 并加副本，或者上 KV 量化、换 GQA 模型。顺序建议是：
分页 + 前缀缓存 → KV 量化（fp8，省一半）→ 降 seq（可评测）
→ 降 batch / 加副本。前两步不改产品语义，第三步要过评测，第四步要花钱。

还有一个运维细节：`kv_blocks` 和 `kv_used_ratio` 这两个指标必须单独打点
到监控里，并在 `>0.85` 时告警。因为显存打满时的第一症状不是变慢，是**吞吐断崖**（新请求
排队、老请求 decode 变慢、超时重试放大流量），等你从 P99 曲线看出来已经晚了十分钟。

<a id="part-5"></a>

## 5. 边界与失效

**单请求 128K 上下文**

**失效原因**　KV 与 batch 无关，7B MHA 单请求就是 64GB，分页/GQA 都救不了这个量级

**替代做法**　换 GQA 模型（省 4 倍）+ KV fp8（省 2 倍）+ 检索裁剪，或直接用支持稀疏注意力的模型

---

**多轮对话每轮重排 prompt**

**失效原因**　前缀 token 从第一处差异开始就变了，前缀缓存整段失效

**替代做法**　稳定 system + 只追加历史（不要重写摘要进开头）、把动态内容放末尾

---

**长上下文把 KV 换到 CPU**

**失效原因**　PCIe 约 25–60GB/s，HBM 是 1–3TB/s，换页一次就是几十倍延迟

**替代做法**　宁可拒绝请求或降 batch，也不要频繁 swap；swap 只适合"暂停的会话"

---

**每轮换 LoRA 适配器**

**失效原因**　不同 adapter 的 K/V 不可混用，缓存命中即错

**替代做法**　缓存 key 里带 adapter id；按 adapter 分池

---

**beam search / n=4 采样**

**失效原因**　每条分支都要占 KV，写时复制只在"未分叉"的部分省

**替代做法**　按 beam width 乘预算；长上下文时限制 beam

---

**KV 量化到 int4**

**失效原因**　长上下文下量化误差在 attention score 上累积，长距离检索精度掉得比短文本明显

**替代做法**　fp8 是安全档；int4 必须跑长上下文评测（needle-in-haystack）再上线

表格最后一行值得展开：KV 量化的误差不是均匀分布的。短文本上 fp8 几乎无损，
因为它对 attention logits 的扰动小于 softmax 的动态范围；
但长上下文里注意力分布本身很平（大量 token 分摊权重），logits 的微小扰动会改变"哪几个
token 胜出"，表现为"答案引用了错误的段落"。这类退化在短评测集上完全看不出来，
必须用长上下文检索评测。

<a id="part-6"></a>

## 6. 方案对比

**单请求延迟**

**无缓存（每步重算）**　极差，O(n²) 重算

**连续 KV（早期实现）**　好

**Paged KV（vLLM 式）**　好（略有多一层寻址）

**Paged + GQA + fp8**　更好（读得少）

---

**并发吞吐**

**无缓存（每步重算）**　不可用

**连续 KV（早期实现）**　低，碎片吃掉 60–80%

**Paged KV（vLLM 式）**　高，碎片 <5%

**Paged + GQA + fp8**　最高

---

**显存效率**

**无缓存（每步重算）**　不占

**连续 KV（早期实现）**　差

**Paged KV（vLLM 式）**　中

**Paged + GQA + fp8**　好（1/8 的 MHA 体积）

---

**实现复杂度**

**无缓存（每步重算）**　最低

**连续 KV（早期实现）**　低

**Paged KV（vLLM 式）**　高（块表、引用计数、COW）

**Paged + GQA + fp8**　很高（还要 kernel 支持 fp8）

---

**典型失败模式**

**无缓存（每步重算）**　延迟爆炸

**连续 KV（早期实现）**　OOM、无法共享前缀

**Paged KV（vLLM 式）**　块表泄漏、共享块被提前释放

**Paged + GQA + fp8**　长上下文精度退化

---

**适用规模**

**无缓存（每步重算）**　教学、单请求调试

**连续 KV（早期实现）**　≤7B 小模型、低并发

**Paged KV（vLLM 式）**　通用在线服务

**Paged + GQA + fp8**　高并发 + 长上下文

结论不是"越右越好"，而是"右侧每一项都在拿实现复杂度换吞吐"。创业团队先用 paged（框架自带，
零成本），有明确成本压力再上 fp8 KV，GQA 是选模型时就要定的，改不了。

<a id="part-7"></a>

## 7. 面试怎么答

**及格**：能说出"缓存历史 K/V 避免重复计算"、显存与序列长度和 batch 成正比、GQA 能减少 KV、vLLM 用分页解决碎片。这一档能背出结论，但算不出具体数字。

**良好**：能写出 `2×L×H_kv×d_head×S×B×b` 并逐项解释，能说出为什么缓存 K/V 而不缓存 Q（q 每步都变、K/V 不可变只追加），能区分 prefill 算力密集与 decode 带宽密集，能指出分页解决的是碎片和共享、不减少总字节。

**优秀**：会主动给出数量级（7B MHA 512KiB/token、128K 单请求 64GB、24G 卡上 32B 只有 5GB KV 预算 ≈ 5 个 4K 请求），会用 roofline 说明 decode 吞吐上界 `B/((W+B·S·k)/BW)`，会指出"理论最优 batch 在物理上不可达"这件事，会讲前缀缓存的命中条件（token 前缀 + 位置 + adapter 全一致）以及 beam search 的写时复制，还会提 MLA 这种"重新定义缓存对象"的方向。

**常见错答一**："KV cache 是为了减少计算量，所以能降低延迟。" 半对。它确实减少了重复计算，但真正省下的是"每步重算 n 个 token 的 K/V"这部分，把单步从 O(n) 变成 O(1) 的线性部分；而 decode 的实际瓶颈是显存带宽，不是 FLOPs——所以更准确的说法是"用显存换掉了重复的访存与计算"。

**常见错答二**："PagedAttention 让长上下文变快了。" 错。它让显存不浪费、batch 能开大，吞吐提升来自并发；单请求的 128K 一个字节都没少，甚至因为间接寻址略慢。

**常见错答三**："batch 开越大吞吐越高。" 只在一定区间成立。超过"KV 读取量 ≈ 权重量"的拐点后，带宽全花在读 KV 上，吞吐增长迅速变平，再往上就是 OOM。拐点位置可以算：`B* ≈ W/(S·k)`，本例约 17.5GB/1GB ≈ 17 个 4K 请求——而显存只允许 5 个，所以瓶颈先到的是容量不是带宽。

<a id="part-8"></a>

## 8. 延伸阅读

- *Efficient Memory Management for Large Language Model Serving with PagedAttention*（Kwon et al., 2023）：https://arxiv.org/abs/2309.06180 —— 第 4 节的分页设计与第 6 节的碎片率实测，60–80% 与 <4% 这两个数字就出自这里。
- *Fast Transformer Decoding: One Write-Head is All You Need*（Shazeer, 2019）：https://arxiv.org/abs/1911.02150 —— MQA 的原始动机，明确写了"decode 受内存带宽限制"。
- *GQA: Training Generalized Multi-Query Transformer Models from Multi-Head Checkpoints*（Ainslie et al., 2023）：https://arxiv.org/abs/2305.13245 —— KV 头数如何影响质量与速度，04 篇会细讲。
- *FlashAttention*（Dao et al., 2022）：https://arxiv.org/abs/2205.14135 —— 理解"prefill 的瓶颈是 IO 不是 FLOPs"的必读。
- vLLM 源码：`vllm-project/vllm` 的 `vllm/v1/core/block_pool.py`、`vllm/v1/core/kv_cache_manager.py`（块池与分配）、`vllm/v1/core/kv_cache_utils.py`（前缀哈希）、`csrc/attention/` 下各后端 kernel。
- Hugging Face 关于 KV cache 的文档：https://huggingface.co/docs/transformers/main/en/kv_cache —— `past_key_values` 的形状演进（从 tuple 到 `Cache` 对象），能看清"连续分配"时代的实现细节。
- *DeepSeek-V2: A Strong, Economical, and Efficient Mixture-of-Experts Language Model*（2024）：https://arxiv.org/abs/2405.04434 —— MLA 的压缩缓存设计，理解"缓存对象可以不是 K/V"。
