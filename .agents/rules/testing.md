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
- 本地只运行与改动相关的用例，不默认全量；克制添加排列组合式用例。
- 使用本仓 `.venv`（uv sync 创建，Python 3.11）。

## 证据口径

- 记录真实命令、结果与未执行项；integration/st_test 依赖真实服务时说明前提，缺前提不写成已通过。
- 孤立单测不能证明渠道已装配、南向协议端到端可用或生命周期恢复成功；按风险补装配/契约层回归。