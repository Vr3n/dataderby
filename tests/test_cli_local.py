"""CLI tests for the local-only Phase 0 pipeline."""

import json
from pathlib import Path

import pytest

from dataderby.cli import main
from dataderby.pipeline import worker_lock
from dataderby.settings import Settings


def _payload(match_id: int) -> bytes:
    return json.dumps(
        {
            "schema_version": 1,
            "whoscored_match_id": match_id,
            "players": [
                {
                    "whoscored_player_id": 7,
                    "whoscored_team_id": 10,
                    "shots": 2,
                    "xg": 0.1,
                }
            ],
        }
    ).encode("utf-8")


def _enqueue(data_dir: Path, match_id: int) -> int:
    return main(
        [
            "--data-dir",
            str(data_dir),
            "enqueue",
            "--match-id",
            str(match_id),
            "--kickoff-time",
            "2026-12-22T10:00:00Z",
        ]
    )


def test_cli_init_enqueue_status_and_process(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "data"
    payload_dir = tmp_path / "inbox"
    payload_dir.mkdir()
    (payload_dir / "142.json").write_bytes(_payload(142))

    assert main(["--data-dir", str(data_dir), "init"]) == 0
    assert (data_dir / "ops.sqlite3").exists()
    assert (data_dir / "analytics.duckdb").exists()

    assert _enqueue(data_dir, 142) == 0
    assert _enqueue(data_dir, 142) == 0
    assert main(["--data-dir", str(data_dir), "process", "--payload-dir", str(payload_dir)]) == 0
    assert main(["--data-dir", str(data_dir), "status", "--json"]) == 0
    captured = capsys.readouterr()
    status_payload = json.loads(captured.out[captured.out.index("{") :])
    assert status_payload["counts"] == {"parsed": 1}
    assert status_payload["failed_jobs"] == []


def test_cli_terminal_failure_exits_nonzero_and_status_lists_failed_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "data"
    payload_dir = tmp_path / "inbox"
    payload_dir.mkdir()
    bad = json.loads(_payload(142).decode("utf-8"))
    bad["unknown_drift"] = True
    (payload_dir / "142.json").write_text(json.dumps(bad), encoding="utf-8")

    assert _enqueue(data_dir, 142) == 0
    code = main(["--data-dir", str(data_dir), "process", "--payload-dir", str(payload_dir)])
    assert code == 1
    assert main(["--data-dir", str(data_dir), "status", "--json"]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out[captured.out.index("{") :])
    assert payload["counts"] == {"failed": 1}
    assert payload["failed_jobs"][0]["whoscored_match_id"] == 142
    assert payload["failed_jobs"][0]["last_error"] == "invalid_payload"


def test_cli_requeue_specific_and_all_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "data"
    payload_dir = tmp_path / "inbox"
    payload_dir.mkdir()
    for match_id in (142, 143):
        (payload_dir / f"{match_id}.json").write_text(
            json.dumps({"schema_version": 1, "whoscored_match_id": match_id, "players": []}),
            encoding="utf-8",
        )
        assert _enqueue(data_dir, match_id) == 0
    assert main(["--data-dir", str(data_dir), "process", "--payload-dir", str(payload_dir)]) == 1
    assert main(["--data-dir", str(data_dir), "requeue", "--match-id", "142"]) == 0
    assert "requeued: 142" in capsys.readouterr().out
    assert main(["--data-dir", str(data_dir), "requeue", "--all-failed"]) == 0
    assert "requeued: 1" in capsys.readouterr().out
    assert main(["--data-dir", str(data_dir), "status", "--json"]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out[captured.out.index("{") :])
    assert payload["counts"] == {"pending": 2}


def test_cli_process_exits_cleanly_when_worker_lock_is_held(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    payload_dir = tmp_path / "inbox"
    payload_dir.mkdir()
    settings = Settings(data_dir=data_dir)
    assert _enqueue(data_dir, 142) == 0
    with worker_lock(settings.worker_lock_path):
        code = main(["--data-dir", str(data_dir), "process", "--payload-dir", str(payload_dir)])
    assert code == 5


def test_cli_process_rejects_missing_payload_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    assert _enqueue(data_dir, 142) == 0
    code = main(
        ["--data-dir", str(data_dir), "process", "--payload-dir", str(tmp_path / "missing")]
    )
    assert code == 4


def test_cli_enqueue_rejects_invalid_kickoff(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    code = main(
        [
            "--data-dir",
            str(data_dir),
            "enqueue",
            "--match-id",
            "142",
            "--kickoff-time",
            "not-a-date",
        ]
    )
    assert code == 4
