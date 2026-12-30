"""api/upstream.py: the SSL context that the Monitor page's clients share. The texts are
tested where they are shown: test_container_metrics.py, test_metrics_history.py and
test_traces_api.py."""

import httpx
import pytest


@pytest.mark.parametrize("module,path", [
    ("metrics", "/api/metrics/containers"),
    ("metrics_history", "/api/metrics/system/history"),
    ("traces", "/api/traces"),
])
def test_the_clients_share_one_ssl_context(lm, monkeypatch, module, path):
    import importlib
    from api import traces, upstream
    monkeypatch.setattr(traces, "LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setattr(traces, "LANGFUSE_SECRET_KEY", "sk")
    real, used = httpx.AsyncClient, []

    def factory(**kw):
        used.append(kw.get("verify"))
        return real(transport=httpx.MockTransport(lambda request: httpx.Response(503)), **kw)
    monkeypatch.setattr(importlib.import_module(f"api.{module}").httpx, "AsyncClient", factory)
    assert lm.client.get(path).status_code == 503
    assert used == [upstream.SSL_CONTEXT]


def test_a_certificate_file_that_is_not_there_does_not_stop_the_start(lm, monkeypatch, tmp_path, caplog):
    from api import upstream
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "none.pem"))
    assert upstream._ssl_context() is not None
    assert "SSL_CERT_FILE" in caplog.text
