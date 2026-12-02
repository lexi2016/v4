"""Shanghai civil dates at HTTP boundaries when the host is still on yesterday."""
from datetime import datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from v4_core.api.routes_research import build_research_router
from v4_core.api.routes_review import build_review_router
from v4_core.api.routes_stage import build_stage_router
from v4_core.contracts import workflows
from v4_core.storage.db import V4Store


@pytest.mark.parametrize(
    ("wall_clock", "expected"),
    [("2026-12-01T15:59:59+00:00", "20261201"), ("2026-12-01T16:00:00+00:00", "20261202")],
)
def test_date_default_crosses_shanghai_midnight_and_retains_exact_dates(tmp_path, monkeypatch, wall_clock, expected):
    instant = datetime.fromisoformat(wall_clock)
    assert instant.date().isoformat() == "2026-12-01"

    class UTCWallClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz is not None else instant.replace(tzinfo=None)

    monkeypatch.setattr(workflows, "datetime", UTCWallClock)
    store = V4Store(tmp_path / "requests.db")
    app = FastAPI()
    app.include_router(build_stage_router(store))
    app.include_router(build_research_router(store))
    app.include_router(build_review_router(store))

    routes = {
        "/api/v4/preselection-pools": ("date", "trade_date"),
        "/api/v4/workbench/stage-batch": ("date", "trade_date"),
        "/api/v4/research/machine-cards": ("research_date", "research_date"),
        "/api/v4/review": ("date", "trade_date"),
    }
    exact = "20261130"
    with TestClient(app) as client:
        for route, (query, key) in routes.items():
            response = client.get(route)
            assert response.status_code == 200 and response.json()[key] == expected
            assert client.get(route, params={query: exact}).json()[key] == exact

        catalog = client.get("/api/v1/runs/date-list", params={"date": exact}).json()
        assert catalog["system_date"] == expected and catalog["selected_date"] == exact

        review = client.post("/api/v4/review/generate", json={}).json()
        assert review["trade_date"] == workflows.shanghai_request_date(instant).isoformat()
        assert review["write_performed"] is False
        assert client.post("/api/v4/review/generate", json={"date": exact}).json()["trade_date"] == exact

        store.log_task_run("fixture", "2026-11-27", "fixture", "DONE", {})
        for route, (_, key) in routes.items():
            assert client.get(route).json()[key] == "20261127"
