"""E4 helper: ci/kv_live_check.py against a fake Cloudflare KV (no network), with next72h's reader code.
    NEXT72H_DIR=... READER_PY=...(optional: a reader.py to use instead) python3 -I tests/kv/test_kv_live_check.py"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "ci"))
os.environ["KV_CHECK_WAIT"] = "0"
import kv_live_check as K  # noqa: E402

ACC, NS, TOK = "acc1", "ns1", "tok-not-real"


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeKV:
    def __init__(self, title="n72-test-e4", put_ok=True, delete_ok=True):
        self.title, self.put_ok, self.delete_ok, self.store, self.writes = title, put_ok, delete_ok, {}, []

    def __call__(self, req, timeout=None):
        u = urllib.parse.urlparse(req.full_url)
        auth = req.get_header("Authorization")
        if auth != "Bearer " + TOK:
            raise urllib.error.HTTPError(req.full_url, 403, "forbidden", {}, None)
        base = "/client/v4/accounts/%s/storage/kv/namespaces/%s" % (ACC, NS)
        if u.path == base:
            return Resp(json.dumps({"success": True, "result": {"id": NS, "title": self.title}}).encode())
        rest = u.path[len(base) + 1:]
        m = req.get_method()
        if rest.startswith("values/"):
            key = urllib.parse.unquote(rest[len("values/"):])
            if m == "PUT":
                self.writes.append(key)
                if self.put_ok:
                    self.store[key] = req.data.decode()
                return Resp(json.dumps({"success": self.put_ok, "errors": []}).encode())
            if m == "DELETE":
                self.writes.append("-" + key)
                if self.delete_ok:
                    self.store.pop(key, None)
                return Resp(json.dumps({"success": self.delete_ok}).encode())
            if key not in self.store:
                raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
            return Resp(self.store[key].encode())
        if rest == "keys":
            q = urllib.parse.parse_qs(u.query)
            p = q.get("prefix", [""])[0]
            return Resp(json.dumps({"success": True, "result": [{"name": k} for k in sorted(self.store) if k.startswith(p)],
                                    "result_info": {"cursor": ""}}).encode())
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        nd = os.environ.get("NEXT72H_DIR")
        assert nd, "NEXT72H_DIR is not set (a failure, not a skip)"
        cls.repo = tempfile.mkdtemp(prefix="t-kv-")
        shutil.copytree(os.path.join(nd, "agent"), os.path.join(cls.repo, "agent"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        if os.environ.get("READER_PY"):
            shutil.copy(os.environ["READER_PY"], os.path.join(cls.repo, "agent", "reader.py"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.repo, ignore_errors=True)

    def run_it(self, fake, env=None):
        for m in [m for m in sys.modules if m == "agent" or m.startswith("agent.")]:
            del sys.modules[m]
        e = {"CF_ACCOUNT_ID": ACC, "KV_TEST_NAMESPACE_ID": NS, "KV_TEST_TOKEN": TOK}
        e.update(env or {})
        real = urllib.request.urlopen
        urllib.request.urlopen = fake
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = K.main(["--repo", self.repo], e, opener=fake)
        finally:
            urllib.request.urlopen = real
        return rc, out.getvalue()

    def test_all_pass_on_a_test_namespace_and_cleans_up(self):
        fake = FakeKV()
        rc, out = self.run_it(fake)
        self.assertEqual(rc, 0, out)
        self.assertIn("RESULT ALL PASS", out)
        self.assertEqual([k for k in fake.store if "kvcheck" in k], [])
        self.assertTrue(all("kvcheck" in w for w in fake.writes))      # nothing but its own keys was written
        self.assertNotIn(TOK, out)

    def test_refuses_a_namespace_that_is_not_a_test_one(self):
        fake = FakeKV(title="next72h-reader")
        rc, out = self.run_it(fake)
        self.assertEqual((rc, fake.writes), (2, []))
        self.assertIn("not a test namespace", out)

    def test_refuses_the_production_id(self):
        fake = FakeKV()
        rc, out = self.run_it(fake, {"CF_KV_NAMESPACE_ID_PROD": NS})
        self.assertEqual((rc, fake.writes), (2, []))

    def test_refuses_without_settings(self):
        rc, out = self.run_it(FakeKV(), {"KV_TEST_TOKEN": ""})
        self.assertEqual(rc, 2)

    def test_unconfirmed_put_fails(self):
        rc, out = self.run_it(FakeKV(put_ok=False))
        self.assertEqual(rc, 1)
        self.assertIn("FAIL C2", out)

    def test_unconfirmed_delete_keeps_pending(self):
        rc, out = self.run_it(FakeKV(delete_ok=False))
        self.assertEqual(rc, 1)
        self.assertIn("FAIL C5", out)


if __name__ == "__main__":
    unittest.main(verbosity=1)
