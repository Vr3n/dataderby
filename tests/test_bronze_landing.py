"""Atomic Bronze landing and path resolution tests."""

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dataderby.bronze import land_raw, read_raw, resolve_raw_path, write_atomic

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
PAYLOAD = b'{"schema_version": 1, "whoscored_match_id": 142, "players": []}'


def test_land_raw_writes_atomically_with_relative_posix_path(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    artifact = land_raw(data_dir, 142, PAYLOAD, captured_at=NOW)
    assert artifact.path.exists()
    assert artifact.relative_path == "bronze/whoscored/match_id=142/20261222T120000000000Z.json"
    assert artifact.path == data_dir / artifact.relative_path
    assert artifact.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert artifact.byte_count == len(PAYLOAD)
    assert artifact.path.read_bytes() == PAYLOAD
    assert not list(artifact.path.parent.glob("*.tmp.*"))


def test_land_raw_rejects_gate_and_invalid_json_before_writing(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    for bad in (b"", b"   ", b"<html>gate</html>", b"{not json", b'{"xg": NaN}'):
        with pytest.raises(ValueError):
            land_raw(data_dir, 142, bad, captured_at=NOW)
    assert not (data_dir / "bronze").exists()


def test_land_raw_uses_custom_strict_validator_before_writing(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"

    def reject(raw: bytes) -> None:
        raise ValueError("strict contract failed")

    with pytest.raises(ValueError, match="strict contract failed"):
        land_raw(data_dir, 142, PAYLOAD, captured_at=NOW, validator=reject)
    assert not (data_dir / "bronze").exists()


def test_land_raw_refuses_to_overwrite_same_instant(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    land_raw(data_dir, 142, PAYLOAD, captured_at=NOW)
    with pytest.raises(FileExistsError):
        land_raw(data_dir, 142, PAYLOAD, captured_at=NOW)


def test_read_raw_verifies_checksum(tmp_path: Path) -> None:
    artifact = land_raw(tmp_path / "data", 142, PAYLOAD, captured_at=NOW)
    assert read_raw(artifact.path, expected_sha256=artifact.sha256) == PAYLOAD
    with pytest.raises(ValueError, match="checksum mismatch"):
        read_raw(artifact.path, expected_sha256="0" * 64)


def test_resolve_raw_path_is_cwd_independent_and_blocks_escape(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    relative = "bronze/whoscored/match_id=142/file.json"
    assert resolve_raw_path(data_dir, relative) == data_dir / relative
    with pytest.raises(ValueError):
        resolve_raw_path(data_dir, "../outside.json")
    with pytest.raises(ValueError):
        resolve_raw_path(data_dir, str(data_dir / relative))


def test_write_atomic_replaces_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "file.bin"
    write_atomic(target, b"first")
    write_atomic(target, b"second")
    assert target.read_bytes() == b"second"
    assert not list(target.parent.glob("*.tmp.*"))
