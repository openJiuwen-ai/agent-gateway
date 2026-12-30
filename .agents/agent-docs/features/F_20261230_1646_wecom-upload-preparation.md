---
id: F_20261230_1646_wecom-upload-preparation
title: 企微出站文件准备与连接归属
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/wecom]
files:
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_file_service.py
  - tests/unit_tests/channel/test_wecom_upload.py
designs: [D-20261230-1640-wecom-upload-preparation]
---

# 企微出站文件准备与连接归属

2026-12-30，Refs #121。落实 [D-20261230-1640-wecom-upload-preparation](../designs/active/D-20261230-1640-wecom-upload-preparation/design.md)，
当前约束见 [S_11](../specs/channel_manager/S_11_wecom-upload-preparation.md)，
触发条件见[故障记录](../bugfix/channel_manager/B_20261230_1646_wecom-upload-preparation.md)。
本项不替代 [入站媒体下载](F_20261222_1635_wecom-media-download.md)。

## 实施决策

`ChannelManager` 直接投递和 `SessionDispatcher` 选择容器后都等待渠道发送。
企微通道不再检查文件系统；每个待发送路径由文件服务安排一次 `asyncio.to_thread`，
在同一线程完成路径和描述符检查、有界读取、关闭。平台分片预算只在该服务维护。
不调用钉钉的私有读取方法：钉钉群文件拒绝符号链接，异常映射和大小来源也不同。

通道保留路由、去重和连接判定，向服务传入同步检查，不让服务依赖通道对象的私有状态。
仍串行等待 SDK，未将网络操作转移到线程。新增的等待点可被取消，因此把原有容量检查移到
首次等待前，保留同一淘汰数量和顺序。没有目标设计偏差，不涉及配置、协议或持久化迁移。

## 验证范围与证据

Windows、Python 3.14.0、pytest 9.1.1，使用仓库虚拟环境、agent-core `386ec418` 源码、
agent-protocol `3d70ab8a9` 和 wecom-aibot-sdk 1.0.8。对照 `2616fd3d5` 和本记录所列候选差异。

- V1 至 V3：从干净基线用 `-c pytest.ini --import-mode=importlib` 运行候选的
  `tests/unit_tests/channel/test_wecom_upload.py`，核对实际载入的通道文件。11 项失败，3 项兼容用例通过。
  候选 14 项通过，覆盖线程、提前关闭、停机、取消、断连、换客户端、关闭开关、同长度替换、
  增长和截断、超限、空内容、失败重投与去重。
- 检视时对照发现：首版移除 `isfile` 后，数字路径进入扩展名解析会中断后续合法文件。
  `test_numeric_path_does_not_interrupt_remaining_files` 在首版复现，基线通过。通道在去重前排除
  不合法的路径类型，避免把数字当成文件描述符；文件系统检查仍全部留在工作线程。
- `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rsf --durations=4`
  运行 `tests/unit_tests` 下 `test_*wecom*.py`、`test_im*.py`、`test_*channel_manager*.py`、
  `test_group_ack.py`、`test_attachment_persist.py`、`test_protocol_runtime_import_contract.py`、
  `test_channel_dispatch_contracts.py`、`test_optional_channels_lifecycle.py`、
  `test_*session_sharing*.py`、`test_*file*fanout*.py` 的匹配项。
  29 个文件共 599 项通过，含上述 14 项。仓库反向依赖守卫含测试，相对既有基线新增 0。
- V1、V3：从 `send` 发送 `chat.media`，内容按 0 至 255 循环，使用真实 `WSClient`，
  以本地 `send_reply` 替身核对初始化字段、摘要、逐片解码内容、完成回执与目标群视频消息。
  对照两侧的文件读取线程与字节数。空文件、524,289 字节、52,428,800 字节分别产生
  4、5、103 帧，两侧一致；候选读取均在工作线程。52,428,801 字节两侧均为零帧，候选省去整读。

覆盖本地准备、原循环交接与离线 SDK 帧，不代表真实企微或 AgentServer 联调。
文件仍需完整驻留内存，SDK 内部摘要和编码成本未优化，未测线上时延。更换 SDK 分片规则、
通道停机策略或上传调用者后应重验边界与中断场景。
