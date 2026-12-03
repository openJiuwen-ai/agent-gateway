# Logging & Error Rules（agent-gateway）

依据仓内实际代码与 `docs/zh/reference/logging.md` 整理；不照搬 agent-core 的 named-logger/StatusCode 体系。

## 日志

- 标准 logging：模块内 `import logging; logger = logging.getLogger(__name__)`；
  装配层使用 `logging.getLogger("gateway")`。
- 统一初始化入口 `common/logging_setup.py::setup_gateway_logger`，由 `startup/bootstrap.py` 调用；
  级别取 config.yaml 的 logging 段，`LOG_LEVEL` 仅影响控制台。
- loguru 仅存在于 wecom/dingtalk 的 file_service 两处历史实现，不向其他模块扩散。
- 已知缺口：独立部署下 `__name__` logger 树未挂到 gateway 树（见 logging reference）；
  修改日志传播前先核实该文档与现状，不擅自改变。
- 库代码不用 `print()`；敏感信息沿 `common/log_masking`、`log_sanitize.py` 既有脱敏路径。

## 错误

- `lifecycle_errors.py::LifecycleError(code, message, details)` 与 AgentServer 共享，
  用于生命周期边界错误。
- 各域自定义异常：`storage/errors.py`、OAuthError、EnterprisePlaneError、ControlProtocolError 等；
  新错误优先归入所属域既有异常类型。
- 南向错误码为字符串常量（如 `routing/e2a_proxy.py` 的 SERVICE_UNAVAILABLE_CODE），无全局枚举；
  新增错误码需核对 AgentServer 对端消费，不虚构统一错误码体系。
- 新代码不写裸 `raise Exception / RuntimeError`；存量少量裸 raise 不顺手批量改写。