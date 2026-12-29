# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bounded process-local cache primitives."""

from .budget import MemoryBudget, Usage
from .manager import CacheManager, CachePolicy, ManagedCache, get_cache_manager

__all__ = ["CacheManager", "CachePolicy", "ManagedCache", "MemoryBudget", "Usage", "get_cache_manager"]
