---
id: F_20261230_1352_persistent-output-io
title: 将持久投递内置附件校验移出事件循环
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager, application]
files: [agent_gateway/channel_manager/persistent_output.py, agent_gateway/channel_manager/channel_manager.py, agent_gateway/application/services.py, tests/unit_tests/gateway/test_persistent_delivery_admission.py, tests/unit_tests/gateway/test_application_assembly_contract.py]
designs: [D-20261230-1346-persistent-output-io]
---

# 将持久投递内置附件校验移出事件循环

## 决策与影响

2026-12-30，依据 [D-20261230-1346-persistent-output-io](../designs/active/D-20261230-1346-persistent-output-io/design.md)
新增文件校验调度决策，不替代已有后台任务所有权与平台回执规则。无设计偏差。
`assemble_services` 注入 `resolve_output_file_async`，每个进入本地校验的附件增加一次默认执行器调度。
沿用同步校验入口，避免维护两套接受条件。管理器只等待可等待结果，兼容需要循环上下文的同步回调。
装配说明同步至中英文 `gateway-single-baseline.md` 的 P2-C。
当前契约见 [S_03](../specs/channel_manager/S_03_persistent-output-io.md)，
阻塞定位见 [B_20261230_1352](../bugfix/channel_manager/B_20261230_1352_persistent-output-io.md)。

## 验证与限制

基线 `77a34a4bd` 与同基线工作树 `codex/persistent-output-io-20261230`；Windows、Python 3.14.0、
pytest 9.1.1，复用锁定依赖。测试文件均在 `tests/unit_tests/gateway/`。

- V1、V3：受控等待、注销、取消、同步回调和平台键旁路通过。另用真实 `ChannelManager`，
  在 `get_profile_data_dir` 和模拟渠道发送时记录线程，读取 2 MiB + 29 字节的临时文件。
  飞书和钉钉各 10 次，基线 20 次校验在循环线程，候选 0 次；两侧 20 次均返回成功且在循环线程发送。
  这是执行位置对照，不代表上传耗时或吞吐量。
- V2、V4：通过 E2A 编码、消息处理与渠道管理器进入真实文件解析，替身记录发送与 ACK。
  匹配时一次发送，同尺寸内容替换后失败，意外异常返回未知；渠道和投递标识对应。补充异常断言后
  `test_persistent_delivery_admission.py` 单独复跑 14 项通过。
- `pytest --no-cov` 覆盖 `test_persistent_*.py`、`test_application_assembly_contract.py`、
  `test_channel_manager_background_tasks.py`、`test_message_trace_pipeline.py`、
  `test_feishu_lifecycle_delivery.py`、`test_dingtalk_lifecycle_delivery.py` 和
  `test_welink_delivery_reconciliation.py`。基线 335 通过，候选 340 通过，两侧各 1 失败：
  `test_persistent_bindings.py:44` 创建目录符号链接遇 Windows 1314，未执行其后两条断言。
  `scripts/check_no_jiuwenswarm_import.py --include-tests` 对照存量基线无新增。

未运行全仓、真实 AgentServer、IM 上传和企业共享盘联调。默认执行器可能排队；已开始的读取可在
取消后继续。工作区配置按运行期间稳定处理。装配、文件解析、路由或回执链变化时重验上述场景。
