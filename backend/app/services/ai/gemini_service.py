import httpx

from app.core.config import settings


GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

# Fallback models used automatically if the primary model returns 429/503.
FALLBACK_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
)

RETRYABLE_STATUS_CODES = {429, 503}

# Keep AI requests bounded without blocking the app forever.
REQUEST_TIMEOUT_SECONDS = 180.0

# Maximum error text included in API responses.
MAX_ERROR_DETAIL_CHARS = 300


def _shorten_error(text: str) -> str:
    """Keep Gemini error details short and free of huge payloads."""

    cleaned = " ".join((text or "").split())

    return cleaned[:MAX_ERROR_DETAIL_CHARS]


def _extract_error_detail(response: httpx.Response) -> str:
    """Extract a concise error message from a Gemini HTTP error response."""

    try:
        payload = response.json()
    except ValueError:
        payload = None

    if isinstance(payload, dict):
        error_obj = payload.get("error")

        if isinstance(error_obj, dict) and error_obj.get("message"):
            return _shorten_error(str(error_obj["message"]))

    return _shorten_error(response.text)


def _extract_response_text(result: dict) -> str:
    """Extract generated text from a Gemini generateContent response."""

    if not isinstance(result, dict):
        return ""

    candidates = result.get("candidates")

    if not isinstance(candidates, list) or not candidates:
        return ""

    first_candidate = candidates[0]

    if not isinstance(first_candidate, dict):
        return ""

    content = first_candidate.get("content")

    if not isinstance(content, dict):
        return ""

    parts = content.get("parts")

    if not isinstance(parts, list):
        return ""

    visible_parts = [
        part["text"]
        for part in parts
        if isinstance(part, dict)
        and isinstance(part.get("text"), str)
        and not part.get("thought")
    ]

    if visible_parts:
        return "".join(visible_parts).strip()

    fallback_parts = [
        part["text"]
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    ]

    return "".join(fallback_parts).strip()


class GeminiService:
    """
    Handles communication with the Google Gemini API.

    The service never exposes credentials or prompt contents in errors.
    """

    def __init__(self):
        self.base_url = GEMINI_API_BASE_URL
        self.api_key = settings.GEMINI_API_KEY.strip()
        self.model = settings.GEMINI_MODEL.strip()

    def _require_api_key(self) -> str:
        api_key = (self.api_key or "").strip()

        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. "
                "Set it in backend/.env to enable AI features."
            )

        return api_key

    def _model_name(self) -> str:
        model = (self.model or "").strip()

        if model.startswith("models/"):
            model = model[len("models/"):]

        if not model:
            raise RuntimeError(
                "GEMINI_MODEL is not configured. "
                "Set it in backend/.env to enable AI features."
            )

        return model

    async def generate_response(
        self,
        prompt: str,
        system_prompt: str | None = None,
    ) -> str:
        """
        Generate a response using the configured Gemini model.

        Raises RuntimeError with a user-safe message when Gemini is
        misconfigured, unreachable, times out, returns an HTTP error,
        or returns an empty response.
        """

        if not prompt or not prompt.strip():
            raise RuntimeError("The AI prompt cannot be empty.")

        api_key = self._require_api_key()
        model_name = self._model_name()

        payload: dict = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": prompt}],
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "topP": 0.9,
            },
        }

        if system_prompt:
            payload["systemInstruction"] = {
                "parts": [{"text": system_prompt}]
            }

        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }

        models_to_try = [model_name]

        for fallback in FALLBACK_MODELS:
            if fallback not in models_to_try:
                models_to_try.append(fallback)

        try:
            async with httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT_SECONDS
            ) as client:
                response = None

                for index, candidate_model in enumerate(models_to_try):
                    response = await client.post(
                        f"{self.base_url}/models/{candidate_model}:generateContent",
                        headers=headers,
                        json=payload,
                    )

                    if (
                        response.status_code in RETRYABLE_STATUS_CODES
                        and index < len(models_to_try) - 1
                    ):
                        continue

                    response.raise_for_status()
                    break

                result = response.json()

                answer = _extract_response_text(result)

                if not answer:
                    raise RuntimeError(
                        "Gemini returned an empty response. "
                        "Try a shorter question or check the model."
                    )

                return answer

        except httpx.TimeoutException:
            raise RuntimeError(
                "Gemini request timed out. Please try again."
            )

        except httpx.ConnectError:
            raise RuntimeError(
                "Could not connect to the Gemini API. "
                "Please check your network connection."
            )

        except httpx.HTTPStatusError as error:
            detail = _extract_error_detail(error.response)

            raise RuntimeError(
                "Gemini API returned an error"
                + (f": {detail}" if detail else ".")
            )

        except httpx.HTTPError:
            raise RuntimeError(
                "Could not communicate with the Gemini API. "
                "Please check your API configuration."
            )

        except ValueError:
            raise RuntimeError(
                "Gemini returned an invalid response."
            )

    async def check_status(self) -> dict:
        """
        Check whether the Gemini API is reachable and the configured model exists.

        Used for integration verification and diagnostics.
        """

        api_key = self._require_api_key()
        model_name = self._model_name()

        headers = {
            "x-goog-api-key": api_key,
        }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(
                    f"{self.base_url}/models",
                    headers=headers,
                )

                response.raise_for_status()

                data = response.json()

        except httpx.TimeoutException:
            raise RuntimeError("Gemini status check timed out.")

        except httpx.ConnectError:
            raise RuntimeError(
                "Could not connect to the Gemini API. "
                "Please check your network connection."
            )

        except httpx.HTTPStatusError as error:
            detail = _extract_error_detail(error.response)

            raise RuntimeError(
                "Could not read Gemini status"
                + (f": {detail}" if detail else ".")
            )

        except httpx.HTTPError as error:
            detail = _shorten_error(str(error))

            raise RuntimeError(
                "Could not read Gemini status"
                + (f": {detail}" if detail else ".")
            )

        except ValueError:
            raise RuntimeError("Gemini returned an invalid status response.")

        models = []

        for model in data.get("models", []):
            if isinstance(model, dict):
                name = str(model.get("name", ""))

                if name.startswith("models/"):
                    name = name[len("models/"):]

                if name:
                    models.append(name)

        return {
            "available": True,
            "model": model_name,
            "model_available": model_name in models,
            "models": models,
        }


gemini_service = GeminiService()
