"""Tests for ci/ytupload.py (R4-6: job upload of video.yml).   python3 -I tests/upload/test_ytupload.py"""
import base64
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "ci"))
if os.environ.get("YTUPLOAD_CI"):             # R4-10 mutation tests: the (mutated) copies under test come first
    sys.path.insert(0, os.environ["YTUPLOAD_CI"])
import artifact as A  # noqa: E402
import ytupload as Y  # noqa: E402

KEY = base64.b64encode(os.urandom(32)).decode()
ORIG = "b" * 40
TREE = "e" * 40
REPO = "o/next72h-runner"
_KD = tempfile.mkdtemp(prefix="t-ytsign-")
SIGN_KEY = os.path.join(_KD, "k.pem")
PUB = A.keygen(SIGN_KEY)                       # R4-7: job make's one-time key pair (its public half: output sigpub)


EPH = {}                                       # R4-9: artifact -> job make's hand-over public half (output ephpub)


DIG = {}                                       # R4-10: artifact -> the digest job push showed (of its out/ folder)
ATT = {}                                       # R4-10: artifact -> (prep's attempt, make's attempt)


def pack_t(root, art, env, sign_key, prep_att=1, make_att=1, label="video"):
    """As job make packs since R4-9: encrypted to job prep's key of run 7 (never with the key itself). R4-10: prep and
    make may have run in different attempts."""
    eph, k = A.transport_send(A.transport_pub(env, 7, prep_att, REPO))
    A.pack(root, art, 7, make_att, ORIG, A.DEFAULT_MAX_BYTES, A._key_env(k), kind="video", tree=TREE, repo=REPO,
           label=label, sign_key=sign_key)
    EPH[art] = eph
    DIG[art] = A.out_digest(os.path.join(root, "out"))[0] if os.path.isdir(os.path.join(root, "out")) else ""
    ATT[art] = (prep_att, make_att)


def args_for(art, run="7", pub=None, tree=TREE, repo=REPO, eph=None, digest=None, current="1"):
    pa, ma = ATT.get(art, (1, 1))
    return {"--in": art, "--run-id": run, "--attempt": str(ma), "--transport-attempt": str(pa), "--current-attempt": current,
            "--orig": ORIG, "--tree": tree, "--repo": repo, "--sign-pub": pub or PUB,
            "--transport-eph": eph if eph is not None else EPH.get(art, ""),
            "--out-digest": digest if digest is not None else DIG.get(art, "")}
SECRET = "yt-client-secret-not-real-12345"
REFRESH = "yt-refresh-token-not-real-67890"
ACCESS = "ya29.access-token-not-real"


def meta(title="t #shorts", when=None):
    st = {"selfDeclaredMadeForKids": False, "containsSyntheticMedia": True, "privacyStatus": "public"}
    if when:
        st.update(privacyStatus="private", publishAt=when)
    return {"snippet": {"title": title, "description": "d", "categoryId": "25", "tags": ["x"], "defaultLanguage": "en",
                        "defaultAudioLanguage": "en"}, "status": st}


class FakeYT:
    """A stand-in for Google's token endpoint and the YouTube Data API. CHANNEL (shared between runs if given) holds the
    videos of the channel as (video id, tags), newest last, as YouTube would list them."""

    def __init__(self, fail_at=None, location="https://www.googleapis.com/upload/youtube/v3/videos?upload_id=1",
                 channel=None, read_error=None, bad_shape=None):
        self.calls, self.n, self.fail_at, self.location = [], 0, fail_at, location
        self.channel = channel if channel is not None else []
        self.read_error, self.bad_shape, self.pending = read_error, bad_shape, None

    def __call__(self, req, timeout=None):
        self.calls.append(req)
        url = req.full_url
        if url == Y.TOKEN_URL:
            return io.BytesIO(json.dumps({"access_token": ACCESS}).encode())
        if url.startswith("https://www.googleapis.com/youtube/v3/"):
            if self.read_error:
                raise urllib.error.HTTPError(url, self.read_error, "insufficient scope", {}, io.BytesIO(b"{}"))
            if url.startswith(Y.CHANNELS_URL):
                d = {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UUabcdefghijklmnop"}}}]}
                if self.bad_shape == "channels":
                    d = {"items": []}
            elif url.startswith(Y.ITEMS_URL):
                d = {"items": [{"contentDetails": {"videoId": v}} for v, _ in reversed(self.channel[-50:])]}
                if self.bad_shape == "items":
                    d = {"items": [{"contentDetails": {"videoId": "../x"}}]}
            else:
                want = url.split("id=", 1)[1].split(",")
                d = {"items": [{"id": v, "snippet": {"tags": t}} for v, t in self.channel if v in want]}
            return io.BytesIO(json.dumps(d).encode())
        if url == Y.UPLOAD_URL:
            self.pending = json.loads(req.data.decode())["snippet"].get("tags", [])
            r = io.BytesIO(b"")
            r.headers = {"Location": self.location}
            return r
        self.n += 1
        if self.fail_at == self.n:
            raise OSError("network down")
        vid = "v%09dX" % (len(self.channel) + 1)
        self.channel.append((vid, self.pending))
        return io.BytesIO(json.dumps({"id": vid}).encode())


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = {"ARTIFACT_KEY": KEY, "YT_CLIENT_ID": "cid", "YT_CLIENT_SECRET": SECRET, "YT_REFRESH_TOKEN": REFRESH}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def make(self, items=None, files=("a.mp4", "b.mp4"), plan=None, extra=None):
        root = os.path.join(self.d, "root%d" % len(os.listdir(self.d)))
        os.makedirs(os.path.join(root, "out"))
        os.makedirs(os.path.join(root, "state"))
        for f in files:
            open(os.path.join(root, "out", f), "wb").write(b"\0" * 1000)
        if plan is None:
            plan = {"version": 1, "day": "2026-12-09", "items": items if items is not None else [
                {"file": "a.mp4", "id": "0123456789", "lang": "en", "meta": meta()},
                {"file": "b.mp4", "id": "0123456789", "lang": "ar", "meta": meta()}]}
        open(os.path.join(root, "out", "upload.json"), "w").write(json.dumps(plan))
        for rel, data in (extra or {}).items():
            open(os.path.join(root, rel), "wb").write(data)
        art = os.path.join(self.d, "v%d.bin" % len(os.listdir(self.d)))
        pack_t(root, art, self.env, self.sign_key if hasattr(self, "sign_key") else SIGN_KEY)
        return art

    def run_it(self, art, fake=None, env=None, now=None):
        done, fake = [], fake or FakeYT()
        args = args_for(art)
        buf = io.StringIO()
        err = None
        with contextlib.redirect_stdout(buf):
            try:
                Y.run(args, env or self.env, done, fake, now)
            except (Y.Stop, A.Refused) as e:
                err = e
        return done, fake, buf.getvalue(), err


class Upload(Base):
    def test_uploads_each_item_and_reports_ids(self):
        done, fake, out, err = self.run_it(self.make())
        self.assertIsNone(err)
        self.assertEqual([(x["id"], x["lang"]) for x in done], [("0123456789", "en"), ("0123456789", "ar")])
        self.assertTrue(all(Y.YT_RX.match(x["yt"]) for x in done))
        self.assertEqual(sum(1 for c in fake.calls if c.full_url == Y.TOKEN_URL), 1)

    def test_nothing_secret_is_printed(self):
        _, _, out, _ = self.run_it(self.make())
        for v in (SECRET, REFRESH, ACCESS, KEY):
            self.assertNotIn(v, out)

    def test_main_writes_one_output_line(self):
        art = self.make()
        gh = os.path.join(self.d, "gh.out")
        env = dict(self.env, GITHUB_OUTPUT=gh)
        orig = Y.urllib.request.urlopen
        Y.urllib.request.urlopen = FakeYT()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = Y.main(["--in", art, "--run-id", "7", "--attempt", "1", "--orig", ORIG, "--tree", TREE, "--repo", REPO,
                             "--sign-pub", PUB, "--transport-eph", EPH[art], "--transport-attempt", "1",
                             "--current-attempt", "1", "--out-digest", DIG[art]], env)
        finally:
            Y.urllib.request.urlopen = orig
        lines = open(gh).read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("uploaded=["))
        self.assertEqual(len(json.loads(lines[0][9:])), 2)
        self.assertEqual(rc, 0)

    def test_a_late_approval_publishes_now(self):
        import datetime as dt
        now = dt.datetime(2026, 12, 9, 12, 0, tzinfo=dt.timezone.utc)
        m = Y.fix_status(meta(when="2026-12-09T06:00:00Z"), now)
        self.assertEqual(m["status"]["privacyStatus"], "public")
        self.assertNotIn("publishAt", m["status"])
        m = Y.fix_status(meta(when="2026-12-10T06:00:00Z"), now)
        self.assertEqual(m["status"], meta(when="2026-12-10T06:00:00Z")["status"])

    def test_partial_failure_still_reports_what_was_sent(self):
        done, fake, args = [], FakeYT(fail_at=2), args_for(self.make())
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(OSError):
            Y.run(args, self.env, done, fake)
        self.assertEqual(len(done), 1)


class R48Duplicates(Base):
    """R4-8 (item 1): YouTube is the record of what was sent; a failure to read it never counts as "not sent"."""

    def test_each_short_carries_its_machine_tag(self):
        done, fake, _, err = self.run_it(self.make())
        self.assertIsNone(err)
        self.assertEqual(sorted(t[-1] for _, t in fake.channel), ["n72-0123456789-ar", "n72-0123456789-en"])
        self.assertIn("x", fake.channel[0][1])                 # the tags job make wrote are kept

    def test_stale_hand_over_does_not_send_again(self):
        # run A uploads; run B was made BEFORE A's upload was recorded (its shorts log is old): nothing is sent twice
        channel = []
        a, _, _, err = self.run_it(self.make(), FakeYT(channel=channel))
        self.assertIsNone(err)
        fake_b = FakeYT(channel=channel)
        b, _, out, err = self.run_it(self.make(), fake_b)
        self.assertIsNone(err)
        self.assertEqual(len(channel), 2)
        self.assertEqual([c for c in fake_b.calls if c.full_url == Y.UPLOAD_URL], [])
        self.assertEqual(sorted(x["yt"] for x in b), sorted(x["yt"] for x in a))   # reported with YouTube's ids
        self.assertIn("not sent again", out)

    def test_uploaded_but_not_recorded_is_recorded_by_the_next_run(self):
        # the first short went up, then the job died before anything was recorded; the rerun sends only the second
        channel = []
        fake = FakeYT(fail_at=2, channel=channel)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(OSError):
            Y.run(args_for(self.make()), self.env, [], fake)
        self.assertEqual(len(channel), 1)
        done, fake2, _, err = self.run_it(self.make(), FakeYT(channel=channel))
        self.assertIsNone(err)
        self.assertEqual(len(channel), 2)
        self.assertEqual(len([c for c in fake2.calls if c.full_url == Y.UPLOAD_URL]), 1)
        self.assertEqual(len(done), 2)                          # both reported: record_uploads catches up

    def test_two_runs_at_once_the_second_sees_the_first_before_each_short(self):
        # run B starts while run A is between its two shorts: B's check right before each short sees A's upload
        channel = [("v000000001X", ["n72-0123456789-en"])]
        done, fake, _, err = self.run_it(self.make(), FakeYT(channel=channel))
        self.assertIsNone(err)
        self.assertEqual(len([c for c in fake.calls if c.full_url == Y.UPLOAD_URL]), 1)
        self.assertEqual(sorted(t[-1] for _, t in channel), ["n72-0123456789-ar", "n72-0123456789-en"])

    def test_channel_unreadable_sends_nothing(self):
        for kw in ({"read_error": 403}, {"read_error": 500}, {"bad_shape": "channels"}, {"bad_shape": "items"}):
            fake = FakeYT(**kw)
            done, fake, _, err = self.run_it(self.make(), fake)
            self.assertIsInstance(err, Y.Stop, kw)
            self.assertEqual(done, [], kw)
            self.assertEqual([c for c in fake.calls if c.full_url == Y.UPLOAD_URL], [], kw)

    def test_damaged_shorts_log_sends_nothing(self):
        for data in (b"{not json", b"[1, 2]"):
            fake = FakeYT()
            done, fake, _, err = self.run_it(self.make_with_dirs({"logb/shorts_log.json": data}), fake)
            self.assertIsInstance(err, Y.Stop)
            self.assertEqual([c for c in fake.calls if c.full_url == Y.UPLOAD_URL], [])

    make_with_dirs = None


class Refusals(Base):
    def assertStops(self, art, why, env=None, fake=None):
        fake = fake or FakeYT()
        done, fake, _, err = self.run_it(art, fake, env)
        self.assertIsNotNone(err, why)
        self.assertEqual(done, [], why)
        # nothing was SENT: only the token, the start of an upload and (R4-8) reads of the channel are allowed here
        self.assertEqual([c for c in fake.calls if c.full_url != Y.TOKEN_URL and c.full_url != Y.UPLOAD_URL
                          and not c.full_url.startswith("https://www.googleapis.com/youtube/v3/")], [], why)
        return err

    def test_refuses_github_or_cloudflare_tokens(self):
        for k in ("PUSH_TOKEN", "NEXT72H_TOKEN", "CLOUDFLARE_API_TOKEN", "CF_PAGES_TOKEN", "GITHUB_TOKEN"):
            err = self.assertStops(self.make(), k, env=dict(self.env, **{k: "x"}))
            self.assertIn(k, str(err))

    def test_refuses_a_tampered_or_foreign_artifact(self):
        art = self.make()
        with open(art, "r+b") as f:
            f.seek(100)
            b = f.read(1)
            f.seek(100)
            f.write(bytes([b[0] ^ 1]))
        fake = FakeYT()
        self.assertIsInstance(self.assertStops(art, "tampered", fake=fake), A.Refused)
        self.assertEqual(fake.calls, [])                       # not even the token is asked for
        art = self.make()
        with self.assertRaises(A.Refused):
            Y.run(args_for(art, run="8"), self.env, [], FakeYT())

    def test_r47_refuses_what_job_make_did_not_sign(self):
        # a job that holds VIDEO_ARTIFACT_KEY signs a hand-over with its own key: nothing is sent, not even a token asked
        kd = tempfile.mkdtemp(prefix="t-other-")
        try:
            self.sign_key = os.path.join(kd, "k.pem")
            A.keygen(self.sign_key)
            art = self.make()
            del self.sign_key
            fake = FakeYT()
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(A.Refused) as c:
                Y.run(args_for(art), self.env, [], fake)
            self.assertEqual((str(c.exception), fake.calls), ("bad-signature", []))
        finally:
            shutil.rmtree(kd, ignore_errors=True)
        # R4-9: the hand-over key itself is bound to the repository: another one no longer fits (bad-tag)
        for kw, why in (({"tree": "f" * 40}, ("other-tree",)), ({"repo": "x/y"}, ("bad-tag", "other-repository"))):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(A.Refused) as c:
                Y.run(args_for(self.make(), **kw), self.env, [], FakeYT())
            self.assertIn(str(c.exception), why)

    def test_r47_never_sends_a_story_twice(self):
        # the same story and language under two file names: refused before anything is sent
        items = [{"file": "a.mp4", "id": "0123456789", "lang": "en", "meta": meta()},
                 {"file": "b.mp4", "id": "0123456789", "lang": "en", "meta": meta()}]
        fake = FakeYT()
        err = self.assertStops(self.make(items=items), "same id and language twice", fake=fake)
        self.assertIn("listed twice", str(err))
        # already in the shorts log of the hand-over (uploaded by an earlier run): nothing is sent again
        log = json.dumps({"2026-12-08": [{"id": "0123456789", "lang": "ar", "yt": "abcdefghijk"}]}).encode()
        art = self.make_with_dirs({"logb/shorts_log.json": log})
        fake = FakeYT()
        err = self.assertStops(art, "already uploaded", fake=fake)
        self.assertIn("already in the shorts log", str(err))
        self.assertEqual([c for c in fake.calls if c.full_url == Y.UPLOAD_URL], [])
        # a log entry WITHOUT a video id (not uploaded) does not count
        log2 = json.dumps({"2026-12-08": [{"id": "0123456789", "lang": "ar", "error": "x"}]}).encode()
        done, _, _, err = self.run_it(self.make_with_dirs({"logb/shorts_log.json": log2}))
        self.assertIsNone(err)
        self.assertEqual(len(done), 2)

    def make_with_dirs(self, extra):
        root = os.path.join(self.d, "root%d" % len(os.listdir(self.d)))
        for rel in extra:
            os.makedirs(os.path.join(root, os.path.dirname(rel)), exist_ok=True)
        os.makedirs(os.path.join(root, "out"))
        os.makedirs(os.path.join(root, "state"))
        for f in ("a.mp4", "b.mp4"):
            open(os.path.join(root, "out", f), "wb").write(b"\0" * 1000)
        plan = {"version": 1, "day": "2026-12-09", "items": [
            {"file": "a.mp4", "id": "0123456789", "lang": "en", "meta": meta()},
            {"file": "b.mp4", "id": "0123456789", "lang": "ar", "meta": meta()}]}
        open(os.path.join(root, "out", "upload.json"), "w").write(json.dumps(plan))
        for rel, data in extra.items():
            open(os.path.join(root, rel), "wb").write(data)
        art = os.path.join(self.d, "v%d.bin" % len(os.listdir(self.d)))
        pack_t(root, art, self.env, SIGN_KEY)
        return art

    def test_refuses_bad_plans(self):
        good = {"file": "a.mp4", "id": "0123456789", "lang": "en", "meta": meta()}
        cases = {
            "path": dict(good, file="../a.mp4"),
            "subdir": dict(good, file="x/a.mp4"),
            "not mp4": dict(good, file="a.sh"),
            "id": dict(good, id="0123"),
            "lang": dict(good, lang="fr"),
            "extra field": dict(good, cmd="rm -rf /"),
            "missing file": dict(good, file="zzz.mp4"),
            "status": dict(good, meta={"snippet": meta()["snippet"], "status": {"privacyStatus": "unlisted",
                                                                             "containsSyntheticMedia": True}}),
            "synthetic flag": dict(good, meta={"snippet": meta()["snippet"], "status": {"privacyStatus": "public"}}),
            "title": dict(good, meta=meta(title="x" * 101)),
        }
        for name, item in cases.items():
            self.assertStops(self.make(items=[item]), name)
        self.assertStops(self.make(items=[good] * 2), "twice")
        self.assertStops(self.make(items=[]), "empty")
        self.assertStops(self.make(plan={"version": 2, "items": [good]}), "version")

    def test_refuses_a_youtube_upload_address_elsewhere(self):
        self.assertStops(self.make(), "location", fake=FakeYT(location="https://evil.example/upload"))

    def test_needs_the_youtube_keys(self):
        env = dict(self.env)
        del env["YT_REFRESH_TOKEN"]
        self.assertStops(self.make(), "keys", env=env)


class Copy(unittest.TestCase):
    def test_artifact_py_is_the_next72h_copy(self):
        d = os.environ.get("NEXT72H_DIR")
        self.assertTrue(d, "NEXT72H_DIR is not set: the copy of ci/artifact.py cannot be compared (a failure, not a skip)")
        self.assertEqual(open(os.path.join(ROOT, "ci", "artifact.py"), "rb").read(),
                         open(os.path.join(d, "ci", "artifact.py"), "rb").read())


class Compat(Base):
    def test_metadata_written_by_job_make_passes_the_uploader_checks(self):
        """next72h media/daily_shorts.py upload_meta() (job make) against ytupload.check_plan() (job upload)."""
        d = os.environ.get("NEXT72H_DIR")
        self.assertTrue(d, "NEXT72H_DIR is not set (a failure, not a skip)")
        import types

        class Any:   # stands for the rendering libraries: any attribute, any call, never used by upload_meta()
            def __getattr__(self, k):
                return Any()

            def __call__(self, *a, **k):
                return Any()

            def __iter__(self):
                return iter(())
        for name in ("numpy", "soundfile", "PIL", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFilter", "media.internet_video"):
            m = types.ModuleType(name)
            m.__getattr__ = lambda k: Any()
            sys.modules.setdefault(name, m)
        sys.path.insert(0, d)
        try:
            import importlib
            ds = importlib.import_module("media.daily_shorts")
        finally:
            sys.path.remove(d)
        import datetime as dt
        f = {"id": "0123456789", "slug": "a-b", "text_en": "T", "text_ar": "ت", "probability": 70, "why_en": "w", "why_ar": "و",
             "category": "markets"}
        items = []
        for lang, when in (("en", ds.NOW + dt.timedelta(hours=5)), ("ar", ds.NOW - dt.timedelta(hours=1))):
            items.append({"file": "a.mp4" if lang == "en" else "b.mp4", "id": f["id"], "lang": lang,
                          "meta": ds.upload_meta(f, {"title": "A title", "hook": "h"}, lang, when)})
        art = self.make(items=items)
        done, _, _, err = self.run_it(art)
        self.assertIsNone(err)
        self.assertEqual(len(done), 2)


R48Duplicates.make_with_dirs = Refusals.make_with_dirs

class R49Transport(Base):
    """R4-9: the hand-over key of the run is worked out from VIDEO_ARTIFACT_KEY and job make's public half."""

    def test_r49_wrong_or_missing_eph_sends_nothing(self):
        art = self.make()
        other = A.transport_send(A.transport_pub(self.env, 7, 1, REPO))[0]
        for eph, why in ((other, "bad-tag"), ("", "transport-pub-bad-length"), ("!!", "transport-pub-not-base64"), ("AAAA", "transport-pub-bad-length"),
                         ("A" * 43 + "=", "transport-derive-failed")):
            fake = FakeYT()
            with self.subTest(eph=eph[:8]):
                with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(A.Refused) as c:
                    Y.run(args_for(art, eph=eph), self.env, [], fake)
                self.assertEqual((str(c.exception), fake.calls), (why, []))

    def test_r49_another_attempt_or_key_does_not_open_it(self):
        art = self.make()
        a = args_for(art)
        a["--attempt"] = "2"
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(A.Refused):
            Y.run(a, self.env, [], FakeYT())
        env = dict(self.env, ARTIFACT_KEY=base64.b64encode(os.urandom(32)).decode())
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(A.Refused) as c:
            Y.run(args_for(art), env, [], FakeYT())
        self.assertEqual(str(c.exception), "bad-tag")

    def test_r49_main_needs_the_eph_argument(self):
        art = self.make()
        with self.assertRaises(SystemExit):
            Y.main(["--in", art, "--run-id", "7", "--attempt", "1", "--orig", ORIG, "--tree", TREE, "--repo", REPO,
                    "--sign-pub", PUB], self.env)


class R410(Base):
    """R4-10: the attempts that produced the hand-over; only the result folder push showed is sent; no test hand-over."""

    def make_at(self, prep_att, make_att, label="video"):
        root = os.path.join(self.d, "r410_%d" % len(os.listdir(self.d)))
        os.makedirs(os.path.join(root, "out"))
        os.makedirs(os.path.join(root, "state"))
        for f in ("a.mp4", "b.mp4"):
            open(os.path.join(root, "out", f), "wb").write(b"\0" * 1000)
        plan = {"version": 1, "day": "2026-12-09", "items": [
            {"file": "a.mp4", "id": "0123456789", "lang": "en", "meta": meta()},
            {"file": "b.mp4", "id": "0123456789", "lang": "ar", "meta": meta()}]}
        open(os.path.join(root, "out", "upload.json"), "w").write(json.dumps(plan))
        art = os.path.join(self.d, "r410_%d.bin" % len(os.listdir(self.d)))
        pack_t(root, art, self.env, SIGN_KEY, prep_att, make_att, label)
        return art

    def go(self, args, fake=None):
        fake = fake or FakeYT()
        done = []
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                Y.run(args, self.env, done, fake)
                return done, fake, None
            except (Y.Stop, A.Refused) as e:
                return done, fake, e

    def test_r410_reruns_send(self):
        for pa, ma, cur in ((1, 1, 2), (1, 2, 2), (2, 2, 2), (1, 1, 3)):
            with self.subTest(prep=pa, make=ma, upload=cur):
                done, _, err = self.go(args_for(self.make_at(pa, ma), current=str(cur)))
                self.assertIsNone(err)
                self.assertEqual(len(done), 2)

    def test_r410_wrong_attempts_send_nothing(self):
        art = self.make_at(1, 2)
        for change, why in (({"--transport-attempt": "2"}, "bad-tag"), ({"--attempt": "1"}, "other-attempt"),
                            ({"--current-attempt": "1"}, "attempt-from-the-future"),
                            ({"--transport-attempt": "3"}, "transport-attempt-out-of-order")):
            a = dict(args_for(art, current="2"), **change)
            done, fake, err = self.go(a)
            with self.subTest(change=change):
                self.assertIsInstance(err, A.Refused)
                self.assertEqual((str(err), done, fake.calls), (why, [], []))

    def test_r410_only_the_folder_push_showed(self):
        art = self.make_at(1, 1)
        for d in ("0" * 64, "", "xyz"):
            done, fake, err = self.go(args_for(art, digest=d))
            with self.subTest(digest=d[:8]):
                self.assertIsInstance(err, Y.Stop)
                self.assertEqual((done, fake.calls), ([], []))           # not even the token is asked for

    def test_r410_test_hand_over_refused(self):
        art = self.make_at(1, 1, label="video-test")
        done, fake, err = self.go(args_for(art))
        self.assertEqual((str(err), done, fake.calls), ("other-label", [], []))


if __name__ == "__main__":
    unittest.main(verbosity=1)
