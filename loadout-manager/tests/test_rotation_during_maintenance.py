"""A secret rotation recreates containers, so it is refused while another
operation holds main._claim_maintenance (an image update, a rollback, a config
update, ...), for one key and for Rotate All."""
import pytest

ENV = "WEBUI_SECRET_KEY=webui-old\n"
URLS = ["/api/secrets/WEBUI_SECRET_KEY/rotate", "/api/secrets/rotate-all"]
HOLDS = [
    "a stack update",
    "a rollback of litellm",
    "a config update (LOG_LEVEL)",
    "restarting grafana",
    "starting whisper",
    "a whisper restart",
]


@pytest.mark.parametrize("url", URLS)
@pytest.mark.parametrize("label", HOLDS)
def test_refused_while_held_and_allowed_after(api, lm, label, url):
    api.env_file.write_text(ENV)
    assert lm.main._claim_maintenance(label)
    r = api.client.post(url)
    assert r.status_code == 409
    assert r.json()["detail"] == {
        "message": f"{label[0].upper()}{label[1:]} is in progress; retry when it finishes",
        "code": "busy",
    }
    assert api.env_file.read_text() == ENV
    assert api.exec.calls == []
    assert lm.state["rotating"] is False

    lm.main._release_maintenance(label)
    r = api.client.post(url)
    assert r.status_code == 200, r.text
    assert api.env_file.read_text() != ENV
    assert lm.state["rotating"] is False
