---
id: F_20261230_2023_windows-holder-probe
title: Windows 工作区锁预检直接查询 PID
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/gateway_lock.py]
files: [agent_gateway/gateway_lock.py, tests/unit_tests/gateway/test_gateway_lock.py]
designs: []
design_note: 沿用现有 PID 存活与系统锁双重判定，仅替换 Windows 的内部探测实现。
---

# Windows 工作区锁预检直接查询 PID

2026-12-30，Refs #121。针对[持锁诊断漏报](../bugfix/startup/B_20261230_2023_windows-holder-probe.md)，
Windows 分支复用项目已声明的 `psutil.pid_exists`。去掉 `tasklist` 可执行文件定位、子进程等待和输出解析，
不在查询失败时再依赖同一外部命令。系统错误、PID 溢出和 `psutil` 探测异常保留告警，查询不返回未经确认的持有者。

预检不负责决定能否启动。桌面端仍检查配套系统锁；POSIX 判活、标记格式、锁获取与释放、
[鸿蒙托管规则](../specs/common/S_01_harmonyos-compatibility.md)均未变。

## 验证

`2616fd3d5` 加本次差异，Windows 基础解释器加载虚拟环境依赖，`psutil 7.2.2`。
以 `python -m pytest --no-cov -q -o log_cli=false` 运行 `tests/unit_tests/gateway/` 下文件：

- Python 3.14.0：`test_gateway_lock.py`、`test_gateway_main_contract.py`、`test_harmony_runtime.py` 共 27 通过。
- Python 3.11.18：上述文件加 `test_startup_lifecycle.py`、`test_startup_bootstrap.py`、
  `test_app_gateway_acp.py`、`test_subprocess_encoding_agent_gateway.py` 共 114 通过。
- 直接从 Windows 3.11 虚拟环境启动：新增 5 项均通过。跨进程入口测试在基线和候选上均可见
  `holder_info["pid"] != holder.pid` 的独立测试问题；此处不修改其对照来源。

未在本地验证 Linux 或鸿蒙真机。若进程探测依赖、锁文件布局或托管规则变化，重验真实互斥与残留标记。
