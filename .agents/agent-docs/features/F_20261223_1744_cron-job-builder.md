---
id: F_20261223_1744_cron-job-builder
title: Cron 统一使用 build_cron_job 构建任务
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/runtime/cron]
files:
  - agent_gateway/runtime/cron/cron_job_mutations.py
  - agent_gateway/runtime/cron/store.py
  - agent_gateway/runtime/cron/etcd_store.py
  - agent_gateway/cron/db_store.py
  - tests/unit_tests/gateway/test_cron_store_fail_closed.py
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 移除文件后端的 build_job 浅封装，共享构建函数更名为 build_cron_job；参数契约和存储格式不变。
---

# Cron 统一使用 build_cron_job 构建任务

## 实施与决策

2026-12-23，基于 `8d3f9c001`。`FileCronJobStore.build_job` 原是逐字声明并转发
`build_new_cron_job` 23 个关键字参数的浅封装。按检视意见去除 `build_job` 入口，
共享构建函数 `build_new_cron_job` 更名为 `build_cron_job`；文件、etcd、DB 后端的
`create_job` 与相关测试直接调用 `build_cron_job`，类上不再保留转发别名。
参数契约、校验逻辑和存储格式均不变，不改其他后端或协议。

## 验证与限制

- Windows、Python 3.13.1，core `c08d6f8a`、protocol `3d70ab8a`。`pytest -q --no-cov -o log_cli=false`
  运行 `tests/unit_tests/gateway/` 下 `test_cron_store_fail_closed.py`、`test_cron_db_store.py`、
  `test_cron_etcd_store.py`、`test_cron_factory.py`、`test_cron_controller_project_binding.py`、
  `test_cron_job_mode.py`（169 通过）及 `test_cron_scheduler.py` 全量（204 通过），共 373 通过。
- `test_build_cron_job_validates_without_touching_the_store` 验证构建函数正确构建并校验
  `CronJob`、拒绝模型组且不创建存储文件；原类/实例双入口用例随 `build_job` 一并移除。
- 仓内已无 `build_new_cron_job` 与 `build_job` 残留引用。函数反射名称和 Python 参数绑定
  错误中的函数名改为 `build_cron_job`。未运行全仓或外部服务端到端测试。
