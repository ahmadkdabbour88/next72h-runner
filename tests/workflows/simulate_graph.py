#!/usr/bin/env python3
"""R4-7 (item 7): a local model of how GitHub Actions schedules the jobs of site.yml and video.yml.

    python3 -I tests/workflows/simulate_graph.py [--table FILE]      (from the repository root)

It reads the REAL workflow files (with the strict loader of check_workflows.py), evaluates each job's `if:` with a
small evaluator of the expression subset these files use, and walks every combination of job outcomes, including a
cancellation at each point. It asserts the properties the design relies on and can write the full table (markdown).

What this proves, and what it cannot: it proves what the `if:`/`needs:` text means UNDER the documented rules listed
in RULES below. It cannot prove that GitHub applies those rules exactly so (outputs of a failed job, environment
approval, cancellation timing): those need a real run (listed in the R4-7 report as external checks).
"""
import itertools
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_workflows as CW  # noqa: E402

RULES = """
R1 a job starts only when every job in its needs has a result (success, failure, cancelled or skipped)
R2 an `if:` without a status function (success(), failure(), cancelled(), always()) means success() && (...)
R3 success() is true when no job in needs failed, was cancelled or was skipped (this model: the DIRECT needs;
   site.yml and video.yml list every ancestor a job depends on in its own needs, so the transitive case never decides)
R4 cancelled() is true once the run was cancelled; then success() and !cancelled() are false, so only a job whose
   condition holds anyway (always(), cancelled()) still starts
R5 a skipped job has result "skipped" and empty outputs; a failed job keeps the outputs its steps had written
R6 a string comparison is case-insensitive; a missing value is the empty string
R7 the run fails if any job failed; a job that runs while the run is being cancelled ends "cancelled"
"""


# ---- the expression subset ---------------------------------------------------------------------------------------
TOK = re.compile(r"\s*(?:(\(|\)|!=|==|&&|\|\||!)|'((?:[^']|'')*)'|([A-Za-z_][A-Za-z0-9_\-]*(?:\.[A-Za-z_][A-Za-z0-9_\-]*)*)(\(\))?)")
STATUS_FNS = {"success", "failure", "cancelled", "always"}


def tokens(expr):
    out, i = [], 0
    expr = expr.strip()
    while i < len(expr):
        m = TOK.match(expr, i)
        if not m or m.end() == i:
            raise ValueError("unsupported expression near %r" % expr[i:i + 20])
        op, s, ident, call = m.groups()
        out.append(("op", op) if op else ("str", s.replace("''", "'")) if s is not None else
                   ("call", ident) if call else ("id", ident))
        i = m.end()
    return out


def evaluate(expr, ctx):
    toks, pos = tokens(expr), [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else (None, None)

    def take():
        t = peek()
        pos[0] += 1
        return t

    def primary():
        k, v = take()
        if (k, v) == ("op", "("):
            r = orr()
            if take() != ("op", ")"):
                raise ValueError("missing )")
            return r
        if (k, v) == ("op", "!"):
            return not truthy(primary())
        if k == "str":
            return v
        if k == "call":
            if v not in STATUS_FNS:
                raise ValueError("unsupported function %s" % v)
            return ctx["fn"][v]
        if k == "id":
            return ctx["lookup"](v)
        raise ValueError("unexpected %r" % (v,))

    def cmp():
        a = primary()
        while peek() in (("op", "=="), ("op", "!=")):
            op = take()[1]
            b = primary()
            eq = str(a).lower() == str(b).lower()
            a = eq if op == "==" else not eq
        return a

    def andd():
        a = cmp()
        while peek() == ("op", "&&"):
            take()
            b = cmp()
            a = truthy(a) and truthy(b)
        return a

    def orr():
        a = andd()
        while peek() == ("op", "||"):
            take()
            b = andd()
            a = truthy(a) or truthy(b)
        return a

    r = orr()
    if pos[0] != len(toks):
        raise ValueError("trailing tokens in %r" % expr)
    return truthy(r)


def truthy(v):
    return bool(v) if not isinstance(v, str) else v != ""


def strip_expr(v):
    v = (v or "").strip()
    m = re.fullmatch(r"\$\{\{(.*)\}\}", v, re.S)
    return m.group(1).strip() if m else v


# ---- the scheduler ------------------------------------------------------------------------------------------------
def load(path):
    return CW.load_workflow(open(path).read())


def needs_of(job):
    n = job.get("needs", [])
    return [n] if isinstance(n, str) else list(n)


def simulate(doc, behave, cancel_at=None, inputs=None):
    """behave: job -> (result if it runs: success|failure, outputs dict). cancel_at: a job name; the run is cancelled
    WHILE that job runs (it ends cancelled, its outputs are what it wrote so far = none in this model)."""
    jobs, res, outs, cancelled = doc["jobs"], {}, {}, False
    order, left = [], dict(jobs)
    while left:
        ready = [j for j in left if all(n in res for n in needs_of(left[j]))]
        if not ready:
            raise ValueError("cycle in needs")
        for j in sorted(ready):
            job = left.pop(j)
            nd = needs_of(job)
            fn = {"success": all(res[n] == "success" for n in nd) and not cancelled,
                  "failure": any(res[n] == "failure" for n in nd),
                  "cancelled": cancelled, "always": True}

            def lookup(name, nd=nd):
                p = name.split(".")
                if p[0] == "needs" and len(p) >= 3 and p[1] in nd:
                    if p[2] == "result":
                        return res[p[1]]
                    if p[2] == "outputs" and len(p) == 4:
                        return outs[p[1]].get(p[3], "")
                if p[0] == "inputs" and len(p) == 2:
                    return (inputs or {}).get(p[1], "")
                if name in ("github.event_name",):
                    return "workflow_dispatch"
                raise ValueError("unsupported name %s" % name)
            expr = strip_expr(job.get("if", "")) or "success()"
            if not any(re.search(r"\b%s\(\)" % f, expr) for f in STATUS_FNS):
                expr = "success() && (%s)" % expr                                     # R2
            run = evaluate(expr, {"fn": fn, "lookup": lookup})
            if not run:
                res[j], outs[j] = "skipped", {}
            elif cancel_at == j:
                res[j], outs[j], cancelled = "cancelled", {}, True
            else:
                r, o = behave(j, res, outs)
                res[j], outs[j] = r, o
            order.append(j)
    concl = "cancelled" if cancelled else "failure" if "failure" in res.values() else "success"
    return res, outs, concl


# ---- site.yml -----------------------------------------------------------------------------------------------------
def site_scenarios():
    # Reader v10.3 (R4-14): publish may report a verified saved commit (readercommit) or not; job reader_purge may fail
    for build, publish, deploy, record, post, saved, purge in itertools.product(
            ("success", "failure"), ("success-deploy", "success-nodeploy", "failure-log", "failure-nolog"),
            ("success", "failure", "failure-nolog"), ("success", "failure"), ("success", "failure"), ("yes", "no"),
            ("success", "failure")):
        yield {"build": build, "publish": publish, "deploy": deploy, "record": record, "post": post,
               "saved": saved, "reader_purge": purge}


def site_behave(sc):
    def b(j, res, outs):
        if j == "build":
            return sc["build"], {"artifact": "yes", "orig": "o" * 40, "otree": "t" * 40, "sigpub": "P"}
        if j == "publish":
            r, kind = sc["publish"].split("-", 1)
            o = {"log": "yes" if kind != "nolog" else "", "logpub": "L1"}
            if kind == "deploy":
                o.update(deploy="yes", saved="s" * 40, tree="t" * 40)
            elif r == "success":
                o.update(deploy="no")
            if sc["saved"] == "yes" and kind != "nolog":   # the save was verified (also when the job failed later)
                o.update(readercommit="s" * 40)
            return r, o
        if j == "deploy":
            r = sc["deploy"].split("-")[0]
            o = {} if sc["deploy"] == "failure-nolog" else {"result": "ok" if r == "success" else "failed",
                                                             "published": "yes" if r == "success" else "no",
                                                             "logpub": "L2", "log": "yes"}
            return r, o
        return sc[j], {}
    return b


def check_site(doc, rows):
    n = 0
    for sc in site_scenarios():
        for cancel in (None, "build", "publish", "deploy", "record", "reader_purge"):
            res, outs, concl = simulate(doc, site_behave(sc), cancel)
            rows.append(("site", sc, cancel, res, concl))
            n += 1
            ran = {j for j, r in res.items() if r != "skipped"}
            # S1: deploy runs only after build AND publish succeeded and publish asked for it
            if "deploy" in ran:
                assert res["build"] == "success" and res["publish"] == "success" and sc["publish"] == "success-deploy", (sc, cancel)
            if cancel is None and sc["build"] == "success" and sc["publish"] == "success-deploy":
                assert "deploy" in ran, sc
            # S2: record runs whenever publish handed a log over and the run was not cancelled, deploy failed or not
            if cancel is None and outs["publish"].get("log") == "yes":
                assert "record" in ran, sc
            if "record" in ran:
                assert outs["publish"].get("log") == "yes"
            # S3: no job that failed is hidden: the run fails if build, publish, deploy or record failed
            failed = [j for j in ("build", "publish", "deploy", "record", "post") if res[j] == "failure"]
            if cancel is None and failed:
                assert concl == "failure", (sc, res)
            if cancel is None and res["deploy"] == "failure":
                assert concl == "failure" and res["record"] in ("success", "failure"), (sc, res)
            # S4: after a cancellation no new job starts
            if cancel is not None:
                seen = False
                for j in ("build", "publish", "deploy", "record", "post"):
                    if seen:
                        assert res[j] == "skipped", (sc, cancel, res)
                    if j == cancel and res[j] == "cancelled":
                        seen = True
                if seen:
                    assert concl == "cancelled", (sc, cancel, res)
            # S5: post (health check) runs iff publish ran and the run was not cancelled
            if cancel is None:
                assert ("post" in ran) == (res["publish"] in ("success", "failure")), (sc, res)
            # S6: record is told the deploy job's real result: a failed or log-less deploy is never "ok"
            if "record" in ran and "deploy" in ran:
                assert not (res["deploy"] != "success" and outs["deploy"].get("result") == "ok")
            # S7 (R4-14): reader_purge runs ONLY after publish succeeded and reported a verified saved commit
            if "reader_purge" in ran:
                assert res["publish"] == "success" and outs["publish"].get("readercommit"), (sc, cancel, res)
            # S8: and then it does run (unless the run was cancelled before it)
            if cancel is None and res["publish"] == "success" and outs["publish"].get("readercommit"):
                assert "reader_purge" in ran, (sc, res)
            # S9: a failed clearing is not hidden: the run fails
            if cancel is None and res.get("reader_purge") == "failure":
                assert concl == "failure", (sc, res)
            # S10: a cancelled run starts no clearing after the cancel
            if cancel in ("build", "publish") and res.get(cancel) == "cancelled":
                assert res["reader_purge"] == "skipped", (sc, cancel, res)
    return n


# ---- video.yml ----------------------------------------------------------------------------------------------------
def video_behave(sc, attempt=1, store=None):
    """store: the run's artifacts (GitHub keeps them across attempts): make adds video-R-<its attempt>."""
    def b(j, res, outs):
        if j == "prep":
            return sc["prep"], ({"tpub": "T", "tattempt": str(attempt)} if sc["prep"] == "success" else {})
        if j == "make":
            if store is not None:
                store.add("video-R-%d" % attempt)
            return sc["make"], {"artifact": "yes", "orig": "o" * 40, "otree": "t" * 40, "sigpub": "P", "ephpub": "E",
                                "attempt": str(attempt)}
        if j == "push":
            return sc["push"], ({"pushed": "yes", "outdigest": "D"} if sc["push"] == "success" else {})
        if j == "upload":
            r, n = sc["upload"]
            return r, {"uploaded": "[]" if n == 0 else '[{"id":"1"}]' * 1}
        return sc[j], {}
    return b


def download_name(doc, job, attempt, outs):
    """The artifact name a consumer job asks for, its expressions resolved (R4-10)."""
    for st in doc["jobs"][job].get("steps") or []:
        if str(st.get("uses", "")).startswith("actions/download-artifact@"):
            n = str((st.get("with") or {}).get("name", ""))
            n = n.replace("${{ github.run_id }}", "R").replace("${{ github.run_attempt }}", str(attempt))
            return n.replace("${{ needs.make.outputs.attempt }}", (outs.get("make") or {}).get("attempt", "?"))
    return None


def rerun_failed(doc, res1, outs1, behave2, inputs):
    """GitHub's "Re-run failed jobs": the failed jobs and every job that depends on them run again (attempt 2); the
    others keep their result AND their outputs from attempt 1."""
    jobs = doc["jobs"]
    again = {j for j, r in res1.items() if r in ("failure", "cancelled")}
    grew = True
    while grew:
        grew = False
        for j in jobs:
            if j not in again and any(n in again for n in needs_of(jobs[j])):
                again.add(j)
                grew = True
    keep = {j: (res1[j], outs1[j]) for j in jobs if j not in again}

    def b(j, res, outs):
        return behave2(j, res, outs)
    res, outs = {j: keep[j][0] for j in keep}, {j: keep[j][1] for j in keep}
    left = {j: jobs[j] for j in again}
    while left:
        ready = [j for j in left if all(n in res for n in needs_of(left[j]))]
        for j in sorted(ready):
            job = left.pop(j)
            r2, o2, _ = _run_one(job, j, res, outs, b, inputs)
            res[j], outs[j] = r2, o2
    return res, outs, again


def _run_one(job, j, res, outs, behave, inputs):
    nd = needs_of(job)
    fn = {"success": all(res[n] == "success" for n in nd), "failure": any(res[n] == "failure" for n in nd),
          "cancelled": False, "always": True}

    def lookup(name):
        p = name.split(".")
        if p[0] == "needs" and len(p) >= 3 and p[1] in nd:
            if p[2] == "result":
                return res[p[1]]
            if p[2] == "outputs" and len(p) == 4:
                return outs[p[1]].get(p[3], "")
        if p[0] == "inputs" and len(p) == 2:
            return (inputs or {}).get(p[1], "")
        raise ValueError("unsupported name %s" % name)
    expr = strip_expr(job.get("if", "")) or "success()"
    if not any(re.search(r"\b%s\(\)" % f, expr) for f in STATUS_FNS):
        expr = "success() && (%s)" % expr
    if not evaluate(expr, {"fn": fn, "lookup": lookup}):
        return "skipped", {}, None
    r, o = behave(j, res, outs)
    return r, o, None


def check_video(doc, rows):
    n = 0
    for prep, make, push, upload, rec, flag, ref in itertools.product(
            ("success", "failure"), ("success", "failure"), ("success", "failure"),
            (("success", 2), ("failure", 1), ("failure", 0), ("success", 0)), ("success", "failure"), ("1", "0"),
            ("main", "r4-10-test")):
        sc = {"prep": prep, "make": make, "push": push, "upload": upload, "record_uploads": rec}
        inputs = {"upload": flag, "next72h_ref": ref}
        for cancel in (None, "prep", "make", "push", "upload", "record_uploads"):
            store = set()
            res, outs, concl = simulate(doc, video_behave(sc, 1, store), cancel, inputs=inputs)
            rows.append(("video", dict(sc, upload_input=flag, ref=ref), cancel, res, concl))
            n += 1
            ran = {j for j, r in res.items() if r != "skipped"}
            # V0 (R4-9): without this run's key from job prep, job make (and so everything after it) never runs
            if res["prep"] != "success":
                assert ran <= {"prep"}, (sc, res)
            # V1: nothing is uploaded unless upload=1 was asked and make succeeded
            if "upload" in ran:
                assert flag == "1" and res["make"] == "success", (sc, res)
                # V5 (R4-10): ... and push succeeded, saved the result and showed its digest; production only
                assert res["push"] == "success" and outs["push"].get("pushed") == "yes" and ref == "main", (sc, res)
            # V4 (R4-10): a test run uploads nothing and records nothing
            if ref != "main":
                assert not ({"upload", "record_uploads"} & ran), (sc, res)
            # V2: whatever upload sent (even before failing) is recorded, unless the run was cancelled
            if cancel is None and res["upload"] in ("success", "failure") and outs["upload"].get("uploaded") not in ("", "[]"):
                assert "record_uploads" in ran, (sc, res)
            if "record_uploads" in ran:
                assert outs["upload"].get("uploaded") not in ("", "[]", None)
            # V3: a failed upload or record is never hidden
            if cancel is None and "failure" in (res["prep"], res["upload"], res["record_uploads"], res["make"], res["push"]):
                assert concl == "failure"
            # V6 (R4-10): "Re-run failed jobs" (attempt 2, every job succeeding this time): each consumer that runs
            # finds the artifact of the attempt that produced it, and is told the attempts of make and prep that
            # actually ran
            if cancel is None and concl == "failure":
                ok = {"prep": "success", "make": "success", "push": "success", "upload": ("success", 1),
                      "record_uploads": "success"}
                res2, outs2, again = rerun_failed(doc, res, outs, video_behave(ok, 2, store), inputs)
                for c in ("push", "upload"):
                    if c in again and res2.get(c) not in (None, "skipped"):
                        name = download_name(doc, c, 2, outs2)
                        assert name in store, ("re-run: %s asks for %s, the run has %s" % (c, name, sorted(store)), sc)
                        made_in = 2 if "make" in again else 1
                        assert outs2["make"]["attempt"] == str(made_in), (sc, outs2["make"])
                        assert int(outs2["prep"]["tattempt"]) <= int(outs2["make"]["attempt"]) <= 2
                n += 1
    return n


def table(rows):
    out = ["| workflow | outcomes if run | cancelled while | " + "result per job | run |", "|---|---|---|---|---|"]
    for wf, sc, cancel, res, concl in rows:
        out.append("| %s | %s | %s | %s | %s |" % (wf, ", ".join("%s=%s" % kv for kv in sc.items()), cancel or "-",
                                                  ", ".join("%s:%s" % kv for kv in res.items()), concl))
    return "\n".join(out) + "\n"


def main(argv):
    top = os.path.abspath(os.path.join(HERE, "..", ".."))
    rows = []
    n = check_site(load(os.path.join(top, ".github/workflows/site.yml")), rows)
    n += check_video(load(os.path.join(top, ".github/workflows/video.yml")), rows)
    if len(argv) == 2 and argv[0] == "--table":
        open(argv[1], "w").write("Rules of the model:\n" + RULES + "\n" + table(rows))
    print("graph model: %d scenarios, every property holds" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
