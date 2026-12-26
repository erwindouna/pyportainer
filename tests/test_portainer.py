"""Basic tests for the pyportainer library."""

# pylint: disable=protected-access
import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import ClientError, ClientPayloadError, ClientResponseError, ClientSession, ClientTimeout
from aiohttp.web import Request
from aresponses import ResponsesMockServer

from pyportainer import ImagePullProgress, Portainer
from pyportainer.exceptions import (
    PortainerAuthenticationError,
    PortainerConnectionError,
    PortainerError,
    PortainerImagePullError,
    PortainerNotFoundError,
    PortainerTimeoutError,
)
from pyportainer.models.docker import DockerContainer
from pyportainer.models.event import DockerEvent
from pyportainer.models.image_pull import DockerImagePullEvent
from tests import load_fixtures


async def test_json_request(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test JSON response is handled correctly."""
    aresponses.add(
        "localhost:9000",
        "/api/test",
        "GET",
        aresponses.Response(status=200, headers={"Content-Type": "application/json"}, text="{}"),
    )
    response = await portainer_client._request("test")
    assert response is not None
    await portainer_client.close()


async def test_internal_session(aresponses: ResponsesMockServer) -> None:
    """Test internal session is created and closed."""
    aresponses.add(
        "localhost:9000",
        "/api/test",
        "GET",
        aresponses.Response(status=200, headers={"Content-Type": "application/json"}, text="{}"),
    )

    async with Portainer(api_url="http://localhost:9000", api_key="test-api-key") as client:
        response = await client._request("test")
        assert response == {}


async def test_timeout() -> None:
    """Test request timeout from Portainer API."""
    async with ClientSession() as session:
        with (
            patch.object(session, "request", side_effect=asyncio.TimeoutError),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            client = Portainer(api_url="http://localhost:9000", api_key="test_api_key", session=session, request_timeout=0.1)
            with pytest.raises(PortainerTimeoutError):
                await client._request("test")


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        pytest.param("blabla/blabla", "", id="unknown"),
        pytest.param("text/plain; charset=utf-8", "not json", id="text_plain_not_json"),
    ],
)
async def test_content_type(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    content_type: str,
    body: str,
) -> None:
    """Test request content type error from Portainer API."""
    aresponses.add(
        "localhost:9000",
        "/api/test",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": content_type},
            text=body,
        ),
    )
    with pytest.raises(PortainerError):
        assert await portainer_client._request("test")


def _response_without_content_type(headers: dict[str, str], body: str) -> MagicMock:
    """Build a response with a missing or empty Content-Type.

    A mock server always sets a Content-Type, so the response is built by hand.
    """
    response = MagicMock()
    response.status = 200
    response.headers = headers
    response.text = AsyncMock(return_value=body)
    return response


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing"),
        pytest.param({"Content-Type": ""}, id="empty"),
    ],
)
async def test_json_without_content_type(headers: dict[str, str]) -> None:
    """Test a JSON body without a Content-Type, as Portainer 2.45 streams Podman container stats."""
    response = _response_without_content_type(headers, '{"read": "2026-12-22T22:33:59Z"}')
    async with ClientSession() as session:
        client = Portainer(api_url="http://localhost:9000", api_key="test_api_key", session=session, max_retries=0)
        with patch.object(session, "request", new_callable=AsyncMock, return_value=response):
            assert await client._request("test") == {"read": "2026-12-22T22:33:59Z"}


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing"),
        pytest.param({"Content-Type": ""}, id="empty"),
    ],
)
async def test_no_json_without_content_type(headers: dict[str, str]) -> None:
    """Test that a body without a Content-Type that is not JSON still raises."""
    response = _response_without_content_type(headers, "not json")
    async with ClientSession() as session:
        client = Portainer(api_url="http://localhost:9000", api_key="test_api_key", session=session, max_retries=0)
        with (
            patch.object(session, "request", new_callable=AsyncMock, return_value=response),
            pytest.raises(PortainerError, match="Unexpected content type"),
        ):
            await client._request("test")


@pytest.mark.parametrize("parse", [True, False])
async def test_invalid_json_body(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    *,
    parse: bool,
) -> None:
    """Test that an invalid JSON body raises a PortainerError."""
    aresponses.add(
        "localhost:9000",
        "/api/test",
        "GET",
        aresponses.Response(status=200, headers={"Content-Type": "application/json"}, text="{not json"),
    )
    with pytest.raises(PortainerError, match="Invalid JSON response"):
        await portainer_client._request("test", parse=parse)


async def _slow_body() -> None:
    """Take longer to read the body than the request timeout allows."""
    await asyncio.sleep(1)


@pytest.mark.parametrize(
    ("read_body", "expected_exception"),
    [
        pytest.param(AsyncMock(side_effect=ClientPayloadError("Response payload is not completed")), PortainerConnectionError, id="payload_error"),
        pytest.param(AsyncMock(side_effect=_slow_body), PortainerTimeoutError, id="timeout"),
    ],
)
async def test_body_read_errors(read_body: AsyncMock, expected_exception: type[PortainerError]) -> None:
    """Test that errors while reading the body are mapped like errors during the request."""
    response = MagicMock()
    response.status = 200
    response.headers = {"Content-Type": "application/json"}
    response.json = read_body
    async with ClientSession() as session:
        client = Portainer(api_url="http://localhost:9000", api_key="test_api_key", session=session, request_timeout=0.05, max_retries=0)
        with (
            patch.object(session, "request", new_callable=AsyncMock, return_value=response),
            pytest.raises(expected_exception),
        ):
            await client._request("test")


async def test_client_error() -> None:
    """Test request client error from Autarco API."""
    async with ClientSession() as session:
        client = Portainer(api_url="http://localhost:9000", api_key="test_api_key", session=session, max_retries=0)
        with (
            patch.object(
                session,
                "request",
                side_effect=ClientError,
            ),
            pytest.raises(PortainerConnectionError),
        ):
            assert await client._request("test")
        await session.close()


async def test_retry_succeeds_after_transient_failure() -> None:
    """Test that a transient connection error is retried and eventually succeeds."""
    async with ClientSession() as session:
        client = Portainer(
            api_url="http://localhost:9000",
            api_key="test_api_key",
            session=session,
            max_retries=2,
        )
        success_response = MagicMock()
        success_response.status = 200
        success_response.headers = {"Content-Type": "application/json"}
        success_response.json = AsyncMock(return_value={"ok": True})
        success_response.raise_for_status = MagicMock()

        call_count = 0
        err_msg = "transient error"

        async def side_effect(*_args: object, **_kwargs: object) -> MagicMock:
            """Simulate two transient errors followed by a successful response."""
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ClientError(err_msg)
            return success_response

        with (
            patch.object(session, "request", side_effect=side_effect),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            result = await client._request("test")
            assert result == {"ok": True}
            assert call_count == 3

        await session.close()


async def test_retry_exhausted_raises() -> None:
    """Test that PortainerConnectionError is raised after all retries are exhausted."""
    async with ClientSession() as session:
        client = Portainer(
            api_url="http://localhost:9000",
            api_key="test_api_key",
            session=session,
            max_retries=2,
        )
        with (
            patch.object(session, "request", side_effect=ClientError("persistent error")),
            patch("asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(PortainerConnectionError),
        ):
            await client._request("test")

        await session.close()


async def test_non_retryable_error_does_not_retry() -> None:
    """Test that authentication errors are not retried."""
    async with ClientSession() as session:
        client = Portainer(
            api_url="http://localhost:9000",
            api_key="test_api_key",
            session=session,
            max_retries=3,
        )
        call_count = 0

        auth_error_response = MagicMock()
        auth_error_response.status = 401
        auth_error_response.headers = {"Content-Type": "application/json"}
        auth_error_response.raise_for_status = MagicMock(side_effect=ClientResponseError(MagicMock(), (), status=401))

        async def side_effect(*_args: object, **_kwargs: object) -> MagicMock:
            nonlocal call_count
            call_count += 1
            return auth_error_response

        with (
            patch.object(session, "request", side_effect=side_effect),
            patch("asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(PortainerAuthenticationError),
        ):
            await client._request("test")

        assert call_count == 1

        await session.close()


@pytest.mark.parametrize(
    ("status_code", "expected_calls"),
    [
        (400, 1),
        (403, 1),
        (408, 3),
        (409, 1),
        (429, 3),
        (500, 3),
        (503, 3),
    ],
)
async def test_client_errors_are_not_retried(status_code: int, expected_calls: int) -> None:
    """Test that 4xx responses are not retried, except 408 and 429, while 5xx responses are."""
    async with ClientSession() as session:
        client = Portainer(
            api_url="http://localhost:9000",
            api_key="test_api_key",
            session=session,
            max_retries=2,
        )
        call_count = 0

        error_response = MagicMock()
        error_response.status = status_code
        error_response.raise_for_status = MagicMock(side_effect=ClientResponseError(MagicMock(), (), status=status_code))

        async def side_effect(*_args: object, **_kwargs: object) -> MagicMock:
            nonlocal call_count
            call_count += 1
            return error_response

        with (
            patch.object(session, "request", side_effect=side_effect),
            patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
            pytest.raises(PortainerConnectionError) as exc_info,
        ):
            await client._request("test")

        assert call_count == expected_calls
        # Every retry waits for the backoff first.
        assert mock_sleep.await_count == expected_calls - 1
        assert isinstance(exc_info.value.__cause__, ClientResponseError)
        assert exc_info.value.__cause__.status == status_code

        await session.close()


@pytest.mark.parametrize(
    ("method", "expected_calls", "expected_logs"),
    [
        ("GET", 3, 0),
        ("POST", 1, 1),
        ("PUT", 1, 1),
        ("DELETE", 1, 1),
    ],
)
async def test_only_get_requests_are_retried(caplog: pytest.LogCaptureFixture, method: str, expected_calls: int, expected_logs: int) -> None:
    """Test that only GET requests are retried, as other methods are not idempotent."""
    caplog.set_level(logging.DEBUG)
    async with ClientSession() as session:
        client = Portainer(
            api_url="http://localhost:9000",
            api_key="test_api_key",
            session=session,
            max_retries=2,
        )
        with (
            patch.object(session, "request", side_effect=asyncio.TimeoutError) as mock_request,
            patch("asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(PortainerTimeoutError),
        ):
            await client._request("test", method=method)

        assert mock_request.call_count == expected_calls
        assert caplog.text.count("only GET requests are retried") == expected_logs


@pytest.mark.parametrize(
    ("status_code", "expected_exception"),
    [
        (401, PortainerAuthenticationError),
        (404, PortainerNotFoundError),
        (500, PortainerConnectionError),
    ],
)
async def test_response_status(
    aresponses: ResponsesMockServer, portainer_client: Portainer, status_code: int, expected_exception: type[Exception]
) -> None:
    """Test HTTP response status handling."""
    aresponses.add(
        "localhost:9000",
        "/api/test",
        "GET",
        aresponses.Response(text="Error response", status=status_code),
    )
    with pytest.raises(expected_exception):
        await portainer_client._request("test")


async def test_start_container(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test starting a container."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id/start",
        "POST",
        aresponses.Response(status=204),
    )
    response = await portainer_client.start_container(1, "container_id")
    assert response is None


async def test_stop_container(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test stopping a container."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id/stop",
        "POST",
        aresponses.Response(status=304),
    )
    response = await portainer_client.stop_container(1, "container_id")
    assert response is None


async def test_restart_container(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test restarting a container."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id/restart",
        "POST",
        aresponses.Response(status=204),
    )
    response = await portainer_client.restart_container(1, "container_id")
    assert response is None


@pytest.mark.parametrize("action", ["stop", "restart"])
async def test_stop_restart_container_outlast_request_timeout(
    aresponses: ResponsesMockServer,
    action: str,
) -> None:
    """Test that stopping or restarting a container may take longer than the request timeout."""

    async def slow_handler(request: Request) -> aresponses.Response:  # noqa: ARG001  # pylint: disable=unused-argument
        """Respond after the stop grace period."""
        await asyncio.sleep(0.2)
        return aresponses.Response(status=204)

    aresponses.add("localhost:9000", f"/api/endpoints/1/docker/containers/container_id/{action}", "POST", slow_handler)
    aresponses.add("localhost:9000", f"/api/endpoints/1/docker/containers/container_id/{action}", "POST", slow_handler)

    async with (
        ClientSession() as session,
        Portainer(api_url="http://localhost:9000", api_key="test_api_key", session=session, request_timeout=0.05) as client,
    ):
        method = getattr(client, f"{action}_container")
        assert await method(1, "container_id") is None
        with pytest.raises(PortainerTimeoutError):
            await method(1, "container_id", timeout=timedelta(seconds=0.05))


async def test_pause_container(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test pausing a container."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id/pause",
        "POST",
        aresponses.Response(status=204),
    )
    response = await portainer_client.pause_container(1, "container_id")
    assert response is None


async def test_unpause_container(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test unpausing a container."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id/unpause",
        "POST",
        aresponses.Response(status=204),
    )
    response = await portainer_client.unpause_container(1, "container_id")
    assert response is None


async def test_kill_container(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test killing a container."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id/kill",
        "POST",
        aresponses.Response(status=204),
    )
    response = await portainer_client.kill_container(1, "container_id")
    assert response is None


async def test_delete_container(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test deleting a container."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id",
        "DELETE",
        aresponses.Response(status=204),
    )
    response = await portainer_client.delete_container(1, "container_id")
    assert response is None


async def test_image_recreate(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test recreating an image."""
    received_images: list[list[str]] = []

    async def capturing_handler(request: Request) -> aresponses.Response:
        """Capture the fromImage query params and return the pull progress."""
        received_images.append(request.query.getall("fromImage"))
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text="""
                {"status": "Pulling from adguard/adguardhome", "id": "latest"}
                {"status": "Digest: sha256:09a24f05e110e53e213a340b22e5d3c8cdab12ff9be6775388c71b140255c54c"}
                {"status": "Status: Image is up to date for adguard/adguardhome:latest"}
            """,
        )

    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/create",
        "POST",
        capturing_handler,
    )
    response = await portainer_client.image_recreate(1, "adguard/adguardhome:latest")
    assert isinstance(response, list)
    assert response[0]["status"] == "Pulling from adguard/adguardhome"
    assert received_images == [["adguard/adguardhome:latest"]]


async def test_container_recreate_helper(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test container recreate helper."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("container_inspect.json"),
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/create",
        "POST",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text="""
                {"status": "Pulling from adguard/adguardhome", "id": "latest"}
                {"status": "Digest: sha256:09a24f05e110e53e213a340b22e5d3c8cdab12ff9be6775388c71b140255c54c"}
                {"status": "Status: Image is up to date for adguard/adguardhome:latest"}
            """,
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id/stop",
        "POST",
        aresponses.Response(
            status=204,
            headers={"Content-Type": "application/json"},
            text="",
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/funny_chatelet/start",
        "POST",
        aresponses.Response(
            status=204,
            headers={"Content-Type": "application/json"},
            text="",
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/container_id",
        "DELETE",
        aresponses.Response(status=204),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/create",
        "POST",
        aresponses.Response(
            status=201,
            headers={"Content-Type": "application/json"},
            text='{"Id": "funny_chatelet"}',
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/networks/property1/connect",
        "POST",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text="",
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/networks/property2/connect",
        "POST",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text="",
        ),
    )

    response = await portainer_client.container_recreate_helper(1, "container_id", "adguard/adguardhome:latest")
    assert isinstance(response, DockerContainer)


async def test_container_recreate(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test container recreate."""
    aresponses.add(
        "localhost:9000",
        "/api/docker/1/containers/container_id/recreate",
        "POST",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("container_inspect.json"),
        ),
    )

    response = await portainer_client.container_recreate(1, "container_id")
    assert isinstance(response, DockerContainer)


async def test_get_recent_events(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that get_recent_events returns a list of DockerEvent objects."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/events",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_event.json"),
        ),
    )

    since = datetime(2023, 11, 14, tzinfo=UTC)
    until = datetime(2023, 11, 15, tzinfo=UTC)
    events = await portainer_client.get_recent_events(1, since=since, until=until)

    assert isinstance(events, list)
    assert len(events) == 1
    assert isinstance(events[0], DockerEvent)
    assert events[0].type == "container"
    assert events[0].action == "start"


async def test_get_recent_events_until_defaults_to_now(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that get_recent_events defaults until to the current time."""
    received_params: list[str] = []

    async def capturing_handler(request: Request) -> aresponses.Response:
        """Capture query params and return a single event."""
        received_params.append(str(request.rel_url))
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_event.json"),
        )

    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/events",
        "GET",
        capturing_handler,
    )

    since = datetime(2023, 11, 14, tzinfo=UTC)
    await portainer_client.get_recent_events(1, since=since)

    assert len(received_params) == 1
    assert "since" in received_params[0]
    assert "until" in received_params[0]


async def test_get_events_since_until_params(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that get_events passes since/until as Unix timestamps."""
    received_params: list[str] = []

    async def capturing_handler(request: Request) -> aresponses.Response:
        """Capture query params and return a single event."""
        received_params.append(str(request.rel_url))
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_event.json"),
        )

    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/events",
        "GET",
        capturing_handler,
    )

    since = datetime(2023, 11, 14, tzinfo=UTC)
    until = datetime(2023, 11, 15, tzinfo=UTC)
    async for _ in portainer_client.get_events(1, since=since, until=until):
        pass

    assert len(received_params) == 1
    assert f"since={int(since.timestamp())}" in received_params[0]
    assert f"until={int(until.timestamp())}" in received_params[0]


async def test_get_events_with_filters(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that get_events passes filters as a JSON-encoded query param."""
    received_params: list[str] = []

    async def capturing_handler(request: Request) -> aresponses.Response:
        """Capture query params and return a single event."""
        received_params.append(str(request.rel_url))
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_event.json"),
        )

    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/events",
        "GET",
        capturing_handler,
    )

    filters = {"type": ["container"], "event": ["start", "die"]}
    async for _ in portainer_client.get_events(1, filters=filters):
        pass

    assert len(received_params) == 1
    assert "filters" in received_params[0]
    # The filter values should be URL-encoded in the query string
    assert "container" in received_params[0]


async def test_open_stream_disables_the_session_total_timeout(
    aresponses: ResponsesMockServer,
) -> None:
    """Test that streams opt out of the session's total timeout.

    aiohttp's default ClientTimeout has ``total=300``, which covers reading the
    response body too — so without an explicit per-request timeout every Docker
    event stream would be torn down after five minutes.
    """
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/events",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_event.json"),
        ),
    )

    captured: list[ClientTimeout] = []

    async with ClientSession(timeout=ClientTimeout(total=1)) as session:
        original_request = session.request

        def capturing_request(*args: Any, **kwargs: Any) -> Any:
            captured.append(kwargs["timeout"])
            return original_request(*args, **kwargs)

        async with Portainer(
            api_url="http://localhost:9000",
            api_key="test_api_key",
            session=session,
            stream_timeout=42.0,
        ) as client:
            with patch.object(session, "request", capturing_request):
                async for _ in client.get_events(1):
                    pass

    assert len(captured) == 1
    assert captured[0].total is None
    assert captured[0].connect == 42.0
    assert captured[0].sock_read is None


async def test_open_stream_uses_stream_timeout_not_request_timeout(
    aresponses: ResponsesMockServer,
) -> None:
    """Test that establishing a stream is bounded by stream_timeout."""

    async def slow_handler(request: Request) -> aresponses.Response:  # noqa: ARG001  # pylint: disable=unused-argument
        """Take longer to respond than the stream timeout allows."""
        await asyncio.sleep(0.5)
        return aresponses.Response(status=200, text="{}")

    aresponses.add("localhost:9000", "/api/endpoints/1/docker/events", "GET", slow_handler)

    async with (
        ClientSession() as session,
        Portainer(
            api_url="http://localhost:9000",
            api_key="test_api_key",
            session=session,
            # Deliberately inverted: only stream_timeout should govern here.
            request_timeout=30.0,
            stream_timeout=0.05,
        ) as client,
    ):
        with pytest.raises(PortainerTimeoutError):
            async for _ in client.get_events(1):
                pass


async def test_image_pull(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that image_pull streams the pull events and tracks the progress."""

    async def response_handler(request: Request) -> aresponses.Response:
        """Check the pulled image and return the pull progress."""
        assert request.query["fromImage"] == "nginx:latest"
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("image_pull.ndjson"),
        )

    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/create",
        "POST",
        response_handler,
        match_querystring=False,
    )

    progress = ImagePullProgress()
    percentages = [progress.update(event) async for event in portainer_client.image_pull(1, "nginx:latest")]

    assert percentages == [0.0, 0.0, 0.0, 0.0, 60.0, 90.0, 90.0, 90.0, 95.0, 100.0, 100.0, 100.0]
    assert progress.percentage == 100.0


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        pytest.param("nginx", "nginx:latest", id="untagged"),
        pytest.param("registry:5000/foo", "registry:5000/foo:latest", id="registry_port"),
        pytest.param("nginx:1.27", "nginx:1.27", id="tagged"),
        pytest.param("nginx@sha256:abc123", "nginx@sha256:abc123", id="digest"),
    ],
)
async def test_image_pull_reference(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    image: str,
    expected: str,
) -> None:
    """Test that an untagged image is pulled as latest instead of every tag."""
    received_images: list[list[str]] = []

    async def capturing_handler(request: Request) -> aresponses.Response:
        """Capture the fromImage query params and return the pull progress."""
        received_images.append(request.query.getall("fromImage"))
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("image_pull.ndjson"),
        )

    for _ in range(2):
        aresponses.add(
            "localhost:9000",
            "/api/endpoints/1/docker/images/create",
            "POST",
            capturing_handler,
            match_querystring=False,
        )

    async for _ in portainer_client.image_pull(1, image):
        pass
    await portainer_client.image_recreate(1, image)

    assert received_images == [[expected], [expected]]


async def test_image_pull_error(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that an error in the pull stream raises PortainerImagePullError."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/create",
        "POST",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("image_pull_error.ndjson"),
        ),
        match_querystring=False,
    )

    with pytest.raises(PortainerImagePullError, match="unauthorized: authentication required"):
        async for _ in portainer_client.image_pull(1, "nginx:latest"):
            pass


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        pytest.param(
            [{"status": "Already exists", "id": "a"}, {"status": "Already exists", "id": "b"}],
            0.0,
            id="nothing_to_download",
        ),
        pytest.param(
            [
                {"status": "Pulling fs layer", "id": "a"},
                {"status": "Downloading", "progressDetail": {"current": 10, "total": 0}, "id": "a"},
            ],
            0.0,
            id="unknown_size",
        ),
        pytest.param(
            [
                {"status": "Pulling fs layer", "id": "a"},
                {"status": "Download complete", "id": "a"},
                {"status": "Extracting", "progressDetail": {"current": 3, "units": "s"}, "id": "a"},
            ],
            80.0,
            id="extracting_without_total",
        ),
        pytest.param(
            [
                {"status": "Pulling fs layer", "id": "a"},
                {"status": "Downloading", "progressDetail": {"current": 50, "total": 100}, "id": "a"},
                {"status": "Retrying in 5 seconds", "progressDetail": {}, "id": "a"},
                {"status": "Downloading", "progressDetail": {"current": 10, "total": 100}, "id": "a"},
            ],
            40.0,
            id="never_goes_down",
        ),
    ],
)
def test_image_pull_progress(events: list[dict[str, Any]], expected: float) -> None:
    """Test the image pull progress for edge cases in the pull stream."""
    progress = ImagePullProgress()
    for event in events:
        progress.update(DockerImagePullEvent.from_dict(event))

    assert progress.percentage == expected
