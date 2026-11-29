from __future__ import annotations

import email.utils
import os
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from auto_router.close_aware_stream import CloseAwareStream
from auto_router.models import ProviderConfig, ProviderHealth, ProviderResponse, RouterRequest
from auto_router.provider_credential_file import ProviderCredentialHold, read_provider_token_file


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retryable: bool = True,
        retry_after_seconds: int | None = None,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.headers = headers or {}


def _safe_endpoint(url: str) -> str:
    """Return a diagnostic URL without credentials, query, or fragment.

    Health and probe-history errors are persisted and surfaced on admin pages,
    so they must name the failing runtime endpoint without echoing tokens or
    arbitrary upstream response content.
    """
    parsed = urlsplit(url)
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", "")).rstrip("/")


@dataclass
class ProviderStreamResponse:
    provider: str
    model: str
    status_code: int
    headers: dict[str, str]
    body: AsyncIterator[bytes]


class OpenAICompatibleProvider:
    """Minimal OpenAI-compatible provider adapter."""

    def __init__(self, config: ProviderConfig, timeout_seconds: float = 120.0, connect_timeout_seconds: float | None = None):
        self.config = config
        self.timeout_seconds = timeout_seconds
        self.connect_timeout_seconds = connect_timeout_seconds
        # Connect fast (so dead/unreachable nodes fail immediately) but allow a
        # longer read window for genuinely slow-but-working generation. Pool/queue
        # waits stay short so a saturated client doesn't add latency.
        self._http_timeout = httpx.Timeout(
            connect=connect_timeout_seconds if connect_timeout_seconds else timeout_seconds,
            read=timeout_seconds,
            write=min(timeout_seconds, 30.0),
            pool=5.0,
        )

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._http_timeout)

    @property
    def name(self) -> str:
        return self.config.name

    def is_configured(self) -> bool:
        if self.config.api_key_file:
            if self.config.api_key_env:
                return False
            try:
                return bool(read_provider_token_file(self.config.api_key_file))
            except ProviderCredentialHold:
                return False
        if self.config.api_key_env:
            return bool(os.getenv(self.config.api_key_env))
        # Existing tokenless LM Studio callers continue to work until
        # their explicit per-provider required-token migration.
        return True

    async def health(self) -> ProviderHealth:
        if not self.is_configured():
            return ProviderHealth(provider=self.name, ok=False, detail="missing API key")
        url = f"{self.config.base_url.rstrip('/')}/models"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(url, headers=self._headers())
            # 401/403 mean denied credentials, not a healthy loaded model.
            # Redirects and all other non-2xx codes also fail readiness.
            if 200 <= response.status_code < 300:
                return ProviderHealth(provider=self.name, ok=True, detail=f"HTTP {response.status_code}")
            return ProviderHealth(provider=self.name, ok=False, detail=f"HTTP {response.status_code}")
        except Exception as exc:  # pragma: no cover - network dependent
            return ProviderHealth(
                provider=self.name,
                ok=False,
                detail=f"{_safe_endpoint(url)}: {type(exc).__name__}",
            )

    async def list_models(self) -> list[dict[str, Any]]:
        if not self.is_configured():
            raise ProviderError(f"provider {self.name} is not configured", retryable=True)
        url = f"{self.config.base_url.rstrip('/')}/models"
        try:
            async with httpx.AsyncClient(timeout=min(self.timeout_seconds, 30.0)) as client:
                response = await client.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            # Transport exceptions may echo query parameters or credential data.
            # Name the exact endpoint and preserve the failure category, never
            # upstream exception text.
            raise ProviderError(
                f"provider {self.name} model discovery failed at {_safe_endpoint(url)} "
                f"({type(exc).__name__})"
            ) from None
        if response.status_code >= 400:
            raise ProviderError(
                f"provider {self.name} model discovery returned HTTP {response.status_code}",
                status_code=response.status_code,
                retryable=response.status_code in {408, 409, 425, 429, 500, 502, 503, 504},
                retry_after_seconds=parse_retry_after(response.headers),
            )
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            return []
        return [normalize_model_record(item) for item in data if isinstance(item, dict)]

    async def chat_completions(self, request: RouterRequest, provider_model: str) -> ProviderResponse:
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        return await self._post("/chat/completions", payload, provider_model)

    async def responses(self, request: RouterRequest, provider_model: str) -> ProviderResponse:
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        return await self._post("/responses", payload, provider_model)

    async def embeddings(self, request: RouterRequest, provider_model: str) -> ProviderResponse:
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        return await self._post("/embeddings", payload, provider_model)

    async def completions(self, request: RouterRequest, provider_model: str) -> ProviderResponse:
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        return await self._post("/completions", payload, provider_model)

    async def stream_chat_completions(self, request: RouterRequest, provider_model: str) -> ProviderStreamResponse:
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        return await self._stream_post("/chat/completions", payload, provider_model)

    async def stream_responses(self, request: RouterRequest, provider_model: str) -> ProviderStreamResponse:
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        return await self._stream_post("/responses", payload, provider_model)

    async def stream_completions(self, request: RouterRequest, provider_model: str) -> ProviderStreamResponse:
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        return await self._stream_post("/completions", payload, provider_model)

    async def _post(self, path: str, payload: dict[str, Any], provider_model: str) -> ProviderResponse:
        if not self.is_configured():
            raise ProviderError(f"provider {self.name} is not configured", retryable=True)
        url = f"{self.config.base_url.rstrip('/')}{path}"
        try:
            async with self._client() as client:
                response = await client.post(url, headers=self._headers(), json=payload)
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"provider {self.name} request failed at {_safe_endpoint(url)} "
                f"({type(exc).__name__})"
            ) from None
        if response.status_code >= 400:
            retryable = response.status_code in {408, 409, 425, 429, 500, 502, 503, 504}
            raise ProviderError(
                f"provider {self.name} returned HTTP {response.status_code}",
                status_code=response.status_code,
                retryable=retryable,
                retry_after_seconds=parse_retry_after(response.headers),
            )
        data = response.json()
        usage = _normalize_usage(data.get("usage") if isinstance(data, dict) else None)
        return ProviderResponse(provider=self.name, model=provider_model, data=data, usage=usage, status_code=response.status_code)

    async def _stream_post(self, path: str, payload: dict[str, Any], provider_model: str) -> ProviderStreamResponse:
        if not self.is_configured():
            raise ProviderError(f"provider {self.name} is not configured", retryable=True)
        url = f"{self.config.base_url.rstrip('/')}{path}"
        client = self._client()
        stream_cm = client.stream("POST", url, headers=self._headers(), json=payload)
        try:
            response = await stream_cm.__aenter__()
        except Exception as exc:
            await client.aclose()
            raise ProviderError(
                f"provider {self.name} request failed at {_safe_endpoint(url)} "
                f"({type(exc).__name__})"
            ) from None
        if response.status_code >= 400:
            # The upstream error body and arbitrary headers are untrusted and
            # can echo prompts, secrets or credential material. Do not buffer
            # or forward them into ProviderError / trace storage.
            try:
                await stream_cm.__aexit__(None, None, None)
            finally:
                await client.aclose()
            retryable = response.status_code in {408, 409, 425, 429, 500, 502, 503, 504}
            raise ProviderError(
                f"provider {self.name} returned HTTP {response.status_code}",
                status_code=response.status_code,
                retryable=retryable,
                retry_after_seconds=parse_retry_after(response.headers),
            )

        async def close_unstarted() -> None:
            try:
                await stream_cm.__aexit__(None, None, None)
            finally:
                await client.aclose()

        async def body_stream() -> AsyncIterator[bytes]:
            # A client can close this generator mid-stream on revocation.
            # Explicitly close the nested raw iterator before the HTTP
            # context; nested finally blocks preserve client cleanup when
            # either inner close fails. This does NOT prove remote inference
            # stopped; it only bounds cleanup of this client connection.
            raw_iterator = response.aiter_raw()
            try:
                async for chunk in raw_iterator:
                    yield chunk
            finally:
                try:
                    close_iterator = getattr(raw_iterator, "aclose", None)
                    if callable(close_iterator):
                        await close_iterator()
                finally:
                    try:
                        await stream_cm.__aexit__(None, None, None)
                    finally:
                        await client.aclose()

        headers = {key.lower(): value for key, value in response.headers.items()}
        return ProviderStreamResponse(provider=self.name, model=provider_model, status_code=response.status_code, headers=headers, body=CloseAwareStream(body_stream(), close_unstarted))

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        headers.update(self.config.headers)
        if self.config.api_key_file:
            if self.config.api_key_env or any(k.casefold() == "authorization" for k in headers):
                raise ProviderError("conflicting provider token sources", retryable=False)
            try:
                api_key = read_provider_token_file(self.config.api_key_file)
            except ProviderCredentialHold as exc:
                raise ProviderError(f"provider credentials unavailable: {exc}", retryable=False) from None
            headers["Authorization"] = f"Bearer {api_key}"
        elif self.config.api_key_env:
            api_key = os.getenv(self.config.api_key_env)
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
        return headers


def _loaded_instances(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Return loaded instances for an LM Studio model entry.

    LM Studio has reported residency two ways across versions. Older builds
    emitted a ``loaded_instances`` list; current builds omit that key entirely
    and report ``state`` plus ``loaded_context_length`` on the native
    ``/api/v0/models`` endpoint. Reading only ``loaded_instances`` therefore
    classified every model on a current build as not loaded, which is how the
    provider registry came to advertise models no host was serving.
    """
    instances = item.get("loaded_instances")
    if isinstance(instances, list) and instances:
        return [i for i in instances if isinstance(i, dict)]
    return []


def _is_loaded(item: dict[str, Any], instances: list[dict[str, Any]]) -> bool:
    """A model is loaded when instances exist or the native state says so."""
    if instances:
        return True
    state = str(item.get("state") or "").strip().lower()
    if state in {"loaded", "ready", "in_use", "in-use"}:
        return True
    return item.get("loaded") is True


def normalize_model_record(item: dict[str, Any]) -> dict[str, Any]:
    model_id = item.get("id") or item.get("key") or item.get("name") or item.get("display_name") or item.get("model")
    return {
        "id": model_id,
        "object": item.get("object", "model"),
        "owned_by": item.get("owned_by") or item.get("publisher") or item.get("owner"),
        "created": item.get("created"),
        "raw": item,
    }


def _normalize_usage(usage: Any) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {}
    normalized: dict[str, int] = {}
    for key in ("prompt_tokens", "input_tokens", "completion_tokens", "output_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, bool):
            continue
        try:
            if value is not None:
                normalized[key] = int(value)
        except (TypeError, ValueError):
            continue
    details = usage.get("completion_tokens_details")
    if isinstance(details, dict):
        reasoning = details.get("reasoning_tokens")
        if not isinstance(reasoning, bool):
            try:
                if reasoning is not None:
                    normalized["reasoning_tokens"] = int(reasoning)
            except (TypeError, ValueError):
                pass
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = details.get("cached_tokens")
        if not isinstance(cached, bool):
            try:
                if cached is not None:
                    normalized["cached_tokens"] = int(cached)
            except (TypeError, ValueError):
                pass
    return normalized


def parse_retry_after(headers: httpx.Headers | dict[str, str]) -> int | None:
    value = headers.get("retry-after") or headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(int(float(value)), 0)
    except ValueError:
        try:
            parsed = email.utils.parsedate_to_datetime(value)
            return max(int(parsed.timestamp() - time.time()), 0)
        except Exception:
            return None


class LMStudioProvider(OpenAICompatibleProvider):
    async def list_models(self) -> list[dict[str, Any]]:
        if not self.is_configured():
            raise ProviderError(f"provider {self.name} is not configured", retryable=True)
        native_root = self._lmstudio_native_root()
        native_url = f"{native_root}/api/v1/models"
        try:
            async with httpx.AsyncClient(timeout=min(self.timeout_seconds, 30.0)) as client:
                response = await client.get(native_url, headers=self._headers())
        except httpx.HTTPError as exc:
            # Transport exceptions may echo query parameters or credential data.
            # Name the exact native endpoint and preserve the failure category,
            # never upstream exception text.
            raise ProviderError(
                f"provider {self.name} model discovery failed at {_safe_endpoint(native_url)} "
                f"({type(exc).__name__})"
            ) from None
        if response.status_code >= 400:
            # A bare llama-server exposes no LM Studio native API (404). The
            # OpenAI-compatible listing still names the model being served, but it
            # carries no residency field at all -- an entry is only
            # {id, object, owned_by}. Tag the records so consumers can tell
            # "cannot determine residency" apart from "measured as not resident".
            # Without this, bool(entry.get("loaded")) coerces absence to False
            # and a lane that is demonstrably serving is reported idle.
            fallback = await super().list_models()
            for record in fallback:
                record["residency"] = "unknown"
                record["source"] = "openai_compat_fallback"
                record["loaded"] = None
            return fallback
        payload = response.json()
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            return []
        records: list[dict[str, Any]] = []
        for item in models:
            if not isinstance(item, dict):
                continue
            loaded_instances = _loaded_instances(item)
            loaded = _is_loaded(item, loaded_instances)
            first_loaded = loaded_instances[0] if loaded_instances else {}
            config = first_loaded.get("config") if isinstance(first_loaded, dict) else {}
            context_length = None
            if isinstance(config, dict):
                context_length = config.get("context_length")
            if context_length is None:
                # Current builds report the resident window at the top level.
                context_length = item.get("loaded_context_length")
            record = normalize_model_record(item)
            record.update(
                {
                    "loaded": loaded,
                    "loaded_instances": loaded_instances,
                    "context_length": context_length,
                    "gpu": any(isinstance(instance, dict) and instance.get("config", {}).get("gpu") for instance in loaded_instances),
                    "source": "lmstudio_native",
                    "endpoint": native_root,
                }
            )
            records.append(record)
        return records

    async def health(self) -> ProviderHealth:
        native_root = self._lmstudio_native_root()
        native_url = f"{native_root}/api/v1/models"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(native_url, headers=self._headers())
            if response.status_code == 200:
                data = response.json()
                models = data.get("models") or []
                loaded_count = 0
                total_loaded_ctx = 0
                loaded_models: list[dict[str, Any]] = []
                for model in models:
                    instances = _loaded_instances(model)
                    if not _is_loaded(model, instances):
                        continue
                    if not instances:
                        instances = [
                            {"config": {"context_length": model.get("loaded_context_length") or 0}}
                        ]
                    loaded_count += 1
                    model_id = model.get("id") or model.get("key")
                    ctx = instances[0].get("config", {}).get("context_length", 0)
                    total_loaded_ctx += ctx
                    loaded_models.append(
                        {
                            "id": model_id,
                            "context_length": ctx,
                            "gpu": any(instance.get("config", {}).get("gpu") for instance in instances),
                            "loaded_instances": instances,
                        }
                    )
                detail = f"online, {loaded_count} models loaded"
                if loaded_count > 0:
                    detail += f" ({total_loaded_ctx // 1024}k total ctx)"
                return ProviderHealth(provider=self.name, ok=True, detail=detail, metadata={"type": "lmstudio", "loaded_models": loaded_models, "raw_model_count": len(models)})
            return await super().health()
        except Exception as exc:
            # A dead native endpoint and a dead compatibility endpoint are both
            # actionable facts; keep both names in the persisted diagnostic.
            native_failure = f"{_safe_endpoint(native_url)}: {type(exc).__name__}"
            fallback = await super().health()
            if fallback.ok:
                return fallback
            return ProviderHealth(
                provider=self.name,
                ok=False,
                detail=f"{native_failure}; {fallback.detail}",
            )

    def _lmstudio_native_root(self) -> str:
        base_url = self.config.base_url.rstrip("/")
        if base_url.endswith("/v1"):
            return base_url[:-3].rstrip("/")
        if base_url.endswith("/api/v1"):
            return base_url[:-7].rstrip("/")
        return base_url


def build_provider(config: ProviderConfig, timeout_seconds: float = 120.0, connect_timeout_seconds: float | None = None) -> OpenAICompatibleProvider:
    """Build provider instance with optional gateway sidecar routing.
    
    Args:
        config: Provider configuration.
        timeout_seconds: Per-attempt request timeout in seconds (fail-fast window).
        connect_timeout_seconds: Optional short connect timeout for fast failure
            of unreachable nodes.
    
    Returns:
        Provider instance (direct or through agentgateway).
    """
    from auto_router.gateway_config import GatewayConfig
    
    # Check if gateway mode is enabled and provider should use it
    gateway_config = GatewayConfig.from_env()
    uses_gateway = (
        gateway_config.enabled 
        and gateway_config.mode == "sidecar"
        and getattr(config, "gateway_managed", False)  # type: ignore[attr-defined]
    )
    
    if config.type == "lmstudio":
        return LMStudioProvider(config, timeout_seconds=timeout_seconds, connect_timeout_seconds=connect_timeout_seconds)
    
    if uses_gateway:
        return AgentGatewayProviderAdapter(config, timeout_seconds=timeout_seconds, connect_timeout_seconds=connect_timeout_seconds)
    
    return OpenAICompatibleProvider(config, timeout_seconds=timeout_seconds, connect_timeout_seconds=connect_timeout_seconds)


class AgentGatewayProviderAdapter(OpenAICompatibleProvider):
    """Provider adapter for agentgateway sidecar.
    
    Extends OpenAICompatibleProvider to add gateway-specific header/body metadata
    and privacy enforcement before routing through the sidecar.
    """
    
    provider_kind = "agentgateway"
    
    async def chat_completions(
        self, 
        request: RouterRequest, 
        provider_model: str,
        gateway_config=None,
        route_plan=None,
    ) -> ProviderResponse:
        """Send chat completion through agentgateway with metadata headers.
        
        Args:
            request: RouterRequest with raw_body payload.
            provider_model: Model identifier (may be auto/* alias).
            gateway_config: GatewayConfig instance from env.
            route_plan: Route plan with privacy/quota info.
        
        Returns:
            ProviderResponse with normalized response data.
        """
        from auto_router.gateway import (
            build_gateway_headers,
            attach_gateway_metadata,
            generate_request_id,
        )
        
        if gateway_config is None:
            from auto_router.gateway_config import GatewayConfig
            gateway_config = GatewayConfig.from_env()
        
        # Generate request ID for tracing
        request_id = generate_request_id()
        
        # Build headers with route metadata
        privacy = str(getattr(route_plan, "privacy", "cloud_allowed") if route_plan else "cloud_allowed")
        profile = str(getattr(route_plan, "profile", "auto/default") if route_plan else "auto/default")
        stage = str(getattr(route_plan, "stage", "refine") if route_plan else "refine")
        priority = str(getattr(route_plan, "priority", "normal") if route_plan else "normal")
        quota_mode = str(getattr(route_plan, "quota_mode", "balanced") if route_plan else "balanced")
        task_id = str(getattr(route_plan, "task_id", None) or getattr(request, "task_id", None) or "") or None
        agent_run_id = str(getattr(route_plan, "agent_run_id", None) or getattr(request, "agent_run_id", None) or "") or None
        node_id = str(getattr(route_plan, "node_id", None) or getattr(request, "node_id", None) or "") or None
        context_revision = getattr(route_plan, "context_revision", None)
        
        headers = build_gateway_headers(
            request_id=request_id,
            profile=profile,
            stage=stage,
            priority=priority,
            privacy=privacy,
            quota_mode=quota_mode,
            provider_plan=self.config.id or "agentgateway-sidecar",
            model_plan=provider_model,
            context_revision=context_revision,
            task_id=task_id,
            agent_run_id=agent_run_id,
            node_id=node_id,
            fallback_allowed=gateway_config.fail_open_to_direct,
        )
        
        # Normalize payload and add gateway metadata if enabled
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        
        if gateway_config.pass_metadata_in_body:
            payload = attach_gateway_metadata(
                payload,
                request_id=request_id,
                profile=profile,
                stage=stage,
                priority=priority,
                privacy=privacy,
                quota_mode=quota_mode,
                task_id=task_id,
                agent_run_id=agent_run_id,
                node_id=node_id,
                fallback_allowed=gateway_config.fail_open_to_direct,
            )
        
        # Send to gateway
        url = f"{gateway_config.openai_base_url}/chat/completions"
        try:
            async with httpx.AsyncClient(timeout=gateway_config.timeout_seconds) as client:
                response = await client.post(url, headers=headers, json=payload)
        except httpx.HTTPError:
            raise ProviderError(
                "agentgateway request failed",
                retryable=True,
            ) from None
        
        if response.status_code >= 400:
            retryable = response.status_code in {408, 429, 500, 502, 503, 504}
            raise ProviderError(
                f"agentgateway returned HTTP {response.status_code}",
                status_code=response.status_code,
                retryable=retryable,
            )
        
        data = response.json()
        usage = data.get("usage") if isinstance(data, dict) else {}
        
        # Store gateway metadata in response for ledger
        data["_gateway_metadata"] = {
            "request_id": request_id,
            "provider": self.config.id or "agentgateway-sidecar",
            "profile": profile,
            "stage": stage,
            "privacy": privacy,
            "quota_mode": quota_mode,
            "latency_ms": int(response.elapsed.total_seconds() * 1000),
        }
        usage = _normalize_usage(data.get("usage") if isinstance(data, dict) else None)
        return ProviderResponse(
            provider=self.config.id or self.name or "agentgateway-sidecar",
            model=provider_model,
            data=data,
            usage=usage,
            status_code=response.status_code,
        )

    async def stream_chat_completions(
        self, 
        request: RouterRequest, 
        provider_model: str,
        gateway_config=None,
        route_plan=None,
    ) -> ProviderStreamResponse:
        """Send streaming chat completion through agentgateway.
        
        Args:
            request: RouterRequest with raw_body payload.
            provider_model: Model identifier (may be auto/* alias).
            gateway_config: GatewayConfig instance from env.
            route_plan: Route plan with privacy/quota info.
        
        Returns:
            ProviderStreamResponse with streaming body.
        """
        from auto_router.gateway import build_gateway_headers, generate_request_id
        
        if gateway_config is None:
            from auto_router.gateway_config import GatewayConfig
            gateway_config = GatewayConfig.from_env()
        
        request_id = generate_request_id()
        privacy = str(getattr(route_plan, "privacy", "cloud_allowed") if route_plan else "cloud_allowed")
        profile = str(getattr(route_plan, "profile", "auto/default") if route_plan else "auto/default")
        stage = str(getattr(route_plan, "stage", "refine") if route_plan else "refine")
        priority = str(getattr(route_plan, "priority", "normal") if route_plan else "normal")
        quota_mode = str(getattr(route_plan, "quota_mode", "balanced") if route_plan else "balanced")
        task_id = str(getattr(route_plan, "task_id", None) or getattr(request, "task_id", None) or "") or None
        agent_run_id = str(getattr(route_plan, "agent_run_id", None) or getattr(request, "agent_run_id", None) or "") or None
        node_id = str(getattr(route_plan, "node_id", None) or getattr(request, "node_id", None) or "") or None
        context_revision = getattr(route_plan, "context_revision", None)
        
        headers = build_gateway_headers(
            request_id=request_id,
            profile=profile,
            stage=stage,
            priority=priority,
            privacy=privacy,
            quota_mode=quota_mode,
            provider_plan=self.config.id or "agentgateway-sidecar",
            model_plan=provider_model,
            context_revision=context_revision,
            task_id=task_id,
            agent_run_id=agent_run_id,
            node_id=node_id,
            fallback_allowed=gateway_config.fail_open_to_direct,
        )
        
        payload = dict(request.raw_body)
        payload["model"] = provider_model
        
        # Send streaming request to gateway
        url = f"{gateway_config.openai_base_url}/chat/completions"
        client = httpx.AsyncClient(timeout=gateway_config.timeout_seconds)
        stream_cm = client.stream("POST", url, headers=headers, json=payload)
        
        try:
            response = await stream_cm.__aenter__()
        except Exception:
            await client.aclose()
            raise ProviderError("agentgateway streaming request failed") from None
        
        if response.status_code >= 400:
            # A streaming error can contain arbitrarily large untrusted content.
            # Close transport without reading/copying the body to traces.
            try:
                await stream_cm.__aexit__(None, None, None)
            finally:
                await client.aclose()
            retryable = response.status_code in {408, 429, 500, 502, 503, 504}
            raise ProviderError(
                f"agentgateway returned HTTP {response.status_code}",
                status_code=response.status_code,
                retryable=retryable,
            )
        
        async def close_unstarted() -> None:
            try:
                await stream_cm.__aexit__(None, None, None)
            finally:
                await client.aclose()

        async def body_stream() -> AsyncIterator[bytes]:
            # A client can close this generator mid-stream on revocation.
            # Explicitly close the nested raw iterator before the HTTP
            # context; nested finally blocks preserve client cleanup when
            # either inner close fails. This does NOT prove remote inference
            # stopped; it only bounds cleanup of this client connection.
            raw_iterator = response.aiter_raw()
            try:
                async for chunk in raw_iterator:
                    yield chunk
            finally:
                try:
                    close_iterator = getattr(raw_iterator, "aclose", None)
                    if callable(close_iterator):
                        await close_iterator()
                finally:
                    try:
                        await stream_cm.__aexit__(None, None, None)
                    finally:
                        await client.aclose()

        headers_dict = {key.lower(): value for key, value in response.headers.items()}
        return ProviderStreamResponse(
            provider=self.config.id or "agentgateway-sidecar",
            model=provider_model,
            status_code=response.status_code,
            headers=headers_dict,
            body=CloseAwareStream(body_stream(), close_unstarted),
        )

    async def responses(
        self,
        request: RouterRequest,
        provider_model: str,
        route_plan: Any | None = None,
    ) -> ProviderResponse:
        """Gateway-routed responses request.

        The agentgateway sidecar only brokers chat-completions today; map
        ``/responses`` onto the chat-completions endpoint so non-chat
        requests fail *closed* with a clear error instead of raising an
        AttributeError 500 (LLD §3.5 W-53).
        """
        return await self.chat_completions(request, provider_model, route_plan=route_plan)

    async def embeddings(
        self,
        request: RouterRequest,
        provider_model: str,
    ) -> ProviderResponse:
        raise ProviderError(
            "agentgateway does not support embeddings routing (AUTO_ROUTER_AGENTGATEWAY_ENABLED)",
            status_code=501,
            retryable=False,
        )

    async def completions(
        self,
        request: RouterRequest,
        provider_model: str,
        route_plan: Any | None = None,
    ) -> ProviderResponse:
        """Gateway-routed legacy completions request.

        Map onto the chat-completions endpoint if the sidecar can proxy it;
        otherwise fail closed. We proxy through chat_completions because the
        gateway's OpenAI-compatible endpoint does not expose /completions.
        """
        return await self.chat_completions(request, provider_model, route_plan=route_plan)

    async def stream_responses(
        self,
        request: RouterRequest,
        provider_model: str,
        route_plan: Any | None = None,
    ) -> ProviderStreamResponse:
        return await self.stream_chat_completions(request, provider_model, route_plan=route_plan)

    async def stream_completions(
        self,
        request: RouterRequest,
        provider_model: str,
        route_plan: Any | None = None,
    ) -> ProviderStreamResponse:
        return await self.stream_chat_completions(request, provider_model, route_plan=route_plan)
