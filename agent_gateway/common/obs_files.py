# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Private OBS attachments and file deliveries; tenant directories belong to AgentServer."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit

from minio import Minio
from minio.error import S3Error
from urllib3 import PoolManager, Timeout

from agent_gateway.common import env_names

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 50 * 1024 * 1024
DOWNLOAD_TTL_SECONDS = 7 * 24 * 60 * 60
_HEX32_PATTERN = re.compile(r"[0-9a-f]{32}")


def download_object_key(tenant_key: str, asset_id: str, filename: str) -> str:
    asset_id_ok = bool(_HEX32_PATTERN.fullmatch(asset_id))
    filename_ok = (
        bool(filename)
        and filename not in {".", ".."}
        and not any(char in filename for char in "/\\\0")
    )
    if not tenant_key or not asset_id_ok or not filename_ok:
        raise ValueError("invalid download object scope")
    scope = hashlib.sha256(tenant_key.encode()).hexdigest()
    return f"downloads/{scope}/{asset_id}/{filename}"


class _DigestReader:
    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self.source.read(size)
        self.digest.update(data)
        return data


def skill_approvals_object_key(tenant_key: str, upload_id: str, filename: str) -> str:
    """Object key for the administrator-downloadable copy of a staged Skill."""
    bad_scope = not tenant_key or not _HEX32_PATTERN.fullmatch(upload_id)
    bad_name = not filename or filename in {".", ".."}
    bad_char = any(char in filename for char in "/\\\0")
    if bad_scope or bad_name or bad_char:
        raise ValueError("invalid skill approval object scope")
    scope = hashlib.sha256(tenant_key.encode()).hexdigest()
    return f"skill-approvals/{scope}/{upload_id}/{filename}"


def object_prefix(group_id: str, bot_id: str, user_id: str) -> str:
    if not all((group_id, bot_id, user_id)):
        raise ValueError("user_id, group_id and bot_id are required")
    scope = json.dumps([group_id, bot_id, user_id], ensure_ascii=False).encode()
    return f"uploads/{hashlib.sha256(scope).hexdigest()}/"


_ssl_verify_warned = False


def _obs_http_client() -> PoolManager:
    """Share the OBS-only TLS policy between SDK and presigned-URL requests."""
    # Default secure, aligned with gateway.auth.net / agents ssl_config; empty value
    # falls back to the default. An explicit opt-out must warn once: this pool
    # carries both SDK uploads and presigned-URL downloads.
    global _ssl_verify_warned
    found = env_names.lookup(env_names.SSL_VERIFY)
    verify = (found[1] if found else "true").strip().lower() not in {
        "0", "false", "no", "off",
    }
    if not verify and not _ssl_verify_warned:
        _ssl_verify_warned = True
        logger.warning(
            "OBS TLS certificate verification disabled via %s; "
            "on-path attackers can tamper with OBS uploads/downloads",
            found[0] if found else env_names.SSL_VERIFY.name,
        )
    return PoolManager(
        timeout=Timeout(connect=5, read=60), retries=False,
        cert_reqs="CERT_REQUIRED" if verify else "CERT_NONE",
    )


@dataclass(frozen=True)
class AttachmentStore:
    client: Minio
    bucket: str
    origin: str
    virtual_origin: str | None = None

    @classmethod
    def from_env(cls) -> "AttachmentStore":
        endpoint = os.getenv("OBS_URL", "").strip()
        access = os.getenv("OBS_ACCESS_KEY", "").strip()
        secret = os.getenv("OBS_SECRET_KEY", "").strip()
        bucket = os.getenv("OBS_BUCKET", "jiuwenswarm").strip()
        if not all((endpoint, access, secret, bucket)):
            raise RuntimeError(
                "OBS_URL, OBS_ACCESS_KEY, OBS_SECRET_KEY and OBS_BUCKET are required"
            )
        secure = os.getenv("OBS_SECURE", "false").lower() in {"true", "1", "yes"}
        parsed = urlsplit(
            endpoint
            if "://" in endpoint
            else f"{'https' if secure else 'http'}://{endpoint}"
        )
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("OBS_URL must be an HTTP(S) origin")
        authority = parsed.netloc
        virtual_origin = None
        # A bucket-prefixed OBS setting still uses the regional endpoint in
        # MinIO so it adds the bucket exactly once when signing requests.
        regional_host = (parsed.hostname or "").rstrip(".")
        if regional_host.startswith(f"{bucket}.obs."):
            regional_host = regional_host.removeprefix(f"{bucket}.")
        if regional_host.startswith("obs.") and ".myhuaweicloud." in regional_host:
            if parsed.username is not None:
                raise ValueError("OBS_URL must not contain user information")
            default_port = 443 if parsed.scheme == "https" else 80
            port = parsed.port
            authority = regional_host
            if port not in (None, default_port):
                authority = f"{authority}:{port}"
            virtual_origin = f"{parsed.scheme}://{bucket}.{authority}"
        origin = f"{parsed.scheme}://{authority}"
        client = Minio(
            authority,
            access_key=access,
            secret_key=secret,
            secure=parsed.scheme == "https",
            region=os.getenv("OBS_REGION", "default"),
            http_client=_obs_http_client(),
        )
        if virtual_origin:
            client.enable_virtual_style_endpoint()
        return cls(client, bucket, origin, virtual_origin)

    def _ensure_bucket(self) -> None:
        if self.client.bucket_exists(self.bucket):
            return
        try:
            self.client.make_bucket(self.bucket)
        except S3Error as exc:
            # Another Gateway/AgentServer may have created it after the check.
            if exc.code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                raise
            if not self.client.bucket_exists(self.bucket):
                raise

    def upload(self, data: bytes, filename: str, prefix: str) -> dict:
        if not data or len(data) > MAX_FILE_BYTES:
            raise ValueError("file must contain 1..50 MiB")
        key = f"{prefix}{uuid.uuid4().hex}/{filename}"
        self._ensure_bucket()
        self.client.put_object(self.bucket, key, BytesIO(data), len(data))
        try:
            url = self.client.presigned_get_object(
                self.bucket, key, expires=timedelta(minutes=10)
            )
        except BaseException:
            self.client.remove_object(self.bucket, key)
            raise
        return {
            "url": url,
            "name": filename,
            "size": len(data),
        }

    def upload_file(self, path: Path, key: str, *, session_id: str = "") -> dict:
        """Upload the workspace file directly; no local delivery copy is created."""
        descriptor = os.open(
            path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("delivery source must be a regular file")
            size = info.st_size
            if size > MAX_FILE_BYTES:
                raise ValueError("file exceeds 50 MiB")
            checksum = hashlib.sha256()
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                checksum.update(chunk)
            digest = f"sha256:{checksum.hexdigest()}"
            source.seek(0)
            reader = _DigestReader(source)
            self._ensure_bucket()
            metadata = {"sha256": digest}
            if session_id:
                metadata["session-id"] = session_id
            result = self.client.put_object(
                self.bucket, key, reader, size, metadata=metadata
            )
            if f"sha256:{reader.digest.hexdigest()}" != digest:
                self.client.remove_object(self.bucket, key)
                raise ValueError("delivery source changed during upload")
            return {"size": size, "digest": digest, "etag": result.etag}

    def presign_download(self, key: str) -> str:
        return self.client.presigned_get_object(
            self.bucket, key, expires=timedelta(seconds=DOWNLOAD_TTL_SECONDS)
        )

    def _object_key(self, url: str) -> str:
        """Extract an object key only from this bucket's configured origins."""
        parsed = urlsplit(url)
        if parsed.fragment or parsed.username is not None:
            raise ValueError("URL must use the configured object store")
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin == self.virtual_origin:
            return unquote(parsed.path.removeprefix("/"))
        prefix = f"/{self.bucket}/"
        if origin == self.origin and parsed.path.startswith(prefix):
            return unquote(parsed.path[len(prefix):])
        raise ValueError("URL must use the configured object store and bucket")

    def remove_key(self, key: str) -> None:
        """Delete one object by its canonical key (best-effort lifecycle cleanup)."""
        text = key or ""
        parts = text.split("/")
        bad_layout = text.startswith("/") or "\\" in text
        bad_segment = any(part in {"", ".", ".."} for part in parts)
        if not text or bad_layout or bad_segment:
            raise ValueError("invalid object key")
        self.client.remove_object(self.bucket, key)

    def list_keys(self, prefix: str) -> list[tuple[str, datetime]]:
        """List ``(key, last_modified)`` under a directory-like prefix."""
        text = (prefix or "").rstrip("/")
        parts = text.split("/")
        bad_layout = text.startswith("/") or "\\" in text
        bad_segment = any(part in {"", ".", ".."} for part in parts)
        if not text or bad_layout or bad_segment:
            raise ValueError("invalid object prefix")
        objects = self.client.list_objects(self.bucket, prefix=prefix, recursive=True)
        return [(obj.object_name, obj.last_modified) for obj in objects]

    def download_key(self, url: str, tenant_key: str) -> str:
        """Restrict proxy URLs to this store and the selected tenant's deliveries."""
        key = self._object_key(url)
        parts = key.split("/")
        if len(parts) != 4 or key != download_object_key(tenant_key, parts[2], parts[3]):
            raise ValueError("download does not belong to the current tenant")
        return key

    def _upload_key(self, url: str, prefix: str) -> str:
        key = self._object_key(url)
        suffix = key.removeprefix(prefix).split("/")
        name = suffix[1] if len(suffix) == 2 else ""
        uuid_ok = bool(_HEX32_PATTERN.fullmatch(suffix[0])) if len(suffix) == 2 else False
        name_ok = (
            bool(name)
            and name not in {".", ".."}
            and not any(char in name for char in "\\\0")
        )
        if not key.startswith(prefix) or not uuid_ok or not name_ok:
            raise ValueError("attachment does not belong to the current context")
        return key

    def remove_upload(self, url: str, prefix: str) -> None:
        """Delete only a temporary upload belonging to the authenticated scope."""
        self.client.remove_object(self.bucket, self._upload_key(url, prefix))

    def read(self, url: str, prefix: str) -> bytes:
        self._upload_key(url, prefix)
        return self._read_signed_url(url)

    def read_download(self, url: str, tenant_key: str, session_id: str = "") -> bytes:
        self.download_key(url, tenant_key)
        return self._read_signed_url(url, session_id=session_id)

    @staticmethod
    def _read_signed_url(url: str, *, session_id: str = "") -> bytes:
        # Use the signed URL so its expiry/signature is enforced by OBS. Never
        # follow redirects or reinterpret the URL as an unrestricted SDK key.
        transport = _obs_http_client()
        try:
            response = transport.request(
                "GET", url, redirect=False, preload_content=False
            )
            try:
                if response.status != 200:
                    raise ValueError("attachment URL rejected by OBS")
                if session_id and response.headers.get("x-amz-meta-session-id") != session_id:
                    raise ValueError("download session mismatch")
                data = response.read(MAX_FILE_BYTES + 1)
                if not data or len(data) > MAX_FILE_BYTES:
                    raise ValueError("file must contain 1..50 MiB")
                return data
            finally:
                try:
                    response.close()
                finally:
                    response.release_conn()
        finally:
            transport.clear()
