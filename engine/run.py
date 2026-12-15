"""Command line entry point.

  python -m engine                 run every source that is due, then rebuild outputs
  python -m engine --force         run every source now
  python -m engine --only cmbs     run one source (cmbs, fdic, permits, jobs, population, sba504, nri)
  python -m engine --build-only    just rebuild data/output from what is on disk

Refresh cadence (hours) is set in SCHEDULE. A source that fails keeps its last good output,
and the error is recorded in data/state/runs.json and the manifest.
"""
from __future__ import annotations

import argparse
import sys
import traceback
from datetime import date

from . import build
from .common import Http, ensure_dirs, log, mark_run, due, setup_logging, CACHE, DATA
from .geo import get_matcher
from .sources import cmbs, extras, fdic, jobs, permits

SCHEDULE = {
    "cmbs": 20,             # new filings most business days
    "fdic": 24 * 7,         # quarterly data, check weekly
    "permits": 24 * 7,      # monthly data
    "jobs": 24 * 7,         # QCEW quarterly, LAUS monthly
    "population": 24 * 30,  # annual
    "sba504": 24 * 30,      # quarterly file
    "nri": 24 * 30,         # static
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", action="append", help="source(s) to run; repeat or comma-separate: " + ", ".join(SCHEDULE))
    ap.add_argument("--build-only", action="store_true")
    ap.add_argument("--max-new-cmbs", type=int, default=None, help="cap CMBS filings processed this run")
    args = ap.parse_args(argv)
    if args.only:
        args.only = [x.strip() for o in args.only for x in o.split(",") if x.strip()]
        bad = set(args.only) - set(SCHEDULE)
        if bad:
            ap.error(f"unknown source(s): {', '.join(sorted(bad))}")
    setup_logging()
    ensure_dirs(DATA, CACHE)
    today = date.today()

    failures = []
    if not args.build_only:
        matcher = get_matcher(Http())
        jobs_to_run = {
            "cmbs": lambda: cmbs.run(matcher=matcher, today=today, max_new=args.max_new_cmbs),
            "fdic": lambda: fdic.run(),
            "permits": lambda: permits.run(today=today),
            "jobs": lambda: jobs.run(today=today),
            "population": lambda: extras.run_population(Http(min_interval=0.2), today),
            "sba504": lambda: extras.run_sba504(Http(min_interval=0.2), matcher, today),
            "nri": lambda: extras.run_nri(Http()),
        }
        for name, fn in jobs_to_run.items():
            if args.only and name not in args.only:
                continue
            if not due(name, SCHEDULE[name], args.force or bool(args.only)):
                log.info("%s: up to date, skipping", name)
                continue
            log.info("==== %s ====", name)
            try:
                info = fn()
                mark_run(name, True, {"result": info})
            except Exception as e:
                log.error("%s failed: %s", name, e)
                traceback.print_exc()
                mark_run(name, False, {"error": f"{type(e).__name__}: {e}"})
                failures.append(name)
    build.run()
    if failures:
        log.error("sources that failed this run: %s", ", ".join(failures))
    # Fail the job only if everything failed, so partial progress is still saved.
    return 1 if failures and len(failures) == len(args.only or SCHEDULE) else 0


if __name__ == "__main__":
    sys.exit(main())
