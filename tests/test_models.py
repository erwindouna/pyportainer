"""Test the models of the Portainer API."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from aiohttp.web import BaseRequest, Response
from aresponses import ResponsesMockServer
from freezegun import freeze_time
from syrupy.assertion import SnapshotAssertion

from pyportainer.models.docker import DockerSystemDF
from tests import load_fixtures

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pyportainer import Portainer
    from pyportainer.models.portainer import Endpoint


def _capture_query(captured: dict[str, Any], fixture: str) -> Callable[[BaseRequest], Awaitable[Response]]:
    """Return an aresponses handler that records the query string."""

    async def handler(request: BaseRequest) -> Response:
        captured["query"] = dict(request.query)
        return Response(status=200, content_type="application/json", text=load_fixtures(fixture))

    return handler


async def test_portainer_endpoints(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer endpoints."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("endpoints.json"),
        ),
    )

    endpoints: list[Endpoint] = await portainer_client.get_endpoints()
    assert endpoints == snapshot


async def test_portainer_containers(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer containers."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("containers.json"),
        ),
    )

    containers = await portainer_client.get_containers(1)
    assert containers == snapshot


async def test_portainer_container_inspect(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer container inspect."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/test_container/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("container_inspect.json"),
        ),
    )

    container = await portainer_client.inspect_container(1, "test_container")
    assert container == snapshot


async def test_portainer_container_inspect_empty_health_status(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test an empty health status, as sent by Podman, parses as no status."""
    data = json.loads(load_fixtures("container_inspect.json"))
    data["State"]["Health"] = {"FailingStreak": 0, "Log": None, "Status": ""}
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/test_container/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=json.dumps(data),
        ),
    )

    container = await portainer_client.inspect_container(1, "test_container")
    assert container.state is not None
    assert container.state.health is not None
    assert container.state.health.status is None


async def test_portainer_docker_version(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer Docker version."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/version",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_version.json"),
        ),
    )

    docker_version = await portainer_client.docker_version(endpoint_id=1)
    assert docker_version == snapshot


async def test_portainer_docker_info(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer Docker info."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/info",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_info.json"),
        ),
    )

    docker_info = await portainer_client.docker_info(endpoint_id=1)
    assert docker_info == snapshot


async def test_portainer_system_status(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer system status."""
    aresponses.add(
        "localhost:9000",
        "/api/system/status",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("portainer_system_status.json"),
        ),
    )

    system_status = await portainer_client.portainer_system_status()
    assert system_status == snapshot


@pytest.mark.parametrize(
    "fixture",
    [
        pytest.param("portainer_system_version.json", id="update_available"),
        pytest.param("portainer_system_version_up_to_date.json", id="up_to_date"),
    ],
)
async def test_portainer_system_version(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
    fixture: str,
) -> None:
    """Test the Portainer system version."""
    aresponses.add(
        "localhost:9000",
        "/api/system/version",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures(fixture),
        ),
    )

    system_version = await portainer_client.portainer_system_version()
    assert system_version == snapshot


async def test_portainer_container_stats(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer container stats."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/test_container/stats",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("container_stats.json"),
        ),
    )

    container_stats = await portainer_client.container_stats(1, "test_container")
    assert container_stats == snapshot


async def test_portainer_container_stats_text_plain(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test container stats sent as text/plain, as Podman does."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/test_container/stats",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "text/plain; charset=utf-8"},
            text=load_fixtures("container_stats_podman.json"),
        ),
    )

    container_stats = await portainer_client.container_stats(1, "test_container")
    assert container_stats == snapshot


async def test_portainer_images(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer images."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/distribution/image_id/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("image_information.json"),
        ),
    )

    images = await portainer_client.get_image_information(endpoint_id=1, image_id="image_id")
    assert images == snapshot


async def test_portainer_local_images(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer local images."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/image_id/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("local_image_information.json"),
        ),
    )

    local_images = await portainer_client.get_image(endpoint_id=1, image_id="image_id")
    assert local_images == snapshot


async def test_portainer_images_prune(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer prune images."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/prune",
        "POST",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_image_prune.json"),
        ),
    )

    prune_response = await portainer_client.images_prune(
        endpoint_id=1,
        dangling=True,
        until=timedelta(hours=1),
    )
    assert prune_response == snapshot


@freeze_time("2025-01-01 12:00:00+00:00")
@pytest.mark.parametrize(
    ("kwargs", "expected_filters"),
    [
        pytest.param(
            {"dangling": True, "until": None},
            {"dangling": ["true"]},
            id="dangling",
        ),
        pytest.param(
            {"dangling": False, "until": timedelta(hours=1)},
            {"dangling": ["false"], "until": ["1735729200"]},
            id="all_until",
        ),
    ],
)
async def test_portainer_images_prune_filters(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    kwargs: dict[str, Any],
    expected_filters: dict[str, list[str]],
) -> None:
    """Test the prune options are sent as Docker filters."""
    captured: dict[str, Any] = {}
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/prune",
        "POST",
        _capture_query(captured, "docker_image_prune.json"),
        match_querystring=False,
    )

    await portainer_client.images_prune(endpoint_id=1, **kwargs)

    assert captured["query"].keys() == {"filters"}
    assert json.loads(captured["query"]["filters"]) == expected_filters


async def test_portainer_system_df(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer system df."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/system/df",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_system_df.json"),
        ),
    )

    system_df = await portainer_client.docker_system_df(endpoint_id=1)
    assert system_df == snapshot


async def test_portainer_system_df_legacy(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test that the system df of Docker API versions before 1.52 is summarized like newer versions do."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/system/df",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("docker_system_df_legacy.json"),
        ),
    )

    system_df = await portainer_client.docker_system_df(endpoint_id=1)
    assert system_df == DockerSystemDF.from_json(load_fixtures("docker_system_df.json"))


async def test_container_image_status_update_available(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    snapshot: SnapshotAssertion,
) -> None:
    """Test container_image_status when the registry digest differs from the local digest."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/distribution/nginx:latest/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("image_information.json"),
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/nginx:latest/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("local_image_information.json"),
        ),
    )

    status = await portainer_client.container_image_status(endpoint_id=1, image="nginx:latest")
    assert status == snapshot


async def test_container_image_status_up_to_date(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    snapshot: SnapshotAssertion,
) -> None:
    """Test container_image_status when the registry digest matches the local digest."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/distribution/nginx:latest/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("image_information_up_to_date.json"),
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/nginx:latest/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("local_image_information.json"),
        ),
    )

    status = await portainer_client.container_image_status(endpoint_id=1, image="nginx:latest")
    assert status == snapshot


async def test_container_image_status_no_registry_access(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a local-only image returns a neutral status when registry lookup fails."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/distribution/nginx:latest/json",
        "GET",
        aresponses.Response(status=403),
        repeat=aresponses.INFINITY,
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/images/nginx:latest/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=json.dumps(
                {
                    "Id": f"sha256:{'a' * 64}",
                    "RepoTags": ["nginx:latest"],
                    "RepoDigests": [],
                },
            ),
        ),
    )

    status = await portainer_client.container_image_status(endpoint_id=1, image="nginx:latest")
    assert status == snapshot


async def test_container_image_status_local_image(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
) -> None:
    """Test container_image_status compares the registry reference with a separate local image."""
    local_image = "sha256:2222222222222222222222222222222222222222222222222222222222222222"
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/distribution/nginx:latest/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("image_information.json"),
        ),
    )
    aresponses.add(
        "localhost:9000",
        f"/api/endpoints/1/docker/images/{local_image}/json",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("local_image_information.json"),
        ),
    )

    status = await portainer_client.container_image_status(endpoint_id=1, image="nginx:latest", local_image=local_image)

    assert status.update_available is True
    assert status.local_digest == "sha256:afcc7f1ac1b49db317a7196c902e61c6c3c4607d63599ee1a82d702d249a0ccb"
    assert status.registry_digest == "sha256:c0537ff6a5218ef531ece93d4984efc99bbf3f7497c0a7726c88e2bb7584dc96"
    aresponses.assert_no_unused_routes()
    aresponses.assert_all_requests_matched()


async def test_portainer_volumes(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer volumes."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/volumes",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("volumes.json"),
        ),
    )

    volumes = await portainer_client.get_volumes(1)
    assert volumes == snapshot


@pytest.mark.parametrize(
    ("kwargs", "expected_query"),
    [
        pytest.param({}, {}, id="anonymous"),
        pytest.param({"all_volumes": True}, {"filters": '{"all": ["true"]}'}, id="all"),
    ],
)
async def test_portainer_volumes_prune_filters(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    kwargs: dict[str, Any],
    expected_query: dict[str, str],
) -> None:
    """Test the prune options are sent as Docker filters."""
    captured: dict[str, Any] = {}
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/volumes/prune",
        "POST",
        _capture_query(captured, "volumes_prune.json"),
        match_querystring=False,
    )

    await portainer_client.prune_volumes(1, **kwargs)

    assert captured["query"] == expected_query


async def test_portainer_prune_build_cache(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test pruning the build cache."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/build/prune",
        "POST",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("build_cache_prune.json"),
        ),
    )

    prune_response = await portainer_client.prune_build_cache(1)
    assert prune_response == snapshot


@freeze_time("2025-01-01 12:00:00+00:00")
@pytest.mark.parametrize(
    ("kwargs", "expected_query"),
    [
        pytest.param({}, {}, id="dangling"),
        pytest.param({"all_cache": True}, {"all": "true"}, id="all"),
        pytest.param({"until": timedelta(hours=24)}, {"filters": '{"until": ["1735646400"]}'}, id="until"),
    ],
)
async def test_portainer_prune_build_cache_filters(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    kwargs: dict[str, Any],
    expected_query: dict[str, str],
) -> None:
    """Test the prune options are sent to Docker."""
    captured: dict[str, Any] = {}
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/build/prune",
        "POST",
        _capture_query(captured, "build_cache_prune.json"),
        match_querystring=False,
    )

    await portainer_client.prune_build_cache(1, **kwargs)

    assert captured["query"] == expected_query


async def test_portainer_prune_networks(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test pruning networks."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/networks/prune",
        "POST",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("networks_prune.json"),
        ),
    )

    prune_response = await portainer_client.prune_networks(1)
    assert prune_response == snapshot


@freeze_time("2025-01-01 12:00:00+00:00")
@pytest.mark.parametrize(
    ("kwargs", "expected_query"),
    [
        pytest.param({}, {}, id="default"),
        pytest.param({"until": timedelta(hours=24)}, {"filters": '{"until": ["1735646400"]}'}, id="until"),
    ],
)
async def test_portainer_prune_networks_filters(
    aresponses: ResponsesMockServer,
    portainer_client: Portainer,
    kwargs: dict[str, Any],
    expected_query: dict[str, str],
) -> None:
    """Test the prune options are sent to Docker."""
    captured: dict[str, Any] = {}
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/networks/prune",
        "POST",
        _capture_query(captured, "networks_prune.json"),
        match_querystring=False,
    )

    await portainer_client.prune_networks(1, **kwargs)

    assert captured["query"] == expected_query


async def test_portainer_volume_inspect(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer volume inspect."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/volumes/tardis",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("volume_inspect.json"),
        ),
    )

    volume = await portainer_client.inspect_volume(1, "tardis")
    assert volume == snapshot


async def test_get_container_cpu_usage(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
) -> None:
    """Test the Portainer get_container_cpu_usage."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/test_container/stats",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures("container_stats.json"),
        ),
    )

    cpu_usage = await portainer_client.get_container_cpu_usage(endpoint_id=1, container_id="test_container")
    assert cpu_usage == snapshot


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("container_stats.json", "container_stats_2.json", id="cgroup_v1"),
        pytest.param("container_stats_cgroupv2.json", "container_stats_cgroupv2_2.json", id="cgroup_v2"),
    ],
)
async def test_get_container_cpu_usage_with_percentage(
    aresponses: ResponsesMockServer,
    snapshot: SnapshotAssertion,
    portainer_client: Portainer,
    first: str,
    second: str,
) -> None:
    """Test that CPU percentages are calculated correctly on the second call."""
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/test_container/stats",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures(first),
        ),
    )
    aresponses.add(
        "localhost:9000",
        "/api/endpoints/1/docker/containers/test_container/stats",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixtures(second),
        ),
    )

    with freeze_time("2015-01-08T22:57:31Z"):
        await portainer_client.get_container_cpu_usage(endpoint_id=1, container_id="test_container")

    with freeze_time("2015-01-08T22:57:32Z"):
        cpu_usage = await portainer_client.get_container_cpu_usage(endpoint_id=1, container_id="test_container")

    assert cpu_usage == snapshot
