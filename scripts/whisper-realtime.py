#!/usr/bin/env python3
"""
Real-time speech-to-text transcription via faster-whisper WebSocket API.
Streams audio input from microphone and displays live transcription.

Whisper's port 9099 is bound to the workstation's loopback (#213), so from a client
machine open an SSH tunnel first and the default URL below goes through it:

    ssh -N -L 9099:127.0.0.1:9099 <user>@<workstation>

WHISPER_WS overrides the URL (e.g. when running on the workstation itself).

The system's default input is used; --list-devices shows the others and --device picks one.
Ctrl+C stops the microphone, sends the audio already captured and exits; a second
Ctrl+C quits at once.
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
except ImportError as e:
    print(f"ERROR: {e.name or e} not installed")
    print("Install with: pip3 install websockets pyaudio")
    sys.exit(1)

WHISPER_WS = os.environ.get("WHISPER_WS", "ws://127.0.0.1:9099/v1/audio/transcriptions/realtime")
SAMPLE_RATE = 16000
CHUNK_SIZE = 1024
AUDIO_FORMAT = pyaudio.paInt16
QUEUE_SECONDS = 30   # most audio held back for a server that is slower than the microphone
MIC_TIMEOUT = 5.0    # seconds without audio before the microphone counts as failed
SEND_TIMEOUT = 10.0  # while stopping: seconds without progress before giving up
CLOSE_WAIT = 1.0     # after a failed send: seconds for the receiver to see a clean close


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


def input_devices(audio):
    """[(index, name)] of the devices that can record."""
    infos = (audio.get_device_info_by_index(i) for i in range(audio.get_device_count()))
    return [(i, info['name']) for i, info in enumerate(infos) if info['maxInputChannels'] > 0]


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
            raise ValueError(f"Device {index} ({info['name']}) has no input")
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
    """Send the microphone to ws while `receive` reads it, until one of them ends.

    Returns the exit status.
    """
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def on_sigint(signum, frame):
        signal.signal(signal.SIGINT, signal.default_int_handler)   # the next one quits at once
        loop.call_soon_threadsafe(stop.set)

    previous = signal.signal(signal.SIGINT, on_sigint)
    tasks = []
    try:
        receiver = asyncio.ensure_future(receive)
        tasks = [receiver]
        stream.start_stream()
        sender = asyncio.ensure_future(mic.send_to(ws))
        stopper = asyncio.ensure_future(stop.wait())
        watchdog = asyncio.ensure_future(mic.stalled())
        tasks = [receiver, sender, stopper, watchdog]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        if receiver.done():        # the server ended the stream, or the connection broke
            return 0 if receiver.result() else 1

        status = 0
        if not sender.done():      # Ctrl+C or a dead microphone: send what was captured
            if stop.is_set():
                print("\n\nStopping transcription...")
            else:
                print(f"\nERROR: No audio from the microphone for {MIC_TIMEOUT:g}s "
                      "(unplugged, or a read error)")
                status = 1
            stop_microphone(stream)
            await asyncio.sleep(0)   # let the chunks handed over by the callback arrive
            mic.finish()
            while not (sender.done() or receiver.done()):
                sent = mic.sent
                await asyncio.wait([sender, receiver], timeout=SEND_TIMEOUT,
                                   return_when=asyncio.FIRST_COMPLETED)
                if mic.sent == sent and not (sender.done() or receiver.done()):
                    print(f"ERROR: Whisper stopped accepting audio; {len(mic.chunks)} chunks not sent")
                    return 1

        if sender.done() and sender.exception():
            # A send after a clean close by the server is not an error.
            await asyncio.wait([receiver], timeout=CLOSE_WAIT)
            if receiver.done() and receiver.result():
                return status
            print(f"ERROR in send_audio: {sender.exception()}")
            return 1

        if not receiver.done():
            await ws.close()       # the receiver still prints what arrives before the close
        return status if await receiver else 1
    finally:
        stop_microphone(stream)
        if not stop.is_set():     # after a Ctrl+C the default handler stays: the next one quits
            signal.signal(signal.SIGINT, previous)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if mic.dropped:
            seconds = mic.dropped * CHUNK_SIZE / SAMPLE_RATE
            print(f"WARNING: {seconds:.1f}s of audio was dropped: Whisper was slower than the microphone")


async def transcribe_realtime(device=None):
    """Stream audio from microphone to Whisper and display live transcription.

    `device` is the --device value; None means the system's default input.
    Returns the exit status: 0 when the server ended the stream or Ctrl+C stopped
    it, 1 when the device or Whisper could not be used, or either failed during
    the stream.
    """
    status = 0

    print("Real-time Transcription")
    print("=" * 60)
    print(f"Whisper endpoint: {WHISPER_WS}")
    print("Sample rate: 16kHz, mono")
    print("Press Ctrl+C to stop")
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
        async with websockets.connect(
            WHISPER_WS,
            subprotocols=["whisper-binary"],
            close_timeout=10
        ) as ws:
            print("Connected to Whisper WebSocket")
            print("Listening for audio...")
            print()
            
            current_text = ""
            final_text = ""

            async def receive_transcriptions():
                """Receive transcriptions. True if the server closed cleanly."""
                nonlocal current_text, final_text
                try:
                    async for message in ws:
                        try:
                            result = json.loads(message)
                            
                            if result.get("result"):
                                # Partial result
                                current_text = result["result"][0].get("partial", "")
                                print(f"\r[partial] {current_text}", end="", flush=True)
                            
                            if result.get("result_final"):
                                # Final transcription
                                final_result = result["result"][0].get("result", "")
                                if final_result:
                                    final_text += " " + final_result
                                    print(f"\n[final] {final_result}")
                                    print(f"Full text: {final_text.strip()}")
                                    print()
                                    current_text = ""
                        except json.JSONDecodeError:
                            print(f"ERROR: Could not parse message: {message}")
                    return True
                except Exception as e:
                    print(f"ERROR in receive_transcriptions: {e}")
                    return False

            status = await stream_audio(ws, mic, stream, receive_transcriptions())

    except ConnectionRefusedError:
        print(f"ERROR: Could not connect to Whisper WebSocket at {WHISPER_WS}")
        print("Make sure the SSH tunnel to the workstation is open (see the top of this script) "
              "and Whisper is running: it only runs in loadouts that include it "
              "(docker ps --filter name=whisper; switch loadout in the Loadout Manager)")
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
