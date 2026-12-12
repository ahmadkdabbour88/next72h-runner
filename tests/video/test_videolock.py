"""R4-9: tests for ci/fetchmodels.py (pinned, hashed model files) and ci/lock_from_report.py (hash lock). No network:
every download goes through a fake opener.      python3 -I tests/video/test_videolock.py      (NEXT72H_DIR: copy check)
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "ci"))
if os.environ.get("VIDEOLOCK_CI"):           # mutation tests: the (mutated) copies under test come first
    sys.path.insert(0, os.environ["VIDEOLOCK_CI"])
import fetchmodels as F  # noqa: E402
import lock_from_report as L  # noqa: E402

REV = "1" * 40
REV2 = "2" * 40


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class Fake:
    """huggingface.co as a dict: URL -> bytes (or an exception)."""

    def __init__(self, files):
        self.files, self.calls = dict(files), []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        v = self.files.get(url)
        if v is None:
            raise OSError("404")
        if isinstance(v, Exception):
            raise v
        return Resp(v)


def row(kind="file", repo="rhasspy/piper-voices", rev=REV, path="ar/v.onnx", dest="media/voices/v.onnx", data=b"voice",
        sha=None, size=None):
    return "\t".join((kind, repo, rev, path, dest, sha or hashlib.sha256(data).hexdigest(),
                      str(len(data) if size is None else size)))


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="t-vl-")
        self.root, self.hf = os.path.join(self.d, "r"), os.path.join(self.d, "hf")
        os.makedirs(self.root)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def manifest(self, *rows):
        p = os.path.join(self.d, "m.tsv")
        open(p, "w").write("# kind\trepo\n" + "\n".join(rows) + "\n")
        return p


class Manifest(Base):
    def test_refuses_rows_that_are_not_pinned(self):
        cases = {
            "branch, not commit": row(rev="main"),
            "dash left by hand": row(rev="-"),
            "short sha256": row(sha="a" * 63),
            "dash sha256": row(sha="-"),
            "dest outside media/voices": row(dest="agent/x.py"),
            "dest with ..": row(dest="media/voices/../../x"),
            "path with ..": row(path="ar/../x"),
            "hf with a dest": row(kind="hf", repo="hexgrad/Kokoro-82M", dest="media/voices/x"),
            "unknown kind": row(kind="url"),
            "bad repo": row(repo="a/b/c"),
            "zero size": row(size=0),
            "six fields": "\t".join(row().split("\t")[:6]),
        }
        for name, r in cases.items():
            with self.subTest(name), self.assertRaises(F.Bad):
                F.parse_manifest(self.manifest(r))

    def test_refuses_duplicates_two_revisions_and_empty(self):
        with self.assertRaises(F.Bad):
            F.parse_manifest(self.manifest(row(), row()))
        with self.assertRaises(F.Bad):
            F.parse_manifest(self.manifest(row(kind="hf", repo="h/k", path="a", dest="-"),
                                           row(kind="hf", repo="h/k", rev=REV2, path="b", dest="-")))
        with self.assertRaises(F.Bad):
            F.parse_manifest(self.manifest())

    def test_url_is_the_pinned_commit(self):
        r = F.parse_manifest(self.manifest(row()))[0]
        self.assertEqual(F.url_of(r), "https://huggingface.co/rhasspy/piper-voices/resolve/%s/ar/v.onnx" % REV)


class Fetch(Base):
    def urls(self, data=b"voice", path="ar/v.onnx", repo="rhasspy/piper-voices", rev=REV):
        return {"https://huggingface.co/%s/resolve/%s/%s" % (repo, rev, path): data}

    def test_fetch_places_checked_files_and_offline_refs(self):
        hf_data = b"weights"
        m = self.manifest(row(), row(kind="hf", repo="hexgrad/Kokoro-82M", path="voices/af.pt", dest="-", data=hf_data))
        fake = Fake({**self.urls(), **self.urls(hf_data, "voices/af.pt", "hexgrad/Kokoro-82M")})
        self.assertEqual(F.fetch(m, self.root, self.hf, fake), 2)
        self.assertEqual(open(os.path.join(self.root, "media/voices/v.onnx"), "rb").read(), b"voice")
        snap = os.path.join(self.hf, "hub/models--hexgrad--Kokoro-82M/snapshots", REV, "voices/af.pt")
        self.assertEqual(open(snap, "rb").read(), hf_data)
        self.assertEqual(open(os.path.join(self.hf, "hub/models--hexgrad--Kokoro-82M/refs/main")).read(), REV)
        self.assertEqual(F.verify(m, self.root, self.hf), 2)
        # a second fetch keeps the checked files and downloads nothing
        fake2 = Fake({})
        F.fetch(m, self.root, self.hf, fake2)
        self.assertEqual(fake2.calls, [])

    def test_changed_bytes_are_refused_and_not_left(self):
        m = self.manifest(row())
        with self.assertRaises(F.Bad) as c:
            F.fetch(m, self.root, self.hf, Fake(self.urls(b"VOICE")))      # same size, other bytes
        self.assertIn("SHA-256 or size differs", str(c.exception))
        vd = os.path.join(self.root, "media/voices")
        self.assertEqual(os.listdir(vd), [])                                # no file, no temp file

    def test_larger_than_pinned_stops_reading(self):
        m = self.manifest(row())
        with self.assertRaises(F.Bad) as c:
            F.fetch(m, self.root, self.hf, Fake(self.urls(b"voice" * 1000)))
        self.assertIn("larger than pinned", str(c.exception))
        self.assertEqual(os.listdir(os.path.join(self.root, "media/voices")), [])

    def test_download_failure_stops(self):
        m = self.manifest(row())
        for exc in (OSError("reset"), TimeoutError()):
            with self.subTest(exc=type(exc).__name__):
                with self.assertRaises(F.Bad) as c:
                    F.fetch(m, self.root, self.hf, Fake({F.url_of(F.parse_manifest(m)[0]): exc}))
                self.assertIn("download failed", str(c.exception))

    def test_a_bad_row_stops_before_any_download(self):
        m = self.manifest(row(), row(path="ar/w.onnx", dest="media/voices/w.onnx", rev="main"))
        fake = Fake(self.urls())
        with self.assertRaises(F.Bad):
            F.fetch(m, self.root, self.hf, fake)
        self.assertEqual(fake.calls, [])

    def test_a_changed_placed_file_is_replaced_only_by_checked_bytes(self):
        m = self.manifest(row())
        F.fetch(m, self.root, self.hf, Fake(self.urls()))
        p = os.path.join(self.root, "media/voices/v.onnx")
        os.chmod(p, 0o644)
        open(p, "wb").write(b"evil!")
        with self.assertRaises(F.Bad):
            F.verify(m, self.root, self.hf)
        with self.assertRaises(F.Bad):
            F.fetch(m, self.root, self.hf, Fake(self.urls(b"evil!")))       # the server now serves other bytes
        self.assertFalse(os.path.exists(p))                                # the changed file is gone, not kept
        F.fetch(m, self.root, self.hf, Fake(self.urls()))
        self.assertEqual(open(p, "rb").read(), b"voice")

    def test_symbolic_links_on_the_way_are_refused(self):
        m = self.manifest(row())
        outside = os.path.join(self.d, "outside")
        os.makedirs(outside)
        os.makedirs(os.path.join(self.root, "media"))
        os.symlink(outside, os.path.join(self.root, "media/voices"))
        with self.assertRaises(F.Bad):
            F.fetch(m, self.root, self.hf, Fake(self.urls()))
        self.assertEqual(os.listdir(outside), [])
        os.unlink(os.path.join(self.root, "media/voices"))
        os.makedirs(os.path.join(self.root, "media/voices"))
        os.symlink(os.path.join(outside, "t"), os.path.join(self.root, "media/voices/v.onnx"))
        with self.assertRaises(F.Bad):
            F.fetch(m, self.root, self.hf, Fake(self.urls()))
        self.assertEqual(os.listdir(outside), [])

    def test_verify_missing_file_and_wrong_ref(self):
        m = self.manifest(row(kind="hf", repo="h/k", path="c.json", dest="-"))
        with self.assertRaises(F.Bad):
            F.verify(m, self.root, self.hf)
        F.fetch(m, self.root, self.hf, Fake(self.urls(b"voice", "c.json", "h/k")))
        open(os.path.join(self.hf, "hub/models--h--k/refs/main"), "w").write(REV2)
        with self.assertRaises(F.Bad) as c:
            F.verify(m, self.root, self.hf)
        self.assertIn("pinned revision", str(c.exception))

    def test_cli_exit_codes(self):
        m = self.manifest(row(rev="main"))
        with self.assertRaises(F.Bad):
            F.main(["fetch", "--manifest", m, "--root", self.root, "--hf-home", self.hf])
        with self.assertRaises(F.Bad):
            F.main(["fetch", "--manifest", m])
        with self.assertRaises(F.Bad):
            F.main(["download", "--manifest", m])


class Pin(Base):
    def test_pin_resolves_commit_and_hashes(self):
        spec = os.path.join(self.d, "s")
        open(spec, "w").write("# c\nhf h/k voices/*.pt\nfile r/p ar/v.onnx media/voices/v.onnx\n")
        files = {
            "https://huggingface.co/api/models/h/k": json.dumps({"sha": REV, "siblings": [
                {"rfilename": "voices/a.pt"}, {"rfilename": "voices/b.pt"}, {"rfilename": "config.json"}]}).encode(),
            "https://huggingface.co/api/models/r/p": json.dumps({"sha": REV2, "siblings": [{"rfilename": "ar/v.onnx"}]}).encode(),
            "https://huggingface.co/h/k/resolve/%s/voices/a.pt" % REV: b"A",
            "https://huggingface.co/h/k/resolve/%s/voices/b.pt" % REV: b"BB",
            "https://huggingface.co/r/p/resolve/%s/ar/v.onnx" % REV2: b"voice",
        }
        out = os.path.join(self.d, "out.tsv")
        self.assertEqual(F.pin(spec, out, Fake(files)), 3)
        rows = F.parse_manifest(out)
        self.assertEqual([(r["path"], r["rev"], r["bytes"]) for r in rows],
                         [("voices/a.pt", REV, 1), ("voices/b.pt", REV, 2), ("ar/v.onnx", REV2, 5)])
        self.assertEqual(rows[2]["sha"], hashlib.sha256(b"voice").hexdigest())

    def test_pin_refuses_no_match_and_no_commit(self):
        spec = os.path.join(self.d, "s")
        open(spec, "w").write("hf h/k voices/*.pt\n")
        out = os.path.join(self.d, "out.tsv")
        with self.assertRaises(F.Bad):
            F.pin(spec, out, Fake({"https://huggingface.co/api/models/h/k": b'{"sha": "' + REV.encode() + b'", "siblings": []}'}))
        with self.assertRaises(F.Bad):
            F.pin(spec, out, Fake({"https://huggingface.co/api/models/h/k": b'{"sha": "main", "siblings": [{"rfilename": "voices/a.pt"}]}'}))


def report(*items):
    return {"install": list(items)}


def item(name="torch", ver="2.5.1", url="https://files.example/torch-2.5.1-cp311-none-linux_x86_64.whl", sha="c" * 64,
         direct=False):
    return {"metadata": {"name": name, "version": ver}, "is_direct": direct,
            "download_info": {"url": url, "archive_info": {"hashes": {"sha256": sha} if sha else {}}}}


class Lock(unittest.TestCase):
    def test_lock_lines(self):
        lines = L.lock_lines(report(item(), item("en_core_web_sm", "3.8.0",
                                                  "https://github.com/x/en_core_web_sm-3.8.0-py3-none-any.whl", "d" * 64, True)))
        self.assertEqual(lines, ["en_core_web_sm @ https://github.com/x/en_core_web_sm-3.8.0-py3-none-any.whl --hash=sha256:" + "d" * 64,
                                 "torch==2.5.1 --hash=sha256:" + "c" * 64])

    def test_refusals(self):
        cases = {
            "no hash": report(item(sha="")),
            "sdist": report(item(url="https://files.example/torch-2.5.1.tar.gz")),
            "http": report(item(url="http://files.example/torch-2.5.1-cp311-none-linux_x86_64.whl")),
            "twice": report(item(), item(name="Torch")),
            "odd name": report(item(name="torch;rm")),
            "empty": report(),
            "not a report": [],
        }
        for name, r in cases.items():
            with self.subTest(name), self.assertRaises(L.Bad):
                L.lock_lines(r)


class LockFallback(unittest.TestCase):
    """A mirror that lists a wheel without its hash (download.pytorch.org: Jinja2 3.1.6): the hash comes from a
    PyPI-only report of exactly that name and version, and from nowhere else."""
    J = "https://download.pytorch.org/whl/jinja2-3.1.6-py3-none-any.whl"
    JP = "https://files.pythonhosted.org/packages/x/jinja2-3.1.6-py3-none-any.whl"

    def main_report(self):
        return report(item(), item("Jinja2", "3.1.6", self.J, ""))

    def test_missing_lists_only_the_hashless(self):
        self.assertEqual(L.missing(self.main_report()), ["Jinja2==3.1.6"])
        self.assertEqual(L.missing(report(item())), [])

    def test_missing_refuses_a_hashless_direct_url(self):
        with self.assertRaises(L.Bad):
            L.missing(report(item("en_core_web_sm", "3.8.0", "https://github.com/x/m-3.8.0-py3-none-any.whl", "", True)))

    def test_hash_taken_from_pypi_for_same_name_and_version(self):
        fb = L.pypi_hashes(report(item("jinja2", "3.1.6", self.JP, "e" * 64)))
        self.assertEqual(L.lock_lines(self.main_report(), fb),
                         ["Jinja2==3.1.6 --hash=sha256:" + "e" * 64, "torch==2.5.1 --hash=sha256:" + "c" * 64])

    def test_no_fallback_still_refused(self):
        with self.assertRaises(L.Bad):
            L.lock_lines(self.main_report())

    def test_other_version_in_pypi_does_not_count(self):
        fb = L.pypi_hashes(report(item("Jinja2", "3.1.5", self.JP, "e" * 64)))
        with self.assertRaises(L.Bad):
            L.lock_lines(self.main_report(), fb)

    def test_pypi_report_must_be_hashed_https_wheels(self):
        for bad in (item("Jinja2", "3.1.6", self.JP, ""), item("Jinja2", "3.1.6", "http://x/jinja2-3.1.6-py3-none-any.whl"),
                    item("Jinja2", "3.1.6", "https://x/jinja2-3.1.6.tar.gz")):
            with self.subTest(bad=bad), self.assertRaises(L.Bad):
                L.pypi_hashes(report(bad))

    def test_fallback_never_replaces_a_hash_the_report_has(self):
        fb = L.pypi_hashes(report(item("torch", "2.5.1", self.JP.replace("jinja2-3.1.6", "torch-2.5.1"), "f" * 64)))
        self.assertIn("torch==2.5.1 --hash=sha256:" + "c" * 64, L.lock_lines(report(item()), fb))

    def test_cli(self):
        d = tempfile.mkdtemp(prefix="t-lfr-")
        try:
            a, b = os.path.join(d, "a.json"), os.path.join(d, "b.json")
            json.dump(self.main_report(), open(a, "w"))
            json.dump(report(item("Jinja2", "3.1.6", self.JP, "e" * 64)), open(b, "w"))
            out = io.StringIO()
            old, sys.stdout = sys.stdout, out
            try:
                self.assertEqual(L.main(["--missing", a]), 0)
                self.assertEqual(L.main([a, b]), 0)
            finally:
                sys.stdout = old
            self.assertIn("Jinja2==3.1.6\n", out.getvalue())
            self.assertIn("Jinja2==3.1.6 --hash=sha256:" + "e" * 64, out.getvalue())
            with self.assertRaises(L.Bad):
                L.main([a])
            with self.assertRaises(L.Bad):
                L.main(["--bogus", a])
        finally:
            shutil.rmtree(d)


class Copy(unittest.TestCase):
    def test_fetchmodels_is_an_exact_copy_of_next72hs(self):
        nd = os.environ.get("NEXT72H_DIR")
        self.assertTrue(nd, "NEXT72H_DIR is not set: the copy of ci/fetchmodels.py cannot be compared (a failure, not a skip)")
        self.assertEqual(open(os.path.join(ROOT, "ci", "fetchmodels.py"), "rb").read(),
                         open(os.path.join(nd, "ci", "fetchmodels.py"), "rb").read())


if __name__ == "__main__":
    unittest.main(verbosity=1)
