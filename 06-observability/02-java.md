# Java 实战 · 业务成功，子调用却消失了

[目录](README.md) · [Java 源码](demo/src/main/java/TraceLab.java) · [Maven 配置](demo/pom.xml) · [下一篇 · 成果指标](03-outcomes.md)

一次库存查询模拟了首次超时、第二次成功。父任务始终返回成功。我们只改变一个变量，看看线程池是否收到了提交任务时的 OpenTelemetry Context。

## 1　先制造断链

在仓库根目录运行。需要 JDK 17 或以上和 Maven 3.9，首次运行需下载依赖。

```sh
cd 06-observability/demo
mvn -q compile exec:java -Ddetached=true
mvn -q compile exec:java
```

忽略每次变化的 trace ID，观察两次输出。

```text
spans=3 linked=0 errors=1 root=OK
spans=3 linked=2 errors=1 root=OK
```

第一轮能收集到三个 Span，但两个工具调用各自成为独立根节点。第二轮两个子节点的 Trace ID 和父 Span ID 都正确。内存导出器直接检查关联关系，断言不符时进程报错。这里没有真实的网络超时，第一次失败由代码显式模拟。

## 2　为什么换线程就断了？

默认上下文与当前线程关联。父线程中调用 makeCurrent()，并不会自动把它复制到普通线程池。提交前捕获上下文，用包装后的 Callable 在执行线程里恢复。

```java
// 在 root.makeCurrent() 的作用域内
Callable<Boolean> traced = Context.current().wrap(call);
boolean ok = pool.submit(traced).get(10, TimeUnit.SECONDS);
```

若在 Worker 内才调用 current()，通常拿不到原请求的父上下文。Scope 关闭负责恢复线程上下文，span.end() 负责结束计时。两者都要做，特别是线程池会复用线程。

**追问**　重试成功后，第一次的错误要抹掉吗？保留。这里一次逻辑调用对应两个 attempt，尝试错误率为 1/2，任务失败率为 0/1。把两者混在一起会让告警误报。

**Spring Boot 接入**　先看现有 Java Agent 是否已传播线程池上下文。自动埋点负责通用框架边界，手动补业务阶段。避免同一进程再建第二套 SDK。跑本例时不要附加自动插桩，否则故意断链的对照组也可能被修复。

## 3　把同一条链路送进 Langfuse

本例按 [Langfuse 官方 OTLP 接入说明](https://langfuse.com/integrations/native/opentelemetry) 的 v4 接收方式配置，使用 HTTP/protobuf。旧部署请先核对版本。本例的 traces 专用地址包含完整的 /api/public/otel/v1/traces 路径。

在 demo 目录，将以下三个环境变量通过本地运行配置或密钥管理工具注入。不要把密钥写进源码或命令历史。

- LANGFUSE_BASE_URL　可信项目所在的服务根地址，含协议和主机，不带路径。仅本机 127.0.0.1 可用 HTTP。
- LANGFUSE_PROJECT_ID　目标项目 ID。
- LANGFUSE_SECRET_KEY　项目密钥。

```sh
mvn -q compile exec:java -Dexport=true
```

SDK 设置 Bearer 鉴权、langfuse-project-id 和 x-langfuse-ingestion-version 请求头。用输出的 trace ID 在目标项目中定位，检查 agent.run 下有两个 tool.lookup，第一次报错、第二次成功。app.call_id 相同，app.attempt 不同。这里没有模型调用，不应出现虚构的 Token 或费用。

**本地断言通过，页面却为空？** 内存导出与远端接收是两条路径。先看导出器错误，再核对地区、项目、时间范围与过滤器。401/403 优先核对鉴权，404 核对地址和网关改写。HTTP 成功后仍需核对项目实际可见的数据。

## 4　生产环境的差异

实验用 SimpleSpanProcessor 便于观察。线上可用批量处理，监测队列丢弃、导出失败与退出刷新。需要统一治理时，让服务先发给 Collector，再按允许字段过滤并路由到后端。给导出故障设上限，不能让遥测拖垮主请求。

工具名用稳定类别，尝试序号用属性。动态订单号不要放到 Span 名称。示例中 app.* 是自定义字段，langfuse.observation.type 是平台映射。真实模型调用应按实际 SDK 支持的 [GenAI 语义约定](https://opentelemetry.io/docs/specs/semconv/gen-ai/) 记录模型和用量，缺失就标记未知。

## 对照源码

- [OpenTelemetry Java](https://github.com/open-telemetry/opentelemetry-java) · 看 Context.wrap 和 Scope 的生命周期。
- [Java 自动插桩](https://github.com/open-telemetry/opentelemetry-java-instrumentation) · 查执行器支持范围。
- [OpenTelemetry Collector](https://github.com/open-telemetry/opentelemetry-collector) · 看接收、处理与导出的管道。
- [Langfuse](https://github.com/langfuse/langfuse) · 对照平台的 Trace 与 Observation 数据结构。
