---
id: S_12_xiaoyi-connection-lifetime
title: 小艺 WebSocket 连接归属规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/xiaoyi]
files: [agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py]
---

# 小艺 WebSocket 连接归属规约

最近一次修订日期：2026-12-30。[实施依据](../../features/F_20261230_1706_xiaoyi-connection-lifetime.md)
及[故障证据](../../bugfix/channel_manager/B_20261230_1706_xiaoyi-connection-lifetime.md)。

## 连接与发送

以下约束适用于同一个 `XiaoyiChannel` 实例内的 `ws_url1`、`ws_url2`，两路独立。

- I-1：地址标识重连位置，不是连接身份。`clawd_bot_init` 必须先于业务帧和应用心跳。
  其他写入允许等待首帧；取得发送锁后，只能写入等待前选中的、仍在登记的连接。
  失效按该路发送失败处理。`send_agent_response_to_all` 只要有一路写成功即可返回，全部失败则报错。
- I-2：首帧失败或取消、接收结束或异常、心跳失败，都须先撤销本连接的发送资格再等待关闭。
  空地址槽不代表可用。旧连接只能收回自己的心跳和锁，不能关闭同键后继或清除另一路。
- I-3：停止先撤销本轮登记，再等待旧连接关闭。迟到的建连结果不得登记，迟到的首帧完成不得
  启动心跳，已经失去归属的接收循环不得派发下一帧。仅当前重连任务可在正常关闭或异常后退避重试。
- I-4：以每帧开始广播时的连接为准。等待前一路发送或本路文件上传期间加入或替换的连接
  不能接收本帧；后续广播重新选择。手机指令有一路写成功即返回 `True`，否则返回 `False`。

不保证撤回已开始的传输或业务回调，不定义多帧批次的路由、重放、手机在线状态或平台回执。
回归入口：`tests/unit_tests/channel/test_xiaoyi_connection_lifetime.py`。
