"""Turn a scan (and optional health run) into the versioned JSON report.

The report is the contract with agents and the UI. Its shape is described in
schema/report.schema.json and only changes with a new REPORT_SCHEMA version.
"""

import datetime as _dt
import os
import platform
import shlex
from typing import Dict, List, Optional

from . import REPORT_SCHEMA, __version__
from .rules import CATEGORIES, RULES_BY_ID
from .scan import Node, ScanResult, claimed_bytes


def _node_json(n: Node, min_bytes: int, depth: int, max_depth: int, max_children: int) -> Dict:
    rule = RULES_BY_ID.get(n.rule) if n.rule else None
    d = {"name": n.name, "path": n.path, "kind": n.kind, "bytes": n.size,
         "apparent_bytes": n.apparent, "files": n.files}
    if rule:
        d["rule"] = rule.id
        d["category"] = rule.category
        d["safety"] = rule.safety
    if n.mtime:
        d["mtime"] = int(n.mtime)
    if depth < max_depth and n.children:
        kids = sorted(n.children, key=lambda c: -c.size)
        shown, rest, rest_n = [], 0, 0
        for c in kids:
            if len(shown) < max_children and (c.size >= min_bytes or c.rule and c.size >= min_bytes // 4):
                shown.append(_node_json(c, min_bytes, depth + 1, max_depth, max_children))
            else:
                rest += c.size
                rest_n += 1
        small = n.folded + rest
        if shown and small > 0:
            shown.append({"name": "(%d smaller items)" % (rest_n) if rest_n else "(files)",
                          "path": n.path, "kind": "aggregate", "bytes": small, "files": 0})
        if shown:
            d["children"] = shown
    return d


def _volume_stats(path: str) -> Dict:
    st = os.statvfs(path)
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    return {"path": path, "total_bytes": total, "free_bytes": free, "used_bytes": total - free}


def build_recommendations(scan: ScanResult) -> List[Dict]:
    groups: Dict[str, Dict] = {}
    for n in scan.claims:
        rule = RULES_BY_ID[n.rule]
        g = groups.setdefault(rule.id, {
            "id": rule.id, "title": rule.title, "category": rule.category,
            "category_label": CATEGORIES.get(rule.category, rule.category),
            "safety": rule.safety, "rationale": rule.rationale,
            "tool_command": rule.tool_command, "bytes": 0, "paths": []})
        b = claimed_bytes(n)
        g["bytes"] += b
        g["paths"].append({"path": n.path, "bytes": b,
                           "mtime": int(n.mtime) if n.mtime else None})
    out = []
    for g in groups.values():
        if g["bytes"] <= 0:
            continue
        g["paths"].sort(key=lambda p: -p["bytes"])
        g["path_count"] = len(g["paths"])
        g["paths"] = g["paths"][:200]
        out.append(g)
    out.sort(key=lambda g: (g["safety"] != "safe", -g["bytes"]))
    return out


def build_report(scan: ScanResult, health: Optional[Dict] = None, min_frac: float = 0.002,
                 max_depth: int = 7, max_children: int = 40) -> Dict:
    root = scan.root
    vol = _volume_stats(root.path)
    recs = build_recommendations(scan)
    safe = sum(r["bytes"] for r in recs if r["safety"] == "safe")
    review = sum(r["bytes"] for r in recs if r["safety"] == "review")
    not_scanned = max(0, vol["used_bytes"] - root.size)
    min_bytes = max(int(root.size * min_frac), 1024 * 1024)
    cat_totals: Dict[str, int] = {}
    for r in recs:
        cat_totals[r["category"]] = cat_totals.get(r["category"], 0) + r["bytes"]
    summary = {
        "scanned_bytes": root.size,
        "free_bytes": vol["free_bytes"],
        "safe_bytes": safe, "safe_items": sum(1 for r in recs if r["safety"] == "safe"),
        "review_bytes": review, "review_items": sum(1 for r in recs if r["safety"] == "review"),
        "free_after_safe_cleanup_bytes": vol["free_bytes"] + safe,
        "not_scanned_bytes": not_scanned,
        "unreadable_paths": len(scan.errors),
        "by_category": cat_totals,
    }
    report = {
        "schema": REPORT_SCHEMA,
        "tool": {"name": "storagelens", "version": __version__},
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "host": {"system": platform.system(), "release": platform.release(),
                 "mac_ver": platform.mac_ver()[0] or None, "machine": platform.machine()},
        "scan": {"root": root.path, "duration_s": scan.duration_s, "files": scan.files,
                 "dirs": scan.dirs, "allocated_bytes": root.size, "apparent_bytes": root.apparent,
                 "size_measure": "allocated (st_blocks*512), hard links counted once, symlinks not followed",
                 "unreadable": scan.errors[:500], "unreadable_count": len(scan.errors),
                 "skipped_mounts": scan.skipped_mounts},
        "volume": vol,
        "summary": summary,
        "categories": CATEGORIES,
        "recommendations": recs,
        "tree": _node_json(root, min_bytes, 0, max_depth, max_children),
        "health": health,
        "caveats": [
            "APFS clones share blocks, but stat() cannot see sharing, so cloned files are counted in full.",
            "not_scanned_bytes is volume used space minus scanned bytes; it covers the system, apps, "
            "other users, other APFS volumes in the container, snapshots and purgeable space.",
            "Folders macOS privacy protection (TCC) blocks are listed in scan.unreadable; grant the "
            "terminal Full Disk Access to include them.",
            "Health checks look for file-system and index damage, not RAM faults.",
        ],
    }
    report["metrics"] = metrics(report)
    return report


def metrics(report: Dict) -> Dict[str, float]:
    """Flat, stable metric names an agent (or Prometheus) can track over time."""
    s = report["summary"]
    m = {
        "storagelens_scanned_bytes": s["scanned_bytes"],
        "storagelens_volume_total_bytes": report["volume"]["total_bytes"],
        "storagelens_volume_free_bytes": s["free_bytes"],
        "storagelens_volume_free_ratio": round(s["free_bytes"] / max(report["volume"]["total_bytes"], 1), 4),
        "storagelens_reclaimable_safe_bytes": s["safe_bytes"],
        "storagelens_reclaimable_review_bytes": s["review_bytes"],
        "storagelens_not_scanned_bytes": s["not_scanned_bytes"],
        "storagelens_unreadable_paths": s["unreadable_paths"],
        "storagelens_scan_files": report["scan"]["files"],
        "storagelens_scan_duration_seconds": report["scan"]["duration_s"],
    }
    for cat, b in s["by_category"].items():
        m["storagelens_category_bytes{category=\"%s\"}" % cat] = b
    h = report.get("health")
    if h:
        level = {"ok": 0, "skipped": 0, "warn": 1, "fail": 2}.get(h.get("overall"), 1)
        m["storagelens_health_overall"] = level
        for c in h.get("checks", []):
            m["storagelens_health_check{id=\"%s\"}" % c["id"]] = {
                "ok": 0, "info": 0, "skipped": -1, "error": -1, "warn": 1, "fail": 2}.get(c["status"], -1)
    return m


def prometheus_text(m: Dict[str, float]) -> str:
    return "".join("%s %s\n" % (k, v) for k, v in m.items())


def cleanup_script(report: Dict, ids: List[str], home: Optional[str] = None) -> str:
    """A bash script for a person to read, then run. Dry run unless DRY_RUN=0."""
    home = home or report["scan"]["root"]
    recs = {r["id"]: r for r in report["recommendations"]}
    chosen = [recs[i] for i in ids if i in recs]
    total = sum(r["bytes"] for r in chosen)
    L = ["#!/bin/bash",
         "# StorageLens cleanup script, generated %s" % report["generated_at"],
         "# Frees about %.1f GB across %d item(s), measured at scan time." % (total / 1e9, len(chosen)),
         "#",
         "# READ THIS SCRIPT BEFORE RUNNING IT. StorageLens never deletes anything itself.",
         "# By default it only prints what it would do. To act:   DRY_RUN=0 bash this-script.sh",
         "set -uo pipefail",
         "DRY_RUN=${DRY_RUN:-1}",
         "HOME_ROOT=%s" % shlex.quote(home),
         "run() { if [ \"$DRY_RUN\" = 1 ]; then echo \"[dry-run] $*\"; else echo \"+ $*\"; \"$@\"; fi; }",
         "remove() {",
         "  local p=\"$1\"",
         "  case \"$p\" in \"$HOME_ROOT\"/*) ;; *) echo \"refusing: $p is outside $HOME_ROOT\"; return 1;; esac",
         "  [ -e \"$p\" ] || { echo \"skip (gone): $p\"; return 0; }",
         "  run rm -rf -- \"$p\"",
         "}",
         ""]
    for r in chosen:
        L.append("# --- %s (%s, %.2f GB, %s)" % (r["title"], r["safety"], r["bytes"] / 1e9, r["category_label"]))
        L.append("# %s" % r["rationale"])
        cmd = r.get("tool_command")
        if cmd and "#" not in cmd:
            tool = cmd.split()[0]
            L.append("if command -v %s >/dev/null 2>&1; then" % tool)
            L.append("  run %s" % cmd)
            L.append("else")
            for p in r["paths"]:
                L.append("  remove %s" % shlex.quote(p["path"]))
            L.append("fi")
        elif cmd:
            L.append("# Suggested instead of deleting files: %s" % cmd)
            for p in r["paths"]:
                L.append("# remove %s   # uncomment after reviewing" % shlex.quote(p["path"]))
        else:
            for p in r["paths"]:
                prefix = "" if r["safety"] == "safe" else "# "
                L.append("%sremove %s%s" % (prefix, shlex.quote(p["path"]),
                                             "" if not prefix else "   # review first, then uncomment"))
        L.append("")
    L.append("echo \"Done. Re-run 'python3 -m storagelens scan' to measure the result.\"")
    return "\n".join(L) + "\n"


def diff_reports(old: Dict, new: Dict, top: int = 25) -> Dict:
    """What grew or shrank between two reports, for tracking storage over time."""
    def flatten(n, acc):
        if n.get("kind") in ("dir", "file") and n.get("path"):
            acc[n["path"]] = n["bytes"]
        for c in n.get("children", []):
            flatten(c, acc)
        return acc
    a, b = flatten(old["tree"], {}), flatten(new["tree"], {})
    deltas = []
    for p in set(a) | set(b):
        d = b.get(p, 0) - a.get(p, 0)
        if d:
            deltas.append({"path": p, "before": a.get(p), "after": b.get(p), "delta_bytes": d})
    deltas.sort(key=lambda x: -abs(x["delta_bytes"]))
    return {
        "schema": "storagelens.diff/1",
        "from": old["generated_at"], "to": new["generated_at"],
        "metric_deltas": {k: new["metrics"].get(k, 0) - old["metrics"].get(k, 0)
                          for k in set(old["metrics"]) | set(new["metrics"])
                          if isinstance(new["metrics"].get(k, 0), (int, float))},
        "top_changes": deltas[:top],
        "note": "Paths are compared at the depth the reports kept; deep small changes are folded into parents.",
    }
