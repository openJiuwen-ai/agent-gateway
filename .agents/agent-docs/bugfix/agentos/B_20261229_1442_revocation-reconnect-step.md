---
id: B_20261229_1442_revocation-reconnect-step
title: AgentOS 吊销订阅就绪后断流误选末档重连间隔
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos]
files:
  - agent_gateway/extensions/agentos/auth_revocation/service.py
  - tests/unit_tests/extensions/test_agentos_auth_revocation_service.py
designs: [D-20261210-1341-agentos-auth-revocation]
---

# AgentOS 吊销订阅就绪后断流误选末档重连间隔

2026-12-29，按原订阅设计和 [S_02 第 5 章](../../specs/agentos/S_02_auth_revocation_subscription.md)
核对重连。`RevocationRuntime` 使用默认间隔。基线 `cbbb61efe` 上，替身依次返回失败快照、
成功快照和 Watch 确认。进入 `ready` 后断流，`_run` 将连续失败数重置为 0，`_reconnect_delay`
却只限制上界，减一后以 `-1` 访问最后一档。此时选择 10 秒而非 0.5 秒，推迟重新读取快照。

之前的测试仅检查前两次失败的计数，并替换了整个选档逻辑。现在
`test_reconnects_start_from_the_shortest_delay` 记录真实选择，只跳过实际退避等待。
配置 `(0.25, 1.0, 4.0)`，四次失败后达到就绪再断流，前四次均为 `0.25、1、4、4`，
最后一次在基线为 `4`，候选为 `0.25`。另以默认配置驱动订阅，对照已服务轮后的选值为
`10 → 0.5`，紧接的两次失败仍为 `0.5、1`；单档配置取值不变。这里验证的是请求的间隔，不是恢复总耗时。

将档位限制在有效范围内，不改失败计数和配置顺序，也不硬编码默认秒数。
这项修复不涉及清理超时或订阅回调。验证环境和回归见[实施记录](../../features/F_20261210_1341_agentos_auth_revocation_subscription.md)。
