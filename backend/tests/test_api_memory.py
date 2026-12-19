"""Phase 5 end to end: API → CompanyMemory → real Hindsight SDK → fake Hindsight server,
with Postgres for banks and the audit log."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from app.agents.research_agent import ResearchProviders, build_providers
from app.api.deps import get_research_providers
from app.memory.banks import bank_id_for, company_tag
from tests.conftest import as_headers, build_api_client, create_auth_user, make_settings
from tests.test_api_research import FakeExtract, FakeSearch

pytestmark = pytest.mark.db
V1 = "/api/v1"
PREFIX = "be-test"


@pytest.fixture
def make_client(migrated_db, fake_hindsight) -> Iterator[Callable[..., TestClient]]:  # noqa: ANN001
    clients: list[TestClient] = []

    def factory(
        *, memory: bool = True, research: ResearchProviders | None = None, **settings: Any
    ) -> TestClient:
        if memory:
            settings.setdefault("hindsight_base_url", fake_hindsight.url)
            settings.setdefault("hindsight_api_key", "hk-test")
        settings.setdefault("hindsight_bank_prefix", PREFIX)
        client = build_api_client(migrated_db["app_url"], **settings)
        if research is not None:
            client.app.dependency_overrides[get_research_providers] = lambda: research
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


@pytest_asyncio.fixture
async def users(superuser: asyncpg.Connection) -> dict[str, uuid.UUID]:
    names = ("owner", "analyst", "viewer", "rival")
    return {n: await create_auth_user(superuser) for n in names}


def onboard(
    client: TestClient,
    owner: uuid.UUID,
    name: str = "Northwind",
    members: dict[uuid.UUID, str] | None = None,
) -> dict[str, Any]:
    co = client.post(
        f"{V1}/companies",
        headers=as_headers(owner),
        json={
            "name": name,
            "industry": "e-commerce",
            "country": "India",
            "website": "https://northwind.example",
            "competitors": [
                {
                    "name": "Amazon",
                    "website": "https://amazon.example",
                    "relationship_type": "market_leader",
                }
            ],
        },
    ).json()
    for uid, role in (members or {}).items():
        r = client.post(
            f"{V1}/companies/{co['id']}/members",
            headers=as_headers(owner),
            json={"user_id": str(uid), "role": role},
        )
        assert r.status_code == 201, r.text
    return co


def mem(client: TestClient, co: dict, user: uuid.UUID, path: str, **body: Any):  # noqa: ANN201
    return client.post(
        f"{V1}/companies/{co['id']}/memory/{path}", json=body, headers=as_headers(user)
    )


# --- Provisioning -------------------------------------------------------------------------


async def test_onboarding_provisions_bank_and_profile(
    make_client,
    users,
    fake_hindsight,  # noqa: ANN001
    superuser,
) -> None:
    client = make_client()
    co = onboard(client, users["owner"])
    bank = bank_id_for(PREFIX, uuid.UUID(co["id"]))
    stored = await superuser.fetchval(
        "select memory_bank_id from companies where id = $1", uuid.UUID(co["id"])
    )
    assert stored == bank and bank in fake_hindsight.banks
    assert "Northwind" in fake_hindsight.banks[bank]["background"]
    assert "never invent" in fake_hindsight.banks[bank]["reflect_mission"]
    profile = [m["content"] for m in fake_hindsight.memories[bank]]
    assert any(c.startswith("Company profile of Northwind") for c in profile)
    assert any("Amazon (market leader)" in c for c in profile)
    assert all(company_tag(uuid.UUID(co["id"])) in m["tags"] for m in fake_hindsight.memories[bank])

    status = client.get(f"{V1}/companies/{co['id']}/memory", headers=as_headers(users["owner"]))
    body = status.json()
    assert body["configured"] and body["provisioned"]
    assert body["events_last_30_days"] == {
        "provision": {"succeeded": 1},
        "retain": {"succeeded": 1},
    }


def test_provisioning_failure_does_not_block_onboarding(make_client, users, fake_hindsight) -> None:  # noqa: ANN001, E501
    client = make_client()
    fake_hindsight.fail["provision"] = 503
    co = onboard(client, users["owner"])
    assert "id" in co  # company created anyway
    status = client.get(
        f"{V1}/companies/{co['id']}/memory", headers=as_headers(users["owner"])
    ).json()
    assert status["provisioned"] is False
    assert status["events_last_30_days"] == {"provision": {"failed": 1}}
    # First use provisions it.
    r = mem(client, co, users["owner"], "notes", text="We plan to launch in Pune.")
    assert r.status_code == 202 and r.json()["stored"] is True
    assert (
        client.get(f"{V1}/companies/{co['id']}/memory", headers=as_headers(users["owner"])).json()[
            "provisioned"
        ]
        is True
    )


# --- Isolation ----------------------------------------------------------------------------


def test_companies_never_see_each_others_memory(make_client, users, fake_hindsight) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(client, users["owner"], "Northwind")
    b = onboard(client, users["rival"], "Southwind")
    assert (
        mem(
            client, a, users["owner"], "notes", text="Secret plan: cut prices in Pune next quarter."
        ).status_code
        == 202
    )

    seen_by_a = mem(client, a, users["owner"], "recall", query="Pune prices plan").json()
    assert any("Secret plan" in r["text"] for r in seen_by_a["results"])
    note = next(r for r in seen_by_a["results"] if "Secret plan" in r["text"])
    assert note["kind"] == "user_note" and note["provenance"] == "user_provided"

    seen_by_b = mem(client, b, users["rival"], "recall", query="Pune prices plan").json()
    assert not any("Secret plan" in r["text"] for r in seen_by_b["results"])
    refl = mem(client, b, users["rival"], "reflect", query="Pune prices plan?").json()
    assert "Secret plan" not in refl["answer"]

    # Every request went to the bank derived from the authorized company.
    bank_a, bank_b = (bank_id_for(PREFIX, uuid.UUID(c["id"])) for c in (a, b))
    for call in fake_hindsight.requests:
        assert call["bank_id"] in (bank_a, bank_b)
    rival_calls = [
        c
        for c in fake_hindsight.requests
        if c["action"] in ("recall", "reflect") and c["bank_id"] == bank_a
    ]
    assert len(rival_calls) == 1  # only A's own recall

    # The rival cannot reach A's memory at all.
    for path, body in (
        ("recall", {"query": "Pune"}),
        ("reflect", {"query": "Pune"}),
        ("notes", {"text": "injected note"}),
    ):
        assert mem(client, a, users["rival"], path, **body).status_code == 404
    for path in ("", "/events"):
        r = client.get(f"{V1}/companies/{a['id']}/memory{path}", headers=as_headers(users["rival"]))
        assert r.status_code == 404


def test_foreign_memory_is_dropped_or_refused(make_client, users, fake_hindsight) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(client, users["owner"])
    bank_a = bank_id_for(PREFIX, uuid.UUID(a["id"]))
    other = str(uuid.uuid4())
    fake_hindsight.planted[bank_a] = [
        {
            "id": "x1",
            "content": "Leaked Pune pricing from another company",
            "tags": [f"company:{other}"],
            "metadata": {},
        },
        {
            "id": "x2",
            "content": "Leaked Pune roadmap",
            "tags": [],
            "metadata": {"company_id": other},
        },
        {
            "id": "x3",
            "content": "Pune observation made by the server",
            "type": "observation",
            "tags": [],
            "metadata": {},
        },
    ]
    res = mem(client, a, users["owner"], "recall", query="Pune").json()["results"]
    assert [r["id"] for r in res] == ["x3"]  # unmarked memories in our bank are kept
    assert res[0]["provenance"] == "memory_synthesis"

    r = mem(client, a, users["owner"], "reflect", query="Pune pricing")
    assert r.status_code == 500 and r.json()["error"]["code"] == "memory_isolation_error"
    assert "Leaked" not in r.text


async def test_mismatched_bank_is_refused(make_client, users, fake_hindsight, superuser) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(client, users["owner"])
    await superuser.execute(
        "update companies set memory_bank_id = 'be-test-company-' || $1 where id = $2",
        str(uuid.uuid4()),
        uuid.UUID(a["id"]),
    )
    fake_hindsight.requests.clear()
    r = mem(client, a, users["owner"], "recall", query="anything")
    assert r.status_code == 500 and r.json()["error"]["code"] == "memory_isolation_error"
    assert fake_hindsight.requests == []  # nothing was sent anywhere
    # A different environment prefix is also refused rather than silently re-banked.
    other_env = make_client(hindsight_bank_prefix="be-other")
    await superuser.execute(
        "update companies set memory_bank_id = $1 where id = $2",
        bank_id_for(PREFIX, uuid.UUID(a["id"])),
        uuid.UUID(a["id"]),
    )
    assert mem(other_env, a, users["owner"], "recall", query="xy").status_code == 500


def test_missing_bank_on_server_is_recreated(make_client, users, fake_hindsight) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(client, users["owner"])
    fake_hindsight.banks.clear()  # e.g. the memory server was reset
    r = mem(client, a, users["owner"], "notes", text="After the reset we still remember.")
    assert r.status_code == 202
    assert bank_id_for(PREFIX, uuid.UUID(a["id"])) in fake_hindsight.banks


# --- Research → memory --------------------------------------------------------------------


async def test_research_run_is_retained(make_client, users, fake_hindsight, superuser) -> None:  # noqa: ANN001
    client = make_client(research=ResearchProviders(FakeSearch(), FakeExtract()))
    a = onboard(client, users["owner"])
    bank = bank_id_for(PREFIX, uuid.UUID(a["id"]))
    fake_hindsight.memories[bank].clear()
    run = client.post(
        f"{V1}/companies/{a['id']}/research",
        headers=as_headers(users["owner"]),
        json={"categories": ["pricing"], "include_website_extraction": False},
    ).json()
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["status"] == "completed"
    assert done["stats"]["memory"] == {
        "status": "retained",
        "storage": "stored",  # confirmed via operation status
        "evidence_items": 4,
        "items": 5,
        "processed_async": True,
    }
    assert done["stats"]["memory_prior"] == {"status": "empty", "items": []}  # first run
    assert all(
        f"user:{users['owner']}" in m["tags"]
        for m in fake_hindsight.memories[bank]
        if "kind:research_evidence" in m["tags"]
    )
    stored = fake_hindsight.memories[bank]
    evidence = [m for m in stored if "kind:research_evidence" in m["tags"]]
    assert len(evidence) == 4
    for m in evidence:
        assert m["content"].startswith("Unverified web research excerpt about ")
        assert m["metadata"]["verification"] == "unverified"
        assert m["metadata"]["research_run_id"] == run["id"]
        assert (
            m["document_id"] == f"research-run-{run['id']}-evidence-{m['metadata']['evidence_id']}"
        )
    assert any("kind:research_run_summary" in m["tags"] for m in stored)
    assert any("kind:company_profile" in m["tags"] for m in stored)  # refreshed per run

    hits = mem(
        client,
        a,
        users["owner"],
        "recall",
        query="Amazon pricing plans",
        kinds=["research_evidence"],
    ).json()["results"]
    assert hits and all(h["provenance"] == "unverified_research" for h in hits)
    assert all(h["source_url"] and h["evidence_id"] for h in hits)
    assert fake_hindsight.calls("recall")[-1]["body"]["tags"] == ["kind:research_evidence"]

    events = await superuser.fetch(
        "select operation, status, entity_type, entity_id, metadata from memory_events "
        "where company_id = $1 and entity_type = 'research_run'",
        uuid.UUID(a["id"]),
    )
    assert [(e["operation"], e["status"]) for e in events] == [("retain", "succeeded")]
    assert str(events[0]["entity_id"]) == run["id"]


def test_memory_outage_does_not_fail_research(make_client, users, fake_hindsight) -> None:  # noqa: ANN001
    client = make_client(research=ResearchProviders(FakeSearch(), None))
    a = onboard(client, users["owner"])
    fake_hindsight.fail["retain"] = 503
    run = client.post(
        f"{V1}/companies/{a['id']}/research",
        headers=as_headers(users["owner"]),
        json={"categories": ["news"], "include_website_extraction": False},
    ).json()
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["status"] == "completed" and done["stats"]["evidence_saved"] > 0
    assert done["stats"]["memory"] == {
        "status": "failed",
        "message": "The memory service is busy. Try again shortly.",
    }
    events = client.get(
        f"{V1}/companies/{a['id']}/memory/events?operation=retain",
        headers=as_headers(users["owner"]),
    ).json()["items"]
    assert events[0]["status"] == "failed" and events[0]["metadata"]["status"] == 503


def test_mock_research_never_enters_memory(make_client, users, fake_hindsight) -> None:  # noqa: ANN001
    mock = build_providers(make_settings(research_provider_mode="mock"))
    client = make_client(research=mock)
    a = onboard(client, users["owner"])
    bank = bank_id_for(PREFIX, uuid.UUID(a["id"]))
    before = len(fake_hindsight.memories[bank])
    run = client.post(
        f"{V1}/companies/{a['id']}/research",
        headers=as_headers(users["owner"]),
        json={"categories": ["news"]},
    ).json()
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["stats"]["memory"] == {"status": "skipped", "reason": "mock_data"}
    assert len(fake_hindsight.memories[bank]) == before
    assert not any("MOCK" in m["content"] for m in fake_hindsight.memories[bank])


def test_research_without_memory_configured(make_client, users) -> None:  # noqa: ANN001
    client = make_client(memory=False, research=ResearchProviders(FakeSearch(), None))
    a = onboard(client, users["owner"])
    run = client.post(
        f"{V1}/companies/{a['id']}/research",
        headers=as_headers(users["owner"]),
        json={"categories": ["news"], "include_website_extraction": False},
    ).json()
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["stats"]["memory"] == {"status": "skipped", "reason": "memory_not_configured"}
    r = mem(client, a, users["owner"], "recall", query="anything")
    assert r.status_code == 503 and r.json()["error"]["details"] == {"integration": "hindsight"}
    st = client.get(f"{V1}/companies/{a['id']}/memory", headers=as_headers(users["owner"])).json()
    assert st["configured"] is False and st["provisioned"] is False


async def test_second_research_run_reads_the_first(make_client, users, fake_hindsight) -> None:  # noqa: ANN001
    client = make_client(research=ResearchProviders(FakeSearch(), FakeExtract()))
    a = onboard(client, users["owner"])
    body = {"categories": ["pricing"], "include_website_extraction": False}
    h = as_headers(users["owner"])
    first = client.post(f"{V1}/companies/{a['id']}/research", headers=h, json=body).json()
    second = client.post(f"{V1}/companies/{a['id']}/research", headers=h, json=body).json()
    done = client.get(f"{V1}/research/{second['id']}", headers=h).json()
    prior = done["stats"]["memory_prior"]
    assert prior["status"] == "used" and prior["items"]
    assert {i["provenance"] for i in prior["items"]} <= {"unverified_research", "system_record"}
    assert any(
        first["id"] in str(m.get("metadata"))
        for m in fake_hindsight.memories[bank_id_for(PREFIX, uuid.UUID(a["id"]))]
        if "kind:research_run_summary" in m["tags"]
    )
    # Prior memory is context only: the second run's evidence comes from its own sources.
    ev = client.get(
        f"{V1}/companies/{a['id']}/evidence?research_run_id={second['id']}", headers=h
    ).json()["items"]
    assert ev and all(e["research_run_id"] == second["id"] for e in ev)


async def test_memory_status_pending_and_rival_isolation(  # noqa: ANN001
    make_client, users, fake_hindsight
) -> None:
    client = make_client(
        research=ResearchProviders(FakeSearch(), FakeExtract()), memory_confirm_seconds=1
    )
    a = onboard(client, users["owner"])
    fake_hindsight.operation_status = "pending"  # memory service still processing
    body = {"categories": ["pricing"], "include_website_extraction": False}
    run = client.post(
        f"{V1}/companies/{a['id']}/research", headers=as_headers(users["owner"]), json=body
    ).json()
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["status"] == "completed" and done["stats"]["memory"]["storage"] == "pending"
    # A user of another company cannot read this company's memory or research.
    rival = onboard(client, users["rival"], name="Contoso")
    for path in ("memory", "research"):
        r = client.get(f"{V1}/companies/{a['id']}/{path}", headers=as_headers(users["rival"]))
        assert r.status_code == 404
    r = mem(client, a, users["rival"], "recall", query="Amazon pricing")
    assert r.status_code == 404
    own = mem(client, rival, users["rival"], "recall", query="Amazon pricing").json()["results"]
    assert not any(a["id"] in str(h) for h in own)


# --- Reflect, roles, audit, deletion ------------------------------------------------------


def test_reflect_is_labelled_interpretation(make_client, users) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(client, users["owner"])
    mem(
        client,
        a,
        users["owner"],
        "notes",
        text="Our Pune warehouse opens in March.",
        topic="operations",
    )
    r = mem(client, a, users["owner"], "reflect", query="When does the Pune warehouse open?")
    body = r.json()
    assert r.status_code == 200 and body["answer_type"] == "interpretation"
    assert "not verified fact" in body["notice"]
    assert body["based_on"][0]["provenance"] == "user_provided"
    empty = mem(client, a, users["owner"], "reflect", query="zzz qqq").json()
    assert "do not contain" in empty["answer"] and empty["based_on"] == []


def test_roles(make_client, users) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(
        client, users["owner"], members={users["viewer"]: "viewer", users["analyst"]: "analyst"}
    )
    assert mem(client, a, users["viewer"], "recall", query="Northwind").status_code == 200
    assert mem(client, a, users["viewer"], "reflect", query="Northwind?").status_code == 403
    assert mem(client, a, users["viewer"], "notes", text="viewer note").status_code == 403
    assert mem(client, a, users["analyst"], "reflect", query="Northwind?").status_code == 200
    assert mem(client, a, users["analyst"], "notes", text="analyst note").status_code == 202


def test_validation(make_client, users) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(client, users["owner"])
    for path, body in (
        ("recall", {"query": "x"}),
        ("recall", {"query": "ok", "kinds": ["secrets"]}),
        ("recall", {"query": "ok", "max_tokens": 99999}),
        ("recall", {"query": "ok", "bank_id": "someone-else"}),  # cannot pick a bank
        ("reflect", {"query": "ok", "budget": "extreme"}),
        ("notes", {"text": "ok note", "topic": "Bad Topic"}),
        ("notes", {"text": "x" * 4001}),
    ):
        assert mem(client, a, users["owner"], path, **body).status_code == 422, (path, body)


def test_audit_log_has_no_content(make_client, users) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(client, users["owner"])
    mem(client, a, users["owner"], "recall", query="confidential acquisition target")
    page = client.get(
        f"{V1}/companies/{a['id']}/memory/events", headers=as_headers(users["owner"])
    ).json()
    ops = [e["operation"] for e in page["items"]]
    assert ops[0] == "recall" and "provision" in ops and page["total"] == 3
    assert "confidential" not in str(page)
    assert page["items"][0]["metadata"] == {"results": 0, "query_chars": 31}
    assert page["items"][0]["latency_ms"] is not None


def test_company_deletion_deletes_bank(make_client, users, fake_hindsight) -> None:  # noqa: ANN001
    client = make_client()
    a = onboard(client, users["owner"])
    bank = bank_id_for(PREFIX, uuid.UUID(a["id"]))
    assert bank in fake_hindsight.banks
    r = client.delete(f"{V1}/companies/{a['id']}", headers=as_headers(users["owner"]))
    assert r.status_code == 204
    assert bank not in fake_hindsight.banks
    assert fake_hindsight.calls("delete")[0]["bank_id"] == bank
