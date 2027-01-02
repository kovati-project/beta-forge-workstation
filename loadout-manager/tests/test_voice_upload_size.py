"""
/api/voice/transcribe checks the upload size while receiving: the multipart
form is read (and its file stored in a temp file) before the route runs, so the
limit is applied to the request body as it arrives. Also: a temp disk that
fills while the form is stored is reported as a full disk.
"""

import errno
import tempfile
import types

import httpx
import pytest
from starlette.datastructures import UploadFile

MiB = 1024 * 1024
CHUNK = 64 * 1024
BOUNDARY = "voiceuploadsizeboundary"


@pytest.fixture
def voice(api, lm, monkeypatch):
    """A whisper loadout, a 1 MiB limit, Whisper faked, and a record of what
    the form parser writes to its temp files."""
    from api import voice
    lm.make_active("inference-4gpu")
    monkeypatch.setattr(voice, "MAX_UPLOAD_BYTES", MiB)
    monkeypatch.setattr(voice, "WHISPER_URL", "http://whisper.test")
    state = types.SimpleNamespace(voice=voice, seen=[], written=0, files=[],
                                  app=lm.main.app, client=api.client)
    real_client = httpx.AsyncClient
    state.real_client = real_client

    def whisper(request):
        state.seen.append(request)
        return httpx.Response(200, json={"text": "hi"})

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(whisper)
        return real_client(*a, **kw)

    monkeypatch.setattr(voice.httpx, "AsyncClient", factory)

    real_write = UploadFile.write

    async def counting_write(self, data):
        if self not in state.files:
            state.files.append(self)
        state.written += len(data)
        return await real_write(self, data)

    monkeypatch.setattr(UploadFile, "write", counting_write)
    return state


def _form_parts(size):
    """The multipart body for one `file` part of `size` bytes, in CHUNK pieces."""
    head = (f"--{BOUNDARY}\r\n"
            'Content-Disposition: form-data; name="file"; filename="clip.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n").encode()
    tail = f"\r\n--{BOUNDARY}--\r\n".encode()
    parts = [head]
    left = size
    while left > 0:
        n = min(CHUNK, left)
        parts.append(b"a" * n)
        left -= n
    parts.append(tail)
    return parts


async def _send(state, parts, content_length=None):
    """POST the parts through the ASGI app one by one; how many were taken."""
    taken = 0

    async def body():
        nonlocal taken
        for part in parts:
            taken += 1
            yield part

    headers = {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"}
    if content_length is not None:
        headers["Content-Length"] = str(content_length)
    transport = httpx.ASGITransport(app=state.app)
    async with state.real_client(transport=transport, base_url="http://test") as client:
        r = await client.post("/api/voice/transcribe", content=body(), headers=headers)
    return r, taken


@pytest.mark.anyio
async def test_transcribe_content_length_over_the_limit_is_413_before_reading(voice):
    parts = _form_parts(4 * MiB)
    r, taken = await _send(voice, parts, content_length=sum(map(len, parts)))

    assert r.status_code == 413, r.text
    assert "limit 1 MB" in r.text
    assert taken == 0
    assert voice.written == 0
    assert voice.seen == []


@pytest.mark.anyio
async def test_transcribe_body_without_length_is_cut_off_at_the_limit(voice):
    parts = _form_parts(4 * MiB)
    r, taken = await _send(voice, parts)

    assert r.status_code == 413, r.text
    assert "limit 1 MB" in r.text
    # Read: the limit, the room for the form around the file, and the chunk
    # that passed them. Stored: never more than the limit and that room.
    room = voice.voice._FORM_OVERHEAD
    assert taken * CHUNK <= MiB + room + 2 * CHUNK
    assert voice.written <= MiB + room
    assert voice.files and all(f.file.closed for f in voice.files)
    assert voice.seen == []


@pytest.mark.anyio
async def test_transcribe_body_without_length_at_the_limit_is_forwarded(voice):
    # With a Content-Length: test_correctness_289.test_audio_at_the_cap_is_forwarded_whole
    r, _ = await _send(voice, _form_parts(MiB))

    assert r.status_code == 200, r.text
    assert len(voice.seen) == 1 and b"a" * MiB in voice.seen[0].content


def test_transcribe_full_temp_disk_says_the_disk_is_full(voice, monkeypatch):
    monkeypatch.setattr(voice.voice, "MAX_UPLOAD_BYTES", 25 * MiB)

    def rollover(self):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "rollover", rollover)
    r = voice.client.post("/api/voice/transcribe",
                          files={"file": ("clip.wav", b"z" * (3 * MiB), "audio/wav")})

    assert r.status_code == 507, r.text
    assert "disk is full" in r.text
    assert "error parsing the body" not in r.text
    assert voice.seen == []
