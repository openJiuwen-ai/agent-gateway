---
id: F_20261230_1409_dingtalk-callback-retirement
title: 钉钉注册停用后拒绝迟到的 SDK 回调
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py, tests/unit_tests/gateway/test_persistent_dingtalk_transport.py, tests/unit_tests/gateway/test_dingtalk_lifecycle_delivery.py]
designs: [D-20261230-1406-dingtalk-callback-retirement]
---

# 钉钉注册停用后拒绝迟到的 SDK 回调

## 决策和影响

按 [D-20261230-1406-dingtalk-callback-retirement](../designs/active/D-20261230-1406-dingtalk-callback-retirement/design.md)
实现方案 A，无设计偏差。局部替代 [原停机策略](F_20261225_1328_dingtalk-stop-task-drain.md)
的循环扫描，保留已登记任务的有界取消等待。入口、ACK 与去重范围见
[S_05](../specs/channel_manager/S_05_dingtalk-callback-retirement.md)，中英文 `gateway-single-baseline.md`
的 P2-D 同步说明了停机行为。

`DingTalkChannel` 持有 `_InboundSession`，SDK 注册的两种处理器保存本轮引用。只用 `_running`
无法将旧处理器与重新启动的处理器区分开。停止在首次等待前关闭入口，重新注册新建状态，不再
依赖“任务集合为空”推断 SDK 已停止回调。每次消息增加本轮标志检查，普通下载完成或异常后复查。
新旧处理器不共享普通消息去重记录，旧下载不会压掉新一轮重投。正常配置替换本来就重建渠道实例。

## 验证和边界

2026-12-30，`77a34a4bd` 与同基线 `codex/dingtalk-callback-retirement-20261230`，Windows、
Python 3.14.0、pytest 9.1.1、锁定的 dingtalk-stream 0.24.3。未使用外网或真实凭据。

- V1、V2：真实 SDK 注册，模拟连接、下载与 HTTP 关闭。在流取消、关闭 HTTP、停止后和重新注册后
  调用旧处理器的 `raw_process`，核对消息 ID 与错误 ACK。旧附件成功和落盘异常均不再派发或回消息；
  同 ID 在新一轮投递两次只派发一次。另经 SDK `route_message` 解析及编码的帧对照见
  [故障记录](../bugfix/channel_manager/B_20261230_1409_dingtalk-callback-retirement.md)。
- V3：已交宿主的群事件完成后正常确认，旧处理器拒绝新的订阅事件，未订阅类型仍忽略。
  原先验证迟到任务能被取消的用例改为要求不创建该任务。针对性复跑 9 项通过，含取消超时。
- V4：`pytest --no-cov` 覆盖 `tests/unit_tests` 的 `*dingtalk*.py`、`test_im_inbound_allow_and_dedup.py`、
  `test_im_stream_whitespace.py`、`test_im_telemetry_events.py`、`test_protocol_runtime_import_contract.py`、
  `test_optional_channels_lifecycle.py`。基线 391 通过、候选 396 通过，均有两项 Windows 路径限制
  跳过（冒号、符号链接）。含测试的反向导入守卫相对存量基线无新增。

未验证全仓、真实钉钉服务、AgentServer 或云端重投。不会中止已开始的 SDK 下载或宿主调用；
不能保证 ACK 可写回断开的连接，同对象重新注册也不提供跨轮去重。SDK 调度、消息派发、
生命周期或去重规则变化时重验上述场景。
