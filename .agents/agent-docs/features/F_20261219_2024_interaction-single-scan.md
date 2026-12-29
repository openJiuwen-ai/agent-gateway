---
id: F_20261219_2024_interaction-single-scan
title: 用一次目录扫描完成待回复追问查找和过期清理
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/routing
files:
  - agent_gateway/routing/interaction_context.py
  - tests/unit_tests/routing/test_interaction_context.py
designs: []
design_note: 优化 PendingInteraction 的内部读取路径，保留生产调用接口，不修改追问文件格式或渠道投递协议。
---

# 用一次目录扫描完成待回复追问查找和过期清理

2026-12-19，Refs #121。首次记录 `PendingInteraction.find_pending` 的扫描方式。

## 决策

飞书和企业微信在数字分身收到本人私聊时，先前分别查找本渠道私聊、群聊追问，
再为过期清理读取所有 JSON 文件。现在用同一个时间点、一次目录枚举和每个文件一次解码
判断是否清理或参与匹配。清理仍覆盖其他渠道和已答复记录，且不要求文件能构造出完整追问对象。
单个文件解析或删除失败不影响其他记录。

检视后确认仓内生产代码只调用 `find_pending`，`cleanup_expired` 仅剩测试使用，因此移除该独立
入口；`find_pending` 直接承载单次扫描逻辑，不再通过返回二元组的内部方法做浅封装。查找仍使用
默认 TTL，清理不要求文件能构造出完整追问对象。

查找按文件名匹配本渠道私聊和所有群聊，保留状态、principal 和目标用户过滤。
比较创建时间，时间相同才优先私聊，以保留原先先遍历私聊的顺序。只对可能替换当前结果的记录
构造对象，构造失败不改变已选结果。不引入跨请求缓存，每次查找仍同步读取目录内所有可见 JSON。
目录枚举先用 `glob.escape` 转义目录，再拼接 `*.json` 并从返回路径取得文件名，不依赖
`glob.glob` 的 `root_dir` 参数；目录名含方括号等通配符时仍只读取该目录。

## 验证

Windows / Python 3.14，基线 `2b2c7483c`。在临时目录中放入飞书私聊、群聊、企业微信私聊各 100 条，
查找飞书追问时 `glob.glob` 调用 3 → 1，`json.loads` 调用 500 → 300，均选中 `gpq_298`。
以随机种子 121 生成 80 批共 2,000 条记录，对照基线执行 320 次查找，返回 ID 和每次剩余的文件名均一致。

临时优先加载仓库指定的 `agent-core` 源码 `c08d6f8a5`，运行 `pytest --no-cov -q`：
`tests/unit_tests/routing`、`gateway` 下的 `test_im_*.py` 和 `test_feishu_*.py`，以及 `channel` 下的
`test_im_platform_adapter.py`、`test_im_inbound_dispatch.py`、`test_inbound_pipeline.py`、
`test_wecom_file.py` 和 `test_feishu_*.py`。初次实现时基线 239 通过，本分支 245 通过，均因 Windows
无符号链接权限跳过 1 项。未运行全仓测试。

检视修复后补充目录名含方括号的用例，定向运行 `tests/unit_tests/routing/test_interaction_context.py`，
并移除无生产调用方的独立清理入口；收敛后定向测试 6 项通过。
