"""Command line interface for the local-only WhoScored V1 pipeline."""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

from dataderby.analytics import AnalyticsStore
from dataderby.capture import (
    SeasonFeedRequest,
    StandingsCaptureRequest,
    capture_season_feed,
    capture_standings,
)
from dataderby.live_fetch import GateError, LiveFetcherConfig, LiveWhoScoredFetcher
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
from dataderby.whoscored_feeds import build_player_stats_url, build_team_stats_url
from dataderby.whoscored_parse import parse_finished_fixtures_for_month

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

    standings = sub.add_parser(
        "capture-standings", help="Capture one stage standings page into Bronze and DuckDB"
    )
    standings.add_argument("--url", required=True, help="Rendered stage standings page URL")
    standings.add_argument("--stage-id", type=int, required=True)
    standings.add_argument("--competition-id", type=int, required=True)
    standings.add_argument("--season-id", type=int, required=True)
    standings.add_argument(
        "--snapshot-date",
        default=None,
        help="Snapshot date as YYYY-MM-DD (default: current UTC date)",
    )

    season = sub.add_parser(
        "capture-season", help="Capture one season statistics feed into Bronze and DuckDB"
    )
    season.add_argument("--stage-id", type=int, required=True)
    season.add_argument(
        "--snapshot-date",
        default=None,
        help="Snapshot date as YYYY-MM-DD (default: current UTC date)",
    )
    season.add_argument(
        "--feed-kind",
        choices=("team_xg", "player_xg", "player_summary"),
        required=True,
    )
    season.add_argument("--field", default="Overall")
    season.add_argument("--filter-key", default="against=0&incPens=1")
    season.add_argument("--named-state", default="all")
    season.add_argument("--url", default=None, help="Explicit feed URL (built when omitted)")

    discover = sub.add_parser(
        "discover-fixtures",
        help="Discover finished fixtures for one month and enqueue them",
    )
    discover.add_argument("--url", required=True, help="WhoScored fixtures page URL")
    discover.add_argument("--month", required=True, help="Target month as YYYY-MM")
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


def _parse_snapshot_date(value: str | None) -> date:
    """Parse an optional ISO snapshot date, defaulting to the current UTC date."""
    if value is None:
        return utc_now().date()
    return datetime.strptime(value, "%Y-%m-%d").date()


def _parse_filter_flags(filter_key: str) -> dict[str, str]:
    """Split a canonical ``key=value&key=value`` filter key into a mapping."""
    flags: dict[str, str] = {}
    for pair in filter_key.split("&"):
        if not pair:
            continue
        key, separator, value = pair.partition("=")
        if not separator or not key:
            raise ValueError(f"invalid filter key: {filter_key}")
        flags[key] = value
    return flags


def _flag_text(name: str, value: str) -> str:
    """Normalize a filter flag (``0``/``1`` or ``true``/``false``) for feed URLs."""
    lowered = value.lower()
    if lowered in {"1", "true"}:
        return "true"
    if lowered in {"0", "false"}:
        return "false"
    raise ValueError(f"invalid {name} flag: {value}")


def _build_feed_url(*, feed_kind: str, stage_id: int, field: str, filter_key: str) -> str:
    """Build a season feed URL from CLI capture options."""
    if feed_kind == "team_xg":
        flags = _parse_filter_flags(filter_key)
        params = {
            "field": field,
            "incPens": _flag_text("incPens", flags.get("incPens", "1")),
            "against": _flag_text("against", flags.get("against", "0")),
        }
        return build_team_stats_url(params, stage_id=stage_id)
    if feed_kind == "player_xg":
        flags = _parse_filter_flags(filter_key)
        params = {
            "category": "xg-stats",
            "subcategory": "summary",
            "field": field,
            "incPens": _flag_text("incPens", flags.get("incPens", "1")),
        }
        return build_player_stats_url(params, stage_id=stage_id)
    if feed_kind == "player_summary":
        params = {
            "category": "summary",
            "field": field,
            "isMinApp": "false",
            "numberOfPlayersToPick": "1000",
        }
        return build_player_stats_url(params, stage_id=stage_id)
    raise ValueError(f"unsupported feed kind: {feed_kind}")


def _live_fetcher_config(settings: Settings) -> LiveFetcherConfig:
    """Build the live fetcher configuration from runtime settings."""
    return LiveFetcherConfig(
        edge_path=settings.live_edge_path,
        pause_seconds=settings.live_pause_seconds,
        wait_ms=settings.live_wait_ms,
    )


def _cmd_capture_standings(args: argparse.Namespace, settings: Settings) -> int:
    try:
        request = StandingsCaptureRequest(
            url=str(args.url),
            stage_id=int(args.stage_id),
            competition_id=int(args.competition_id),
            season_id=int(args.season_id),
            snapshot_date=_parse_snapshot_date(args.snapshot_date),
        )
    except ValueError as exc:
        print(f"capture-standings failed: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    analytics = _open_analytics(settings)
    try:
        with LiveWhoScoredFetcher(_live_fetcher_config(settings)) as fetcher:
            result = capture_standings(
                settings=settings,
                analytics=analytics,
                fetcher=fetcher,
                request=request,
                now=utc_now(),
            )
        print(
            f"standings_captured: rows={result.standings_rows} "
            f"raw={result.raw_path} table={result.table_id}"
        )
        return EXIT_OK
    except (GateError, RuntimeError, ValueError) as exc:
        print(f"capture-standings failed: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    finally:
        analytics.close()


def _cmd_capture_season(args: argparse.Namespace, settings: Settings) -> int:
    try:
        snapshot_date = _parse_snapshot_date(args.snapshot_date)
        feed_url = (
            str(args.url)
            if args.url is not None
            else _build_feed_url(
                feed_kind=str(args.feed_kind),
                stage_id=int(args.stage_id),
                field=str(args.field),
                filter_key=str(args.filter_key),
            )
        )
        request = SeasonFeedRequest(
            stage_id=int(args.stage_id),
            snapshot_date=snapshot_date,
            feed_kind=args.feed_kind,
            field=str(args.field),
            filter_key=str(args.filter_key),
            named_state=str(args.named_state),
            url=feed_url,
        )
    except ValueError as exc:
        print(f"capture-season failed: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    ops = _open_ops(settings)
    ops.close()
    analytics = _open_analytics(settings)
    try:
        with LiveWhoScoredFetcher(_live_fetcher_config(settings)) as fetcher:
            result = capture_season_feed(
                settings=settings,
                analytics=analytics,
                fetcher=fetcher,
                request=request,
                now=utc_now(),
            )
        print(
            f"season_feed_captured: rows={result.rows_upserted} "
            f"raw={result.raw_path} resumed_from_bronze={result.resumed_from_bronze}"
        )
        return EXIT_OK
    except (GateError, RuntimeError, ValueError) as exc:
        print(f"capture-season failed: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    finally:
        analytics.close()


def _validate_month(value: str) -> str:
    """Validate a ``YYYY-MM`` month argument."""
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise ValueError(f"invalid month (expected YYYY-MM): {value!r}")
    datetime.strptime(value, "%Y-%m")
    return value


def _cmd_discover_fixtures(args: argparse.Namespace, settings: Settings) -> int:
    try:
        month = _validate_month(str(args.month))
    except ValueError as exc:
        print(f"discover-fixtures failed: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    ops = _open_ops(settings)
    try:
        with LiveWhoScoredFetcher(_live_fetcher_config(settings)) as fetcher:
            status, raw = fetcher.capture_page_html(str(args.url))
        if status != 200:
            print(f"discover-fixtures failed: fixtures HTTP {status}", file=sys.stderr)
            return EXIT_FAILURE
        matches = parse_finished_fixtures_for_month(raw, month=month)
        inserted = 0
        for match in matches:
            if ops.enqueue(match.whoscored_match_id, match.kickoff_utc):
                inserted += 1
        print(f"discovered: count={len(matches)}")
        print(f"enqueued: {inserted}")
        for match in matches:
            print(
                f"match_id={match.whoscored_match_id} kickoff={match.kickoff_utc} "
                f"home={match.home_team_name} away={match.away_team_name} "
                f"score={match.score}"
            )
        return EXIT_OK
    except (GateError, RuntimeError, ValueError) as exc:
        print(f"discover-fixtures failed: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    finally:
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
    if args.command == "capture-standings":
        return _cmd_capture_standings(args, settings)
    if args.command == "capture-season":
        return _cmd_capture_season(args, settings)
    if args.command == "discover-fixtures":
        return _cmd_discover_fixtures(args, settings)
    parser.error(f"unknown command: {args.command}")
    return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
