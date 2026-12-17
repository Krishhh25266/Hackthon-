"""Provider-neutral structured-generation interface."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypeVar

from pydantic import BaseModel

from app.core.exceptions import ExternalServiceError

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class LLMResult[T: BaseModel]:
    parsed: T
    model: str
    input_tokens: int | None
    output_tokens: int | None


class LLMError(ExternalServiceError):
    """A generation failed. ``message`` is safe to show users."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message, details={"integration": "openai"})
        self.retryable = retryable


class LLMProvider(Protocol):
    model: str

    async def generate(
        self, schema: type[T], *, instructions: str, input: str, max_output_tokens: int
    ) -> LLMResult[T]: ...

    async def close(self) -> None: ...
