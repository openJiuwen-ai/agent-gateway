# Dependency Boundary Rules（agent-gateway）

依据 `pyproject.toml`、`scripts/check_no_jiuwenswarm_import.py` 与母仓引用约定整理。

## 禁止反向依赖

- `agent_gateway/` 禁止 import jiuwenswarm（母仓）。守卫脚本做 AST 扫描（静态 + 常量动态 import）：

```bash
python scripts/check_no_jiuwenswarm_import.py                 # 默认仅扫 agent_gateway/
python scripts/check_no_jiuwenswarm_import.py --include-tests # 追加 tests/
python scripts/check_no_jiuwenswarm_import.py --baseline <json>        # 对照基线
python scripts/check_no_jiuwenswarm_import.py --update-baseline <json> # 更新基线（只减不增）
```

- 基线文件路径由参数传入，仓内不提交基线；新增违例必须消除，不通过扩基线放行。

## 上游钉住与跨仓改动

- `[tool.uv.sources]` 以 git+rev 钉住上游：`openjiuwen` → agent-core，
  `openjiuwen-e2a` → agent-protocol（subdirectory openjiuwen-e2a）。具体 rev 以 pyproject.toml 为准。
- wheel 元数据只写版本区间，实际 rev 由母仓 jiuwenswarm 钉住（pyproject 内有注释说明）。
- 任务需要先改上游功能时：先在上游仓修改并走合入；等待期间用 editable 安装在本仓验证；
  拿到上游合入的 commit id 后再更新 pyproject.toml 的 rev。
- `uv sync` 使用本地 pypi 镜像会改动 uv.lock 的源地址；提交前只保留必要变更，
  不把本地镜像地址提交进仓。

## 消费点分布

- openjiuwen import 集中在 extensions_v2、config/enterprise/tables、enterprise/db、
  hooks/executor、common/security/link_mtls 等；e2a import 散布 channel_manager/protocol、
  southbound/data、routing、common/protocol_methods、application 等。
- 升级上游 rev 时沿这些消费点核对契约变化，并在 feature 记录实际验证的上游版本。