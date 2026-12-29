---
id: F_20261223_0133_local-env-staged-tip
title: 删除 local_env_config 里无写入方的 staged tip 机制
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/common]
files:
  - agent_gateway/common/local_env_config.py
  - tests/unit_tests/gateway/test_secrets_registry.py
designs: []
design_note: 纯删除无调用方的两阶段 tip 机制，不改在用读写路径、导出或契约，按 jw-coding-flow 评估无需独立设计。
---

# 删除 local_env_config 里无写入方的 staged tip 机制

2026-12-23，Refs #121。`agent_gateway/common/local_env_config.py` 长期带着一套两阶段 tip 写入机制：
`stage_env_overrides` 把 env reload 载荷合并进 `_staged_bags`，`promote_staged_env` 再把它落到 active，
`effective_tip` 读 `active ∪ staged`。基线里没有任何写入方，`_staged_bags` 恒为空，四个公开函数
（`stage_env_overrides` / `get_staged_env` / `clear_staged_env` / `promote_staged_env`）零引用，
读路径里的 staged 合并因此是恒等操作。这套机制与在用的 overlay seal、tip 读写、进程基线混在同一个模块，
读代码或改代码时都要先分辨哪些还在用。

本轮删除确认零引用的机制：生产代码 +7/−79（`git diff --numstat` 口径，2 个文件，含注释与 docstring 措辞更新）。

## 删除内容

| 位置 | 删除 | 说明 |
| --- | --- | --- |
| 模块级 | `_staged_bags` | 恒为空的 staged 存储 |
| 写入口 | `stage_env_overrides`、`promote_staged_env` | 两阶段写入，无任何调用方 |
| 读入口 | `get_staged_env`、`clear_staged_env` | staged 观测与清理，无任何调用方 |
| `effective_tip` | staged 合并 | 改为直接返回 `get_active_env(...)`，与 staged 恒空时的行为一致 |
| `_ActiveEnvDict.clear()`、`reset_local_env_state_for_tests()` | `_staged_bags.clear()` | 测试隔离辅助随之简化 |
| 模块 docstring / 注释 | “Tip formula B”“active ∪ staged”“formula B tip” | 改为 “Effective tip: active[(sid, aid)]”，并同步 readers 小节标题与 `get_local_config` docstring |

## 保留的路径（逐个核实仍在用）

- `effective_tip` 的三个读点：`get_os_environ`、`export_agent_environ`、`get_local_config`。
- `get_active_env`（`effective_tip` 现在委托给它）、`set_os_environ`、`update_process_baseline`、
  `bind_task_env_overlay` / `reset_task_env_overlay` / `is_task_env_overlay_bound`、`ENV_CONFIG_DICT`、
  `reset_local_env_state_for_tests` 均未改动。
- `_EMPTY_OMIT_ENV_KEYS`、`_plaintext_tip_value`、`_pop_bare_if_default_default`、`_stringify_env_value`
  仍被 `update_process_baseline`、hydrate 与 `set_os_environ` 路径使用，保留。

## 核实方式（删除无效路径前）

- **gateway 全仓**：`rg -w` 对 4 个删除符号与 `_staged_bags` 全仓（含 `docs/`、`scripts/`、`tests/`、`st_test/`、
  `examples/`）确认无命中；唯一命中是 `tests/unit_tests/gateway/test_secrets_registry.py` 模块 docstring 里的一句
  文字提及，同步改为不再指向已删除函数。
- **母仓**：两个 jiuwenswarm 检出（`D:\repo\gitcode\jiuwenswarm` @ `a693d6a0c8d7e3f76b7886677ffdb18b7763334f`、
  `D:\repo\gitcode\jiuwenswarm-ref` @ `4771ebb77e88c2a8082595d6bd061eb56e24938a`）对 4 个符号、`_staged_bags`、
  `effective_tip`、`get_active_env`、`ENV_CONFIG_DICT` 全部零命中；母仓 `jiuwenswarm/common/local_env_config.py`
  只是 `sys.modules[__name__] = agent_gateway.common.local_env_config` 转发别名，不按名字列举符号。
- **依赖面**：`.venv/Lib/site-packages` 与钉住的 agent-core 源码树对 4 个符号零命中。
- **导出面**：模块没有 `__all__`；`agent_gateway/common/__init__.py` 不 re-export 该模块；`docs/` 与
  `.agents/agent-docs/`（specs / features / designs）对 staged tip 无描述。
- **动态注册**：生产侧对 `local_env_config` 的引用只有 6 处具名 `from ... import`（`read_env`、
  `is_sensitive_env_name`、`encrypt`、`decrypt`、`set_os_environ` + `update_process_baseline`，其中 2 处在函数内延迟导入），
  测试侧 3 处模块/具名导入；没有 `getattr` 或字符串方法名分发。

## 决策

- **只删 staged 机制，不动在用读写**：`set_os_environ`、overlay seal、进程基线与 hydrate 路径一行未改。
- **`effective_tip` 保留并委托 `get_active_env`**：三个读点继续用同一入口，避免把删除扩散成读路径改名；
  两者在基线里本就返回同一份 active 拷贝（staged 恒空），`_bag` 的建袋副作用也一致。
- **不删除 `get_active_env`**：它与 `effective_tip` 同为零外部引用，但属于本轮问题之外的公开读入口，
  留给后续按公开面证据单独判断。
- **注释与 docstring 措辞同步**：“Tip formula B”“active ∪ staged”“formula B tip” 指向已删除语义，
  同轮改为 active tip，避免留下悬空概念。
- **不新增测试**：删除没有可观察行为可测；正确性由零引用核实 + 导入冒烟 + 现有用例与全量回归不变证明，
  与前几轮删除孤儿代码的做法一致。

## 验证

- **导入冒烟**：模块可导入；`effective_tip` / `get_active_env` 仍在，4 个 staged 符号已消失；
  `set_os_environ('DEMO_TIP_KEY', 'v1', service_id='s', agent_id='a')` 后 `effective_tip('s', 'a') == {'DEMO_TIP_KEY': 'v1'}`、
  `get_os_environ('DEMO_TIP_KEY', service_id='s', agent_id='a') == 'v1'`。
- **定向运行**：env / secret 相关 6 个文件（`test_secret_store`、`test_secrets_registry`、`test_dotenv_early`、
  `test_task_asr`、`common/test_env_registry`、`common/test_env_names`）95 passed。
- **全量单测** `pytest tests/unit_tests --no-cov -n 4`：候选 9899 通过 / 48 失败 / 38 跳过 / 7 错误（9992 项）；
  基线 junit 9901 通过 / 46 失败 / 38 跳过 / 7 错误（9992 项）。junit 逐项比对 baseline-only 0、candidate-only 2：
  `extensions_v2/test_gateway_file_transfer::test_import_preparation_refuses_a_target_changed_while_waiting[disconnect]`
  与 `test_startup_review_regressions::test_failed_migration_preserves_legacy_jobs_and_starts_once[catalog_hangs]`。
  两棵树各隔离复跑这两个用例 3 次：file_transfer[disconnect] 候选 2 失败 1 通过、基线 2 失败 1 通过（既有抖动家族）；
  startup_review[catalog_hangs] 两棵树各 3 次全部通过，候选整文件 37 passed，属并行负载下的抖动。
  本轮只改 `local_env_config` 的 staged 机制，与两者无关。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。未运行 integration 与 `st_test`。

## 遗留

- `get_active_env`、`export_agent_environ`、`set_local_config`、`get_task_env_overlay` 同样零外部引用，
  但属于公开读/写入口，本轮不动。
- 母仓 `jiuwenswarm/common/local_env_config.py` 仍是转发别名，母仓侧未发现使用方；是否退役由母仓决定。
- 未运行 integration 与 `st_test`。
