"""Hugging Face model downloads with progress and cancel (#361).

``huggingface_hub.snapshot_download`` reports nothing while it runs and cannot
be stopped from another thread, so the files are fetched here instead:

* The file list (paths, sizes, LFS sha256) comes from the Hub API
  (``HfApi.list_repo_tree``), so the totals are known before the first byte.
* Each file is streamed from ``<endpoint>/<repo>/resolve/<revision>/<path>``
  into ``<path>.incomplete`` and renamed to ``<path>`` only after its size (and
  sha256, for LFS files) matched. A file under its real name is always whole.
* An ``.incomplete`` file left by a failed run is resumed with a Range request.
* Between chunks the cancel event is checked; a cancelled run raises
  :class:`Cancelled` and the caller removes what it wrote.

Error messages raised here name repo paths and HTTP statuses only, never a
path on the host.
"""

import fnmatch
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, List, Optional
from urllib.parse import quote

import httpx

IGNORE_PATTERNS = ("*.gguf",)
PART_SUFFIX = ".incomplete"
CHUNK_SIZE = 1 << 20
REVISION = "main"


class Cancelled(Exception):
    """The download was cancelled through the API."""


class DownloadError(Exception):
    """A failure whose message is safe to show to the user."""


@dataclass
class RemoteFile:
    path: str
    size: Optional[int] = None
    sha256: Optional[str] = None


def _endpoint() -> str:
    return os.getenv("HF_ENDPOINT", "https://huggingface.co").rstrip("/")


def _safe_repo_path(path: str) -> bool:
    """A repo file path that stays inside the download directory."""
    if not path or "\\" in path or "\x00" in path or path.startswith("/"):
        return False
    return all(p not in ("", ".", "..") for p in path.split("/"))


def _ignored(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def list_files(repo_id: str, token: Optional[str],
               ignore_patterns: Iterable[str] = IGNORE_PATTERNS) -> List[RemoteFile]:
    """Files of ``repo_id`` at REVISION to download, with sizes and LFS hashes."""
    from huggingface_hub import HfApi

    files = []
    for entry in HfApi(token=token).list_repo_tree(repo_id, recursive=True, revision=REVISION):
        size = getattr(entry, "size", None)
        if size is None:            # a folder
            continue
        path = entry.path
        if _ignored(path, ignore_patterns):
            continue
        if not _safe_repo_path(path):
            raise DownloadError(f"The repo lists a file name that is not safe to write: {path!r}")
        lfs = getattr(entry, "lfs", None)
        sha = lfs.get("sha256") if isinstance(lfs, dict) else getattr(lfs, "sha256", None)
        files.append(RemoteFile(path=path, size=int(size), sha256=sha))
    return files


def client(token: Optional[str], transport: Optional[httpx.BaseTransport] = None) -> httpx.Client:
    """HTTP client for file downloads. httpx drops the Authorization header
    when a redirect leaves the origin, so the token is not sent to the CDN.
    ``transport`` is for tests."""
    headers = {"User-Agent": "loadout-manager"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(
        headers=headers,
        follow_redirects=True,
        timeout=httpx.Timeout(30.0, read=120.0),
        transport=transport,
    )


def file_url(repo_id: str, path: str) -> str:
    return f"{_endpoint()}/{repo_id}/resolve/{REVISION}/{quote(path)}"


def part_path(target: Path) -> Path:
    return target.with_name(target.name + PART_SUFFIX)


def remove_partials(dest: Path) -> None:
    """Delete every ``*.incomplete`` file under ``dest`` (not following links)."""
    for root, _dirs, names in os.walk(dest):
        for name in names:
            if name.endswith(PART_SUFFIX):
                try:
                    os.unlink(os.path.join(root, name))
                except OSError:
                    pass


def _hash_existing(part: Path, hasher, cancel) -> None:
    with open(part, "rb") as f:
        while True:
            if cancel.is_set():
                raise Cancelled()
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                return
            hasher.update(chunk)


def fetch_file(http: httpx.Client, repo_id: str, rf: RemoteFile, dest: Path,
               cancel, on_progress: Callable[[int], None]) -> None:
    """Download one file into ``dest``. ``on_progress(n)`` gets the bytes of
    this file that are on disk so far (it can go down when a resume is refused)."""
    target = dest.joinpath(*PurePosixPath(rf.path).parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    if (rf.size is not None and target.is_file() and not target.is_symlink()
            and target.stat().st_size == rf.size):
        on_progress(rf.size)             # finished by an earlier run
        return

    part = part_path(target)
    offset = part.stat().st_size if part.is_file() else 0
    if rf.size is not None and offset > rf.size:
        part.unlink()
        offset = 0
    hasher = hashlib.sha256() if rf.sha256 else None
    if offset and hasher:
        _hash_existing(part, hasher, cancel)
    on_progress(offset)

    if rf.size is None or offset < rf.size:
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        with http.stream("GET", file_url(repo_id, rf.path), headers=headers) as r:
            if offset and r.status_code == 200:
                # The server ignored the Range: start this file again.
                offset = 0
                hasher = hashlib.sha256() if rf.sha256 else None
                on_progress(0)
            elif r.status_code not in (200, 206):
                r.raise_for_status()
                raise DownloadError(f"{rf.path}: unexpected HTTP {r.status_code}")
            done = offset
            with open(part, "ab" if offset else "wb") as f:
                for chunk in r.iter_bytes(CHUNK_SIZE):
                    if cancel.is_set():
                        raise Cancelled()
                    f.write(chunk)
                    if hasher:
                        hasher.update(chunk)
                    done += len(chunk)
                    on_progress(done)

    size = part.stat().st_size
    if rf.size is not None and size != rf.size:
        raise DownloadError(f"{rf.path}: received {size} of {rf.size} bytes")
    if hasher and hasher.hexdigest() != rf.sha256.lower():
        part.unlink()
        raise DownloadError(f"{rf.path}: checksum mismatch, the partial file was removed")
    os.replace(part, target)


def _status_text(code: int) -> str:
    if code in (401, 403):
        return (f"Hugging Face refused access (HTTP {code}). For a gated model, accept "
                "its licence on huggingface.co and set HUGGINGFACE_TOKEN.")
    if code == 404:
        return "Hugging Face has no such repo or file (HTTP 404)"
    return f"Hugging Face answered HTTP {code}"


def describe_error(e: BaseException) -> str:
    """User-facing text for a failed download, without host paths."""
    if isinstance(e, DownloadError):
        return str(e)
    # httpx.HTTPStatusError, and huggingface_hub's HTTP errors (from list_files),
    # which carry the response too.
    code = getattr(getattr(e, "response", None), "status_code", None)
    if isinstance(code, int):
        return _status_text(code)
    if (isinstance(e, httpx.HTTPError)
            or type(e).__module__.split(".")[0] in ("requests", "urllib3", "huggingface_hub")):
        return f"Network error talking to Hugging Face ({type(e).__name__})"
    if isinstance(e, OSError):
        return f"Could not write the model files ({type(e).__name__}); see the loadout-manager log"
    return f"Download failed ({type(e).__name__}); see the loadout-manager log"
