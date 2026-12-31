---
id: F_20261230_1509_dingtalk-file-batch
title: 钉钉渠道统一收尾文件批次的通知异常
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files:
  - agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py
  - tests/unit_tests/channel/test_dingtalk_file.py
designs: [D-20261230-1505-dingtalk-file-batch]
---

# 钉钉渠道统一收尾文件批次的通知异常

2026-12-30，Refs #121。基于 `2616fd3d5` 实施方案 A，无设计偏差。
`DingTalkChannel._send_file_message` 只在等待通知时捕获普通异常，保留首个异常对象，
其余通知异常只记类型。批末回收后重新抛出，由原有分发和会话共享入口判断失败。
不改为仅记日志，以免 `ChannelManager` 忽略投递失败或 `SessionDispatcher` 误报成功。
不在 `finally` 抛出，避免遮蔽取消。详见 [批次规约](../specs/channel_manager/S_08_dingtalk-file-batch.md)。

## 验证与限制

Windows、Python 3.14.0、pytest 9.1.1、dingtalk-stream 0.24.3。执行
`python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rsf --durations=3`，
选择 `tests/unit_tests` 下的 `test_*dingtalk*.py`，以及 `test_im_inbound_allow_and_dedup.py`、
`test_im_stream_whitespace.py`、`test_im_telemetry_events.py`、`test_protocol_runtime_import_contract.py`、
`test_channel_manager_file_fanout.py`、`test_channel_dispatch_contracts.py`、`test_optional_channels_lifecycle.py`。
基线 431、候选 437 通过，各 2 项因 Windows 文件名与符号链接权限限制跳过。
反向依赖守卫包含测试，基线外新增 0 处。

V1 至 V4 通过发送入口验证显式附件、最终回复、收件人、重投、记录回收、连续异常及取消；
V5 复用既有正常投递、禁用上传、凭据刷新和去重用例。
[故障记录](../bugfix/channel_manager/B_20261230_1509_dingtalk-file-batch.md)保留修前对照及本机 HTTP 证据。
正常发送不增加请求；通知失败后继续串行处理余下文件，会延后向调用方返回错误，
仍受调用方超时和取消约束。未跑全仓、真实钉钉、AgentServer 或企业集群联调。
若上层改为逐文件回执或改变超时、重试策略，应重新核对部分成功语义。
