"""Sizes on the Storage page: each file under a directory counts once."""

import os

import pytest


@pytest.fixture
def storage(api):
    from api import storage
    return storage


def test_a_hugging_face_cache_counts_each_blob_once(storage, tmp_path):
    repo = tmp_path / "models" / "hf-cache" / "hub" / "models--org--name"
    (repo / "blobs").mkdir(parents=True)
    (repo / "blobs" / "abc").write_bytes(b"w" * 100)
    for revision in ("rev1", "rev2"):
        (repo / "snapshots" / revision).mkdir(parents=True)
        os.symlink("../../blobs/abc", repo / "snapshots" / revision / "model.safetensors")
    assert storage._dir_size(tmp_path / "models") == (100, None)


def test_links_out_of_the_tree_are_not_counted(storage, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big").write_bytes(b"o" * 500)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "own").write_bytes(b"i" * 7)
    os.symlink(outside / "big", tree / "file-link")
    os.symlink(outside, tree / "dir-link")
    os.symlink(tree / "gone", tree / "dangling")
    assert storage._dir_size(tree) == (7, None)


def test_a_hard_linked_file_counts_once(storage, tmp_path):
    (tmp_path / "a").write_bytes(b"a" * 9)
    os.link(tmp_path / "a", tmp_path / "b")
    assert storage._dir_size(tmp_path) == (9, None)


def test_a_tree_that_is_itself_a_link_is_still_sized(storage, tmp_path):
    """models/ moved to another disk and linked back."""
    (tmp_path / "disk").mkdir()
    (tmp_path / "disk" / "weights").write_bytes(b"w" * 11)
    os.symlink(tmp_path / "disk", tmp_path / "models")
    assert storage._dir_size(tmp_path / "models") == (11, None)
