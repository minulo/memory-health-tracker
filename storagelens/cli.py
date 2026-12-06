"""Command line interface. Every command is read-only.

Exit codes (stable, for agents):
  0  ok
  1  health warnings (or a usage error)
  2  health failures
  3  the input report is missing or has an unknown schema
"""

import argparse
import json
import os
import sys

from . import REPORT_SCHEMA, __version__
from .health import run_health
from .report import build_report, cleanup_script, diff_reports, metrics, prometheus_text
from .scan import scan

HERE = os.path.dirname(os.path.abspath(__file__))


def _gb(b):
    for unit, div in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if abs(b) >= div:
            return "%.1f %s" % (b / div, unit)
    return "%d B" % b


def _load(path):
    try:
        with open(path) as fh:
            rep = json.load(fh)
    except (OSError, ValueError) as exc:
        print("cannot read report %s: %s" % (path, exc), file=sys.stderr)
        raise SystemExit(3)
    if rep.get("schema") != REPORT_SCHEMA and rep.get("schema", "").split("/")[0] != "storagelens.report":
        print("unknown report schema %r" % rep.get("schema"), file=sys.stderr)
        raise SystemExit(3)
    return rep


def _health_exit(h):
    return {"ok": 0, "skipped": 0, "warn": 1, "fail": 2}.get((h or {}).get("overall"), 0)


def _print_summary(rep):
    s = rep["summary"]
    e = sys.stderr
    print("Scanned %s in %ss: %s files, %s." % (rep["scan"]["root"], rep["scan"]["duration_s"],
                                               rep["scan"]["files"], _gb(s["scanned_bytes"])), file=e)
    print("  Free now            %s" % _gb(s["free_bytes"]), file=e)
    print("  Safe to remove      %s (%d items)" % (_gb(s["safe_bytes"]), s["safe_items"]), file=e)
    print("  Needs review        %s (%d items)" % (_gb(s["review_bytes"]), s["review_items"]), file=e)
    print("  Free after cleanup  %s" % _gb(s["free_after_safe_cleanup_bytes"]), file=e)
    print("  Not scanned         %s (system, apps, other volumes)" % _gb(s["not_scanned_bytes"]), file=e)
    if s["unreadable_paths"]:
        print("  Unreadable paths    %d (see scan.unreadable; Full Disk Access may be needed)"
              % s["unreadable_paths"], file=e)
    for r in rep["recommendations"][:12]:
        print("  [%-6s] %8s  %s" % (r["safety"], _gb(r["bytes"]), r["title"]), file=e)
    h = rep.get("health")
    if h:
        print("Health: %s" % h["overall"].upper(), file=e)
        for c in h["checks"]:
            print("  [%-7s] %s: %s" % (c["status"], c["title"], c["summary"]), file=e)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="storagelens", description="Read-only Mac storage analyzer.")
    ap.add_argument("--version", action="version", version="storagelens " + __version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan", help="scan a folder (default: your home) and write a JSON report")
    p.add_argument("root", nargs="?", default="~")
    p.add_argument("-o", "--output", default="storagelens-report.json")
    p.add_argument("--health", action="store_true", help="also run the read-only health checks")
    p.add_argument("--deep", action="store_true",
                   help="with --health, also run 'diskutil verifyVolume' live (may freeze the Mac briefly)")
    p.add_argument("--log-window", default="24h", help="how far back to search the system log (e.g. 6h, 7d)")
    p.add_argument("--no-log", action="store_true", help="skip the system log search (it is the slowest check)")
    p.add_argument("--json", action="store_true", help="print the full report to stdout")

    p = sub.add_parser("health", help="run only the read-only health checks")
    p.add_argument("--deep", action="store_true")
    p.add_argument("--log-window", default="24h")
    p.add_argument("--no-log", action="store_true")

    p = sub.add_parser("cleanup", help="write a reviewable cleanup script; deletes nothing")
    p.add_argument("report")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--ids", help="comma-separated recommendation ids")
    g.add_argument("--safe", action="store_true", help="every recommendation marked safe")
    p.add_argument("-o", "--output", default="-")

    p = sub.add_parser("metrics", help="print the report's metrics")
    p.add_argument("report")
    p.add_argument("--format", choices=["json", "prom"], default="json")

    p = sub.add_parser("diff", help="compare two reports to see what grew")
    p.add_argument("old")
    p.add_argument("new")

    p = sub.add_parser("serve", help="open the explorer UI and JSON API on 127.0.0.1")
    p.add_argument("--report", help="load an existing report instead of scanning")
    p.add_argument("--root", default="~")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-health", action="store_true")
    p.add_argument("--open", action="store_true", help="open the UI in your default browser")

    sub.add_parser("schema", help="print the report JSON Schema")

    a = ap.parse_args(argv)

    if a.cmd == "scan":
        def progress(files, dirs, path):
            print("\r  %d files, %d folders... %s" % (files, dirs, path[-60:].ljust(60)),
                  end="", file=sys.stderr, flush=True)
        res = scan(a.root, progress=None if a.json else progress)
        print("\r" + " " * 100 + "\r", end="", file=sys.stderr)
        h = run_health(deep=a.deep, log_window=a.log_window, skip_log=a.no_log) if a.health else None
        rep = build_report(res, h)
        with open(a.output, "w") as fh:
            json.dump(rep, fh, indent=1)
        if a.json:
            json.dump(rep, sys.stdout, indent=1)
        else:
            _print_summary(rep)
            print("Report: %s" % os.path.abspath(a.output), file=sys.stderr)
        return _health_exit(h)

    if a.cmd == "health":
        h = run_health(deep=a.deep, log_window=a.log_window, skip_log=a.no_log)
        json.dump(h, sys.stdout, indent=1)
        print()
        return _health_exit(h)

    if a.cmd == "cleanup":
        rep = _load(a.report)
        ids = ([r["id"] for r in rep["recommendations"] if r["safety"] == "safe"] if a.safe
               else [i.strip() for i in a.ids.split(",") if i.strip()])
        unknown = set(ids) - {r["id"] for r in rep["recommendations"]}
        if unknown:
            print("unknown recommendation ids: %s" % ", ".join(sorted(unknown)), file=sys.stderr)
            return 1
        text = cleanup_script(rep, ids)
        if a.output == "-":
            sys.stdout.write(text)
        else:
            with open(a.output, "w") as fh:
                fh.write(text)
            print("Wrote %s. Read it, then run: bash %s   (dry run) and DRY_RUN=0 bash %s"
                  % (a.output, a.output, a.output), file=sys.stderr)
        return 0

    if a.cmd == "metrics":
        rep = _load(a.report)
        m = rep.get("metrics") or metrics(rep)
        if a.format == "prom":
            sys.stdout.write(prometheus_text(m))
        else:
            json.dump(m, sys.stdout, indent=1)
            print()
        return 0

    if a.cmd == "diff":
        json.dump(diff_reports(_load(a.old), _load(a.new)), sys.stdout, indent=1)
        print()
        return 0

    if a.cmd == "serve":
        from .server import State, already_running, port_free, serve
        if not port_free(a.port) and already_running(a.port):
            serve(None, a.port, open_browser=a.open)  # just points the browser at it
            return 0
        state = State(_load(a.report) if a.report else None, a.root)
        if not a.report:
            state.rescan(a.root, health=not a.no_health)
        serve(state, a.port, open_browser=a.open)
        return 0

    if a.cmd == "schema":
        with open(os.path.join(HERE, "report.schema.json")) as fh:
            sys.stdout.write(fh.read())
        return 0
    return 1
