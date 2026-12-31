# J01–J10　语言、集合与对象语义

[目录](README.md) · [下一组](02-concurrency.md)

### J01　为什么同一个对象放入 HashMap 后再也找不到？

插入时保存了键的哈希值。若修改了参与 hashCode 的字段，查询会用新哈希定位，连同一引用都可能查不到。身份键用不可变的业务 ID。两个对象相等必须有相同哈希，哈希相同仍需判断相等性。

### J02　HashMap 一条链表到 8 个节点就必然树化吗？

OpenJDK 21 的普通 put 路径向已有 8 个节点的桶追加新节点时才触发树化检查，表容量小于 64 时优先扩容。阈值是具体实现细节。面试追问为何扩容有效，可以解释桶索引会多使用一位哈希信息。

### J03　ConcurrentHashMap 能保证“查不到就加载一次”吗？

get 后再 put 是两次操作。computeIfAbsent 对单键原子计算，计算返回 null、抛异常或映射后来被移除都可能再次加载。慢网络调用会阻塞部分更新，可先登记共享 Future，再在映射函数之外加载，失败时按键和值条件移除。

### J04　把 ArrayList 换成 CopyOnWriteArrayList 就能随便写吗？

写入通常要复制底层数组，迭代器读取创建时的快照。适合配置监听器这类少写多读场景。高频追加模型输出会制造大量复制，而且快照里的可变对象仍可被其他线程改动。

### J05　为什么一个很短的 subList 会留住很大的列表？

ArrayList 的子列表是视图，可能通过根列表保留整块数组。要把一小批结果长期放进缓存，用 new ArrayList<>(view) 独立保存。若元素仍引用大对象，浅复制无法释放它们。

### J06　record 能直接用作不可变缓存键吗？

record 组件引用不可重新赋值，引用的集合内容仍可变化。可在紧凑构造器中用 List.copyOf 防御性复制，再确保元素不可变。数组组件默认按引用比较，相同字节内容不一定得到相等的 record。

### J07　金额 2.0 和 2.00 放进 HashSet、TreeSet 各有几条？

用字符串构造 BigDecimal，HashSet 有两条，按自然排序的 TreeSet 有一条。equals 比较值和 scale，compareTo 按数值比较。金额入库前按币种统一精度，业务不允许舍入时显式拒绝。

### J08　泛型擦除后，框架怎么知道 List<Order> 的元素类型？

字段或方法声明的泛型签名可从反射读取，普通 ArrayList 实例通常不能恢复调用方声明的类型。反序列化时传入完整 Type 或类型令牌。令牌里若只有未解析的类型变量 T，仍缺少具体类型。

### J09　为什么 parallelStream 并不总能加速批量查询？

分割、合并、保持顺序都有开销。阻塞式 HTTP 调用还会占住常用的共享 ForkJoinPool 工作线程，拖慢同进程其他任务。对外部 I/O 显式限制并发，并测下游等待时间，避免只看单次任务耗时。

### J10　try-with-resources 中业务和 close 同时抛错，谁会被看到？

业务异常是主异常，关闭异常可从 getSuppressed() 读取。资源按声明的逆序关闭。排查写入失败时检查关闭阶段，缓冲区刷盘错误可能就在被抑制的异常里。

[OpenJDK 21 集合源码](https://github.com/openjdk/jdk/tree/jdk-21-ga/src/java.base/share/classes/java/util) · 建议跟读 HashMap.putVal、treeifyBin 与 ArrayList.SubList。
