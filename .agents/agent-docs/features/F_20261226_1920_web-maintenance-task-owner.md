---
id: F_20261226_1920_web-maintenance-task-owner
title: Web 后台任务统一持有配置刷新与项目预热
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 复用 Web 模块已有任务登记入口，不改变 RPC 和南向契约或停机策略。
---

# Web 后台任务统一持有配置刷新与项目预热

2026-12-26，Refs #121。`app_web_handlers` 已有 `spawn_background_task`，但配置缓存刷新和
项目变更后的预热同步直接创建任务，调用方不保存返回值。两处改为复用现有入口，由同一集合
持有任务至结束，完成或取消时注销，未被协程处理的异常走现有日志。

探活配置写回和持久渠道绑定继续使用原回调，保留项目创建、移除和恢复对预热开关及成功结果的判断。
任务名、发送时机和请求内容不变。与[宿主预热](F_20261224_1424_application-prewarm-lifecycle.md)
分开：Web 仍即时发起单次同步，不加入周期或防抖任务。已有等待缓存清理完成的路径不改为后台执行。

## 验证

Windows、Python 3.14.0，基线 `0aca99c8d` 和候选使用同一锁定环境。`python -m pytest --no-cov -q -o log_cli=false`
运行 `tests/unit_tests/test_web_http.py` 和 `tests/unit_tests/gateway/` 下的 `test_app_web_handlers.py`、
`test_persistent_web_bindings.py`、`test_config_saved_effects.py`、`test_config_save_legacy_worker.py`、
`test_application_assembly_contract.py`、`test_health_check_service.py`、`test_lifecycle_handlers.py`：
原基线 757 通过，候选 761 通过。

- 4 个新增用例从注册的 Web 方法进入，暂停南向请求，核对响应、任务登记、请求内容和完成后注销。
  在原实现上均因任务未登记而失败。证明的是生命周期归属，不代表线上发生过任务丢失。
- 进程内替换缓存清理协程，正常、取消和抛错均只响应一次，任务结束后均移除，只有抛错记录一次警告。
  关闭预热或项目创建失败时未调度同步。
- 未连接真实 AgentServer，不验证实际预热效果。沿用原有持有至结束的策略，不增加超时或停机排空；
  任务入口、南向请求生命周期或宿主停止策略变化时需复核。
