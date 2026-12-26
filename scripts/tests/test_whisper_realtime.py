#!/usr/bin/env python3
"""Tests for scripts/whisper-realtime.py, the microphone-to-Whisper client.

Standard library only: `pyaudio` and `websockets` are replaced by in-memory
fakes in sys.modules before the script is loaded, so nothing opens a
microphone or a network connection.

Usage: python3 scripts/tests/test_whisper_realtime.py      (exit 0 = all passed)
"""

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "whisper-realtime.py"


class FakeStream:
    def __init__(self):
        self.reads = []
        self.stopped = self.closed = False

    def read(self, n, exception_on_overflow=True):
        self.reads.append((n, exception_on_overflow))
        return b"\x00\x01" * n

    def stop_stream(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakePyAudio:
    """One instance per run; FakePyAudio.last is the latest."""

    open_error = None
    devices = []
    last = None

    def __init__(self):
        self.stream = FakeStream()
        self.open_kwargs = None
        self.terminated = False
        FakePyAudio.last = self

    def open(self, **kw):
        self.open_kwargs = kw
        if FakePyAudio.open_error:
            raise FakePyAudio.open_error
        return self.stream

    def get_device_count(self):
        return len(FakePyAudio.devices)

    def get_device_info_by_index(self, i):
        return FakePyAudio.devices[i]

    def terminate(self):
        self.terminated = True


class FakeWS:
    """Yields the scripted messages, then closes; send() fails once closed.

    A message that is an exception instance is raised instead (the connection
    breaks); send_error makes the next send() raise it.
    """

    def __init__(self, messages, send_error=None):
        self.messages = list(messages)
        self.send_error = send_error
        self.sent = []
        self.closed = False

    async def send(self, data):
        if self.closed:
            raise ConnectionError("connection closed")
        if self.send_error:
            raise self.send_error
        self.sent.append(data)

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0.02)   # let send_audio run in between
        if not self.messages:
            self.closed = True
            raise StopAsyncIteration
        msg = self.messages.pop(0)
        if isinstance(msg, BaseException):
            self.closed = True
            raise msg
        return msg


class FakeConnect:
    def __init__(self, ws, error):
        self.ws, self.error = ws, error

    async def __aenter__(self):
        if self.error:
            raise self.error
        return self.ws

    async def __aexit__(self, *exc):
        self.ws.closed = True
        return False


def fake_modules(state):
    pa = types.ModuleType("pyaudio")
    pa.paInt16 = 8
    pa.PyAudio = FakePyAudio
    ws = types.ModuleType("websockets")

    def connect(url, **kw):
        state["url"], state["kw"] = url, kw
        state["ws"] = FakeWS(state.get("messages", []), state.get("send_error"))
        return FakeConnect(state["ws"], state.get("connect_error"))

    ws.connect = connect
    return {"pyaudio": pa, "websockets": ws}


def load(state, env=None, modules=None):
    """Load the script as a module with the fakes; returns it."""
    mods = fake_modules(state) if modules is None else modules
    spec = importlib.util.spec_from_file_location("whisper_realtime", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, mods), mock.patch.dict(os.environ, env or {}, clear=False):
        if env is None:
            os.environ.pop("WHISPER_WS", None)
        spec.loader.exec_module(mod)
    mod.fake_modules = mods
    return mod


def run_main(mod):
    """Run main() with the fakes still imported; returns (exit code, stdout)."""
    out = io.StringIO()
    code = None
    with contextlib.redirect_stdout(out), mock.patch.dict(sys.modules, mod.fake_modules):
        try:
            mod.main()
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


def partial(text):
    return json.dumps({"result": [{"partial": text}]})


def final(text):
    return json.dumps({"result": [{"result": text}], "result_final": True})


class WhisperRealtime(unittest.TestCase):
    def setUp(self):
        FakePyAudio.open_error = None
        FakePyAudio.devices = []
        FakePyAudio.last = None
        self.state = {}

    def test_default_url_goes_through_the_tunnel(self):
        mod = load(self.state)
        self.assertEqual(mod.WHISPER_WS, "ws://127.0.0.1:9099/v1/audio/transcriptions/realtime")

    def test_whisper_ws_overrides_the_url(self):
        mod = load(self.state, env={"WHISPER_WS": "ws://localhost:1/x"})
        self.state["messages"] = []
        code, out = run_main(mod)
        self.assertEqual(self.state["url"], "ws://localhost:1/x")
        self.assertIn("Whisper endpoint: ws://localhost:1/x", out)

    def test_success_prints_partials_and_finals(self):
        mod = load(self.state)
        self.state["messages"] = [partial("hel"), final("hello"), partial("wor"), final("world")]
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("Connected to Whisper WebSocket", out)
        self.assertIn("[partial] hel", out)
        self.assertIn("[final] hello", out)
        self.assertIn("Full text: hello world", out)
        self.assertIn("Audio stream closed", out)
        # 16 kHz mono 16-bit from the first input device, binary subprotocol
        kw = FakePyAudio.last.open_kwargs
        self.assertEqual((kw["rate"], kw["channels"], kw["format"], kw["input"]), (16000, 1, 8, True))
        self.assertEqual(self.state["kw"]["subprotocols"], ["whisper-binary"])
        # audio was streamed in CHUNK_SIZE reads that never raise on overflow
        ws = self.state["ws"]
        self.assertTrue(ws.sent)
        self.assertEqual(len(ws.sent[0]), 2 * mod.CHUNK_SIZE)
        self.assertEqual(FakePyAudio.last.stream.reads[0], (mod.CHUNK_SIZE, False))
        # and everything was released
        self.assertTrue(FakePyAudio.last.stream.stopped)
        self.assertTrue(FakePyAudio.last.stream.closed)
        self.assertTrue(FakePyAudio.last.terminated)

    def test_a_clean_close_is_not_reported_as_an_error(self):
        mod = load(self.state)
        self.state["messages"] = [final("bye")]
        code, out = run_main(mod)
        self.assertEqual(code, 0)
        self.assertNotIn("ERROR", out)

    def test_a_connection_lost_while_receiving_fails(self):
        mod = load(self.state)
        self.state["messages"] = [final("hello"), ConnectionResetError("connection lost")]
        code, out = run_main(mod)
        self.assertIn("[final] hello", out)
        self.assertIn("ERROR in receive_transcriptions: connection lost", out)
        self.assertEqual(code, 1, "a stream that broke must not exit 0")
        self.assertIn("Audio stream closed", out)

    def test_a_failed_send_fails(self):
        mod = load(self.state)
        self.state["messages"] = [partial("a"), final("b")]
        self.state["send_error"] = ConnectionResetError("broken pipe")
        code, out = run_main(mod)
        self.assertIn("ERROR in send_audio: broken pipe", out)
        self.assertEqual(code, 1)

    def test_an_empty_final_prints_nothing(self):
        mod = load(self.state)
        self.state["messages"] = [final("")]
        code, out = run_main(mod)
        self.assertEqual(code, 0)
        self.assertNotIn("[final]", out)

    def test_a_bad_message_is_reported_and_the_stream_goes_on(self):
        mod = load(self.state)
        self.state["messages"] = ["not json", final("after")]
        code, out = run_main(mod)
        self.assertIn("ERROR: Could not parse message: not json", out)
        self.assertIn("[final] after", out)
        self.assertEqual(code, 0)

    def test_connection_refused_explains_the_tunnel_and_fails(self):
        mod = load(self.state)
        self.state["connect_error"] = ConnectionRefusedError(111, "refused")
        code, out = run_main(mod)
        self.assertIn("ERROR: Could not connect to Whisper WebSocket at ws://127.0.0.1:9099", out)
        self.assertIn("SSH tunnel", out)
        self.assertIn("docker ps --filter name=whisper", out)
        self.assertEqual(code, 1, "a failed connection must not exit 0")
        self.assertTrue(FakePyAudio.last.terminated, "the audio device is released")

    def test_another_connection_error_fails(self):
        mod = load(self.state)
        self.state["connect_error"] = OSError("handshake rejected")
        code, out = run_main(mod)
        self.assertIn("ERROR: handshake rejected", out)
        self.assertEqual(code, 1)
        self.assertIn("Audio stream closed", out)

    def test_no_microphone_lists_input_devices_and_fails(self):
        mod = load(self.state)
        FakePyAudio.open_error = OSError("Invalid input device")
        FakePyAudio.devices = [
            {"name": "Speakers", "maxInputChannels": 0},
            {"name": "USB Mic", "maxInputChannels": 1},
        ]
        code, out = run_main(mod)
        self.assertEqual(code, 1)
        self.assertIn("ERROR: Could not open audio device: Invalid input device", out)
        self.assertIn("  1: USB Mic", out)
        self.assertNotIn("Speakers", out)
        self.assertNotIn("url", self.state, "no connection is attempted without a microphone")

    def test_ctrl_c_exits_0(self):
        mod = load(self.state)

        def interrupted(coro):
            coro.close()
            raise KeyboardInterrupt

        with mock.patch.object(mod.asyncio, "run", interrupted):
            code, out = run_main(mod)
        self.assertEqual(code, 0)
        self.assertIn("Exiting...", out)

    def test_an_unexpected_error_is_fatal(self):
        mod = load(self.state)

        def broken(coro):
            coro.close()
            raise RuntimeError("boom")

        with mock.patch.object(mod.asyncio, "run", broken):
            code, out = run_main(mod)
        self.assertEqual(code, 1)
        self.assertIn("FATAL ERROR: boom", out)

    def test_missing_modules_say_how_to_install(self):
        for missing in ("pyaudio", "websockets"):
            with self.subTest(missing=missing):
                mods = fake_modules(self.state)
                mods[missing] = None      # import raises ImportError
                out = io.StringIO()
                with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
                    load(self.state, modules=mods)
                self.assertEqual(cm.exception.code, 1)
                self.assertIn(f"ERROR: {missing} not installed", out.getvalue())
                self.assertIn("pip3 install websockets pyaudio", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
