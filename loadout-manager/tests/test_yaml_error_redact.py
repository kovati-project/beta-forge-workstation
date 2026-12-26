"""A YAML file that cannot be parsed must not put its content in a log or in a
response: compose files, profiles and the custom loadouts can hold passwords,
and a PyYAML error quotes what it failed on."""

import logging
import shutil
import traceback

import pytest
import yaml

from test_mutating_endpoints import am, GOOD_ROUTE  # noqa: F401

SECRET = "FAKE-SECRET-123"

# name -> (text, the error class it raises). Each quotes SECRET in its own way:
# the source line, an alias, a tag, a constructor's value.
BAD = {
    "unterminated": (f'services:\n  a:\n    environment:\n      PASSWORD: "{SECRET}\n',
                     "ScannerError"),
    "bad-indent": (f'services:\n  a:\n    PASSWORD: "{SECRET}" oops\n', "ParserError"),
    "alias": (f"services:\n  a:\n    PASSWORD: *{SECRET}\n", "ComposerError"),
    "tag": (f"services:\n  a:\n    PASSWORD: !{SECRET} x\n", "ConstructorError"),
    "int": (f"services:\n  a:\n    PASSWORD: !!int {SECRET}\n", "ValueError"),
    "bool": (f"services:\n  a:\n    PASSWORD: !!bool {SECRET}\n", "KeyError"),
}
UNTERMINATED = BAD["unterminated"][0]


def _hidden(*texts):
    for text in texts:
        assert SECRET.lower() not in text.lower()     # !!bool lowers its value


def _clean(caplog, *texts):
    _hidden(caplog.text, *texts)


@pytest.fixture
def compose_dir(lm, monkeypatch, tmp_path):
    """A copy of the managed compose files that a test may break."""
    directory = tmp_path / "compose"
    directory.mkdir()
    for name in lm.main.switch_steps.MANAGED_COMPOSE_FILES:
        shutil.copy(lm.main.secrets_api.COMPOSE_DIR / name, directory / name)
    monkeypatch.setattr(lm.main.secrets_api, "COMPOSE_DIR", directory)
    return directory


def _custom(lm, text=("loadouts:\n  mine:\n    description: d\n"
                      "    services: [comfyui]\n    vram_required_gb: 20\n")):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(text)


@pytest.mark.parametrize("case", BAD)
def test_gpu_gate_scan(lm, monkeypatch, tmp_path, caplog, case):
    from api import services
    text, kind = BAD[case]
    (tmp_path / "compose.bad.yml").write_text(text)
    monkeypatch.setattr(services, "_COMPOSE_DIR", tmp_path)
    with caplog.at_level(logging.DEBUG):
        assert services._compose_gpu_services() == set()
    _clean(caplog)
    assert "GPU gate: cannot read" in caplog.text
    assert f"{kind} in compose.bad.yml" in caplog.text


@pytest.mark.parametrize("case", BAD)
def test_unreadable_custom_loadouts_file(lm, caplog, case):
    text, kind = BAD[case]
    _custom(lm, text)
    with caplog.at_level(logging.DEBUG):
        listed = lm.client.get("/loadouts")
        catalog = lm.client.get("/loadouts/catalog")
    assert listed.status_code == 200 and catalog.status_code == 200
    _clean(caplog, listed.text, catalog.text)
    why = catalog.json()["skipped"]["(custom loadouts file)"]
    assert why.startswith(f"unreadable: {kind} in custom-profiles.yaml")


def test_the_position_is_reported(lm, caplog):
    _custom(lm, f'loadouts:\n  mine:\n    description: "{SECRET}" oops\n')
    r = lm.client.get("/loadouts/catalog")
    assert r.json()["skipped"]["(custom loadouts file)"] == (
        "unreadable: ParserError in custom-profiles.yaml at line 3, column 36")
    _clean(caplog, r.text)


@pytest.mark.parametrize("method, path", [("post", "/loadouts"), ("put", "/loadouts/mine"),
                                          ("delete", "/loadouts/mine")])
def test_write_over_an_unreadable_custom_loadouts_file(lm, caplog, method, path):
    """The traceback logged for the refused write."""
    _custom(lm, UNTERMINATED)
    body = {"name": "mine", "description": "d", "services": ["comfyui"], "vram_required_gb": 20}
    with caplog.at_level(logging.DEBUG):
        r = lm.client.request(method.upper(), path,
                              **({} if method == "delete" else {"json": body}))
    assert r.status_code == 500, r.text
    _clean(caplog, r.text)
    assert "ScannerError in custom-profiles.yaml" in caplog.text


@pytest.mark.parametrize("case", BAD)
def test_custom_loadouts_over_an_unreadable_compose_file(lm, compose_dir, caplog, case):
    text, kind = BAD[case]
    (compose_dir / "compose.studio.yml").write_text(text)
    _custom(lm)
    with caplog.at_level(logging.DEBUG):
        listed = lm.client.get("/loadouts")          # the merge: logged and reported
        catalog = lm.client.get("/loadouts/catalog")  # 503, with a traceback
    assert listed.status_code == 200 and catalog.status_code == 503
    _clean(caplog, listed.text, catalog.text)
    why = lm.main.custom_loadouts.skipped()["(custom loadouts)"]
    assert why.startswith(f"cannot read the compose files: {kind} in compose.studio.yml")
    assert "Cannot read the managed compose files" in caplog.text


def test_switch_with_an_unreadable_compose_file(lm, compose_dir, caplog):
    (compose_dir / "compose.inference.yml").write_text(UNTERMINATED)
    with caplog.at_level(logging.DEBUG):
        r = lm.client.post("/activate/inference-pair-a")
        status = lm.client.get("/status")
        activity = lm.client.get("/api/activity")
    assert status.status_code == 200 and activity.status_code == 200
    _clean(caplog, r.text, status.text, activity.text)
    assert "Cannot plan 'inference-pair-a'" in caplog.text
    assert "ScannerError in compose.inference.yml" in caplog.text


@pytest.mark.parametrize("case", BAD)
def test_loaders_raise_without_the_content(lm, compose_dir, monkeypatch, tmp_path, case):
    """Whoever logs these with a traceback, the server included, gets no content."""
    main = lm.main
    text, kind = BAD[case]
    (compose_dir / "compose.studio.yml").write_text(text)
    profiles = tmp_path / "profiles.yaml"
    profiles.write_text(text)
    monkeypatch.setattr(main, "CONFIG_PATH", profiles)
    calls = [
        lambda: main.switch_steps._start_plan("p", {"compose_files": ["compose.studio.yml"],
                                                    "services": ["a"]}),
        main.load_builtin_profiles,
    ]
    for call in calls:
        with pytest.raises(Exception) as caught:
            call()
        shown = "".join(traceback.format_exception(caught.value))
        _hidden(shown)
        assert f"{kind} in " in shown


@pytest.mark.parametrize("case", BAD)
def test_readers_that_go_on_without_the_file(lm, monkeypatch, tmp_path, caplog, case):
    """These drop an unreadable file. A constructor's ValueError or KeyError that
    one of them does not catch is logged with the value by the server."""
    from api import compose_deps, db_gate, runtime, stack
    text, _ = BAD[case]
    (tmp_path / "compose.bad.yml").write_text(text)
    monkeypatch.setattr(stack.secrets_api, "COMPOSE_DIR", tmp_path)
    monkeypatch.setattr(runtime, "PROFILES_PATH", tmp_path / "compose.bad.yml")
    with caplog.at_level(logging.DEBUG):
        assert compose_deps.deps_flag(tmp_path, "compose.bad.yml", "a") == ["--no-deps"]
        assert db_gate.dependencies(tmp_path, "compose.bad.yml", "a") == []
        assert runtime.compose_catalog() == []
        assert runtime.load_profiles() == {}
        assert stack._compose_project("compose.bad.yml") is None
    _clean(caplog)


def test_vllm_utilization_of_an_unreadable_compose_file(lm, compose_dir, caplog):
    (compose_dir / "compose.studio.yml").write_text(UNTERMINATED)
    profile = {"compose_files": ["compose.studio.yml"], "gpu_assignment": {"a": [0]}}
    with caplog.at_level(logging.DEBUG):
        assert lm.main.activation_gates._vllm_gpu_fractions(profile) == {}
    _clean(caplog)
    assert "ScannerError in compose.studio.yml" in caplog.text


def test_alertmanager_config_that_cannot_be_written_back(am, monkeypatch, caplog):
    def refuse(_config):
        raise yaml.representer.RepresenterError("cannot represent an object", SECRET)

    monkeypatch.setattr(am.operations.receiver_mask, "dump_config", refuse)
    with caplog.at_level(logging.DEBUG):
        r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 422, r.text
    _clean(caplog, r.text)
    assert "RepresenterError" in r.json()["detail"]["message"]
