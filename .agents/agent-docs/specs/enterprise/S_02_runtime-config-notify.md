---
id: S_02_runtime-config-notify
title: 企业运行时配置刷新通知规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/config/manager_config/routers]
files: [agent_gateway/enterprise/config/manager_config/routers/runtime_notify.py]
---

# 企业运行时配置刷新通知规约

## 通知与任务

- Enterprise 配置写回先失效 Gateway 进程缓存，再按既有防抖周期安排一次 Runtime 配置刷新通知。
- 防抖定时器到点后，在当前事件循环创建 Runtime `config_refresh` 任务；任务完成前由通知模块保留强引用，完成后移除。
- 通知模块不拥有进程停机顺序，不额外等待已创建的刷新任务；事件循环取消与关闭语义保持不变。

## 验证入口

- `tests/unit_tests/enterprise/test_runtime_config_notify.py` 覆盖当前循环任务的持有与完成释放。
- `tests/unit_tests/gateway/test_enterprise_link_mtls.py` 覆盖企业 link profile 与 HTTP 调用边界。
