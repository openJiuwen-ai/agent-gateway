# Agent Gateway Documentation

This documentation covers installation, usage, reference, and design for Agent Gateway. Chinese is the authoritative source; the English structure mirrors it.

## Coverage

- **Tutorial**: step-by-step first run for new users.
- **How-to**: task-oriented guides such as local validation, channel configuration, and multiple instances.
- **Reference**: CLI options, environment variables, configuration keys, and protocol fields.
- **Explanation**: the gateway's role, data flow, modules, and design decisions.

## Tutorial

| Document | Description |
| --- | --- |
| [01-quick-start](en/tutorial/01-quick-start.md) | Run the gateway locally with a mock AgentServer and complete a `chat.send` round trip |

## How-to

| Document | Description |
| --- | --- |
| [AG-UI integration guide (Chinese)](zh/AG-UI.md) | Gateway setup, sessions, and application tools |
| [local-validation](en/how-to/local-validation.md) | Full local validation steps, expected output, and troubleshooting |
| [gateway-forwarding-perf](en/how-to/gateway-forwarding-perf.md) | Forwarding performance benchmarks for personal, enterprise Runtime, and AgentOS scenarios |
| [configure-channels](en/how-to/configure-channels.md) | Configure Feishu, DingTalk, WeCom, Telegram, Discord, Slack, and other IM channels |
| [run-multiple-instances](en/how-to/run-multiple-instances.md) | Run multiple isolated Gateway + AgentServer instances on one host |

## Reference

| Document | Description |
| --- | --- |
| [cli-and-environment](en/reference/cli-and-environment.md) | CLI options, environment variables, config file, managed HarmonyOS startup, runtime directories, and exit behavior |
| [logging](en/reference/logging.md) | Log files, level configuration, and the hot-path logging contract |
| [e2a-protocol](en/reference/e2a-protocol.md) | E2A request/response protocol between the gateway and AgentServer |
| [web-slash-commands](en/reference/web-slash-commands.md) | Slash-command HTTP API: enterprise catalog filtering, execution gates (compact / mcp), and async compact contract |

## Explanation

| Document | Description |
| --- | --- |
| [architecture](en/explanation/architecture.md) | Gateway role, data flow, modules, startup sequence, and key design decisions |
| [authentication](en/explanation/authentication.md) | Authentication and authorization: login sessions, the model-credential chain, channel access auth, and security boundaries |

## Chinese documentation

- [中文文档](README.md)
- [快速开始](zh/tutorial/01-quick-start.md)
- [本地功能验证](zh/how-to/local-validation.md)
- [Gateway 转发性能压测](zh/how-to/gateway-forwarding-perf.md)
- [配置渠道](zh/how-to/configure-channels.md)
- [单机多实例](zh/how-to/run-multiple-instances.md)
- [命令行与环境变量](zh/reference/cli-and-environment.md)
- [日志参考](zh/reference/logging.md)
- [E2A 协议](zh/reference/e2a-protocol.md)
- [Gateway Web API（中文权威）](zh/reference/gateway-web-api.md)
  - `path.select_file` opens a file picker on the Gateway host. Set `initial_path` to a directory or file and use `extensions` (e.g. `[".xlsx", "CSV"]`) to filter this selection. Omit `extensions` or pass `null` or `[]` to keep the platform defaults.
- [架构说明](zh/explanation/architecture.md)
- [认证与鉴权说明](zh/explanation/authentication.md)

## Other resources

- Runnable examples: [examples/](../examples/)
- Open-source notice: [OPEN_SOURCE_SOFTWARE_NOTICE.md](../OPEN_SOURCE_SOFTWARE_NOTICE.md)
- Release notes: [GitCode Releases](https://gitcode.com/openJiuwen/agent-gateway/releases)

## Navigation

- [Project home](../README.md)
