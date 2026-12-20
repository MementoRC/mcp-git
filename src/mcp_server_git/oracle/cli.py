"""``mcp-git-oracle``: command line for the systemd ``--user`` timer (#398).

``run-once`` sweeps every open PR (and merge-queue entry) of the repos in
oracle.toml. One line per PR goes to stdout (journald); the exit status is 1
when any line is an error and 0 otherwise ("not ready" is not an error).
"""

import argparse
import asyncio
from collections.abc import Sequence

from .config import OracleConfigError, load_config
from .timer import run_once

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcp-git-oracle", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    once = sub.add_parser("run-once", help="one pass over every open PR")
    once.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="OWNER/NAME",
        help="only this configured repo (repeatable)",
    )
    once.add_argument(
        "--dry-run",
        action="store_true",
        help="compute decisions only; post and rerun nothing",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        config = load_config()
    except OracleConfigError as exc:
        print(f"config error: {exc}", flush=True)
        return 1
    lines = asyncio.run(run_once(config, only=args.repo, dry_run=args.dry_run))
    for line in lines:
        print(line.render(), flush=True)
    return 1 if any(line.is_error for line in lines) else 0


if __name__ == "__main__":
    raise SystemExit(main())
