---
id: B_20261228_2058_message-stream-consumer-close
title: 消息发布中断后南向流仍停在上一帧
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [message_handler]
files:
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_message_handler_stream_cancel.py
designs: []
design_note: 仅补齐已有后台消费者的流释放，不改变消息格式、取消协议或会话终态规则。
---

# 消息发布中断后南向流仍停在上一帧

## 现象与根因

`_start_stream_task` 启动的消费者可以在 `publish_stream_chunk` 等待期间被取消，发布本身也可能抛错。
此时上游已经交出当前帧，并未在等待下一帧。退出 `async for` 不会自动等待该生产者关闭。
基线 `df081d333` 上保留分发迭代器引用，取消或发布失败后，任务已经返回，原生流的 `finally` 仍未执行。
此时持有的连接响应队列或扩展资源不能保证已经释放。若没有外部引用，垃圾回收也不能保证与请求清理的先后顺序。

## 复现与回归

`tests/unit_tests/gateway/test_message_handler_stream_cancel.py`：

- `test_stream_consumer_closes_suspended_dispatch_before_releasing_tracking` 使用固定目标客户端和真实业务流包装，
  仅替换原生帧源及发布出口。持有返回的迭代器，首帧发布时取消或抛错，检查源流异步收尾恰好一次、
  当时仍登记原消费者，随后任务和会话索引清空。清理本身抛普通异常时仍保留原结果：取消不报错，发布失败只发原错误。
- `test_interrupted_iterator_without_aclose_keeps_original_error` 覆盖仅提供异步迭代协议的客户端。

修复由消费者等待可用的 `aclose()`，不越过客户端操作私有资源。详见 [实施记录](../../features/F_20261228_2058_message-stream-consumer-close.md)。
调整消费者退出、流包装或任务跟踪释放时需重验；本地退出不证明远端任务已停止。

## 2026-12-28 检视复现

在 `eff109530` 上让流在首帧发布中断后停在异步清理中。取消消费者时，等待 1 秒后消费者仍未退出；
发布失败时，关闭未完成就拿不到原 `chat.error`。直接等待 `aclose()` 把消费者和错误投递都绑到了外部清理上。

`test_interrupted_stream_close_cannot_block_consumer` 通过事件控制关闭，在超时或再次取消后仍暂停清理。
核对消费者可以退出、原错误只投递一次或取消不报错、请求跟踪被清除。再放行关闭任务，核对迟到异常有日志、
后台登记被移除。等待预算仅限制消费者，不保证不配合取消的扩展在同一时间内释放资源。
