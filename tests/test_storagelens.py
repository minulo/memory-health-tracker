"""Builds a fake home folder and checks scan, rules, report, cleanup script and API."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from storagelens.report import build_report, cleanup_script, diff_reports  # noqa: E402
from storagelens.scan import scan  # noqa: E402


def write(path, size, age_days=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(os.urandom(min(size, 1 << 20)) * max(1, size // (1 << 20)))
    if age_days:
        t = time.time() - age_days * 86400
        os.utime(path, (t, t))


def make_home(base):
    write(f"{base}/.npm/_cacache/content/a", 3 << 20)
    write(f"{base}/Library/Caches/Homebrew/x.tar.gz", 2 << 20)
    write(f"{base}/Library/Caches/com.example/blob", 2 << 20)
    write(f"{base}/.ollama/models/blobs/m1", 4 << 20)
    write(f"{base}/Desktop/web/package.json", 10)
    write(f"{base}/Desktop/web/.next/cache/c", 2 << 20)
    write(f"{base}/Desktop/web/node_modules/react/index.js", 2 << 20)  # active project: not idle
    write(f"{base}/Code/old/node_modules/lodash/x.js", 2 << 20)
    write(f"{base}/Code/old/node_modules/lodash/node_modules/y/z.js", 2 << 20)
    write(f"{base}/Code/old/package.json", 10, age_days=200)
    write(f"{base}/Code/rs/Cargo.toml", 10)
    write(f"{base}/Code/rs/target/debug/bin", 3 << 20)
    write(f"{base}/Code/notrust/target/thing", 3 << 20)  # no Cargo.toml: not a rule match
    write(f"{base}/Documents/big.mov", 5 << 20)
    os.link(f"{base}/Documents/big.mov", f"{base}/Documents/hardlink.mov")
    os.symlink("/", f"{base}/rootlink")
    # touch the Code/old dir entries old so the project counts as idle
    t = time.time() - 200 * 86400
    os.utime(f"{base}/Code/old/node_modules", (t, t))
    os.makedirs(f"{base}/locked")
    os.chmod(f"{base}/locked", 0)


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        make_home(cls.tmp)
        cls.res = scan(cls.tmp)
        cls.rep = build_report(cls.res, None)
        cls.recs = {r["id"]: r for r in cls.rep["recommendations"]}

    @classmethod
    def tearDownClass(cls):
        os.chmod(f"{cls.tmp}/locked", 0o700)

    def test_rules(self):
        self.assertIn("npm-cache", self.recs)
        self.assertIn("homebrew-cache", self.recs)
        self.assertIn("ollama-models", self.recs)
        self.assertIn("next-build", self.recs)
        self.assertIn("rust-target", self.recs)
        self.assertEqual(self.recs["rust-target"]["path_count"], 1)
        self.assertIn("idle-node-modules", self.recs)
        paths = [p["path"] for p in self.recs["idle-node-modules"]["paths"]]
        self.assertEqual(paths, [f"{self.tmp}/Code/old/node_modules"])  # not nested, not active project

    def test_no_double_count(self):
        # Library/Caches total minus Homebrew claimed separately
        uc = self.recs["user-caches"]["bytes"]
        hb = self.recs["homebrew-cache"]["bytes"]
        lib = next(c for c in self.res.root.children if c.name == "Library")
        caches = next(c for c in lib.children if c.name == "Caches")
        self.assertEqual(uc + hb, caches.size)

    def test_hardlink_and_symlink(self):
        docs = next(c for c in self.res.root.children if c.name == "Documents")
        self.assertLess(docs.size, 7 << 20)  # hard link counted once
        self.assertLess(self.res.root.size, 100 << 20)  # symlink to / not followed

    def test_unreadable(self):
        if os.geteuid() == 0:
            self.skipTest("root can read everything")
        self.assertTrue(any(e["path"].endswith("/locked") for e in self.rep["scan"]["unreadable"]))

    def test_summary_and_metrics(self):
        s = self.rep["summary"]
        self.assertEqual(s["safe_bytes"], sum(r["bytes"] for r in self.recs.values() if r["safety"] == "safe"))
        self.assertEqual(s["free_after_safe_cleanup_bytes"], s["free_bytes"] + s["safe_bytes"])
        self.assertIn("storagelens_reclaimable_safe_bytes", self.rep["metrics"])
        json.dumps(self.rep)

    def test_cleanup_script(self):
        text = cleanup_script(self.rep, ["npm-cache", "rust-target", "ollama-models"])
        self.assertIn("DRY_RUN=${DRY_RUN:-1}", text)
        self.assertIn("refusing", text)
        self.assertIn("# remove", text)  # review item commented out
        out = subprocess.run(["bash", "-c", text], capture_output=True, text=True, env={**os.environ, "PATH": "/usr/bin:/bin"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("[dry-run]", out.stdout)
        self.assertTrue(os.path.exists(f"{self.tmp}/.npm/_cacache"))  # dry run deleted nothing

    def test_diff(self):
        d = diff_reports(self.rep, self.rep)
        self.assertEqual(d["top_changes"], [])

    def test_schema_validates(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema not installed")
        with open(os.path.join(ROOT, "storagelens", "report.schema.json")) as fh:
            jsonschema.validate(self.rep, json.load(fh))

    def test_api(self):
        from storagelens.server import State, make_handler
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(State(self.rep)))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % httpd.server_address[1]
        rep = json.load(urllib.request.urlopen(base + "/api/report"))
        self.assertEqual(rep["schema"], "storagelens.report/1")
        self.assertIn(b"Explorer", urllib.request.urlopen(base + "/").read())
        self.assertIn(b"storagelens_scanned_bytes", urllib.request.urlopen(base + "/metrics").read())
        req = urllib.request.Request(base + "/api/cleanup-script", data=b'{"ids":["npm-cache"]}', method="POST")
        self.assertIn(b"npm cache", urllib.request.urlopen(req).read())
        bad = urllib.request.Request(base + "/api/scan", data=b"{}", method="POST", headers={"Origin": "https://evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(bad)
        self.assertEqual(cm.exception.code, 403)
        self.assertEqual(urllib.request.urlopen(base + "/icon.png").headers["Content-Type"].split(";")[0], "image/png")
        stop = urllib.request.Request(base + "/api/shutdown", data=b"{}", method="POST")
        self.assertTrue(json.load(urllib.request.urlopen(stop))["stopping"])


class AppBundle(unittest.TestCase):
    def test_build_app(self):
        import plistlib
        out = subprocess.run([os.path.join(ROOT, "scripts", "build_app.sh")], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        app = os.path.join(ROOT, "dist", "StorageLens.app", "Contents")
        with open(os.path.join(app, "Info.plist"), "rb") as fh:
            info = plistlib.load(fh)
        self.assertEqual(info["CFBundleExecutable"], "StorageLens")
        self.assertTrue(os.access(os.path.join(app, "MacOS", "StorageLens"), os.X_OK))
        self.assertTrue(os.path.exists(os.path.join(app, "Resources", "AppIcon.icns")))
        self.assertTrue(os.path.exists(os.path.join(app, "Resources", "app", "storagelens", "ui", "index.html")))
        syntax = subprocess.run(["bash", "-n", os.path.join(app, "MacOS", "StorageLens")])
        self.assertEqual(syntax.returncode, 0)


if __name__ == "__main__":
    unittest.main()
