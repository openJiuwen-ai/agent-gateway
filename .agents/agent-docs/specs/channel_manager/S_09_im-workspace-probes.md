---
id: S_09_im-workspace-probes
title: IM 工作区附件探测规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms, channel_manager/im_platforms/dingtalk, channel_manager/im_platforms/feishu]
files:
  - agent_gateway/channel_manager/im_platforms/workspace_files.py
  - agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
---

# IM 工作区附件探测规约

2026-12-30。适用于钉钉与飞书 `chat.final` 进入工作区兜底的路径。上传、持久投递及其他渠道不在范围内。

- I-1：渠道负责从正文提取路径和裸文件名。`resolve_workspace_files` 及异步入口共享筛选逻辑：
  完整路径优先；裸名拒绝任一路径分隔符和本机盘符。相同拼写只探测一次，按首次命中顺序
  返回真实路径位于工作区内的普通文件，折叠别名；不跨回复缓存。钉钉另要求根目录存在。
- I-2：`resolve_workspace_files_async` 无候选时不访问磁盘或调度线程；非空时一次调度
  完成整批目录、真实路径及文件检查。钉钉发送前的文件检查与去重键计算另按路径调度，
  失败通知查询大小也不占用事件循环。
- I-3：工作线程只探测路径，不读写渠道状态，不取凭据或发送。回到协程后再读请求记录，
  不用已停机或已替换服务的探测结果发附件。等待期间取消必须传播；工作线程可以自行结束，
  不能触发迟到投递。该约束不撤销已经发出的请求，也不提供从发现到打开的原子保证。

[故障与回归证据](../../bugfix/channel_manager/B_20261230_1554_im-workspace-probes.md)。
