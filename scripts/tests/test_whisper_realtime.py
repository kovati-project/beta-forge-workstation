#!/usr/bin/env python3
"""Tests for scripts/whisper-realtime.py, the microphone-to-Whisper client.

Standard library only: `pyaudio` and `websockets` are replaced by in-memory
fakes in sys.modules before the script is loaded, so nothing opens a
microphone or a network connection. The fake microphone calls the stream
callback from a thread of its own, as PortAudio does; Ctrl+C is a real SIGINT
raised in this process. An interval timer fails a run that hangs (POSIX only).

Usage: python3 scripts/tests/test_whisper_realtime.py      (exit 0 = all passed)
"""

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import signal
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "whisper-realtime.py"


TICK = 0.002      # seconds between two chunks of the fake microphone
HANG_AFTER = 20   # seconds before a run counts as hung


class Hung(BaseException):
    """Not an Exception: the script must not be able to swallow it."""


class FakeStream:
    """Chunk number i is delivered as the number i, repeated to the chunk size."""

    def __init__(self, kw):
        self.callback = kw.get("stream_callback")
        self.frames = kw["frames_per_buffer"]
        self.delivered = []
        self.started = self.stopped = self.closed = False
        self.quit = threading.Event()
        self.thread = None

    def deliver(self):
        data = (len(self.delivered) + 1).to_bytes(2, "little") * self.frames
        self.delivered.append(data)
        result = self.callback(data, self.frames, {}, 0)
        assert result == (None, 0), result     # (no output, paContinue)

    def run(self):
        limit = FakePyAudio.chunk_limit
        while not self.quit.wait(TICK):
            if limit is None or len(self.delivered) < limit:
                self.deliver()

    def start_stream(self):
        if FakePyAudio.start_error:
            raise FakePyAudio.start_error
        self.started = True
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def is_stopped(self):
        return not self.started or self.stopped

    def stop_stream(self):
        self.quit.set()
        if self.thread:
            self.thread.join(5)
        self.stopped = True
        if FakePyAudio.stop_error:
            raise FakePyAudio.stop_error
        if self.thread and (FakePyAudio.chunk_limit is None or FakePyAudio.flush):
            self.deliver()    # the buffer PortAudio was still working on

    def read(self, n, exception_on_overflow=True):
        """Blocking mode: holds up the caller until "the microphone" has a chunk."""
        time.sleep(2 if FakePyAudio.chunk_limit == 0 else TICK)
        return b"\x00\x01" * n

    def close(self):
        self.closed = True


class FakePyAudio:
    """One instance per run; FakePyAudio.last is the latest."""

    def __init__(self):
        self.stream = None
        self.open_kwargs = None
        self.terminated = False
        FakePyAudio.last = self

    @classmethod
    def reset(cls):
        cls.open_error = cls.start_error = cls.stop_error = None
        cls.chunk_limit = None      # None: the microphone delivers until stopped
        cls.flush = False           # with a limit: one more chunk on stop
        cls.devices = []
        cls.default = None
        cls.last = None

    def open(self, **kw):
        self.open_kwargs = kw
        if FakePyAudio.open_error:
            raise FakePyAudio.open_error
        self.stream = FakeStream(kw)
        if kw.get("start", True) and self.stream.callback:
            self.stream.start_stream()
        return self.stream

    def get_device_count(self):
        return len(FakePyAudio.devices)

    def get_device_info_by_index(self, i):
        return dict(FakePyAudio.devices[i], index=i)

    def get_default_input_device_info(self):
        if FakePyAudio.default is None:
            raise OSError("No Default Input Device Available")
        return self.get_device_info_by_index(FakePyAudio.default)

    def terminate(self):
        self.terminated = True


class FakeWS:
    """Yields the scripted messages once audio has arrived, then closes.

    A message that is an exception instance is raised instead (the connection
    breaks). state keys change that:
      stays_open   do not close until the client does
      send_error   raised by send() once `send_after` chunks were accepted
      send_hangs   send() never returns after `send_after` chunks
      send_delay   seconds every send() takes
      on_send      async hook(ws), run after each accepted chunk
      at_close     messages that arrive while the client is closing
      no_audio     send the messages without waiting for audio
    """

    def __init__(self, state):
        self.state = state
        self.messages = list(state.get("messages", []))
        self.sent = []
        self.closed = False
        self.client_closed = False

    async def send(self, data):
        if self.closed:
            raise ConnectionError("connection closed")
        if len(self.sent) >= self.state.get("send_after", 0):
            if self.state.get("send_error"):
                raise self.state["send_error"]
            if self.state.get("send_hangs"):
                await asyncio.sleep(3600)
        await asyncio.sleep(self.state.get("send_delay", 0))
        self.sent.append(data)
        if self.state.get("on_send"):
            await self.state["on_send"](self)

    async def close(self):
        self.client_closed = True
        self.messages += self.state.get("at_close", [])

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0.02)   # let the sender run in between
        while not (self.sent or self.client_closed or self.state.get("no_audio")):
            await asyncio.sleep(TICK)
        while not self.messages and self.state.get("stays_open") and not self.client_closed:
            await asyncio.sleep(TICK)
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
    pa.paContinue = 0
    pa.PyAudio = FakePyAudio
    ws = types.ModuleType("websockets")

    def connect(url, **kw):
        state["url"], state["kw"] = url, kw
        state["ws"] = FakeWS(state)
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


def run_main(mod, *args):
    """Run main() with the fakes still imported; returns (exit code, stdout)."""
    out = io.StringIO()
    code = None

    def hung(signum, frame):
        raise Hung(f"main() still running after {HANG_AFTER}s:\n{out.getvalue()[-2000:]}")

    previous = signal.signal(signal.SIGALRM, hung)
    signal.setitimer(signal.ITIMER_REAL, HANG_AFTER, 1)
    try:
        with contextlib.redirect_stdout(out), mock.patch.dict(sys.modules, mod.fake_modules), \
                mock.patch.object(sys, "argv", [str(SCRIPT), *args]):
            try:
                mod.main()
            except SystemExit as e:
                code = e.code
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    return code, out.getvalue()


def ctrl_c_after(count, times=1):
    """An on_send hook: Ctrl+C once `count` chunks have been accepted."""
    async def hook(ws):
        if len(ws.sent) == count:
            for _ in range(times):
                signal.raise_signal(signal.SIGINT)
                await asyncio.sleep(0)
    return hook


def partial(text):
    return json.dumps({"result": [{"partial": text}]})


def final(text):
    return json.dumps({"result": [{"result": text}], "result_final": True})


class WhisperRealtime(unittest.TestCase):
    def setUp(self):
        FakePyAudio.reset()
        self.state = {}
        self.sigint = signal.getsignal(signal.SIGINT)

    def tearDown(self):
        self.assertIs(signal.getsignal(signal.SIGINT), self.sigint, "SIGINT handler left behind")
        stream = FakePyAudio.last and FakePyAudio.last.stream
        if stream and stream.thread:
            stream.quit.set()
            stream.thread.join(5)
            self.assertTrue(stream.stopped, "the microphone was never stopped")

    def assert_released(self):
        self.assertTrue(FakePyAudio.last.stream.closed)
        self.assertTrue(FakePyAudio.last.terminated)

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
        # 16 kHz mono 16-bit from the system's default input, binary subprotocol
        kw = FakePyAudio.last.open_kwargs
        self.assertEqual((kw["rate"], kw["channels"], kw["format"], kw["input"]), (16000, 1, 8, True))
        self.assertEqual(self.state["kw"]["subprotocols"], ["whisper-binary"])
        self.assertIsNone(kw.get("input_device_index"))
        # audio was streamed in CHUNK_SIZE chunks, handed over by the stream callback
        ws = self.state["ws"]
        self.assertTrue(ws.sent)
        self.assertEqual(len(ws.sent[0]), 2 * mod.CHUNK_SIZE)
        self.assertEqual(ws.sent, FakePyAudio.last.stream.delivered[:len(ws.sent)])
        self.assertTrue(kw["stream_callback"])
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

    def test_server_messages_are_handled_while_the_microphone_is_silent(self):
        mod = load(self.state)
        FakePyAudio.chunk_limit = 0
        self.state.update(messages=[final("early")], no_audio=True)
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("[final] early", out)

    def test_ctrl_c_sends_everything_captured_and_prints_the_last_words(self):
        mod = load(self.state)
        # the server takes 5 times as long per chunk as the microphone: there is a backlog
        self.state.update(stays_open=True, send_delay=5 * TICK, on_send=ctrl_c_after(10),
                          at_close=[final("last words")])
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        stream = FakePyAudio.last.stream
        self.assertGreater(len(stream.delivered), 11)
        self.assertEqual(self.state["ws"].sent, stream.delivered)
        self.assertIn("Stopping transcription...", out)
        self.assertIn("[final] last words", out)
        self.assertNotIn("ERROR", out)
        self.assertNotIn("WARNING", out)
        self.assertTrue(self.state["ws"].client_closed)
        self.assert_released()

    def test_the_last_buffer_is_sent_even_if_the_sender_is_about_to_finish(self):
        mod = load(self.state)
        FakePyAudio.chunk_limit, FakePyAudio.flush = 1, True

        async def interrupt_and_stay_runnable(ws):
            if len(ws.sent) == 1:
                signal.raise_signal(signal.SIGINT)
                # sleep(0) keeps the sender ahead of anything stop_stream() hands over
                while not FakePyAudio.last.stream.stopped:
                    await asyncio.sleep(0)

        self.state.update(stays_open=True, on_send=interrupt_and_stay_runnable)
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(FakePyAudio.last.stream.delivered), 2)
        self.assertEqual(self.state["ws"].sent, FakePyAudio.last.stream.delivered)

    def test_a_slow_drain_is_not_cut_off_while_it_progresses(self):
        mod = load(self.state)
        mod.SEND_TIMEOUT = 0.3
        self.state.update(stays_open=True, send_delay=0.02, on_send=ctrl_c_after(5))
        FakePyAudio.chunk_limit = 40      # 35 left at 20 ms each: longer than SEND_TIMEOUT
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.state["ws"].sent, FakePyAudio.last.stream.delivered)

    def test_ctrl_c_with_a_stuck_server_gives_up_and_fails(self):
        mod = load(self.state)
        mod.SEND_TIMEOUT = 0.2

        async def interrupt_later(ws):
            if len(ws.sent) == 2:
                asyncio.get_running_loop().call_later(0.05, signal.raise_signal, signal.SIGINT)

        self.state.update(stays_open=True, send_after=2, send_hangs=True, on_send=interrupt_later)
        code, out = run_main(mod)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR: Whisper stopped accepting audio", out)
        self.assertIn("Audio stream closed", out)
        self.assert_released()

    def test_a_second_ctrl_c_quits_at_once(self):
        mod = load(self.state)          # SEND_TIMEOUT stays long
        self.state.update(stays_open=True, send_delay=1, on_send=ctrl_c_after(1, times=2))
        began = time.monotonic()
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("Exiting...", out)
        self.assertLess(time.monotonic() - began, 8)
        self.assert_released()

    def test_a_server_slower_than_the_microphone_loses_the_oldest_audio_and_says_so(self):
        mod = load(self.state)
        mod.QUEUE_SECONDS = 4 * mod.CHUNK_SIZE / mod.SAMPLE_RATE      # room for 4 chunks

        async def stall_then_interrupt(ws):
            if len(ws.sent) == 1:
                while len(FakePyAudio.last.stream.delivered) < 20:
                    await asyncio.sleep(TICK)
                signal.raise_signal(signal.SIGINT)
                while not FakePyAudio.last.stream.stopped:   # nothing more leaves until then
                    await asyncio.sleep(TICK)

        self.state.update(stays_open=True, on_send=stall_then_interrupt)
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        delivered = FakePyAudio.last.stream.delivered
        self.assertEqual(self.state["ws"].sent, delivered[:1] + delivered[-4:])
        self.assertEqual(out.count("WARNING: Whisper is slower than the microphone"), 1)
        seconds = (len(delivered) - 5) * mod.CHUNK_SIZE / mod.SAMPLE_RATE
        self.assertIn(f"WARNING: {seconds:.1f}s of audio was dropped", out)

    def test_a_microphone_that_stops_delivering_fails_after_sending_the_rest(self):
        mod = load(self.state)
        mod.MIC_TIMEOUT = 0.5
        FakePyAudio.chunk_limit = 5
        FakePyAudio.stop_error = OSError("device unavailable")
        self.state.update(stays_open=True, send_delay=0.01)
        code, out = run_main(mod)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR: No audio from the microphone for 0.5s", out)
        self.assertEqual(self.state["ws"].sent, FakePyAudio.last.stream.delivered)
        self.assertEqual(len(self.state["ws"].sent), 5)
        self.assertTrue(self.state["ws"].client_closed)
        self.assertIn("Audio stream closed", out)
        self.assert_released()

    def test_a_failed_send_on_a_connection_that_stays_open_does_not_hang(self):
        mod = load(self.state)
        mod.CLOSE_WAIT = 0.1
        self.state.update(stays_open=True, send_error=ConnectionResetError("broken pipe"))
        code, out = run_main(mod)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR in send_audio: broken pipe", out)
        self.assert_released()

    def test_a_send_that_fails_because_the_server_closed_is_not_an_error(self):
        mod = load(self.state)

        async def server_closes(ws):
            ws.closed = True          # the next send fails, the receiver ends cleanly

        self.state.update(on_send=server_closes, messages=[final("bye")])
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("[final] bye", out)
        self.assertNotIn("ERROR", out)

    def test_the_microphone_starts_only_once_connected(self):
        mod = load(self.state)
        self.state["connect_error"] = OSError("no route")
        run_main(mod)
        self.assertFalse(FakePyAudio.last.stream.started)

    def test_a_microphone_that_does_not_start_fails(self):
        mod = load(self.state)
        FakePyAudio.start_error = OSError("device busy")
        code, out = run_main(mod)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR: device busy", out)
        self.assert_released()

    DEVICES = [
        {"name": "HDA Speakers", "maxInputChannels": 0},
        {"name": "USB Mic", "maxInputChannels": 1},
        {"name": "Webcam Mic", "maxInputChannels": 2},
        {"name": "Mic", "maxInputChannels": 1},
    ]

    def test_device_by_number_or_name(self):
        for wanted, index in (("2", 2), ("usb", 1), ("WEBCAM MIC", 2), ("mic", 3)):
            with self.subTest(wanted=wanted):
                FakePyAudio.reset()
                FakePyAudio.devices = self.DEVICES
                code, out = run_main(load(self.state), "--device", wanted)
                self.assertEqual(code, 0, out)
                self.assertEqual(FakePyAudio.last.open_kwargs["input_device_index"], index)

    def test_a_device_that_cannot_be_used_is_refused(self):
        for wanted, message in (
                ("9", "There is no audio device 9"),
                ("4", "There is no audio device 4"),
                ("0", "Device 0 (HDA Speakers) has no input"),
                ("speakers", "No input device matches 'speakers'"),
                ("", "No input device matches ''"),
                ("-1", "No input device matches '-1'"),
                ("m", "'m' matches more than one input device (1: USB Mic, 2: Webcam Mic, 3: Mic)")):
            with self.subTest(wanted=wanted):
                FakePyAudio.reset()
                FakePyAudio.devices = self.DEVICES
                self.state.clear()
                code, out = run_main(load(self.state), "--device", wanted)
                self.assertEqual(code, 1, out)
                self.assertIn(f"ERROR: Could not open audio device: {message}", out)
                self.assertIn("  1: USB Mic", out)
                self.assertIsNone(FakePyAudio.last.open_kwargs, "nothing is opened")
                self.assertNotIn("url", self.state)
                self.assertTrue(FakePyAudio.last.terminated)

    def test_list_devices_marks_the_default_and_opens_nothing(self):
        FakePyAudio.devices = self.DEVICES
        FakePyAudio.default = 2
        code, out = run_main(load(self.state), "--list-devices")
        self.assertEqual(code, 0, out)
        self.assertIn("  1: USB Mic\n  2: Webcam Mic (default)\n  3: Mic\n", out)
        self.assertNotIn("Speakers", out)
        self.assertIsNone(FakePyAudio.last.open_kwargs)
        self.assertTrue(FakePyAudio.last.terminated)
        self.assertNotIn("url", self.state)

    def test_list_devices_with_no_input_at_all(self):
        FakePyAudio.devices = self.DEVICES[:1]
        code, out = run_main(load(self.state), "--list-devices")
        self.assertEqual(code, 0, out)
        self.assertIn("  none", out)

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
