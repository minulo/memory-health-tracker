"""Read-only integrity and health checks for a Mac's storage.

Scope: "corruption" here means damage to the on-disk file system (APFS
metadata such as its B-trees, object map and snapshots), a broken Signed
System Volume seal, a failing SSD, or a broken Spotlight index. It does NOT
cover RAM faults; Apple Diagnostics is the tool for memory hardware.

Every default check only reads: it runs status/listing commands or reads log
files. Nothing here calls sudo. The one heavier check (diskutil verifyVolume)
runs only with deep=True, because fsck_apfs's own man page warns that live
verification "may cause your system to stop responding".

Each check returns a dict with a stable shape (see schema/report.schema.json):
  id, title, status (ok|info|warn|fail|skipped|error), summary, evidence,
  commands, docs, interpretation_confidence (documented|inferred)
"""

import datetime as _dt
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
from typing import Dict, List, Optional

STATUS_ORDER = {"ok": 0, "info": 0, "skipped": 0, "error": 1, "warn": 1, "fail": 2}


def _run(cmd: List[str], timeout: int = 60) -> Dict:
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return {"cmd": " ".join(cmd), "rc": p.returncode,
                "out": p.stdout.decode("utf-8", "replace"),
                "err": p.stderr.decode("utf-8", "replace")}
    except FileNotFoundError:
        return {"cmd": " ".join(cmd), "rc": 127, "out": "", "err": "command not found"}
    except subprocess.TimeoutExpired:
        return {"cmd": " ".join(cmd), "rc": 124, "out": "", "err": "timed out after %ss" % timeout}


def _check(id, title, status, summary, evidence=None, commands=None, docs=None,
           confidence="documented"):
    return {"id": id, "title": title, "status": status, "summary": summary,
            "evidence": evidence or {}, "commands": commands or [], "docs": docs or [],
            "interpretation_confidence": confidence}


def _is_mac() -> bool:
    return platform.system() == "Darwin"


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------

def check_smart(volume="/") -> Dict:
    r = _run(["diskutil", "info", "-plist", volume])
    if r["rc"] != 0:
        return _check("disk_smart", "SSD SMART status", "error", r["err"].strip(), commands=[r["cmd"]])
    info = plistlib.loads(r["out"].encode())
    smart = info.get("SMARTStatus", "Unknown")
    status = {"Verified": "ok", "Not Supported": "info"}.get(smart, "fail")
    return _check("disk_smart", "SSD SMART status", status,
                  "SMART status reported by diskutil: %s" % smart,
                  evidence={"SMARTStatus": smart, "device": info.get("DeviceIdentifier"),
                            "container": info.get("APFSContainerReference")},
                  commands=[r["cmd"]], docs=["man diskutil (info -plist)"],
                  confidence="inferred")


def _parse_apfs_text(text: str) -> List[Dict]:
    vols = []
    for block in text.split("APFS Volume Disk (Role):")[1:]:
        m = re.match(r"\s*(\S+)\s*\(([^)]*)\)", block)
        v = {"device": m.group(1) if m else None, "role": m.group(2) if m else None}
        for key in ("Name", "Sealed", "Snapshot Sealed", "FileVault", "Snapshot"):
            mm = re.search(r"\|\s*" + re.escape(key) + r":\s+(.+)", block)
            if mm:
                v[key] = mm.group(1).strip()
        vols.append(v)
    return vols


def check_apfs_space_and_seal(volume="/") -> List[Dict]:
    out = []
    info = _run(["diskutil", "info", "-plist", volume])
    plist = _run(["diskutil", "apfs", "list", "-plist"])
    text = _run(["diskutil", "apfs", "list"])
    if info["rc"] != 0 or plist["rc"] != 0:
        return [_check("apfs_space", "APFS container free space", "error",
                       (info["err"] or plist["err"]).strip(), commands=[info["cmd"], plist["cmd"]])]
    container_ref = plistlib.loads(info["out"].encode()).get("APFSContainerReference")
    data = plistlib.loads(plist["out"].encode())
    cont = next((c for c in data.get("Containers", []) if c.get("ContainerReference") == container_ref), None)
    if cont:
        ceil, free = cont.get("CapacityCeiling", 0), cont.get("CapacityFree", 0)
        pct = 100.0 * free / ceil if ceil else 0.0
        status = "ok" if pct >= 15 else ("warn" if pct >= 5 else "fail")
        vols = [{"name": v.get("Name"), "device": v.get("DeviceIdentifier"), "roles": v.get("Roles"),
                 "bytes_in_use": v.get("CapacityInUse")} for v in cont.get("Volumes", [])]
        out.append(_check(
            "apfs_space", "APFS container free space", status,
            "%.1f%% of the %s container is free." % (pct, container_ref),
            evidence={"container": container_ref, "capacity_bytes": ceil, "free_bytes": free,
                      "free_pct": round(pct, 2), "volumes": vols},
            commands=[plist["cmd"]], docs=["man diskutil (apfs list)"],
            confidence="inferred"))
    # Seal of the Signed System Volume.
    vols = _parse_apfs_text(text["out"]) if text["rc"] == 0 else []
    system = [v for v in vols if v.get("role") == "System"]
    sys_vol = system[0] if system else None
    if sys_vol is None:
        out.append(_check("system_seal", "Signed System Volume seal", "error",
                          "Could not find a System-role volume in 'diskutil apfs list'.",
                          commands=[text["cmd"]]))
    else:
        snap_sealed = sys_vol.get("Snapshot Sealed")
        vol_sealed = sys_vol.get("Sealed")
        if snap_sealed == "Yes":
            status, summary = "ok", ("The booted system snapshot is sealed (Snapshot Sealed: Yes). "
                                     "The volume itself shows Sealed: %s, which is commonly reported "
                                     "on healthy Macs because macOS boots from the sealed snapshot." % vol_sealed)
        elif snap_sealed is None:
            status, summary = "warn", "No 'Snapshot Sealed' field was reported for the System volume."
        else:
            status, summary = "fail", ("The booted system snapshot reports Snapshot Sealed: %s. "
                                       "A broken seal on the booted snapshot means the system volume "
                                       "no longer matches its signature." % snap_sealed)
        out.append(_check("system_seal", "Signed System Volume seal", status, summary,
                          evidence={"system_volume": sys_vol}, commands=[text["cmd"]],
                          docs=["man diskutil (apfs list)"], confidence="inferred"))
    return out


def check_sip() -> Dict:
    a = _run(["csrutil", "status"])
    b = _run(["csrutil", "authenticated-root", "status"])
    txt = (a["out"] + b["out"]).strip()
    ok = "status: enabled" in a["out"] and "enabled" in b["out"]
    return _check("sip", "System Integrity Protection & authenticated root",
                  "ok" if ok else "warn", txt.replace("\n", " "),
                  evidence={"csrutil": a["out"].strip(), "authenticated_root": b["out"].strip()},
                  commands=[a["cmd"], b["cmd"]], confidence="inferred")


_TM_DATE = re.compile(r"com\.apple\.TimeMachine\.(\d{4}-\d{2}-\d{2}-\d{6})")


def check_snapshots(volume="/") -> Dict:
    r = _run(["tmutil", "listlocalsnapshots", volume])
    if r["rc"] != 0:
        return _check("local_snapshots", "Local APFS snapshots", "error", r["err"].strip(), commands=[r["cmd"]])
    names = [l.strip() for l in r["out"].splitlines() if l.strip() and not l.startswith("Snapshots for")]
    now = _dt.datetime.now()
    oldest_days = None
    tm = []
    for n in names:
        m = _TM_DATE.search(n)
        if m:
            d = _dt.datetime.strptime(m.group(1), "%Y-%m-%d-%H%M%S")
            age = (now - d).total_seconds() / 86400
            tm.append({"name": n, "age_days": round(age, 2)})
            oldest_days = age if oldest_days is None else max(oldest_days, age)
    other = [n for n in names if not _TM_DATE.search(n) and not n.startswith("com.apple.os.update")]
    status = "ok"
    notes = []
    if oldest_days is not None and oldest_days > 2:
        status = "warn"
        notes.append("A Time Machine local snapshot is %.1f days old; old snapshots hold on to "
                     "blocks of files you have since deleted." % oldest_days)
    if other:
        status = "warn"
        notes.append("%d snapshot(s) not made by Time Machine or a macOS update." % len(other))
    return _check("local_snapshots", "Local APFS snapshots", status,
                  ("%d local snapshot(s). " % len(names)) + " ".join(notes),
                  evidence={"snapshots": names, "time_machine": tm, "other": other},
                  commands=[r["cmd"]], docs=["man tmutil (listlocalsnapshots)"],
                  confidence="inferred")


def check_spotlight(volumes=("/", "/System/Volumes/Data")) -> Dict:
    r = _run(["mdutil", "-s"] + list(volumes))
    if r["rc"] != 0 and not r["out"]:
        return _check("spotlight", "Spotlight index status", "error", r["err"].strip(), commands=[r["cmd"]])
    per = {}
    cur = None
    for line in (r["out"] + r["err"]).splitlines():
        if line.endswith(":") and line.startswith("/"):
            cur = line[:-1]
            per[cur] = ""
        elif cur:
            per[cur] = (per[cur] + " " + line.strip()).strip()
    status = "ok"
    for v in per.values():
        low = v.lower()
        if "error" in low or "unknown" in low:
            status = "fail"
        elif "disabled" in low and status == "ok":
            status = "warn"
    return _check("spotlight", "Spotlight index status", status,
                  "; ".join("%s: %s" % kv for kv in per.items()) or r["out"].strip(),
                  evidence={"volumes": per},
                  commands=[r["cmd"]], docs=["man mdutil (-s)"],
                  confidence="inferred")


_BENIGN_FSCK = [
    re.compile(r"is mounted with write access; please re-run with -l"),
]


def check_fsck_history(log_path="/var/log/fsck_apfs.log", err_path="/var/log/fsck_apfs_error.log") -> Dict:
    ev = {"log_path": log_path}
    try:
        with open(log_path, "r", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return _check("fsck_history", "Past fsck_apfs results", "skipped", "Cannot read %s: %s" % (log_path, exc))
    clean = 0
    benign = 0
    suspicious = []
    last_run = None
    for ln in lines:
        if "FILESYSTEM CLEAN" in ln or "appears to be OK" in ln:
            clean += 1
        if "fsck_apfs started at" in ln:
            last_run = ln.split("started at", 1)[1].strip()
        if re.search(r"\b(error|corrupt|invalid|fail|could not be verified)\b", ln, re.I):
            if any(p.search(ln) for p in _BENIGN_FSCK):
                benign += 1
            else:
                suspicious.append(ln)
    ev.update({"lines": len(lines), "clean_results": clean, "benign_not_run_lines": benign,
               "suspicious_lines": suspicious[-20:], "suspicious_count": len(suspicious),
               "last_run": last_run})
    err_tail = []
    try:
        with open(err_path, "r", errors="replace") as fh:
            err_tail = fh.read().splitlines()[-20:]
    except OSError:
        pass
    ev["error_log_path"] = err_path
    ev["error_log_tail"] = err_tail
    status = "warn" if suspicious or err_tail else "ok"
    summary = ("%d clean results, %d suspicious lines, %d lines that only say the check could not run "
               "on a mounted container (benign); error log has %d line(s)."
               % (clean, len(suspicious), benign, len(err_tail)))
    return _check("fsck_history", "Past fsck_apfs results", status, summary, evidence=ev,
                  docs=["man fsck_apfs (-E: default error log /var/log/fsck_apfs_error.log)"],
                  confidence="inferred")


LOG_PREDICATE = ('(sender == "apfs" AND (messageType == error OR messageType == fault)) OR '
                 '(process == "kernel" AND eventMessage CONTAINS[c] "I/O error") OR '
                 '(process == "mds" AND messageType == fault)')


def check_unified_log(window="24h", timeout=240) -> Dict:
    r = _run(["log", "show", "--last", window, "--style", "ndjson", "--predicate", LOG_PREDICATE],
             timeout=timeout)
    if r["rc"] not in (0,):
        return _check("log_errors", "APFS / disk I/O / Spotlight errors in the system log", "error",
                      r["err"].strip()[:300], commands=[r["cmd"]])
    buckets: Dict[str, Dict] = {}
    total = 0
    for line in r["out"].splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if "eventMessage" not in ev:
            continue
        total += 1
        src = ev.get("senderImagePath", "").rsplit("/", 1)[-1] or ev.get("processImagePath", "")
        msg = re.sub(r"\d+", "N", ev.get("eventMessage", ""))[:200]
        key = src + " | " + msg
        b = buckets.setdefault(key, {"source": src, "pattern": msg, "count": 0,
                                     "first": ev.get("timestamp"), "last": None,
                                     "type": ev.get("messageType")})
        b["count"] += 1
        b["last"] = ev.get("timestamp")
    top = sorted(buckets.values(), key=lambda b: -b["count"])[:15]
    io_errors = sum(b["count"] for b in buckets.values() if "I/O error" in b["pattern"])
    status = "fail" if io_errors else ("warn" if total else "ok")
    return _check("log_errors", "APFS / disk I/O / Spotlight errors in the system log", status,
                  "%d matching event(s) in the last %s (%d kernel I/O errors)." % (total, window, io_errors),
                  evidence={"window": window, "total": total, "io_errors": io_errors,
                            "patterns": top, "predicate": LOG_PREDICATE},
                  commands=[r["cmd"]], docs=["man log (show --last --predicate --style ndjson)"],
                  confidence="inferred")


def check_verify_volume(volume="/System/Volumes/Data", timeout=1800) -> Dict:
    r = _run(["diskutil", "verifyVolume", volume], timeout=timeout)
    txt = (r["out"] + r["err"]).strip()
    if r["rc"] == 0:
        status = "ok"
    elif "ownership" in txt.lower() or "permission" in txt.lower() or "privilege" in txt.lower():
        status = "skipped"
    else:
        status = "fail"
    return _check("verify_volume", "diskutil verifyVolume (live)", status,
                  txt.splitlines()[-1] if txt else "rc=%s" % r["rc"],
                  evidence={"rc": r["rc"], "output_tail": txt.splitlines()[-40:]},
                  commands=[r["cmd"]],
                  docs=["man diskutil (verifyVolume: 'live' verify, including of the boot volume, "
                        "is supported in certain cases; ownership required)",
                        "man fsck_apfs (-l: may cause your system to stop responding)"])


MANUAL_CHECKS = [
    {"id": "verify_volume", "command": "diskutil verifyVolume /System/Volumes/Data",
     "why": "Runs fsck_apfs in verify-only mode on the live Data volume.",
     "risk": "Live verification can make the Mac stop responding until it finishes. Save work first.",
     "needs": "ownership of the disk; may need sudo"},
    {"id": "verify_in_recovery", "command": "Recovery > Disk Utility > First Aid on Data, then container",
     "why": "The most reliable check: the volume is not in use.",
     "risk": "First Aid in Disk Utility repairs as well as checks.",
     "needs": "restart into Recovery"},
    {"id": "spotlight_rebuild", "command": "sudo mdutil -E /System/Volumes/Data",
     "why": "Only if Spotlight is broken: erases and rebuilds the index.",
     "risk": "Search is incomplete for hours while it rebuilds. This changes state; it is not a check.",
     "needs": "sudo"},
    {"id": "ram_test", "command": "Apple Diagnostics (hold power at startup on Apple silicon)",
     "why": "RAM faults are out of StorageLens's scope; Apple Diagnostics tests memory hardware.",
     "risk": "none", "needs": "restart"},
]


def run_health(deep=False, log_window="24h", skip_log=False) -> Dict:
    if not _is_mac():
        return {"overall": "skipped", "platform": platform.system(),
                "checks": [_check("platform", "Platform", "skipped",
                                  "Health checks need macOS; this is %s." % platform.system())],
                "manual_checks": MANUAL_CHECKS}
    checks = [check_smart()]
    checks += check_apfs_space_and_seal()
    checks += [check_sip(), check_snapshots(), check_spotlight(), check_fsck_history()]
    if not skip_log:
        checks.append(check_unified_log(log_window))
    if deep:
        checks.append(check_verify_volume())
    worst = max((STATUS_ORDER.get(c["status"], 1) for c in checks), default=0)
    overall = {0: "ok", 1: "warn", 2: "fail"}[worst]
    return {"overall": overall, "platform": "Darwin", "checks": checks, "manual_checks": MANUAL_CHECKS}
