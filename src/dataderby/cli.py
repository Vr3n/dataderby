"""Command line interface for the local-only WhoScored V1 pipeline."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from dataderby.analytics import AnalyticsStore
from dataderby.live_fetch import LiveFetcherConfig, LiveWhoScoredFetcher
from dataderby.metrics import collect_essential_run_metrics
from dataderby.ops import OpsStore
from dataderby.pipeline import (
    DirectoryFetcher,
    Fetcher,
    WorkerLocked,
    new_run_id,
    run_due,
)
from dataderby.settings import Settings
from dataderby.timeutil import utc_now

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIG = 4
EXIT_LOCKED = 5


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dataderby")
    parser.add_argument("--data-dir", default="data", help="Local runtime data directory")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Create the SQLite and DuckDB databases")

    enqueue = sub.add_parser("enqueue", help="Queue one WhoScored match")
    enqueue.add_argument("--match-id", type=int, required=True)
    enqueue.add_argument("--kickoff-time", required=True)
    enqueue.add_argument("--competition-id", type=int)
    enqueue.add_argument("--season-id", type=int)

    status = sub.add_parser("status", help="Show job counts, recent events, and failed jobs")
    status.add_argument("--json", action="store_true")

    process = sub.add_parser("process", help="Process due jobs from local payloads or live source")
    process_source = process.add_mutually_exclusive_group(required=True)
    process_source.add_argument("--payload-dir", type=Path)
    process_source.add_argument(
        "--live",
        action="store_true",
        help="Fetch due matches through the live Patchright/WhoScored adapter",
    )
    process.add_argument("--limit", type=int, default=None)

    requeue = sub.add_parser("requeue", help="Requeue failed jobs for another attempt")
    group = requeue.add_mutually_exclusive_group(required=True)
    group.add_argument("--match-id", type=int, action="append", dest="match_ids")
    group.add_argument("--all-failed", action="store_true")

    metrics = sub.add_parser("metrics", help="Print essential V1 run metrics")
    metrics.add_argument("--json", action="store_true")
    return parser


def _settings(args: argparse.Namespace) -> Settings:
    return Settings(data_dir=Path(str(args.data_dir)))


def _open_ops(settings: Settings) -> OpsStore:
    return OpsStore(
        settings.ops_db,
        post_match_offset_minutes=settings.initial_post_match_offset_minutes,
    )


def _open_analytics(settings: Settings) -> AnalyticsStore:
    return AnalyticsStore(settings.analytics_db)


def _cmd_init(settings: Settings) -> int:
    ops = _open_ops(settings)
    analytics = _open_analytics(settings)
    try:
        print(f"ops: {settings.ops_db}")
        print(f"analytics: {settings.analytics_db}")
        print(f"bronze: {settings.bronze_dir}")
    finally:
        analytics.close()
        ops.close()
    return EXIT_OK


def _cmd_enqueue(args: argparse.Namespace, settings: Settings) -> int:
    ops = _open_ops(settings)
    try:
        created = ops.enqueue(
            int(args.match_id),
            str(args.kickoff_time),
            whoscored_competition_id=args.competition_id,
            whoscored_season_id=args.season_id,
        )
        print("enqueued" if created else "already_queued")
    except ValueError as exc:
        print(f"invalid kickoff time: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    finally:
        ops.close()
    return EXIT_OK


def _cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    ops = _open_ops(settings)
    try:
        counts = ops.counts()
        events = ops.list_events()
        failed = ops.list_failed_jobs()
        if args.json:
            payload = {
                "counts": counts,
                "events": [
                    {
                        "event_id": event.event_id,
                        "whoscored_match_id": event.whoscored_match_id,
                        "old_status": event.old_status,
                        "new_status": event.new_status,
                        "attempt": event.attempt,
                        "error_code": event.error_code,
                        "created_at": event.created_at,
                    }
                    for event in events
                ],
                "failed_jobs": [
                    {
                        "whoscored_match_id": job.whoscored_match_id,
                        "last_error": job.last_error,
                        "updated_at": job.updated_at,
                    }
                    for job in failed
                ],
            }
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(f"jobs: {json.dumps(counts, sort_keys=True)}")
            print(f"events: {len(events)}")
            print(f"failed_jobs: {len(failed)}")
            for job in failed:
                print(f"  {job.whoscored_match_id}: {job.last_error}")
    finally:
        ops.close()
    return EXIT_OK


def _cmd_process(args: argparse.Namespace, settings: Settings) -> int:
    payload_dir: Path | None = None
    if not args.live:
        payload_dir = Path(str(args.payload_dir))
        if not payload_dir.is_dir():
            print(f"payload directory does not exist: {payload_dir}", file=sys.stderr)
            return EXIT_CONFIG
    ops = _open_ops(settings)
    analytics = _open_analytics(settings)
    run_id = new_run_id(utc_now())
    live_fetcher: LiveWhoScoredFetcher | None = None
    try:
        fetcher: Fetcher
        if args.live:
            live_fetcher = LiveWhoScoredFetcher(
                LiveFetcherConfig(
                    edge_path=settings.live_edge_path,
                    pause_seconds=settings.live_pause_seconds,
                    wait_ms=settings.live_wait_ms,
                )
            )
            fetcher = live_fetcher
        else:
            assert payload_dir is not None
            fetcher = DirectoryFetcher(payload_dir)
        try:
            outcomes = run_due(
                ops,
                analytics,
                settings,
                fetcher,
                max_jobs=args.limit,
                run_id=run_id,
            )
        except WorkerLocked as exc:
            print(f"lock held: {exc}", file=sys.stderr)
            return EXIT_LOCKED
        for outcome in outcomes:
            print(
                f"{outcome.whoscored_match_id}: {outcome.action} "
                f"(status={outcome.status}, players={outcome.player_rows}, "
                f"standings={outcome.standings_rows})"
            )
        print(f"processed: {len(outcomes)}")
        print(f"metrics: {settings.run_metrics_path(run_id)}")
        terminal_failures = [
            outcome for outcome in outcomes if outcome.action in {"failed", "parse_failed"}
        ]
        return EXIT_FAILURE if terminal_failures else EXIT_OK
    finally:
        if live_fetcher is not None:
            live_fetcher.close()
        analytics.close()
        ops.close()


def _cmd_requeue(args: argparse.Namespace, settings: Settings) -> int:
    ops = _open_ops(settings)
    try:
        if args.all_failed:
            jobs = ops.requeue_all_failed()
            ids = [job.whoscored_match_id for job in jobs]
            print(f"requeued: {len(ids)}")
            if ids:
                print("ids: " + ", ".join(str(match_id) for match_id in ids))
            return EXIT_OK
        requeued: list[int] = []
        for match_id in args.match_ids or []:
            try:
                job = ops.requeue(int(match_id))
            except (KeyError, ValueError) as exc:
                print(f"cannot requeue {match_id}: {exc}", file=sys.stderr)
                return EXIT_CONFIG
            requeued.append(job.whoscored_match_id)
        print(f"requeued: {', '.join(str(match_id) for match_id in requeued)}")
        return EXIT_OK
    finally:
        ops.close()


def _cmd_metrics(args: argparse.Namespace, settings: Settings) -> int:
    ops = _open_ops(settings)
    analytics = _open_analytics(settings)
    try:
        metrics = collect_essential_run_metrics(
            ops=ops,
            analytics=analytics,
            now=utc_now(),
            stale_lease_minutes=settings.stale_lease_minutes,
        )
        if args.json:
            print(json.dumps(metrics.to_dict(), indent=2, sort_keys=True))
        else:
            state_json = json.dumps(metrics.match_jobs_by_explicit_state, sort_keys=True)
            implicit_json = json.dumps(metrics.implicit_substate_counts, sort_keys=True)
            print(f"match_jobs_total: {metrics.match_jobs_total}")
            print(f"match_jobs_by_explicit_state: {state_json}")
            print(f"unexpected_transition_count: {len(metrics.unexpected_transition_counts)}")
            print(f"implicit_substate_counts: {implicit_json}")
            print(
                "player_mappings_needing_review_count: "
                f"{metrics.player_mappings_needing_review_count}"
            )
            print(f"player_match_rows: {metrics.player_match_rows}")
            print(f"standings_rows: {metrics.standings_rows}")
        return EXIT_OK
    finally:
        analytics.close()
        ops.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Run the local-only CLI.

    Args:
        argv: Argument list. Defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code.
    """
    parser = _parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    settings = _settings(args)
    if args.command == "init":
        return _cmd_init(settings)
    if args.command == "enqueue":
        return _cmd_enqueue(args, settings)
    if args.command == "status":
        return _cmd_status(args, settings)
    if args.command == "process":
        return _cmd_process(args, settings)
    if args.command == "requeue":
        return _cmd_requeue(args, settings)
    if args.command == "metrics":
        return _cmd_metrics(args, settings)
    parser.error(f"unknown command: {args.command}")
    return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
