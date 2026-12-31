---
id: S_04_websocket-connection
title: 南向 WebSocket 连接规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files: [agent_gateway/southbound/data/websocket.py]
---

# 南向 WebSocket 连接规约

最近一次修订日期：2026-12-31。

## 握手与重连

- 显式 `disconnect()` 推进连接代次。等待重连锁、拨号及首帧处理均受代次约束。过期的成功握手和旧等待者以
  `RequestNotSentError` 结束，不能在新连接上发送。原拨号失败或取消仍向调用方传播。
- 拨号返回时如已断开，拨号方关闭未发布的套接字。已发布的套接字由断开路径关闭。
  过期首帧不得更新就绪状态、触发运行时通知或启动接收任务。
- 传输故障只退役当次握手，握手方回收被移除的套接字。没有显式断开且没有替换连接时，
  保留原地址、请求头和重连能力，允许下一请求重试；已退役的排队请求不能复用新连接。
  见[实施记录](../../features/F_20261230_1312_websocket-handshake-retirement.md)。

## 任务与退出

- `WebSocketConnection` 持有接收、推送和断连通知任务及取消标记的到期计时器，不把最终收尾留给调用方。
- 非流式响应正常消费后可以立即复用请求 ID。弃单或流结束后，连接在两秒内丢弃同 ID 的迟到响应，即使新队列已经注册。
  窗口内重复弃单不延长窗口，也不得提前结束后续窗口。显式 `disconnect()` 撤销计时并清空标记。
- 同一代连接首次致命接收或发送错误撤销连接、通知等待队列并派发一次断连通知。正常 `disconnect()` 不触发。没有运行中的事件循环时允许放弃通知并记录告警。
- 旧代接收任务不得读取新连接。迟到的收发故障不得撤销新连接、唤醒新队列或重复通知；原请求仍按原错误结束，不自动重发。
- `disconnect()` 等待已派发的断连通知完成后再返回；等待期间新派发的通知也纳入同一轮收尾。通知任务本身可以调用 `disconnect()`，不得等待自己造成死锁。
- 断连通知任务已结束即视为完成，不等待完成回调将其移出登记集合。否则立即完成的重复等待可能阻塞事件循环，见[退出回归](../../bugfix/southbound/B_20261230_1329_websocket-callback-drain.md)。
- 取消等待回调的 `disconnect()` 不取消已派发的通知任务；外层取消只终止这次等待。
- 断连通知抛出的普通异常由连接记录，不改变接收、发送或断开路径的异常结果。

## 验证入口

- `tests/unit_tests/gateway/test_e2a_proxy_reconnect.py` 覆盖迟到握手、重连排队、取消清理和同代重试，见[故障记录](../../bugfix/southbound/B_20261230_1312_websocket-handshake-retirement.md)。
- 同一测试文件覆盖旧写入、旧接收与显式断开，见[故障归属回归](../../bugfix/southbound/B_20261230_1329_websocket-failure-owner.md)。
- `tests/unit_tests/gateway/test_agent_client.py` 覆盖断开等待通知、通知内重入断开以及取消外层等待。
- 同一测试文件覆盖正常复用、连续超时和断开后的迟到帧过滤，见 [重复弃单回归](../../bugfix/southbound/B_20261228_2050_websocket-cancel-expiry.md)。
- 同一测试文件覆盖同轮推送排序、尾帧尚未启动时收尾、处理器自行退订和同键恢复，见 [推送任务收尾回归](../../bugfix/southbound/B_20261226_1931_websocket-push-task-owner.md)。
- `tests/unit_tests/gateway/test_managed_websocket_pool.py`、`test_agent_preparation_trace.py` 覆盖托管连接复用与生命周期回归。
