---
id: F_20261230_1554_im-workspace-probes
title: IM 工作区附件筛选与线程探测分离
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms, channel_manager/im_platforms/dingtalk, channel_manager/im_platforms/feishu]
files:
  - agent_gateway/channel_manager/im_platforms/workspace_files.py
  - agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
  - tests/unit_tests/channel/test_im_workspace_probes.py
  - tests/unit_tests/channel/test_dingtalk_file.py
  - tests/unit_tests/channel/test_feishu_workspace_files.py
  - tests/unit_tests/gateway/test_dingtalk_workspace_file_detection.py
designs: [D-20261230-1531-im-workspace-probes]
---

# IM 工作区附件筛选与线程探测分离

2026-12-30，Refs #121。`2616fd3d5` 上实施方案 A。沿用
[原候选决策](F_20261219_1534_im-workspace-file-dedup.md)和钉钉
[上传读取分工](F_20261230_1400_dingtalk-upload-io.md)，只调整调用方的文件探测。
同步和异步解析共用候选构造与目录边界检查。两渠道的私有检测方法改为异步，保持原有
正则匹配和发送顺序。飞书等探测结束再读取请求记录；钉钉共用路径检查和凭据复查。

有候选时一次线程调度，钉钉每个非空待检查路径和失败通知各另一次。无候选不调度，
不引入额外网络请求。等待期间取消不会停止工作线程，线程未持有渠道状态。
验证中补充停机及 HTTP 客户端变化检查，未改变方案方向。详见
[规约](../specs/channel_manager/S_09_im-workspace-probes.md)和
[故障对照](../bugfix/channel_manager/B_20261230_1554_im-workspace-probes.md)。

## 验证

Windows、Python 3.14.0、pytest 9.1.1，运行 `python -m pytest --no-cov -q -o log_cli=false
--tb=short --show-capture=no -rsf --durations=3`。选择 `tests/unit_tests` 下 `test_*dingtalk*.py`、
`test_*feishu*.py`、`test_workspace_file_candidates.py`、`test_im_workspace_probes.py`（新增）、
`test_im_inbound_allow_and_dedup.py`、`test_im_stream_whitespace.py`、`test_im_telemetry_events.py`、
`test_protocol_runtime_import_contract.py`、`test_channel_manager_file_fanout.py`、
`test_channel_dispatch_contracts.py`、`test_optional_channels_lifecycle.py`。

- V1 至 V3：覆盖无候选、单次批量调度、文件线程、投递顺序、去重、取消、停机、
  替换服务、禁用上传、缺失文件以及通知。另以本机 HTTP 和实际钉钉文件服务复核：
  首个上传失败后，通知 200 和 503 各 3 次，首次发送及重投顺序与独立基线一致。
- V4：基线 621 通过，候选 638 通过；各 4 项因 Windows 文件名和符号链接权限限制跳过。
  反向依赖守卫包含测试，基线外新增 0 处。

未跑全仓、真实 IM、AgentServer、企业集群或慢卷压测；线程排队仍可能增加本次等待时间。
不推断线上延迟。飞书显式附件登记和上传文件服务内部的大小检查不属于此次变更。
