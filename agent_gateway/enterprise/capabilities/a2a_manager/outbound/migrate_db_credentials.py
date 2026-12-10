# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Import local credentials explicitly before enabling the shared backend."""

import argparse
import asyncio
import json

from agent_gateway.common.secrets import SecretStore
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.credentials import (
    A2AOutboundCredentialStore,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.db_credentials import (
    configure_db_credentials,
    db_credentials_enabled,
    require_db_credentials,
)
from agent_gateway.storage_assembly.db_connection import GatewayDbConnection


async def _run(*, apply: bool) -> int:
    if not db_credentials_enabled():
        raise RuntimeError("Enable enterprise A2A DB credentials in this migration process")
    from agent_gateway.enterprise.plane import load_gateway_link_profile

    connection = GatewayDbConnection(link_profile=load_gateway_link_profile())
    try:
        await connection.ensure_ready()
        await configure_db_credentials()
        local = SecretStore.build_default()
        local.configure_aes256gcm()
        result = await require_db_credentials().import_local(
            A2AOutboundCredentialStore(local), apply=apply
        )
        print(json.dumps(result, sort_keys=True))
        return 1 if result["conflict"] or result["unavailable"] else 0
    finally:
        await connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Import after freezing all writes")
    args = parser.parse_args()
    try:
        return asyncio.run(_run(apply=args.apply))
    except Exception:
        parser.exit(1, "A2A credential import failed; verify source, database, and key configuration.\n")


if __name__ == "__main__":
    raise SystemExit(main())
