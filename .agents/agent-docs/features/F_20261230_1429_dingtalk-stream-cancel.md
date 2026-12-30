---
id: F_20261230_1429_dingtalk-stream-cancel
title: 钉钉 Stream 任务取消归属
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py, tests/unit_tests/gateway/test_persistent_dingtalk_transport.py]
designs: [D-20261230-1417-dingtalk-stream-cancel]
---

# 钉钉 Stream 任务取消归属

## 决策与影响

按 [D-20261230-1417-dingtalk-stream-cancel](../designs/active/D-20261230-1417-dingtalk-stream-cancel/design.md)
采用渠道内监督任务，接管[原记录](F_20261225_1328_dingtalk-stop-task-drain.md)范围外的流任务取消，
保留回调排空与依赖关闭顺序。每个已启动实例增加一个任务，不增加每帧处理或改变应用层超时。
`start()` 和 `stop()` 共享监督任务；只有 `_run_stream` 取消本轮 SDK 任务。首次等待 0.1 秒，
后续间隔翻倍且不越过同一截止点。SDK 已结束则直接读取结果，未结束则超限后观察迟到异常。
未采用全局缩短超时。按修订设计以 `wait` 取代初版的 `shield`，原因见
[故障记录](../bugfix/channel_manager/B_20261230_1429_dingtalk-stream-cancel.md)。无其他设计偏差。
资源边界见 [S_06](../specs/channel_manager/S_06_dingtalk-stream-cancel.md)，同步中英文单进程装配说明 P2-D。

## 验证

检视补充：在等待流监督任务时连续取消 `stop()`，校验监督任务正常取消和异常退出两种结果；
均须先关闭 WebSocket、SDK 和 HTTP 再传播取消。流关停用例显式标记 asyncio。

2026-12-30，干净 `79b941aa1` 与同基线 `codex/dingtalk-stream-cancel-20261230`，
Windows、Python 3.14.0、pytest 9.1.1、dingtalk-stream 0.24.3、websockets 15.0.1。

V1：用 `test_optional_channels_lifecycle.py` 的 `_owner()` 和 `manager.set_conf` 启动单个钉钉实例。
保留 SDK `start()` 和真实 WebSocket 握手收包，将 `open_connection` 替换为本机临时端口和测试票据，
用保活替身通知连接就绪。每次新建实例，从停止入口计时至返回，单位秒。

| 入口 | 样本数（每版） | 基线中位数 | 候选中位数 |
| --- | ---: | ---: | ---: |
| `_close(owner)` 全停 | 3 | 5.0102 | 0.1090 |
| `set_conf` 清空应用 | 3 | 5.0102 | 0.1048 |
| `channel.stop()` | 3 | 5.0085 | 0.1132 |
| 服务端暂停读 450 毫秒后恢复，全停 | 1 | 5.0076 | 0.4600 |

两版均每次只建连一次，WebSocket 关闭码 1000，HTTP 已关闭，收尾后启动、流和后台取消等待任务均结束。
以上是本机对照，不是线上延迟承诺。

V2、V3：`python -m pytest --no-cov -q -o log_cli=false` 运行 `tests/unit_tests/` 下全部 `*dingtalk*.py`、
`test_im_inbound_allow_and_dedup.py`、`test_im_stream_whitespace.py`、`test_im_telemetry_events.py`、
`test_protocol_runtime_import_contract.py`、`test_optional_channels_lifecycle.py`。基线 399 通过、候选 403 通过，
均因 Windows 文件名冒号与符号链接权限跳过 2 项。新增回归覆盖两种取消入口、交叠取消、
拒绝退出后关闭 HTTP 与迟到异常；原 SDK 失败与缺依赖运行记录通过。反向导入守卫含测试无新增。

未验证全仓、真实钉钉、AgentServer 或企业集群。同步建连阻塞和 SDK 派生的保活、消息任务不在本次控制范围。
SDK 取消策略、WebSocket 关闭、Python 任务行为或宿主停机顺序变化后须重新验证。
