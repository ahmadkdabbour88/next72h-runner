#!/usr/bin/env python3
"""Tests for tests/workflows/check_workflows.py: the strict YAML loader (Y-1..Y-11) and that each check fails on a
synthetic bad workflow (so a PASS on the real files means something). Run: python3 -I tests/workflows/test_check_workflows.py
"""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("cw", os.path.join(HERE, "check_workflows.py"))
cw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cw)

GOOD_SITE = """name: site
on:
  schedule:
    - cron: "17 * * * *"
  workflow_dispatch:
permissions:
  contents: read
concurrency: { group: site, cancel-in-progress: false }
jobs:
  site:
    runs-on: ubuntu-latest
    timeout-minutes: 40
    steps:
      - uses: actions/checkout@0123456789abcdef0123456789abcdef01234567
      - name: Run
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
          AI_MODEL: ${{ vars.AI_MODEL }}
        run: bash ci/update.sh
"""
INV = "name\tclass\tconsumer\nGEMINI_API_KEY\tS\tx\nAI_MODEL\tC\tx\n"


class Y(unittest.TestCase):
    def test_y01_on_and_yes_stay_text(self):
        d = cw.load_workflow("on: push\nname: yes\njobs: {}\n")
        self.assertIn("on", d)
        self.assertEqual(d["name"], "yes")

    def test_y02_multiple_documents(self):
        with self.assertRaises(cw.Unsupported):
            cw.load_workflow("name: a\n---\nname: b\n")

    def test_y03_anchor_alias_merge(self):
        for t in ("name: &a x\njobs: *a\n", "jobs:\n  a: &d {x: 1}\n  b:\n    <<: *d\n", "name: x\nenv:\n  <<: {a: b}\n"):
            with self.subTest(t=t[:15]):
                with self.assertRaises(cw.Unsupported):
                    cw.load_workflow(t)

    def test_y04_tags(self):
        for t in ("name: !!str x\n", "name: !custom x\n", "jobs: !!map {}\n"):
            with self.subTest(t=t):
                with self.assertRaises(cw.Unsupported):
                    cw.load_workflow(t)

    def test_y05_complex_and_duplicate_keys(self):
        for t in ("? [a, b]\n: c\n", "name: a\nname: b\n", "jobs:\n  x: {}\n  x: {}\n"):
            with self.subTest(t=t[:10]):
                with self.assertRaises(cw.Unsupported):
                    cw.load_workflow(t)

    def test_y06_incomplete_expression(self):
        with self.assertRaises(cw.Unsupported):
            cw.load_workflow("name: ${{ secrets.X\njobs: {}\n")

    def test_y07_boolean_field_strict(self):
        with self.assertRaises(cw.Unsupported):
            cw.load_workflow("jobs:\n  a:\n    steps:\n      - run: x\n        continue-on-error: yes\n")
        cw.load_workflow("jobs:\n  a:\n    steps:\n      - run: x\n        continue-on-error: false\n")

    def test_y08_number_field_strict(self):
        with self.assertRaises(cw.Unsupported):
            cw.load_workflow("jobs:\n  a:\n    timeout-minutes: 1.5\n")

    def test_y09_truncated_file_fails(self):
        with self.assertRaises(cw.Unsupported):
            cw.load_workflow(GOOD_SITE[:GOOD_SITE.index("concurrency") + 20])

    def test_y10_unknown_top_level_key(self):
        with self.assertRaises(cw.Unsupported):
            cw.load_workflow("name: a\nbogus: 1\n")

    def test_y11_permissions_closed_set(self):
        with self.assertRaises(cw.Unsupported):
            cw.load_workflow("permissions:\n  contents: admin\n")
        with self.assertRaises(cw.Unsupported):
            cw.load_workflow("permissions:\n  everything: read\n")
        cw.load_workflow("permissions: read-all\n")


class Checks(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.inv = os.path.join(self.d, "inv.tsv")
        open(self.inv, "w").write(INV)

    def tearDown(self):
        shutil.rmtree(self.d)

    def run_on(self, site):
        open(os.path.join(self.d, "site.yml"), "w").write(site)
        return cw.check_all(self.d, self.inv)

    def failed_ids(self, site):
        # the small fixtures here are not the production layout, so V-20 (exact jobs and permissions) and R3-2 (exact
        # failure conditions) of the real site.yml / video.yml are checked on the real files instead (ReviewBypasses, R32)
        _, fails = self.run_on(site)
        return sorted({f.split(" ")[0] for f in fails} - {"V-20", "R3-2", "R4-6", "R4-7", "R4-11", "R4-12", "R4-13", "R4-14", "R4-16"})   # R4-6/R4-7/R4-11/R4-12/R4-13/R4-14/R4-16: checked on the real files (R46, R47, R411)

    def test_good_passes(self):
        self.assertEqual(self.failed_ids(GOOD_SITE), [])

    def test_bad_cases_fail(self):
        cases = {
            "V-1": GOOD_SITE.replace("GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}", "NEW_KEY: ${{ secrets.NEW_KEY }}"),
            "V-1c": GOOD_SITE.replace("@0123456789abcdef0123456789abcdef01234567", "@v5"),
            "V-1b": GOOD_SITE.replace("run: bash ci/update.sh", "run: echo x >> $GITHUB_ENV"),
            "V-1e": GOOD_SITE.replace("run: bash ci/update.sh", "run: sleep 99 & bash ci/update.sh"),
            "V-12": GOOD_SITE.replace("AI_MODEL: ${{ vars.AI_MODEL }}", "AI_MODEL: ${{ vars.MY_API_KEY }}"),
            "H3": GOOD_SITE.replace("jobs:\n  site:\n", "jobs:\n  site:\n    env:\n      X: ${{ secrets.GEMINI_API_KEY }}\n"),
            "V-4": GOOD_SITE.replace("AI_MODEL: ${{ vars.AI_MODEL }}", "AI_MODEL: ${{ vars.TELEGRAM_CHAT }}"),
            "Y-PARSE": GOOD_SITE.replace("timeout-minutes: 40", "timeout-minutes: forty"),
        }
        for cid, text in cases.items():
            with self.subTest(check=cid):
                self.assertIn(cid, self.failed_ids(text))


S1B_SITE = """name: site
on:
  workflow_dispatch:
permissions: {}
concurrency: { group: site, cancel-in-progress: false }
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@0123456789abcdef0123456789abcdef01234567
        with:
          token: ${{ secrets.NEXT72H_READ_TOKEN }}
          persist-credentials: false
      - name: Run
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
          ARTIFACT_KEY: ${{ secrets.ARTIFACT_KEY }}
        run: bash ci/update.sh
      - uses: actions/upload-artifact@UP
  land:
    needs: build
    environment: production
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@0123456789abcdef0123456789abcdef01234567
        with:
          ref: main
          token: ${{ secrets.NEXT72H_TOKEN }}
          persist-credentials: false
      - uses: actions/download-artifact@DOWN
      - name: Run
        env:
          PUSH_TOKEN: ${{ secrets.NEXT72H_TOKEN }}
          CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}
          ARTIFACT_KEY: ${{ secrets.ARTIFACT_KEY }}
        run: bash ci/update.sh
  post:
    needs: land
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@0123456789abcdef0123456789abcdef01234567
        with:
          token: ${{ secrets.NEXT72H_READ_TOKEN }}
          persist-credentials: false
      - run: python -m agent.health
""".replace("UP", cw.S1B_UPLOAD).replace("DOWN", cw.S1B_DOWNLOAD)
S1B_INV = INV + "".join("%s\tS\tx\n" % n for n in ("NEXT72H_READ_TOKEN", "NEXT72H_TOKEN", "ARTIFACT_KEY",
                                                     "CLOUDFLARE_API_TOKEN", "PUSH_TOKEN"))


class Triggers(Checks):
    def test_stranger_events_fail(self):
        for ev in ("pull_request", "pull_request_target", "workflow_run", "issue_comment", "issues", "fork", "workflow_call"):
            site = GOOD_SITE.replace("on:\n", "on:\n  %s:\n" % ev, 1)
            self.assertIn("V-18", self.failed_ids(site), ev)

    def test_allowed_events_pass(self):
        self.assertNotIn("V-18", self.failed_ids(GOOD_SITE))


class S4bVideo(Checks):
    REAL = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".github", "workflows", "video.yml")).read()

    def video_fails(self, text):
        open(os.path.join(self.d, "video.yml"), "w").write(text)
        _, fails = self.run_on(GOOD_SITE)
        return [f for f in fails if f.startswith(("S4", "V-1", "V-21"))]

    def test_real_video_passes(self):
        self.assertEqual(self.video_fails(self.REAL), [])

    def test_bad_variants_fail(self):
        cases = {
            "make gets the write token": self.REAL.replace("READ_TOKEN: " + cw.R411_READ,   # R4-11: the line's new form
                                                           "READ_TOKEN: ${{ secrets.NEXT72H_TOKEN }}"),
            "make checkout with the write token": self.REAL.replace(
                "token: " + cw.R411_READ + "   # read-only", "token: ${{ secrets.NEXT72H_TOKEN }}     # x"),
            "YouTube key in make": self.REAL.replace("          # R4-6: NO YouTube key here",
                                                     "          YT_REFRESH_TOKEN: ${{ secrets.YT_REFRESH_TOKEN }}\n          # R4-6: NO YouTube key here"),
            "push runs a video script": self.REAL.replace("VIDEO_PART: push", "VIDEO_PART: make"),
            "push checks out the default branch": self.REAL.replace("ref: ${{ inputs.next72h_ref }}               # ci/ of main", "# ci/ of main"),
            # R4-10: the tested branch's code with the production write token
            "push of any branch in github-publish": self.REAL.replace(
                "environment: ${{ inputs.next72h_ref == 'main' && 'github-publish' || 'video-test' }}   # R4-6 / R4-10",
                "environment: github-publish"),
            "site key in video": self.REAL.replace("secrets.VIDEO_ARTIFACT_KEY", "secrets.ARTIFACT_KEY"),
            "push without its environment": self.REAL.replace(
                "    environment: ${{ inputs.next72h_ref == 'main' && 'github-publish' || 'video-test' }}   # R4-6 / R4-10\n", ""),
            "unpinned download": self.REAL.replace("download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333",
                                                   "download-artifact@v8"),
        }
        for name, text in cases.items():
            self.assertNotEqual(text, self.REAL, name)
            self.assertTrue(self.video_fails(text), name)


class ReviewBypasses(Checks):
    """Review M1: the four ways round the checker that the independent review found must all fail now."""
    WF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".github", "workflows")
    SITE = open(os.path.join(WF, "site.yml")).read()
    VIDEO = open(os.path.join(WF, "video.yml")).read()

    def setUp(self):
        super().setUp()
        self.inv = os.path.join(self.WF, "..", "..", "ci", "secrets-inventory.tsv")

    def fails(self, site, video):
        open(os.path.join(self.d, "video.yml"), "w").write(video)
        _, f = self.run_on(site)
        return f

    def test_real_pass(self):
        self.assertEqual(self.fails(self.SITE, self.VIDEO), [])

    def test_bypasses_fail(self):
        gem = "GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}"
        self.assertIn(gem, self.SITE)
        cases = {
            "a: bracket secrets in build": (self.SITE.replace(gem, gem + "\n          PUSH_TOKEN: ${{ secrets['NEXT72H_TOKEN'] }}", 1), self.VIDEO),
            "b: toJSON(secrets)": (self.SITE.replace(gem, "GEMINI_API_KEY: ${{ toJSON(secrets) }}", 1), self.VIDEO),
            "c: bracket write token in video make": (self.SITE, self.VIDEO.replace(
                "READ_TOKEN: " + cw.R411_READ, "READ_TOKEN: ${{ secrets['NEXT72H_TOKEN'] }}", 1)),   # R4-11: the line's new form
            "d: write permissions on build": (self.SITE.replace("      models: read", "      models: read\n      actions: write", 1), self.VIDEO),
            "e: secret in job-level env": (self.SITE.replace("  post:\n", "  post:\n    env:\n      X: ${{ secrets.CLOUDFLARE_API_TOKEN }}\n", 1), self.VIDEO),
            "g: upper-case SECRETS": (self.SITE.replace(gem, gem + "\n          PUSH_TOKEN: ${{ SECRETS.NEXT72H_TOKEN }}", 1), self.VIDEO),
            "h: Secrets mixed case": (self.SITE, self.VIDEO.replace("READ_TOKEN: " + cw.R411_READ, "READ_TOKEN: ${{ Secrets.NEXT72H_TOKEN }}", 1)),
            "i: GITHUB.TOKEN": (self.SITE.replace(gem, gem + "\n          X: ${{ GITHUB.TOKEN }}", 1), self.VIDEO),
            "f: video make gets contents read": (self.SITE, self.VIDEO.replace("    permissions: {}\n    outputs:", "    permissions:\n      contents: read\n    outputs:", 1)),
        }
        for name, (site, video) in cases.items():
            self.assertTrue(site != self.SITE or video != self.VIDEO, name + " (mutation applied)")
            self.assertTrue(self.fails(site, video), name)


class R32(Checks):
    """R3-2: exact conditions; every weaker or wrong form fails."""
    WF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".github", "workflows")
    SITE = open(os.path.join(WF, "site.yml")).read()
    VIDEO = open(os.path.join(WF, "video.yml")).read()

    def setUp(self):
        super().setUp()
        self.inv = os.path.join(self.WF, "..", "..", "ci", "secrets-inventory.tsv")

    def r32(self, site, video):
        open(os.path.join(self.d, "video.yml"), "w").write(video)
        _, f = self.run_on(site)
        return [x for x in f if x.startswith("R3-2")]

    def test_real_pass(self):
        self.assertEqual(self.r32(self.SITE, self.VIDEO), [])

    def test_bad_forms_fail(self):
        S, V = self.SITE, self.VIDEO
        up = "${{ !cancelled() && steps.run.outputs.artifact == 'yes' }}"
        cases = {
            "site upload without !cancelled()": (S.replace(up, "steps.run.outputs.artifact == 'yes'", 1), V),
            "site upload with always()": (S.replace(up, "${{ always() && steps.run.outputs.artifact == 'yes' }}", 1), V),
            "land old implicit success()": (S.replace("${{ !cancelled() && needs.build.outputs.artifact == 'yes' }}", "needs.build.outputs.artifact == 'yes'"), V),
            "land without artifact check": (S.replace("${{ !cancelled() && needs.build.outputs.artifact == 'yes' }}", "${{ !cancelled() }}"), V),
            "land not told the result": (S.replace("BUILD_RESULT: ${{ needs.build.result }}", "BUILD_RESULT: success"), V),
            "video upload without !cancelled()": (S, V.replace(up, "steps.run.outputs.artifact == 'yes'", 1)),
            "push old implicit success()": (S, V.replace("${{ !cancelled() && needs.make.outputs.artifact == 'yes' }}", "needs.make.outputs.artifact == 'yes'")),
            "push not told the result": (S, V.replace("MAKE_RESULT: ${{ needs.make.result }}", "MAKE_RESULT: ${{ needs.make.outputs.orig }}")),
        }
        for name, (site, video) in cases.items():
            self.assertTrue(site != S or video != V, name + " (mutation applied)")
            self.assertTrue(self.r32(site, video), name)


class R46(R32):
    """R4-6: the hand-over wiring and the split of the tokens, on the REAL site.yml and video.yml."""

    def fails(self, site, video, ids=("R4-6", "S1b", "V-1b", "V-20", "V-21", "S4b")):
        open(os.path.join(self.d, "video.yml"), "w").write(video)
        _, f = self.run_on(site)
        return [x for x in f if x.split(" ")[0] in ids]

    def test_real_pass(self):
        self.assertEqual(self.fails(self.SITE, self.VIDEO), [])

    def test_bad_forms_fail(self):
        S, V = self.SITE, self.VIDEO
        dl = "          name: site-${{ github.run_id }}-${{ github.run_attempt }}\n          path: ${{ runner.temp }}/in"
        self.assertEqual(S.count(dl), 2)
        cases = {
            # the split of the tokens
            "publish gets the Cloudflare token": (S.replace("          PUSH_TOKEN: ${{ secrets.NEXT72H_TOKEN }}\n          EVENT:",
                                                            "          PUSH_TOKEN: ${{ secrets.NEXT72H_TOKEN }}\n          CLOUDFLARE_API_TOKEN: ${{ secrets.CF_PAGES_TOKEN }}\n          EVENT:", 1), V),
            "deploy gets the GitHub write token": (S.replace("          CLOUDFLARE_API_TOKEN: ${{ secrets.CF_PAGES_TOKEN }}",
                                                             "          CLOUDFLARE_API_TOKEN: ${{ secrets.CF_PAGES_TOKEN }}\n          PUSH_TOKEN: ${{ secrets.NEXT72H_TOKEN }}"), V),
            "deploy uses the broad Cloudflare token": (S.replace("secrets.CF_PAGES_TOKEN", "secrets.CLOUDFLARE_API_TOKEN"), V),
            "record gets the Cloudflare token": (S.replace("          PART: record\n", "          PART: record\n          CLOUDFLARE_API_TOKEN: ${{ secrets.CF_PAGES_TOKEN }}\n"), V),
            "deploy checks out main": (S.replace("ref: ${{ needs.publish.outputs.saved }}", "ref: main"), V),
            "deploy checks out with the write token": (S.replace("token: ${{ secrets.NEXT72H_READ_TOKEN }}     # read-only: this job can never write to GitHub",
                                                                 "token: ${{ secrets.NEXT72H_TOKEN }}"), V),
            "publish in the old production environment": (S.replace("environment: github-publish                        # NEXT72H_TOKEN", "environment: production # x"), V),
            "deploy without its environment": (S.replace("    environment: cloudflare-deploy                     # CF_PAGES_TOKEN", "    # no environment"), V),
            # the conditions
            "deploy also after a failed save": (S.replace("if: ${{ needs.publish.outputs.deploy == 'yes' }}", "if: ${{ !cancelled() && needs.publish.outputs.deploy == 'yes' }}"), V),
            "record only after a good deploy": (S.replace("if: ${{ !cancelled() && needs.publish.outputs.log == 'yes' }}", "if: needs.publish.outputs.log == 'yes'"), V),
            "post with the old implicit success()": (S.replace("if: ${{ !cancelled() && (needs.publish.result == 'success' || needs.publish.result == 'failure') }}",
                                                               "if: needs.publish.result == 'success' || needs.publish.result == 'failure'"), V),
            "post with always()": (S.replace("if: ${{ !cancelled() && (needs.publish.result == 'success' || needs.publish.result == 'failure') }}",
                                             "if: ${{ always() }}"), V),
            # the hand-overs
            "publish does not need build": (S.replace("  publish:                                             # GitHub write token only: checks the build output and saves it\n    needs: build",
                                                      "  publish:\n    needs: []"), V),
            "deploy from another run": (S.replace(dl, dl + "\n          run-id: 123", 1), V),
            "deploy reads another file": (S.replace("          PART: deploy\n          ARTIFACT_IN: ${{ runner.temp }}/in/site-artifact.bin",
                                                    "          PART: deploy\n          ARTIFACT_IN: ${{ runner.temp }}/in/other.bin"), V),
            "record reads another publish log": (S.replace("PUBLISH_LOG_IN: ${{ runner.temp }}/in/site-publish-log.bin", "PUBLISH_LOG_IN: /tmp/x.bin"), V),
            "deploy is not told the tree": (S.replace("SAVED_TREE: ${{ needs.publish.outputs.tree }}", "SAVED_TREE: x"), V),
            "an extra upload in post": (S.replace("      - name: Health check and IndexNow (no secrets)",
                                                  "      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9\n        with: { name: x, path: y }\n      - name: Health check and IndexNow (no secrets)"), V),
            # the video upload
            "YouTube key in make": (S, V.replace("          # R4-6: NO YouTube key here", "          YT_REFRESH_TOKEN: ${{ secrets.YT_REFRESH_TOKEN }}\n          # R4-6: NO YouTube key here")),
            "upload without its environment": (S, V.replace("    environment: youtube\n", "")),
            "upload gets the write token": (S, V.replace("          ARTIFACT_KEY: ${{ secrets.VIDEO_ARTIFACT_KEY }}\n          YT_CLIENT_ID",
                                                         "          ARTIFACT_KEY: ${{ secrets.VIDEO_ARTIFACT_KEY }}\n          PUSH_TOKEN: ${{ secrets.NEXT72H_TOKEN }}\n          YT_CLIENT_ID")),
            "upload installs something": (S, V.replace('        run: /usr/bin/python3 -I -S ci/ytupload.py',
                                                       '        run: pip install google-api-python-client && /usr/bin/python3 -I -S ci/ytupload.py')),
            "upload checks out next72h": (S, V.replace("          persist-credentials: false                   # the runner repository itself",
                                                       "          repository: ahmadkdabbour88/next72h\n          token: ${{ secrets.NEXT72H_READ_TOKEN }}\n          persist-credentials: false                   # the runner")),
            "upload sets up python": (S, V.replace("      - name: Upload (YouTube only)",
                                                   "      - uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1\n        with: { python-version: '3.12' }\n      - name: Upload (YouTube only)")),
            "upload with write permission": (S, V.replace("      contents: read                                   # check out THIS", "      contents: write                                  # x")),
            "record_uploads runs a video script": (S, V.replace("VIDEO_PART: record_uploads", "VIDEO_PART: make")),
        }
        for name, (site, video) in cases.items():
            with self.subTest(case=name):
                self.assertTrue(site != S or video != V, name + " (mutation applied)")
                self.assertTrue(self.fails(site, video), name)


class S1b(R46):
    """S1b on the real site.yml (the small fixture of before described the single land job, which no longer exists)."""

    def test_s1b_bad_cases_fail(self):
        S, V = self.SITE, self.VIDEO
        cases = {
            "build gets the write token": S.replace("          ARTIFACT_KEY: ${{ secrets.ARTIFACT_KEY }}     # ci/update.sh keeps it out of the bot's environment",
                                                    "          ARTIFACT_KEY: ${{ secrets.ARTIFACT_KEY }}\n          X: ${{ secrets.NEXT72H_TOKEN }}"),
            "publish gets a bot key": S.replace("          PART: publish\n", "          PART: publish\n          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}\n"),
            "publish checks out the build output": S.replace("          ref: main                                    # NOT the build job's output",
                                                             "          ref: ${{ needs.build.outputs.orig }} # NOT"),
            "post gets a secret": S.replace("          PUBLISHED: ${{ needs.deploy.outputs.published }}",
                                            "          PUBLISHED: ${{ needs.deploy.outputs.published }}\n          K: ${{ secrets.GEMINI_API_KEY }}"),
            "unpinned upload": S.replace("upload-artifact@" + cw.S1B_UPLOAD, "upload-artifact@" + "1" * 40, 1),
            "download in build": S.replace("      - if: ${{ !cancelled() && steps.run.outputs.artifact == 'yes' }}   # R3-2: also after a failed build (its log)\n        uses: actions/upload-artifact@" + cw.S1B_UPLOAD,
                                           "      - if: ${{ !cancelled() && steps.run.outputs.artifact == 'yes' }}   # R3-2: also after a failed build (its log)\n        uses: actions/download-artifact@" + cw.S1B_DOWNLOAD),
        }
        for what, text in cases.items():
            with self.subTest(case=what):
                self.assertNotEqual(text, S, what + " (mutation applied)")
                self.assertTrue(self.fails(text, V), what)


class R47(R46):
    """R4-7: signature wiring, triggers, inputs in scripts, checkouts and installs, on the REAL site.yml and video.yml."""

    def test_r47_real_pass(self):
        self.assertEqual(self.fails(self.SITE, self.VIDEO, ids=("R4-7",)), [])

    def test_r47_bad_forms_fail(self):
        S, V = self.SITE, self.VIDEO
        cases = {
            "publish checks the build artifact with deploy's key": (S.replace("          BUILD_SIGPUB: ${{ needs.build.outputs.sigpub }}   # R4-7: only what job build signed is accepted\n          BUILD_RESULT",
                                                                    "          BUILD_SIGPUB: ${{ needs.deploy.outputs.logpub }}\n          BUILD_RESULT", 1), V),
            "record checks the deploy log with publish's key": (S.replace("DEPLOY_LOG_PUB: ${{ needs.deploy.outputs.logpub }}", "DEPLOY_LOG_PUB: ${{ needs.publish.outputs.logpub }}"), V),
            "build's sigpub not from its own step": (S.replace("sigpub: ${{ steps.run.outputs.sigpub }}", "sigpub: ${{ inputs.cron }}", 1), V),
            "push checks the video with a fixed key": (S, V.replace("          BUILD_SIGPUB: ${{ needs.make.outputs.sigpub }}    # R4-7: only what job make signed is accepted", "          BUILD_SIGPUB: abc")),
            "upload without the signature check": (S, V.replace(' --sign-pub "$BUILD_SIGPUB"', "")),
            "a pull_request trigger": (S.replace("  workflow_dispatch:\n", "  pull_request:\n  workflow_dispatch:\n", 1), V),
            "an input pasted into a script": (S, V.replace("        run: bash ci/video.sh\n", "        run: echo ${{ inputs.mode }}; bash ci/video.sh\n", 1)),
            "a checkout that keeps its credential": (S.replace("persist-credentials: false", "persist-credentials: true", 1), V),
            "setup-python back in job publish": (S.replace("      # R4-7 (item 8): no setup-python here", "      - uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0\n        with: { python-version: \"3.12\" }\n      # R4-7 (item 8): no setup-python here", 1), V),
            "pip install in job upload": (S, V.replace("        run: /usr/bin/python3 -I -S ci/ytupload.py", "        run: pip install requests && /usr/bin/python3 -I -S ci/ytupload.py")),
        }
        for name, (site, video) in cases.items():
            self.assertNotEqual(site + video, S + V, name)
            self.assertTrue(self.fails(site, video, ids=("R4-7",)), name)


class R49(R46):
    """R4-9: the hand-over key never in job make (it runs the third-party video libraries); job prep is stdlib only."""

    def test_r49_real_pass(self):
        self.assertEqual(self.fails(self.SITE, self.VIDEO, ids=("R4-9", "S4")), [])

    def test_r49_bad_forms_fail(self):
        S, V = self.SITE, self.VIDEO
        tp = "          TRANSPORT_PUB: ${{ needs.prep.outputs.tpub }}  # R4-9: encrypts to this; never holds VIDEO_ARTIFACT_KEY\n"
        self.assertIn(tp, V)
        cases = {
            "the key back in job make": V.replace(tp, tp + "          ARTIFACT_KEY: ${{ secrets.VIDEO_ARTIFACT_KEY }}\n", 1),
            "the key under another name in job make": V.replace(tp, tp + "          K2: ${{ secrets.VIDEO_ARTIFACT_KEY }}\n", 1),
            "make does not wait for prep": V.replace("  make:\n    needs: prep\n", "  make:\n", 1),
            "make encrypts to a fixed key": V.replace("TRANSPORT_PUB: ${{ needs.prep.outputs.tpub }}", "TRANSPORT_PUB: abc", 1),
            "make gives no ephpub": V.replace("      ephpub: ${{ steps.run.outputs.ephpub }}", "      ephpub: x", 1),
            "prep runs repository code": V.replace("          p=$(/usr/bin/python3 -I -S ci/artifact.py tpub", "          bash ci/video.sh; p=$(/usr/bin/python3 -I -S ci/artifact.py tpub", 1),
            "prep installs something": V.replace("          p=$(/usr/bin/python3 -I -S ci/artifact.py tpub", "          pip install x; p=$(/usr/bin/python3 -I -S ci/artifact.py tpub", 1),
            "prep gets another secret": V.replace("          ARTIFACT_KEY: ${{ secrets.VIDEO_ARTIFACT_KEY }}\n        run: |", "          ARTIFACT_KEY: ${{ secrets.VIDEO_ARTIFACT_KEY }}\n          G: ${{ secrets.GEMINI_API_KEY }}\n        run: |", 1),
            "prep checks out next72h": V.replace("  prep:", "  prep:", 1).replace("    steps:\n      - uses: actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09 # v5.1.0\n        with:\n          persist-credentials: false\n      - name: Public key", "    steps:\n      - uses: actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09 # v5.1.0\n        with:\n          repository: ahmadkdabbour88/next72h\n          persist-credentials: false\n      - name: Public key", 1),
            "push without make's ephpub": V.replace("          BUILD_EPHPUB: ${{ needs.make.outputs.ephpub }}    # R4-9: the hand-over key of this run, with VIDEO_ARTIFACT_KEY", "          BUILD_EPHPUB: abc", 1),
            "upload without the transport key": V.replace(' --transport-eph "$BUILD_EPHPUB"', "", 1),
        }
        for name, video in cases.items():
            with self.subTest(case=name):
                self.assertNotEqual(video, V, name + " (mutation applied)")
                self.assertTrue(self.fails(S, video, ids=("R4-9", "R4-6", "S4", "V-20", "S4b")), name)


class R410(R46):
    """R4-10: producer attempts, test mode apart from production, upload after push with its digest, fewer keys."""

    def test_r410_real_pass(self):
        self.assertEqual(self.fails(self.SITE, self.VIDEO, ids=("R4-10", "R4-9", "R4-6", "S4b", "V-21")), [])

    def test_r410_bad_forms_fail(self):
        S, V = self.SITE, self.VIDEO
        cases = {
            "upload without push": V.replace("    needs: [prep, make, push]\n", "    needs: [prep, make]\n", 1),
            "upload not waiting for the branch": V.replace(" && needs.push.outputs.pushed == 'yes'", "", 1),
            "upload without the digest": V.replace("          OUT_DIGEST: ${{ needs.push.outputs.outdigest }}   # R4-10: exactly what was approved\n", "", 1),
            "upload in test mode": V.replace(" && inputs.next72h_ref == 'main' && needs.make.outputs.artifact", " && needs.make.outputs.artifact", 1),
            "upload even after a failed push": V.replace("if: ${{ inputs.upload == '1' && inputs.next72h_ref", "if: ${{ !cancelled() && inputs.upload == '1' && inputs.next72h_ref", 1),
            "record in test mode": V.replace("!cancelled() && inputs.next72h_ref == 'main' && needs.upload.result", "!cancelled() && needs.upload.result", 1),
            "push downloads by its own attempt": V.replace("          name: video-${{ github.run_id }}-${{ needs.make.outputs.attempt }}   # R4-10: made in make's attempt\n          path: ${{ runner.temp }}/in\n      - name: Run (push)",
                                                           "          name: video-${{ github.run_id }}-${{ github.run_attempt }}\n          path: ${{ runner.temp }}/in\n      - name: Run (push)", 1),
            "push without make's attempt": V.replace("          BUILD_ATTEMPT: ${{ needs.make.outputs.attempt }}  # R4-10: the attempt that produced the hand-over\n", "", 1),
            "push without prep's attempt": V.replace("          BUILD_TATTEMPT: ${{ needs.prep.outputs.tattempt }}  # R4-10: the attempt of prep's key\n", "", 1),
            "prep without environment": V.replace("    environment: ${{ inputs.next72h_ref == 'main' && 'video-key' || 'video-test' }}   # R4-10: the key only in an environment\n", "", 1),
            "prep in the production environment for any branch": V.replace("${{ inputs.next72h_ref == 'main' && 'video-key' || 'video-test' }}", "video-key", 1),
            "OpenRouter back in make": V.replace("          PEXELS_API_KEY:", "          OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}\n          PEXELS_API_KEY:", 1),
            "make not told test mode": V.replace("          VIDEO_TEST: ${{ inputs.next72h_ref != 'main' && '1' || '0' }}\n          NEXT72H_REF: ${{ inputs.next72h_ref }}\n          ARTIFACT_OUT", "          ARTIFACT_OUT", 1),
            "make checks out main while push takes the branch": V.replace("          ref: ${{ inputs.next72h_ref }}               # R4-10: main, or the branch under test\n", "", 1),
            "upload by its own attempt": V.replace('--attempt "$BUILD_ATTEMPT" --transport-attempt', '--attempt "$GITHUB_RUN_ATTEMPT" --transport-attempt', 1),
        }
        for name, video in cases.items():
            with self.subTest(case=name):
                self.assertNotEqual(video, V, name + " (mutation applied)")
                self.assertTrue(self.fails(S, video, ids=("R4-10", "R4-9", "R4-6", "S4b", "V-21", "V-20")), name)


class R411(unittest.TestCase):
    """R4-11 (option B): test mode reaches only the temporary test repository with test tokens; production never does.
    Runs on a copy of ALL the real workflow files, one file changed at a time."""
    WF = os.path.join(HERE, "..", "..", ".github", "workflows")
    INVF = os.path.join(HERE, "..", "..", "ci", "secrets-inventory.tsv")
    IDS = ("R4-13", "R4-12", "R4-11", "R4-10", "R4-9", "R4-6", "S4b", "V-21", "V-20")

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.real = {f: open(os.path.join(self.WF, f), encoding="utf-8").read() for f in os.listdir(self.WF) if f.endswith(".yml")}

    def tearDown(self):
        shutil.rmtree(self.d)

    def fails(self, changed):
        for f, t in self.real.items():
            open(os.path.join(self.d, f), "w", encoding="utf-8").write(changed.get(f, t))
        _, fl = cw.check_all(self.d, self.INVF)
        return [x for x in fl if x.split(" ")[0] in self.IDS]

    def test_r411_real_pass(self):
        self.assertEqual(self.fails({}), [])

    def test_r411_bad_forms_fail(self):
        V, T, K, S, A = (self.real[f] for f in ("video.yml", "tests.yml", "kvcheck.yml", "site.yml", "archive.yml"))
        REPO, READ, WRITE, ENV = cw.R411_REPO, cw.R411_READ, cw.R411_WRITE, cw.R411_ENV
        swap_repo = "${{ inputs.next72h_ref == 'main' && 'ahmadkdabbour88/next72h-r410-test' || 'ahmadkdabbour88/next72h' }}"
        rec = "          repository: ahmadkdabbour88/next72h\n          ref: main\n          token: ${{ secrets.NEXT72H_TOKEN }}"
        kvco = "          repository: ahmadkdabbour88/next72h\n          ref: ${{ inputs.next72h_ref }}"
        cases = {
            "make reads the test repository for main": {"video.yml": V.replace(REPO, swap_repo, 1)},
            "push writes the test repository for main": {"video.yml": V.replace(REPO, "@@", 1).replace(REPO, swap_repo, 1).replace("@@", REPO, 1)},
            "make: production read token in test mode": {"video.yml": V.replace("|| secrets.N72T_READ_TOKEN }}", "|| secrets.NEXT72H_READ_TOKEN }}", 1)},
            "make: test read token for main": {"video.yml": V.replace(READ, "${{ inputs.next72h_ref == 'main' && secrets.N72T_READ_TOKEN || secrets.NEXT72H_READ_TOKEN }}", 1)},
            "push: production write token in test mode": {"video.yml": V.replace(WRITE, "${{ inputs.next72h_ref == 'main' && secrets.NEXT72H_TOKEN || secrets.NEXT72H_TOKEN }}", 1)},
            "push: test write token for main": {"video.yml": V.replace(WRITE, "${{ inputs.next72h_ref == 'main' && secrets.N72T_WRITE_TOKEN || secrets.NEXT72H_TOKEN }}", 1)},
            "push: checkout with the test read token": {"video.yml": V.replace(cw.R411_PUSH_CO, READ, 1)},
            "record_uploads to the test repository": {"video.yml": V.replace(rec, rec.replace("ahmadkdabbour88/next72h", REPO), 1)},
            "upload holds the test write token": {"video.yml": V.replace("          OUT_DIGEST: ${{ needs.push.outputs.outdigest }}", "          X_TOK: ${{ secrets.N72T_WRITE_TOKEN }}\n          OUT_DIGEST: ${{ needs.push.outputs.outdigest }}", 1)},
            "make holds the test write token": {"video.yml": V.replace("          PEXELS_API_KEY:", "          X_TOK: ${{ secrets.N72T_WRITE_TOKEN }}\n          PEXELS_API_KEY:", 1)},
            "make holds the production write token": {"video.yml": V.replace("          PEXELS_API_KEY:", "          X_TOK: ${{ secrets.NEXT72H_TOKEN }}\n          PEXELS_API_KEY:", 1)},
            "make always in video-test-read": {"video.yml": V.replace("    environment: " + ENV, "    environment: video-test-read", 1)},
            "make in video-test-read for main": {"video.yml": V.replace(ENV, "${{ inputs.next72h_ref == 'main' && 'video-test-read' || 'read-main' }}", 1)},
            "push always in video-test": {"video.yml": V.replace(cw.VIDEO_ENV_EXPR % "github-publish", "video-test", 1)},
            "make reads a third repository": {"video.yml": V.replace(REPO, REPO.replace("next72h-r410-test", "other"), 1)},
            "make always reads the test repository": {"video.yml": V.replace(REPO, "ahmadkdabbour88/next72h-r410-test", 1)},
            "prep reads the test repository": {"video.yml": V.replace("          persist-credentials: false\n      - name: Public key", "          repository: " + REPO + "\n          persist-credentials: false\n      - name: Public key", 1)},
            "tests: test token for main": {"tests.yml": T.replace(READ, "${{ inputs.next72h_ref == 'main' && secrets.N72T_READ_TOKEN || secrets.NEXT72H_READ_TOKEN }}", 1)},
            "tests: the test write token": {"tests.yml": T.replace(READ, cw.R411_PUSH_CO, 1)},
            "tests: without the test-read environment": {"tests.yml": T.replace("    environment: " + ENV + "\n", "", 1)},
            "tests: production repository with the test token": {"tests.yml": T.replace(REPO, "ahmadkdabbour88/next72h", 1)},
            "kvcheck reads the test repository": {"kvcheck.yml": K.replace(kvco, kvco.replace("ahmadkdabbour88/next72h", REPO), 1)},
            "kvcheck without the hold step": {"kvcheck.yml": K.replace("      - name: Production branch only (decision K1)", "      - name: x", 1).replace(cw.KV_HOLD_RUN, "echo ok", 1)},
            "kvcheck with the test read token": {"kvcheck.yml": K.replace("token: ${{ secrets.NEXT72H_READ_TOKEN }}", "token: ${{ secrets.N72T_READ_TOKEN }}", 1)},
            "kvcheck with a write token": {"kvcheck.yml": K.replace("          KV_TEST_TOKEN:", "          X_TOK: ${{ secrets.N72T_WRITE_TOKEN }}\n          KV_TEST_TOKEN:", 1)},
            "site builds from the test repository": {"site.yml": S.replace("repository: ahmadkdabbour88/next72h", "repository: ahmadkdabbour88/next72h-r410-test", 1)},
            "push sets the local-test switch": {"video.yml": V.replace("          VIDEO_PART: push\n", "          VIDEO_PART: push\n          N72_LOCAL_GIT_TEST: \"1\"\n", 1)},
            "make allows the file protocol": {"video.yml": V.replace("          VIDEO_PART: make\n", "          VIDEO_PART: make\n          GH_GIT_FILE_PROTOCOL: always\n", 1)},
            "W4: make gets Gemini in test mode": {"video.yml": V.replace("GEMINI_API_KEY: ${{ inputs.next72h_ref == 'main' && secrets.GEMINI_API_KEY || '' }}", "GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}", 1)},
            "W4: make gets the Workers AI token in test mode": {"video.yml": V.replace("CF_AI_TOKEN: ${{ inputs.next72h_ref == 'main' && secrets.CF_AI_TOKEN || '' }}", "CF_AI_TOKEN: ${{ inputs.next72h_ref != 'main' && secrets.CF_AI_TOKEN || '' }}", 1)},
            "W4: make gets another service key": {"video.yml": V.replace("          PEXELS_API_KEY:", "          TAVILY_API_KEY: ${{ secrets.TAVILY_API_KEY }}\n          PEXELS_API_KEY:", 1)},
            "W4: tests gets a service key": {"tests.yml": T.replace("          NEXT72H_DIR:", "          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}\n          NEXT72H_DIR:", 1)},
            "archive names the test repository": {"archive.yml": A.replace("https://github.com/ahmadkdabbour88/next72h.git", "https://github.com/ahmadkdabbour88/next72h-r410-test.git", 1)},
        }
        for name, changed in cases.items():
            with self.subTest(case=name):
                for f, t in changed.items():
                    self.assertNotEqual(t, self.real[f], name + " (mutation applied)")
                self.assertTrue(self.fails(changed), name)


class R414(unittest.TestCase):
    """R4-14 (Reader v10.3, design B): job reader_purge, on a copy of ALL the real workflow files."""
    WF = os.path.join(HERE, "..", "..", ".github", "workflows")
    INVF = os.path.join(HERE, "..", "..", "ci", "secrets-inventory.tsv")
    IDS = ("R4-14", "R4-7", "R4-6", "S1b", "V-20", "V-21", "V-1", "V-19")

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.real = {f: open(os.path.join(self.WF, f), encoding="utf-8").read() for f in os.listdir(self.WF) if f.endswith(".yml")}

    def tearDown(self):
        shutil.rmtree(self.d)

    def fails(self, changed):
        for f, t in self.real.items():
            open(os.path.join(self.d, f), "w", encoding="utf-8").write(changed.get(f, t))
        _, fl = cw.check_all(self.d, self.INVF)
        return [x for x in fl if x.split(" ")[0] in self.IDS]

    def test_r414_real_pass(self):
        self.assertEqual(self.fails({}), [])

    def test_r414_bad_forms_fail(self):
        S = self.real["site.yml"]
        cond = "if: ${{ !cancelled() && needs.publish.result == 'success' && needs.publish.outputs.readercommit != '' }}"
        kv = "          CF_KV_TOKEN: ${{ secrets.CF_KV_PURGE_TOKEN }}   # R4-16: a name that exists only in environment reader-purge\n          CF_KV_NAMESPACE_ID:"
        self.assertEqual(S.count(cond), 1)
        self.assertEqual(S.count(kv), 1)
        cases = {
            "runs even when publish failed": S.replace(cond, "if: ${{ !cancelled() && needs.publish.outputs.readercommit != '' }}", 1),
            "runs without a verified commit": S.replace(cond, "if: ${{ !cancelled() && needs.publish.result == 'success' }}", 1),
            "runs after a cancel too": S.replace(cond, "if: ${{ always() && needs.publish.result == 'success' && needs.publish.outputs.readercommit != '' }}", 1),
            "holds the Pages token": S.replace(kv, "          CF_KV_TOKEN: ${{ secrets.CF_KV_PURGE_TOKEN }}\n          CLOUDFLARE_API_TOKEN: ${{ secrets.CF_PAGES_TOKEN }}\n          CF_KV_NAMESPACE_ID:", 1),
            "holds the write token": S.replace(kv, "          CF_KV_TOKEN: ${{ secrets.CF_KV_PURGE_TOKEN }}\n          PUSH_TOKEN: ${{ secrets.NEXT72H_TOKEN }}\n          CF_KV_NAMESPACE_ID:", 1),
            "holds an AI key": S.replace(kv, "          CF_KV_TOKEN: ${{ secrets.CF_KV_PURGE_TOKEN }}\n          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}\n          CF_KV_NAMESPACE_ID:", 1),
            "no environment": S.replace("    environment: reader-purge                          # CF_KV_PURGE_TOKEN (KV write, account-wide, can delete); main only\n", "", 1),
            "takes the commit from build": S.replace("          READER_COMMIT: ${{ needs.publish.outputs.readercommit }}", "          READER_COMMIT: ${{ needs.build.outputs.orig }}", 1),
            "checks out the saved commit (not main)": S.replace("          ref: main                                    # main now: it must still hold the verified commit", "          ref: ${{ needs.publish.outputs.readercommit }}", 1),
            "keeps the credential": S.replace("          fetch-depth: 50                              # the verified commit is a few commits back; not found = nothing cleared\n          persist-credentials: false", "          fetch-depth: 50\n          persist-credentials: true", 1),
            "installs something": S.replace('          PATH="$RUNNER_TEMP/py:$PATH" bash ci/update.sh', '          pip install requests\n          PATH="$RUNNER_TEMP/py:$PATH" bash ci/update.sh', 1),
            "gets contents permission": S.replace("    environment: reader-purge                          # CF_KV_PURGE_TOKEN (KV write, account-wide, can delete); main only\n    permissions: {}", "    environment: reader-purge                          # CF_KV_PURGE_TOKEN (KV write, account-wide, can delete); main only\n    permissions:\n      contents: write", 1),
            "account id under a name update.sh overwrites": S.replace(
                "          CLOUDFLARE_ACCOUNT_ID: ${{ secrets.CLOUDFLARE_ACCOUNT_ID }}   # ci/update.sh sets CF_ACCOUNT_ID from this name",
                "          CF_ACCOUNT_ID: ${{ secrets.CLOUDFLARE_ACCOUNT_ID }}", 1),
            "KV namespace missing": S.replace("          CF_KV_NAMESPACE_ID: ${{ secrets.CF_KV_NAMESPACE_ID }}\n          CLOUDFLARE_ACCOUNT_ID", "          CLOUDFLARE_ACCOUNT_ID", 1),
            "publish loses the output": S.replace("      readercommit: ${{ steps.run.outputs.readercommit }}   # Reader v10.3: the verified saved commit (job reader_purge)\n", "", 1),
        }
        for name, site in cases.items():
            with self.subTest(case=name):
                self.assertNotEqual(site, S, name + " (mutation applied)")
                self.assertTrue(self.fails({"site.yml": site}), name)


class R416(unittest.TestCase):
    """R4-16: KV keys per job, on a copy of ALL the real workflow files."""
    WF, INVF = R414.WF, R414.INVF
    setUp, tearDown, fails = R414.setUp, R414.tearDown, R414.fails
    IDS = ("R4-16", "R4-14")

    def test_r416_real_pass(self):
        self.assertEqual(self.fails({}), [])

    def test_r416_bad_forms_fail(self):
        S, L = self.real["site.yml"], self.real["lockgen.yml"]
        rd = "          CF_KV_READ_TOKEN: ${{ secrets.CF_KV_READ_TOKEN }}   # R4-16: KV read-only; no KV key that can write or delete\n"
        up = "          IMG_UPLOAD_KEY: ${{ secrets.IMG_UPLOAD_KEY }}       # R4-16: AI pictures go through the worker (/api/img/)\n"
        pk = "          CF_KV_TOKEN: ${{ secrets.CF_KV_PURGE_TOKEN }}   # R4-16: a name that exists only in environment reader-purge\n"
        post = "          token: ${{ secrets.NEXT72H_READ_TOKEN }}\n"
        for t in (rd, up, pk):
            self.assertEqual(S.count(t), 1, t)
        cases = {
            "build back on the old write key": ({"site.yml": S.replace(rd, "          CF_KV_TOKEN: ${{ secrets.CF_KV_TOKEN }}\n", 1)}),
            "build given the purge key as its read key": ({"site.yml": S.replace(rd, "          CF_KV_READ_TOKEN: ${{ secrets.CF_KV_PURGE_TOKEN }}\n", 1)}),
            "build also given the purge key": ({"site.yml": S.replace(rd, rd + "          CF_KV_TOKEN: ${{ secrets.CF_KV_PURGE_TOKEN }}\n", 1)}),
            "build without the read key": ({"site.yml": S.replace(rd, "", 1)}),
            "build without the upload key": ({"site.yml": S.replace(up, "", 1)}),
            "build in an environment": ({"site.yml": S.replace("  build:\n    runs-on: ubuntu-latest\n", "  build:\n    environment: github-publish\n    runs-on: ubuntu-latest\n", 1)}),
            "purge on the old repository-level key": ({"site.yml": S.replace(pk, "          CF_KV_TOKEN: ${{ secrets.CF_KV_TOKEN }}\n", 1)}),
            "purge given the upload key": ({"site.yml": S.replace(pk, pk + "          IMG_UPLOAD_KEY: ${{ secrets.IMG_UPLOAD_KEY }}\n", 1)}),
            "deploy given the read key": ({"site.yml": S.replace("          CLOUDFLARE_API_TOKEN: ${{ secrets.CF_PAGES_TOKEN }}", "          CF_KV_READ_TOKEN: ${{ secrets.CF_KV_READ_TOKEN }}\n          CLOUDFLARE_API_TOKEN: ${{ secrets.CF_PAGES_TOKEN }}", 1)}),
            "video given the purge key": ({"video.yml": self.real["video.yml"].replace("          CF_AI_TOKEN:", "          CF_KV_TOKEN: ${{ secrets.CF_KV_PURGE_TOKEN }}\n          CF_AI_TOKEN:", 1)}),
            "kvcheck given the old key": ({"kvcheck.yml": self.real["kvcheck.yml"].replace("          CF_ACCOUNT_ID:", "          OLD: ${{ secrets.CF_KV_TOKEN }}\n          CF_ACCOUNT_ID:", 1)}),
            "pillow lock job holds a secret": ({"lockgen.yml": L.replace('          printf \'pillow==%s\\n\'', '          echo "${{ secrets.GEMINI_API_KEY }}" > /dev/null\n          printf \'pillow==%s\\n\'', 1)}),
            "pillow lock job installs without hashes": ({"lockgen.yml": L.replace("--require-hashes --no-deps --only-binary :all: -r out/build-tools.lock", "--no-deps -r out/build-tools.lock", 1)}),
            "pillow version differs from update.sh": ({"lockgen.yml": L.replace("  PILLOW_VERSION: 13.0.0", "  PILLOW_VERSION: 12.0.0", 1)}),
            "pillow lock job gone": ({"lockgen.yml": L[:L.index("  pillow:\n")]}),
        }
        for name, ch in cases.items():
            with self.subTest(case=name):
                f, t = next(iter(ch.items()))
                self.assertNotEqual(t, self.real[f], name + " (mutation applied)")
                self.assertTrue(self.fails(ch), name)


class P2(unittest.TestCase):
    def test_p2_wrong_pin_fails(self):
        d = tempfile.mkdtemp()
        try:
            inv = os.path.join(d, "inv.tsv")
            open(inv, "w").write(INV)
            open(os.path.join(d, "backup.yml"), "w").write(
                "name: backup\non:\n  workflow_dispatch:\npermissions:\n  contents: read\njobs:\n  backup:\n"
                "    runs-on: ubuntu-latest\n    environment: backup\n    steps:\n      - run: |\n"
                "          printf x %s ci/backup.sh %s ci/secretscan.py | sha256sum --check\n" % ("0" * 64, "1" * 64))
            _, fails = cw.check_all(d, inv)
            self.assertTrue(any(f.startswith("P-2") for f in fails))
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-v" in sys.argv else 1, argv=[sys.argv[0]])
