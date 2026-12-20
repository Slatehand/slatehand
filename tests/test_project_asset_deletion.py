"""项目资产清理遇到缺失文件或异常路径时的事务边界。"""

from unittest.mock import patch

import pytest
from structured_director_fixtures import create_project

from core.structured_director import ImageAssetCategory, StructuredDirectorStore


@pytest.fixture
def batch(tmp_path):
    store = StructuredDirectorStore(tmp_path, "a" * 32)
    document = create_project(store)
    for category in (ImageAssetCategory.KEYFRAME, ImageAssetCategory.CHARACTER_REFERENCE):
        document = store.import_image_asset(
            media_type="image/png",
            content=b"\x89PNG\r\n\x1a\n" + category.value.encode(),
            category=category,
            expected_revision=document.revision,
        )
    return (
        store,
        tuple(item.id for item in document.assets),
        [tmp_path / item.relative_path for item in document.assets],
    )


def test_batch_deletes_missing_record_and_existing_file_atomically(batch):
    store, ids, (existing, missing) = batch
    before = store.read()
    missing.unlink()
    with (
        patch.object(store, "_atomic_write", side_effect=OSError("写入失败")),
        pytest.raises(OSError, match="写入失败"),
    ):
        store.delete_assets(ids, expected_revision=before.revision)
    assert store.read() == before
    assert existing.is_file() and not missing.exists()
    assert not list((store.path.parent / "assets").glob(".deleting-*"))

    store.delete_assets(ids, expected_revision=before.revision)
    after = store.read()
    assert after.revision == before.revision + 1
    assert not after.assets and not existing.exists()
    assert not list((store.path.parent / "assets").glob(".deleting-*"))


def test_single_delete_when_asset_directory_is_missing(batch):
    store, ids, (existing, missing) = batch
    missing.unlink()
    missing.parent.rmdir()
    before = store.read()
    with pytest.raises(ValueError, match="Asset 文件不存在"):
        store.read_asset(ids[1])
    store.delete_asset(ids[1], expected_revision=before.revision)
    assert store.read().assets == before.assets[:1]
    assert existing.is_file()
    assert not missing.parent.exists()


@pytest.mark.parametrize("kind", ["directory", "dangling_link", "linked_parent"])
def test_batch_rejects_invalid_asset_paths(batch, kind, tmp_path):
    store, ids, (existing, invalid) = batch
    before = store.read()
    if kind == "linked_parent":
        target = invalid.parent.rename(tmp_path / "other")
        invalid.parent.symlink_to(target, target_is_directory=True)
    else:
        invalid.unlink()
        if kind == "directory":
            invalid.mkdir()
        else:
            invalid.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="Asset"):
        store.delete_assets(ids, expected_revision=before.revision)
    assert store.read() == before
    assert existing.is_file()
    assert invalid.exists() or invalid.is_symlink()
