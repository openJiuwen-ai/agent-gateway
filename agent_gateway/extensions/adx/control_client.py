# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Adapt the existing Gateway sandbox contract to public Environment APIs."""
from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import logging
import math
import re
import ssl
import uuid
from collections import OrderedDict
from collections.abc import Callable
from functools import lru_cache
from typing import Any
from urllib.parse import quote, urljoin
from weakref import WeakValueDictionary

import httpx

from agent_gateway.common.retry import jittered_delay
from agent_gateway.extensions.adx.config import (
    AdxRouterConfig, SANDBOX_CA_CERT_PATH, validate_local_rootfs,
)
from agent_gateway.extensions.agentos.agentos_router.backend import (
    SandboxInfo, AgentApiError, AgentTimeoutError,
    AGENT_GENERATION_ENV, AgentNotFoundError, AgentNotVisibleError,
    AgentGenerationMismatchError, AgentFailedError, AgentCreateUncertainError,
    TRACE_ID_HEADER, bind_southbound_trace_id,
)
from agent_gateway.telemetry import TraceOperation, current_request_trace, record_cleanup_result, trace_operation
from agent_gateway.trace_context import outbound_trace_headers, resolve_trace_id


logger = logging.getLogger(__name__)
# Eviction only causes a later policy refresh. Uncertain operations keep their IDs.
_MAX_APPLIED_NETWORK_POLICIES = 1024


def trace_headers(headers: dict[str, str], trace_id: str | None = None) -> dict[str, str]:
    """Propagate business tracing independently of ADX operation identities."""
    carrier = outbound_trace_headers(headers, trace_id)
    carrier[TRACE_ID_HEADER] = bind_southbound_trace_id(carrier[TRACE_ID_HEADER])
    return carrier


def _resolve_trace_id(trace_id: str | None = None) -> str:
    return bind_southbound_trace_id(resolve_trace_id(trace_id))


def _detached_trace_context(trace_id: str | None) -> dict[str, str] | None:
    # Pin a detached caller's root to its business ID so ADX receives the real span as parent.
    if trace_id and current_request_trace() is None:
        return {'x-trace-id': trace_id}
    return None


class AdxControlError(AgentApiError):
    """Environment failure compatible with the existing Gateway lifecycle contract."""
    def __init__(self, message: str, *, code: str = 'SERVICE_UNAVAILABLE',
                 outcome: str | None = None, status_code: int | None = None) -> None:
        super().__init__(message, status_code=status_code)
        self.code = code
        self.outcome = outcome


class AdxCreateTimeout(AdxControlError, AgentTimeoutError):
    """An unknown create outcome must retain its instance and request identities."""


class AdxCreateUncertain(AdxControlError, AgentCreateUncertainError):
    """Preserve the attempted generation when ADX cannot confirm creation."""


class AdxGenerationMismatch(AdxControlError, AgentGenerationMismatchError):
    """The existing Environment is confirmed to belong to another generation."""


class AdxEnvironmentNotFoundError(AdxControlError, AgentNotFoundError):
    """Confirmed native absence satisfies the Gateway retirement fence."""


class AdxControlClient:
    def __init__(self, config: AdxRouterConfig, *, transport: httpx.AsyncBaseTransport | None = None,
                 ssl_context: ssl.SSLContext | None = None) -> None:
        self.config = config
        self.agent_namespace = config.router.agent_namespace
        self.ingress_url = config.ingress_url
        self.frontend_endpoint = config.ingress_url
        self.server_ready = False
        self.agent_idle_timeout_seconds = config.router.sandbox_idle_timeout_seconds
        self.http = httpx.AsyncClient(
            timeout=config.connect_timeout_seconds, follow_redirects=False, transport=transport,
            verify=ssl_context if ssl_context is not None else True,
        )
        self._creates: dict[str, tuple[str, str]] = {}
        self._deletes: dict[str, str] = {}
        # Active and waiting operations keep the shared lock alive.
        self._environment_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._network_applied: OrderedDict[str, str] = OrderedDict()
        self._network_pending: dict[str, tuple[str, str, dict]] = {}
        self._compile_network_policy = lru_cache(maxsize=128)(self._compile_network_policy)

    async def connect(self, uri: str) -> None:
        del uri
        self.server_ready = True

    async def disconnect(self) -> None:
        self.server_ready = False
        await self.close()

    async def close(self) -> None:
        self._compile_network_policy.cache_clear()
        await self.http.aclose()

    @staticmethod
    def set_or_update_server_config(*, config: dict, env: dict | None = None) -> None:
        # The business router owns server defaults and includes them in launch specs.
        del config, env

    async def _request(self, method: str, path: str, *, body: dict | None = None,
                       request_id: str | None = None, operation_id: str | None = None, params: dict | None = None,
                       missing_ok: bool = False, trace_id: str | None = None) -> Any:
        # DELETE and network updates embed the environment name in the URL.
        trace_path = re.sub(r'/environments/[^/]+', '/environments/{environment}', path, count=1)
        with trace_operation(
            'adx.control.request',
            trace_context=_detached_trace_context(trace_id),
            attributes={'http.request.method': method, 'adx.path': trace_path},
        ) as operation:
            if operation is not None:
                if method == 'GET' and not request_id:
                    request_id = 'query-' + uuid.uuid4().hex
                if request_id:
                    operation.set_attribute('adx.request_id', str(request_id))
                if operation_id:
                    operation.set_attribute('adx.operation_id', str(operation_id))
            return await self._request_impl(
                method, path, body=body, request_id=request_id, operation_id=operation_id,
                params=params, missing_ok=missing_ok, trace_id=trace_id, operation=operation,
            )

    async def _request_impl(self, method: str, path: str, *, body: dict | None = None,
                            request_id: str | None = None, operation_id: str | None = None,
                            params: dict | None = None, missing_ok: bool = False,
                            trace_id: str | None = None, operation: Any = None) -> Any:
        headers = trace_headers({'Authorization': 'Bearer ' + self.config.token}, trace_id)
        if request_id:
            headers['X-Request-Id'] = request_id
        if operation_id:
            headers['X-ADX-Request-ID'] = operation_id
        try:
            response = await self.http.request(method, urljoin(self.config.ingress_url, path),
                                               headers=headers, json=body, params=params)
        except httpx.RequestError as exc:
            error = AdxCreateTimeout if method == 'POST' and path.endswith('/environments') else AdxControlError
            raise error('ADX operation outcome is unknown; reuse the same instance', outcome='unknown') from exc
        status = response.status_code
        if operation is not None:
            operation.set_attribute('http.response.status_code', status)
        if missing_ok and status == 404:
            return None
        try:
            value = response.json()
        except ValueError as exc:
            if status >= 300:
                raise AdxControlError(
                    f'ADX {method} returned HTTP {status}',
                    status_code=status,
                ) from exc
            raise AdxControlError('Invalid ADX response') from exc
        if status >= 300:
            error = value.get('error') if isinstance(value, dict) else None
            code = error.get('code', 'SERVICE_UNAVAILABLE') if isinstance(error, dict) else 'SERVICE_UNAVAILABLE'
            outcome = error.get('outcome') if isinstance(error, dict) else None
            message = value.get('message') if isinstance(value, dict) else None
            response_request_id = error.get('requestId') if isinstance(error, dict) else None
            detail = f'ADX {method} returned HTTP {status}'
            if isinstance(message, str) and message.strip():
                detail = f'{detail}: {message}'
            correlation_id = response_request_id or request_id
            if correlation_id:
                detail = f'{detail} (request ID: {correlation_id})'
            raise AdxControlError(detail, code=code, outcome=outcome, status_code=status)
        result = value
        if isinstance(value, dict) and 'data' in value and 'code' in value:
            if value['code'] not in (200, 201):
                raise AdxControlError('ADX operation failed')
            if value['data'] is None:
                result = None
            else:
                try:
                    result = json.loads(base64.b64decode(value['data'], validate=True))
                except (ValueError, TypeError) as exc:
                    raise AdxControlError('Invalid ADX response envelope') from exc
        # ADX confirms deletion with an empty success envelope. A tolerated
        # 404 or an asynchronous 202 must not satisfy the cleanup owner.
        if method == 'DELETE' and status == 200 and isinstance(value, dict):
            if (value.get('code') == 200 and result is None) or (
                isinstance(result, dict) and result.get('success') is True
            ):
                record_cleanup_result('frontend.delete', 'success')
        return result

    async def _lookup(self, instance: str, *, trace_id: str | None = None,
                      wait_op: TraceOperation | None = None) -> dict | None:
        observed_delete = self._deletes.get(instance)
        # Only readiness polls share a span. Other callers use this same endpoint
        # to check ownership, deletion or reuse and need an independent request.
        params = {'instance_id': instance}
        if wait_op is None:
            value = await self._request('GET', '/api/instances', params=params, missing_ok=True, trace_id=trace_id)
        else:
            value = await self._request_impl('GET', '/api/instances', params=params, missing_ok=True,
                                             trace_id=trace_id, operation=wait_op)
        if value is None or value == []:
            self._network_applied.pop(instance, None)
            if observed_delete is not None:
                # Release only the deletion observed before the authoritative GET.
                async with self._environment_locks.setdefault(instance, asyncio.Lock()):
                    if self._deletes.get(instance) == observed_delete:
                        self._forget_environment(instance)
            return None
        if not isinstance(value, list) or len(value) != 1:
            raise AdxControlError('ADX Environment identity or tenant mismatch', code='CONFLICT')
        entry = value[0]
        if (not isinstance(entry, dict) or entry.get('id') != instance
                or entry.get('tenant_id') != self.config.tenant):
            raise AdxControlError('ADX Environment identity or tenant mismatch', code='CONFLICT')
        return entry

    async def get_agent_info(self, instance_id: str, *, trace_id: str | None = None,
                             wait_op: TraceOperation | None = None) -> dict:
        # Let the GET span supply an implicit ID even if the original Web writer has finished.
        value = await self._lookup(instance_id, trace_id=trace_id, wait_op=wait_op)
        if value is None:
            raise AdxEnvironmentNotFoundError('ADX Environment not found', code='NOT_FOUND')
        return value

    async def _instance_generation(self, instance: str, value: dict, *, trace_id: str | None = None) -> str | None:
        generation = (value.get('env_vars') or {}).get(AGENT_GENERATION_ENV)
        if generation is not None or value.get('status') != 'running':
            return generation
        # Tenant instance views may redact env_vars. Read only the lifecycle
        # marker from this exact running Environment, without an admin key.
        try:
            result = await self.invoke(instance, 'cmd.run', {
                'cmd': f'printf %s "${AGENT_GENERATION_ENV}"', 'timeout': 5,
            }, trace_id=trace_id)
        except AdxControlError:
            return None
        if result.get('exit_code') != 0:
            return None
        generation = result.get('stdout')
        return generation.strip() or None if isinstance(generation, str) else None

    async def _wait_before_next_status_poll(self, expires: float) -> None:
        """Spread status polls without sleeping beyond the shared deadline."""
        remaining = max(0.0, expires - asyncio.get_running_loop().time())
        interval = self.config.router.probes.wait_running_interval_seconds
        await asyncio.sleep(min(jittered_delay(interval), remaining))

    async def wait_until_running(self, instance_id: str, *, trace_id: str | None = None,
                                 expected_generation: str | None = None, deadline: float | None = None,
                                 confirmed_runtime_id: str | None = None) -> dict:
        trace_id = _resolve_trace_id(trace_id)
        loop = asyncio.get_running_loop()
        expires = deadline if deadline is not None else loop.time() + self.config.connect_timeout_seconds
        # Pin detached waits to the same business trace used by the HTTP headers.
        with trace_operation(
            'adx.environment.wait', trace_context={'x-trace-id': trace_id},
            attributes={'adx.poll.interval_ms': self.config.router.probes.wait_running_interval_seconds * 1000},
        ) as wait_op:
            if wait_op is not None:
                wait_op.set_environment(instance_id)
            return await self._poll_until_running(
                instance_id, trace_id=trace_id, expires=expires, expected_generation=expected_generation,
                confirmed_runtime_id=confirmed_runtime_id, wait_op=wait_op,
            )

    async def _poll_until_running(self, instance_id: str, *, trace_id: str, expires: float,
                                  expected_generation: str | None, confirmed_runtime_id: str | None,
                                  wait_op: TraceOperation | None) -> dict:
        observed = False
        generation_pending = False
        poll_count = 0
        status = 'unknown'
        try:
            async with asyncio.timeout_at(expires):
                while True:
                    poll_count += 1
                    try:
                        value = await self.get_agent_info(instance_id, trace_id=trace_id, wait_op=wait_op)
                    except AdxEnvironmentNotFoundError:
                        status = 'not_found'
                        if expected_generation is None:
                            raise
                        await self._wait_before_next_status_poll(expires)
                        continue
                    observed = True
                    status = value.get('status')
                    terminal = status in ('deleted', 'deleting') or (
                        status == 'failed' and not value.get('restart_pending')
                    )
                    # Computed once so every terminal raise below reports the same reason.
                    # An ADX version may return a non-dict failure; never let a shape
                    # mismatch escape as AttributeError from this wait loop.
                    reason = status or 'unknown'
                    failure = value.get('failure')
                    if isinstance(failure, dict) and failure.get('reason'):
                        reason = str(failure['reason'])
                    if expected_generation is not None:
                        generation_pending = True
                        actual = await self._instance_generation(instance_id, value, trace_id=trace_id)
                        generation_pending = actual is None
                        if actual is not None and actual != expected_generation:
                            raise AgentGenerationMismatchError('ADX Environment generation mismatch')
                        if actual is None and terminal:
                            if confirmed_runtime_id and confirmed_runtime_id == value.get('runtime_id'):
                                raise AgentFailedError(
                                    f'ADX replacement Environment is not available: {reason}'
                                )
                            # This name alone cannot authorize deletion of another incarnation.
                            raise AdxCreateUncertain(
                                f'Terminal ADX Environment ownership is unknown: {reason}',
                                outcome='unknown',
                            )
                        if actual is None:
                            await self._wait_before_next_status_poll(expires)
                            continue
                    if status in ('running', 'paused', 'pausing', 'resuming'):
                        return value
                    if terminal:
                        if expected_generation is not None:
                            raise AgentFailedError(
                                f'ADX replacement Environment is not available: {reason}'
                            )
                        raise AdxControlError(f'ADX Environment is not available: {reason}')
                    await self._wait_before_next_status_poll(expires)
        except TimeoutError as exc:
            if expected_generation is not None and not observed:
                # The translated error name alone does not indicate a timeout.
                if wait_op is not None:
                    wait_op.record_outcome('timeout', reason=AgentNotVisibleError.__name__)
                raise AgentNotVisibleError('ADX replacement Environment is not visible yet') from exc
            if generation_pending:
                raise AdxCreateTimeout('Timed out confirming the ADX Environment generation') from exc
            raise AdxCreateTimeout('Timed out waiting for the ADX Environment to become available') from exc
        finally:
            if wait_op is not None:
                wait_op.set_attribute('adx.poll.count', poll_count)
                wait_op.set_attribute('adx.final.status', status if isinstance(status, str) and status else 'unknown')

    def resolve_runtime_class(self, runtime_spec: dict, *, builtin: bool) -> str:
        """Keep deployment defaults for builtin agents and honor custom launch specs."""
        if builtin:
            return self.config.runtime_class
        return runtime_spec.get('sandbox_type') or self.config.runtime_class

    def _creation_body(self, namespace: str, name: str, workspace: str, runtime_spec: dict,
                       env_vars: dict | None, mounts: list | None, *, builtin: bool | None = None,
                       web_port: int | None = None) -> dict:
        spec = copy.deepcopy(runtime_spec)
        rootfs = spec.get('rootfs') or {}
        if not isinstance(rootfs, dict):
            raise ValueError('launch-spec rootfs must be a mapping')
        image = rootfs.get('imageurl') or rootfs.get('image_url')
        if builtin is None:
            builtin = image == 'jiuwenswarm-agent-runtime:latest' and (
                spec.get('sandbox_type') == 'supervisor' or name.endswith('+jiuwenswarm')
            )
        runtime_class = self.resolve_runtime_class(spec, builtin=builtin)
        if builtin:
            image = self.config.builtin_image
        body = {'namespace': namespace, 'name': name,
                'cpu': spec.get('cpu', 1000), 'memory': spec.get('memory', 2048),
                'env': dict(env_vars or {}),
                'mounts': [{'type': 'bind', 'host_path': workspace, 'target': self.config.workspace_target,
                            'options': ['rbind', 'rw']}]}
        local_rootfs = rootfs if rootfs.get('type') == 'local' else None
        if builtin and self.config.builtin_launch:
            local_rootfs = self.config.builtin_launch.get('rootfs', local_rootfs)
        if local_rootfs is not None:
            validate_local_rootfs(local_rootfs, 'Agent launch specification')
            body['rootfs'] = {'type': 'local', 'path': local_rootfs['path'], 'runtime': runtime_class}
        elif image:
            body['rootfs'] = {'type': 'image', 'imageurl': image, 'runtime': runtime_class}
            body['inheritEntrypoint'] = True
        elif not builtin:
            raise ValueError('Custom Agent launch specification requires an image or Local rootfs')
        if runtime_class == 'runsc':
            timeout = self.agent_idle_timeout_seconds
            if not math.isfinite(timeout):
                raise ValueError('Agent idle timeout must be finite')
            seconds = math.ceil(max(0, timeout))
            if seconds >= 1 << 64:
                raise ValueError('Agent idle timeout exceeds uint64')
            body['idleTimeoutSeconds'] = seconds
        if self.config.restart_policy is not None:
            body['restartPolicy'] = dict(self.config.restart_policy)
        process = {}
        if spec.get('cmds') is not None:
            process['commands'] = spec['cmds']
        if rootfs.get('user'):
            process['user'] = rootfs['user']
        if spec.get('code_path'):
            process['cwd'] = spec['code_path']
        # Some deployments own the builtin command and identity in the image
        # binding. Only that explicit mode omits per-create process overrides.
        if process and not (builtin and image and self.config.builtin_process_from_image):
            body['process'] = process
        for mount in [*rootfs.get('mounts', []), *(mounts or [])]:
            binding = {'type': 'bind', 'host_path': mount['source'], 'target': mount['target'],
                       'options': ['rbind', 'ro' if mount.get('readonly') else 'rw']}
            if binding not in body['mounts']:
                body['mounts'].append(binding)
        ports = []
        for value in rootfs.get('ports', []):
            text = str(value)
            protocol, _, port = text.rpartition(':')
            if protocol and protocol.lower() != 'tcp':
                raise ValueError('ADX only supports TCP workload ports')
            ports.append(str(int(port or text)))
        probes = spec.get('probes') or {}
        startup = probes.get('startup') or probes.get('readiness')
        if startup:
            readiness = copy.deepcopy(startup)
            attempts = readiness.pop('failureThreshold', 1)
            body['initCallTimeoutSeconds'] = max(30, readiness.get('initialDelaySeconds', 0)
                + readiness.get('periodSeconds', 2) * attempts + readiness.get('timeoutSeconds', 1))
            body['readinessProbe'] = readiness
        if probes.get('liveness'):
            body['healthcheckProbe'] = copy.deepcopy(probes['liveness'])
        for probe in [body.get('readinessProbe'), body.get('healthcheckProbe')]:
            if probe:
                action = probe.get('tcpSocket') or probe.get('httpGet')
                if action and 'port' in action:
                    ports.append(str(action['port']))
        if not builtin and web_port is not None:
            ports.append(str(web_port))
            body['dataPlane'] = {'portForwardSecurityMode': 'tls'}
        body['ports'] = sorted(set(ports))
        if builtin and self.config.builtin_launch:
            launch = self.config.builtin_launch
            if runtime_class == 'runsc' and 'workspace_mount_options' in launch:
                options = launch['workspace_mount_options']
                allowed = {'rw', 'ro', 'nosuid', 'nodev', 'noexec', 'disable_file_handle_sharing'}
                error = 'builtin workspace_mount_options must be unique writable bind options'
                if not isinstance(options, list) or not options:
                    raise ValueError(error)
                if any(not isinstance(value, str) or value not in allowed for value in options):
                    raise ValueError(error)
                if len(set(options)) != len(options) or 'rw' not in options or 'ro' in options:
                    raise ValueError(error)
                body['mounts'][0]['options'] = ['rbind', *options]
            if 'network' in launch:
                _, policy = self._builtin_network_policy(workspace)
                body['network'] = copy.deepcopy(policy)
            body['process'] = copy.deepcopy(launch['process'])
            body['mounts'].extend(copy.deepcopy(launch.get('mounts', [])))
            body['env'] = {**copy.deepcopy(launch.get('image_env', {})), **body['env'],
                           **copy.deepcopy(launch.get('env', {}))}
        ca_cert = self.config.ca_cert_path
        if ca_cert and not any(mount.get('target') == SANDBOX_CA_CERT_PATH for mount in body['mounts']):
            body['mounts'].append({'type': 'bind', 'host_path': ca_cert, 'target': SANDBOX_CA_CERT_PATH,
                                   'options': ['rbind', 'ro']})
        if builtin:
            from agent_gateway.extensions.adx.runtime_config import (
                managed_sandbox_settings, runtime_environment_settings,
            )
            # The built-in AgentServer only reads the JIUWENSWARM_* names; keep them.
            body['env']['JIUWENSWARM_RUNTIME_SETTINGS'] = json.dumps(runtime_environment_settings())
            body['env']['JIUWENSWARM_AGENTOS_SANDBOX_CONFIG'] = json.dumps(managed_sandbox_settings())
            body['env']['HOME'] = self.config.workspace_target
            body['env']['JIUWENSWARM_HOME'] = self.config.workspace_target
            # The built-in AgentServer authenticates tool requests to the node.
            body['env']['ADX_TOKEN'] = self.config.token
        if local_rootfs is not None and not body.get('process', {}).get('commands'):
            raise ValueError('Local Agent rootfs requires process commands in its launch specification')
        return body

    def _compile_network_policy(self, model_origins: tuple[str, ...]) -> tuple[str, dict]:
        from agent_gateway.extensions.adx.network import agent_policy, http_policy

        network = self.config.builtin_launch['network']
        policy = http_policy(agent_policy(
            {'ingress_url': network['ingress_url'], 'ingress_policy_peer': network.get('ingress_policy_peer')},
            model_origins, network.get('allowed_internal_origins', []),
            profile=network.get('profile', 'N2'), blocked_cidrs=network.get('blocked_cidrs', []),
        ))
        return self._policy_digest(policy), policy

    @staticmethod
    def _policy_digest(policy: dict) -> str:
        return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()

    def _remember_applied_policy(self, instance: str, digest: str) -> None:
        self._network_applied[instance] = digest
        self._network_applied.move_to_end(instance)
        if len(self._network_applied) > _MAX_APPLIED_NETWORK_POLICIES:
            self._network_applied.popitem(last=False)

    def _builtin_network_policy(self, workspace: str) -> tuple[str, dict]:
        from agent_gateway.extensions.adx.network import workspace_model_origins

        return self._compile_network_policy(tuple(workspace_model_origins(workspace)))

    async def ensure_builtin_network(self, instance: str, workspace: str) -> None:
        launch = self.config.builtin_launch or {}
        if 'network' not in launch:
            return
        async with self._environment_locks.setdefault(instance, asyncio.Lock()):
            digest, desired = self._builtin_network_policy(workspace)
            # Reconcile an ambiguous previous replacement before submitting a
            # different policy. A model switch must not reorder old mutations.
            if instance in self._network_pending:
                await self._apply_pending_network(instance)
            if self._network_applied.get(instance) == digest:
                self._network_applied.move_to_end(instance)
                return
            self._network_pending[instance] = (digest, 'network-' + uuid.uuid4().hex, desired)
            await self._apply_pending_network(instance)

    async def _apply_pending_network(self, instance: str) -> None:
        digest, operation, policy = self._network_pending[instance]
        try:
            await self._request('PUT', f'/api/environment/v1/environments/{quote(instance, safe="")}/network',
                                body=policy, request_id=operation, operation_id=operation)
        except AdxControlError as error:
            if error.outcome in ('terminal', 'not_started') or error.code in ('INVALID_ARGUMENT', 'PERMISSION_DENIED', 'NOT_FOUND'):
                self._network_pending.pop(instance, None)
            raise
        self._remember_applied_policy(instance, digest)
        self._network_pending.pop(instance, None)

    async def create_sandbox(self, *, namespace: str, name: str, workspace: str, runtime_spec: dict,
                             env_vars: dict | None = None, mounts: list | None = None,
                             trace_id: str | None = None, builtin: bool | None = None,
                             web_port: int | None = None,
                             trace_env: Callable[[str], dict[str, str]] | None = None) -> SandboxInfo:
        trace_id = _resolve_trace_id(trace_id)
        instance = f'{namespace}-{name}'
        existing = await self._lookup(instance, trace_id=trace_id)
        if existing is not None:
            expected_generation = (env_vars or {}).get(AGENT_GENERATION_ENV)
            if expected_generation is not None:
                actual = await self._instance_generation(instance, existing, trace_id=trace_id)
                if actual is None:
                    raise AdxCreateUncertain('ADX Environment generation is not visible yet', outcome='unknown')
                if actual != expected_generation:
                    raise AdxGenerationMismatch('ADX Environment name belongs to another Agent generation',
                                                code='CONFLICT', outcome='not_started')
            return await self._ready_sandbox_info(instance, trace_id=trace_id)
        if instance in self._deletes:
            # Confirmed absence permits a fresh create after an uncertain delete.
            self._forget_environment(instance)
        previous_attempt = self._creates.get(instance)
        operation = previous_attempt[0] if previous_attempt is not None else 'create-' + uuid.uuid4().hex
        if trace_env is not None:
            env_vars = {**(env_vars or {}), **trace_env(operation)}
        body = self._creation_body(namespace, name, workspace, runtime_spec, env_vars, mounts,
                                   builtin=builtin, web_port=web_port)
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        attempt = self._creates.setdefault(instance, (operation, digest))
        if digest != attempt[1]:
            raise AdxControlError('Create specification changed while its outcome is unknown', code='CONFLICT')
        try:
            result = await self._request('POST', '/api/environment/v1/environments', body=body,
                                         request_id=operation, trace_id=trace_id)
        except AdxControlError as error:
            if error.status_code == 429:
                # The first POST was rejected. A replay can still refer to a live Environment.
                if previous_attempt is None and self._creates.get(instance) is attempt:
                    self._creates.pop(instance)
                raise
            if error.outcome in ('terminal', 'not_started') or error.code in (
                'INVALID_ARGUMENT', 'PERMISSION_DENIED', 'UNAUTHENTICATED', 'NOT_FOUND',
            ):
                if self._creates.get(instance) is attempt:
                    self._creates.pop(instance)
                raise
            raise AdxCreateUncertain(str(error), code=error.code, outcome='unknown',
                                     status_code=error.status_code) from error
        if not isinstance(result, dict) or result.get('environmentId') != instance:
            raise AdxCreateUncertain('ADX create returned an unexpected Environment ID', outcome='unknown')
        if 'network' in body:
            self._remember_applied_policy(instance, self._policy_digest(body['network']))
        return await self._ready_sandbox_info(instance, trace_id=trace_id)

    async def _ready_sandbox_info(self, instance: str, *, trace_id: str | None = None) -> SandboxInfo:
        # Registry requires placement on the initial POST. Read the actual ADX
        # runtime before publishing the sandbox to the business router.
        trace_id = _resolve_trace_id(trace_id)
        attempt = self._creates.get(instance)
        deadline = asyncio.get_running_loop().time() + self.config.router.probes.wait_running_timeout_seconds
        view = await self.wait_until_running(instance, trace_id=trace_id, deadline=deadline)
        if attempt is not None and self._creates.get(instance) is attempt:
            self._creates.pop(instance)
        metadata = {**view, 'node': view.get('node_ip') or '',
                    'address': view.get('sandbox_ip') or '', 'trace_id': trace_id}
        return SandboxInfo(instance, metadata=metadata)

    def _forget_environment(self, instance: str) -> None:
        self._creates.pop(instance, None)
        self._deletes.pop(instance, None)
        self._network_applied.pop(instance, None)
        self._network_pending.pop(instance, None)

    async def delete_sandbox(self, sandbox_id: str, *, trace_id: str | None = None) -> None:
        trace_id = _resolve_trace_id(trace_id)
        # Keep policy results from repopulating the cache after deletion.
        async with self._environment_locks.setdefault(sandbox_id, asyncio.Lock()):
            operation = self._deletes.setdefault(sandbox_id, 'delete-' + uuid.uuid4().hex)
            await self._request(
                'DELETE', f'/api/environment/v1/environments/{quote(sandbox_id, safe="")}',
                request_id=operation, missing_ok=True, trace_id=trace_id,
            )
            self._forget_environment(sandbox_id)
            logger.info('[ADX] environment.delete.ok instance_id=%s request_id=%s trace_id=%s',
                        sandbox_id, operation, trace_id)

    async def invoke(self, environment: str, action: str, args: dict, *, trace_id: str | None = None) -> dict:
        rid = 'invoke-' + uuid.uuid4().hex
        with trace_operation(
            'adx.control.invoke',
            trace_context=_detached_trace_context(trace_id),
            attributes={'adx.action': action, 'adx.environment': environment},
        ) as operation:
            if operation is not None:
                operation.set_attribute('adx.request_id', rid)
            return await self._invoke_impl(environment, action, args, rid, trace_id, operation)

    async def _invoke_impl(self, environment: str, action: str, args: dict, rid: str,
                           trace_id: str | None, operation: Any) -> dict:
        try:
            response = await self.http.post(
                urljoin(self.config.ingress_url, f'/direct/{quote(environment, safe="")}/invoke'),
                headers=trace_headers({'Authorization': 'Bearer ' + self.config.token, 'X-ADX-Request-ID': rid}, trace_id),
                json={'action': action, 'args': args, 'requestId': rid},
            )
        except httpx.RequestError as exc:
            raise AdxControlError('ADX operation outcome is unknown; operation was not replayed') from exc
        if operation is not None:
            operation.set_attribute('http.response.status_code', response.status_code)
        try:
            result = response.json()
        except ValueError as exc:
            raise AdxControlError('Invalid ADX operation response') from exc
        if not isinstance(result, dict):
            raise AdxControlError('Invalid ADX operation response')
        if result.get('error') and response.status_code in (200, 400, 404):
            error = result['error']
            message = str(error.get('message') or result.get('message') or error) if isinstance(error, dict) else str(error)
            error_code = str(error.get('code') or '') if isinstance(error, dict) else str(result.get('error_code') or '')
            if error_code.upper() == 'FILE_NOT_FOUND':
                code = 'file_not_found'
            elif isinstance(error, dict) and error_code.upper() in ('NOT_FOUND', 'INSTANCE_NOT_FOUND'):
                code = 'instance_not_found'
            elif (action.startswith('file.') and response.status_code in (200, 400)
                  and ('not found' in message.lower() or 'no such file' in message.lower())):
                # Older Execd file actions report path errors without a structured code.
                code = 'file_not_found'
            else:
                code = error_code or 'INTERNAL_ERROR'
            raise AdxControlError(message, code=code)
        if response.status_code >= 300:
            raise AdxControlError(f'ADX operation returned HTTP {response.status_code}')
        return result
