---
id: F_20261230_2224_welink-assistant-login
title: WeLink 助手扫码会话统一发布终态并一次性保存
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_assistant_login.py
  - agent_gateway/channel_manager/web/welink_bindings.py
  - tests/unit_tests/gateway/test_welink_assistant_login.py
  - tests/unit_tests/gateway/test_persistent_web_bindings.py
designs: [D-20261230-2215-welink-assistant-login]
---

# WeLink 助手扫码会话统一发布终态并一次性保存

2026-12-30，依据 `D-20261230-2215-welink-assistant-login` 落实助手扫码的独立修复。
`docs/zh/reference/gateway-web-api.md` 已要求仅本次成功响应回显 AK/SK，未改变接口、企业版限制或配置格式。
故障对照见 `B_20261230_2224_welink-assistant-login`。

## 实施与取舍

- `AssistantLoginSession` 在短临界区发布二维码、读取请求材料、确认首个终态。管理器不再直接持有会话锁或改写状态。
  等待响应不写状态，已完成请求不能被迟到的确认、拒绝覆盖。网络请求和取快照不在同一个锁作用域内。
- `credentials_for_save` 按会话串行提供一次凭据。保存正常退出、抛错和取消共用清理路径；
  等待者只取最新公开快照。单独的 `saved` 布尔量无法覆盖异步间隙，也不再需要它标记已消费的凭据。
- Web 分开处理 CLI 读账号和助手保存，仍复用同事连接、配置落盘、运行态更新。助手只在保存完成后合并回显；
  出错只记录异常类型。无设计偏差，不引入全局锁，不改变 CLI 读账号自身的保存策略。

## 证据与范围

基线 `2616fd3d5`，候选为本记录列出的四个文件。Windows，使用 `python -m pytest --no-cov -q -o log_cli=false`：

| 范围 | 结果 |
| --- | --- |
| V1 至 V4：上述两个测试文件，`-k "assistant_poll or test_assistant_scan"` | 3.11.18 在原主干执行新测试，11 项均复现旧行为；候选用 `--keep-duplicates` 重复两文件 20 次，3.11.18 和 3.14.0 各 220 通过 |
| `tests/unit_tests/gateway/` 下 `test_welink*.py`、`test_persistent_web_bindings.py` 和 `test_persistent_bindings.py` | 两个版本各 187 通过；检查注册入口响应、挂接次数、临时 YAML、运行态、错误和取消 |
| 3.11.18 会话级补充实验 | 50 轮，每轮持有保存权，20 个协程排队，取消一半；余下均取得空结果，持有者和另一会话不受影响 |
| `scripts/check_no_jiuwenswarm_import.py --include-tests` 对照已有基线 | 无新增反向依赖 |

未连接真实 WeLink、AgentServer 或企业集群。沿用单 Web 事件循环和进程内会话；保存后响应丢失不重发凭据。
挂接、写盘和生效并非跨系统事务。若改动处理器注册、跨循环共享、配置写入顺序或授权契约，须重验。
