---
id: B_20261231_0139_welink-checkpoint-publish
title: Windows 拒绝替换 WeLink 文件后内存游标领先磁盘
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_checkpoint.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - tests/unit_tests/gateway/test_welink_checkpoint_publish.py
designs: [D-20261231-0133-welink-checkpoint-publish]
---

# Windows 拒绝替换 WeLink 文件后内存游标领先磁盘

Windows 并行回归出现两次 `Path.replace` 返回 WinError 5，目标分别是
`fanout-pending.json` 和 `cursors.json`。当时的占用者不明。在主干 `8b1b408d1`
用 `path.open('rb')` 保持目标打开，可以独立复现同一错误。写群游标 10 后持有
读句柄，再写 11，原进程读到 11，磁盘仍是 10，目录残留 `cursors.tmp`。

`CursorStore` 与 `MembershipStore` 原先先改缓存，再替换固定暂存文件；失败值
还可能随其他群的下一次写入一起落盘。待办原先已有独立暂存和清理，但临时拒绝
会直接中断写入。按 [设计](../../designs/active/D-20261231-0133-welink-checkpoint-publish/design.md)
统一文件发布和缓存确认，避免先删除目标或重新投递。不将 Windows 规则扩展到其他模块。

## 回归证据

2026-12-31 Windows Python 3.11.18、3.14.0 运行
`python -m pytest tests/unit_tests/gateway/test_welink_checkpoint_publish.py --no-cov`：
主干只加入测试时各 12 失败、1 通过；[候选](../../features/F_20261231_0139_welink-checkpoint-publish.md)
各 13 通过。

- V1/V2：注入 WinError 5、32，第三次拒绝后同一暂存文件仍可成功替换。持续拒绝
  在第四次抛错；复读目标字节、当前缓存和重建存储，旧值不变，无本次临时文件。
  更新另一群也不会带入失败值。
- 另用真实 Windows 读句柄，两个版本各跑 10 轮，每轮检查三个文件。仅替换等待
  函数：首次等待时释放读句柄即可成功；不释放则记录 1、2、4 毫秒请求并最终报错，
  释放后可继续写入。不是对实际等待耗时的测量。
- V3：无 Windows 错误号的普通权限失败只尝试一次。重试替换不增加 `fsync` 次数。
  既有 `test_welink_checkpoints.py` 复验同步异常、并发暂存和旧编码读取。
- V4：从磁盘恢复有目标的消息 11，在游标首次替换时注入拒绝，模拟处理器只接受
  一次，最终磁盘游标为 11，待办为空。

持续拒绝仍需处理文件占用或权限。进程崩溃、多个写者竞争和跨文件一致性不在此保证内。
