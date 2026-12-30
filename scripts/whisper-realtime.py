#!/usr/bin/env python3
"""
Real-time speech-to-text transcription via faster-whisper WebSocket API.
Streams audio input from microphone and displays live transcription.

Written for the server docker/compose.inference.yml deploys, faster-whisper-server
0.5.0: 16 kHz mono 16-bit audio goes to /v1/audio/transcriptions, and every reply
{"text": ...} is the whole transcript so far, of which only the new words are printed.
The server ends the session by itself after about 2.5 s without speech (not in the
first 5 s of audio) or 1 s without audio. The script says so and exits: run it again
to continue.

Anything else that ends a session is an error, shown with what the server said, and exit
status 1: an error reply, a close with a reason or with a code other than 1000, a close
without any reply, a last reply that cannot be read, or a lost connection.

Whisper's port 9099 is bound to the workstation's loopback (#213), so from a client
machine open an SSH tunnel first and the default URL below goes through it:

    ssh -N -L 9099:127.0.0.1:9099 <user>@<workstation>

WHISPER_WS overrides the URL (e.g. when running on the workstation itself). The server
reads options such as ?language=de from it; response_format has to stay json.

The system's default input is used; --list-devices shows the others and --device picks one.
Ctrl+C stops the microphone, sends the audio already captured, waits for the last
words and exits; a second Ctrl+C quits at once, without them (exit status 130).
"""
import argparse
import asyncio
import collections
import contextlib
import json
import os
import signal
import sys

try:
    import pyaudio
    import websockets
    from websockets.exceptions import InvalidHandshake
except ImportError as e:
    print(f"ERROR: {e.name or e} not installed")
    print("Install with: sudo apt install python3-pyaudio python3-websockets")
    sys.exit(1)

WHISPER_WS = os.environ.get("WHISPER_WS", "ws://127.0.0.1:9099/v1/audio/transcriptions")
SAMPLE_RATE = 16000
CHUNK_SIZE = 1024
AUDIO_FORMAT = pyaudio.paInt16
QUEUE_SECONDS = 30   # most audio held back for a server that is slower than the microphone
MIC_TIMEOUT = 5.0    # seconds without audio before the microphone counts as failed
MIC_GAP = 0.5        # no audio for this long when the server ends the session: the microphone failed
SEND_TIMEOUT = 10.0  # while stopping: seconds without progress before giving up
END_TIMEOUT = 15.0   # after the last audio: seconds for the server to send the rest and close
OPEN_TIMEOUT = 60.0  # the server answers only once its model is loaded
CLOSE_WAIT = 1.0     # after a failed send: seconds for the receiver to see a clean close
SHOWN_CHARS = 200    # most of what the server said that is shown
LOG_HINT = "Whisper's log on the workstation may say why: docker logs whisper"


class Microphone:
    """Audio captured by PortAudio's own thread, waiting to be sent.

    The queue is bounded. When the server is slower than the microphone and it
    fills up, the OLDEST chunk is dropped: the transcription stays close to what
    is being said instead of lagging further and further behind (and memory does
    not grow). The loss is reported, not silent.
    """

    def __init__(self, loop):
        self.loop = loop
        self.chunks = collections.deque(maxlen=max(1, int(QUEUE_SECONDS * SAMPLE_RATE / CHUNK_SIZE)))
        self.ready = asyncio.Event()
        self.captured = 0
        self.sent = 0
        self.dropped = 0
        self.heard = loop.time()   # when the latest chunk arrived
        self.finished = False   # no more audio will come

    def callback(self, data, frame_count, time_info, status):
        """Runs on PortAudio's thread: only hand the chunk to the event loop."""
        self.captured += 1
        self.loop.call_soon_threadsafe(self.add, data)
        return (None, pyaudio.paContinue)

    def add(self, data):
        if len(self.chunks) == self.chunks.maxlen:
            if not self.dropped:
                print("\nWARNING: Whisper is slower than the microphone; dropping the oldest audio")
            self.dropped += 1
        self.heard = self.loop.time()
        self.chunks.append(data)   # a full deque discards its oldest item
        self.ready.set()

    def finish(self):
        self.finished = True
        self.ready.set()

    async def send_to(self, ws):
        """Send queued chunks until finish() was called and the queue is empty."""
        while True:
            while self.chunks:
                await ws.send(self.chunks.popleft())
                self.sent += 1
            if self.finished:
                return
            self.ready.clear()
            await self.ready.wait()

    async def stalled(self):
        """Returns when the device has stopped delivering audio (unplugged, read error)."""
        while True:
            before = self.captured
            await asyncio.sleep(MIC_TIMEOUT)
            if self.captured == before:
                return


def shown(said):
    """What the server said, fit to print: one line, printable and not too long."""
    if isinstance(said, bytes):
        said = said.decode(errors="replace")
    line = "".join(c if c.isprintable() else "?" for c in " ".join(str(said).split()))
    return line if len(line) <= SHOWN_CHARS else line[:SHOWN_CHARS] + "..."


def close_fault(code, reason, readable):
    """Why a closed session did not end the way the server ends one, or None.

    faster-whisper-server 0.5.0 sends the whole transcript once more and then closes with
    code 1000 and no reason; when it fails it drops the connection instead. `readable`
    says whether the last reply could be read, None that there was no reply.
    """
    if code != 1000 or reason:
        said = shown(reason) if reason else "no reason given"
        return f"Whisper closed the connection: {said} (code {code})"
    if readable is None:
        return "Whisper closed the connection without any reply"
    if not readable:
        return "Whisper's last reply could not be read, so words may be missing"
    return None


def device_name(info):
    """PyAudio hands out a name it cannot decode as bytes."""
    name = info['name']
    return name.decode(errors="replace") if isinstance(name, bytes) else name


def input_devices(audio):
    """[(index, name)] of the devices that can record."""
    infos = (audio.get_device_info_by_index(i) for i in range(audio.get_device_count()))
    return [(i, device_name(info)) for i, info in enumerate(infos) if info['maxInputChannels'] > 0]


def print_input_devices(audio):
    try:
        default = audio.get_default_input_device_info()['index']
    except OSError:
        default = None
    print("Available input devices:")
    for i, name in input_devices(audio):
        print(f"  {i}: {name}{' (default)' if i == default else ''}")
    if not input_devices(audio):
        print("  none")


def find_device(audio, wanted):
    """Device index for --device: a number, or part of an input device's name.

    Raises ValueError with the message for the user.
    """
    if wanted.isdecimal():
        index = int(wanted)
        if index >= audio.get_device_count():
            raise ValueError(f"There is no audio device {index}")
        info = audio.get_device_info_by_index(index)
        if info['maxInputChannels'] <= 0:
            raise ValueError(f"Device {index} ({device_name(info)}) has no input")
        return index
    needle = wanted.lower()
    matches = [(i, name) for i, name in input_devices(audio) if needle and needle in name.lower()]
    exact = [m for m in matches if m[1].lower() == needle]
    matches = exact or matches
    if not matches:
        raise ValueError(f"No input device matches '{wanted}'")
    if len(matches) > 1:
        found = ", ".join(f"{i}: {name}" for i, name in matches)
        raise ValueError(f"'{wanted}' matches more than one input device ({found}); use the number")
    return matches[0][0]


def stop_microphone(stream):
    """Stop capturing; a device that failed may refuse, which must not stop the cleanup."""
    with contextlib.suppress(OSError):
        if not stream.is_stopped():
            stream.stop_stream()


async def stream_audio(ws, mic, stream, receive):
    """Send the microphone to ws while `receive` reads it, until the session is over.

    Returns the exit status. The connection is gone afterwards.
    """
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    session = asyncio.ensure_future(run_session(ws, mic, stream, receive, stop))
    presses = 0

    def on_sigint(signum, frame):
        nonlocal presses
        presses += 1
        loop.call_soon_threadsafe(stop.set if presses == 1 else session.cancel)

    previous = signal.signal(signal.SIGINT, on_sigint)
    try:
        return await session
    except asyncio.CancelledError:
        if presses < 2:
            raise
        print("\nQuit before Whisper finished: the end of the transcription is missing")
        return 130
    finally:
        # after a Ctrl+C the default handler stays
        signal.signal(signal.SIGINT, signal.default_int_handler if presses else previous)
        # The server is the side that ends a session; where it has not, it is not answering.
        # abort() does not wait, while close() can hang on a server that stopped reading.
        ws.transport.abort()
        await ws.wait_closed()   # with websockets 10.4, a close() before this raises


async def run_session(ws, mic, stream, receive, stop):
    """One session, from starting the microphone until the server ends it or `stop`."""
    tasks = []
    try:
        receiver = asyncio.ensure_future(receive)
        tasks = [receiver]
        stream.start_stream()
        mic.heard = mic.loop.time()
        sender = asyncio.ensure_future(mic.send_to(ws))
        stopper = asyncio.ensure_future(stop.wait())
        watchdog = asyncio.ensure_future(mic.stalled())
        tasks = [receiver, sender, stopper, watchdog]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        if not stop.is_set() and (receiver.done() or sender.done()):
            # The server ended the session, or the connection broke. A send can be the
            # first to notice; after a clean close by the server that is not an error.
            await asyncio.wait([receiver], timeout=CLOSE_WAIT)
            if not receiver.done():
                print(f"ERROR in send_audio: {shown(sender.exception())}")
                return 1
            if not receiver.result():
                return 1
            if mic.loop.time() - mic.heard > MIC_GAP:
                print("\nERROR: No audio from the microphone (unplugged, or a read error)")
                return 1
            print("\nWhisper ended the session: it does that after about 2.5 s without speech "
                  "(not in the first 5 s), or 1 s without audio. Run the script again to continue.")
            return 0

        status = 0                 # Ctrl+C or a dead microphone: send what was captured
        if stop.is_set():
            print("\nStopping transcription, waiting for the last words...")
        else:
            print(f"\nERROR: No audio from the microphone for {MIC_TIMEOUT:g}s "
                  "(unplugged, or a read error)")
            status = 1
        stop_microphone(stream)
        await asyncio.sleep(0)     # let the chunks handed over by the callback arrive
        mic.finish()
        while not (sender.done() or receiver.done()):
            sent = mic.sent
            await asyncio.wait([sender, receiver], timeout=SEND_TIMEOUT,
                               return_when=asyncio.FIRST_COMPLETED)
            if mic.sent == sent and not (sender.done() or receiver.done()):
                print(f"ERROR: Whisper stopped accepting audio; {len(mic.chunks)} chunks not sent")
                return 1

        # Do not close: the server can send nothing after our close frame. With no more audio
        # it waits 1 s, transcribes the rest, sends it and closes.
        await asyncio.wait([receiver], timeout=END_TIMEOUT)
        if not receiver.done():
            print(f"ERROR: Whisper did not finish within {END_TIMEOUT:g}s; "
                  "the last words may be missing")
            return 1
        if not receiver.result():
            return 1
        unsent = mic.captured - mic.sent - mic.dropped
        if unsent:
            print(f"ERROR: Whisper ended the session before all the audio was sent ({unsent} chunks)")
            return 1
        return status
    finally:
        stop_microphone(stream)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if mic.dropped:
            seconds = mic.dropped * CHUNK_SIZE / SAMPLE_RATE
            print(f"WARNING: {seconds:.1f}s of audio was dropped: Whisper was slower than the microphone")


async def transcribe_realtime(device=None):
    """Stream audio from microphone to Whisper and display live transcription.

    `device` is the --device value; None means the system's default input.
    Returns the exit status: 0 when the server ended the session or Ctrl+C stopped
    it, 1 when the device or Whisper could not be used, or either failed during
    the stream (Whisper also by reporting an error or ending the session wrongly),
    130 when a second Ctrl+C did not wait for the rest.
    """
    status = 0

    print("Real-time Transcription")
    print("=" * 60)
    print(f"Whisper endpoint: {WHISPER_WS}")
    print("Sample rate: 16kHz, mono")
    print("Press Ctrl+C to stop. Whisper also ends the session after a pause of about 2.5 s")
    print()
    
    # Initialize audio
    audio = pyaudio.PyAudio()
    mic = Microphone(asyncio.get_running_loop())
    try:
        index = None if device is None else find_device(audio, device)
        stream = audio.open(
            format=AUDIO_FORMAT,
            channels=1,
            rate=SAMPLE_RATE,
            input=True,
            frames_per_buffer=CHUNK_SIZE,
            input_device_index=index,   # None: the system's default input
            stream_callback=mic.callback,
            start=False                 # started once Whisper is connected
        )
    except Exception as e:
        print(f"ERROR: Could not open audio device: {e}")
        print_input_devices(audio)
        audio.terminate()
        sys.exit(1)
    
    # Connect to WebSocket
    try:
        print("Connecting (Whisper loads its model first if it has to)...")
        async with websockets.connect(WHISPER_WS, open_timeout=OPEN_TIMEOUT, close_timeout=2) as ws:
            print("Connected to Whisper WebSocket")
            print("Listening for audio (start speaking within 5 seconds)...")
            print()

            text = ""

            async def receive_transcriptions():
                """Print what each reply adds. True if the session ended as the server ends one."""
                nonlocal text
                readable = None   # could the last reply be read? None: there was no reply
                try:
                    async for message in ws:
                        try:
                            data = json.loads(message)
                            if isinstance(data, dict) and (data.get("error") or data.get("detail")
                                                           or data.get("type") == "error"):
                                print(f"ERROR: Whisper reported an error: {shown(message)}")
                                print(LOG_HINT)
                                return False
                            # the server puts two spaces between words
                            latest = " ".join(data["text"].split())
                        except (ValueError, KeyError, TypeError, AttributeError):
                            # every reply is the whole transcript: a later one makes up for this one
                            print(f"ERROR: Could not parse message: {shown(message)}")
                            readable = False
                            continue
                        readable = True
                        if latest and latest != text:
                            added = latest[len(text):] if latest.startswith(text) else latest
                            print(added.strip(), flush=True)
                            text = latest
                    fault = close_fault(ws.close_code, ws.close_reason, readable)
                    if not fault:
                        return True
                    print(f"ERROR: {fault}")
                except Exception as e:
                    print(f"ERROR in receive_transcriptions: {shown(e)}")
                print(LOG_HINT)
                return False

            status = await stream_audio(ws, mic, stream, receive_transcriptions())
            print(f"\nFull text: {text}" if text else "\nNothing was transcribed.")

    # Through the SSH tunnel, a Whisper that is not running is not "connection refused":
    # the tunnel accepts and closes, so there is no HTTP response.
    except (ConnectionError, InvalidHandshake) as e:
        print(f"ERROR: Could not connect to Whisper WebSocket at {WHISPER_WS}: {shown(e)}")
        print("Make sure the SSH tunnel to the workstation is open (see the top of this script) "
              "and Whisper is running: it only runs in loadouts that include it "
              "(docker ps --filter name=whisper; switch loadout in the Loadout Manager)")
        status = 1
    except asyncio.TimeoutError:   # its text is empty with websockets 10.4
        print(f"ERROR: Whisper did not answer within {OPEN_TIMEOUT:g}s. "
              "It may still be loading its model (docker logs -f whisper)")
        status = 1
    except Exception as e:
        print(f"ERROR: {e}")
        status = 1
    finally:
        stop_microphone(stream)
        with contextlib.suppress(OSError):
            stream.close()
        audio.terminate()
        print("Audio stream closed")
    return status

def main(argv=None):
    """Main entry point."""
    if sys.version_info < (3, 7):
        print("ERROR: Python 3.7+ required")
        sys.exit(1)

    parser = argparse.ArgumentParser(
        description="Live transcription of the microphone by Whisper.",
        epilog="WHISPER_WS overrides the server URL.")
    parser.add_argument("--device", help="input device: its number or part of its name "
                        "(default: the system's default input)")
    parser.add_argument("--list-devices", action="store_true", help="list the input devices and exit")
    args = parser.parse_args(argv)

    if args.list_devices:
        audio = pyaudio.PyAudio()
        print_input_devices(audio)
        audio.terminate()
        sys.exit(0)

    try:
        status = asyncio.run(transcribe_realtime(args.device))
    except KeyboardInterrupt:
        print("\nExiting...")
        sys.exit(0)
    except Exception as e:
        print(f"FATAL ERROR: {e}")
        sys.exit(1)
    sys.exit(status)

if __name__ == "__main__":
    main()
