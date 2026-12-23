---
id: F_20261223_1414_feishu-post-decode-once
title: 飞书富文本正文和内嵌图片复用一次解码与语言选择
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/feishu]
files:
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
  - tests/unit_tests/channel/test_feishu_post_inline_image.py
designs: []
design_note: 仅复用飞书单条入站消息的解码结果，不改变协议、下载或落盘策略，无需独立设计。
---

# 飞书富文本正文和内嵌图片复用一次解码与语言选择

2026-12-23，Refs #121。启用文件服务时，`_parse_message_content_with_file` 对同一条 `post`
原先分别为正文和图片解码 JSON，两份语言选择规则也需要同步维护。

## 决策

- `_decode_feishu_post` 优先返回带 `content` 的顶层对象，否则按 `zh_cn`、`en_us`、
  首个含正文或标题的字典回退。没有合适的子对象时保留顶层，兼容只有标题的消息。
- `_parse_feishu_post_with_images` 在同步调用内取出正文和按出现顺序去重的图片键，避免跨下载等待保留
  解析树。无需缓存消息，未启用文件服务时仍只提取正文。单独提取正文或图片键的入口继续兼容原始输入。
- 下载方法区分未传键与显式空列表，保留原单参数用法。部分成功、全部失败提示与 `AttachmentPersistError`
  上抛行为不变。出站状态帧和群进度提示不在本项范围内。

## 验证与限制

- Windows、Python 3.14、仓库 `.venv`，`PYTHONUTF8=1` 和锁定的上游源码。运行
  `python -m pytest --no-cov -q -o log_cli=false`，选择 `tests/unit_tests` 下文件名包含 `feishu`
  的 14 个测试文件。基线 `25f42ec81` 加新增用例和候选各 164 项通过、1 项跳过（Windows 无符号链接权限）。
  新增用例核对语言回退、重复图片占位、下载顺序和消息 ID。
- 同进程对照 154 种输入（平铺、多语言、缺字段、非法内容等），分别跑成功、无服务、部分失败、返回空、
  下载异常、落盘异常和直接调用下载方法，共 1078 组，返回值、异常和下载参数顺序一致。两种独立提取结果
  也一致。模拟下载时以弱引用确认候选的解码字典在下载前已释放。
- 带文件服务的多语言样本 `json.loads` 调用从 2 次降至 1 次。中文正文重复 10 / 100 组、英文一组，
  每组含文字、链接、重复图片等节点，下载使用异步替身。两版先比结果再交替运行 9 轮，
  每轮 100 次 `_parse_message_content_with_file` 的中位耗时：3451 字节 5.37 → 3.38 ms，
  31081 字节 52.96 → 33.20 ms。仅衡量本地解析与模拟下载，未连接飞书、真实 AgentServer 或运行全仓测试。
