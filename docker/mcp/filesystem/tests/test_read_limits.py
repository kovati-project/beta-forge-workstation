"""
limited.mjs: no file can stop mcp-filesystem.

Starts the real filesystem server through limited.mjs and calls its tools over stdio.
Needs Node and the package, installed at the version in the Dockerfile, in the folder that
FILESYSTEM_PACKAGE names (the CI workflow does that); skipped without it, and on Windows,
which has no named pipes. The last test asks the built container (MCP_FILESYSTEM_URL) and
needs the folder MCP_FILESYSTEM_DATASETS to be its /data/datasets.
"""

import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
LIMITED = HERE.parent / "limited.mjs"
PACKAGE = os.environ.get("FILESYSTEM_PACKAGE")
URL, DATASETS = os.environ.get("MCP_FILESYSTEM_URL"), os.environ.get("MCP_FILESYSTEM_DATASETS")
real = pytest.mark.skipif(not PACKAGE or sys.platform == "win32", reason="FILESYSTEM_PACKAGE is not set, or Windows")

MB = 1024 * 1024
LINE = '{"text": "' + "made up words " * 70 + '"}\n'


def test_the_image_and_compose_start_the_limited_server():
    docker = HERE.parents[2]
    dockerfile = (docker / "mcp" / "filesystem" / "Dockerfile").read_text(encoding="utf-8")
    entry = "/usr/local/lib/node_modules/@modelcontextprotocol/server-filesystem/dist/limited.mjs"
    assert re.search(rf"^COPY filesystem/limited\.mjs {re.escape(entry)}$", dockerfile, re.M)
    assert json.loads(re.search(r"^CMD (\[.*\])$", dockerfile, re.M).group(1))[-3:] == ["node", entry, "/data"]
    service = (docker / "compose.agentic.yml").read_text(encoding="utf-8").split("\n  mcp-filesystem:\n")[1].split("\n  mcp-fetch:\n")[0]
    assert re.search(rf"^      - --\n(?:      #.*\n)*      - node\n      - {re.escape(entry)}\n      - /data\n", service, re.M)


@pytest.fixture
def data(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "a.txt").write_text("one\r\ntwo\nthree\n", encoding="utf-8", newline="")
    (folder / "large.jsonl").write_text(LINE * (3 * MB // len(LINE)), encoding="utf-8")
    (folder / "fits.jsonl").write_text(LINE * (MB // len(LINE)), encoding="utf-8")
    (folder / "one-line.txt").write_text("x" * 3 * MB, encoding="utf-8")
    (folder / "small.png").write_bytes(os.urandom(2 * MB))
    (folder / "large.png").write_bytes(os.urandom(4 * MB))
    if sys.platform != "win32":
        os.mkfifo(folder / "pipe")
    return folder


@contextlib.asynccontextmanager
async def server(data, script="limited.mjs"):
    """Calls the server's tools: `await call(tool, **arguments)` is (is it an error, its text)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    dist = Path(PACKAGE) / "dist"
    shutil.copy(LIMITED, dist / "limited.mjs")
    async with stdio_client(StdioServerParameters(command="node", args=[str(dist / script), str(data)])) as streams, \
            ClientSession(*streams) as session:
        await session.initialize()

        async def call(tool, **arguments):
            result = await asyncio.wait_for(session.call_tool(tool, arguments), 60)
            return result.isError, "".join(getattr(c, "text", None) or getattr(c, "data", "") for c in result.content)
        call.session = session
        yield call


@real
def test_ordinary_calls_are_answered_as_by_the_package(data):
    async def answers(script):
        async with server(data, script) as call:
            tools = [t.model_dump() for t in (await call.session.list_tools()).tools]
            return tools, [await call(tool, **a) for tool, a in (
                ("read_text_file", {"path": f"{data}/a.txt"}), ("read_file", {"path": f"{data}/a.txt"}),
                ("read_text_file", {"path": f"{data}/a.txt", "head": 2}), ("read_text_file", {"path": f"{data}/a.txt", "tail": 1}),
                ("read_text_file", {"path": f"{data}/fits.jsonl"}), ("read_text_file", {"path": f"{data}/none.txt"}),
                ("read_text_file", {"path": f"{data}"}), ("read_text_file", {"path": "/etc/passwd"}),
                ("read_text_file", {"path": f"{data}/large.jsonl", "head": 3}), ("read_text_file", {"path": f"{data}/large.jsonl", "tail": 3}),
                ("read_media_file", {"path": f"{data}/small.png"}), ("read_media_file", {"path": f"{data}/none.png"}),
                ("read_multiple_files", {"paths": [f"{data}/a.txt", f"{data}/none.txt"]}),
                ("get_file_info", {"path": f"{data}/large.jsonl"}), ("list_directory", {"path": f"{data}"}),
                ("edit_file", {"path": f"{data}/a.txt", "edits": [{"oldText": "two", "newText": "2"}], "dryRun": True}))]
    limited, plain = asyncio.run(answers("limited.mjs")), asyncio.run(answers("index.js"))
    # get_file_info names the time of the last read
    assert [re.sub(r"accessed: .*", "", t) for _, t in limited[1]] == [re.sub(r"accessed: .*", "", t) for _, t in plain[1]]
    assert [e for e, _ in limited[1]] == [e for e, _ in plain[1]] and limited[0] == plain[0]
    assert limited[1][8][1] == (LINE * 3).rstrip("\n") and base64.b64decode(limited[1][10][1]) == (data / "small.png").read_bytes()


@real
def test_reads_above_the_limit_are_refused_with_what_to_do(data):
    async def run():
        async with server(data) as call:
            for tool in ("read_text_file", "read_file"):
                failed, text = await call(tool, path=f"{data}/large.jsonl")
                assert failed and "large.jsonl has 3.0 MB, and one call can read 1.0 MB of text" in text and '"head" or "tail"' in text
            for part in ({"head": 10**9}, {"tail": 10**9}):
                failed, text = await call("read_text_file", path=f"{data}/large.jsonl", **part)
                assert failed and "Ask for fewer lines" in text
            for part in ({"head": 1}, {"tail": 1}):
                failed, text = await call("read_text_file", path=f"{data}/one-line.txt", **part)
                assert failed and "more than 1.0 MB together" in text
            failed, text = await call("read_media_file", path=f"{data}/large.png")
            assert failed and "large.png has 4.0 MB, and one call can read a file of 3.0 MB" in text
            # the files of one call count together, and the next call starts afresh
            failed, text = await call("read_multiple_files", paths=[f"{data}/a.txt", f"{data}/fits.jsonl", f"{data}/fits.jsonl"])
            assert not failed and text.count("made up words") == (MB // len(LINE)) * 70 and "Read this one in another call" in text
            assert not (await call("read_text_file", path=f"{data}/fits.jsonl"))[0]
    asyncio.run(run())


@real
def test_a_named_pipe_is_refused_and_blocks_nobody(data):
    async def run():
        async with server(data) as call:
            asked = [("read_text_file", {"path": f"{data}/pipe"}), ("read_text_file", {"path": f"{data}/pipe", "head": 1}),
                     ("read_media_file", {"path": f"{data}/pipe"})] * 3
            for failed, text in await asyncio.gather(*(call(tool, **a) for tool, a in asked)):
                assert failed and "pipe is a named pipe, socket or device" in text
            assert await call("read_text_file", path=f"{data}/a.txt", head=1) == (False, "one")
    asyncio.run(run())


@real
def test_many_reads_at_once_are_all_answered(data):
    async def run():
        async with server(data) as call:
            answers = await asyncio.gather(*(call("read_text_file", path=f"{data}/{name}") for name in ["fits.jsonl", "none", "large.jsonl"] * 10))
            assert [failed for failed, _ in answers] == [False, True, True] * 10
    asyncio.run(run())


@pytest.mark.skipif(not (URL and DATASETS), reason="MCP_FILESYSTEM_URL and MCP_FILESYSTEM_DATASETS are not set")
def test_a_large_file_does_not_stop_the_container():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    Path(DATASETS, "ci-large.jsonl").write_text(LINE * (60 * MB // len(LINE)), encoding="utf-8")
    Path(DATASETS, "ci-fits.jsonl").write_text(LINE * (MB // len(LINE)), encoding="utf-8")

    async def read(session, name, **part):
        result = await session.call_tool("read_text_file", {"path": f"/data/datasets/{name}", **part})
        return result.isError, result.content[0].text

    async def run():
        async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {os.environ['MCP_AUTH_TOKEN']}"}) as (r, w, _), \
                ClientSession(r, w) as session:
            await session.initialize()
            for failed, text in await asyncio.gather(*(read(session, "ci-large.jsonl") for _ in range(5))):
                assert failed and '"head" or "tail"' in text
            assert not any(failed for failed, _ in await asyncio.gather(*(read(session, "ci-fits.jsonl") for _ in range(20))))
            assert await read(session, "ci-large.jsonl", tail=1) == (False, LINE.rstrip("\n"))      # still the same session
    try:
        asyncio.run(asyncio.wait_for(run(), 120))
    finally:
        for name in ("ci-large.jsonl", "ci-fits.jsonl"):
            Path(DATASETS, name).unlink()
