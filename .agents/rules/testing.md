# Testing Rules（agent-gateway）

依据 `run_tests.sh`、`pytest.ini` 与现有测试目录整理。

## 测试分层与位置

| 层 | 位置 | 特征 |
|---|---|---|
| 单元测试 | `tests/unit_tests/<module>/` | 快速确定性，mock 依赖，不依赖真实网络/密钥；子目录与源码模块同名对应 |
| 跨模块契约 | `tests/unit_tests/gateway/` | 网关装配与跨模块行为（含 extensions_v2 子目录） |
| 集成测试 | `tests/integration/gateway/` | 真实本地 HTTP/WS（OTLP exporter、生命周期/消息 trace） |
| 黑盒 ST | `st_test/` | 默认不收集；`testcases_gateway` 用内置 StubAgentServer（PR 门禁），`testcases_integration` 拉真实 agentserver+gateway 走 /ws |

- 新增测试放 `tests/unit_tests/`（CONTRIBUTING 约定），文件 `test_*.py`、函数 `test_*`，镜像源码路径。
- 触及文件系统、网络或外部服务的验证放 integration 或 st_test，并如实说明前提。

## 运行入口

```bash
./run_tests.sh -u          # 单元测试
./run_tests.sh -i          # 集成测试
./run_tests.sh -p          # xdist -n auto 并行
.venv/bin/python -m pytest tests/unit_tests/<path>          # 定向
.venv/bin/python -m pytest st_test/testcases_gateway --no-cov   # 黑盒门禁
```

- `pytest.ini`：testpaths=tests、pythonpath=`. st_test`、`--cov=agent_gateway`、
  asyncio auto、strict-markers、filterwarnings=error。
- 优先定向运行与改动相关的用例。
- 使用本仓 `.venv`（uv sync 创建），Python 版本以 pyproject.toml 为准。

## 测试耗时预算与真实等待约束

业务逻辑需要等待 30 秒，不代表验证该逻辑的单元测试也需要等待 30 秒。`--timeout=60` 只是兜底上限，不是普通 UT 的耗时预算。

- **禁止无验证价值的真实等待**：验证超时、指数退避、重试、TTL、定时任务或生命周期等待时，使用可控时钟、测试专用短超时参数、局部替换等待函数，或用 `asyncio.Event` / `Future` / 条件同步替代固定长 `sleep`。业务等待时间本身属于被测契约时，保留退避/超时计算并断言传入的 delay 或超时参数序列。
- **局部隔离替换**：替换 `asyncio.sleep` 等事件循环依赖时，只替换被测模块命名空间中的引用或注入的等待入口，不要全局 monkeypatch 共享 `asyncio` 模块的 `sleep` 属性，以免影响同进程其他后台任务。
- **保留真实语义**：缩短锁等待或模拟退避时，继续执行真实锁获取、冲突判定、重试计数和状态清理逻辑，不通过 Mock 掉被测核心结论来换速度；如锁冲突仍需验证跨进程持有，可保留真实子进程并缩短获取超时。
- **单用例耗时参考**：
  - `< 500ms`：普通 UT 目标范围；
  - `1～3s`：建议评审是否可消除等待或缩小初始化范围；
  - `3～5s`：需在 PR 说明耗时原因；
  - `> 5s`：优先优化或显式标记 `integration` / `slow`；
  - `> 10s`：原则上不得作为普通快速 UT 新增。
- **参数化与增量成本**：避免无业务维度的排列组合参数化，单个参数化函数新增展开原则上不超过 30 条；提交前关注新增用例累计耗时，不只关注条数。
- **谨慎新增全局 autouse fixture**：不得在未评审的情况下为每条用例默认引入子进程、外部服务连接、目录树复制或后台任务写入与清理。评审已有公共 fixture 时同时关注其 `setup` 与 `teardown` 累计开销。
- **重型用例显式分层**：在 `unit_tests` 中保留、预计或实测耗时超过 5s 的重型用例（例如真实 Gateway 进程启停、长协议握手、跨进程重启或长超时验证），必须添加 `@pytest.mark.integration` 和 `@pytest.mark.slow` 标记。仅使用子进程或跨进程夹具但耗时未超阈值的用例无需标记。标记用于后续分层调度，不在缺少替代回归门禁时直接排除出当前门禁。

## 证据口径

- 记录真实命令、结果与未执行项；integration/st_test 依赖真实服务时说明前提，缺前提不写成已通过。
- 孤立单测不能证明渠道已装配、南向协议端到端可用或生命周期恢复成功；按风险补装配/契约层回归。