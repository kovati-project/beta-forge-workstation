#!/usr/bin/env python3
"""Tests for scripts/whisper-realtime.py, the microphone-to-Whisper client.

Standard library only: `pyaudio` and `websockets` are replaced by in-memory
fakes in sys.modules before the script is loaded, so nothing opens a
microphone or a network connection. The fake microphone calls the stream
callback from a thread of its own, as PortAudio does; Ctrl+C is a real SIGINT
raised in this process. An interval timer fails a run that hangs (POSIX only).

The fake connection follows faster-whisper-server 0.5.0, which the script is
written for: each reply is {"text": the whole transcript so far}, the server ends
the session (after silence, or when no more audio arrives) by sending the transcript
once more and closing with code 1000 and no reason, and it sends nothing once the
client has closed. The handshake errors have the class names of websockets 10.4 and
of current versions, which the script tells apart only by their base class. Like websockets, its close() waits for a peer that stopped
reading until the transport is aborted.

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
IDLE = 0.3        # after the microphone stopped: the fake server's "no more audio"


class Hung(BaseException):
    """Not an Exception: the script must not be able to swallow it."""


class InvalidHandshake(Exception):
    """websockets.exceptions: the base of every failed opening handshake."""


class InvalidMessage(InvalidHandshake):
    """No HTTP response (10.4 and current)."""


class InvalidStatusCode(InvalidHandshake):
    """An HTTP answer that is no upgrade, as websockets 10.4 raises it."""


class InvalidStatus(InvalidHandshake):
    """The same, as current websockets raises it."""


class InvalidUpgrade(InvalidHandshake):
    """A 101 answer with wrong headers."""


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
    """Yields the scripted replies once audio has arrived, then ends the session.

    A reply that is an exception instance is raised instead (the connection
    breaks). state keys change that:
      stays_open   end only when the client stopped its microphone and sends nothing more
      never_ends   the server stopped reading: it never ends, and close() blocks
      idle_ends    end after this many seconds without audio, whatever the client does
      at_end       replies sent just before the session ends for want of audio
      send_error   raised by send() once `send_after` chunks were accepted
      send_hangs   send() does not return after `send_after` chunks
      send_delay   seconds every send() takes
      on_send      async hook(ws), run after each accepted chunk
      no_audio     send the replies without waiting for audio
      no_final     close without sending the transcript once more
      close_code, close_reason   of the server's close (1000 and "")
    """

    def __init__(self, state):
        self.state = state
        self.messages = list(state.get("messages", []))
        self.sent = []
        self.closed = False          # the closing handshake is done
        self.aborted = False
        self.client_closed_first = False
        self.stays_open = any(state.get(k) is not None
                              for k in ("stays_open", "never_ends", "idle_ends"))
        self.last_audio = None
        self.transcript = reply("")
        self.flushed = bool(state.get("no_final"))
        self.lost = asyncio.Event()  # the TCP connection is gone
        self.transport = types.SimpleNamespace(abort=self.abort)

    @property
    def close_code(self):
        return self.state.get("close_code", 1000) if self.closed else None

    @property
    def close_reason(self):
        return self.state.get("close_reason", "") if self.closed else None

    def abort(self):
        if not self.aborted:
            self.aborted = True
            asyncio.get_running_loop().call_soon(self.lost.set)   # connection_lost()

    async def wait_closed(self):
        if not self.closed:
            await self.lost.wait()

    async def send(self, data):
        if self.closed or self.aborted:
            raise ConnectionError("connection closed")
        if len(self.sent) >= self.state.get("send_after", 0):
            if self.state.get("send_error"):
                raise self.state["send_error"]
            if self.state.get("send_hangs"):
                await self.lost.wait()
                raise ConnectionError("connection closed")
        await asyncio.sleep(self.state.get("send_delay", 0))
        self.sent.append(data)
        self.last_audio = time.monotonic()
        if self.state.get("on_send"):
            await self.state["on_send"](self)

    async def close(self):
        if self.closed or self.lost.is_set():
            return
        self.client_closed_first = True
        if self.aborted:       # websockets 10.4, before connection_lost()
            raise ConnectionError("sent 1000 (OK); no close frame received")
        if self.state.get("never_ends"):
            await self.lost.wait()
        self.closed = True

    def out_of_audio(self):
        if self.state.get("never_ends") or self.last_audio is None:
            return False
        idle = time.monotonic() - self.last_audio
        if self.state.get("idle_ends"):
            return idle >= self.state["idle_ends"]
        return FakePyAudio.last.stream.stopped and idle >= IDLE

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0.02)   # let the sender run in between
        while not (self.sent or self.closed or self.aborted or self.state.get("no_audio")):
            await asyncio.sleep(TICK)
        while not self.messages and self.stays_open and not (self.closed or self.aborted):
            if self.out_of_audio():
                self.stays_open = False
                self.messages += self.state.get("at_end", [])
            await asyncio.sleep(TICK)
        if self.aborted:
            raise ConnectionError("no close frame received")
        if self.client_closed_first or (not self.messages and self.flushed):
            self.closed = True
            raise StopAsyncIteration
        if not self.messages:
            self.flushed = True
            return self.transcript
        msg = self.messages.pop(0)
        if isinstance(msg, BaseException):
            self.closed = True
            raise msg
        if isinstance(msg, str) and msg.startswith('{"text": "'):
            self.transcript = msg
        return msg


class FakeConnect:
    def __init__(self, ws, error):
        self.ws, self.error = ws, error

    async def __aenter__(self):
        if self.error:
            raise self.error
        return self.ws

    async def __aexit__(self, *exc):
        await self.ws.close()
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
    exceptions = types.ModuleType("websockets.exceptions")
    exceptions.InvalidHandshake = InvalidHandshake
    ws.exceptions = exceptions
    return {"pyaudio": pa, "websockets": ws, "websockets.exceptions": exceptions}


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


def reply(text):
    """What the server sends: the transcript so far, two spaces between words."""
    return json.dumps({"text": "  ".join(text.split())})


def ctrl_c_later(after_chunk, *delays):
    """An on_send hook: Ctrl+C `delays` seconds after that many chunks were accepted."""
    async def hook(ws):
        if len(ws.sent) == after_chunk:
            for delay in delays:
                asyncio.get_running_loop().call_later(delay, signal.raise_signal, signal.SIGINT)

    return hook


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
        self.assertEqual(mod.WHISPER_WS, "ws://127.0.0.1:9099/v1/audio/transcriptions")

    def test_whisper_ws_overrides_the_url(self):
        mod = load(self.state, env={"WHISPER_WS": "ws://localhost:1/x"})
        self.state["messages"] = []
        code, out = run_main(mod)
        self.assertEqual(self.state["url"], "ws://localhost:1/x")
        self.assertIn("Whisper endpoint: ws://localhost:1/x", out)

    def test_success_prints_what_each_reply_adds(self):
        mod = load(self.state)
        self.state["messages"] = [reply("hel lo"), reply("hel lo"), reply("hel lo wor ld")]
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("Connected to Whisper WebSocket", out)
        self.assertIn("\nhel lo\nwor ld\n", out)
        self.assertIn("Full text: hel lo wor ld\n", out)
        self.assertIn("Audio stream closed", out)
        # 16 kHz mono 16-bit from the system's default input
        kw = FakePyAudio.last.open_kwargs
        self.assertEqual((kw["rate"], kw["channels"], kw["format"], kw["input"]), (16000, 1, 8, True))
        self.assertIsNone(kw.get("input_device_index"))
        # the server answers only once its model is loaded
        self.assertGreaterEqual(self.state["kw"]["open_timeout"], 60)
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

    def test_the_server_ending_the_session_is_explained(self):
        mod = load(self.state)
        self.state["messages"] = [reply("bye")]
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("Whisper ended the session: it does that after about 2.5 s without speech", out)
        self.assertNotIn("ERROR", out)

    def test_a_reply_that_changes_earlier_words_is_printed_whole(self):
        mod = load(self.state)
        self.state["messages"] = [reply("one too"), reply("one two three")]
        code, out = run_main(mod)
        self.assertIn("\none too\none two three\n", out)
        self.assertIn("Full text: one two three\n", out)

    def test_a_connection_lost_while_receiving_fails(self):
        mod = load(self.state)
        self.state["messages"] = [reply("hello"), ConnectionResetError("connection lost")]
        code, out = run_main(mod)
        self.assertIn("Full text: hello", out)
        self.assertIn("ERROR in receive_transcriptions: connection lost", out)
        self.assertEqual(code, 1, "a stream that broke must not exit 0")
        self.assertIn("Audio stream closed", out)

    def test_a_failed_send_fails(self):
        mod = load(self.state)
        self.state["messages"] = [reply("a"), reply("a b")]
        self.state["send_error"] = ConnectionResetError("broken pipe")
        code, out = run_main(mod)
        self.assertIn("ERROR in send_audio: broken pipe", out)
        self.assertEqual(code, 1)

    def test_an_empty_reply_prints_nothing(self):
        mod = load(self.state)
        self.state["messages"] = [reply("")]
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("\nNothing was transcribed.", out)
        self.assertNotIn("Full text", out)

    def test_a_bad_message_is_reported_and_the_stream_goes_on(self):
        mod = load(self.state)
        bad = ["not json", '{"other": 1}', '"text"', '{"text": 5}']
        self.state["messages"] = [reply("before"), *bad, reply("after")]
        code, out = run_main(mod)
        for message in bad:
            self.assertIn(f"ERROR: Could not parse message: {message}", out)
        self.assertIn("Full text: after", out)
        self.assertIn("Whisper ended the session", out)
        self.assertEqual(code, 0)

    def session(self, **state):
        """One run against a server behaving as `state` says; returns (exit code, output)."""
        FakePyAudio.reset()
        self.state.clear()
        self.state.update(state)
        code, out = run_main(load(self.state))
        self.assert_released()
        return code, out

    def assert_failed(self, code, out, *said):
        self.assertEqual(code, 1, out)
        for text in said:
            self.assertIn(text, out)
        self.assertNotIn("Whisper ended the session", out)
        self.assertIn("docker logs whisper", out)

    def test_an_error_reply_fails_and_says_what_the_server_said(self):
        for message in ('{"error": "model failed to load"}',
                        '{"error": {"message": "out of memory"}}',
                        '{"detail": "not available"}',
                        '{"type": "error", "message": "busy"}',
                        '{"text": "", "error": "gave up"}'):
            with self.subTest(message=message):
                code, out = self.session(messages=[reply("so far"), message])
                self.assert_failed(code, out, f"ERROR: Whisper reported an error: {message}\n",
                                   "Full text: so far")

    def test_an_error_field_with_nothing_in_it_is_not_an_error(self):
        code, out = self.session(messages=['{"text": "fine", "error": null}'])
        self.assertEqual(code, 0, out)
        self.assertNotIn("ERROR", out)

    def test_what_the_server_said_is_shown_on_one_printable_shortened_line(self):
        raw = '{"error":\n\t"' + "x" * 500 + '"}'
        code, out = self.session(messages=[raw])
        line = next(l for l in out.splitlines() if l.startswith("ERROR"))
        self.assertEqual(line, "ERROR: Whisper reported an error: "
                         + ('{"error": "' + "x" * 500)[:200] + "...")
        self.assertEqual(code, 1)
        for messages, state in ((["\x1b]0;title\x07"], {}),
                                ([], {"close_reason": "\x1b]0;title\x07"}),
                                ([ConnectionResetError("\x1b]0;title\x07")], {})):
            with self.subTest(messages=messages, state=state):
                code, out = self.session(messages=messages, no_final=True, **state)
                self.assert_failed(code, out, "?]0;title?")
                self.assertNotIn("\x1b", out)
        code, out = self.session(messages=[b"\xff\xfe\x00"], no_final=True)
        self.assert_failed(code, out, "ERROR: Could not parse message: ")

    def test_a_close_the_server_does_not_end_a_session_with_fails(self):
        for state, said in (
                ({"close_reason": "model failed to load"},
                 "ERROR: Whisper closed the connection: model failed to load (code 1000)"),
                ({"close_code": 1001},
                 "ERROR: Whisper closed the connection: no reason given (code 1001)")):
            with self.subTest(state=state):
                code, out = self.session(messages=[reply("so far")], **state)
                self.assert_failed(code, out, said, "Full text: so far")

    def test_a_close_without_any_reply_fails(self):
        for state in ({}, {"no_audio": True}):     # after some audio, and before any
            with self.subTest(state=state):
                FakePyAudio.chunk_limit = None
                code, out = self.session(no_final=True, **state)
                self.assert_failed(code, out,
                                   "ERROR: Whisper closed the connection without any reply",
                                   "Nothing was transcribed.")

    def test_a_session_whose_last_reply_cannot_be_read_fails(self):
        for messages in (["not json"], ["not json", "nor this"], [reply("so far"), "not json"]):
            with self.subTest(messages=messages):
                code, out = self.session(messages=messages, no_final=True)
                self.assert_failed(code, out, "ERROR: Could not parse message: not json",
                                   "ERROR: Whisper's last reply could not be read")

    def test_no_http_answer_or_a_wrong_one_explains_the_tunnel_and_says_why(self):
        # through the SSH tunnel, a Whisper that is off accepts and closes: InvalidMessage
        for error in (InvalidMessage("did not receive a valid HTTP response"),
                      ConnectionResetError(104, "Connection reset by peer"),
                      InvalidStatusCode("server rejected WebSocket connection: HTTP 502"),
                      InvalidStatus("server rejected WebSocket connection: HTTP 403"),
                      InvalidUpgrade("missing Connection header")):
            with self.subTest(error=error):
                code, out = self.session(connect_error=error)
                self.assertEqual(code, 1, out)
                self.assertIn("ERROR: Could not connect to Whisper WebSocket at "
                              f"ws://127.0.0.1:9099/v1/audio/transcriptions: {error}\n", out)
                self.assertIn("SSH tunnel", out)
                self.assertIn("docker ps --filter name=whisper", out)

    def test_connection_refused_explains_the_tunnel_and_fails(self):
        mod = load(self.state)
        self.state["connect_error"] = ConnectionRefusedError(111, "refused")
        code, out = run_main(mod)
        self.assertIn("ERROR: Could not connect to Whisper WebSocket at ws://127.0.0.1:9099", out)
        self.assertIn("SSH tunnel", out)
        self.assertIn("docker ps --filter name=whisper", out)
        self.assertEqual(code, 1, "a failed connection must not exit 0")
        self.assertTrue(FakePyAudio.last.terminated, "the audio device is released")

    def test_a_handshake_timeout_says_so(self):
        mod = load(self.state)
        self.state["connect_error"] = asyncio.TimeoutError()   # no text of its own
        code, out = run_main(mod)
        self.assertIn("ERROR: Whisper did not answer within 60s", out)
        self.assertEqual(code, 1)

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
        self.state.update(messages=[reply("early")], no_audio=True)
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("Full text: early", out)

    def test_ctrl_c_sends_everything_captured_and_prints_the_last_words(self):
        mod = load(self.state)
        # the server takes 5 times as long per chunk as the microphone: there is a backlog
        self.state.update(stays_open=True, send_delay=5 * TICK, on_send=ctrl_c_after(10),
                          at_end=[reply("last words")])
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        stream = FakePyAudio.last.stream
        self.assertGreater(len(stream.delivered), 11)
        self.assertEqual(self.state["ws"].sent, stream.delivered)
        self.assertIn("Stopping transcription, waiting for the last words...", out)
        self.assertIn("Full text: last words", out)
        self.assertNotIn("ERROR", out)
        self.assertNotIn("WARNING", out)
        self.assertFalse(self.state["ws"].client_closed_first,
                         "the server cannot send the last words after the client's close")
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

    def run_quickly(self, mod):
        began = time.monotonic()
        code, out = run_main(mod)
        self.assertLess(time.monotonic() - began, 8, out)
        self.assert_released()
        return code, out

    def test_ctrl_c_with_a_server_that_stops_reading_gives_up_and_fails(self):
        mod = load(self.state)
        mod.SEND_TIMEOUT = 0.2
        self.state.update(never_ends=True, send_after=2, send_hangs=True,
                          on_send=ctrl_c_later(2, 0.05))
        code, out = self.run_quickly(mod)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR: Whisper stopped accepting audio", out)
        self.assertIn("Audio stream closed", out)

    def test_ctrl_c_with_a_server_that_never_finishes_gives_up_and_fails(self):
        mod = load(self.state)
        mod.END_TIMEOUT = 0.2
        self.state.update(never_ends=True, messages=[reply("so far")], on_send=ctrl_c_later(5, 0))
        code, out = self.run_quickly(mod)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR: Whisper did not finish within 0.2s; the last words may be missing", out)
        self.assertIn("Full text: so far", out)
        self.assertNotIn("ERROR: sent", out)

    def test_a_second_ctrl_c_quits_while_audio_is_stuck(self):
        mod = load(self.state)          # SEND_TIMEOUT and END_TIMEOUT stay long
        self.state.update(never_ends=True, send_after=2, send_hangs=True,
                          on_send=ctrl_c_later(2, 0.05, 0.1))
        code, out = self.run_quickly(mod)
        self.assertEqual(code, 130, out)
        self.assertIn("Quit before Whisper finished", out)
        self.assertNotIn("ERROR", out)

    def test_a_second_ctrl_c_quits_while_waiting_for_the_last_words(self):
        mod = load(self.state)
        self.state.update(never_ends=True, on_send=ctrl_c_later(5, 0.05, 0.3))
        code, out = self.run_quickly(mod)
        self.assertEqual(code, 130, out)
        self.assertIn("Quit before Whisper finished", out)
        self.assertNotIn("ERROR", out)

    def test_two_ctrl_c_in_a_row_quit(self):
        mod = load(self.state)
        self.state.update(never_ends=True, on_send=ctrl_c_after(3, times=2))
        code, out = self.run_quickly(mod)
        self.assertEqual(code, 130, out)

    def test_a_session_ended_while_audio_is_still_queued_fails(self):
        mod = load(self.state)

        async def interrupt_then_end(ws):
            if len(ws.sent) == 3:
                signal.raise_signal(signal.SIGINT)
                while not FakePyAudio.last.stream.stopped:
                    await asyncio.sleep(TICK)
                ws.closed = True          # silence: the server ends before the rest arrives

        FakePyAudio.flush, FakePyAudio.chunk_limit = True, 3
        self.state.update(stays_open=True, on_send=interrupt_then_end)
        code, out = run_main(mod)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR: Whisper ended the session before all the audio was sent (1 chunks)", out)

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

    def test_a_microphone_that_died_is_reported_when_the_server_ends_the_session(self):
        # the real server gives up after 1 s without audio, before the watchdog does
        mod = load(self.state)
        mod.MIC_GAP = 0.05
        FakePyAudio.chunk_limit = 3
        self.state.update(idle_ends=0.2)
        code, out = run_main(mod)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR: No audio from the microphone (unplugged, or a read error)", out)
        self.assertNotIn("Whisper ended the session", out)
        self.assert_released()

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

        self.state.update(on_send=server_closes, messages=[reply("bye")])
        code, out = run_main(mod)
        self.assertEqual(code, 0, out)
        self.assertIn("Full text: bye", out)
        self.assertIn("Whisper ended the session", out)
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

    def test_a_name_pyaudio_could_not_decode(self):
        devices = [{"name": b"Mikrofon \xfc", "maxInputChannels": 1},
                   {"name": b"Lautspr. \xfc", "maxInputChannels": 0},
                   {"name": "USB Mic", "maxInputChannels": 1}]
        for wanted, index in (("usb", 2), ("mikrofon", 0)):
            with self.subTest(wanted=wanted):
                FakePyAudio.reset()
                FakePyAudio.devices = devices
                code, out = run_main(load(self.state), "--device", wanted)
                self.assertEqual(code, 0, out)
                self.assertEqual(FakePyAudio.last.open_kwargs["input_device_index"], index)
        FakePyAudio.reset()
        FakePyAudio.devices = devices
        code, out = run_main(load(self.state), "--list-devices")
        self.assertIn("  0: Mikrofon \ufffd\n  2: USB Mic\n", out)
        code, out = run_main(load(self.state), "--device", "1")
        self.assertIn("Device 1 (Lautspr. \ufffd) has no input", out)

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
                self.assertIn("sudo apt install python3-pyaudio python3-websockets", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
