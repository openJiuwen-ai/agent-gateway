---
id: S_01_harmonyos-compatibility
title: Gateway 鸿蒙沙箱启动兼容性规约
type: S
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [agent_gateway/common, agent_gateway/startup]
files:
  - agent_gateway/common/runtime_platform.py
  - agent_gateway/dotenv_early.py
  - agent_gateway/common/paths.py
  - agent_gateway/gateway_lock.py
  - agent_gateway/auth/session_store.py
  - agent_gateway/common/config_panel/config_set_handlers.py
---

# Gateway 鸿蒙沙箱启动兼容性规约

适用于鸿蒙应用沙箱（`normal_hap`）中由应用外壳（facade）拉起的 Gateway。参见 [#471](https://gitcode.com/openJiuwen/agent-gateway/issues/471) 和[修复记录](../../bugfix/startup/B_20261222_1718_harmonyos-startup.md)。

## 1. 启动约定

外壳在创建进程前注入 `JIUWEN_HARMONY_RUNTIME=1`，并承担以下两项责任。

1. **串行初始化配置**。同一配置目录只能有一个初始化写入方。若父进程已准备好工作区，完成后再传入 `AGENT_GATEWAY_RUNTIME_WORKSPACE_READY=1` 或兼容旧名 `JIUWENSWARM_RUNTIME_WORKSPACE_READY=1`。Gateway 在获取单实例锁之前就会检查配置。
2. **维持单实例**。同一工作区只运行一个 Gateway。连续启动和异常恢复时，先确认旧进程已退出，再拉起新进程。多个独立启动器共享工作区时不得开启此模式。

Gateway 仅在运行时标记值为 `1` 时启用托管启动。加载工作区 `.env` 或 `--dotenv` 时保留启动器传入的值，包括未设置状态。父进程也须排除用户配置中的同名变量，子进程无法识别继承值的来源。

登录密钥创建和配置面板据此识别 `harmony`，并兼容旧的 `JIUWENSWARM_RUNTIME_PLATFORM=harmony`。仅设置旧平台名不会改变工作区互斥。

## 2. 默认配置

普通启动沿用 `get_config_file()` 选出的目录。父进程标记工作区已就绪时跳过模板安装。AgentOS 继续执行专用迁移。

| 条件 | Gateway 行为 |
| --- | --- |
| 已有 `config-gateway.yaml` 或硬链接返回 `FileExistsError` | 保留现有配置 |
| 缺少配置 | 将随包的 `resources/config.yaml` 写入配置目录下的临时文件，优先用 `os.link` 安装 |
| 托管启动且硬链接返回 `EPERM`、`EXDEV`、`ENOTSUP` 或 `EOPNOTSUPP` | 再检查目标目录项，保留期间出现的文件或链接。仅在目标仍缺失时用 `os.replace` 发布已写完的文件 |
| 其他错误，包括读取模板、写入或替换失败 | 向调用方报告错误，退出临时目录上下文时清理暂存文件 |

只安装 Gateway 的单个配置文件，不复制工作区，不改写 AgentServer 的 `config.yaml`。`os.replace` 保证文件整体可见，无法阻止其他进程在最后一次检查和替换之间写入目标，因此依赖第 1 节的初始化顺序。

## 3. 单实例与诊断

桌面端沿用 `.gateway.lock.lock` 上的系统文件锁。托管启动下，`GatewayLock.acquire()` 和 `find_holder()` 均不调用 `portalocker`，其他配置、存储和定时任务锁保持原行为。

- 获取时创建工作区并将 PID、启动时间和工作区路径写入 `.gateway.lock`。旧标记不阻止恢复。写入失败时抛出原始错误。
- 查询时仅返回 PID 存活的诊断记录。PID 可能复用，外壳不能以此判定互斥。
- 退出或启动失败时，仅当标记仍与本次写入一致才尝试将 PID 和启动时间清零。重复释放无副作用。

## 4. 回归与交接

自动化入口位于 `tests/unit_tests/gateway/`。用 `test_harmony_runtime.py` 覆盖硬链接失败、配置保留、诊断标记和首次登录密钥复用。用 `test_dotenv_early.py`、`test_enterprise_web_config.py` 和 `test_gateway_main_contract.py` 验证平台识别、启动参数和桌面跨进程互斥。

鸿蒙打包侧须保证 HNP 可导入 `ag_ui`，JiuwenSwarm 负责 Worker 迁移并处理桌面回滚软链接。最终包需验证冷启动、保留旧数据升级、重复启动及异常重启。核对自定义配置、历史数据、登录和定时任务，确认 WebChannel 监听且 `models.list` 到达 `AGENT_READY`，返回 `ok=True` 和 `delivered_to_gateway=True`。
