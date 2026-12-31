# J31–J40　Spring、事务与数据库

[上一组](03-jvm.md) · [目录](README.md)

### J31　Spring 单例 Bean 会自动保证线程安全吗？

默认单例作用域描述一个容器中同一 Bean 定义的实例复用。若把当前用户或本轮模型回复写进实例字段，并发调用会互相覆盖。请求中间状态优先放局部变量或显式上下文，共享缓存独立处理并发。

### J32　同一个类里调用带事务的方法，为什么传播级别没生效？

默认代理模式下，this.method() 不经过外部代理。外层已有事务时，内部代码可能仍在外层事务中执行，但内层声明的 REQUIRES_NEW 不会因为自调用自动生效。拆到独立 Bean 或用 TransactionTemplate 明确边界。

### J33　外层已经 catch 异常，为什么提交还报 UnexpectedRollbackException？

两个代理方法通过 REQUIRED 参与同一物理事务。内层运行时异常穿过内层事务拦截器后，事务可能已经标成 rollback-only。外层捕获异常不能清除标记。先判断两次写入是否应共同失败，再决定是否需要独立事务。

### J34　REQUIRES_NEW 和 NESTED 怎么选？

前者挂起外层事务，使用独立物理事务，提交后可独立保留。外层连接可能仍被占着，并发时注意连接池耗尽。后者通常依赖同一 JDBC 事务的保存点，允许局部回滚，外层整体回滚仍会撤销其结果。先核对事务管理器是否支持保存点。

### J35　方法抛出 IOException，数据库一定回滚吗？

Spring 默认规则通常对 RuntimeException 和 Error 回滚，受检异常默认不触发回滚。核对全局规则、rollbackFor 和异常是否真正穿过代理。用集成测试从新事务读回结果，避免测试本身自动回滚掩盖问题。

### J36　把工具执行放进异步线程，原事务还能管它吗？

常规命令式 Spring 事务资源与线程绑定。把日志或追踪上下文传给线程池也不会转移 JDBC 事务。需要可靠触发时，在本地事务里落业务变更与待发事件，由独立消费者幂等处理。仅用提交后回调仍有进程崩溃窗口。

### J37　InnoDB 的可重复读为什么两次查询也可能不一样？

在 REPEATABLE READ 下，普通一致性读通常复用首次一致性读建立的快照，也能看到本事务自己的写。SELECT FOR UPDATE 属于锁定读，可能看到其他事务已经提交的新版本。先问两次 SQL 是哪种读，再解释观察差异。

### J38　两个 Worker 同时领取同一任务，怎么只让一个成功？

把条件与状态变更放在同一条语句，检查受影响行数。假设 id 是主键，version 每次流转都递增。

```sql
UPDATE jobs
SET state = 'RUNNING', version = version + 1
WHERE id = ? AND state = 'READY' AND version = ?;
```

更新一行且提交成功后才取得本轮执行权。零行意味着条件已变化或任务不存在。迟到的 Worker 写回也要校验新版本。远端副作用另需[幂等保障](../05-function-calling/07-error-retry-idempotency.md)。

### J39　联合索引 (tenant_id, state, created_at) 能加速哪些查询？

按租户、状态等值过滤，再按时间范围读取，能利用连续索引区间。若只限定租户而跨状态按时间排序，索引内先按状态分组，未必能直接给出整体时间顺序。用代表性参数查看执行计划、扫描行数与排序操作。

### J40　两个事务都按主键更新，为什么还能死锁？

事务甲先锁订单 1 再等订单 2，事务乙顺序相反就可能成环。统一资源访问顺序，缩短事务，结合死锁记录核对索引和实际锁范围。被选为牺牲者后，在新事务里有界重试整个业务单元，避免重放已经成功的外部操作。

[Spring 事务代理](https://docs.spring.io/spring-framework/reference/data-access/transaction/declarative/annotations.html) · [事务传播](https://docs.spring.io/spring-framework/reference/data-access/transaction/declarative/tx-propagation.html) · [Spring Framework 源码](https://github.com/spring-projects/spring-framework) · [InnoDB 一致性读](https://dev.mysql.com/doc/refman/8.4/en/innodb-consistent-read.html)
