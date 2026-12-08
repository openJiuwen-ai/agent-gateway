---
id: B_20261208_0918_welink-bindings-edition-check-at-import
title: WeLink 本地接口在并行单测中偶发被判为企业版而拒绝
type: B
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/welink_bindings.py
  - tests/unit_tests/gateway/test_persistent_web_bindings.py
designs: []
design_note: 单模块的测试隔离缺陷修复，WeLink 本地接口的企业版判定规则没有变化，无独立设计。
---

# WeLink 本地接口在并行单测中偶发被判为企业版而拒绝

## 现象与影响

`tests/unit_tests/gateway/test_persistent_web_bindings.py` 里的两个用例 `test_welink_status_revoke_and_colleague_delete_keep_shared_reader` 和 `test_welink_manual_credential_attaches_runtime_agent_and_hides_secret` 在 CI 上间歇失败，断言信息为 `{'ok': False, 'error': '企业版配置由管理面统一下发', 'code': 'FORBIDDEN'}`。两个用例都不设置企业版环境变量，串行执行全部通过。并行执行时，失败出现在个别测试进程里，每次都是这两个用例一起失败；同一批代码的另一些流水线运行通过。2026-12-07 的 CI 记录中，!583 的 UT 报告在 20:53 和 21:41 的两轮里都是这 2 个用例失败，其余 7329 个通过。这两个用例是测试集中仅有的调用 WeLink 本地接口的用例。产品运行时的行为不受影响。

## 关联设计与当前契约

本修复没有独立设计，依据现有的企业版闸门和 WeLink 本地接口的既有行为：

- 企业版闸门是 `agent_gateway/enterprise/edition.py` 的 `is_enterprise()`，由包 `agent_gateway.enterprise` 导出。根 `AGENTS.md` 规定开源路径统一经过这个闸门。
- 企业版下，WeLink 的本地接口（`channel.welink.*`）与 `persistent_bindings.py` 里的其他本地接口一样，由 Gateway 直接拒绝，客户端应改用管理面下发的配置。

`persistent_bindings.py` 的 `handle` 和 `delete_colleague` 在调用时读取 `agent_gateway.enterprise.is_enterprise`。修复后 `welink_bindings.py` 与它们一致。

## 根因与修复决策

**根因**

1. `welink_bindings.py` 原先在模块级执行 `from agent_gateway.enterprise import is_enterprise`，模块里的 `is_enterprise` 从此指向导入那一刻取得的函数。
2. 这个模块没有固定的导入时机。`persistent_bindings.py` 的 `register_persistent_bindings` 在函数内部导入它，所以每个测试进程都是在第一个调用该函数的用例里完成导入。
3. `tests/unit_tests/gateway/test_app_web_handlers.py` 有多处用例通过 `monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)` 临时替换闸门函数，然后注册处理函数。
4. 如果某个测试进程对 `welink_bindings` 的首次导入发生在第 3 步描述的用例执行期间，被替换的函数就被固定在模块的 `is_enterprise` 上。用例结束时 monkeypatch 只恢复 `agent_gateway.enterprise` 上的属性，不会恢复 `welink_bindings` 里已经取得的引用。
5. 此后该进程里的 WeLink 本地接口都按企业版处理并返回 `FORBIDDEN`。是否触发取决于各测试进程分到哪些用例，因此表现为间歇失败；串行执行时首次导入发生在没有替换闸门的用例里，所以不会出现。

**修复**

`welink_bindings.py` 去掉模块级的导入，在 `owner_handler` 包装的处理函数内部导入并调用 `is_enterprise`，每次调用时读取 `agent_gateway.enterprise` 上的当前值。接口的企业版判定规则、错误码和返回内容都没有变化。

**考虑过的其他做法**

- 在两个受影响的用例里把 `welink_bindings.is_enterprise` 重新绑定回原函数：只保护这两个用例，同一进程里其他调用 WeLink 本地接口的新用例仍会受影响，也没有消除导入时固定引用的原因。
- 让测试环境提前导入 `welink_bindings`：结果取决于测试基础设施的安排，后续新增的延迟导入仍会遇到同样的问题。
- 回归用例最初从 `sys.modules` 删除这个模块，再用 `importlib.import_module` 重新导入。这样会留下第二份模块对象：用例结束时恢复的是 `sys.modules` 里的条目，父包上的同名属性仍指向新的模块对象，后面的用例里 `owner` 夹具对 `schedule_channel_config` 的替换就落在另一份模块上。MR 的自动检视指出了这一点，已改为在同一份模块对象上重新执行模块代码。

## 回归证据与适用范围

- 候选为 develop `99427ded4` 加本次变更。验证环境为 macOS、Python 3.11.14。
- 新增用例 `test_import_under_a_stubbed_edition_check_does_not_lock_welink_owner_methods`：在替换闸门函数期间，用 `importlib.reload` 在同一个模块对象上重新执行 `welink_bindings` 的模块代码，相当于在这个时刻导入它；替换结束后通过 `channel.welink.get_bindings` 的处理函数调用接口，断言返回 `ok=True`。修复前该用例失败，修复后通过。用例结束时再执行一次模块代码，所以修复前失败时也不影响同一进程里后面的用例。
- 复现原故障的命令，在同一进程里先运行替换闸门函数的用例，再运行 WeLink 用例所在的文件：

  ```bash
  .venv/bin/python -m pytest \
    "tests/unit_tests/gateway/test_app_web_handlers.py::test_enterprise_session_management_preserves_e2a_failures" \
    tests/unit_tests/gateway/test_persistent_web_bindings.py
  ```

  develop `99427ded4` 上为 2 失败、37 通过，失败的是现象一节列出的两个用例；加上本次变更后为 40 通过。
- `tests/unit_tests/gateway/test_persistent_web_bindings.py` 全文件 34 个用例通过；与 `test_app_web_handlers.py` 放在同一进程里运行，共 321 个通过。
- 全量 `tests/unit_tests` 串行执行：7429 通过，19 跳过，0 失败。
- 未验证的部分：包含本修复的流水线运行。修复前在本地以 2、3、4、5、6、8 个进程并行执行全量单测各一次（基于 develop `b7399f4ea` 的另一条分支），都没有复现，说明触发依赖测试进程分到的用例。

## 防错模式与资料同步

本次不新增规则文件。根 `AGENTS.md` 不因单次局部故障扩充，`channel_manager` 下也没有模块级的规则文件。回归用例固定“导入时被替换的闸门函数不会留在模块里”这一行为；`welink_bindings.py` 中的注释说明必须在调用时导入的局部原因。

## 遗留与后续

无。
