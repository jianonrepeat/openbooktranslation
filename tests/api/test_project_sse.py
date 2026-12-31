"""The project-scoped SSE streams (verify, polish): filters, replay, heartbeats, the end."""

from __future__ import annotations

import asyncio
from typing import Any

from openbooktranslation.pipeline.events import EventBus
from openbooktranslation.server.sse import HEARTBEAT, polish_event_stream, verify_event_stream
from openbooktranslation.server.state import EVENT_HISTORY

from .conftest import Api, FakeSleep, parse_sse


async def _collect(stream: Any) -> list[str]:
    return [chunk async for chunk in stream]


async def _drain_and_stop(stream: Any, stopping: asyncio.Event) -> list[str]:
    collected = asyncio.ensure_future(_collect(stream))
    await asyncio.wait_for(_stop_on(stopping, collected), 10)
    return await collected


async def _stop_on(stopping: asyncio.Event, collected: asyncio.Future[list[str]]) -> None:
    stopping.set()
    await collected


async def test_verify_stream_shows_progress_of_the_verify_batch(api: Api, tmp_path: Any) -> None:
    """``job.progress`` events of the verify batch (``job_id=None``) go out; a translate
    job's progress and the review's do not."""
    project = await api.import_md(tmp_path)
    bus = EventBus()
    sleep = FakeSleep()
    stopping = asyncio.Event()
    stream = verify_event_stream(
        project=project, bus=bus, run_id="run", sleep=sleep, stopping=stopping
    )

    collected = asyncio.ensure_future(_collect(stream))
    await sleep.wait_for_calls(1)
    bus.publish("job.progress", project=project.slug, job_id=None, done=1, total=2)
    bus.publish("job.progress", project=project.slug, job_id=7, done=5, total=5)
    bus.publish("review.progress", project=project.slug, job_id=None, done=1, total=2)
    await sleep.wait_for_calls(3)
    stopping.set()

    messages = parse_sse("".join(await asyncio.wait_for(collected, 10)))

    assert [m["event"] for m in messages].count("job.progress") == 1
    assert all(m["event"] != "review.progress" for m in messages)
    assert bus.subscriber_count == 0


async def test_polish_stream_ends_after_the_polish_job_completes(api: Api, tmp_path: Any) -> None:
    """After the polish job's terminal event the stream ends (no client disconnect needed)."""
    project = await api.import_md(tmp_path)
    bus = EventBus()
    sleep = FakeSleep()
    stream = polish_event_stream(project=project, bus=bus, run_id="run", sleep=sleep)

    collected = asyncio.ensure_future(_collect(stream))
    await sleep.wait_for_calls(1)
    bus.publish("review.progress", project=project.slug, job_id=None, done=1, total=2)
    bus.publish("job.completed", project=project.slug, job_id=3)

    messages = parse_sse("".join(await asyncio.wait_for(collected, 10)))

    assert [m["event"] for m in messages] == ["review.progress", "job.completed"]
    assert bus.subscriber_count == 0


async def test_polish_stream_replays_after_last_event_id(api: Api, tmp_path: Any) -> None:
    project = await api.import_md(tmp_path)
    bus = EventBus(history_size=EVENT_HISTORY)  # like the server's bus
    bus.publish("review.progress", project=project.slug, job_id=None, done=1, total=3)
    bus.publish("review.progress", project=project.slug, job_id=None, done=2, total=3)
    sleep = FakeSleep()
    stopping = asyncio.Event()
    stream = polish_event_stream(
        project=project,
        bus=bus,
        run_id="run",
        sleep=sleep,
        last_event_id="run-1",
        stopping=stopping,
    )

    collected = asyncio.ensure_future(_collect(stream))
    await sleep.wait_for_calls(1)
    stopping.set()

    messages = parse_sse("".join(await asyncio.wait_for(collected, 10)))

    assert [m["id"] for m in messages] == ["run-2"]
    assert messages[0]["event"] == "review.progress"


async def test_verify_stream_heartbeats_when_nothing_happens(api: Api, tmp_path: Any) -> None:
    project = await api.import_md(tmp_path)
    bus = EventBus()
    sleep = FakeSleep()
    stopping = asyncio.Event()
    stream = verify_event_stream(
        project=project, bus=bus, run_id="run", sleep=sleep, stopping=stopping
    )

    collected = asyncio.ensure_future(_collect(stream))
    await sleep.wait_for_calls(1)
    await sleep.release()  # the heartbeat interval passes
    await sleep.wait_for_calls(2)  # the heartbeat went out; the loop waits again
    stopping.set()

    assert await asyncio.wait_for(collected, 10) == [HEARTBEAT]


async def test_a_disconnected_subscriber_is_unsubscribed(api: Api, tmp_path: Any) -> None:
    """Cancelling the stream task (a client disconnect) releases the bus subscription."""
    project = await api.import_md(tmp_path)
    bus = EventBus()
    sleep = FakeSleep()
    stream = polish_event_stream(project=project, bus=bus, run_id="run", sleep=sleep)

    collected = asyncio.ensure_future(_collect(stream))
    await sleep.wait_for_calls(1)  # subscribed and parked on the heartbeat sleep
    assert bus.subscriber_count == 1

    collected.cancel()
    await asyncio.gather(collected, return_exceptions=True)

    assert bus.subscriber_count == 0


async def test_polish_stream_heartbeats_when_nothing_happens(api: Api, tmp_path: Any) -> None:
    project = await api.import_md(tmp_path)
    bus = EventBus()
    sleep = FakeSleep()
    stopping = asyncio.Event()
    stream = polish_event_stream(
        project=project, bus=bus, run_id="run", sleep=sleep, stopping=stopping
    )

    collected = asyncio.ensure_future(_collect(stream))
    await sleep.wait_for_calls(1)
    await sleep.release()  # the heartbeat interval passes
    await sleep.wait_for_calls(2)  # the heartbeat went out; the loop waits again
    stopping.set()

    assert await asyncio.wait_for(collected, 10) == [HEARTBEAT]
