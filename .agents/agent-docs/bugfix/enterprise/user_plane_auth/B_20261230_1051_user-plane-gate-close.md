---
id: B_20261230_1051_user-plane-gate-close
title: 身份中心关闭异常或停机取消后遗留 Manager 连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/user_plane_auth]
files: [agent_gateway/enterprise/user_plane_auth/user_plane_gate.py, tests/unit_tests/enterprise/user_plane_auth/test_user_plane_gate.py]
designs: [D-20261230-1048-user-plane-gate-close]
---

# 身份中心关闭异常或停机取消后遗留 Manager 连接

`close_user_plane_gate()` 在第一次等待前清除单例。旧的 `UserPlaneGate.aclose()` 直接遍历两个关闭方法，
第一项抛错或收到取消时，第二项没有执行。`GatewayServices` 记录普通异常后继续停机；
再次调用共享关闭入口也不会触达旧实例。判断是否回收不能只看单例是否为空。

## 复现与验证

Windows、Python 3.14.0，`2d97748fe` 与其上的本项差异。通过 `pytest -c pytest.ini --rootdir=.`
和 `--import-mode=importlib` 在干净基线加载候选 `tests/unit_tests/enterprise/user_plane_auth/test_user_plane_gate.py::TestClosing`，
核对门禁源码路径。基线 3 过 6 败，候选 9 过。用事件分别暂停两步、取消外层任务后放行，
检查两个关闭均完成、首次取消传播以及替换实例仍在；另覆盖依赖取消、双失败、可选关闭和重复停机。

GC-3 本机探针：每次新建临时 SQLite 库，给 `user_access_instance_grant` 视图提供一条有效用户授权，
用 `ManagerDbGrantSource` 指定相同实例。`IdentityCenterClient` 接入返回该用户的 `httpx.MockTransport`。
经 `UserPlaneGate.decide()` 放行后，调用共享关闭入口两次，统计探针兜底断开前的 SQLAlchemy
`engine_disposed` 事件。每种情况各 10 次：

| 传输关闭行为 | 基线释放次数 | 候选释放次数 | 候选调用方结果 |
| --- | ---: | ---: | --- |
| 正常返回 | 10 | 10 | 正常返回 |
| 抛出 `httpx.CloseError` | 0 | 10 | 原错误 |
| 进入关闭后分两次取消等待者，再放行 | 0 | 10 | `CancelledError`，传输关闭已完成 |

修复边界和复测条件见[实施记录](../../../features/F_20261230_1051_user-plane-gate-close.md)。
