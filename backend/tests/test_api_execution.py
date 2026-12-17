"""Phase 7 end to end: lifecycle, actions, outcomes, memory feedback, and the database
rules behind them (triggers, column privileges) as seen by authenticated users."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.agents.research_agent import ResearchProviders
from app.api.deps import get_llm_provider, get_research_providers
from app.db.database import Database
from app.db.models import ActionStatus, RecommendationStatus
from app.execution import lifecycle
from app.memory.banks import bank_id_for
from tests.conftest import as_headers, build_api_client, create_auth_user
from tests.test_api_intelligence import FakeLLM
from tests.test_api_research import FakeExtract, FakeSearch
from tests.test_rls import as_user

pytestmark = pytest.mark.db
V1 = "/api/v1"
PREFIX = "be-test"
TODAY = datetime.now(UTC).date()


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def make_client(migrated_db, fake_hindsight, llm) -> Iterator[Callable[..., TestClient]]:  # noqa: ANN001
    clients: list[TestClient] = []

    def factory(**settings: Any) -> TestClient:
        settings.setdefault("hindsight_base_url", fake_hindsight.url)
        settings.setdefault("hindsight_api_key", "hk-test")
        settings.setdefault("hindsight_bank_prefix", PREFIX)
        client = build_api_client(migrated_db["app_url"], **settings)
        research = ResearchProviders(FakeSearch(), FakeExtract())
        client.app.dependency_overrides[get_research_providers] = lambda: research
        client.app.dependency_overrides[get_llm_provider] = lambda: llm
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client) -> TestClient:  # noqa: ANN001
    return make_client()


@pytest_asyncio.fixture
async def users(superuser: asyncpg.Connection) -> dict[str, uuid.UUID]:
    names = ("owner", "analyst", "viewer", "outsider")
    return {n: await create_auth_user(superuser) for n in names}


@pytest_asyncio.fixture
async def world(client, users, superuser) -> dict[str, Any]:  # noqa: ANN001
    h = as_headers(users["owner"])
    co = client.post(
        f"{V1}/companies",
        headers=h,
        json={
            "name": "Northwind",
            "industry": "e-commerce",
            "competitors": [{"name": "Rival", "relationship_type": "direct"}],
        },
    ).json()
    for who, role in (("analyst", "analyst"), ("viewer", "viewer")):
        r = client.post(
            f"{V1}/companies/{co['id']}/members",
            headers=h,
            json={"user_id": str(users[who]), "role": role},
        )
        assert r.status_code == 201, r.text
    other = client.post(
        f"{V1}/companies",
        headers=as_headers(users["outsider"]),
        json={"name": "Contoso", "industry": "retail"},
    ).json()

    async def rec(company_id: str, title: str = "Launch a loyalty programme") -> str:
        return str(
            await superuser.fetchval(
                "insert into recommendations (company_id, title, description, expected_impact, "
                "feasibility, evidence_confidence, strategic_fit) "
                "values ($1, $2, 'd', 80, 60, 40, 70) returning id",
                uuid.UUID(company_id),
                title,
            )
        )

    return {"co": co, "other": other, "rec": rec}


def H(users, who):  # noqa: ANN001, ANN201, N802
    return as_headers(users[who])


def move(client, users, rec_id, status, who="analyst", note=None):  # noqa: ANN001, ANN201
    body = {"status": status, **({"note": note} if note else {})}
    return client.patch(f"{V1}/recommendations/{rec_id}", json=body, headers=H(users, who))


def history(client, users, rec_id):  # noqa: ANN001, ANN201
    r = client.get(f"{V1}/recommendations/{rec_id}/history", headers=H(users, "viewer"))
    assert r.status_code == 200, r.text
    return [(e["from_status"], e["to_status"], e["actor_kind"], e["note"]) for e in r.json()]


# --- Recommendation lifecycle --------------------------------------------------------------


async def test_lifecycle_and_history(client, users, world, fake_hindsight) -> None:  # noqa: ANN001
    rec = await world["rec"](world["co"]["id"])
    r = move(client, users, rec, "accepted", note="Fits Q1 goals")
    assert r.status_code == 200 and r.json()["status"] == "accepted"
    assert r.json()["priority_score"] == "65.00"  # status change leaves scores alone

    bad = move(client, users, rec, "completed")
    assert bad.status_code == 409
    assert bad.json()["error"]["details"]["allowed"] == [
        "in_progress",
        "paused",
        "planned",
        "rejected",
    ]
    assert move(client, users, rec, "rejected").status_code == 422  # reason required
    assert move(client, users, rec, "rejected", note="Budget moved to ads").status_code == 200
    assert move(client, users, rec, "proposed", note="Reconsider").status_code == 200
    assert move(client, users, rec, "proposed").status_code == 200  # no-op, no event
    assert history(client, users, rec) == [
        ("proposed", "accepted", "user", "Fits Q1 goals"),
        ("accepted", "rejected", "user", "Budget moved to ads"),
        ("rejected", "proposed", "user", "Reconsider"),
    ]
    events = client.get(f"{V1}/recommendations/{rec}/history", headers=H(users, "viewer")).json()
    assert {e["actor_id"] for e in events} == {str(users["analyst"])}

    # Decisions are remembered, labelled as the team's own record.
    bank = bank_id_for(PREFIX, uuid.UUID(world["co"]["id"]))
    items = [
        i
        for c in fake_hindsight.calls("retain")
        if c["bank_id"] == bank
        for i in c["body"]["items"]
        if "kind:recommendation_decision" in i["tags"]
    ]
    assert len(items) == 3 and "Budget moved to ads" in items[1]["content"]


async def test_lifecycle_roles_and_isolation(client, users, world) -> None:  # noqa: ANN001
    rec = await world["rec"](world["co"]["id"])
    assert move(client, users, rec, "accepted", who="viewer").status_code == 403
    for who in ("outsider",):
        assert move(client, users, rec, "accepted", who=who).status_code == 404
        r = client.get(f"{V1}/recommendations/{rec}/history", headers=H(users, who))
        assert r.status_code == 404
    assert move(client, users, uuid.uuid4(), "accepted").status_code == 404


async def test_memory_outage_does_not_block_decisions(client, users, world, fake_hindsight) -> None:  # noqa: ANN001
    rec = await world["rec"](world["co"]["id"])
    fake_hindsight.fail["retain"] = 503
    assert move(client, users, rec, "accepted").status_code == 200
    assert history(client, users, rec)[-1][:2] == ("proposed", "accepted")


# --- Actions -------------------------------------------------------------------------------


async def test_action_flow_drives_recommendation(client, users, world, fake_hindsight) -> None:  # noqa: ANN001
    rec = await world["rec"](world["co"]["id"])
    url = f"{V1}/recommendations/{rec}/actions"
    assert (
        client.post(url, json={"title": "Design tiers"}, headers=H(users, "analyst")).status_code
        == 409
    )  # still proposed
    move(client, users, rec, "accepted")

    r = client.post(
        url,
        json={"title": "Design tiers", "owner_user_id": str(users["outsider"])},
        headers=H(users, "analyst"),
    )
    assert r.status_code == 422 and "member" in r.json()["error"]["message"]
    r = client.post(
        url,
        json={
            "title": "Design tiers",
            "owner_user_id": str(users["viewer"]),
            "expected_outcome": "Higher repeat purchases",
        },
        headers=H(users, "analyst"),
    )
    assert r.status_code == 201, r.text
    action = r.json()
    assert action["status"] == "planned" and action["supporting_metrics"] == {}
    assert client.post(url, json={"title": "x"}, headers=H(users, "viewer")).status_code == 403

    rec_now = client.get(f"{V1}/recommendations/{rec}", headers=H(users, "viewer")).json()
    assert rec_now["status"] == "planned"

    a_url = f"{V1}/actions/{action['id']}"
    assert (
        client.patch(a_url, json={"status": "completed"}, headers=H(users, "analyst")).status_code
        == 409
    )  # planned → completed
    r = client.patch(a_url, json={"status": "in_progress"}, headers=H(users, "analyst"))
    assert r.status_code == 200 and r.json()["start_date"] == str(TODAY)
    assert (
        client.get(f"{V1}/recommendations/{rec}", headers=H(users, "viewer")).json()["status"]
        == "in_progress"
    )

    # The recommendation cannot complete while work is open.
    r = move(client, users, rec, "completed")
    assert r.status_code == 409 and r.json()["error"]["details"]["open_actions"] == 1

    r = client.patch(
        a_url,
        json={"status": "completed", "actual_outcome": "Tiers live"},
        headers=H(users, "analyst"),
    )
    assert r.status_code == 200 and r.json()["actual_completion_date"] == str(TODAY)
    assert (
        client.patch(a_url, json={"status": "in_progress"}, headers=H(users, "analyst")).status_code
        == 409
    )  # completed is final
    assert move(client, users, rec, "completed").status_code == 200

    assert [h[:3] for h in history(client, users, rec)] == [
        ("proposed", "accepted", "user"),
        ("accepted", "planned", "system"),
        ("planned", "in_progress", "system"),
        ("in_progress", "completed", "user"),
    ]
    bank = bank_id_for(PREFIX, uuid.UUID(world["co"]["id"]))
    acts = [
        i["content"]
        for c in fake_hindsight.calls("retain")
        if c["bank_id"] == bank
        for i in c["body"]["items"]
        if "kind:action_update" in i["tags"]
    ]
    assert len(acts) == 1 and "Tiers live" in acts[0]


async def test_action_rules_dates_and_overdue(client, users, world) -> None:  # noqa: ANN001
    rec = await world["rec"](world["co"]["id"])
    move(client, users, rec, "accepted")
    url = f"{V1}/recommendations/{rec}/actions"
    late = client.post(
        url,
        headers=H(users, "analyst"),
        json={
            "title": "Late",
            "start_date": str(TODAY - timedelta(20)),
            "target_completion_date": str(TODAY - timedelta(2)),
        },
    ).json()
    ontime = client.post(url, headers=H(users, "analyst"), json={"title": "On time"}).json()
    assert late["overdue"] and not ontime["overdue"]

    a_url = f"{V1}/actions/{late['id']}"
    r = client.patch(
        a_url,
        headers=H(users, "analyst"),
        json={"target_completion_date": str(TODAY - timedelta(30))},
    )
    assert r.status_code == 422  # before start_date
    r = client.patch(
        a_url, headers=H(users, "analyst"), json={"actual_completion_date": str(TODAY)}
    )
    assert r.status_code == 422  # only when completed
    assert client.patch(a_url, headers=H(users, "analyst"), json={"title": None}).status_code == 422

    listed = client.get(
        f"{V1}/companies/{world['co']['id']}/actions?overdue=true", headers=H(users, "viewer")
    ).json()
    assert [a["id"] for a in listed["items"]] == [late["id"]]
    summary = client.get(
        f"{V1}/companies/{world['co']['id']}/execution-summary", headers=H(users, "viewer")
    ).json()
    assert [a["id"] for a in summary["overdue_actions"]] == [late["id"]]
    assert summary["actions_by_status"] == {"planned": 2}
    assert summary["recommendations_by_status"] == {"planned": 1}

    # Paused recommendation: work can't start until it is resumed.
    assert move(client, users, rec, "paused").status_code == 200
    r = client.patch(
        f"{V1}/actions/{ontime['id']}", headers=H(users, "analyst"), json={"status": "in_progress"}
    )
    assert r.status_code == 409 and "resume" in r.json()["error"]["message"]
    # Rejecting needs open actions closed first.
    assert move(client, users, rec, "rejected", note="Deprioritised").status_code == 409
    for a in (late, ontime):
        assert (
            client.patch(
                f"{V1}/actions/{a['id']}", headers=H(users, "analyst"), json={"status": "cancelled"}
            ).status_code
            == 200
        )
    assert move(client, users, rec, "rejected", note="Deprioritised").status_code == 200

    # Delete is admin-only; outsiders see nothing.
    assert client.delete(a_url, headers=H(users, "analyst")).status_code == 403
    assert client.get(a_url, headers=H(users, "outsider")).status_code == 404
    assert client.delete(a_url, headers=H(users, "owner")).status_code == 204
    assert client.get(a_url, headers=H(users, "viewer")).status_code == 404


# --- Outcomes ------------------------------------------------------------------------------


async def test_outcomes(client, users, world, fake_hindsight) -> None:  # noqa: ANN001
    cid = world["co"]["id"]
    rec = await world["rec"](cid)
    foreign = await world["rec"](world["other"]["id"], "Foreign")
    move(client, users, rec, "accepted")
    action = client.post(
        f"{V1}/recommendations/{rec}/actions",
        headers=H(users, "analyst"),
        json={"title": "Launch", "start_date": str(TODAY - timedelta(10))},
    ).json()
    url = f"{V1}/companies/{cid}/outcomes"
    body = {
        "action_id": action["id"],
        "metric_name": "Repeat purchase rate",
        "unit": "percent",
        "baseline_value": "20",
        "baseline_period_start": str(TODAY - timedelta(60)),
        "baseline_period_end": str(TODAY - timedelta(31)),
        "observed_value": "25",
        "period_start": str(TODAY - timedelta(30)),
        "period_end": str(TODAY),
        "source": "Shop analytics export",
    }
    assert client.post(url, json=body, headers=H(users, "viewer")).status_code == 403
    for bad, code in (
        ({"recommendation_id": foreign}, 422),
        ({"recommendation_id": await world["rec"](cid, "Other")}, 422),  # action mismatch
        ({"action_id": None, "recommendation_id": foreign}, 422),
        (
            {
                "period_start": str(TODAY - timedelta(40)),
                "period_end": str(TODAY - timedelta(20)),
                "baseline_value": None,
                "baseline_period_start": None,
                "baseline_period_end": None,
            },
            422,
        ),  # ends before the action started
        ({"attribution": "demonstrated_causation"}, 422),
    ):
        payload = {k: v for k, v in {**body, **bad}.items() if v is not None}
        r = client.post(url, json=payload, headers=H(users, "analyst"))
        assert r.status_code == code, (bad, r.text)

    r = client.post(url, json=body, headers=H(users, "analyst"))
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["recommendation_id"] == rec and out["attribution"] == "unknown"
    assert out["recorded_by"] == str(users["analyst"])
    assert out["change"] == {"absolute": "5", "percent": "25.00", "direction": "increase"}
    assert "not evidence" in out["notice"]

    o_url = f"{V1}/outcomes/{out['id']}"
    assert (
        client.patch(
            o_url, json={"attribution": "correlation"}, headers=H(users, "analyst")
        ).status_code
        == 422
    )
    assert (
        client.patch(o_url, json={"observed_value": "99"}, headers=H(users, "analyst")).status_code
        == 422
    )  # immutable
    r = client.patch(
        o_url,
        headers=H(users, "analyst"),
        json={
            "attribution": "correlation",
            "notes": "Rose after launch; seasonal effects not controlled.",
        },
    )
    assert r.status_code == 200 and r.json()["attribution"] == "correlation"

    listed = client.get(f"{url}?recommendation_id={rec}", headers=H(users, "viewer")).json()
    assert [o["id"] for o in listed["items"]] == [out["id"]]
    assert client.get(o_url, headers=H(users, "outsider")).status_code == 404
    assert client.get(url, headers=H(users, "outsider")).status_code == 404

    bank = bank_id_for(PREFIX, uuid.UUID(cid))
    mem = [
        i
        for c in fake_hindsight.calls("retain")
        if c["bank_id"] == bank
        for i in c["body"]["items"]
        if "kind:outcome" in i["tags"]
    ]
    assert len(mem) == 1 and "not shown to be caused" in mem[0]["content"]
    assert "baseline 20 percent" in mem[0]["content"]

    summary = client.get(
        f"{V1}/companies/{cid}/execution-summary", headers=H(users, "viewer")
    ).json()
    assert summary["outcomes_total"] == 1
    assert summary["outcomes_by_attribution"] == {"correlation": 1}

    assert client.delete(o_url, headers=H(users, "analyst")).status_code == 403
    assert client.delete(o_url, headers=H(users, "owner")).status_code == 204


# --- Feedback into the next analysis ---------------------------------------------------------


async def test_next_analysis_sees_decisions_and_outcomes(  # noqa: ANN001
    client, users, world, llm, fake_hindsight
) -> None:
    cid = world["co"]["id"]
    rejected = await world["rec"](cid, "Open a physical store")
    done = await world["rec"](cid, "Launch a loyalty programme")
    move(client, users, rejected, "rejected", note="No capital for retail leases")
    move(client, users, done, "accepted")
    act = client.post(
        f"{V1}/recommendations/{done}/actions",
        headers=H(users, "analyst"),
        json={"title": "Ship tiers"},
    ).json()
    for st in ("in_progress", "completed"):
        client.patch(f"{V1}/actions/{act['id']}", json={"status": st}, headers=H(users, "analyst"))
    move(client, users, done, "completed")
    client.post(
        f"{V1}/companies/{cid}/outcomes",
        headers=H(users, "analyst"),
        json={
            "recommendation_id": done,
            "metric_name": "Repeat rate",
            "observed_value": "31",
            "period_start": str(TODAY - timedelta(7)),
            "period_end": str(TODAY),
            "source": "CRM",
        },
    )

    r = client.post(f"{V1}/companies/{cid}/research", json={}, headers=H(users, "owner"))
    assert r.status_code == 202
    a = client.post(f"{V1}/companies/{cid}/analyses", json={}, headers=H(users, "owner"))
    assert a.status_code == 202, a.text
    analysis = client.get(f"{V1}/analyses/{a.json()['id']}", headers=H(users, "owner")).json()
    assert analysis["status"] == "completed"
    assert analysis["stats"]["previous_recommendations"] == 2

    strategy = [c for c in llm.calls if c["schema"] == "StrategyOutput"][-1]
    prev = {p["title"]: p for p in strategy["doc"]["previous_recommendations"]}
    assert prev["Open a physical store"]["status"] == "rejected"
    assert prev["Open a physical store"]["decision_note"] == "No capital for retail leases"
    loyalty = prev["Launch a loyalty programme"]
    assert loyalty["status"] == "completed"
    assert loyalty["actions"] == [
        {"title": "Ship tiers", "status": "completed", "reported_outcome": None}
    ]
    assert loyalty["measured_outcomes"][0]["attribution"] == "unknown"
    assert "demonstrated_causation" in strategy["instructions"]
    assert "Contoso" not in json.dumps(strategy["doc"])

    bank = bank_id_for(PREFIX, uuid.UUID(cid))
    recall = [c for c in fake_hindsight.calls("recall") if c["bank_id"] == bank][-1]
    assert {"kind:outcome", "kind:recommendation_decision", "kind:action_update"} <= set(
        recall["body"]["tags"]
    )


# --- Database rules for direct (Data API) access ---------------------------------------------


@pytest_asyncio.fixture
async def db(migrated_db) -> Database:  # noqa: ANN001
    database = Database(create_async_engine(migrated_db["app_url"], pool_size=2))
    yield database
    await database.dispose()


async def test_sql_transition_rules_match_backend(db) -> None:  # noqa: ANN001
    async with db.service_session() as s:
        for kind, enum, fn in (
            (
                "recommendation_status",
                RecommendationStatus,
                lifecycle.recommendation_transition_allowed,
            ),
            ("action_status", ActionStatus, lifecycle.action_transition_allowed),
        ):
            name = kind.replace("_status", "")
            for src in enum:
                for dst in enum:
                    sql_ok = (
                        await s.execute(
                            text(
                                f"select private.{name}_transition_allowed("
                                f"cast(:a as public.{kind}), cast(:b as public.{kind}))"
                            ),
                            {"a": src.value, "b": dst.value},
                        )
                    ).scalar()
                    assert sql_ok == fn(src, dst), (kind, src, dst)


async def test_data_api_cannot_bypass_rules(client, users, world, db) -> None:  # noqa: ANN001
    cid = world["co"]["id"]
    rec = await world["rec"](cid)
    analyst = as_user(users["analyst"])

    async def run(sql: str, **params: Any) -> Any:
        async with db.tenant_session(analyst) as s:
            result = await s.execute(text(sql), {"c": cid, "r": rec, **params})
            return result.all() if result.returns_rows else None

    # A direct status change is validated and still lands in the history.
    with pytest.raises(Exception, match="cannot change from proposed to completed"):
        await run("update recommendations set status = 'completed' where id = :r")
    await run("update recommendations set status = 'accepted' where id = :r")
    assert history(client, users, rec) == [("proposed", "accepted", "user", None)]

    denied = [
        "update recommendations set title = 'forged' where id = :r",
        "update recommendations set priority_score = 100 where id = :r",
        "insert into recommendation_events (company_id, recommendation_id, from_status, "
        "to_status, actor_kind) values (:c, :r, 'accepted', 'completed', 'user')",
        "delete from recommendation_events where recommendation_id = :r",
        "insert into outcomes (company_id, metric_name, observed_value, period_start, "
        "period_end, source, recorded_by) values (:c, 'm', 1, current_date, current_date, "
        "'s', :u)",
    ]
    for sql in denied:
        with pytest.raises(Exception, match="permission denied"):
            await run(sql, u=str(users["owner"]))

    action = client.post(
        f"{V1}/recommendations/{rec}/actions", headers=H(users, "analyst"), json={"title": "A"}
    ).json()
    other = await world["rec"](cid, "Other")
    with pytest.raises(Exception, match="permission denied"):
        await run(
            "update business_actions set recommendation_id = :o where id = :a",
            o=other,
            a=action["id"],
        )
    with pytest.raises(Exception, match="cannot change from planned to completed"):
        await run("update business_actions set status = 'completed' where id = :a", a=action["id"])
    with pytest.raises(Exception, match="business_actions_actual_only_when_completed"):
        await run(
            "update business_actions set actual_completion_date = current_date where id = :a",
            a=action["id"],
        )

    [(oid,)] = await run(
        "insert into outcomes (company_id, metric_name, observed_value, period_start, "
        "period_end, source) values (:c, 'm', 1, current_date, current_date, 's') returning id"
    )
    with pytest.raises(Exception, match="permission denied"):
        await run("update outcomes set observed_value = 2 where id = :o", o=oid)
    with pytest.raises(Exception, match="outcomes_attribution_explained"):
        await run("update outcomes set attribution = 'correlation' where id = :o", o=oid)

    # Other tenants see none of it.
    async with db.tenant_session(as_user(users["outsider"])) as s:
        for table in ("recommendation_events", "business_actions", "outcomes"):
            n = (
                await s.execute(
                    text(f"select count(*) from {table} where company_id = :c"),  # noqa: S608  (fixed names)
                    {"c": cid},
                )
            ).scalar()
            assert n == 0, table
