"""OpenAI structured generation via the Responses API.

Checked against the installed ``openai 3.72.0`` source:
  * ``AsyncOpenAI(api_key, timeout, max_retries, http_client)``
  * ``client.responses.parse(model, instructions, input, text_format=<pydantic model>,
    max_output_tokens, store)`` → ``ParsedResponse`` with ``output_parsed``,
    ``status`` / ``incomplete_details``, ``usage``
  * errors: AuthenticationError, PermissionDeniedError, RateLimitError,
    BadRequestError, APITimeoutError, APIConnectionError, APIStatusError,
    LengthFinishReasonError, ContentFilterFinishReasonError
The SDK retries connection errors, 408/409/429 and 5xx itself (``max_retries``).
"""

from __future__ import annotations

from typing import Any

import openai
import structlog
from openai import AsyncOpenAI

from app.integrations.llm.types import LLMError, LLMResult, T

logger = structlog.get_logger(__name__)


class OpenAIProvider:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout_seconds: float,
        max_retries: int = 2,
        http_client: Any = None,  # injected in tests (httpx2.AsyncClient with a mock transport)
    ) -> None:
        self.model = model
        self._client = AsyncOpenAI(
            api_key=api_key,
            timeout=timeout_seconds,
            max_retries=max_retries,
            http_client=http_client,
        )

    async def generate(
        self, schema: type[T], *, instructions: str, input: str, max_output_tokens: int
    ) -> LLMResult[T]:
        try:
            resp = await self._client.responses.parse(
                model=self.model,
                instructions=instructions,
                input=input,
                text_format=schema,
                max_output_tokens=max_output_tokens,
                store=False,  # don't keep company data on the provider side
            )
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            raise self._fail(exc, "The AI provider rejected the backend's credentials.") from None
        except openai.RateLimitError as exc:
            raise self._fail(
                exc, "The AI provider is rate limiting requests.", retryable=True
            ) from None
        except openai.LengthFinishReasonError as exc:
            raise self._fail(exc, "The AI response was cut off (output limit reached).") from None
        except openai.ContentFilterFinishReasonError as exc:
            raise self._fail(
                exc, "The AI provider's content filter stopped the response."
            ) from None
        except openai.BadRequestError as exc:
            raise self._fail(exc, "The AI provider refused the request.") from None
        except (openai.APITimeoutError, openai.APIConnectionError) as exc:
            raise self._fail(exc, "The AI provider is unavailable.", retryable=True) from None
        except openai.APIStatusError as exc:
            raise self._fail(
                exc, "The AI provider returned an error.", retryable=exc.status_code >= 500
            ) from None
        except openai.OpenAIError as exc:
            raise self._fail(exc, "The AI request failed.") from None

        if resp.status == "incomplete":
            reason = getattr(resp.incomplete_details, "reason", None)
            logger.warning("llm_incomplete", reason=reason)
            raise LLMError("The AI response was incomplete.")
        parsed = resp.output_parsed
        if parsed is None:  # refusal or no structured content
            logger.warning("llm_no_parsed_output", status=resp.status)
            raise LLMError("The AI model declined or returned no usable answer.")
        usage = resp.usage
        return LLMResult(
            parsed=parsed,
            model=resp.model or self.model,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
        )

    @staticmethod
    def _fail(exc: Exception, message: str, *, retryable: bool = False) -> LLMError:
        logger.warning(
            "llm_call_failed",
            error_type=type(exc).__name__,
            status=getattr(exc, "status_code", None),
        )
        return LLMError(message, retryable=retryable)

    async def close(self) -> None:
        await self._client.close()
