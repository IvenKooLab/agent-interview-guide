# J11–J20　并发、线程池与异步任务

[上一组](01-core.md) · [目录](README.md) · [下一组](03-jvm.md)

### J11　volatile 能发布配置，为什么保护不了 count++？

写线程先构造完整配置，再写入 volatile 引用。读线程通过这次发布看到配置时，也能看到发布前的初始化写入。自增包含读、改、写，多个线程可以读到相同旧值。配置发布后的原地修改也不自动安全。

### J12　AtomicLong 和 LongAdder 怎么选？

高争用下 LongAdder 将更新分散到多个单元，适合累计调用量。sum 在并发更新中不保证原子快照。要分配唯一序号可用 AtomicLong.incrementAndGet，做限额判断则需要将检查和扣减放进同一个原子操作。

<a id="j13"></a>

### J13　为什么最多 2 个线程，第二个任务却在排队？

ThreadPoolExecutor 先补足核心线程，再尝试入队。入队失败才尝试扩到最大线程数，再失败则拒绝。[实验](PoolLab.java) 中 A 占核心线程，B 进队，C 交给新线程直接执行，D 被拒。队列内部的 FIFO 无法约束绕过队列的 C。

### J14　生产上如何估算线程和队列容量？

稳定状态下，平均每秒 100 个请求、平均占用工作线程 200 毫秒，对应平均约 20 个忙线程。还要压测突发和长尾。若下游只有 10 个连接且每次全程占用，先处理下游瓶颈。队列应受可接受等待时间约束，记录排队耗时和拒绝数。

### J15　CallerRunsPolicy 为什么可能拖垮网关？

线程池饱和时，提交线程自己运行任务。如果它恰好是事件循环线程，一个阻塞查询就会拖住其他连接。入口可显式拒绝并返回可重试状态。还要注意执行器关闭时该策略会丢弃任务，并不保证必达。

### J16　为什么 CompletableFuture 设置超时后下游还在扣费？

orTimeout 会让尚未完成的 Future 异常完成，底层请求可能继续执行。对网络客户端设置截止时间，保存可取消的调用句柄并在超时后核对实际状态。共享同一个 Future 时要注意 orTimeout 修改的是该对象本身。

### J17　线程池没满 CPU，为什么所有任务都停住了？

固定池中的父任务可能都在等待提交到同一池的子任务。检查多份线程栈，若工作线程集中在 get 或 join，队列持续非空且完成计数不动，要怀疑线程饥饿。用 thenCompose 组合依赖或隔离执行器，避免占住线程等待自己排队的任务。

### J18　ThreadLocal 的键是弱引用，为什么仍会泄漏？

存活线程可以通过 ThreadLocalMap 的条目强引用值。键被回收后，过期条目也可能等到后续操作才清理。复用线程还可能读到前一个用户的上下文。在 finally 中 remove，嵌套作用域则恢复原值。

### J19　JDK 21 虚拟线程能替代并发控制吗？

适合大量阻塞等待，但数据库连接、模型配额和 CPU 都有限。按任务创建虚拟线程，在资源入口用信号量限流。JDK 21 中持有 synchronized 监视器时阻塞可能钉住载体线程。JDK 24 的 JEP 491 消除了这类常见钉住原因，诊断时先问版本。

### J20　CAS 遇到 ABA 一定有问题吗？

若只关心当前值，回到原值可能完全合法。若任务状态经历“空闲、被领取、再空闲”，旧操作可能把新一轮误当成原轮次。将版本和状态一起比较，例如使用 AtomicStampedReference，跨进程则在数据库更新条件中带版本。

[线程池官方文档](https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/util/concurrent/ThreadPoolExecutor.html) · [CompletableFuture](https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/util/concurrent/CompletableFuture.html) · [JEP 444](https://openjdk.org/jeps/444) · [JEP 491](https://openjdk.org/jeps/491)
