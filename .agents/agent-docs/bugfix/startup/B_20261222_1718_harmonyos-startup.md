---
id: B_20261222_1718_harmonyos-startup
title: 鸿蒙沙箱中 Gateway 配置初始化失败和单实例锁超时
type: B
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [agent_gateway/common, agent_gateway/startup, agent_gateway/auth]
files:
  - agent_gateway/common/runtime_platform.py
  - agent_gateway/dotenv_early.py
  - agent_gateway/common/paths.py
  - agent_gateway/gateway_lock.py
  - agent_gateway/auth/session_store.py
  - agent_gateway/common/config_panel/config_set_handlers.py
  - tests/unit_tests/gateway/test_gateway_main_contract.py
designs: []
design_note: "修复 #471 的启动故障，沿用原有配置和锁标记格式。"
---

# 鸿蒙沙箱中 Gateway 配置初始化失败和单实例锁超时修复记录

2026-12-22 · [#471](https://gitcode.com/openJiuwen/agent-gateway/issues/471) · [鸿蒙兼容性规约](../../specs/common/S_01_harmonyos-compatibility.md)

## 现象与影响

鸿蒙团队在 `normal_hap` 沙箱中启动 Gateway 时，首次安装配置因硬链接返回 `EPERM` 而退出。预置有效配置后，单实例锁仍等待约 30 秒才超时，WebChannel 无法就绪。

## 根因与修复决策

工作区初始化只处理了目标已存在的情况。即使应用外壳已保证单实例，Gateway 仍会尝试获取沙箱受限的系统文件锁。修复保留 AgentOS 迁移、桌面互斥和其他业务锁。

- 只在托管启动且硬链接受限时使用 `os.replace`，避免读者看到未写完的模板。发布前用 `lstat` 检查目标，保留期间出现的文件和链接。最后一次检查与替换之间的并发写入仍需启动方排除。
- 单实例由鸿蒙外壳保证。获取和预检均跳过系统锁，释放时根据成功写入的记录识别本实例。启动失败后的清理仍走原生命周期。
- 只注入 `JIUWEN_HARMONY_RUNTIME=1` 时，登录和配置面板也识别鸿蒙。旧平台名继续生效，不能单独触发锁旁路。Gateway 读取环境文件时保护启动标记。

## 回归证据与适用范围

已在 `develop@99c032250` 上复验本次修复。

Windows、CPython 3.11.9、pytest 9.1.1。使用基础解释器加载仓库虚拟环境的依赖和 pywin32，在 D 盘临时目录运行以下定向测试，共 211 项通过。另有 3 项 AgentOS 软链接测试因本机无法创建软链接而跳过。

```bash
python -m pytest --no-cov -q -rs \
  tests/unit_tests/common/test_{env_names,env_registry}.py \
  tests/unit_tests/gateway/test_{harmony_runtime,gateway_config_file_override,gateway_main_contract}.py \
  tests/unit_tests/gateway/test_{startup_lifecycle,startup_bootstrap,agentos_startup_migration,enterprise_migration}.py \
  tests/unit_tests/gateway/test_{dotenv_early,session_login_bindings,enterprise_web_config,session_login_owner}.py \
  tests/unit_tests/gateway/test_{auth_dependency_injection,cron_file_migration,web_http_auth_routes,application_assembly_contract}.py
```

初跑时 Windows 虚拟环境启动器与实际持锁进程 PID 不同，系统临时目录下的目录联接测试也失败，两者在未改动的基线上均可复现。改用上述运行方式后通过。另将 `--name` 用例的工作区路径按正斜杠写入 YAML，避免反斜杠转义阻止测试进入环境加载逻辑。

另用两个独立进程调用 `app_gateway.main()`，模拟配置硬链接返回 `EPERM`，禁止单实例锁调用并替换网络服务协程。冷启动配置与模板逐字节一致，第二次启动保留自定义内容，两次退出后 PID 均归零。

## 联调条件

父进程需保证启动标记来源可信，并串行初始化共享配置。Gateway 无法识别父进程从用户环境文件继承的值。尚未使用目标 HNP 在真机验证外壳的单实例保证、Worker 工作区迁移、WebChannel 和 `models.list` 往返。

## 2026-12-30 桌面互斥测试复验

`develop` 的 `2616fd3d5` 上，Windows 虚拟环境下 `Popen.pid` 指向启动器，实际持锁的是它拉起的解释器。
测试让持锁脚本在拿到锁后通过原有就绪文件报告 `os.getpid()`，写完再原子替换。仍要求重复启动被拒、
原持锁者存活、`find_holder()` 的 PID 精确匹配，持锁者退出后由另一进程重新取锁。
不从锁文件推导期望值，不跳过 Windows 断言，不改变桌面或鸿蒙的生产逻辑。

Windows、Python 3.14.0 下，虚拟环境和基础解释器直接启动均通过。仅在内存中让脚本改报父进程 PID，
断言在身份比对处如期失败。`test_gateway_main_contract.py` 6 项通过；连同关闭、启动生命周期、
引导、鸿蒙运行时、dotenv、企业 Web 配置、配置文件覆盖及应用装配共 9 个文件 154 项通过。
未在 Linux 或鸿蒙真机复验。
