"""Walk a folder tree read-only and size it by space actually allocated on disk.

Sizes use st_blocks * 512 ("allocated"), the same measure `du` reports by
default, and also track st_size ("apparent"). Symlinks are never followed.
Hard-linked files are counted once. The walk stays on one device, so other
mounted volumes are recorded as "not scanned" rather than counted.

Known limit: APFS clones share blocks between files, and stat() cannot tell
that two files share them, so cloned files are counted in full each time.
"""

import os
import stat
import sys
import time
from typing import Dict, List, Optional

from .rules import DIRNAME_RULES, RULES

# Subtrees smaller than this are folded into their parent while walking,
# which keeps memory bounded on homes with millions of small files.
FOLD_BYTES = 1 * 1024 * 1024
BIG_FILE_BYTES = 100 * 1024 * 1024


class Node:
    __slots__ = ("name", "path", "kind", "size", "apparent", "files", "dirs",
                 "children", "rule", "mtime", "folded")

    def __init__(self, name: str, path: str, kind: str = "dir"):
        self.name = name
        self.path = path
        self.kind = kind  # "dir" | "file" | "other"
        self.size = 0
        self.apparent = 0
        self.files = 0
        self.dirs = 0
        self.children: List["Node"] = []
        self.rule: Optional[str] = None
        self.mtime = 0.0
        self.folded = 0  # bytes of small children folded into this node


class ScanResult:
    def __init__(self, root: Node):
        self.root = root
        self.errors: List[Dict] = []        # unreadable paths
        self.skipped_mounts: List[str] = []
        self.files = 0
        self.dirs = 0
        self.duration_s = 0.0
        self.claims: List[Node] = []        # nodes matched by a rule
        self.newest_mtime = 0.0


def _fixed_rule_index(root_path: str) -> Dict[str, str]:
    idx = {}
    for r in RULES:
        for p in r.paths:
            idx[os.path.normpath(os.path.join(root_path, p))] = r.id
    return idx


def _project_idle_days(project_dir: str, exclude: str, now: float) -> Optional[float]:
    newest = 0.0
    try:
        with os.scandir(project_dir) as it:
            for e in it:
                if e.name == exclude:
                    continue
                try:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    pass
    except OSError:
        return None
    if newest == 0.0:
        return None
    return (now - newest) / 86400.0


def scan(root_path: str, progress=None) -> ScanResult:
    root_path = os.path.abspath(os.path.expanduser(root_path))
    st = os.lstat(root_path)
    root = Node(os.path.basename(root_path) or root_path, root_path)
    result = ScanResult(root)
    fixed = _fixed_rule_index(root_path)
    fixed_ids = set(fixed.values())
    seen_inodes = set()
    root_dev = st.st_dev
    now = time.time()
    t0 = time.time()
    last_progress = [t0]

    old_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old_limit, 20000))

    def walk(node: Node, inside_claim: bool):
        try:
            it = os.scandir(node.path)
        except OSError as exc:
            result.errors.append({"path": node.path, "errno": exc.errno,
                                  "reason": exc.strerror or str(exc)})
            node.kind = "unreadable"
            return
        with it:
            entries = list(it)
        for e in entries:
            try:
                est = e.stat(follow_symlinks=False)
            except OSError as exc:
                result.errors.append({"path": e.path, "errno": exc.errno,
                                      "reason": exc.strerror or str(exc)})
                continue
            mode = est.st_mode
            if stat.S_ISDIR(mode):
                if est.st_dev != root_dev:
                    result.skipped_mounts.append(e.path)
                    continue
                child = Node(e.name, e.path, "dir")
                child.mtime = est.st_mtime
                result.dirs += 1
                claimed = inside_claim
                rid = fixed.get(e.path)
                if rid:
                    child.rule = rid
                elif not inside_claim and e.name in DIRNAME_RULES:
                    for r in DIRNAME_RULES[e.name]:
                        if r.sibling_marker and not any(
                                os.path.exists(os.path.join(node.path, m)) for m in r.sibling_marker):
                            continue
                        if r.idle_days is not None:
                            idle = _project_idle_days(node.path, e.name, now)
                            if idle is None or idle < r.idle_days:
                                continue
                        child.rule = r.id
                        break
                if child.rule:
                    result.claims.append(child)
                    # Build outputs found by name do not nest (node_modules in
                    # node_modules); fixed locations may contain other rules.
                    if child.rule not in fixed_ids:
                        claimed = True
                walk(child, claimed)
                node.size += child.size
                node.apparent += child.apparent
                node.files += child.files
                node.dirs += child.dirs + 1
                if child.size < FOLD_BYTES and not child.rule and child.kind != "unreadable":
                    node.folded += child.size
                else:
                    node.children.append(child)
            else:
                if est.st_nlink > 1:
                    key = (est.st_dev, est.st_ino)
                    if key in seen_inodes:
                        continue
                    seen_inodes.add(key)
                alloc = getattr(est, "st_blocks", 0) * 512
                result.files += 1
                node.files += 1
                node.size += alloc
                node.apparent += est.st_size
                if est.st_mtime > result.newest_mtime and est.st_mtime <= now:
                    result.newest_mtime = est.st_mtime
                if alloc >= BIG_FILE_BYTES:
                    f = Node(e.name, e.path, "file" if stat.S_ISREG(mode) else "other")
                    f.size, f.apparent, f.files, f.mtime = alloc, est.st_size, 1, est.st_mtime
                    node.children.append(f)
                else:
                    node.folded += alloc
        if progress and time.time() - last_progress[0] > 1.0:
            last_progress[0] = time.time()
            progress(result.files, result.dirs, node.path)

    try:
        walk(root, False)
    finally:
        sys.setrecursionlimit(old_limit)
    result.duration_s = round(time.time() - t0, 3)
    return result


def claimed_bytes(node: Node) -> int:
    """Bytes of a claimed node not already claimed by a nested rule."""
    def nested(n: Node) -> int:
        total = 0
        for c in n.children:
            if c.rule:
                total += c.size
            else:
                total += nested(c)
        return total
    return node.size - nested(node)
