# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""企业版表定义共用列助手。"""

from openjiuwen_runtime.foundation.db.table_def import ColumnDefinition


def id_column() -> ColumnDefinition:
    """自增整数主键列；每次调用返回新实例，避免多张表共享同一列对象。"""
    return ColumnDefinition(
        "id",
        "integer",
        primary_key=True,
        autoincrement=True,
        nullable=False,
    )


__all__ = ("id_column",)
