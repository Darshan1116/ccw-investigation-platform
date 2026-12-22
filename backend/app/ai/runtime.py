"""Local-only LLM runtime abstraction and Ollama provider (Phase 1).

Strictly offline-first: communicates only with a locally hosted Ollama instance
over loopback addresses (localhost / 127.0.0.1 / ::1) with proxy env bypass.
Never auto-downloads models, never calls cloud APIs, and never exposes
environment variables or credentials in error messages.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from contextlib import contextmanager
import logging
from typing import Iterator, Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.core.config import Settings, get_settings, validate_local_ollama_url
from app.core.errors import AppError

logger = logging.getLogger(__name__)


class AIRuntimeConfigError(AppError, ValueError):
    """Raised when local AI provider configuration violates offline/local policy."""

    def __init__(
        self,
        message: str = "Invalid local AI runtime configuration.",
        code: str = "AI_CONFIG_INVALID",
        status_code: int = 400,
    ) -> None:
        super().__init__(code=code, message=message, status_code=status_code)


class AIRuntimeError(AppError):
    """Base error for local LLM runtime communication failures."""

    def __init__(
        self,
        code: str = "AI_RUNTIME_ERROR",
        message: str = "Local AI runtime request failed.",
        status_code: int = 503,
    ) -> None:
        super().__init__(code=code, message=message, status_code=status_code)


class AIRuntimeUnavailableError(AIRuntimeError):
    """Raised when the local Ollama service cannot be reached."""

    def __init__(
        self,
        message: str = "Local Ollama runtime is unreachable.",
    ) -> None:
        super().__init__(
            code="AI_RUNTIME_UNAVAILABLE",
            message=message,
            status_code=503,
        )


class AIRuntimeTimeoutError(AIRuntimeError):
    """Raised when a local Ollama request exceeds the configured timeout."""

    def __init__(
        self,
        message: str = "Local Ollama runtime request timed out.",
    ) -> None:
        super().__init__(
            code="AI_RUNTIME_TIMEOUT",
            message=message,
            status_code=504,
        )


class AIModelUnavailableError(AIRuntimeError):
    """Raised when the configured local model is not present in Ollama."""

    def __init__(
        self,
        message: str = "Configured local AI model is not available in Ollama.",
    ) -> None:
        super().__init__(
            code="AI_MODEL_UNAVAILABLE",
            message=message,
            status_code=503,
        )


class LLMMessage(BaseModel):
    """Chat message sent to a local LLM provider."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str = Field(..., min_length=1)


class LLMResponse(BaseModel):
    """Normalized response returned by a local LLM provider."""

    provider: str
    model: str
    content: str
    done: bool = True
    total_duration_ns: int | None = None


class AIHealthStatus(BaseModel):
    """Safe, non-sensitive runtime health status for the local AI provider."""

    provider: str
    reachable: bool
    model_available: bool
    configured_model: str
    status: Literal["healthy", "degraded", "unavailable"]
    detail: str


class BaseLLMProvider(ABC):
    """Provider-agnostic interface for local LLM runtimes."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return the normalized provider identifier (e.g., 'ollama')."""

    @property
    @abstractmethod
    def configured_model(self) -> str:
        """Return the configured local model name."""

    @abstractmethod
    def health_check(self) -> AIHealthStatus:
        """Check local runtime reachability and configured model availability."""

    @abstractmethod
    def chat(
        self,
        messages: Sequence[LLMMessage],
        *,
        temperature: float = 0.1,
    ) -> LLMResponse:
        """Generate an assistant reply for the provided message sequence."""

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.1,
    ) -> LLMResponse:
        """Convenience single-turn generation built on top of `chat`."""
        msgs: list[LLMMessage] = []
        if system_prompt:
            msgs.append(LLMMessage(role="system", content=system_prompt))
        msgs.append(LLMMessage(role="user", content=prompt))
        return self.chat(msgs, temperature=temperature)


class OllamaProvider(BaseLLMProvider):
    """Local Ollama HTTP provider using `httpx` with strict loopback enforcement."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        try:
            validated_url = validate_local_ollama_url(base_url)
        except ValueError as exc:
            raise AIRuntimeConfigError(
                message="Local AI runtime must target localhost or a loopback address only.",
                code="AI_REMOTE_URL_REJECTED",
                status_code=400,
            ) from exc

        cleaned_model = model.strip()
        if not cleaned_model:
            raise AIRuntimeConfigError(
                message="Configured local AI model name must not be empty.",
                code="AI_MODEL_NOT_CONFIGURED",
                status_code=400,
            )

        if timeout_seconds <= 0:
            raise AIRuntimeConfigError(
                message="AI runtime timeout must be greater than zero.",
                code="AI_CONFIG_INVALID",
                status_code=400,
            )

        self._base_url = validated_url
        self._model = cleaned_model
        self._timeout_seconds = float(timeout_seconds)
        self._external_client = client

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def configured_model(self) -> str:
        return self._model

    @contextmanager
    def _client_scope(self) -> Iterator[httpx.Client]:
        if self._external_client is not None:
            yield self._external_client
            return

        # `trust_env=False` prevents HTTP_PROXY/HTTPS_PROXY from hijacking local calls.
        with httpx.Client(
            base_url=self._base_url,
            timeout=self._timeout_seconds,
            trust_env=False,
        ) as owned_client:
            yield owned_client

    @staticmethod
    def _model_matches(configured: str, available_names: set[str]) -> bool:
        if configured in available_names:
            return True
        if ":" not in configured and f"{configured}:latest" in available_names:
            return True
        return False

    @staticmethod
    def _extract_model_names(payload: object) -> set[str]:
        names: set[str] = set()
        if not isinstance(payload, dict):
            return names
        models = payload.get("models")
        if not isinstance(models, list):
            return names
        for entry in models:
            if not isinstance(entry, dict):
                continue
            for key in ("name", "model"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    names.add(val.strip())
        return names

    def health_check(self) -> AIHealthStatus:
        """Inspect local Ollama `/api/tags` without downloading models or leaking config."""
        try:
            with self._client_scope() as client:
                response = client.get("/api/tags", timeout=self._timeout_seconds)
        except httpx.TimeoutException:
            logger.warning("Local Ollama health check timed out.")
            return AIHealthStatus(
                provider=self.provider_name,
                reachable=False,
                model_available=False,
                configured_model=self._model,
                status="unavailable",
                detail="Local Ollama runtime health check timed out.",
            )
        except httpx.RequestError:
            logger.warning("Local Ollama runtime is unreachable during health check.")
            return AIHealthStatus(
                provider=self.provider_name,
                reachable=False,
                model_available=False,
                configured_model=self._model,
                status="unavailable",
                detail="Local Ollama runtime is unreachable.",
            )

        if response.status_code != 200:
            logger.warning(
                "Local Ollama health check returned HTTP %s.", response.status_code
            )
            return AIHealthStatus(
                provider=self.provider_name,
                reachable=False,
                model_available=False,
                configured_model=self._model,
                status="unavailable",
                detail="Local Ollama runtime returned an unexpected response.",
            )

        try:
            payload = response.json()
        except ValueError:
            logger.warning("Local Ollama health check returned non-JSON payload.")
            return AIHealthStatus(
                provider=self.provider_name,
                reachable=False,
                model_available=False,
                configured_model=self._model,
                status="unavailable",
                detail="Local Ollama runtime returned an invalid health payload.",
            )

        available_names = self._extract_model_names(payload)
        model_available = self._model_matches(self._model, available_names)

        if model_available:
            return AIHealthStatus(
                provider=self.provider_name,
                reachable=True,
                model_available=True,
                configured_model=self._model,
                status="healthy",
                detail="Local Ollama runtime and configured model are ready.",
            )

        return AIHealthStatus(
            provider=self.provider_name,
            reachable=True,
            model_available=False,
            configured_model=self._model,
            status="degraded",
            detail="Local Ollama runtime is reachable, but the configured model is not available.",
        )

    def chat(
        self,
        messages: Sequence[LLMMessage],
        *,
        temperature: float = 0.1,
    ) -> LLMResponse:
        """Invoke local Ollama `/api/chat` synchronously without auto-pulling models."""
        body = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": False,
            "options": {"temperature": temperature},
        }
        try:
            with self._client_scope() as client:
                response = client.post(
                    "/api/chat",
                    json=body,
                    timeout=self._timeout_seconds,
                )
        except httpx.TimeoutException as exc:
            logger.warning("Local Ollama chat request timed out.")
            raise AIRuntimeTimeoutError() from exc
        except httpx.RequestError as exc:
            logger.warning("Local Ollama runtime is unreachable during chat request.")
            raise AIRuntimeUnavailableError() from exc

        if response.status_code == 404:
            raise AIModelUnavailableError()

        if response.status_code >= 400:
            err_text = ""
            try:
                err_json = response.json()
                if isinstance(err_json, dict) and isinstance(err_json.get("error"), str):
                    err_text = err_json["error"].lower()
            except ValueError:
                err_text = ""
            if "not found" in err_text or "pull" in err_text:
                raise AIModelUnavailableError()
            logger.warning("Local Ollama chat returned HTTP %s.", response.status_code)
            raise AIRuntimeError(
                code="AI_RUNTIME_ERROR",
                message="Local Ollama runtime failed to process the request.",
                status_code=502,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise AIRuntimeError(
                code="AI_INVALID_RESPONSE",
                message="Local Ollama runtime returned an invalid response payload.",
                status_code=502,
            ) from exc

        message_obj = data.get("message") if isinstance(data, dict) else None
        content = message_obj.get("content") if isinstance(message_obj, dict) else None
        if not isinstance(content, str):
            raise AIRuntimeError(
                code="AI_INVALID_RESPONSE",
                message="Local Ollama runtime response omitted assistant content.",
                status_code=502,
            )

        duration = data.get("total_duration")
        return LLMResponse(
            provider=self.provider_name,
            model=str(data.get("model") or self._model),
            content=content,
            done=bool(data.get("done", True)),
            total_duration_ns=int(duration) if isinstance(duration, int) else None,
        )


class MockLLMProvider(BaseLLMProvider):
    """Deterministic offline mock provider for testing and offline demos without Ollama."""

    def __init__(
        self,
        *,
        model: str = "mock-offline-model",
        canned_response: str | None = None,
    ) -> None:
        self._model = model
        self._canned_response = canned_response
        self.calls: list[list[LLMMessage]] = []

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def configured_model(self) -> str:
        return self._model

    def health_check(self) -> AIHealthStatus:
        return AIHealthStatus(
            provider=self.provider_name,
            reachable=True,
            model_available=True,
            configured_model=self._model,
            status="healthy",
            detail="Mock offline AI provider is ready (no external LLM calls).",
        )

    def chat(
        self,
        messages: Sequence[LLMMessage],
        *,
        temperature: float = 0.1,
    ) -> LLMResponse:
        del temperature
        self.calls.append(list(messages))
        if self._canned_response is not None:
            content = self._canned_response
        else:
            last_user = next(
                (m.content for m in reversed(messages) if m.role == "user"),
                "",
            )
            content = (
                "Based strictly on the verified tool results provided in this context, "
                "please review the cited evidence records below. "
                "No conclusions of guilt or legal actions are made. "
                f"(Mock response for prompt length {len(last_user)})"
            )
        return LLMResponse(
            provider=self.provider_name,
            model=self._model,
            content=content,
            done=True,
            total_duration_ns=1_000_000,
        )


def create_llm_provider(
    settings: Settings | None = None,
    *,
    client: httpx.Client | None = None,
) -> BaseLLMProvider:
    """Instantiate the configured local-only LLM provider."""
    cfg = settings or get_settings()
    provider_name = cfg.ai_provider.strip().lower()
    if provider_name == "mock":
        return MockLLMProvider(model=cfg.ollama_model or "mock-offline-model")
    if provider_name != "ollama":
        raise AIRuntimeConfigError(
            message=f"Unsupported AI provider '{provider_name}'. Only local 'ollama' is permitted.",
            code="AI_PROVIDER_UNSUPPORTED",
            status_code=400,
        )

    return OllamaProvider(
        base_url=cfg.ollama_base_url,
        model=cfg.ollama_model,
        timeout_seconds=cfg.ollama_timeout_seconds,
        client=client,
    )


def get_llm_provider() -> BaseLLMProvider:
    """FastAPI dependency returning the configured local LLM provider."""
    try:
        settings = get_settings()
    except ValidationError as exc:
        logger.warning("Local AI configuration validation failed.")
        raise AIRuntimeConfigError(
            message="Local AI runtime configuration is invalid.",
            code="AI_CONFIG_INVALID",
            status_code=400,
        ) from exc
    return create_llm_provider(settings=settings)
