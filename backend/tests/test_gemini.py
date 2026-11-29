import asyncio

import httpx
import pytest

from app.services.ai import gemini_service as gemini_module
from app.services.ai.gemini_service import GeminiService


class FakeResponse:
    def __init__(self, payload=None, status_code=200, text="", invalid_json=False):
        self._payload = payload
        self.status_code = status_code
        self.text = text
        self._invalid_json = invalid_json
        self.request = httpx.Request(
            "POST",
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
        )

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "error",
                request=self.request,
                response=httpx.Response(
                    self.status_code,
                    request=self.request,
                    text=self.text,
                ),
            )

    def json(self):
        if self._invalid_json:
            raise ValueError("Invalid JSON")

        return self._payload


def install_fake_client(monkeypatch, response=None, error=None):
    """
    Replace only httpx.AsyncClient so the service still catches
    the real httpx exception classes.
    """

    captured = {}

    class FakeAsyncClient:
        def __init__(self, timeout=None, **kwargs):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["payload"] = json

            if error is not None:
                raise error

            return response

        async def get(self, url, headers=None):
            captured["url"] = url
            captured["headers"] = headers

            if error is not None:
                raise error

            return response

    monkeypatch.setattr(
        gemini_module.httpx,
        "AsyncClient",
        FakeAsyncClient,
    )

    return captured


def _make_service(api_key="test-api-key", model="gemini-2.5-flash"):
    service = GeminiService()
    service.api_key = api_key
    service.model = model
    return service


def test_generate_response_success(monkeypatch):
    captured = install_fake_client(
        monkeypatch,
        response=FakeResponse({
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": "  Hello developer.  "}],
                    }
                }
            ]
        }),
    )

    service = _make_service()

    answer = asyncio.run(service.generate_response(
        prompt="Explain main.",
        system_prompt="You are a code assistant.",
    ))

    assert answer == "Hello developer."
    assert captured["url"].endswith("/models/gemini-2.5-flash:generateContent")
    assert captured["headers"]["x-goog-api-key"] == "test-api-key"
    assert captured["payload"]["contents"][0]["parts"][0]["text"] == "Explain main."
    assert (
        captured["payload"]["systemInstruction"]["parts"][0]["text"]
        == "You are a code assistant."
    )


def test_generate_response_omits_missing_system_prompt(monkeypatch):
    captured = install_fake_client(
        monkeypatch,
        response=FakeResponse({
            "candidates": [{"content": {"parts": [{"text": "Answer"}]}}]
        }),
    )

    service = _make_service()

    asyncio.run(service.generate_response(prompt="Explain main."))

    assert "systemInstruction" not in captured["payload"]


def test_generate_response_skips_thought_parts(monkeypatch):
    install_fake_client(
        monkeypatch,
        response=FakeResponse({
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "internal reasoning", "thought": True},
                            {"text": "Final answer."},
                        ]
                    }
                }
            ]
        }),
    )

    service = _make_service()

    answer = asyncio.run(service.generate_response(prompt="Explain main."))

    assert answer == "Final answer."


def test_generate_response_rejects_empty_prompt(monkeypatch):
    captured = install_fake_client(
        monkeypatch,
        response=FakeResponse({
            "candidates": [{"content": {"parts": [{"text": "unused"}]}}]
        }),
    )

    service = _make_service()

    with pytest.raises(RuntimeError, match="prompt cannot be empty"):
        asyncio.run(service.generate_response(prompt="   "))

    assert "payload" not in captured


def test_generate_response_rejects_missing_api_key(monkeypatch):
    captured = install_fake_client(
        monkeypatch,
        response=FakeResponse({
            "candidates": [{"content": {"parts": [{"text": "unused"}]}}]
        }),
    )

    service = _make_service(api_key="")

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY is not configured"):
        asyncio.run(service.generate_response(prompt="Explain main."))

    assert "payload" not in captured


def test_generate_response_handles_empty_answer(monkeypatch):
    install_fake_client(
        monkeypatch,
        response=FakeResponse({
            "candidates": [{"content": {"parts": [{"text": "   "}]}}]
        }),
    )

    service = _make_service()

    with pytest.raises(RuntimeError, match="empty response"):
        asyncio.run(service.generate_response(prompt="Explain main."))


def test_generate_response_handles_connection_error(monkeypatch):
    install_fake_client(
        monkeypatch,
        error=httpx.ConnectError("connection refused"),
    )

    service = _make_service()

    with pytest.raises(RuntimeError, match="Could not connect to the Gemini API"):
        asyncio.run(service.generate_response(prompt="Explain main."))


def test_generate_response_handles_timeout(monkeypatch):
    install_fake_client(
        monkeypatch,
        error=httpx.TimeoutException("timed out"),
    )

    service = _make_service()

    with pytest.raises(RuntimeError, match="timed out"):
        asyncio.run(service.generate_response(prompt="Explain main."))


def test_generate_response_handles_http_error(monkeypatch):
    install_fake_client(
        monkeypatch,
        response=FakeResponse(
            status_code=400,
            text='{"error": {"message": "API key not valid."}}',
        ),
    )

    service = _make_service()

    with pytest.raises(RuntimeError) as error:
        asyncio.run(service.generate_response(prompt="Explain main."))

    assert "Gemini API returned an error" in str(error.value)
    assert "API key not valid." in str(error.value)


def test_generate_response_falls_back_on_503_high_demand(monkeypatch):
    urls = []
    responses = [
        FakeResponse(
            status_code=503,
            text='{"error": {"message": "This model is currently experiencing high demand."}}',
        ),
        FakeResponse({
            "candidates": [{"content": {"parts": [{"text": "Fallback answer."}]}}]
        }),
    ]

    class SequenceFakeAsyncClient:
        def __init__(self, timeout=None, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def post(self, url, headers=None, json=None):
            urls.append(url)
            return responses.pop(0)

    monkeypatch.setattr(
        gemini_module.httpx,
        "AsyncClient",
        SequenceFakeAsyncClient,
    )

    service = _make_service(model="gemini-3.5-flash-lite")

    answer = asyncio.run(service.generate_response(prompt="Explain main."))

    assert answer == "Fallback answer."
    assert urls[0].endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert urls[1].endswith("/models/gemini-flash-lite-latest:generateContent")


def test_generate_response_handles_invalid_json(monkeypatch):
    install_fake_client(
        monkeypatch,
        response=FakeResponse(invalid_json=True),
    )

    service = _make_service()

    with pytest.raises(RuntimeError, match="invalid response"):
        asyncio.run(service.generate_response(prompt="Explain main."))


def test_check_status_reports_configured_model(monkeypatch):
    captured = install_fake_client(
        monkeypatch,
        response=FakeResponse({
            "models": [
                {"name": "models/gemini-2.5-flash"},
                {"name": "models/gemini-2.5-pro"},
            ]
        }),
    )

    service = _make_service(model="gemini-2.5-flash")

    status = asyncio.run(service.check_status())

    assert captured["url"].endswith("/models")
    assert captured["headers"]["x-goog-api-key"] == "test-api-key"
    assert status["available"] is True
    assert status["model_available"] is True
    assert status["model"] == "gemini-2.5-flash"
    assert "gemini-2.5-pro" in status["models"]


def test_check_status_reports_missing_model(monkeypatch):
    install_fake_client(
        monkeypatch,
        response=FakeResponse({
            "models": [{"name": "models/gemini-2.5-pro"}]
        }),
    )

    service = _make_service(model="gemini-2.5-flash")

    status = asyncio.run(service.check_status())

    assert status["available"] is True
    assert status["model_available"] is False


def test_check_status_rejects_missing_api_key(monkeypatch):
    install_fake_client(
        monkeypatch,
        response=FakeResponse({"models": []}),
    )

    service = _make_service(api_key="")

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY is not configured"):
        asyncio.run(service.check_status())


def test_check_status_handles_connection_error(monkeypatch):
    install_fake_client(
        monkeypatch,
        error=httpx.ConnectError("connection refused"),
    )

    service = _make_service()

    with pytest.raises(RuntimeError, match="Could not connect to the Gemini API"):
        asyncio.run(service.check_status())
