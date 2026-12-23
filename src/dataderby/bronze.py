"""Atomic local Bronze landing for raw WhoScored payloads."""

import gzip
import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True)
class RawArtifact:
    """A landed raw payload and its integrity metadata."""

    path: Path
    relative_path: str
    sha256: str
    byte_count: int


def _fsync_directory(path: Path) -> None:
    """Best-effort directory fsync; unsupported on some Windows filesystems."""
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def write_atomic(final_path: Path, payload: bytes) -> None:
    """Write ``payload`` to ``final_path`` via temp file, fsync, and os.replace."""
    final_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = final_path.with_name(f"{final_path.name}.tmp.{os.getpid()}.{uuid4().hex}")
    try:
        with temp_path.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, final_path)
        _fsync_directory(final_path.parent)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant: {value}")


def validate_payload_bytes(payload: bytes) -> None:
    """Reject empty, HTML/gate, non-JSON, or non-finite JSON payloads before landing."""
    stripped = payload.lstrip(b"\xef\xbb\xbf").lstrip()
    if not stripped:
        raise ValueError("empty payload")
    if stripped[:1] != b"{":
        raise ValueError("payload is not a JSON object")
    try:
        json.loads(
            stripped.decode("utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"invalid JSON payload: {exc}") from exc


def validate_nonempty_bytes(payload: bytes) -> None:
    """Reject an empty or whitespace-only raw payload before landing."""
    if not payload.strip():
        raise ValueError("empty payload")


def land_named_gzip_raw(
    data_dir: Path,
    relative_path: str | Path,
    payload: bytes,
    *,
    validator: Callable[[bytes], None] = validate_payload_bytes,
) -> RawArtifact:
    """Validate and atomically land one gzipped payload at a safe named path.

    Args:
        data_dir: Root directory of local runtime data.
        relative_path: Relative POSIX-style Bronze file path ending in ``.gz``.
        payload: Exact uncompressed bytes received from the source.
        validator: Callable accepting uncompressed bytes and raising on bad input.

    Returns:
        The landed artifact. ``sha256`` is the SHA-256 of the stored gzip bytes.

    Raises:
        ValueError: If the path is absolute, escapes ``data_dir``, or is not
            a ``.gz`` file, or if payload validation fails.
        FileExistsError: If the target Bronze file already exists.
        RuntimeError: If the stored bytes fail read-back hash verification.
    """
    relative = Path(relative_path)
    if relative.is_absolute():
        raise ValueError(f"raw_path must be relative to data_dir: {relative_path!r}")
    relative_posix = relative.as_posix()
    if not relative_posix.endswith(".gz"):
        raise ValueError(f"raw_path must end with .gz: {relative_path!r}")
    root = data_dir.resolve()
    final_path = resolve_raw_path(root, relative_posix)
    validator(payload)
    if final_path.exists():
        raise FileExistsError(final_path)
    compressed = gzip.compress(payload, mtime=0)
    digest = hashlib.sha256(compressed).hexdigest()
    write_atomic(final_path, compressed)
    try:
        stored = read_raw(final_path, expected_sha256=digest)
        if stored != compressed:
            raise RuntimeError(f"raw read-back mismatch for {final_path}")
    except Exception:
        final_path.unlink(missing_ok=True)
        raise
    return RawArtifact(
        path=final_path,
        relative_path=final_path.relative_to(root).as_posix(),
        sha256=digest,
        byte_count=len(compressed),
    )


def land_raw(
    data_dir: Path,
    whoscored_match_id: int,
    payload: bytes,
    *,
    captured_at: datetime,
    validator: Callable[[bytes], None] = validate_payload_bytes,
) -> RawArtifact:
    """Validate and atomically land one immutable raw payload.

    Args:
        data_dir: Absolute root directory of local runtime data.
        whoscored_match_id: Source match identifier.
        payload: Exact bytes received from the source.
        captured_at: UTC instant used in the immutable file name.
        validator: Callable accepting bytes and raising ``ValueError`` on bad input.

    Returns:
        The landed artifact, including the POSIX path relative to ``data_dir``.
    """
    root = data_dir.resolve()
    validator(payload)
    stamp = captured_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    final_path = root / "bronze" / "whoscored" / f"match_id={whoscored_match_id}" / f"{stamp}.json"
    if final_path.exists():
        raise FileExistsError(final_path)
    write_atomic(final_path, payload)
    digest = hashlib.sha256(payload).hexdigest()
    return RawArtifact(
        path=final_path,
        relative_path=final_path.relative_to(root).as_posix(),
        sha256=digest,
        byte_count=len(payload),
    )


def land_gzip_raw(
    data_dir: Path,
    whoscored_match_id: int,
    payload: bytes,
    *,
    captured_at: datetime,
    validator: Callable[[bytes], None] = validate_payload_bytes,
) -> RawArtifact:
    """Validate and atomically land one gzipped raw HTML payload.

    The validator receives the uncompressed source bytes before anything is
    written. ``RawArtifact.sha256`` is the SHA-256 of the stored gzip bytes so
    ``read_raw`` can verify the exact Bronze file without recompressing.
    """
    root = data_dir.resolve()
    validator(payload)
    stamp = captured_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    final_path = (
        root / "bronze" / "whoscored" / f"match_id={whoscored_match_id}" / f"{stamp}.html.gz"
    )
    if final_path.exists():
        raise FileExistsError(final_path)
    compressed = gzip.compress(payload, mtime=0)
    write_atomic(final_path, compressed)
    digest = hashlib.sha256(compressed).hexdigest()
    return RawArtifact(
        path=final_path,
        relative_path=final_path.relative_to(root).as_posix(),
        sha256=digest,
        byte_count=len(compressed),
    )


def resolve_raw_path(data_dir: Path, raw_path: str) -> Path:
    """Resolve a stored POSIX raw path against ``data_dir`` safely.

    Raises:
        ValueError: If ``raw_path`` is absolute or escapes ``data_dir``.
    """
    if not raw_path or Path(raw_path).is_absolute():
        raise ValueError(f"raw_path must be relative to data_dir: {raw_path!r}")
    root = data_dir.resolve()
    candidate = (root / raw_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"raw_path escapes data_dir: {raw_path!r}") from exc
    return candidate


def read_raw(path: Path, *, expected_sha256: str | None = None) -> bytes:
    """Read a landed raw payload and verify its SHA-256 when supplied."""
    payload = path.read_bytes()
    if expected_sha256 is not None:
        actual = hashlib.sha256(payload).hexdigest()
        if actual != expected_sha256:
            raise ValueError(f"raw checksum mismatch for {path}: {actual} != {expected_sha256}")
    return payload
