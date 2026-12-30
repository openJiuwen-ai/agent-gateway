---
id: B_20261230_0929_agentos-ssh-default-off
title: AgentOS 模板开启 SSH，省略开关时端口配置也会触发监听
type: B
author: gcw_3GcDk5mt
author_email: zhuyutong8@huawei.com
modules: [agent_gateway/application, agent_gateway/resources]
files:
  - agent_gateway/application/optional_channels.py
  - agent_gateway/resources/config.agentos.yaml
  - tests/unit_tests/gateway/test_agentos_template.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: []
design_note: 修正现有 SSH 布尔开关的模板和缺省行为，沿用原有渠道生命周期。
---

# AgentOS 的 SSH 监听默认关闭

关联 [#526](https://gitcode.com/openJiuwen/agent-gateway/issues/526)，覆盖 `develop` 和 `release/0.1.1`。

## 现象与修复

修复前 `config.agentos.yaml` 将 `channels.ssh.enabled` 设为 `true`。删去开关仍有风险。
可选渠道在开关缺失或为 null 时按必填字段推断启用状态，部署脚本填入的
`listen_port` 就足以触发 SSH 注册。装配时强制传入的 `enabled=True` 又覆盖了
`SshChannelConfig` 的关闭默认值，导致实际监听与路由端点的判定不一致。

模板改为 `false`，SSH 装配只读取自身开关并传递原配置。仅改模板会遗漏手写和存量配置，
改通用推断逻辑又会影响其他渠道。公钥认证开关保持启用，南向连接参数不变。
开关使用 YAML 布尔值，显式值的解析规则见[鉴权说明](../../../../docs/zh/explanation/authentication.md)。

## 回归与部署边界

macOS，Python 3.11.18，分别使用两分支锁定的测试依赖。修复前模板断言和仅配端口时
不应构造渠道的断言均失败。修复后显式开启可注入密钥签发器，关闭后清理并注销。
`test_agentos_template.py`、`test_agentos_startup_migration.py`、`test_optional_channels_lifecycle.py`、
`test_ssh_channel.py`、`test_agentos_ssh_relay.py` 和 `test_adx_ssh_relay.py` 定向运行，
`develop` 在 `7708f3044` 及更新后的 `e010ec5ec` 基线上均为 206 通过，`release/0.1.1`（基线 `37c51f47b`）114 通过。

用本地构建的 wheel 和 JiuwenSwarm 完整模板，在临时目录调用企业部署脚本
（main `7a73d8b`、agentos_b070 `e264126`）。替代外部组件检查、工作区初始化和用户枚举，
未启动集群。主节点与工作节点都保留端口 2223 和公钥认证，监听开关为 `false`。

- 发布线重新渲染时，已安装的 Gateway 模板覆盖 Swarm 模板，Gateway 直接读取共享的
  `config.yaml`。仅重启进程会沿用旧值。显式指定 `base_config` 或包模板缺失时需核对实际输入，
  Swarm 随包模板在此次验证版本中仍启用 SSH。
- 开发线验证了单独渲染的 `config-gateway.yaml`，已有有效独立配置保持原值。
  当前企业脚本搭配开发线会在写完共享文件后导入 `MIGRATION_ERROR_FILE` 失败，
  单独尝试从该文件迁移时也有未解析的沙箱变量。两项均在修改前复现，未验证该组合完整部署。
