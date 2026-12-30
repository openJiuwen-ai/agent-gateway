---
id: F_20261230_1706_xiaoyi-connection-lifetime
title: 小艺按连接实例管理发送资格和心跳
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/xiaoyi]
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py
  - tests/unit_tests/channel/test_xiaoyi_connection_lifetime.py
designs: [D-20261230-1659-xiaoyi-connection-lifetime]
---

# 小艺按连接实例管理发送资格和心跳

2026-12-30，Refs #121。[设计](../designs/active/D-20261230-1659-xiaoyi-connection-lifetime/design.md)
对应[连接规约](../specs/channel_manager/S_12_xiaoyi-connection-lifetime.md)。
这是独立的连接生命周期决策，不替代[推送窗口](F_20261228_2117_xiaoyi-push-window-owner.md)
或[任务终态](../bugfix/channel_manager/B_20261228_1546_xiaoyi-processing-final.md)规则。

## 执行与取舍

`_connect` 持有本次心跳引用，首帧与接收共用退出路径。保留原先首帧占锁、业务消息排队的行为，
避免延迟登记导致原可成功的消息丢失。`_safe_ws_send` 在锁内复核连接，一次发送增加一次字典查询。
每个入站帧派发前也复核一次；不增加网络往返或跨地址锁。

`stop` 在首次等待前更换连接表，旧握手凭表身份识别停止；重连循环按任务身份决定是否继续。
普通断连保留已有的空槽语义。开发时故障注入还显示，心跳失败后等待
`close` 也允许等锁消息继续写入，因此在这里与连接退出复用 `_retire_connection`。
未偏离设计目标。没有为停止增加对任意入站业务回调的等待。

检视时补充 V5：仅锁内复核仍会让旧广播在第一路挂起后按地址重新选择第二路。20 处广播
改用 `_broadcast_targets`，每帧快照最多两组地址和连接，每路发出前复核一次，保留逐路顺序。
文件上传也跨等待，完成后复核原连接，不改变上传次数或共享文件标识。多帧消息仍逐帧选路。

## 验证与限制

Windows、Python 3.14.0、websockets 15.0.1，比较 `2616fd3d5` 与本次工作树。

- V1 至 V3：`python -m pytest --no-cov -q tests/unit_tests/channel/test_xiaoyi_connection_lifetime.py`。
  最初 12 例基线 9 失败、3 通过，修复后 12 通过。用事件控制首帧、接收、
  关闭和重启，用模块局部等待替身确认 5 秒退避参数与下一连接发送。见[故障记录](../bugfix/channel_manager/B_20261230_1706_xiaoyi-connection-lifetime.md)。
- V4：同一 pytest 入口覆盖 `tests/unit_tests` 下 `test_*xiaoyi*`、`test_im*`、`test_*channel_manager*`、
  `test_*channel_catalog*`、join 校验、协议运行时导入、渠道派发、可选渠道生命周期、
  fanout 来源回退、实时派发及订阅清理共 37 文件，补入 V5 后 696 通过。反向依赖守卫含测试，基线外 0 处。
- V4：本机 `websockets.serve` 两个路径，测试进程把 TLS 上下文替换为 `None`，从 `_create_xiaoyi`
  装配 `xiaoyi_claw`。同一实例启停 5 轮，每轮等两路心跳后调用 `send_xiaoyi_phone_tools_command`。
  对端 10 条连接依次收到初始化、心跳、带本轮任务标识的响应并关闭；每轮等待两组任务结束后登记为空。
- V5：补入重启、第二路加入或替换、首路失败与上传期间换连接等 9 例。修订前候选新增用例中
  7 失败、2 通过。完整 21 例基线 16 失败、5 通过，修订后开启 `PYTHONASYNCIODEBUG=1` 全部通过。

上传使用替身，未连小艺平台、真机或 AgentServer，未验证真实 TLS 握手；不推断平台送达或吞吐变化。
变更发送锁、重连、心跳、装配或 WebSocket 依赖时需重验相应时序和本机双路帧。
