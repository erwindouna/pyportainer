"""Tests for the PortainerEventListener background task."""
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from aiohttp.web import BaseRequest, Response
from aresponses import ResponsesMockServer

from pyportainer.exceptions import PortainerAuthenticationError, PortainerConnectionError, PortainerError, PortainerTimeoutError
from pyportainer.listener import PortainerEventListener, PortainerEventListenerResult
from pyportainer.models.event import DockerEvent
from tests import load_fixtures

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator

    from pyportainer import Portainer

ENDPOINT_ID = 1
CONTAINER_ID = "aa86eacfb3b3ed4cd362c1e88fc89a53908ad05fb3a4103bca3f9b28292d14bf"


async def _drive_failing_listener(
    listener: PortainerEventListener,
    monkeypatch: pytest.MonkeyPatch,
    *,
    attempts: int,
) -> list[float]:
    """Run ``_listen_with_reconnect`` against an endpoint that always fails.

    Sleeps are replaced by a recorder so the backoff can be asserted on without
    the test actually waiting, and the loop is cancelled once ``attempts``
    reconnects have been scheduled.

    Returns
    -------
        The delay, in seconds, that was waited before each reconnect.

    """
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def failing_listen(_endpoint_id: int) -> None:
        msg = "Timeout error while connecting"
        raise PortainerTimeoutError(msg)

    async def recording_sleep(seconds: float, *args: object, **kwargs: object) -> None:
        delays.append(seconds)
        # Yield control so the surrounding task stays cancellable.
        await real_sleep(0, *args, **kwargs)

    listener._listen = failing_listen  # type: ignore[assignment]
    monkeypatch.setattr(asyncio, "sleep", recording_sleep)

    task = asyncio.create_task(listener._listen_with_reconnect(ENDPOINT_ID))
    while len(delays) < attempts:
        await real_sleep(0)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    return delays


def _levels_for(caplog: pytest.LogCaptureFixture, needle: str) -> list[int]:
    """Return the levels of the captured listener records mentioning ``needle``."""
    return [record.levelno for record in caplog.records if needle in record.getMessage()]


def _events_response(aresponses: ResponsesMockServer, *, status: int = 200, body: str | None = None) -> None:
    """Register a mock response for the Docker events endpoint."""
    if body is None:
        body = load_fixtures("docker_event.json")
    aresponses.add(
        "localhost:9000",
        f"/api/endpoints/{ENDPOINT_ID}/docker/events",
        "GET",
        aresponses.Response(
            status=status,
            headers={"Content-Type": "application/json"},
            text=body,
        ),
    )


def _endpoints_response(aresponses: ResponsesMockServer, *, status: int = 200, body: str | None = None) -> None:
    """Register a mock response for the endpoints listing endpoint."""
    if body is None:
        body = load_fixtures("endpoints.json")
    aresponses.add(
        "localhost:9000",
        "/api/endpoints",
        "GET",
        aresponses.Response(
            status=status,
            headers={"Content-Type": "application/json"},
            text=body,
        ),
    )


async def test_event_listener_single_event(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that _listen delivers one event to the callback and then returns."""
    _events_response(aresponses)

    received: list[PortainerEventListenerResult] = []

    def my_callback(result: PortainerEventListenerResult) -> None:
        """Append result to the received list."""
        received.append(result)

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.register_callback(my_callback)
    await listener._listen(ENDPOINT_ID)

    assert len(received) == 1
    assert received[0].endpoint_id == ENDPOINT_ID
    assert received[0].event.type == "container"
    assert received[0].event.action == "start"
    assert received[0].event.actor is not None
    assert received[0].event.actor.id == CONTAINER_ID


async def test_event_listener_multiple_events(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that _listen delivers multiple events when the body contains several lines."""
    event_line = load_fixtures("docker_event.json").strip()
    body = f"{event_line}\n{event_line}\n{event_line}\n"
    _events_response(aresponses, body=body)

    received: list[PortainerEventListenerResult] = []

    def my_callback(result: PortainerEventListenerResult) -> None:
        """Append result to the received list."""
        received.append(result)

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.register_callback(my_callback)
    await listener._listen(ENDPOINT_ID)

    assert len(received) == 3


async def test_event_listener_start_stop(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that start() launches the task and stop() cancels it."""
    _events_response(aresponses)

    received: list[PortainerEventListenerResult] = []

    def my_callback(result: PortainerEventListenerResult) -> None:
        """Append result to the received list."""
        received.append(result)

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.register_callback(my_callback)

    assert listener._task is None

    listener.start()
    assert listener._task is not None
    assert not listener._task.done()

    await asyncio.sleep(0.05)

    listener.stop()
    # asyncio.gather inside _run needs a few loop iterations to fully cancel
    for _ in range(10):
        await asyncio.sleep(0)
    assert listener._task.done()

    assert len(received) >= 1


async def test_event_listener_start_idempotent(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that calling start() twice reuses the same task."""
    _events_response(aresponses)

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.start()
    task_first = listener._task
    listener.start()
    assert listener._task is task_first

    listener.stop()
    await asyncio.sleep(0)


async def test_event_listener_sync_callback(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that a synchronous callback is invoked for each event."""
    _events_response(aresponses)

    received: list[PortainerEventListenerResult] = []

    def my_callback(result: PortainerEventListenerResult) -> None:
        """Append result to the received list."""
        received.append(result)

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.register_callback(my_callback)
    await listener._listen(ENDPOINT_ID)

    assert len(received) == 1


async def test_event_listener_async_callback(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that an async callback is awaited for each event."""
    _events_response(aresponses)

    received: list[PortainerEventListenerResult] = []

    async def my_async_callback(result: PortainerEventListenerResult) -> None:
        """Append result to the received list."""
        received.append(result)

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.register_callback(my_async_callback)
    await listener._listen(ENDPOINT_ID)

    assert len(received) == 1


async def test_event_listener_callback_duplicate_ignored(
    portainer_client: Portainer,
) -> None:
    """Test that registering the same callback twice only registers it once."""

    def my_callback(result: PortainerEventListenerResult) -> None:  # pylint: disable=unused-argument
        """Do nothing; used to test duplicate registration handling."""

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.register_callback(my_callback)
    listener.register_callback(my_callback)

    assert listener._callbacks.count(my_callback) == 1


async def test_event_listener_unregister_callback(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that an unregistered callback is no longer called."""
    _events_response(aresponses)

    received: list[PortainerEventListenerResult] = []

    def my_callback(result: PortainerEventListenerResult) -> None:
        """Append result to the received list."""
        received.append(result)

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.register_callback(my_callback)
    listener.unregister_callback(my_callback)
    await listener._listen(ENDPOINT_ID)

    assert len(received) == 0


async def test_event_listener_callback_exception_logged(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a callback exception is logged but does not stop the listener."""
    _events_response(aresponses)

    def bad_callback(result: PortainerEventListenerResult) -> None:  # noqa: ARG001  # pylint: disable=unused-argument
        """Raise an exception to test error handling."""
        msg = "boom"
        raise RuntimeError(msg)

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    listener.register_callback(bad_callback)

    with caplog.at_level(logging.ERROR):
        await listener._listen(ENDPOINT_ID)

    assert "Callback raised an exception" in caplog.text


@pytest.mark.parametrize(
    "status_code",
    [401, 404, 500],
)
async def test_event_listener_connection_error(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    status_code: int,
) -> None:
    """Test that HTTP errors from the events endpoint raise PortainerError subclasses."""
    aresponses.add(
        "localhost:9000",
        f"/api/endpoints/{ENDPOINT_ID}/docker/events",
        "GET",
        aresponses.Response(text="Error response", status=status_code),
    )

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)
    with pytest.raises(PortainerError):
        await listener._listen(ENDPOINT_ID)


async def test_event_listener_reconnects_on_connection_error(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that _listen_with_reconnect retries after a connection error."""
    # First call fails with a 500, second call succeeds
    aresponses.add(
        "localhost:9000",
        f"/api/endpoints/{ENDPOINT_ID}/docker/events",
        "GET",
        aresponses.Response(text="Error response", status=500),
    )
    _events_response(aresponses)

    received: list[PortainerEventListenerResult] = []

    def my_callback(result: PortainerEventListenerResult) -> None:
        """Append result to the received list."""
        received.append(result)

    listener = PortainerEventListener(
        portainer_client,
        endpoint_id=ENDPOINT_ID,
        reconnect_interval=timedelta(seconds=0),
    )
    listener.register_callback(my_callback)

    with caplog.at_level(logging.WARNING):
        # Run one reconnect cycle: fail → reconnect → succeed → return
        task = asyncio.create_task(listener._listen_with_reconnect(ENDPOINT_ID))
        await asyncio.sleep(0.1)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert len(received) >= 1
    assert "reconnecting" in caplog.text.lower()


async def test_event_listener_auth_error_stops_listener(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a 401 error stops the listener for that endpoint (no retry)."""
    aresponses.add(
        "localhost:9000",
        f"/api/endpoints/{ENDPOINT_ID}/docker/events",
        "GET",
        aresponses.Response(text="Unauthorized", status=401),
    )

    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)

    with caplog.at_level(logging.ERROR):
        # _listen_with_reconnect should return (not loop) after an auth error
        await listener._listen_with_reconnect(ENDPOINT_ID)

    assert "Authentication error" in caplog.text


async def test_event_listener_event_type_filter(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that event_types are passed as filters to the events endpoint."""
    received_params: list[str] = []

    async def capturing_handler(request: BaseRequest) -> Response:
        """Capture the request URL for later inspection and return a dummy response."""
        received_params.append(str(request.rel_url))
        return Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_event.json"),
        )

    aresponses.add(
        "localhost:9000",
        f"/api/endpoints/{ENDPOINT_ID}/docker/events",
        "GET",
        capturing_handler,
    )

    listener = PortainerEventListener(
        portainer_client,
        endpoint_id=ENDPOINT_ID,
        event_types=["container"],
    )
    await listener._listen(ENDPOINT_ID)

    assert len(received_params) == 1
    assert "filters" in received_params[0]
    assert "container" in received_params[0]


async def test_resolve_endpoint_ids_explicit_skips_api_call(
    portainer_client: Portainer,
) -> None:
    """Test that _resolve_endpoint_ids returns the given endpoint_id without calling the API."""
    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)

    assert await listener._resolve_endpoint_ids() == [ENDPOINT_ID]


async def test_resolve_endpoint_ids_retries_on_connection_error(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that _resolve_endpoint_ids retries after a connection error and then succeeds."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints",
        "GET",
        aresponses.Response(text="Error response", status=500),
    )
    _endpoints_response(aresponses)

    listener = PortainerEventListener(
        portainer_client,
        reconnect_interval=timedelta(seconds=0),
    )

    with caplog.at_level(logging.WARNING):
        endpoint_ids = await listener._resolve_endpoint_ids()

    assert endpoint_ids == [ENDPOINT_ID]
    assert "retrying" in caplog.text.lower()


async def test_resolve_endpoint_ids_auth_error_propagates(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that an authentication error from endpoint discovery is not retried."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints",
        "GET",
        aresponses.Response(text="Unauthorized", status=401),
    )

    listener = PortainerEventListener(portainer_client)

    with pytest.raises(PortainerAuthenticationError):
        await listener._resolve_endpoint_ids()


async def test_run_isolates_endpoint_failure(
    portainer_client: Portainer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that one endpoint's listener failing does not stop or cancel the others."""
    completed: list[int] = []

    async def fake_resolve_endpoint_ids() -> list[int]:
        return [ENDPOINT_ID, 2]

    async def fake_listen_with_reconnect(endpoint_id: int) -> None:
        if endpoint_id == 2:
            msg = "boom"
            raise RuntimeError(msg)
        await asyncio.sleep(0)
        completed.append(endpoint_id)

    listener = PortainerEventListener(portainer_client)
    listener._resolve_endpoint_ids = fake_resolve_endpoint_ids  # type: ignore[method-assign]
    listener._listen_with_reconnect = fake_listen_with_reconnect  # type: ignore[method-assign]

    with caplog.at_level(logging.ERROR):
        await listener._run()

    assert completed == [ENDPOINT_ID]
    assert "endpoint 2" in caplog.text.lower()
    assert "terminated unexpectedly" in caplog.text.lower()


async def test_reconnect_delay_backs_off_and_clamps(
    portainer_client: Portainer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that the reconnect delay doubles per failure and stops at max_reconnect_interval."""
    listener = PortainerEventListener(
        portainer_client,
        endpoint_id=ENDPOINT_ID,
        reconnect_interval=timedelta(seconds=1),
        max_reconnect_interval=timedelta(seconds=8),
    )

    delays = await _drive_failing_listener(listener, monkeypatch, attempts=6)

    # 1s, 2s, 4s, then clamped at 8s, each with 20% jitter applied.
    assert 0.8 <= delays[0] < 1
    assert 1.6 <= delays[1] < 2
    assert 3.2 <= delays[2] < 4
    for delay in delays[3:]:
        assert 6.4 <= delay < 8


async def test_repeated_failures_warn_once_then_drop_to_debug(
    portainer_client: Portainer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that an endpoint failing over and over only warns once (this is issue #180351)."""
    listener = PortainerEventListener(
        portainer_client,
        endpoint_id=ENDPOINT_ID,
        reconnect_interval=timedelta(seconds=1),
        # High enough that the ceiling is never reached during this test.
        max_reconnect_interval=timedelta(hours=1),
    )

    with caplog.at_level(logging.DEBUG, logger="pyportainer.listener"):
        await _drive_failing_listener(listener, monkeypatch, attempts=5)

    levels = _levels_for(caplog, f"Timeout on endpoint {ENDPOINT_ID}")
    assert levels == [logging.WARNING, logging.DEBUG, logging.DEBUG, logging.DEBUG, logging.DEBUG]


async def test_reconnect_logs_recovery_and_resets_streak(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a stream recovering after failures logs one info line and clears the streak."""
    aresponses.add(
        "localhost:9000",
        f"/api/endpoints/{ENDPOINT_ID}/docker/events",
        "GET",
        aresponses.Response(text="Error response", status=500),
    )
    _events_response(aresponses)

    listener = PortainerEventListener(
        portainer_client,
        endpoint_id=ENDPOINT_ID,
        reconnect_interval=timedelta(seconds=0),
    )

    with caplog.at_level(logging.INFO, logger="pyportainer.listener"):
        task = asyncio.create_task(listener._listen_with_reconnect(ENDPOINT_ID))
        await asyncio.sleep(0.1)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert f"Recovered on endpoint {ENDPOINT_ID}" in caplog.text


@pytest.mark.parametrize(
    ("events_per_attempt", "expected_log"),
    [
        pytest.param(
            [2, 1],
            [(logging.DEBUG, "Connection lost"), (logging.DEBUG, "Connection lost")],
            id="dropped_after_events",
        ),
        pytest.param(
            [2, 0, 0],
            [(logging.DEBUG, "Connection lost"), (logging.WARNING, "Connection lost"), (logging.DEBUG, "Connection lost")],
            id="reconnect_fails",
        ),
        pytest.param(
            [0, 0, 1, 1],
            [
                (logging.WARNING, "Connection lost"),
                (logging.DEBUG, "Connection lost"),
                (logging.INFO, "Recovered"),
                (logging.DEBUG, "Connection lost"),
                (logging.DEBUG, "Connection lost"),
            ],
            id="recovers_after_failures",
        ),
    ],
)
async def test_stream_drop_logging(
    portainer_client: Portainer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    events_per_attempt: list[int],
    expected_log: list[tuple[int, str]],
) -> None:
    """Test that only failed reconnects warn, not a stream the agent drops after delivering events."""
    event = DockerEvent.from_dict(json.loads(load_fixtures("docker_event.json")))
    attempts = iter(events_per_attempt)
    real_sleep = asyncio.sleep
    sleeps: list[float] = []

    async def scripted_events(_endpoint_id: int, **_kwargs: object) -> AsyncGenerator[DockerEvent, None]:
        for _ in range(next(attempts, 0)):
            yield event
        msg = "Connection lost while streaming"
        raise PortainerConnectionError(msg)

    async def recording_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(portainer_client, "get_events", scripted_events)
    monkeypatch.setattr(asyncio, "sleep", recording_sleep)
    listener = PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID)

    with caplog.at_level(logging.DEBUG, logger="pyportainer.listener"):
        task = asyncio.create_task(listener._listen_with_reconnect(ENDPOINT_ID))
        while len(sleeps) < len(events_per_attempt):
            await real_sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert [(record.levelno, record.getMessage().split(" on endpoint")[0]) for record in caplog.records] == expected_log


@pytest.fixture(name="preserve_listener_log_level")
def _preserve_listener_log_level() -> Generator[None, None, None]:
    """Restore the listener logger's level after a test changes it."""
    logger = logging.getLogger("pyportainer.listener")
    original = logger.level
    yield
    logger.setLevel(original)


@pytest.mark.usefixtures("preserve_listener_log_level")
@pytest.mark.parametrize(
    ("debug", "expected"),
    [(False, logging.ERROR), (True, logging.DEBUG)],
)
def test_listener_never_lowers_the_configured_log_level(
    portainer_client: Portainer,
    *,
    debug: bool,
    expected: int,
) -> None:
    """Test that constructing a listener doesn't undo the application's logger configuration.

    Home Assistant configures logger levels at startup, well before a config
    entry builds the listener, so overwriting the level here is what stopped
    users from silencing the flood reported in issue #180351.
    """
    logger = logging.getLogger("pyportainer.listener")
    logger.setLevel(logging.ERROR)

    PortainerEventListener(portainer_client, endpoint_id=ENDPOINT_ID, debug=debug)

    assert logger.level == expected
