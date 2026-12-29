---
id: F_20261219_2017_welink-inbound-media
title: 将 WeLink 入站附件下载与文件校验移出事件循环
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/im_platforms/welink
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_connect.py
  - tests/unit_tests/gateway/test_welink_inbound_media.py
designs: []
design_note: 只调整 WeLink 入站附件的内部 I/O 调度和文件选择，不改 CLI、消息协议或游标提交规则。
---

# 将 WeLink 入站附件下载与文件校验移出事件循环

2026-12-19，Refs #121。首次记录 WeLink 入站云盘附件的处理方式。

## 决策

入站消息原先在事件循环同步等待单次超时 90 秒的 CLI。现在每个分享在工作线程内完成目录快照、
下载和文件检查，消息内逐个等待，保留附件顺序和全部处理后再交给 handler 的约定。取消投递不会启动
下一项或调用 handler，但无法中止已运行的 CLI。为防止共享读取器和实时消息交叉识别文件，
工作线程按缓存目录持有进程内锁，覆盖下载前后的检查；等待者和持有者全部退出后，弱引用不保留历史目录。

下载后按目录顺序返回第一个可用新文件。因为 CLI 使用 `--force`，没有可用新文件时仍按原顺序检查旧名，
不需要第二次枚举或重读无效新文件。无缓冲读取最多 8 字节，保留空文件及以 `{` 或 `<` 开头的响应过滤。
未改变同名文件覆盖和回退规则，也未增加跨进程锁。

## 验证

Windows / Python 3.14，基线 `2b2c7483c`。执行 `pytest --no-cov -q tests/unit_tests/gateway/test_welink_*.py`，
基线 111 通过，本分支 120 通过。使用临时目录和模拟 CLI，对 8 个目录交错提交 160 次下载，
返回路径全部匹配，同目录并发写入 0 次，结束后剩余锁 0 个。对 16 MiB 本地文件单次调用 `_usable_file`，
`tracemalloc` 记录的 Python 峰值分配从 16,777,450 字节降至 318 字节。未连接真实 WeLink 或运行全仓测试。
