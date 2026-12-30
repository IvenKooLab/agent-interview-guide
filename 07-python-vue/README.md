# 07　Python 与 Vue 面试加练

[首页](../README.md) · [244 题主线](../04-interview/questions/README.md) · [可观测性](../06-observability/README.md)

用一条客服请求练习两个常见故障。后端要并发查询四个数据源，前端允许用户在查询期间切换会话。下面的 16 题独立于主线，建议先跑实验再口述原因。

<a id="python-lab"></a>

## Python · 为什么加了 async，服务还是卡？

在本目录运行 `python3 async_lab.py`，需要 Python 3.9 或更高版本。[查看实验](async_lab.py)。程序用事件控制先后顺序，不依赖机器跑得多快。

### P01　调用 async def 后请求就发出去了吗？

调用协程函数得到协程对象，单纯创建它不会开始执行函数体。直接 await 会等待它完成，create_task 可以把协程调度到运行中的事件循环。Java 开发者容易把它当成已经提交给线程池的 Future。

### P02　为什么四次 await 查库仍然是串行？

如果每次循环都先等到结果再开始下一次，四次调用不会重叠。把独立的查询一起交给 gather 才有机会重叠等待。实验的第二轮中，0 号必须等 1 号发信号才继续。若改成依次 await，0 号会先超时。

### P03　为什么返回的列表顺序和日志不同？

gather 按输入顺序返回结果。第二轮 1 号先于 0 号完成，结果仍是 0、1、2、3。若希望先显示最快的来源，可用 as_completed 逐个消费，让每个任务同时返回来源 ID，避免把第一个响应贴到第一个数据源上。

### P04　信号量设为 2，整个服务最多同时查两次吗？

实验只限制共享同一个信号量的协程。每次请求新建信号量，十个请求就可能同时进入二十个查询。进程内共用一个限流器仍无法覆盖多个 Worker。并发数与每秒请求数也要分别控制。

### P05　FastAPI 的 async 路由里直接调同步 SDK 会怎样？

阻塞调用会占住事件循环线程，其他请求连心跳都可能延迟。优先使用异步客户端，只有同步 I/O 接口时可以 await asyncio.to_thread(client.lookup, key)。FastAPI 会为普通 def 路由安排线程池，手动调用的普通辅助函数没有这层自动处理。

### P06　请求超时后，线程里的查询也终止了吗？

取消等待不保证底层线程停止。给客户端设置连接与读取超时，传播剩余预算，限制排队数。响应已经超时时，迟到的结果不能覆盖新任务状态。代码中用 finally 清理资源，捕获 CancelledError 后通常要重新抛出。

### P07　一个查询失败，要不要取消其他查询？

看业务。四份材料缺一不可时，Python 3.11+ 的 TaskGroup 遇到普通子任务异常会取消同组其余任务并等待清理。gather 默认把首个异常交给等待者，其他任务仍可能继续。可选来源允许部分结果时，逐项标出不可用原因，避免把失败当成查无记录。

### P08　如何避免生成速度远大于浏览器消费速度？

生产者与写响应的协程之间使用有界 asyncio.Queue，队列满时 await put 会等待。文字增量需要保序，可合并相邻文本块。客户端断开时取消生产任务并关闭上游流，否则消费者退出后，生产者可能永久等在满队列上。

[Python asyncio 文档](https://docs.python.org/3/library/asyncio-task.html) · [CPython 实现](https://github.com/python/cpython/tree/main/Lib/asyncio) · [FastAPI 官方并发指南](https://fastapi.tiangolo.com/async/) · [FastAPI 源码](https://github.com/fastapi/fastapi)

<a id="vue-lab"></a>

## Vue 3 · 为什么重新打开 A 会话看到的是旧答案？

[查看实验](race.mjs)。在本目录运行以下命令。使用 Node 20+，依赖装在临时目录，实验无需浏览器。

```sh
lab=$(mktemp -d)
cp race.mjs "$lab/"
npm install --prefix "$lab" vue@3.5.13
node "$lab/race.mjs"
```

预期输出为 `{ before: 'A:old', after: 'A:new' }`。实验用手动完成的 Promise 模拟乱序响应，实际执行 Vue 的 ref、watch 和清理回调。

### V01　已经比较会话 ID，为什么还会串消息？

请求顺序是 A₁、B、A₂，返回顺序是 A₂、B、A₁。最后一次旧响应与当前会话都叫 A，检查 ID 仍会误放行。每次请求要有独立版本号或失效标记。实验用同步监听模拟三次独立切换，避免同一轮更新被批处理合并。

### V02　watch 和 watchEffect 如何选？

切换会话只想监听 taskId 时，用 watch 显式指定来源，读取加载状态不会意外增加请求。watchEffect 自动收集同步执行期间访问的响应式依赖，异步回调第一次 await 之后才读取的字段不会被这次自动追踪。

### V03　如何停掉旧请求并避免迟到写入？

在 watch 回调开始时注册清理函数。清理时让请求失效，并通过 AbortController 中止 fetch。即使请求已经完成、解析工作仍在继续，也要在提交结果前检查版本。旧请求的 catch 和 finally 同样不能重置新请求的错误和 loading 状态。

### V04　ref 和 reactive 在替换整份报告时有什么区别？

用 ref 保存当前报告，可通过 report.value = next 替换整个对象。若把 reactive 变量重新赋给另一个代理，原有订阅仍指向旧对象。解构普通响应式对象的标量属性也可能失去关联，可保留属性访问或用 toRefs。

### V05　为什么每个 token 都到达了，页面仍然卡顿？

流式回调可能跨多个浏览器任务，Vue 的同轮批处理无法消除所有重绘。先把增量存入缓冲区，每个动画帧合并更新一次，完成事件到达时主动清空缓冲。对长历史只渲染可见区，避免每个片段都重新解析整篇 Markdown。

### V06　追加消息后马上滚动，为什么总差一条？

响应式状态变化与 DOM 更新有时间差。更新后 await nextTick() 再读取高度。图片延迟加载仍会改变布局。先记录用户是否接近底部，正在阅读历史时只提示新消息。

### V07　为什么工具卡片会继承上一条的展开状态？

用列表下标作 key，插入重试记录后旧组件可能被复用于另一条数据。使用稳定的 run_id、call_id 和 attempt 组成唯一键。持续更新同一次调用时保持键不变，避免反复卸载。

### V08　断开页面订阅等于用户取消任务吗？

切换会话通常只停止本页接收，后台任务仍可继续。用户主动点取消时，单独调用服务端取消接口，等确认后再展示终态。组件卸载时释放连接、计时器和动画帧。已有的 [取消与审批设计](../05-function-calling/08-streaming-and-hitl.md#part-2) 解释服务端处理。

[Vue 监听器](https://vuejs.org/guide/essentials/watchers.html) · [响应式基础](https://vuejs.org/guide/essentials/reactivity-fundamentals.html) · [性能指南](https://vuejs.org/guide/best-practices/performance.html) · [Vue Core 源码](https://github.com/vuejs/core)

## 最后一问 · 怎么证明问题修好了？

让 A 的第一次查询最后返回，再模拟某个非必需来源超时。后端检查实际并发峰值和剩余任务，前端检查当前会话、内容、错误提示和加载状态。两端通过 run_id 关联到 [同一条执行轨迹](../06-observability/02-java.md)。只验证最终文本会漏掉旧请求提前关掉加载提示的问题。
