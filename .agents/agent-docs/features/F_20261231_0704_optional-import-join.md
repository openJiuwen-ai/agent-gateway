---
id: F_20261231_0704_optional-import-join
title: 可选渠道配置等待同一次模块导入结束后再传递取消
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/optional_channels.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: []
design_note: 仅修正 application 内私有导入等待的取消隔离，不改变渠道接口、停机顺序或已发布配置的归属。
---

# 可选渠道配置等待同一次模块导入结束后再传递取消

2026-12-31，Refs #121。基线 `8b1b408d1`。本项处理[导入尚未结束时配置清理提前执行](../bugfix/application/B_20261231_0704_optional-import-join.md)，
不替代[按族应用配置](F_20261223_1715_channel-config-dispatch.md)的顺序和分工。

## 决策

`_prepare_channel_module` 仍惰性创建一个线程导入任务。用 `asyncio.wait` 等待完成，
取消只打断等待，函数记录首次取消并继续等待同一任务。未取消时直接读取任务结果，
按原语义返回模块或抛出导入异常。收到取消时，先取走可能的迟到异常再传递首次取消，
避免管理器按普通失败回滚已发布配置。直接等待裸任务仍可使任务先于线程结束；
对原始任务套 `shield` 在 Python 3.14.0 上会额外向事件循环报告迟到异常。

不修改[渠道内存配置回滚](../specs/channel_manager/S_02_channel-config-rollback.md)第 3 条与
[宿主停机顺序](../specs/application/S_01_application-shutdown.md)。重复等待只发生在取消路径，
不影响逐条消息转发。线程永久阻塞、事件循环强制退出和直接取消底层任务不在保证范围内；
不改变取消后同值保存的重启策略。

## 验证与限制

Windows Python 3.11.18、3.14.0，`python -m pytest --no-cov -q -o log_cli=false`：

- `tests/unit_tests/gateway/` 下的 optional_channels_lifecycle、application_shutdown、gateway_shutdown_contract、
  channel_runtime、channel_manager_config、application_assembly_contract、channel_catalog、login_models_bounded、
  ag_ui_db_store 和 `tests/unit_tests/extensions/test_runtime_state_lifecycle.py`（均为 `test_*.py`），各 341 通过。
  4 个导入用例和 6 个既有 Runtime、登录、AG-UI 回归按十种顺序混排，各 100 通过。
- `st_test/testcases_gateway/test_gateway_optional_channels_lifecycle.py` 各 1 通过。
  使用网关子进程与替身 AgentServer，10 个启停事件顺序不变。
- 另在 3.11 的新进程通过真实 `set_conf` 和飞书 SDK 做对照。导入入口通知事件循环后继续执行真实导入，
  保存任务分轮取消三次，随后提交空应用列表。基线在启动探针后 0.94 秒完成清理和停用，
  18.19 秒才完成导入；最终候选在 23.91 秒完成导入，23.92 秒清理、停用，保留首次取消。
  两进程各加载 10,624 个 `lark_oapi` 模块。单次采样只核对顺序，不作性能比较。
- 仓外探针让导入成功、抛 `ImportError` 或自行取消，调用方取消 0、1、2、3 或 8 次，
  有取消时在最后一次取消前或后放行线程。每组重复 20 次，首版 3.14 有 160 次额外异常报告；
  终版两版各 540 次均取回预期结果或异常，无待执行任务和循环异常报告。

反向依赖守卫与主干的 5 处存量相同。未连接真实 IM 账号或 AgentServer。
调整导入、渠道锁或取消传播时，应重跑上述正常、异常与重复取消对照。
