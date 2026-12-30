"""
limited.mjs: no file or folder can stop mcp-filesystem with one call.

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


LISTINGS = [("list_directory", {}), ("list_directory_with_sizes", {}), ("directory_tree", {}), ("search_files", {"pattern": "**/*"})]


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
async def server(data, script="limited.mjs", node=(), turn_seconds=30):
    """Calls the server's tools: `await call(tool, **arguments)` is (is it an error, its text)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    dist = Path(PACKAGE) / "dist"
    text = LIMITED.read_text(encoding="utf-8")
    assert text.count("TURN_SECONDS = 30;") == 1
    (dist / "limited.mjs").write_text(text.replace("TURN_SECONDS = 30;", f"TURN_SECONDS = {turn_seconds};"), encoding="utf-8")
    async with stdio_client(StdioServerParameters(command="node", args=[*node, str(dist / script), str(data)])) as streams, \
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
                ("list_directory_with_sizes", {"path": f"{data}"}), ("directory_tree", {"path": f"{data}"}),
                ("search_files", {"path": f"{data}", "pattern": "**/*.png"}),
                *((tool, {"path": f"{data}/none", **more}) for tool, more in LISTINGS),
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
                assert "a single line longer than that cannot be read" in text
            failed, text = await call("read_media_file", path=f"{data}/large.png")
            assert failed and "large.png has 4.0 MB, and one call can read a file of 3.0 MB" in text and "smaller copy" in text
            (data / "over.txt").write_bytes(b"x" * (MB + 1))
            failed, text = await call("read_text_file", path=f"{data}/over.txt")
            assert failed and "over.txt has 1.1 MB, and one call can read 1.0 MB" in text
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
def test_a_listing_stops_at_a_number_of_entries(data):
    limit = int(re.search(r"MAX_ENTRIES = (\d+);", LIMITED.read_text(encoding="utf-8")).group(1))
    searched = int(re.search(r"MAX_SEARCHED = (\d+);", LIMITED.read_text(encoding="utf-8")).group(1))
    many = data / "many"
    many.mkdir()
    (many / "in").mkdir()

    def fill(folder, start, end):
        for n in range(start, end):
            (folder / f"{n:06}").touch()
    fill(many, 1, limit)                    # with the folder "in" exactly the limit

    async def run():
        async with server(data) as call:
            for tool, more in LISTINGS:
                failed, text = await call(tool, path=str(many), **more)
                assert not failed and f"{limit - 1:06}" in text
            fill(many / "in", 0, 1)         # one more, in a folder of its own
            assert not (await call("list_directory", path=str(many)))[0]
            failed, text = await call("directory_tree", path=str(many))
            assert failed and f"More than {limit} files and folders to list" in text
            fill(many, limit, limit + 1)
            for tool in ("list_directory", "list_directory_with_sizes"):
                failed, text = await call(tool, path=str(many))
                assert failed and f"More than {limit} files and folders to list" in text and "search_files" in text
            assert await call("search_files", path=str(many), pattern="000001") == (False, str(many / "000001"))
            for tool, more in LISTINGS:     # looking for the name reads the large folder
                failed, text = await call(tool, path=str(many / "none"), **more)
                assert failed and "More than" not in text
            fill(many / "in", 1, searched - limit - 1)          # with the folder "in" exactly as many as can be searched
            search = asyncio.create_task(call("search_files", path=str(many), pattern="000001"))
            await asyncio.sleep(0.3)
            assert not (await call("read_text_file", path=f"{data}/a.txt"))[0] and not search.done()        # nobody waits for a search
            assert await search == (False, str(many / "000001"))
            failed, text = await call("search_files", path=str(many), pattern="**/*")
            assert failed and "The paths found have more than 1.0 MB together" in text
            fill(many / "in", searched - limit - 1, searched - limit)
            failed, text = await call("search_files", path=str(many), pattern="000001")
            assert failed and f"More than {searched} files and folders to search" in text       # and not a part of the matches
    asyncio.run(run())


@real
def test_in_a_tree_deeply_nested_entries_count_more(data):
    deep = data / "deep"
    folder = deep
    for _ in range(300):
        folder = folder / "d"
    folder.mkdir(parents=True)
    for n in range(1000):
        (folder / f"{n:06}").touch()

    async def run():
        async with server(data) as call:
            failed, text = await call("directory_tree", path=str(deep))
            assert failed and "deeply nested ones count more than once" in text
            assert not (await call("directory_tree", path=str(folder)))[0]
            assert not (await call("search_files", path=str(deep), pattern="**/000001"))[0]
    asyncio.run(run())


@real
def test_edit_file_takes_only_small_files_and_edits(data):
    (data / "ticks.txt").write_text("`" * 300 * 1024 + "\nend\n", encoding="utf-8")
    (data / "small.txt").write_text("a\n" * 14 * 1024, encoding="utf-8")

    async def run():
        async with server(data) as call:
            async def edit(name, **change):
                return await call("edit_file", path=f"{data}/{name}", edits=[change], dryRun=True)
            failed, text = await edit("ticks.txt", oldText="end", newText="END")
            assert failed and "ticks.txt has 301 KB and the edits 1 KB, and edit_file can work on 32 KB" in text
            failed, text = await edit("a.txt", oldText="two", newText="`" * 70 * 1024)
            assert failed and "The edits have 71 KB, and edit_file can work on 32 KB" in text
            failed, text = await edit("small.txt", oldText="a", newText="b" * 10 * 1024)        # together too large
            assert failed and "small.txt has 28 KB and the edits 11 KB" in text
            assert not (await edit("small.txt", oldText="a", newText="b"))[0]
    asyncio.run(run())


PROBE = """
// Loaded before limited.mjs: a line in the log for each read that begins and each answer that leaves.
import fs from 'node:fs';
const log = (what) => fs.appendFileSync(process.argv.at(-1) + '/../log', what + '\\n');
for (const name of ['readFile', 'readdir']) {
  const original = fs.promises[name];
  fs.promises[name] = async (...args) => {
    log('begin');
    await new Promise((resolve) => { if (!String(args[0]).endsWith('hangs')) setTimeout(resolve, 20); });
    return original(...args);
  };
}
const write = process.stdout.write.bind(process.stdout);
let waiting = 0;                // as if mcp-proxy took 50 ms to fetch an answer
Object.defineProperty(process.stdout, 'writableLength', { get: () => waiting });
process.stdout.write = (chunk, ...rest) => {
  if (String(chunk).includes('"result"')) {
    waiting += 1;
    setTimeout(() => { waiting -= 1; log('answer'); }, 50);
  }
  return write(chunk, ...rest);
};
"""


@real
def test_calls_take_turns_until_their_answer_has_left(data, tmp_path):
    (tmp_path / "probe.mjs").write_text(PROBE, encoding="utf-8")
    log = tmp_path / "log"
    edit = {"path": f"{data}/a.txt", "edits": [{"oldText": "two", "newText": "2"}], "dryRun": True}

    async def run():
        async with server(data, node=["--import", str(tmp_path / "probe.mjs")]) as call:
            await call.session.list_tools()         # the client asks for them after its first call otherwise
            await asyncio.sleep(0.2)
            log.unlink()
            asked = [("read_text_file", {"path": f"{data}/fits.jsonl"}), ("list_directory", {"path": str(data)}), ("edit_file", edit)] * 4
            assert not any(failed for failed, _ in await asyncio.gather(*(call(tool, **a) for tool, a in asked)))
    asyncio.run(run())
    assert log.read_text().split() == ["begin", "answer"] * 12


@real
def test_searches_take_turns_and_so_do_their_answers(data, tmp_path):
    (tmp_path / "probe.mjs").write_text(PROBE, encoding="utf-8")
    log = tmp_path / "log"
    search, read = ("search_files", {"path": str(data), "pattern": "*.png"}), ("read_text_file", {"path": f"{data}/a.txt"})

    async def run():
        async with server(data, node=["--import", str(tmp_path / "probe.mjs")]) as call:
            await call.session.list_tools()
            await asyncio.sleep(0.2)
            for asked, expected in (([search] * 3, "begin answer " * 3),
                                    # the search begins beside the first read, and its answer waits for the second
                                    ([read, search, read], "begin begin answer begin answer answer")):
                log.write_text("")
                assert not any(failed for failed, _ in await asyncio.gather(*(call(tool, **a) for tool, a in asked)))
                await asyncio.sleep(0.2)
                assert log.read_text().split() == expected.split()
    asyncio.run(run())


@real
def test_names_and_links_without_a_target_do_not_read_the_folder_again_and_again(data, tmp_path):
    (tmp_path / "probe.mjs").write_text(PROBE, encoding="utf-8")
    (data / "links").mkdir()
    for n in range(50):
        (data / "links" / f"{n}.png").symlink_to("/not/there")

    async def run():
        async with server(data, node=["--import", str(tmp_path / "probe.mjs")]) as call:
            for tool, more in LISTINGS:
                (tmp_path / "log").write_text("")
                failed, _ = await call(tool, path=f"{data}/links", **more)
                assert not failed and (tmp_path / "log").read_text().split().count("begin") <= 3, tool       # the listing, and each folder once
            (tmp_path / "log").write_text("")
            _, text = await call("read_multiple_files", paths=[f"{data}/links/none{n}" for n in range(50)])
            assert text.count("none") >= 50 and (tmp_path / "log").read_text().split().count("begin") <= 50 + 2     # each file, and each folder once
    asyncio.run(run())


@real
def test_a_call_that_never_ends_does_not_hold_up_the_others_for_good(data, tmp_path):
    (tmp_path / "probe.mjs").write_text(PROBE, encoding="utf-8")
    (data / "hangs").touch()

    async def run():
        async with server(data, node=["--import", str(tmp_path / "probe.mjs")], turn_seconds=1) as call:
            stuck = asyncio.create_task(call("read_text_file", path=f"{data}/hangs"))
            await asyncio.sleep(0.2)
            assert not (await asyncio.wait_for(call("read_text_file", path=f"{data}/a.txt"), 10))[0] and not stuck.done()
            stuck.cancel()
    asyncio.run(run())


@real
def test_many_reads_at_once_are_all_answered(data):
    async def run():
        async with server(data) as call:
            answers = await asyncio.gather(*(call("read_text_file", path=f"{data}/{name}") for name in ["fits.jsonl", "none", "large.jsonl"] * 10))
            assert [failed for failed, _ in answers] == [False, True, True] * 10
    asyncio.run(run())


@pytest.mark.skipif(not (URL and DATASETS), reason="MCP_FILESYSTEM_URL and MCP_FILESYSTEM_DATASETS are not set")
def test_large_files_and_folders_do_not_stop_the_container():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    Path(DATASETS, "ci-large.jsonl").write_text(LINE * (60 * MB // len(LINE)), encoding="utf-8")
    Path(DATASETS, "ci-fits.jsonl").write_text(LINE * (MB // len(LINE)), encoding="utf-8")

    many = Path(DATASETS, "ci-many")
    many.mkdir()
    for n in range(40000):
        (many / f"{n:06}").touch()
    links = Path(DATASETS, "ci-links")
    links.mkdir()
    for n in range(5000):
        (links / f"{n:06}").symlink_to("/not/there")

    async def read(session, name, **part):
        result = await session.call_tool("read_text_file", {"path": f"/data/datasets/{name}", **part})
        return result.isError, result.content[0].text

    async def run():
        async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {os.environ['MCP_AUTH_TOKEN']}"}) as (r, w, _), \
                ClientSession(r, w) as session:
            await session.initialize()
            for failed, text in await asyncio.gather(*(read(session, "ci-large.jsonl") for _ in range(5))):
                assert failed and '"head" or "tail"' in text
            assert not any(failed for failed, _ in await asyncio.gather(*(read(session, "ci-fits.jsonl") for _ in range(40))))
            for tool in ("list_directory", "list_directory_with_sizes"):
                listed = await session.call_tool(tool, {"path": "/data/datasets/ci-many"})
                assert listed.isError and "files and folders to list" in listed.content[0].text
            assert not (await session.call_tool("list_directory_with_sizes", {"path": "/data/datasets/ci-links"})).isError
            missing = [f"/data/datasets/ci-many/none{n}" for n in range(200)]
            assert "none199" in (await session.call_tool("read_multiple_files", {"paths": missing})).content[0].text
            assert await read(session, "ci-large.jsonl", tail=1) == (False, LINE.rstrip("\n"))      # still the same session
    try:
        asyncio.run(asyncio.wait_for(run(), 120))
    finally:
        for name in ("ci-large.jsonl", "ci-fits.jsonl"):
            Path(DATASETS, name).unlink()
        shutil.rmtree(many)
        shutil.rmtree(links)
