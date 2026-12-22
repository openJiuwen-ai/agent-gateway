---
id: F_20261219_1411_welink-mention-lookup
title: WeLink 历史消息按群、发送者和正文匹配待回复任务
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/im_platforms/welink
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_assistant_link.py
  - tests/unit_tests/gateway/test_welink_reliability.py
  - tests/unit_tests/gateway/test_welink_assistant_send.py
designs: []
design_note: 单渠道内部查询优化，保持既有消息关联规则及投递协议。
---

# WeLink 历史消息与待回复任务的关联

2026-12-19，Refs #121。`WelinkChannel._deliver` 和共享读取器通过
`AssistantLink.claim_polled` 将轮询历史 ID 与长连接收到的消息 ID 对齐。
原先在同一把锁内扫描所有待回复任务，重复规范化文本，并在同文候选上扫描
历史别名。未发现该匹配规则的独立 spec，本次单独记录索引的维护方式。

## 决策

- 优先按原始 ID、已有别名及已投递记录判定。需要正文匹配时，按群、发送者和
  去掉提及及空白的正文查未关联任务。保留所有同键候选，不选第一条；
  只有唯一候选可以建立别名，是否确认投递取决于该任务当前的 `accepted`。
- 新建、关联、结束任务时在原锁内同步候选集合。任务结束后仍保留历史别名，
  以便重试。用别名目标集合避免再次分配已关联的消息 ID，别名改绑时释放旧目标。
  无发送者或规范化后无正文的消息仍可按 ID 命中。
- 额外空间对应待匹配任务及已有别名。未改变别名保留期限、轮询游标、超时扫描
  和无来源 ID 时的最早任务选择策略。

## 验证

Windows、Python 3.14、agent-core `c08d6f8a`。在 `tests/unit_tests/gateway`
下选择 `test_welink*.py` 的 9 个文件运行 `python -m pytest --no-cov`：
基线 `1c2f9934d` 通过 111 项，候选通过 118 项。覆盖同文歧义、跨群和发送者
隔离、接收状态变化、别名改绑、完成、取消和超时。模拟长连接接收消息帧后
以历史 ID 回复，确认走原问答会话，原始 ID 与历史 ID 都可识别已投递状态。

本地以固定种子 149 混合执行 30,000 次任务注册、轮询匹配、取走及会话取消，
逐次比对基线和候选的返回值、活跃任务及别名，结果一致。另在同群同发送者、
2,000 条不同正文任务下查询未命中的短消息，`timeit` 每轮 100 次、取 3 轮最短
耗时的均值：基线约 1,723 微秒，候选约 0.58 微秒。仅衡量已建索引后的查询，
未覆盖建索引成本、真实 WeLink 网络及端到端吞吐。

## 审查修订

按 !1042 的审查意见，移除 `match_key` 缓存属性。创建任务时直接计算并保存
匹配键，任务不再单独保留原始正文和发送者字段。移除候选或改绑别名时复用该键。

修订后 9 个 WeLink 测试文件共 118 项通过。以固定种子 149 再执行 30,000 次
混合操作，经过实际任务创建入口，模拟套接字及异步接收结果。与 `1c2f9934d`
逐次对照，匹配结果、取出的任务 ID、活跃任务 ID 和别名均一致。共触发 4 次
别名改绑，其中 2 次旧目标 ID 正在其他群使用；候选索引与活跃任务一致。

## 2026-12-21：按创建顺序查找和回收待回复任务

`_open_mention` 在同一把锁内读取单调时钟并登记任务，连接内的任务共用一个 TTL，
且不会续期。因此按创建顺序维护 `OrderedDict`，即使前面的任务已大量移除，也能直接
访问最早的待回复任务。每轮只收集过期前缀，仍在锁外逐条关闭，发送中断时剩余任务
留待重连。无来源 ID 时取同群首条，找不到时仍需遍历；不另建分群索引。历史别名及
正文匹配规则不变。若引入单任务 TTL、续期或乱序恢复，需要重新验证顺序假设。

Windows / Python 3.14，`python -m pytest --no-cov -q` 运行 `tests/unit_tests/gateway/`
下 10 个 `test_welink*.py` 文件，基线 `40f23a8a8` 通过 130 项，本次通过 133 项。
固定种子 121，混合 15,000 次登记、匹配、回复、取消和超时操作，逐步对照返回值、
活跃任务 ID、别名、候选集合及 1,072 个模拟发送帧，均与基线一致。2,000 条未到期任务
执行 100 轮检查，`created_at` 读取次数从 200,000 降至 100。未测真实 WeLink 服务和全仓用例。
