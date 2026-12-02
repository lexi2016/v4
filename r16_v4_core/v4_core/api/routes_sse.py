"""Workbench event streams backed by committed native manifests or legacy SQLite."""
from __future__ import annotations

import asyncio
import hashlib
import json
from threading import RLock
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from v4_core.api.routes_workbench import compute_observation_date, compute_workbench_lineage
from v4_core.composite_manifest import PublicationUnavailable
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workbench import CONTEXT_SLOT, KIND, SLOT
from v4_core.read_models.workbench_native import WorkbenchRead, day_identity
from v4_core.storage.db import V4Store


class PublishEventRequest(BaseModel):
    event: str
    data: dict[str, Any]


def build_cold_start_workbench_event(store: V4Store, source_date: str) -> dict[str, Any] | None:
    """Build deterministic workbench_completed SSE event from persisted SQLite workbench_scores."""
    scores = store.get_workbench_scores(source_date)
    if not scores:
        return None
    lineage = compute_workbench_lineage(source_date, scores)
    generation = lineage["generation"]
    event_id = hashlib.sha256(
        json.dumps(
            {"event": "workbench_completed", "source_date": source_date, "generation": generation, "cold_start": True},
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    has_top200 = len(store.get_top200(source_date)) > 0
    modules = {
        "qfq": "READY",
        "top200": "READY" if has_top200 else "UNKNOWN",
        "workbench": "READY",
    }
    enriched_data = {
        **lineage,
        "trade_date": source_date,
        "event_id": event_id,
        "workbench_count": len(scores),
        "cold_start_replay": True,
        "modules": modules,
        "RESEARCH_ONLY": True,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    return {
        "seq": 0,
        "id": event_id,
        "event": "workbench_completed",
        "source_date": source_date,
        "data": enriched_data,
    }


class EventBus:
    def __init__(self, store: V4Store | None = None) -> None:
        self._subscribers: list[tuple[str | None, asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []
        self._lock = RLock()
        self.history: list[dict[str, Any]] = []
        self._seq: int = 0
        self.store = store

    def publish(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return self._publish(event_type, payload)

    def _publish(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        source_date = payload.get("source_date") or payload.get("trade_date")
        observation_date = payload.get("observation_date") or (
            compute_observation_date(str(source_date)) if source_date else None
        )
        generation = payload.get("generation") or hashlib.sha256(
            f"{event_type}:{source_date}:{self._seq}".encode("utf-8")
        ).hexdigest()
        input_sha256 = payload.get("input_sha256") or generation

        raw_nm = payload.get("numeric_manifest")
        if isinstance(raw_nm, dict) and "path" in raw_nm and "sha256" in raw_nm:
            numeric_manifest = {"path": str(raw_nm["path"]), "sha256": str(raw_nm["sha256"])}
        else:
            numeric_manifest = {
                "path": f"v4_core://workbench/{source_date}/numeric_manifest.json",
                "sha256": generation,
            }

        raw_modules = payload.get("modules")
        if isinstance(raw_modules, dict):
            modules = raw_modules
        else:
            modules = {"qfq": "READY", "top200": "READY", "workbench": "READY"}

        event_id = hashlib.sha256(
            json.dumps(
                {"seq": self._seq, "event": event_type, "source_date": source_date, "generation": generation},
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()

        enriched_data = {
            **payload,
            "event_id": event_id,
            "source_date": source_date,
            "observation_date": observation_date,
            "generation": generation,
            "input_sha256": input_sha256,
            "numeric_manifest": numeric_manifest,
            "modules": modules,
            "RESEARCH_ONLY": True,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }
        event = {
            "seq": self._seq,
            "id": event_id,
            "event": event_type,
            "source_date": source_date,
            "data": enriched_data,
        }
        self.history.append(event)
        if len(self.history) > 200:
            self.history = self.history[-200:]
        for scope_date, loop, q in self._subscribers:
            if scope_date is None or scope_date == source_date:
                loop.call_soon_threadsafe(q.put_nowait, event)
        return event

    @staticmethod
    def _format_sse(event: dict[str, Any]) -> str:
        return (
            f"id: {event['id']}\n"
            f"event: {event['event']}\n"
            f"data: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
        )

    def _events_after(
        self,
        *,
        source_date: str | None,
        last_event_id: str | None,
        store: V4Store | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            return self._read_events(source_date, last_event_id, store)

    def _read_events(self, source_date, last_event_id, store):
        active_store = store or self.store
        scoped = [e for e in self.history if source_date is None or e.get("source_date") == source_date]

        if not scoped and active_store is not None:
            target_date = source_date
            if target_date is None:
                dates = active_store.list_workbench_dates()
                target_date = dates[0] if dates else None
            if target_date:
                cold_event = build_cold_start_workbench_event(active_store, target_date)
                if cold_event is not None:
                    scoped = [cold_event]

        if not last_event_id:
            return scoped
        if last_event_id.isdigit():
            since_seq = int(last_event_id)
            return [e for e in scoped if e["seq"] > since_seq]
        for idx, e in enumerate(scoped):
            if e["id"] == last_event_id:
                return scoped[idx + 1 :]
        return scoped

    async def stream(
        self,
        *,
        source_date: str | None = None,
        last_event_id: str | None = None,
        once: bool = False,
        store: V4Store | None = None,
    ):
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        entry = (source_date, asyncio.get_running_loop(), q)
        with self._lock:
            pending = self._read_events(source_date, last_event_id, store)
            if not once:
                self._subscribers.append(entry)
        try:
            for past in pending:
                yield self._format_sse(past)
                if once:
                    return
            yield f": connected source_date={source_date or 'global'}\n\n"
            while not once:
                event = await q.get()
                yield self._format_sse(event)
        finally:
            if not once:
                with self._lock:
                    self._subscribers.remove(entry)


class CompositeEventFeed:
    """Replay and follow the durable manifest chain across scheduler/API processes."""

    def __init__(self, native, *, poll_seconds: float = 5):
        self.native = native
        self.poll_seconds = poll_seconds

    @staticmethod
    def _scope(raw):
        if raw is None:
            return None
        day = trade_date(raw)
        if day != raw:
            raise PublicationUnavailable("NATIVE_SSE_SCOPE_INVALID")
        return day

    def _events(self, snap, previous, source_date):
        suffix = f"/{KIND}/{SLOT}"
        context_suffix = f"/{KIND}/{CONTEXT_SLOT}"
        if previous and not any(key.endswith((suffix, context_suffix)) and previous.references.get(key) != value
                                for key, value in snap.references.items()):
            return []
        dates = ([source_date] if source_date else
                 sorted(key.split("/", 1)[0] for key in snap.references if key.endswith(suffix)))
        events = []
        for day in dates:
            key = day + suffix
            if key not in snap.references:
                continue
            record = self.native.read_pinned(snap, day, KIND, SLOT)
            binding = WorkbenchRead(snap, record)
            identity = day_identity(record, binding)
            related = f"{identity['observation_date']}/{KIND}/{CONTEXT_SLOT}"
            context = snap.references.get(related)
            if previous and (previous.references.get(key), previous.references.get(related)) == (record["publication_id"], context):
                continue
            event_id = f"{snap.publication_id}:{day}"
            generation = identity["generation"]
            data = {**identity, "trade_date": day, "event_id": event_id,
                    "publication_id": snap.publication_id, "workbench_count": len(record["payload"].get("rows", ())),
                    "modules": {"list": generation, "top200": generation, "score_action": generation,
                                "observations": context, "context": context},
                    "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
            events.append({"seq": snap.sequence, "id": event_id, "event": "workbench_completed",
                           "source_date": day, "data": data})
        return events

    def exact(self, pin, source_date):
        scope = self._scope(source_date)
        if scope is None:
            raise PublicationUnavailable("NATIVE_SSE_SCOPE_INVALID")
        snapshot = self.native.manifests.resolve(pin)
        events = self._events(snapshot, None, scope)
        if not events:
            raise PublicationUnavailable("NATIVE_SSE_PIN_NOT_BOUND")
        return events[0]

    def _changes(self, head, previous, source_date):
        if head is None:
            raise PublicationUnavailable("NATIVE_SSE_HEAD_UNAVAILABLE")
        if head.publication_id == previous.publication_id:
            return []
        chain = []
        for snapshot in self.native.manifests.history(head):
            if snapshot.publication_id == previous.publication_id:
                break
            chain.append(snapshot)
        else:
            raise PublicationUnavailable("NATIVE_SSE_HISTORY_NOT_CONTIGUOUS")
        events = []
        for snapshot in reversed(chain):
            events.extend(self._events(snapshot, previous, source_date))
            previous = snapshot
        return events

    def replay(self, source_date, cursor):
        source_date = self._scope(source_date)
        head = self.native.manifests.active()
        if not head:
            raise PublicationUnavailable("NATIVE_SSE_HEAD_UNAVAILABLE")
        if cursor is None:
            suffix = f"/{KIND}/{SLOT}"
            newest = source_date or max((key.split("/", 1)[0] for key in head.references if key.endswith(suffix)), default=None)
            return head, self._events(head, None, newest) if newest else []
        pin, separator, cursor_day = cursor.partition(":")
        if not separator or source_date not in (None, cursor_day):
            raise PublicationUnavailable("NATIVE_SSE_CURSOR_INVALID")
        cursor_day = self._scope(cursor_day)
        previous = self.native.manifests.resolve(pin, head=head)
        if not self._events(previous, None, cursor_day):
            raise PublicationUnavailable("NATIVE_SSE_CURSOR_UNBOUND")
        pending = []
        if source_date is None:
            parent = self.native.manifests.resolve(previous.parent, head=previous) if previous.parent else None
            pending = [event for event in self._events(previous, parent, None) if event["source_date"] > cursor_day]
        return head, pending + self._changes(head, previous, source_date)

    def recent(self, source_date, *, limit=20):
        scope = self._scope(source_date)
        head = self.native.manifests.active()
        if head is None:
            raise PublicationUnavailable("NATIVE_SSE_HEAD_UNAVAILABLE")
        history = iter(self.native.manifests.history(head))
        current = next(history)
        result = []
        for parent in history:
            result.extend(reversed(self._events(current, parent, scope)))
            if len(result) >= limit:
                return list(reversed(result[:limit]))
            current = parent
        result.extend(reversed(self._events(current, None, scope)))
        return list(reversed(result[:limit]))

    async def stream(self, head, pending, *, source_date, once):
        for event in pending:
            yield EventBus._format_sse(event)
            if once:
                return
        yield f": connected source_date={source_date or 'global'}\n\n"
        while not once:
            await asyncio.sleep(self.poll_seconds)
            try:
                active = await asyncio.to_thread(self.native.manifests.active)
                events = await asyncio.to_thread(self._changes, active, head, source_date)
            except PublicationUnavailable:
                yield ": awaiting verified native publication\n\n"
                continue
            head = active
            for event in events:
                yield EventBus._format_sse(event)
            if not events:
                yield ": keepalive\n\n"


def build_sse_router(bus: EventBus, store: V4Store | None = None, *, publication_index=None) -> APIRouter:
    router = APIRouter(prefix="/api/v4/research", tags=["research-events"])
    feed = CompositeEventFeed(publication_index.native) if publication_index is not None else None

    def manifest_mode():
        return feed is not None and feed.native.manifests.claimed()

    async def response(source_date, cursor, once):
        if manifest_mode():
            try:
                head, pending = await asyncio.to_thread(feed.replay, source_date, cursor)
            except ValueError as exc:
                raise HTTPException(404, "NATIVE_SSE_COMPOSITE_PIN_UNAVAILABLE") from exc
            messages = feed.stream(head, pending, source_date=source_date, once=once)
        else:
            messages = bus.stream(source_date=source_date, last_event_id=cursor, once=once, store=store)
        return StreamingResponse(messages, media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def read_events(source_date):
        if manifest_mode():
            try:
                return feed.replay(source_date, None)[1]
            except ValueError as exc:
                raise HTTPException(404, "NATIVE_SSE_COMPOSITE_PIN_UNAVAILABLE") from exc
        return bus._events_after(source_date=source_date, last_event_id=None, store=store)

    @router.get("/workbench/days/{source_date}/events")
    async def workbench_day_sse(
        source_date: str,
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        once: bool = Query(default=False),
    ):
        return await response(source_date, last_event_id, once)

    @router.get("/events")
    async def global_research_sse(
        since: str | None = Query(default=None),
        daily_since: str | None = Query(default=None),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        once: bool = Query(default=False),
    ):
        cursor = last_event_id or since or daily_since
        return await response(None, cursor, once)

    @router.get("/latest-event")
    def latest_research_event(source_date: str | None = Query(default=None)):
        if manifest_mode():
            try:
                events = feed.recent(source_date, limit=1)
            except ValueError as exc:
                raise HTTPException(404, "NATIVE_SSE_COMPOSITE_PIN_UNAVAILABLE") from exc
        else:
            events = read_events(source_date)
        latest = events[-1] if events else None
        return {
            "status": "READY" if latest else "EMPTY",
            "source_date": source_date or (latest["source_date"] if latest else None),
            "event": latest,
            "RESEARCH_ONLY": True,
        }

    @router.post("/events/publish")
    def publish_event(req: PublishEventRequest):
        if manifest_mode():
            if req.event != "workbench_completed" or not req.data.get("composite_publication_id"):
                raise HTTPException(412, "NATIVE_SSE_COMPOSITE_PIN_REQUIRED")
            try:
                return feed.exact(req.data["composite_publication_id"], req.data.get("source_date"))
            except ValueError as exc:
                raise HTTPException(404, "NATIVE_SSE_COMPOSITE_PIN_UNAVAILABLE") from exc
        return bus.publish(req.event, req.data)

    @router.get("/events/recent")
    def recent_events(source_date: str | None = Query(default=None)):
        if manifest_mode():
            try:
                return {"events": feed.recent(source_date)}
            except ValueError as exc:
                raise HTTPException(404, "NATIVE_SSE_COMPOSITE_PIN_UNAVAILABLE") from exc
        events = read_events(source_date)
        return {"events": events[-20:]}

    return router
