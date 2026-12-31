---
id: F_20261230_1051_user-plane-gate-close
title: 企业用户面门禁等两项连接收尾后再传递取消和错误
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/user_plane_auth]
files: [agent_gateway/enterprise/user_plane_auth/user_plane_gate.py, tests/unit_tests/enterprise/user_plane_auth/test_user_plane_gate.py]
designs: [D-20261230-1048-user-plane-gate-close]
---

# 企业用户面门禁停机

Refs #121。按[连接回收设计](../designs/active/D-20261230-1048-user-plane-gate-close/design.md)实施，无目标偏差。
补充[原门禁记录](F_20261205_1754_enterprise_user_plane_auth.md)的连接复用决策，不改变准入流程。
当前保证见 [S_01 第 5 节](../specs/enterprise/S_01_user_plane_auth.md)。

`UserPlaneGate.aclose` 持有并等待一次有序关闭任务。`_close_dependencies` 收集每项失败，
调用方取消单独保留，避免后续异常掩盖取消。次要错误仅记录阶段和类型。没有在服务图中
引入底层连接知识，也不依赖其他模块的私有清理逻辑。仅在关闭时创建任务，无逐请求或逐帧开销。
单纯在 `finally` 中关闭第二项仍会被再次取消打断。

## 行为证据

Windows、Python 3.14.0、锁定 agent-core `386ec418`，基线 `2d97748fe`。
GC-1 至 GC-3 的负向对照与临时数据库观测见[故障记录](../bugfix/enterprise/user_plane_auth/B_20261230_1051_user-plane-gate-close.md)。
GC-4 使用 `python -m pytest --no-cov -q -o log_cli=false`，`tests/unit_tests/` 下
`enterprise/user_plane_auth`、`gateway/test_{web_http_user_plane,enterprise_user_plane_entries,ag_ui_user_plane,application_assembly_contract}.py`、
`channel/test_web_handshake_user_plane.py` 和 `extensions/test_runtime_tenant_and_admission.py` 共 478 通过，
包含上述 9 项关闭测试。`scripts/check_no_jiuwenswarm_import.py --include-tests` 基线和候选均报原有 6 处。

未跑全仓、外部身份中心、MySQL 或 PostgreSQL 联调。底层关闭一直不返回时仍需等待；
没有为依赖自身的失败提供重试。单例交接、服务停机顺序或依赖关闭契约变动后需重验。
