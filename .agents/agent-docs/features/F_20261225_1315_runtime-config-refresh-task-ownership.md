---
id: F_20261225_1315_runtime-config-refresh-task-ownership
title: 运行时配置刷新任务所有权
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/config/manager_config]
files: [agent_gateway/enterprise/config/manager_config/routers/runtime_notify.py, tests/unit_tests/enterprise/test_runtime_config_notify.py]
designs: []
design_note: 单个企业通知模块的引用生命周期修复，不改变防抖、协议或 HTTP 调用，因此无需独立设计。
---

# 运行时配置刷新任务所有权

## 关联依据

- 规约：[企业运行时配置刷新通知规约](../specs/enterprise/S_02_runtime-config-notify.md)。
- 日期：2026-12-25。
- 实际实施范围：防抖定时器派发的 Runtime `config_refresh` 任务由通知模块持有到完成。

## 背景与决策

Enterprise 配置写回后，`_schedule_agentserver_refresh()` 通过 `loop.create_task()` 调用 Runtime。原实现不保存返回任务，事件循环只保留弱引用，而模块也没有调用方等待它；任务可能在刷新过程中被回收，使 AgentServer 继续使用旧配置。

任务现在加入模块级 `_refresh_tasks`，完成后通过回调移除。原有 2 秒防抖定时器、环境变量读取、link profile 处理和 HTTP 请求内容保持不变。

没有让定时器回调持有任务：回调返回后局部引用即消失。没有把刷新改为同步操作：它由定时器回调触发，改成阻塞会冻结该回调所在循环。没有增加停机 drain：该模块只有通知函数和防抖句柄，没有进程生命周期所有者；强引用解决提交后的可达性，loop 继续决定关闭与取消。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/enterprise/test_runtime_config_notify.py --no-cov -q` | 失败：缺少 `_refresh_tasks`，证明测试命中旧行为 | 无 |
| 2026-12-25 / 目标与 link 回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/enterprise/test_runtime_config_notify.py tests/unit_tests/gateway/test_enterprise_link_mtls.py --no-cov -q` | 新回归通过；合计 23 项通过、6 项失败 | 6 项均因当前环境缺少 `openjiuwen.core.extension.conflicts` 或证书链校验条件；相关日志未进入本模块任务路径 |
| 2026-12-25 / 差异检查 | 同一候选 | `git diff --check` | 通过 | 无 |

新增回归证明防抖回调创建刷新任务后，模块在任务完成前持续持有引用，完成后释放。原有 API/HTTP 实现未改动。

## 验证结论与遗留

- 已证明：当前 loop 中的 Runtime 刷新任务不会在完成前失去强引用，完成后不残留。
- 未覆盖：未执行真实 Runtime 服务端到端刷新；未在强制垃圾回收或进程退出条件下验证。
- 已知遗留：无。刷新任务仍遵循宿主事件循环的取消和关闭规则。
