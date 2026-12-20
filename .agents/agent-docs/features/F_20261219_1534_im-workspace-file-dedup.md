---
id: F_20261219_1534_im-workspace-file-dedup
title: 共享工作区文件候选解析器
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/im_platforms
files:
  - agent_gateway/channel_manager/im_platforms/workspace_files.py
  - tests/unit_tests/channel/test_workspace_file_candidates.py
designs: []
design_note: IM 渠道内部共享文件筛选逻辑，保留各渠道的候选提取规则。
---

# 工作区文件候选去重

2026-12-19，Refs #121。`chat.final` 兜底发送时，钉钉和飞书各自实现了工作区
文件边界检查。未找到独立的候选筛选 spec。本次先抽取共享解析器，渠道提取
候选的规则保持不变。

## 决策

`resolve_workspace_files` 先收集完整路径，再收集工作区下的裸文件名。拒绝
路径分隔符和本机盘符，以免把相对路径当作裸文件名。按原顺序去重后，
仅在有候选时解析一次工作区根目录。逐个解析真实路径，核对目录边界和文件
类型，再折叠指向同一文件的不同路径。单个候选解析失败不影响后续文件。

临时字典空间与不同候选数成正比。未采用跨消息缓存，文件创建、删除或链接
变更应在下一次检测时生效。

## 验证

Windows、Python 3.14。共享解析器测试覆盖完整路径优先、裸文件名顺序、
路径别名折叠、工作区边界及每次调用重新检查文件状态。渠道迁移后的回归在
各自的后续改动中验证。
