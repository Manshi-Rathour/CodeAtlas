import asyncio
import os

import pytest

from app.services.ai.gemini_service import gemini_service


pytestmark = pytest.mark.skipif(
    os.getenv("CODEATLAS_RUN_GEMINI_TESTS") != "1",
    reason=(
        "Set CODEATLAS_RUN_GEMINI_TESTS=1 to run the real "
        "Gemini API integration test."
    ),
)


def test_real_gemini_connection_model_and_generation():
    """
    Real integration test against the Google Gemini API.

    It is skipped by default so the normal test suite never
    requires network access or a live API key.
    """

    status = asyncio.run(gemini_service.check_status())

    assert status["available"] is True
    assert status["models"], "Gemini API reported no available models."
    assert status["model_available"] is True

    answer = asyncio.run(gemini_service.generate_response(
        prompt="Reply with exactly the single word: ready",
        system_prompt=(
            "You are a connectivity test. Reply with one word only."
        ),
    ))

    assert answer.strip()
