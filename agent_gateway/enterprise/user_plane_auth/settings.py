# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面认证的配置：身份中心地址、超时和 Manager 库的只读连接。

环境变量以 ``GATEWAY_IDENTITY_CENTER_`` 和 ``GATEWAY_MANAGER_DB_`` 开头，进程环境优先于
仓库根目录的 ``.env``。本模块只负责读取和校验，是否启用用户面认证由调用方决定。
"""

from __future__ import annotations

from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class UserPlaneSettings(BaseSettings):
    """用户面认证依赖的两项外部配置：身份中心和 Manager 库。"""

    model_config = SettingsConfigDict(
        extra="ignore",
        # 既可以用环境变量名构造，也可以直接按字段名传入（测试和代码内构造）。
        populate_by_name=True,
        # 部署工具注入的空值等同于未配置；否则端口这类整数字段无法通过校验。
        env_ignore_empty=True,
    )

    identity_center_url: str = Field(default="", validation_alias="GATEWAY_IDENTITY_CENTER_URL")
    # 读、写和连接池阶段的超时。建立连接由下一项单独限制，一次调用的最坏耗时是两项之和。
    identity_center_timeout_s: float = Field(
        default=15.0, gt=0, validation_alias="GATEWAY_IDENTITY_CENTER_TIMEOUT"
    )
    # 建立连接的超时。不得大于上一项，相反的取值由 missing_configuration() 报出。
    identity_center_connect_timeout_s: float = Field(
        default=5.0, gt=0, validation_alias="GATEWAY_IDENTITY_CENTER_CONNECT_TIMEOUT"
    )

    manager_db_type: str = Field(default="", validation_alias="GATEWAY_MANAGER_DB_TYPE")
    manager_db_sqlite_path: Optional[str] = Field(
        default=None, validation_alias="GATEWAY_MANAGER_DB_SQLITE_PATH"
    )
    manager_db_host: Optional[str] = Field(default=None, validation_alias="GATEWAY_MANAGER_DB_HOST")
    manager_db_port: Optional[int] = Field(default=None, validation_alias="GATEWAY_MANAGER_DB_PORT")
    manager_db_user: Optional[str] = Field(default=None, validation_alias="GATEWAY_MANAGER_DB_USER")
    manager_db_password: Optional[str] = Field(
        default=None, validation_alias="GATEWAY_MANAGER_DB_PASSWORD"
    )
    manager_db_name: Optional[str] = Field(default=None, validation_alias="GATEWAY_MANAGER_DB_NAME")
    manager_pg_schema: str = Field(default="public", validation_alias="GATEWAY_MANAGER_PG_SCHEMA")
    manager_db_query_timeout_s: float = Field(
        default=5.0, gt=0, validation_alias="GATEWAY_MANAGER_DB_QUERY_TIMEOUT"
    )

    def missing_configuration(self) -> list[str]:
        """返回启用用户面认证时缺少或互相矛盾的配置项；空列表表示配置完整。"""
        missing: list[str] = []
        if not str(self.identity_center_url or "").strip():
            missing.append("GATEWAY_IDENTITY_CENTER_URL")
        if self.identity_center_connect_timeout_s > self.identity_center_timeout_s:
            missing.append(
                "GATEWAY_IDENTITY_CENTER_CONNECT_TIMEOUT (must not exceed GATEWAY_IDENTITY_CENTER_TIMEOUT)"
            )
        db_type = str(self.manager_db_type or "").strip().lower()
        # 使用时才导入，理由同 get_user_plane_settings()：启动时会导入本包做这项校验。
        from openjiuwen_runtime.foundation.db.utils import is_mysql, is_postgresql, is_sqlite

        # 数据库类型是否受支持，与创建连接句柄时使用同一组判定，别名在这里同样有效。
        if not db_type:
            missing.append("GATEWAY_MANAGER_DB_TYPE")
        elif is_sqlite(db_type):
            if not str(self.manager_db_sqlite_path or "").strip():
                missing.append("GATEWAY_MANAGER_DB_SQLITE_PATH")
        elif is_mysql(db_type) or is_postgresql(db_type):
            for field, env_name in (
                ("manager_db_host", "GATEWAY_MANAGER_DB_HOST"),
                ("manager_db_port", "GATEWAY_MANAGER_DB_PORT"),
                ("manager_db_user", "GATEWAY_MANAGER_DB_USER"),
                ("manager_db_password", "GATEWAY_MANAGER_DB_PASSWORD"),
                ("manager_db_name", "GATEWAY_MANAGER_DB_NAME"),
            ):
                if getattr(self, field) is None:
                    missing.append(env_name)
        else:
            missing.append(f"GATEWAY_MANAGER_DB_TYPE (unsupported value: {db_type})")
        return missing


def get_user_plane_settings() -> UserPlaneSettings:
    """每次重新读取环境变量，部署工具后续注入的配置能够生效。"""
    # 启动时会导入本模块做配置校验，而加载 .env 的那个模块依赖 openjiuwen_runtime，
    # 所以在使用时才导入；没有启用用户面认证的部署可以不安装这个包。
    from agent_gateway.enterprise.config.manager_config.infrastructure.config import load_env

    load_env()
    return UserPlaneSettings()
