---
id: F_20261219_1534_im-workspace-file-dedup
title: 钉钉和飞书按回复去重工作区文件候选
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/im_platforms
files:
  - agent_gateway/channel_manager/im_platforms/workspace_files.py
  - agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
  - tests/unit_tests/channel/test_workspace_file_candidates.py
designs: []
design_note: IM 渠道内部复用文件筛选逻辑，沿用现有配置、事件和各渠道的候选提取规则。
---

# 工作区文件候选去重

2026-12-19，Refs #121。`chat.final` 兜底发送时，钉钉对每次引用都解析工作区
及候选文件；飞书对已解析的文件再次解析，缺失文件也重复检查。未找到独立的
候选筛选 spec。本次优化从渠道提取候选到返回待发送路径的过程。

## 决策

两个渠道各自保留文件名、扩展名、引号和完整路径的匹配规则。共享的
`resolve_workspace_files` 先收集完整路径，再收集工作区下的裸文件名。拒绝
路径分隔符和本机盘符，以免把相对路径当作裸文件名。按原顺序去重后，
仅在有候选时解析一次工作区根目录。逐个解析真实路径，核对目录边界和文件
类型，再折叠指向同一文件的不同路径。单个候选解析失败不影响后续文件。

临时字典空间与不同候选数成正比。未采用跨消息缓存，文件创建、删除或链接
变更应在下一次检测时生效。已有请求级发送记录仍由各渠道管理。

## 验证

Windows、Python 3.14、agent-core `c08d6f8a`、agent-protocol `3d70ab8a`。
基线 `1c2f9934d` 的两个文件检测测试文件通过 17 项、跳过 3 项。新增的
两项重复解析断言在基线失败，两项顺序断言通过。使用同样的临时目录场景，
对存在和不存在的带引号文件名各引用 100 次，计数 `os.path.realpath`：
钉钉 400 次降至 3 次，飞书 302 次降至 3 次，均只返回存在的文件。
计数限于检测阶段，不包含请求去重和上传。

候选运行 `python -m pytest --no-cov`，覆盖 `tests/unit_tests` 下文件名含
`feishu`、`dingtalk` 的测试以及 `test_im_telemetry_events.py`、
`test_workspace_file_candidates.py`，352 项通过。Windows 文件名不支持冒号，
符号链接创建权限不足，共跳过 3 项。首次收集时钉钉 SDK 在 Python 3.14
触发 SyntaxWarning；单独导入 SDK 后按原 pytest 配置运行。

模拟飞书 `send` 的 `chat.final`，验证已发送、重复及缺失候选都不会再次交给
文件卡片接口。钉钉在基线和候选均会在构造兜底消息时因缺少必填参数而失败，
本次只验证至文件筛选，发送链路单独跟踪。未调用真实平台服务。
