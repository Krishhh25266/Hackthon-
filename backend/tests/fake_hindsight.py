"""A small stand-in for the Hindsight HTTP API, serving the routes the official SDK
calls (hindsight-client 1.3.2), so tests run the real SDK over real HTTP.

It is not a memory engine: recall is plain word overlap. It checks request shapes,
records every call, and can be told to fail or to return planted data.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import threading
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

BANK = "/v1/default/banks/{bank_id}"


@dataclass
class FakeHindsight:
    url: str = ""
    banks: dict[str, dict[str, Any]] = field(default_factory=dict)
    memories: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    requests: list[dict[str, Any]] = field(default_factory=list)
    fail: dict[str, int] = field(default_factory=dict)  # action -> HTTP status, one shot
    planted: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # bank -> hits
    # Status reported for async retain operations ("completed" unless told otherwise).
    operation_status: str = "completed"
    _ids: Any = field(default_factory=lambda: itertools.count(1))

    def reset(self) -> None:
        self.banks.clear()
        self.memories.clear()
        self.requests.clear()
        self.fail.clear()
        self.planted.clear()
        self.operation_status = "completed"

    def calls(self, action: str) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["action"] == action]

    # --- handlers ---------------------------------------------------------------------

    async def _record(self, request: web.Request, action: str) -> dict[str, Any]:
        body = await request.json() if request.can_read_body else None
        entry = {
            "action": action,
            "method": request.method,
            "bank_id": request.match_info.get("bank_id"),
            "auth": request.headers.get("Authorization"),
            "user_agent": request.headers.get("User-Agent"),
            "body": body,
        }
        self.requests.append(entry)
        return entry

    def _failure(self, action: str) -> web.Response | None:
        status = self.fail.pop(action, None)
        if status is None:
            return None
        return web.json_response({"detail": "planted failure SECRET-DETAIL"}, status=status)

    async def put_bank(self, request: web.Request) -> web.Response:
        e = await self._record(request, "provision")
        if r := self._failure("provision"):
            return r
        bank = e["bank_id"]
        self.banks[bank] = e["body"] or {}
        self.memories.setdefault(bank, [])
        return web.json_response(
            {
                "bank_id": bank,
                "name": bank,
                "disposition": {"skepticism": 3, "literalism": 3, "empathy": 1},
                "mission": (e["body"] or {}).get("reflect_mission") or "",
                "background": (e["body"] or {}).get("background"),
            }
        )

    async def delete_bank(self, request: web.Request) -> web.Response:
        e = await self._record(request, "delete")
        if r := self._failure("delete"):
            return r
        if self.banks.pop(e["bank_id"], None) is None:
            return web.json_response({"detail": "not found"}, status=404)
        self.memories.pop(e["bank_id"], None)
        return web.json_response({"success": True, "deleted_count": 1})

    async def retain(self, request: web.Request) -> web.Response:
        e = await self._record(request, "retain")
        if r := self._failure("retain"):
            return r
        bank = e["bank_id"]
        if bank not in self.banks:
            return web.json_response({"detail": "bank not found"}, status=404)
        items = e["body"]["items"]
        # Hindsight Cloud rule (verified live): async batch items are processed in parallel,
        # so each must have a unique document_id, else HTTP 400.
        if e["body"].get("async"):
            ids = [i.get("document_id") or e["body"].get("document_id") for i in items]
            dupes = sorted({d for d in ids if d and ids.count(d) > 1})
            if dupes:
                return web.json_response(
                    {"detail": f"Batch contains duplicate document_ids: {dupes}."}, status=400
                )
        for item in items:
            assert isinstance(item["content"], str)
            self.memories[bank].append({**item, "id": f"mem-{next(self._ids)}"})
        is_async = bool(e["body"].get("async"))
        return web.json_response(
            {
                "success": True,
                "bank_id": bank,
                "items_count": len(items),
                "async": is_async,
                "operation_id": f"op-{next(self._ids)}" if is_async else None,
            }
        )

    def _search(self, bank: str, query: str, tags: list[str] | None, limit: int = 10) -> list:
        words = set(re.findall(r"\w+", query.lower()))
        pool = [*self.memories.get(bank, []), *self.planted.get(bank, [])]
        scored = []
        for m in pool:
            mtags = m.get("tags") or []
            if tags and not set(tags) & set(mtags):
                continue
            overlap = len(words & set(re.findall(r"\w+", m["content"].lower())))
            if overlap:
                scored.append((overlap, m))
        scored.sort(key=lambda x: -x[0])
        return [
            {
                "id": m["id"],
                "text": m["content"],
                "type": m.get("type", "world"),
                "tags": m.get("tags"),
                "metadata": m.get("metadata"),
                "context": m.get("context"),
                "document_id": m.get("document_id"),
                "mentioned_at": "2026-12-17T00:00:00Z",
            }
            for _, m in scored[:limit]
        ]

    async def recall(self, request: web.Request) -> web.Response:
        e = await self._record(request, "recall")
        if r := self._failure("recall"):
            return r
        if e["bank_id"] not in self.banks:
            return web.json_response({"detail": "bank not found"}, status=404)
        b = e["body"]
        return web.json_response({"results": self._search(e["bank_id"], b["query"], b.get("tags"))})

    async def reflect(self, request: web.Request) -> web.Response:
        e = await self._record(request, "reflect")
        if r := self._failure("reflect"):
            return r
        if e["bank_id"] not in self.banks:
            return web.json_response({"detail": "bank not found"}, status=404)
        b = e["body"]
        hits = self._search(e["bank_id"], b["query"], b.get("tags"), limit=3)
        text = (
            f"Based on {len(hits)} stored memories: " + " | ".join(h["text"][:60] for h in hits)
            if hits
            else "The stored memories do not contain this information."
        )
        return web.json_response({"text": text, "based_on": {"memories": hits}})


async def _health(request: web.Request) -> web.Response:
    return web.json_response({"status": "healthy", "database": "connected"})


async def _list_banks(fake: FakeHindsight, request: web.Request) -> web.Response:
    await fake._record(request, "list_banks")
    if r := fake._failure("list_banks"):
        return r
    q = request.query.get("q", "")
    banks = [{"bank_id": b, "name": b} for b in fake.banks if q in b]
    return web.json_response({"banks": banks, "total": len(banks), "limit": 100, "offset": 0})


async def _operation(fake: FakeHindsight, request: web.Request) -> web.Response:
    await fake._record(request, "operation_status")
    if r := fake._failure("operation_status"):
        return r
    return web.json_response(
        {
            "operation_id": request.match_info["operation_id"],
            "status": fake.operation_status,
            "operation_type": "retain",
        }
    )


def start_fake_hindsight() -> tuple[FakeHindsight, callable]:
    """Run the fake in its own thread and event loop (the app under test runs in
    another loop). Returns the fake and a stop function."""
    fake = FakeHindsight()
    app = web.Application()
    app.router.add_put(BANK, fake.put_bank)
    app.router.add_delete(BANK, fake.delete_bank)
    app.router.add_post(BANK + "/memories", fake.retain)
    app.router.add_post(BANK + "/memories/recall", fake.recall)
    app.router.add_post(BANK + "/reflect", fake.reflect)
    app.router.add_get("/health", _health)

    async def list_banks(request: web.Request) -> web.Response:
        return await _list_banks(fake, request)

    async def operation(request: web.Request) -> web.Response:
        return await _operation(fake, request)

    app.router.add_get("/v1/default/banks", list_banks)
    app.router.add_get(BANK + "/operations/{operation_id}", operation)

    loop = asyncio.new_event_loop()
    ready = threading.Event()
    state: dict[str, Any] = {}

    async def _start() -> None:
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
        fake.url = f"http://127.0.0.1:{port}"
        state["runner"] = runner
        ready.set()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(_start())
        loop.run_forever()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    ready.wait(10)

    def stop() -> None:
        asyncio.run_coroutine_threadsafe(state["runner"].cleanup(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)
        loop.close()

    return fake, stop
