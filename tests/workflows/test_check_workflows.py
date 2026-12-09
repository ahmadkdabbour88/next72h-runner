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
        _, fails = self.run_on(site)
        return sorted({f.split(" ")[0] for f in fails})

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


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-v" in sys.argv else 1, argv=[sys.argv[0]])
