---
id: B_20261230_2023_windows-holder-probe
title: Windows 进程查询失败时漏报存活的工作区锁持有者
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/gateway_lock.py]
files: [agent_gateway/gateway_lock.py, tests/unit_tests/gateway/test_gateway_lock.py]
designs: []
design_note: 仅修复 Windows 上已有持锁诊断的进程检查，系统锁与标记契约不变。
---

# Windows 进程查询失败时漏报存活的锁持有者

## 复现与影响

2026-12-30，`develop` 的 `2616fd3d5`。本机 Windows 上跨进程互斥测试中，第二个 Gateway 正确拒绝启动，
持锁子进程仍在运行，但 `GatewayLock.find_holder()` 返回 `None`。此时对当前进程执行
`tasklist /FI "PID eq <pid>" /NH` 也出现退出码 1、空标准输出和 `ERROR: Invalid query`，随后又能正常查询。

持真实文件锁复现，固定上述查询结果后，`psutil.pid_exists` 和系统锁探测均为真，旧实现仍查不到持有者。
原因是按标准输出中是否有 PID 子串判活，改解码方式无法恢复不存在的输出。
这影响诊断，不表示操作系统允许第二个实例取锁。

## 修复与复查

Windows 直接检查 PID。不能只看标记文件或 PID，进程号可能复用，桌面端仍需验证系统锁。
测试固定查询失败，持锁时要读到真实 PID；释放后放回原标记，也必须查不到持有者。
另外覆盖不存在的进程和探测异常。验证环境见[实施记录](../../features/F_20261230_2023_windows-holder-probe.md)。

这与 Windows 虚拟环境下 `Popen.pid` 指向启动器、测试拿错对照 PID 的问题不同。
后者在能读到持有者时才会暴露，另见 !1522。
