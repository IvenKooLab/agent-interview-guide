# 06　Agent 可观测性

[Wiki 首页](../README.md) · [面试题库](../04-interview/questions/README.md)

用户等了十分钟，界面一直显示“处理中”。值班工程师看到所有 HTTP 请求都成功了。业务负责人还想知道，这些调用最后解决了多少问题。三个人需要三种证据。

1. [用户看不到进度，怎么定位卡点？](01-progress.md)　用阶段事件、心跳和时间线判断是排队、重试还是前端断流。
2. [Java 线程池里的 Trace 去哪了？](02-java.md)　亲手制造断链，修复上下文传播，导出到 Langfuse。
3. [AI 真正交付了多少？](03-outcomes.md)　从部分采纳、合并、D30 留存一直算到工单验收。

## 已有内容从这里接着读

- [执行轨迹应该记哪些字段](../05-function-calling/11-eval-observability.md#part-2) · 工具调用与载荷分层。
- [流式输出和取消](../05-function-calling/08-streaming-and-hitl.md#part-2) · 区分生成、执行和审批状态。
- [生产故障](../03-agent-loop/05-production-pitfalls.md#part-5) · 循环失控与权限边界。
- [第十组面试题](../04-interview/questions/10.md) · 采样、异步追踪与评测方法。

## 练习顺序

先在本地跑 Java 实验和 Python 计算。两个练习默认都不调用模型，不读取业务数据，也不需要 Langfuse 账号。各篇追问作为原题库的延伸，未计入 244 题。
