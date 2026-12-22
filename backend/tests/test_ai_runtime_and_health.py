"""Phase 1 unit and API tests for local Ollama runtime and GET /api/ai/health."""

import importlib.util
from pathlib import Path
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ai.router import router as ai_router
from app.ai.runtime import (
    AIModelUnavailableError,
    AIRuntimeConfigError,
    AIRuntimeTimeoutError,
    AIRuntimeUnavailableError,
    BaseLLMProvider,
    OllamaProvider,
    create_llm_provider,
    get_llm_provider,
)
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers


def _make_mock_client(handler) -> httpx.Client:
    return httpx.Client(
        base_url="http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )


def _make_ai_test_client(provider: BaseLLMProvider | None = None) -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(ai_router)
    if provider is not None:
        app.dependency_overrides[get_llm_provider] = lambda: provider
    return TestClient(app)


# ==============================================================================
# Configuration & Local-Only Policy Validation Tests
# ==============================================================================


@pytest.mark.parametrize(
    "valid_url",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434/",
        "http://[::1]:11434",
        "https://localhost:11434",
    ],
)
def test_settings_accepts_local_loopback_ollama_urls(valid_url: str) -> None:
    cfg = Settings(
        ai_provider="OLLAMA",
        ollama_base_url=valid_url,
        ollama_model="llama3.1:8b",
        ollama_timeout_seconds=15,
    )
    assert cfg.ai_provider == "ollama"
    assert cfg.ollama_base_url == valid_url.rstrip("/")
    assert cfg.ollama_model == "llama3.1:8b"
    assert cfg.ollama_timeout_seconds == 15.0


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://api.openai.com/v1",
        "http://192.168.1.50:11434",
        "http://10.0.0.5:11434",
        "http://0.0.0.0:11434",
        "http://ollama.internal:11434",
        "ftp://localhost:11434",
        "http://user:secret@localhost:11434",
        "",
    ],
)
def test_remote_or_invalid_ollama_url_is_rejected(bad_url: str) -> None:
    with pytest.raises(ValueError):
        Settings(ollama_base_url=bad_url)

    with pytest.raises((AIRuntimeConfigError, ValueError)):
        OllamaProvider(base_url=bad_url, model="llama3.1:8b")


def test_unsupported_cloud_provider_is_rejected() -> None:
    cfg = Settings(ai_provider="openai", ollama_base_url="http://127.0.0.1:11434")
    with pytest.raises(AIRuntimeConfigError) as exc_info:
        create_llm_provider(cfg)
    assert exc_info.value.code == "AI_PROVIDER_UNSUPPORTED"
    assert "OLLAMA_" not in exc_info.value.message
    assert "127.0.0.1" not in exc_info.value.message


# ==============================================================================
# OllamaProvider Health & Runtime Tests (Mocked HTTP, No Running Ollama Needed)
# ==============================================================================


def test_ollama_health_check_success_and_implicit_latest_tag() -> None:
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        assert request.method == "GET"
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "llama3.1:latest", "model": "llama3.1:latest"},
                    {"name": "mistral:7b", "model": "mistral:7b"},
                ]
            },
        )

    client = _make_mock_client(handler)
    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1",
        timeout_seconds=10.0,
        client=client,
    )
    status = provider.health_check()

    assert seen_paths == ["/api/tags"]
    assert status.provider == "ollama"
    assert status.reachable is True
    assert status.model_available is True
    assert status.configured_model == "llama3.1"
    assert status.status == "healthy"


def test_ollama_health_check_model_unavailable_does_not_pull() -> None:
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(
            200,
            json={"models": [{"name": "mistral:7b", "model": "mistral:7b"}]},
        )

    client = _make_mock_client(handler)
    provider = OllamaProvider(
        base_url="http://localhost:11434",
        model="qwen2.5:7b",
        client=client,
    )
    status = provider.health_check()

    assert seen_paths == ["/api/tags"]  # Never calls /api/pull
    assert status.provider == "ollama"
    assert status.reachable is True
    assert status.model_available is False
    assert status.configured_model == "qwen2.5:7b"
    assert status.status == "degraded"


def test_ollama_health_check_unavailable_connection_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused to 127.0.0.1:11434", request=request)

    client = _make_mock_client(handler)
    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=client,
    )
    status = provider.health_check()

    assert status.provider == "ollama"
    assert status.reachable is False
    assert status.model_available is False
    assert status.configured_model == "llama3.1:8b"
    assert status.status == "unavailable"
    assert "127.0.0.1" not in status.detail
    assert "OLLAMA_" not in status.detail


def test_ollama_health_check_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out", request=request)

    client = _make_mock_client(handler)
    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        timeout_seconds=1.5,
        client=client,
    )
    status = provider.health_check()

    assert status.provider == "ollama"
    assert status.reachable is False
    assert status.model_available is False
    assert status.status == "unavailable"
    assert "timed out" in status.detail.lower()


def test_ollama_chat_error_handling_for_timeout_unavailable_and_missing_model() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out", request=request)

    p_timeout = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=_make_mock_client(timeout_handler),
    )
    with pytest.raises(AIRuntimeTimeoutError):
        p_timeout.generate("Hello")

    def conn_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Refused", request=request)

    p_down = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=_make_mock_client(conn_handler),
    )
    with pytest.raises(AIRuntimeUnavailableError):
        p_down.generate("Hello")

    def missing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model 'custom:latest' not found"})

    p_missing = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="custom:latest",
        client=_make_mock_client(missing_handler),
    )
    with pytest.raises(AIModelUnavailableError):
        p_missing.generate("Hello")

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        return httpx.Response(
            200,
            json={
                "model": "llama3.1:8b",
                "message": {"role": "assistant", "content": "Ready."},
                "done": True,
                "total_duration": 123456,
            },
        )

    p_ok = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=_make_mock_client(ok_handler),
    )
    resp = p_ok.generate("Ping")
    assert resp.provider == "ollama"
    assert resp.model == "llama3.1:8b"
    assert resp.content == "Ready."


# ==============================================================================
# GET /api/ai/health Endpoint & Envelope Tests
# ==============================================================================


def test_api_ai_health_success_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "llama3.1:8b"}]})

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=_make_mock_client(handler),
    )
    client = _make_ai_test_client(provider)

    resp = client.get("/api/ai/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["error"] is None
    assert body["data"]["provider"] == "ollama"
    assert body["data"]["reachable"] is True
    assert body["data"]["model_available"] is True
    assert body["data"]["configured_model"] == "llama3.1:8b"
    assert body["data"]["status"] == "healthy"


def test_api_ai_health_ollama_unavailable_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Refused", request=request)

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=_make_mock_client(handler),
    )
    client = _make_ai_test_client(provider)

    resp = client.get("/api/ai/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["error"] is None
    assert body["data"]["provider"] == "ollama"
    assert body["data"]["reachable"] is False
    assert body["data"]["model_available"] is False
    assert body["data"]["configured_model"] == "llama3.1:8b"
    assert body["data"]["status"] == "unavailable"


def test_api_ai_health_model_unavailable_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "other-model:latest"}]})

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=_make_mock_client(handler),
    )
    client = _make_ai_test_client(provider)

    resp = client.get("/api/ai/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["error"] is None
    assert body["data"]["reachable"] is True
    assert body["data"]["model_available"] is False
    assert body["data"]["status"] == "degraded"


def test_api_ai_health_timeout_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timeout", request=request)

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=_make_mock_client(handler),
    )
    client = _make_ai_test_client(provider)

    resp = client.get("/api/ai/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["error"] is None
    assert body["data"]["reachable"] is False
    assert body["data"]["model_available"] is False
    assert body["data"]["status"] == "unavailable"


def test_api_ai_health_rejects_remote_env_config_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://api.openai.com/v1")
    get_settings.cache_clear()
    try:
        client = _make_ai_test_client()
        resp = client.get("/api/ai/health")
        assert resp.status_code == 400
        body = resp.json()
        assert body["status"] == "error"
        assert body["data"] == {}
        assert body["error"]["code"] == "AI_CONFIG_INVALID"
        assert "openai.com" not in resp.text
        assert "OLLAMA_BASE_URL" not in resp.text
    finally:
        get_settings.cache_clear()


@pytest.mark.skipif(
    importlib.util.find_spec("argon2") is None,
    reason="argon2-cffi not installed in current Python environment",
)
def test_main_app_includes_ai_health_route() -> None:
    from app.main import create_app

    app = create_app()
    paths = set(app.openapi()["paths"].keys())
    assert "/api/ai/health" in paths
