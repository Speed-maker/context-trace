from __future__ import annotations

import argparse
from pathlib import Path

from compare_tools.organizer import (
    collect_batch_pairs,
    ensure_compare_layout,
    organize_batch,
    organize_turn,
)
from compare_tools.reporter import write_session_report


DEFAULT_COMPARE_ROOT = Path("context-compare")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Organize and compare OpenClaw native vs lossless-claw contexts."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    organize = subparsers.add_parser(
        "organize", help="Copy one captured turn into the compare workspace."
    )
    organize.add_argument("--source", required=True, choices=["native", "lossless"])
    organize.add_argument("--session", required=True, help="Session name such as session-001")
    organize.add_argument("--turn", required=True, type=int, help="Turn number, e.g. 1")
    organize.add_argument("--request", required=True, help="Path to *_request.json")
    organize.add_argument("--response", help="Path to *_response.txt")
    organize.add_argument("--root", default=str(DEFAULT_COMPARE_ROOT))

    collect_batch = subparsers.add_parser(
        "collect-batch",
        help="Copy one batch directory into the compare workspace and auto-number turns.",
    )
    collect_batch.add_argument("--source", required=True, choices=["native", "lossless"])
    collect_batch.add_argument(
        "--session", required=True, help="Session name such as session-001"
    )
    collect_batch.add_argument(
        "--from",
        dest="from_dir",
        required=True,
        help="Directory containing *_request.json and *_response.txt pairs",
    )
    collect_batch.add_argument("--root", default=str(DEFAULT_COMPARE_ROOT))
    collect_batch.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing turn files in the target session.",
    )
    collect_batch.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview matched pairs and target turn numbers without copying files.",
    )

    report = subparsers.add_parser(
        "report", help="Generate one Markdown report for a paired session."
    )
    report.add_argument("--session", required=True, help="Session name such as session-001")
    report.add_argument("--root", default=str(DEFAULT_COMPARE_ROOT))
    report.add_argument(
        "--verbose",
        action="store_true",
        help="Render a fuller report with more diff snippets.",
    )

    init_cmd = subparsers.add_parser(
        "init", help="Create the default compare workspace layout."
    )
    init_cmd.add_argument("--root", default=str(DEFAULT_COMPARE_ROOT))
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "init":
        compare_root = Path(args.root)
        ensure_compare_layout(compare_root)
        print(f"Initialized compare workspace: {compare_root.resolve()}")
        return 0

    if args.command == "organize":
        compare_root = Path(args.root)
        request_path = Path(args.request)
        response_path = Path(args.response) if args.response else None
        request_target, response_target = organize_turn(
            compare_root=compare_root,
            source=args.source,
            session_name=args.session,
            turn_number=args.turn,
            request_path=request_path,
            response_path=response_path,
        )
        print(f"Saved request -> {request_target}")
        if response_target is not None:
            print(f"Saved response -> {response_target}")
        return 0

    if args.command == "collect-batch":
        compare_root = Path(args.root)
        batch_dir = Path(args.from_dir)
        pairs = collect_batch_pairs(batch_dir)
        if not pairs:
            parser.error(f"No *_request.json files found in {batch_dir}")

        if args.dry_run:
            print(f"Batch source: {batch_dir.resolve()}")
            print(f"Matched turns: {len(pairs)}")
            for index, (request_path, response_path) in enumerate(pairs, start=1):
                print(f"turn-{index:03d}: request={request_path.name}")
                if response_path is None:
                    print("  response=<missing>")
                else:
                    print(f"  response={response_path.name}")
            return 0

        results = organize_batch(
            compare_root=compare_root,
            source=args.source,
            session_name=args.session,
            batch_dir=batch_dir,
            overwrite=args.overwrite,
        )
        imported_root = compare_root / (
            "openclaw-native" if args.source == "native" else "lossless-claw"
        ) / args.session
        print(f"Imported {len(results)} turns into {imported_root}")
        for turn_number, request_target, response_target in results:
            print(f"turn-{turn_number:03d}: {request_target.name}")
            if response_target is None:
                print("  response=<missing>")
            else:
                print(f"  response={response_target.name}")
        return 0

    if args.command == "report":
        compare_root = Path(args.root)
        report_path = write_session_report(
            compare_root, args.session, verbose=args.verbose
        )
        print(f"Generated report -> {report_path}")
        return 0

    parser.error("Unsupported command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
