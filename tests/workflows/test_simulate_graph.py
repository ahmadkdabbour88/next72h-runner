"""R4-7 (item 7): the job-graph model must hold on the real files and must FAIL on broken conditions.
    python3 -I tests/workflows/test_simulate_graph.py"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_workflows as CW  # noqa: E402
import simulate_graph as G  # noqa: E402

TOP = os.path.abspath(os.path.join(HERE, "..", ".."))
SITE = open(os.path.join(TOP, ".github/workflows/site.yml")).read()
VIDEO = open(os.path.join(TOP, ".github/workflows/video.yml")).read()


def site(text):
    return G.check_site(CW.load_workflow(text), [])


def video(text):
    return G.check_video(CW.load_workflow(text), [])


class Real(unittest.TestCase):
    def test_real_files_hold(self):
        self.assertEqual(site(SITE), 2304)   # R4-14: verified commit yes/no x reader_purge result, cancel at reader_purge
        self.assertEqual(video(VIDEO), 1765)   # R4-10: test mode and re-runs of failed jobs added


class Broken(unittest.TestCase):
    def bad(self, fn, text, old, new):
        self.assertIn(old, text)
        with self.assertRaises((AssertionError, ValueError)):   # ValueError: refers to a job it does not need
            fn(text.replace(old, new, 1))

    def test_record_without_not_cancelled_skips_after_a_failed_deploy(self):
        self.bad(site, SITE, "if: ${{ !cancelled() && needs.publish.outputs.log == 'yes' }}",
                 "if: ${{ needs.publish.outputs.log == 'yes' }}")

    def test_deploy_with_always_runs_after_a_failed_publish(self):
        self.bad(site, SITE, "if: ${{ needs.publish.outputs.deploy == 'yes' }}",
                 "if: ${{ always() && needs.publish.outputs.deploy == 'yes' }}")

    def test_post_with_always_runs_after_cancel(self):
        self.bad(site, SITE, "if: ${{ !cancelled() && (needs.publish.result == 'success' || needs.publish.result == 'failure') }}",
                 "if: ${{ always() && (needs.publish.result == 'success' || needs.publish.result == 'failure') }}")

    def test_upload_without_make_success(self):
        self.bad(video, VIDEO, "if: ${{ inputs.upload == '1' && inputs.next72h_ref",
                 "if: ${{ !cancelled() && inputs.upload == '1' && inputs.next72h_ref")

    def test_record_uploads_only_on_upload_success(self):
        self.bad(video, VIDEO, "if: ${{ !cancelled() && inputs.next72h_ref == 'main' && needs.upload.result != 'skipped'",
                 "if: ${{ success() && inputs.next72h_ref == 'main' && needs.upload.result != 'skipped'")

    def test_r49_make_without_prep_runs_after_a_failed_prep(self):
        self.bad(video, VIDEO, "  make:\n    needs: prep\n", "  make:\n")

    def test_r410_push_downloads_by_its_own_attempt_fails_on_rerun(self):
        self.bad(video, VIDEO, "          name: video-${{ github.run_id }}-${{ needs.make.outputs.attempt }}   # R4-10: made in make's attempt\n          path: ${{ runner.temp }}/in\n      - name: Run (push)",
                 "          name: video-${{ github.run_id }}-${{ github.run_attempt }}\n          path: ${{ runner.temp }}/in\n      - name: Run (push)")

    def test_r410_upload_by_its_own_attempt_fails_on_rerun(self):
        self.bad(video, VIDEO, "          name: video-${{ github.run_id }}-${{ needs.make.outputs.attempt }}   # R4-10: made in make's attempt\n          path: ${{ runner.temp }}/in\n      - name: Upload",
                 "          name: video-${{ github.run_id }}-${{ github.run_attempt }}\n          path: ${{ runner.temp }}/in\n      - name: Upload")

    def test_r410_upload_without_push(self):
        self.bad(video, VIDEO, "    needs: [prep, make, push]\n", "    needs: [prep, make]\n")

    def test_r410_upload_in_test_mode(self):
        self.bad(video, VIDEO, " && inputs.next72h_ref == 'main' && needs.make.outputs.artifact", " && needs.make.outputs.artifact")

    # (record_uploads' own "main only" condition is defence in depth: in test mode upload never runs, so record never
    #  runs either; that mutant is equivalent for this model and is checked by the workflow checker instead: R4-10)


class Evaluator(unittest.TestCase):
    def test_subset(self):
        ctx = {"fn": {"success": True, "failure": False, "cancelled": False, "always": True},
               "lookup": lambda n: {"needs.a.outputs.x": "YES", "inputs.u": ""}[n]}
        self.assertTrue(G.evaluate("needs.a.outputs.x == 'yes'", ctx))           # case-insensitive
        self.assertTrue(G.evaluate("!cancelled() && (inputs.u == '' || failure())", ctx))
        self.assertFalse(G.evaluate("inputs.u != ''", ctx))
        with self.assertRaises(ValueError):
            G.evaluate("contains(inputs.u, 'x')", ctx)                          # outside the subset: refused


if __name__ == "__main__":
    unittest.main(verbosity=1)
