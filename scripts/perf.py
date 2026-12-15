# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Run or compare isolated Gateway forwarding benchmarks."""

if __package__:
    from .gateway_perf.cli import main
else:
    from gateway_perf.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
