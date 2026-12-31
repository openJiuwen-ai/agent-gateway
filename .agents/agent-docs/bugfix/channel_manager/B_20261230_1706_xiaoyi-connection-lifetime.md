---
id: B_20261230_1706_xiaoyi-connection-lifetime
title: 小艺首帧中断后继续写旧连接，旧心跳可能关闭新连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/xiaoyi]
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py
  - tests/unit_tests/channel/test_xiaoyi_connection_lifetime.py
designs: [D-20261230-1659-xiaoyi-connection-lifetime]
---

# 小艺首帧中断后继续写旧连接，旧心跳可能关闭新连接

## 现象与根因

在 `2616fd3d5` 暂停 `clawd_bot_init`，启动一次 `send_agent_response_to_all`，再让首帧
抛出 `OSError` 或取消连接任务。退出 WebSocket 上下文后再广播一次。两种时序下，替身都记录到
两次退出后的写入尝试。初始化不在清理范围内，连接和锁留在表中，等锁者也已取得旧连接引用。
这是离线复现的调用次数，不代表平台收到了两条消息。

另用事件延迟旧心跳的失败，停止并重新启动同一个实例后才放行。旧心跳按地址查找关闭目标，
新连接的 `close` 被调用一次。旧接收任务的无条件清理也会把后继登记置空。

另在双路命令第一路写入中重启。地址列表没有绑定原对象，旧帧被发往新第二路，甚至会把第一路失败
误判为部分成功。若在第一路等待期间才首次登记第二路，直接遍历连接表还会抛出字典大小变化异常。
文件引用在上传期间遇到同地址重连也会误发。

## 修复与证据

按关联设计让初始化和接收共用清理。仅修 `finally` 不够：等锁者仍能写旧连接，而且心跳异常到
网络关闭完成之间仍有发送窗口。两条退出路径都在等待前撤销原对象，等锁者在锁内复核。
广播按连接快照逐路复核，上传后再次复核。详见[连接规约](../../specs/channel_manager/S_12_xiaoyi-connection-lifetime.md) I-1 至 I-4。

`test_xiaoyi_connection_lifetime.py` 的 21 例在干净基线 16 失败、5 通过。修复后全部通过，
首帧失败或取消仅记录首帧尝试，迟到心跳不再关闭后继，替换后的连接收不到旧帧，正常第二路仍可成功。环境、入口和限制见
[实施记录](../../features/F_20261230_1706_xiaoyi-connection-lifetime.md)。
