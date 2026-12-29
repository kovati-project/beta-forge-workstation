"""Hugging Face model downloads with progress and cancel (#361).

``huggingface_hub.snapshot_download`` reports nothing while it runs and cannot
be stopped from another thread, so the files are fetched here instead:

* The file list (paths, sizes, LFS sha256) comes from the Hub API
  (``HfApi.list_repo_tree``), so the totals are known before the first byte.
* Each file is streamed from ``<endpoint>/<repo>/resolve/<revision>/<path>``
  into ``<path>.incomplete`` and renamed to ``<path>`` only after its size (and
  sha256, for LFS files) matched. A file under its real name is always whole.
* An ``.incomplete`` file left by a failed or cancelled run is resumed with a
  Range request.
* Between chunks the cancel event is checked; a cancelled run raises
  :class:`Cancelled` and leaves its files, as a failed one does.
* Each file this code gives its real name is written down in RECORD_NAME, so
  that :func:`tidy` can remove one an earlier run fetched and the repo has
  dropped since, when a later run completes.

Error messages raised here name repo paths and HTTP statuses only, never a
path on the host.

The Hub redirects a download to a signed CDN URL, whose query is a credential:
it is left out of the request log, and httpx's errors (which quote the URL) are
replaced before they reach the caller, which logs the traceback.
"""

import errno
import fnmatch
import hashlib
import json
import os
import shutil
import socket
import ssl
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

import httpx

from .errors import DISK_FULL_ADVICE, disk_full
from .url_mask import mask_url, request_logged_as

IGNORE_PATTERNS = ("*.gguf",)
PART_SUFFIX = ".incomplete"
# In the download's directory until it completes: the repo paths written so far,
# one JSON string per line.
RECORD_NAME = ".downloading-files"
CHUNK_SIZE = 1 << 20
REVISION = "main"
# Largest weight index that is read; those of models with thousands of shards are a few MB.
INDEX_MAX = 64 << 20

# File names that hold model weights, GGUF aside (it is not downloaded).
WEIGHT_SUFFIXES = (".safetensors", ".bin", ".pt", ".pt2", ".pth", ".ckpt", ".sft", ".onnx", ".h5",
                   ".pb", ".msgpack", ".npz", ".pkl", ".ot", ".tflite", ".nemo", ".tensors",
                   ".pdparams", ".mlmodel")
# Trainer settings, not weights, despite the suffix.
NOT_WEIGHTS = ("training_args.bin",)
# A weight index, by the suffix of the shards it names.
INDEX_SUFFIXES = {".safetensors": ".safetensors.index.json", ".bin": ".bin.index.json"}


class Cancelled(Exception):
    """The download was cancelled through the API."""


class DownloadError(Exception):
    """A failure whose message is safe to show to the user."""


class OnlyGguf(DownloadError):
    """The repo's weights are all GGUF files: a download would bring no model."""

    MESSAGE = ("This repo has its model only as GGUF files, which are not downloaded because "
               "vLLM here does not serve them. Nothing was downloaded. Look for the safetensors "
               "repo of the same model under Browse Hugging Face.")

    def __init__(self):
        super().__init__(self.MESSAGE)


@dataclass
class RemoteFile:
    path: str
    size: Optional[int] = None
    sha256: Optional[str] = None      # LFS files: sha256 of the content
    blob_id: Optional[str] = None     # other files: git blob id, sha1 of b"blob <size>\0" + content


def _endpoint() -> str:
    return os.getenv("HF_ENDPOINT", "https://huggingface.co").rstrip("/")


def _safe_repo_path(path: str) -> bool:
    """A repo file path that stays inside the download directory."""
    if not path or "\\" in path or "\x00" in path or path.startswith("/"):
        return False
    return all(p not in ("", ".", "..") for p in path.split("/"))


def _ignored(path: str, patterns: Iterable[str]) -> bool:
    # In any case: model-Q4.GGUF is a GGUF file too.
    return any(fnmatch.fnmatchcase(path.lower(), p.lower()) for p in patterns)


def is_weights(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return name.endswith(WEIGHT_SUFFIXES) and name not in NOT_WEIGHTS


def list_files(repo_id: str, token: Optional[str],
               ignore_patterns: Iterable[str] = IGNORE_PATTERNS) -> List[RemoteFile]:
    """Files of ``repo_id`` at REVISION to download, with sizes and LFS hashes.
    Raises :class:`OnlyGguf` when leaving out the GGUF files leaves no weights.
    A repo without GGUF files is never refused: adapters, tokenizers and
    diffusion models have no model config of their own."""
    from huggingface_hub import HfApi

    files = []
    skipped_gguf = False
    for entry in HfApi(token=token).list_repo_tree(repo_id, recursive=True, revision=REVISION):
        size = getattr(entry, "size", None)
        if size is None:            # a folder
            continue
        path = entry.path
        if _ignored(path, ignore_patterns):
            skipped_gguf = skipped_gguf or path.lower().endswith(".gguf")
            continue
        if not _safe_repo_path(path):
            raise DownloadError(f"The repo lists a file name that is not safe to write: {path!r}")
        lfs = getattr(entry, "lfs", None)
        sha = lfs.get("sha256") if isinstance(lfs, dict) else getattr(lfs, "sha256", None)
        files.append(RemoteFile(path=path, size=int(size), sha256=sha,
                                blob_id=getattr(entry, "blob_id", None)))
    if skipped_gguf and not any(is_weights(f.path) for f in files):
        raise OnlyGguf()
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


def _record(dest: Path, path: str) -> None:
    with open(dest / RECORD_NAME, "a+b") as f:       # opens at the end
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":          # a crash cut the last line short
                f.write(b"\n")
        f.write(json.dumps(path).encode("ascii") + b"\n")


def forget_record(dest: Path) -> None:
    (dest / RECORD_NAME).unlink(missing_ok=True)


def _recorded(dest: Path) -> Set[str]:
    try:
        lines = (dest / RECORD_NAME).read_text(encoding="ascii", errors="replace").splitlines()
    except FileNotFoundError:
        return set()
    paths = set()
    for line in lines:
        try:
            path = json.loads(line)
        except (ValueError, RecursionError):    # cut off by a crash, or damaged
            continue
        if isinstance(path, str) and _safe_repo_path(path):
            paths.add(path)
    return paths


def _place(dest: Path, path: str) -> Path:
    """Where ``path`` of the repo really is in ``dest``: links in the folders on
    the way followed, a link under the file name itself not."""
    target = dest.joinpath(*PurePosixPath(path).parts)
    return target.parent.resolve() / target.name


def _unlisted_weight_bytes(dest: Path, listed: Set[str]) -> Tuple[int, int]:
    """The size of the weights in ``dest``, whole or partly downloaded, that
    ``listed`` does not name: of all of them, and of those a download wrote,
    which :func:`tidy` would remove."""
    total = written = 0
    recorded = {_place(dest, path) for path in _recorded(dest)}
    kept = {_place(dest, path) for path in listed}
    for root, dirs, names in os.walk(dest):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in names:
            found = Path(root, name)
            partial = name.endswith(PART_SUFFIX)
            if partial:
                name = name[:-len(PART_SUFFIX)]
            place = found.parent.resolve() / name
            if is_weights(name) and place not in kept:
                size = found.lstat().st_size
                total += size
                if partial or place in recorded:
                    written += size
    return total, written


def _fetch_bytes(http: httpx.Client, repo_id: str, path: str, cancel) -> bytes:
    """A small file of the repo. Raises :class:`Cancelled` once ``cancel`` is set."""
    body = bytearray()
    try:
        with request_logged_as(mask_url), http.stream("GET", file_url(repo_id, path)) as r:
            if r.status_code != 200:
                raise DownloadError(_status_text(r.status_code))
            for chunk in r.iter_bytes(CHUNK_SIZE):
                if cancel.is_set():
                    raise Cancelled()
                body += chunk
                if len(body) > INDEX_MAX:
                    raise DownloadError(f"{path} is too large for a weight index")
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise DownloadError(describe_error(e)) from None
    return bytes(body)


def _index_is_whole(raw: bytes, path: str, listed: Set[str]) -> bool:
    """Whether every shard the weight index at ``path`` names is in ``listed``.
    False for one that cannot be read, too."""
    try:
        shards = set(json.loads(raw)["weight_map"].values())
        folder = PurePosixPath(path).parent
        return all((folder / shard).as_posix() in listed for shard in shards)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def check_resume(http: httpx.Client, repo_id: str, files: Iterable[RemoteFile],
                 dest: Path, cancel) -> None:
    """Before an unfinished download is carried on: raise :class:`DownloadError`
    when ``dest`` holds weights the repo no longer lists and the repo has
    nothing whole to put in their place (none at all, less than half the size of
    what was downloaded, or an index that names shards it does not list, as
    during an upload). Carrying on would delete or mix what is there for no
    usable model."""
    sizes = {rf.path: rf.size for rf in files}
    listed = set(sizes)
    unlisted, downloaded = _unlisted_weight_bytes(dest, listed)
    if not unlisted:
        return
    kept = "so the download was not carried on. What was downloaded is kept. "
    delete = "the unfinished model under Incomplete downloads to free the space."
    later = f"{kept}Try Resume again later, or delete {delete}"
    weights = [p for p in listed if is_weights(p)]
    if not weights:
        raise DownloadError(f"{repo_id} has no weight files any more, {kept}Delete {delete}")
    # The index of the format that is loaded: a repo that dropped its .bin files
    # often leaves their index behind.
    suffix = ".safetensors" if any(p.endswith(".safetensors") for p in weights) else ".bin"
    for path in sorted(listed):
        if (path.endswith(INDEX_SUFFIXES[suffix])
                and not _index_is_whole(_fetch_bytes(http, repo_id, path, cancel), path, listed)):
            raise DownloadError(
                f"{path} in {repo_id} names weight files the repo does not have, or cannot be "
                "read (an upload may be under way), " + later)
    # An unknown size (None) is no reason to refuse, nor are larger weights no
    # download on record wrote: those of a model being replaced, say. They stay.
    if None not in (found := [sizes[p] for p in weights]) and sum(found) < downloaded / 2:
        raise DownloadError(
            f"The weight files {repo_id} has now are less than half the size of downloaded ones "
            "it no longer has (an upload may be under way), " + later)


def tidy(dest: Path, files: Iterable[RemoteFile]) -> Tuple[List[str], List[str]]:
    """Once all of ``files`` are in ``dest``: remove what earlier runs of this
    download wrote and the repo no longer lists, so that two revisions are not
    mixed, and partial files nothing will resume. Returns (removed, unlisted);
    ``unlisted`` are weight and index files the repo does not list which no run
    on record wrote (copied in by hand, or there before): they are kept.
    Raises OSError when a file that has to go cannot be removed."""
    listed = {rf.path for rf in files}
    kept = {_place(dest, path) for path in listed}
    inside = dest.resolve()
    removed = []
    for path in sorted(_recorded(dest) - listed):
        target = _place(dest, path)
        # A folder on the way may have become a link since: nothing outside goes,
        # and no listed file under its other name.
        if not target.parent.is_relative_to(inside) or target in kept:
            continue
        if target.is_dir() and not target.is_symlink():
            continue
        try:
            target.unlink()
        except FileNotFoundError:
            continue
        removed.append(path)

    unlisted = []
    for root, dirs, names in os.walk(dest):
        dirs[:] = [d for d in dirs if not d.startswith(".")]      # tool caches
        for name in names:
            path = Path(root, name).relative_to(dest).as_posix()
            if Path(root).resolve() / name in kept:
                continue
            if name.endswith(PART_SUFFIX):
                try:
                    os.unlink(os.path.join(root, name))
                except OSError:
                    pass                    # takes space, but is no model file
            elif is_weights(name) or name.lower().endswith(".index.json"):
                unlisted.append(path)
    forget_record(dest)
    return removed, sorted(unlisted)


# Free space a download must leave on the disk: the larger of 2 GiB and 5% of
# what it writes, so a big model does not fill the disk the other services use.
GIB = 1 << 30
SPACE_MARGIN_MIN = 2 * GIB
SPACE_MARGIN_FRACTION = 0.05


def bytes_to_fetch(files: Iterable[RemoteFile], dest: Path) -> int:
    """Bytes the download still has to write into ``dest``: a file already
    there under its real name with the listed size counts 0, an ``.incomplete``
    file counts what is missing from it (it is resumed). Every file must have
    a size."""
    total = 0
    for rf in files:
        target = dest.joinpath(*PurePosixPath(rf.path).parts)
        try:
            if target.is_file() and not target.is_symlink() and target.stat().st_size == rf.size:
                continue
            part = part_path(target)
            have = part.stat().st_size if part.is_file() else 0
        except OSError:
            have = 0
        total += rf.size - have if have <= rf.size else rf.size
    return total


def space_margin(needed: int) -> int:
    return max(SPACE_MARGIN_MIN, int(needed * SPACE_MARGIN_FRACTION))


def free_bytes(dest: Path) -> int:
    """Free bytes on the file system ``dest`` is (or will be) on: measured at
    ``dest`` or its nearest existing parent. Raises OSError."""
    probe = dest
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def gib(n: int) -> str:
    return f"{n / GIB:.1f} GiB"


def _new_hasher(rf: RemoteFile):
    """A hasher for ``rf``'s content and the digest it must end with, or
    (None, None) when the Hub gave nothing to check against."""
    if rf.sha256:
        return hashlib.sha256(), rf.sha256.lower()
    if rf.blob_id and rf.size is not None:
        h = hashlib.sha1()
        h.update(b"blob %d\0" % rf.size)
        return h, rf.blob_id.lower()
    return None, None


def _hash_file(path: Path, hasher, cancel) -> None:
    with open(path, "rb") as f:
        while True:
            if cancel.is_set():
                raise Cancelled()
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                return
            hasher.update(chunk)


def _matches(path: Path, rf: RemoteFile, cancel) -> bool:
    """``path`` is ``rf`` at this revision: same size, and same hash when the
    Hub gave one. A same-size file from another revision does not match."""
    if rf.size is None or path.stat().st_size != rf.size:
        return False
    hasher, expected = _new_hasher(rf)
    if hasher is None:
        return True
    _hash_file(path, hasher, cancel)
    return hasher.hexdigest() == expected


def fetch_file(http: httpx.Client, repo_id: str, rf: RemoteFile, dest: Path,
               cancel, on_progress: Callable[[int], None]) -> None:
    """Download one file into ``dest``. ``on_progress(n)`` gets the bytes of
    this file that are on disk so far (it can go down when a resume is refused
    or a resumed file turns out not to match)."""
    target = dest.joinpath(*PurePosixPath(rf.path).parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and not target.is_symlink() and _matches(target, rf, cancel):
        on_progress(rf.size)             # finished by an earlier run, same content
        return

    part = part_path(target)
    if part.is_file() and rf.size is not None and part.stat().st_size > rf.size:
        part.unlink()
    resumed = _download(http, repo_id, rf, part, cancel, on_progress)
    if not _verify(part, rf, cancel):
        if not resumed:
            raise DownloadError(f"{rf.path}: checksum mismatch, the partial file was removed")
        # The partial file came from another revision (or was damaged): fetch
        # the whole file again rather than complete it with mixed content.
        _download(http, repo_id, rf, part, cancel, on_progress)
        if not _verify(part, rf, cancel):
            raise DownloadError(f"{rf.path}: checksum mismatch, the partial file was removed")
    _record(dest, rf.path)          # first: a file under its real name is on record
    os.replace(part, target)


def _verify(part: Path, rf: RemoteFile, cancel) -> bool:
    """Size check (a wrong size raises; the file is kept to resume), then hash
    check (a mismatch removes the file and returns False)."""
    size = part.stat().st_size
    if rf.size is not None and size != rf.size:
        raise DownloadError(f"{rf.path}: received {size} of {rf.size} bytes")
    hasher, expected = _new_hasher(rf)
    if hasher is None:
        return True
    _hash_file(part, hasher, cancel)
    if hasher.hexdigest() == expected:
        return True
    part.unlink()
    return False


def _download(http: httpx.Client, repo_id: str, rf: RemoteFile, part: Path,
              cancel, on_progress) -> bool:
    """Fetch ``rf`` into ``part``, resuming what is there. Returns whether any
    of the bytes came from an earlier run (they are checked by the caller,
    with the rest, once the file is complete)."""
    offset = part.stat().st_size if part.is_file() else 0
    on_progress(offset)
    if rf.size is not None and offset >= rf.size:
        # Nothing left to fetch. An empty repo file (an empty __init__.py)
        # still needs its partial file, for _verify and the rename.
        part.touch()
        return offset > 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    try:
        with request_logged_as(mask_url), \
                http.stream("GET", file_url(repo_id, rf.path), headers=headers) as r:
            if offset and r.status_code == 200:
                # The server ignored the Range: start this file again.
                offset = 0
                on_progress(0)
            elif r.status_code not in (200, 206):
                # not raise_for_status(): its message holds the URL
                if r.is_success:
                    raise DownloadError(f"{rf.path}: unexpected HTTP {r.status_code}")
                raise DownloadError(_status_text(r.status_code))
            done = offset
            with open(part, "ab" if offset else "wb") as f:
                for chunk in r.iter_bytes(CHUNK_SIZE):
                    if cancel.is_set():
                        raise Cancelled()
                    f.write(chunk)
                    done += len(chunk)
                    on_progress(done)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise DownloadError(describe_error(e)) from None
    return offset > 0


def _status_text(code: int) -> str:
    if code in (401, 403):
        # Without a token the Hub answers 401 for a repo that does not exist
        # too, so a typo in the name looks the same as a gated model.
        return (f"Hugging Face refused access (HTTP {code}): the repo may not exist "
                "(check the name), or it is gated or private (accept its licence on "
                "huggingface.co and set HUGGINGFACE_TOKEN).")
    if code == 404:
        return "Hugging Face has no such repo or file (HTTP 404)"
    return f"Hugging Face answered HTTP {code}"


def _network_cause(e: BaseException) -> str:
    """What is under a network error, for the log and the UI: fixed words, class
    names and errno names only. Never the text of an exception, which can quote
    a signed URL."""
    found, seen = "", set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, ssl.SSLCertVerificationError):
            # the number says which check failed; the message names the host
            code = getattr(e, "verify_code", None)
            return "certificate verify failed" + (f", code {code}" if code else "")
        if isinstance(e, ssl.SSLError):
            return "TLS error"
        if isinstance(e, socket.gaierror):
            return "name resolution failed"
        # requests' errors are OSErrors as well; the system's own are built in
        if isinstance(e, OSError) and type(e).__module__ == "builtins":
            if e.errno in errno.errorcode:
                return f"{type(e).__name__} {errno.errorcode[e.errno]}"
            found = type(e).__name__
        e = e.__cause__ or e.__context__
    return found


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
        cause = _network_cause(e)
        return (f"Network error talking to Hugging Face ({type(e).__name__}"
                f"{f': {cause}' if cause else ''})")
    if isinstance(e, OSError):
        why = f". {DISK_FULL_ADVICE}" if disk_full(e) else "; see the loadout-manager log"
        return f"Could not write the model files ({type(e).__name__}){why}"
    return f"Download failed ({type(e).__name__}); see the loadout-manager log"
