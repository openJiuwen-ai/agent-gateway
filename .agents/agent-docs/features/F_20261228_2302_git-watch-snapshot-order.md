---
id: F_20261228_2302_git-watch-snapshot-order
title: Git 订阅按首响完成顺序接收轮询结果
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/git_diff_watcher.py
  - tests/unit_tests/gateway/test_git_diff_watcher_snapshot_order.py
designs: []
design_note: 在注册表内维护既有先响应后推送的顺序，不改变 Web 事件、指纹格式或 E2A 契约。
---

# Git 订阅按首响完成顺序接收轮询结果

## 决策

`/ws/git` 在单连接上串行处理请求，但项目轮询与这些请求并行。`GitDiffWatcherRegistry` 在发起项目查询前
分配本地轮次，文件列表和详情分别记录最早可以接收的轮次。首响回调执行期间，对应层暂不参加查询和推送；
成功或回滚后从下一轮开始接收结果。摘要首次响应未完成时保留清理索引，但不把新订阅交给项目轮询。
回调取消也走原有回滚并向上传播。无回调时仍可直接更新订阅并参加下一轮。

请求参数和发事件前的指纹比较都按相同轮次判断。仅比较来源或路径无法识别同一来源的再次订阅；
整条订阅一起暂停则会妨碍未切换层接收变化。未跨网络等待持锁，也不复制路径集合或为每次切换新建轮询。
每轮递增一个注册表内部序号，按订阅执行常数次比较；该序号不作为客户端 revision。

本项与 [同轮文件列表指纹复用](F_20261223_1734_git-watch-fingerprints.md) 独立，不修改指纹算法。
依据为 `docs/zh/reference/gateway-web-api.md` 第 7.3 节和现有 handler 的首响提交顺序。

## 验证与边界

2026-12-28，Windows、Python 3.14.0，`develop@0165fd471`。使用 `python -m pytest --no-cov -q -o log_cli=false`
运行 `tests/unit_tests/gateway/` 下的 `test_git_diff_watcher_{files,cleanup}.py`、
`test_diff_watch_session_id_propagation.py`、`test_application_assembly_contract.py` 及
`tests/unit_tests/channel/test_web_channel*.py`，基线 227 项通过；候选追加
`test_git_diff_watcher_snapshot_order.py` 后 237 项通过。依赖守卫含测试新增 0 处。
回环和负向对照见 [B_20261228_2302_git-watch-snapshot-order](../bugfix/channel_manager/web/B_20261228_2302_git-watch-snapshot-order.md)。

只限定当前层开始查询、比较和交付的时机，不撤回已经交给发送层的事件，不处理同一连接并行写同一层的外部调用。
未连接真实 AgentServer、未运行全仓。若改变单连接串行分发、首响提交或轮询调度方式，需要重验。
