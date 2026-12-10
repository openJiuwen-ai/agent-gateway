---
id: B_20261209_1710_user-plane-no-organization-admission
title: 不属于任何组织的用户被 Gateway 的组织归属核对拒绝
type: B
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [agent_gateway/enterprise/user_plane_auth]
files:
  - agent_gateway/enterprise/user_plane_auth/identity_center.py
  - agent_gateway/enterprise/user_plane_auth/platform_session_authenticator.py
  - agent_gateway/enterprise/user_plane_auth/instance_admission.py
  - tests/unit_tests/enterprise/user_plane_auth/test_identity_center.py
  - tests/unit_tests/enterprise/user_plane_auth/test_platform_session_authenticator.py
  - tests/unit_tests/enterprise/user_plane_auth/test_instance_admission.py
  - tests/unit_tests/enterprise/user_plane_auth/test_user_plane_gate.py
  - tests/unit_tests/extensions/test_runtime_tenant_and_admission.py
designs: [D-20261205-1646-enterprise-user-plane-auth]
design_note: 二期的实现与设计“组织归属规则与 user-backend 相同”有偏差。设计文档已按日期补充无组织用户的规则。
---

# 不属于任何组织的用户被 Gateway 的组织归属核对拒绝修复记录

## 现象与影响

企业版且 Gateway 处于 runtime 模式时，启用二期的 Gateway 不允许不属于任何组织的用户使用 Agent。

- 这类用户在用户面上仍然能看到 Agent。Agent 列表由 user-backend 生成，这些 Agent 归在“无组织”下，对应的 `group_id` 是 `__none__`。
- 前端连接 Gateway 时在握手参数里带上 `group_id=__none__`，HTTP 请求的正文里也带这个值。Gateway 的组织归属核对把它判为“声明的组织不在用户的组织列表里”，握手和 HTTP 请求都返回 403 `GROUP_NOT_MEMBER`。
- 请求不带 `group_id` 时可以通过组织归属核对，但聊天方法在 Agent 准入处因为缺少身份被拒绝。

预期行为与 !11828 合入之前相同：这类用户可以列出并使用 Agent 列表中归在“无组织”下的 Agent，是否可用由实例授权和 Agent 的规则决定。

复现依据：对身份中心的一份答复（`orgs` 只有 `group_id` 为 `__none__` 的一项）调用 Gateway 的解析函数，得到的组织列表为空；对声明 `group_id=__none__` 的请求调用对账函数，返回 `GROUP_NOT_MEMBER`。同样的输入按 user-backend !11828 之前的规则判断，组织归属核对通过。

影响范围：启用了企业版用户面认证的部署里，所有不属于任何组织的用户。有组织的用户不受影响。

## 关联设计与当前契约

设计 `D-20261205-1646-enterprise-user-plane-auth` 要求组织归属的规则与 user-backend 相同，并写明身份中心返回的组织里 `group_id` 为 `__none__` 的项不计入。

user-backend 的规则（`jiuwenswarm/channels/web/enterprise_catalog.py`，!11828 之前的版本）分两份列表：

- 组织列表：身份中心返回的组织去掉 `__none__`。实例授权按它查询，所以无组织用户只有用户级别的授权。
- 组织归属核对用的列表：`User.groups` 在用户没有组织时返回占位组织 `__none__`。Agent 列表按它匹配 Agent 的规则，`Catalog.resolve()` 按它判断请求里的 `group_id` 是否属于用户。

## 根因与修复决策

**根因**

二期对齐了“声明的组织必须属于用户的组织列表”这条判断，没有对齐这份列表本身。`_parse_user` 去掉 `__none__` 之后，无组织用户的组织列表为空，而 user-backend 在这种情况下使用占位组织。对照用例覆盖了“组织属于用户”和“组织不属于用户”，没有覆盖“用户没有组织”。

**修复**

- `identity_center.membership_groups`：组织归属核对使用的列表。用户有组织时就是这些组织；没有组织时只有占位组织 `__none__`。常量 `NO_ORGANIZATION` 取代原来的私有常量 `_NO_ORG`。
- 平台会话认证器把这个列表写进身份的 `extensions["groups"]`。WS 握手、HTTP 入口和 WS 上行复核的组织归属核对，以及随消息交给 Agent 准入的 `user_groups`，都读这份列表，所以都会接受 `group_id=__none__`，并继续拒绝其他组织。
- 实例准入在查询授权之前去掉占位组织。实例授权仍然只按真实组织查询，无组织用户只有用户级别的授权，与 user-backend 相同。
- `IdentityCenterUser.groups` 的含义不变，仍然是不含 `__none__` 的真实组织。

**考虑过的其他做法**

- 在三处组织归属核对的地方分别放行 `__none__`。改动分散；Agent 准入在列表为空时不做核对，无组织用户用其他的 `group_id` 发消息仍可能通过。没有采用。
- 让 user-backend 的 Agent 列表不再使用占位组织。这要改 Agent 列表的生成和前端对“无组织”的处理，改变了这类用户看到的内容，也超出本次修复的范围。没有采用。
- 占位组织的显示名改为取身份中心返回的 `display_name`（检视意见提出，2026-12-10）。没有采用，显示名保持为固定文案“无组织”：

  - Gateway 只用这份列表按组织标识核对归属，没有任何地方读取显示名。
  - user-backend 解析身份中心的答复时同样丢弃 `__none__` 这一项，显示名也是固定文案。保持一致才能做到“规则与 user-backend 相同”。
  - 身份中心没有把这一项的显示名固定下来：它只禁止删除 `__none__` 和增删它的成员，显示名可以通过组织更新接口修改。所以常量处的说明写的是“与 user-backend 相同的固定文案”，不是“与身份中心约定的值”。

## 回归证据与适用范围

- 候选版本：本分支，基于 develop `2fe2096d0`。验证环境为 macOS，Python 3.11。
- 修复前，新增的 11 个用例里有 5 个失败：认证器没有给出占位组织；无组织用户声明 `__none__` 时握手被拒绝；上行复核不能确认 `__none__`；实例授权把占位组织当作真实组织去查询。
- 修复后，`tests/unit_tests/enterprise/user_plane_auth`、`tests/unit_tests/extensions/test_runtime_tenant_and_admission.py`、`tests/unit_tests/channel/test_web_handshake_user_plane.py`、`tests/unit_tests/gateway/test_web_http_user_plane.py` 共 368 个通过，其中新增的用例覆盖：
  - 身份中心的答复只有 `__none__` 时，用户的组织为空；组织归属核对用的列表是占位组织。
  - 认证器给无组织用户的身份带有占位组织。
  - 无组织用户声明 `__none__` 时握手通过，实例授权只按用户查询；声明其他组织时返回 403 `GROUP_NOT_MEMBER`。
  - 上行复核确认 `__none__`；用户之后加入了一个组织，`__none__` 不再是占位组织，复核拒绝。
  - Agent 准入接受路由里的 `__none__`，拒绝无组织用户使用其他组织。
- 全量 `tests/unit_tests`：7526 个通过，17 个跳过，0 个失败（串行运行）。
- 没有验证的部分：在真实环境里用无组织账号从用户面完成一次对话；身份中心对无组织用户的实际答复（代码按“`orgs` 里有一项 `group_id` 为 `__none__`”和“`orgs` 为空”两种形式都能处理）。

## 防错模式与资料同步

迁移一条判定规则时，除了规则里的判断，还要核对判断所依赖的数据在两边的形成方式。本例中两边的判断相同，但“用户的组织列表”在 user-backend 里含有占位组织，在 Gateway 里不含。

已同步的资料：规约 `S_01_user_plane_auth`（第 2 章不变量第 2 条、3.2 第 6 步、3.6、3.7）、设计文档（身份中心响应的说明、评审表）、feature 记录 `F_20261205_1754_enterprise_user_plane_auth`、用户文档 `docs/zh/reference/gateway-web-api.md` 的错误码说明。

## 遗留与后续

无。上线顺序的要求不变，见 feature 记录。
