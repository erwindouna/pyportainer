"""Background image update watcher."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from pyportainer.exceptions import PortainerAuthenticationError, PortainerConnectionError, PortainerError, PortainerTimeoutError

if TYPE_CHECKING:
    from pyportainer.models.docker import DockerContainer, PortainerImageUpdateStatus
    from pyportainer.pyportainer import Portainer


_LOGGER = logging.getLogger(__name__)

_IMAGE_ID = re.compile(r"(sha256:)?[0-9a-f]{64}")

WatcherCallback = Callable[["PortainerImageWatcherResult"], Awaitable[None] | None]


@dataclass(frozen=True)
class PortainerImageWatcherResult:
    """Represents the status of an image watcher."""

    endpoint_id: int | None = None
    container_id: str | None = None
    status: PortainerImageUpdateStatus | None = None


class PortainerImageWatcher:
    """Periodically checks all containers on an endpoint for image updates.

    Results are stored and accessible via the `results` property after each check.
    """

    def __init__(
        self,
        portainer: Portainer,
        endpoint_id: int | None = None,
        interval: timedelta = timedelta(hours=12),
        *,
        debug: bool = False,
    ) -> None:
        """Initialize the PortainerImageWatcher.

        Args:
        ----
            portainer: An authenticated Portainer client instance.
            endpoint_id: The ID of the endpoint whose containers to monitor. If None, all endpoints are monitored.
            interval: How often to poll for updates. Defaults to 12 hours.
            debug: Raise this logger's level to DEBUG. Logging is otherwise left
                entirely to the application; the level configured by the caller
                is never lowered or overwritten.

        """
        self._portainer = portainer
        self._endpoint_id = endpoint_id
        self._interval = interval
        self._results: dict[tuple[int, str], PortainerImageWatcherResult] = {}
        self._task: asyncio.Task[None] | None = None
        self._check_task: asyncio.Task[None] | None = None
        self._wakeup = asyncio.Event()
        self._last_check: float | None = None
        self._callbacks: list[WatcherCallback] = []

        if debug:
            _LOGGER.setLevel(logging.DEBUG)

    @property
    def interval(self) -> timedelta:
        """Polling interval."""
        return self._interval

    @interval.setter
    def interval(self, value: timedelta) -> None:
        """Update the polling interval. Takes effect after the next check."""
        self._interval = value

    @property
    def last_check(self) -> float | None:
        """Timestamp of the last completed check, or None if no checks have completed yet."""
        return self._last_check

    @property
    def results(self) -> dict[tuple[int, str], PortainerImageWatcherResult]:
        """Latest update status as of the last check."""
        return self._results.copy()

    def start(self) -> None:
        """Start the background polling loop.

        The first check runs immediately; subsequent checks run after each interval.
        Must be called from within a running asyncio event loop.
        """
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    def stop(self) -> None:
        """Cancel the background polling loop and any check in progress."""
        if self._task and not self._task.done():
            self._task.cancel()
        if self._check_task and not self._check_task.done():
            self._check_task.cancel()

    async def check_now(self) -> None:
        """Check all containers for image updates right away.

        If a check is already running, this waits for that check instead of
        starting a second one. When the background loop is running, the next
        automatic check is scheduled one interval after this check. Works
        without calling `start()` first.

        Raises
        ------
            PortainerError: The check could not run, for example because the
                endpoints could not be fetched. Failures for single endpoints or
                images are logged and skipped, as in the background loop.

        """
        await self._check()
        self._wakeup.set()

    async def _check(self) -> None:
        """Run a check, or join the one already in progress."""
        if self._check_task is None or self._check_task.done():
            self._check_task = asyncio.create_task(self._check_and_record())
        await asyncio.shield(self._check_task)

    async def _check_and_record(self) -> None:
        """Run a full check and record when it finished."""
        try:
            await self._check_all()
        finally:
            self._last_check = time.time()

    def register_callback(self, callback: WatcherCallback) -> None:
        """Register a callback to be invoked for every result after each poll cycle.

        Both synchronous and async callables are supported. The callback receives a
        single :class:`PortainerImageWatcherResult` argument. Each unique callable
        is only registered once; duplicate registrations are silently ignored.

        Args:
        ----
            callback: A sync or async callable that accepts a
                :class:`PortainerImageWatcherResult`.

        """
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def unregister_callback(self, callback: WatcherCallback) -> None:
        """Remove a previously registered callback.

        Args:
        ----
            callback: The callable to remove. Raises :exc:`ValueError` if it was not registered.

        """
        self._callbacks.remove(callback)

    async def _fire_callbacks(self, result: PortainerImageWatcherResult) -> None:
        """Invoke all registered callbacks for a single result.

        Exceptions raised by individual callbacks are logged but not blocking.
        """
        for callback in list(self._callbacks):
            try:
                ret = callback(result)
                if asyncio.iscoroutine(ret):
                    await ret
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Callback raised an exception for container %s", result.container_id)

    async def _run(self) -> None:
        """Loop that checks immediately, then waits for the interval, then repeats.

        Errors during checks are logged but don't stop the watcher, allowing recovery from transient issues.
        """
        run_check = True
        while True:
            if run_check:
                try:
                    await self._check()
                except PortainerTimeoutError:
                    _LOGGER.exception("Timeout during image check")
                except PortainerConnectionError:
                    _LOGGER.exception("Connection error during image check")
                except PortainerAuthenticationError:
                    _LOGGER.exception("Authentication error during image check")
                except PortainerError:
                    _LOGGER.exception("Error during image check")

            self._wakeup.clear()
            try:
                async with asyncio.timeout(self._interval.total_seconds()):
                    await self._wakeup.wait()
            except TimeoutError:
                run_check = True
            else:
                # check_now() just ran a check, so only restart the interval.
                run_check = False

    async def _check_all(self) -> None:
        """Fetch all containers and check each unique image concurrently.

        Errors for individual images are logged but silently skipped so one
        failing image does not prevent the rest from being checked.
        """
        if self._endpoint_id is not None:
            endpoint_ids: list[int] = [self._endpoint_id]
        else:
            _LOGGER.debug("No endpoint_id specified, fetching all endpoints to check.")
            endpoints = await self._portainer.get_endpoints()
            endpoint_ids = [endpoint.id for endpoint in endpoints]

        fresh: dict[tuple[int, str], PortainerImageWatcherResult] = {}

        for endpoint_id in endpoint_ids:
            try:
                containers = await self._portainer.get_containers(endpoint_id)
            except PortainerError:
                _LOGGER.warning("Failed to fetch containers for endpoint %s, skipping", endpoint_id)
                continue

            image_containers = await self._group_by_image(endpoint_id, containers)

            _LOGGER.debug("Checking %d unique images for endpoint %s...", len(image_containers), endpoint_id)

            statuses = await asyncio.gather(
                *(self._portainer.container_image_status(endpoint_id, image, local_image=local_image) for image, local_image in image_containers),
                return_exceptions=True,
            )
            for ((image, _), container_ids), status in zip(image_containers.items(), statuses, strict=True):
                if isinstance(status, BaseException):
                    _LOGGER.warning("Failed to check image %s on endpoint %s: %s", image, endpoint_id, status)
                    continue
                for container_id in container_ids:
                    fresh[(endpoint_id, container_id)] = PortainerImageWatcherResult(
                        endpoint_id=endpoint_id,
                        container_id=container_id,
                        status=status,
                    )

                    _LOGGER.debug("Checked image %s on endpoint %s for container %s", image, endpoint_id, container_id)

        self._results = fresh

        if self._callbacks and fresh:
            await asyncio.gather(*(self._fire_callbacks(result) for result in fresh.values()))

    async def _group_by_image(
        self,
        endpoint_id: int,
        containers: list[DockerContainer],
    ) -> dict[tuple[str, str | None], list[str]]:
        """Group the IDs of running containers by image reference and local image.

        Docker lists the image ID instead of the reference when the container was
        created from an ID or its tag has since moved to another image. Those
        containers are inspected for the reference they were created with and
        compared against the image ID they run; containers without a registry
        reference are skipped. Other containers have no separate local image.
        """
        image_containers: dict[tuple[str, str | None], list[str]] = defaultdict(list)
        by_id: list[DockerContainer] = []
        for container in containers:
            if not container.image or container.state != "running":
                continue
            if _IMAGE_ID.fullmatch(container.image):
                by_id.append(container)
            else:
                image_containers[container.image, None].append(container.id)

        inspections = await asyncio.gather(
            *(self._portainer.inspect_container(endpoint_id, container.id) for container in by_id),
            return_exceptions=True,
        )
        for container, inspection in zip(by_id, inspections, strict=True):
            if isinstance(inspection, BaseException):
                _LOGGER.debug("Failed to inspect container %s on endpoint %s: %s", container.id, endpoint_id, inspection)
                continue
            image = inspection.config.image if inspection.config else None
            if not image or _IMAGE_ID.fullmatch(image):
                _LOGGER.debug(
                    "Skipping container %s on endpoint %s: image %s has no registry reference",
                    container.id,
                    endpoint_id,
                    image or container.image,
                )
                continue
            image_containers[image, container.image].append(container.id)

        return image_containers
