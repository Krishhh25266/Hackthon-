"""Memory: naming/labelling rules, and the Hindsight adapter running the real SDK
against the local fake server."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from app.db.models import CompetitorRelationship
from app.integrations.hindsight_client import HindsightMemoryProvider
from app.integrations.memory.types import MemoryItem, MemoryProviderError
from app.memory.banks import bank_id_for, belongs_to_other_company, company_tag, kind_of
from app.memory.records import (
    EvidenceRecord,
    company_profile_items,
    note_item,
    provenance_for,
    research_items,
)

A, B = uuid.uuid4(), uuid.uuid4()


# --- Naming and labels ---------------------------------------------------------------------


def test_bank_ids_are_derived_from_company_and_prefix() -> None:
    assert bank_id_for("be-dev", A) == f"be-dev-company-{A}"
    assert bank_id_for("be-dev", A) != bank_id_for("be-prod", A) != bank_id_for("be-prod", B)


def test_foreign_markers_are_detected() -> None:
    assert not belongs_to_other_company([company_tag(A), "kind:user_note"], {}, A)
    assert not belongs_to_other_company([], {}, A)  # unmarked: judged by its bank
    assert belongs_to_other_company([company_tag(B)], {}, A)
    assert belongs_to_other_company([company_tag(A)], {"company_id": str(B)}, A)


def test_provenance_labels() -> None:
    assert provenance_for("research_evidence", "world") == "unverified_research"
    assert provenance_for("user_note", "world") == "user_provided"
    assert provenance_for("company_profile", None) == "user_provided"
    assert provenance_for("research_evidence", "observation") == "memory_synthesis"
    assert provenance_for(None, "world") == "unknown"


def _company(**kw):  # noqa: ANN003, ANN202
    base = dict(
        id=A,
        name="Northwind",
        industry="e-commerce",
        country=None,
        operating_regions=[],
        website=None,
        description=None,
        business_model=None,
        value_proposition=None,
        target_customers=[],
        products_services=[],
        strategic_goals=[],
    )
    return SimpleNamespace(**{**base, **kw})


def test_profile_contains_only_entered_fields() -> None:
    items = company_profile_items(
        _company(country="India", strategic_goals=["Grow 20%"]),
        [
            SimpleNamespace(
                name="Amazon",
                website="https://amazon.example",
                relationship_type=CompetitorRelationship.MARKET_LEADER,
            )
        ],
    )
    profile, roster = items
    assert "Industry: e-commerce" in profile.content and "Country: India" in profile.content
    assert "Strategic goals: Grow 20%" in profile.content
    assert "Description" not in profile.content and "None" not in profile.content
    assert profile.update_mode == "replace" and profile.document_id == "company-profile"
    assert "Amazon (market leader), website https://amazon.example" in roster.content
    for item in items:
        assert company_tag(A) in item.tags and item.metadata["company_id"] == str(A)
        assert kind_of(item.tags) == "company_profile"
    assert len(company_profile_items(_company(), [])) == 1  # no roster without competitors


def test_research_items_are_labelled_unverified() -> None:
    run = uuid.uuid4()
    ev = EvidenceRecord(
        id=uuid.uuid4(),
        claim="Basic plan costs $39 a month.",
        category="pricing",
        source_url="https://blog.example/p",
        source_title="Pricing blog",
        source_type="web",
        confidence=0.371,
        publication_date=date(2026, 12, 1),
        collected_at=datetime(2026, 12, 17, tzinfo=UTC),
        competitor_id=B,
        subject_name="Shopify",
    )
    *evidence, summary = research_items(
        A, run, [ev], {"evidence_saved": 1, "evidence_by_category": {"pricing": 1}}
    )
    (item,) = evidence
    assert item.content.startswith("Unverified web research excerpt about Shopify (pricing)")
    assert "<https://blog.example/p>" in item.content and "$39" in item.content
    assert item.metadata["verification"] == "unverified"
    assert item.metadata["confidence"] == "0.371"
    assert all(isinstance(v, str) for v in item.metadata.values())  # Hindsight: str values
    assert item.timestamp == datetime(2026, 12, 1, tzinfo=UTC)
    assert f"competitor:{B}" in item.tags and "category:pricing" in item.tags
    assert kind_of(summary.tags) == "research_run_summary"
    assert "saved 1 evidence items (pricing: 1)" in summary.content


def test_note_item() -> None:
    user = uuid.uuid4()
    n = note_item(A, user, "  We are  launching in Pune. ", "launch")
    assert n.content == "We are launching in Pune." and "topic:launch" in n.tags
    assert n.metadata["author_id"] == str(user) and "user-provided" in n.context


# --- Adapter over real HTTP (real SDK, fake server) ----------------------------------------


@pytest.fixture
def provider(fake_hindsight):  # noqa: ANN001, ANN201
    return HindsightMemoryProvider(fake_hindsight.url, "hk-test", timeout_seconds=5)


def _item(text: str, company: uuid.UUID = A, **kw) -> MemoryItem:  # noqa: ANN003
    return MemoryItem(
        content=text,
        tags=[company_tag(company), "kind:user_note"],
        metadata={"company_id": str(company)},
        **kw,
    )


async def test_sdk_round_trip(provider, fake_hindsight) -> None:  # noqa: ANN001
    bank = bank_id_for("t", A)
    await provider.ensure_bank(bank, reflect_mission="R", retain_mission="M", background="B")
    (put,) = fake_hindsight.calls("provision")
    assert put["method"] == "PUT" and put["bank_id"] == bank
    assert put["body"] == {"reflect_mission": "R", "retain_mission": "M", "background": "B"}
    assert put["auth"] == "Bearer hk-test"
    assert put["user_agent"].startswith("businessedge-backend hindsight-client-python/")

    ts = datetime(2026, 12, 1, tzinfo=UTC)
    receipt = await provider.retain(
        bank,
        [
            _item(
                "Pune launch planned for March",
                timestamp=ts,
                context="ctx",
                document_id="d1",
                update_mode="replace",
            )
        ],
        document_id="d1",
    )
    assert receipt.items == 1 and receipt.processed_async and receipt.operation_ids
    body = fake_hindsight.calls("retain")[0]["body"]
    assert body["async"] is True
    (sent,) = body["items"]
    assert sent["content"] == "Pune launch planned for March" and sent["context"] == "ctx"
    assert sent["tags"] == [company_tag(A), "kind:user_note"]
    assert sent["metadata"] == {"company_id": str(A)} and sent["update_mode"] == "replace"
    assert sent["timestamp"].startswith("2026-12-01T00:00:00")

    hits = await provider.recall(
        bank,
        "When is the Pune launch?",
        tags=["kind:user_note"],
        max_tokens=1000,
        budget="low",
        types=["world"],
    )
    req = fake_hindsight.calls("recall")[0]["body"]
    assert req["tags"] == ["kind:user_note"] and req["tags_match"] == "any_strict"
    assert req["types"] == ["world"] and req["budget"] == "low" and req["max_tokens"] == 1000
    assert [h.text for h in hits] == ["Pune launch planned for March"]
    assert hits[0].tags == [company_tag(A), "kind:user_note"]
    assert hits[0].metadata == {"company_id": str(A)}

    untagged = await provider.recall(
        bank, "Pune", tags=None, max_tokens=500, budget="mid", types=None
    )
    assert fake_hindsight.calls("recall")[1]["body"]["tags_match"] == "any" and untagged

    refl = await provider.reflect(bank, "Pune launch?", context="C", budget="low", tags=None)
    rreq = fake_hindsight.calls("reflect")[0]["body"]
    assert rreq["context"] == "C" and rreq["include"]["facts"] == {}
    assert refl.text.startswith("Based on 1 stored memories")
    assert refl.based_on[0].text == "Pune launch planned for March"

    await provider.delete_bank(bank)
    await provider.delete_bank(bank)  # second time: 404, treated as done
    assert bank not in fake_hindsight.banks
    await provider.close()


@pytest.mark.parametrize(
    ("status", "fragment", "retryable", "missing"),
    [
        (401, "credentials", False, False),
        (402, "credits", False, False),
        (403, "does not have access", False, False),
        (404, "not found", False, True),
        (429, "busy", True, False),
        (503, "busy", True, False),
        (500, "unavailable", True, False),
        (422, "refused", False, False),
    ],
)
async def test_errors_are_mapped_and_sanitised(  # noqa: ANN001
    provider, fake_hindsight, status, fragment, retryable, missing
) -> None:
    bank = bank_id_for("t", A)
    await provider.ensure_bank(bank, reflect_mission="R", retain_mission="M", background="B")
    fake_hindsight.fail["retain"] = status
    with pytest.raises(MemoryProviderError) as err:
        await provider.retain(bank, [_item("x")])
    exc = err.value
    assert fragment in exc.message and exc.status == status
    assert exc.retryable is retryable and exc.bank_missing is missing
    assert "SECRET-DETAIL" not in exc.message and exc.status_code == 502
    await provider.close()


async def test_provision_errors_and_unreachable_server(fake_hindsight) -> None:  # noqa: ANN001
    p = HindsightMemoryProvider(fake_hindsight.url, None, timeout_seconds=5)
    fake_hindsight.fail["provision"] = 401
    with pytest.raises(MemoryProviderError, match="credentials"):
        await p.ensure_bank("b", reflect_mission="R", retain_mission="M", background="B")
    assert fake_hindsight.calls("provision")[0]["auth"] is None  # no key configured: none sent
    await p.close()

    down = HindsightMemoryProvider("http://127.0.0.1:9", None, timeout_seconds=5)
    with pytest.raises(MemoryProviderError, match="unavailable") as err:
        await down.recall("b", "q", tags=None, max_tokens=500, budget="low", types=None)
    assert err.value.retryable
    with pytest.raises(MemoryProviderError, match="unavailable"):
        await down.ensure_bank("b", reflect_mission="R", retain_mission="M", background="B")
    await down.close()


async def test_operation_status_health_and_access(provider, fake_hindsight) -> None:  # noqa: ANN001
    assert await provider.health() is True
    await provider.check_access()  # no exception: key accepted
    assert fake_hindsight.calls("list_banks")[-1]["auth"] == "Bearer hk-test"
    fake_hindsight.fail["list_banks"] = 401
    with pytest.raises(MemoryProviderError, match="credentials"):
        await provider.check_access()
    await provider.ensure_bank(
        "be-test-ops", reflect_mission="m", retain_mission="m", background="b"
    )
    fake_hindsight.operation_status = "pending"
    assert await provider.operation_status("be-test-ops", "op-1") == "pending"
    await provider.close()


@pytest.mark.parametrize(
    ("fake_status", "wait", "expected"),
    [
        ("completed", 5, "stored"),
        ("failed", 5, "failed"),
        ("pending", 1.2, "pending"),
        ("completed", 0, "pending"),
    ],
)
async def test_confirm_waits_for_async_retain(  # noqa: ANN001
    provider, fake_hindsight, fake_status, wait, expected
) -> None:
    from app.integrations.memory.types import RetainReceipt
    from app.memory.gateway import CompanyMemory

    memory = CompanyMemory.__new__(CompanyMemory)  # only provider + bank are used here
    memory._provider, memory.bank_id = provider, "be-test-confirm"
    fake_hindsight.operation_status = fake_status
    receipt = RetainReceipt(items=1, processed_async=True, operation_ids=["op-a", "op-b"])
    assert await memory.confirm(receipt, timeout_seconds=wait) == expected
    sync = RetainReceipt(items=1, processed_async=False, operation_ids=[])
    assert await memory.confirm(sync, timeout_seconds=wait) == "stored"
    await provider.close()


def test_user_attribution_tags() -> None:
    from app.memory.records import note_item, research_items

    cid, uid, run = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assert f"user:{uid}" in note_item(cid, uid, "A note", None).tags
    items = research_items(cid, run, [], {}, requested_by=uid)
    assert all(f"user:{uid}" in i.tags for i in items)
    assert items[-1].metadata["requested_by"] == str(uid)
    assert all("user:" not in t for i in research_items(cid, run, [], {}) for t in i.tags)
