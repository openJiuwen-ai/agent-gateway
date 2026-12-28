---
id: F_20261222_2014_ag-ui-projection-copies
title: AG-UI 流式投影按写入范围隔离状态
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/protocol/ag_ui]
files:
  - agent_gateway/channel_manager/protocol/ag_ui/events.py
  - agent_gateway/channel_manager/protocol/ag_ui/http.py
  - tests/unit_tests/gateway/test_ag_ui.py
designs: []
design_note: 单模块内减少流式投影重复复制，不改事件、扩展和持久化契约。
---

# AG-UI 流式投影按写入范围隔离状态

2026-12-22，Refs #121。此项独立于[入口挂载决策](F_20261207_1141_ag_ui_default_access.md)，
沿用 [HTTP 入口规约](../specs/ag_ui/S_01_http_ingress.md) 和 [AG-UI 接入指南](../../../docs/zh/AG-UI.md) 的工具批次与终态规则。

## 决策

`POST /api/ag-ui/run` 原先在原生投影、最终帧校验时分别深拷贝整个映射器，校验内部还会备份工具状态。
扩展可在调用原生投影后丢弃或替换结果，因此不能让 `consume` 直接改写已接受的状态。
`preview` 浅拷贝映射器并单独复制只追加的调用列表；其余写入均为属性赋值。保留扩展载荷隔离。

仅在最终帧通过类型和编码检查后，才由 `accept_frames` 原地校验整批。失败时按原长度撤回新增调用，
恢复标量及每个未结束工具的参数片段。仅复制外层字典会让失败批次的参数污染重试。
将来若改为原地编辑已有调用或引入可变的嵌套参数，需重验上述隔离与回滚边界。

## 验证

- Windows、Python 3.14.0、ag-ui-protocol 1.0.0。在线同步获取 `tokenizers` 超时后，使用
  `uv sync --offline --frozen --extra test --python 3.14 --no-install-project` 从缓存安装锁定依赖，核对 core `c08d6f8a5`、协议 `3d70ab8a9`。在这套环境执行
  `python -m pytest --no-cov -q -o log_cli=false tests/unit_tests/channel/test_web_channel_dual_protocol.py tests/unit_tests/gateway/test_web_http_edition_mount.py tests/unit_tests/gateway/test_ag_ui.py tests/unit_tests/gateway/test_ag_ui_normalize_boundary.py tests/unit_tests/gateway/test_ag_ui_store.py`，
  基线 `e1d18e795` 179 项、候选 180 项通过。覆盖扩展替换、丢帧、工具续跑、终态保存、断流取消及新增的跨批参数回滚重试。
- 早期在原仓环境单跑 AG-UI 与挂载测试时，两侧各有两项挂载测试的企业包替身无法导入 `user_plane_auth`，加入双协议文件后通过。
  原仓环境加载锁定的上游源码时有一次 WS ping 失败，原样复跑通过。未联调真实 AgentServer。
- 锁定环境下用 HTTPX ASGITransport 交替请求两版，固定执行 ID，模拟宿主和内存存储，每组预热 2 对后计时 16 对。
  SSE 字节和每次存储写入一致。500 个 `text` 增量（声明 0 / 32 个工具）请求中位耗时分别为 46.89 → 35.82 ms、
  154.37 → 111.47 ms；单工具连续 64 次调用为 45.78 → 29.10 ms。不含网络、模型和 SQLite 开销，不代表线上延迟。

## 2026-12-26：异步线程存储接入后的复验

在 `0aca99c8d` 上复核[共享存储接入](F_20261218_1455_ag-ui-shared-thread-store.md)后的入口。
每次执行仍独占一个映射器，扩展只接触载荷和返回帧，校验时无异步切换。
仅接受的帧驱动消息和待办，宿主流关闭后仍先保存并释放执行权，再输出终态。

- Windows、Python 3.14.0，按锁文件安装 `test` 和 `enterprise` 依赖。
  `python -m pytest --no-cov -q -o log_cli=false tests/unit_tests/gateway/test_ag_ui*.py tests/unit_tests/channel/test_web_channel_dual_protocol.py tests/unit_tests/gateway/test_web_http_edition_mount.py tests/integration/gateway/test_ag_ui_shared_store.py`：
  基线 324 项、候选 326 项通过，各跳过 28 项（未配置 MariaDB 和 PostgreSQL 测试库）。
  两条新增用例也在原实现上通过：扩展丢弃原生工具帧后不能满足宿主待办，核对错误、取消与 SQLite 状态；
  跨批参数校验失败后保留上一调用，恢复原片段并成功重试。
- 按上述交替请求方法独立运行两轮，每个场景每轮预热 2 对、计时 16 对。存储替身采用异步 `Claim`，
  逐次比较 SSE 字节、三次写入的键、请求 ID、快照及释放标志，均一致。500 个增量声明 0 / 32 个工具时，
  两轮请求中位耗时分别下降 20.8% / 25.6% 和 21.5% / 25.7%；连续 64 次调用下降 39.4% 和 44.9%。
  5 个增量的短请求降幅为 18.4% 和 3.3%，波动较大。未进行真实 AgentServer 或跨副本性能测试。
