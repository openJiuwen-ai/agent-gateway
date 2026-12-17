# Code Style Rules（agent-gateway）

依据 `CONTRIBUTING.md` 与仓内现有代码整理；新增代码遵守本规则，存量代码不顺手重构。

## 语言与格式

- Python >=3.11（以根 `pyproject.toml` 为准）。
- 遵循 PEP 8，新增公共 API 使用类型注解；保持修改处的现有风格。
- 新增 Python 文件包含版权与许可头，与仓内现有文件一致。
- 仓库未跟踪 ruff/pylint/mypy 等 lint 配置；不运行格式化工具或未配置的静态检查，
  也不在任务中临时引入新工具链。

## Import

- 禁止 `from x import *`。
- 按标准库、第三方库、本仓模块顺序排列导入。
- 禁止 import jiuwenswarm（见 `dependency-boundaries.md`）；上游 openjiuwen/e2a 的 import
  集中在既有消费模块，新增消费点先确认是否应放在该层。

## Async 安全

- FastAPI/uvicorn 异步路径中避免阻塞调用；阻塞 I/O 用 `asyncio.to_thread()` 或既有异步封装。
- 存储访问沿 `storage/access.py`、`storage/async_bridge.py` 的既有屏蔽层，不绕过直连 backend。

## 日志与错误

- 库代码不用 `print()`；使用标准 logging（见 `logging-errors.md`）。
- 新代码不写裸 `raise Exception`；沿用 LifecycleError 与所属域自定义异常。

## 注释与规模

- 单个非 python-doc 注释尽量不超过 15 行；超过 10 行仍解释不清的单点功能考虑拆分。
- 新增功能保持简短，活用标准库 itertools/functools/collections 与推导式，不过度使用海象运算符。
- 设计文档是临时资产，代码注释禁止引用设计文档章节编号（如“§”）。