---
id: F_20261230_1744_auth-session-file-identity
title: 登录会话按存档文件标识复用缓存
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [auth]
files: [agent_gateway/auth/session_store.py, tests/unit_tests/gateway/test_login_models_bounded.py]
designs: []
design_note: 修正单个存储类识别已有原子替换的方式，保持跨进程读取契约、存档格式和登录接口不变。
---

# 登录会话按存档文件标识复用缓存

## 决策

`AuthSessionStore` 复用快照前同时比较设备、文件编号、修改时间和大小。加载时从打开的文件取标识，
写入时在替换前取临时文件标识，替换成功才更新缓存，避免误记另一进程紧随其后发布的文件。
无法取得文件编号时不命中缓存。写前强制重读及 `persist=False` 路径不变。

只在续期失败时绕过缓存不能解决另一个进程注销后的旧会话读取。每次查询都重新解密又会增加正常转发的
同步成本。当前方案沿用原有路径查询，命中无需打开或解密存档；实际加载时多一次文件描述符查询。
中英文 `authentication.md` 同步了判定条件，不改变密钥、加密、登录时限或返回字段。

## 验证与边界

2026-12-30，Windows、Python 3.14.0，基于 `develop` 的 `2616fd3d5`。
`pytest --no-cov` 覆盖 `tests/auth` 及 `tests/unit_tests/gateway/` 的 `test_login_models_bounded.py`、
`test_auth_dependency_injection.py`、`test_web_http_auth_routes.py`、`test_model_catalog.py`、
`test_session_login_bindings.py`、`test_local_credential_access.py`、`test_credential_network_contract.py`、
`test_cron_login_model_binding.py` 和 `test_harmony_runtime.py`，726 项通过。含测试的依赖守卫无新增。
同时间戳对照和进程验证见 [故障记录](../bugfix/auth/B_20261230_1744_auth-session-file-identity.md)。

检视后补充：先记录路径标识，打开后在解析前更新为实际文件的标识，保留原有的失败抑制行为。
追加无法打开、JSON 损坏两种回归后，同范围复跑 728 项通过，跨进程对照结果不变，依赖守卫无新增。

2026-12-31，合入 `develop@fae11801c` 的文件标识检测和续期竞争用例后，沿用主干的路径查询和
发布前取标识逻辑。另测无文件编号时注销可见、查询路径后替换存档时按实际打开的文件复用快照。

仅处理已完成替换的可见性，不提供多写者互斥或事务，不改变文件缺失时的内存回退。
未联调真实账号、AgentServer 或 HarmonyOS 设备。存档发布方式或文件系统标识改变时需重验。
