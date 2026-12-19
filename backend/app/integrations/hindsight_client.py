"""Hindsight memory provider, built on the official ``hindsight-client`` SDK.

Checked against hindsight-client 1.3.2 (installed source):
  * ``Hindsight(base_url, api_key, timeout, user_agent, max_attempts)``
  * ``acreate_bank`` → PUT /v1/default/banks/{id} (create or update; idempotent)
  * ``aretain_batch`` → POST /v1/default/banks/{id}/memories
  * ``arecall`` → POST /v1/default/banks/{id}/memories/recall
  * ``areflect`` → POST /v1/default/banks/{id}/reflect
  * ``banks.delete_bank`` → DELETE /v1/default/banks/{id}
  * ``operations.get_operation_status`` → GET /v1/default/banks/{id}/operations/{op}
  * ``monitoring.health_endpoint_health_get`` → GET /health (public)
  * ``banks.list_banks`` → GET /v1/default/banks (free; used to verify the API key)
Verified against Hindsight Cloud (https://api.hindsight.ai, API 1.3.0): async retain moves
from "pending" to "completed"; 401 = missing/invalid key; 402 = credits exhausted;
403 = key scoped to other banks (per https://docs.hindsight.ai/cloud).
Generated calls raise ``hindsight_client_api.exceptions.ApiException`` (with ``status``);
``acreate_bank`` uses aiohttp directly and raises ``aiohttp.ClientResponseError``.
"""

from __future__ import annotations

from typing import Any

import aiohttp
import structlog
from hindsight_client import Hindsight
from hindsight_client_api.exceptions import ApiException

from app.integrations.memory.types import (
    FactType,
    MemoryHit,
    MemoryItem,
    MemoryProviderError,
    RecallBudget,
    Reflection,
    RetainReceipt,
)

logger = structlog.get_logger(__name__)
USER_AGENT = "businessedge-backend"


def _map_status(status: int | None, action: str) -> MemoryProviderError:
    if status == 401:
        return MemoryProviderError(
            "The memory service rejected the backend's credentials.", status=status
        )
    if status == 402:
        # Hindsight Cloud: the organization's credit balance is exhausted.
        return MemoryProviderError(
            "The memory service account has run out of credits.", status=status
        )
    if status == 403:
        # A bank-scoped key used for another bank, or a key for a different Hindsight API
        # (e.g. an inference-only key), which Hindsight Cloud also answers with 403.
        return MemoryProviderError(
            "The memory service API key does not have access here: it may be limited to "
            "other memory banks, or not be a Hindsight Cloud API key.",
            status=status,
        )
    if status == 404:
        return MemoryProviderError(
            "The company's memory bank was not found.", status=status, bank_missing=True
        )
    if status in (429, 503):
        return MemoryProviderError(
            "The memory service is busy. Try again shortly.", status=status, retryable=True
        )
    if status is not None and 400 <= status < 500:
        return MemoryProviderError(
            f"The memory service refused the {action} request.", status=status
        )
    return MemoryProviderError("The memory service is unavailable.", status=status, retryable=True)


def _translate(exc: BaseException, action: str) -> MemoryProviderError:
    if isinstance(exc, ApiException):
        status = exc.status
    elif isinstance(exc, aiohttp.ClientResponseError):
        status = exc.status
    else:  # connection errors, timeouts
        status = None
    logger.warning(
        "hindsight_call_failed", action=action, status=status, error_type=type(exc).__name__
    )
    return _map_status(status, action)


def _hit(r: Any) -> MemoryHit:
    return MemoryHit(
        id=getattr(r, "id", None),
        text=r.text,
        type=getattr(r, "type", None),
        tags=list(getattr(r, "tags", None) or []),
        metadata=dict(getattr(r, "metadata", None) or {}),
        context=getattr(r, "context", None),
        document_id=getattr(r, "document_id", None),
        occurred_start=getattr(r, "occurred_start", None),
        occurred_end=getattr(r, "occurred_end", None),
        mentioned_at=getattr(r, "mentioned_at", None),
    )


class HindsightMemoryProvider:
    name = "hindsight"

    def __init__(self, base_url: str, api_key: str | None, *, timeout_seconds: float) -> None:
        # max_attempts applies to idempotent reads (recall/reflect) only; the SDK never
        # retries writes, so a retain is never duplicated.
        self._client = Hindsight(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout_seconds,
            user_agent=USER_AGENT,
            max_attempts=2,
        )

    async def ensure_bank(
        self, bank_id: str, *, reflect_mission: str, retain_mission: str, background: str
    ) -> None:
        try:
            await self._client.acreate_bank(
                bank_id,
                reflect_mission=reflect_mission,
                retain_mission=retain_mission,
                background=background,
            )
        except (TimeoutError, ApiException, aiohttp.ClientError) as exc:
            raise _translate(exc, "provision") from None

    async def retain(
        self, bank_id: str, items: list[MemoryItem], *, document_id: str | None = None
    ) -> RetainReceipt:
        payload = [
            {
                "content": i.content,
                "context": i.context,
                "timestamp": i.timestamp,
                "metadata": i.metadata or None,
                "tags": i.tags,
                "document_id": i.document_id,
                **({"update_mode": i.update_mode} if i.update_mode else {}),
            }
            for i in items
        ]
        try:
            # Async retain: the server extracts facts in the background and returns
            # operation IDs, so research runs don't wait on LLM extraction.
            resp = await self._client.aretain_batch(
                bank_id=bank_id, items=payload, document_id=document_id, retain_async=True
            )
        except (TimeoutError, ApiException, aiohttp.ClientError) as exc:
            raise _translate(exc, "retain") from None
        if not resp.success:
            raise MemoryProviderError("The memory service did not accept the memories.")
        ids = list(resp.operation_ids or ([resp.operation_id] if resp.operation_id else []))
        return RetainReceipt(
            items=resp.items_count, processed_async=resp.var_async, operation_ids=ids
        )

    async def recall(
        self,
        bank_id: str,
        query: str,
        *,
        tags: list[str] | None,
        max_tokens: int,
        budget: RecallBudget,
        types: list[FactType] | None,
    ) -> list[MemoryHit]:
        try:
            resp = await self._client.arecall(
                bank_id=bank_id,
                query=query,
                types=list(types) if types else None,
                max_tokens=max_tokens,
                budget=budget,
                tags=tags,
                # "any_strict": OR over the given tags, untagged memories excluded.
                tags_match="any_strict" if tags else "any",
            )
        except (TimeoutError, ApiException, aiohttp.ClientError) as exc:
            raise _translate(exc, "recall") from None
        return [_hit(r) for r in resp.results]

    async def reflect(
        self,
        bank_id: str,
        query: str,
        *,
        context: str,
        budget: RecallBudget,
        tags: list[str] | None,
    ) -> Reflection:
        try:
            resp = await self._client.areflect(
                bank_id=bank_id,
                query=query,
                budget=budget,
                context=context,
                tags=tags,
                tags_match="any_strict" if tags else "any",
                include_facts=True,
            )
        except (TimeoutError, ApiException, aiohttp.ClientError) as exc:
            raise _translate(exc, "reflect") from None
        memories = (resp.based_on.memories or []) if resp.based_on else []
        return Reflection(text=resp.text, based_on=[_hit(m) for m in memories])

    async def delete_bank(self, bank_id: str) -> None:
        try:
            await self._client.banks.delete_bank(bank_id)
        except ApiException as exc:
            if exc.status == 404:
                return  # already gone
            raise _translate(exc, "delete") from None
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise _translate(exc, "delete") from None

    async def operation_status(self, bank_id: str, operation_id: str) -> str:
        try:
            resp = await self._client.operations.get_operation_status(bank_id, operation_id)
        except (TimeoutError, ApiException, aiohttp.ClientError) as exc:
            raise _translate(exc, "status") from None
        return str(resp.status)

    async def health(self) -> bool:
        try:
            resp = await self._client.monitoring.health_endpoint_health_get(_request_timeout=10)
        except (TimeoutError, ApiException, aiohttp.ClientError) as exc:
            raise _translate(exc, "health") from None
        return isinstance(resp, dict) and resp.get("status") == "healthy"

    async def check_access(self) -> None:
        try:
            # Listing banks is free on Hindsight Cloud and needs a valid key.
            await self._client.banks.list_banks(limit=1, _request_timeout=10)
        except (TimeoutError, ApiException, aiohttp.ClientError) as exc:
            raise _translate(exc, "access check") from None

    async def close(self) -> None:
        await self._client.aclose()
