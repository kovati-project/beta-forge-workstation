"""
POST /api/services/{name}/stop leaves a container its own stop grace period
(compose stop_grace_period) instead of forcing 10 s.

The Docker SDK is a stub here. In docker 7.2 (requirements.txt),
stop(timeout=None) sends no timeout, so the engine applies the container's
StopTimeout, and stop(timeout=n) waits n seconds longer for the engine's answer.
"""

import pytest

from test_service_gates_and_storage_delete import FakeContainer, stop, svc  # noqa: F401


@pytest.mark.parametrize("configured", [None, 30, 60, 120])
def test_stop_does_not_shorten_the_containers_grace_period(svc, configured):
    sent = []

    class Recording(FakeContainer):
        def stop(self, timeout=None):
            sent.append(timeout)
            super().stop()

    container = Recording("mcp-filesystem")
    if configured is not None:
        container.attrs["Config"]["StopTimeout"] = configured
    svc.install(container)

    r = stop(svc.api, "mcp-filesystem")

    assert r.status_code == 200, r.text
    assert sent == [configured]
