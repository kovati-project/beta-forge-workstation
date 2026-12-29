"""
#361: the activity feed is persisted under the data dir and survives a restart,
bounded by entries and bytes, with one rotated file, and safe to write from
several threads at once.
"""

import json
import threading
from collections import deque

import pytest


@pytest.fixture
def act(lm, monkeypatch, tmp_path):
    """api.activity writing to a fresh file, with an empty feed."""
    from api import activity
    path = tmp_path / "lm" / "activity.jsonl"
    monkeypatch.setattr(activity, "ACTIVITY_LOG_PATH", path)
    monkeypatch.setattr(activity, "activity_log", deque(maxlen=50))
    monkeypatch.setattr(activity, "path", path, raising=False)
    monkeypatch.setattr(activity, "client", lm.client, raising=False)
    return activity


def _lines(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


def test_events_are_written_to_the_data_dir(act):
    act.log_event("loadout", "switched to idle")
    act.log_event("alert", "GPU hot")
    assert [e["detail"] for e in _lines(act.path)] == ["switched to idle", "GPU hot"]
    assert set(_lines(act.path)[0]) == {"ts", "type", "detail"}


def test_feed_survives_a_restart(act):
    for i in range(3):
        act.log_event("t", f"event {i}")
    act.activity_log.clear()                 # what a restart loses
    assert act.load() == 3
    events = act.client.get("/api/activity", params={"n": 10}).json()["events"]
    assert [e["detail"] for e in events] == ["event 2", "event 1", "event 0"]


def test_reload_keeps_only_the_newest_entries(act):
    for i in range(80):
        act.log_event("t", str(i))
    act.load()
    assert len(act.activity_log) == 50
    assert act.activity_log[0]["detail"] == "79" and act.activity_log[-1]["detail"] == "30"


def test_file_rotates_at_the_size_cap_and_keeps_one_old_file(act, monkeypatch):
    monkeypatch.setattr(act, "MAX_BYTES", 4096)
    for i in range(200):
        act.log_event("t", f"event {i:03d} " + "x" * 40)
    rotated = act.path.with_name(act.path.name + ".1")
    assert act.path.stat().st_size <= 4096 and rotated.stat().st_size <= 4096
    assert sorted(p.name for p in act.path.parent.iterdir()
                  if not p.name.endswith(".lock")) == ["activity.jsonl", "activity.jsonl.1"]
    # The newest events are in the current file, the ones before them in .1,
    # and a reload stitches them together in order.
    assert _lines(act.path)[-1]["detail"].startswith("event 199")
    act.load()
    details = [e["detail"][:9] for e in act.activity_log]
    assert details[0] == "event 199"
    assert details == sorted(details, reverse=True)


def test_long_details_are_cut(act):
    act.log_event("t", "y" * 10_000)
    assert len(_lines(act.path)[0]["detail"]) == act.MAX_DETAIL_CHARS


def test_lone_surrogate_does_not_fail_the_caller_or_the_feed(act):
    """A detail with a lone surrogate (a file name decoded with
    surrogateescape, say) raised UnicodeEncodeError out of log_event."""
    act.log_event("t", "bad name \ud800 here")
    act.log_event("t\udcff", "next")
    assert [e["detail"] for e in _lines(act.path)] == ["bad name ? here", "next"]
    r = act.client.get("/api/activity", params={"n": 5})
    assert r.status_code == 200
    assert [e["detail"] for e in r.json()["events"]] == ["next", "bad name ? here"]
    assert r.json()["events"][0]["type"] == "t?"


def test_corrupt_lines_are_skipped(act):
    act.path.parent.mkdir(parents=True)
    act.path.write_text(
        json.dumps({"ts": 1.0, "type": "t", "detail": "good"}) + "\n"
        + '{"ts": 2.0, "type": "t", "det\n'          # cut off by a crash
        + "[1, 2]\n"
        + json.dumps({"ts": "x", "type": "t", "detail": "bad ts"}) + "\n"
        + json.dumps({"ts": 3.0, "type": "t", "detail": "also good", "extra": 1}) + "\n",
        encoding="utf-8")
    assert act.load() == 2
    assert list(act.activity_log) == [{"ts": 3.0, "type": "t", "detail": "also good"},
                                      {"ts": 1.0, "type": "t", "detail": "good"}]


def test_missing_file_loads_an_empty_feed(act):
    act.log_event("t", "only in memory")
    act.path.unlink()
    assert act.load() == 0 and list(act.activity_log) == []


def test_unwritable_data_dir_does_not_fail_the_caller(act, monkeypatch, caplog):
    def refuse(*a, **kw):
        raise PermissionError(13, "Permission denied", "/data/loadout-manager/activity.jsonl")
    monkeypatch.setattr(act, "_append", refuse)
    act.log_event("t", "still shown")
    assert act.activity_log[0]["detail"] == "still shown"
    assert "/data" not in caplog.text


def test_concurrent_writers_do_not_interleave_or_lose_lines(act, monkeypatch):
    monkeypatch.setattr(act, "MAX_BYTES", 1 << 20)
    monkeypatch.setattr(act, "activity_log", deque(maxlen=1000))
    n_threads, per_thread = 8, 50
    barrier = threading.Barrier(n_threads)

    def writer(t):
        barrier.wait()
        for i in range(per_thread):
            act.log_event("t", f"{t}-{i}-" + "z" * 200)

    threads = [threading.Thread(target=writer, args=(t,)) for t in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    lines = _lines(act.path)               # every line parses
    assert len(lines) == n_threads * per_thread
    assert {e["detail"].rsplit("-", 1)[0] for e in lines} == {
        f"{t}-{i}" for t in range(n_threads) for i in range(per_thread)}
    # Memory and file agree on the order (both were updated under one lock).
    assert [e["detail"] for e in act.activity_log] == [e["detail"] for e in reversed(lines)]


def test_concurrent_writers_with_rotation_keep_every_line_whole(act, monkeypatch):
    monkeypatch.setattr(act, "MAX_BYTES", 4096)
    threads = [threading.Thread(target=lambda t=t: [act.log_event("t", f"{t}:{i}")
                                                    for i in range(100)])
               for t in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    rotated = act.path.with_name(act.path.name + ".1")
    for p in (act.path, rotated):
        assert p.stat().st_size <= 4096
        _lines(p)                          # raises if a line was torn


def test_an_event_after_a_cut_off_write_is_not_lost_with_it(act):
    act.log_event("t", "first")
    with open(act.path, "ab") as f:
        f.write(b'{"ts": 1, "type": "t", "det')
    act.log_event("t", "after the crash")
    act.log_event("t", "next")
    assert act.load() == 3
    assert [e["detail"] for e in act.activity_log] == ["next", "after the crash", "first"]
    assert b"\n\n" not in act.path.read_bytes()     # only the cut line gets one


def test_a_line_nested_too_deeply_is_skipped(act):
    """It raised RecursionError at import, so the server did not start."""
    act.path.parent.mkdir(parents=True)
    act.path.write_text("[" * 100_000 + "\n" + '{"ts": 1.0, "type": "t", "detail": "good"}\n')
    assert act.load() == 1


def test_surrogates_and_impossible_times_in_the_file_do_not_break_the_feed(act):
    act.path.parent.mkdir(parents=True)
    act.path.write_text(
        '{"ts": 1.0, "type": "t\\udcff", "detail": "bad \\ud800 here"}\n'
        + "".join(f'{{"ts": {ts}, "type": "t", "detail": "x"}}\n'
                  for ts in ("NaN", "Infinity", "-Infinity", "1e999")))
    assert act.load() == 1
    r = act.client.get("/api/activity")
    assert r.status_code == 200
    assert r.json()["events"] == [{"ts": 1.0, "type": "t?", "detail": "bad ? here"}]
