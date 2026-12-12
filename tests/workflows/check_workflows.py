#!/usr/bin/env python3
"""Static checks of the workflow files (Batch S design: V-1, V-1b, V-1c, V-1e, V-4, V-12, V-14, V-15, V-18, P-3, H3,
and the strict YAML rules 18.7 / 19.5).

Run:  python3 -I tests/workflows/check_workflows.py [WORKFLOW_DIR] [INVENTORY]
Exit 0 only if every check passes. Each failure is printed with its check id. No secret value is ever read:
the checks look at workflow text only.

Dependency: PyYAML (only its parser/composer; every scalar is kept as text, nothing is converted).
Limits (design 2A.4, 17.H1): these checks see explicit references in the workflow files only. They do not see
what an action does inside, nor where a secret is actually defined on GitHub (that is G-10).
"""
import os
import hashlib
import re
VIDEO_ENV_EXPR = "${{ inputs.next72h_ref == 'main' && '%s' || 'video-test' }}"   # R4-10: production or test mode
# R4-11 (option B, temporary: removed with the test repository by a separate clean-up patch). Test mode (next72h_ref
# other than main) may only reach the temporary test repository, with test tokens; production only next72h, with its
# own. These are the ONLY forms in which the test repository, the test tokens and the test-read environment may appear.
PROD_REPO = "ahmadkdabbour88/next72h"
TEST_REPO = "ahmadkdabbour88/next72h-r410-test"
R411_REPO = "${{ inputs.next72h_ref == 'main' && '%s' || '%s' }}" % (PROD_REPO, TEST_REPO)
R411_READ = "${{ inputs.next72h_ref == 'main' && secrets.NEXT72H_READ_TOKEN || secrets.N72T_READ_TOKEN }}"
R411_PUSH_CO = "${{ inputs.next72h_ref == 'main' && secrets.NEXT72H_READ_TOKEN || secrets.N72T_WRITE_TOKEN }}"
R411_WRITE = "${{ inputs.next72h_ref == 'main' && secrets.NEXT72H_TOKEN || secrets.N72T_WRITE_TOKEN }}"
R411_ENV = "${{ inputs.next72h_ref == 'main' && 'read-main' || 'video-test-read' }}"
# (workflow, job, field) -> how many times each form may appear there; anywhere else: never
R411_PLACES = {
    R411_REPO: {("video.yml", "make", "repository"): 1, ("video.yml", "push", "repository"): 1, ("tests.yml", "tests", "repository"): 1},
    R411_READ: {("video.yml", "make", "token"): 1, ("video.yml", "make", "READ_TOKEN"): 1, ("tests.yml", "tests", "token"): 1},
    R411_PUSH_CO: {("video.yml", "push", "token"): 1},
    R411_WRITE: {("video.yml", "push", "PUSH_TOKEN"): 1},
    R411_ENV: {("video.yml", "make", "environment"): 1, ("tests.yml", "tests", "environment"): 1},
}
# R4-13 (decision W4): job make gets the production service keys for main ONLY; in test mode they are empty
W4_KEYS = {"GEMINI_API_KEY": "GEMINI_API_KEY", "CEREBRAS_API_KEY": "CEREBRAS_API_KEY", "GROQ_API_KEY": "GROQ_API_KEY",
           "PEXELS_API_KEY": "PEXELS_API_KEY", "CF_AI_TOKEN": "CF_AI_TOKEN", "CF_ACCOUNT_ID": "CLOUDFLARE_ACCOUNT_ID"}
W4_EXPR = "${{ inputs.next72h_ref == 'main' && secrets.%s || '' }}"
KV_HOLD_RUN = '[ "$NEXT72H_REF" = main ] || { echo "STOPPED: kv check reads next72h main only (decision K1)"; exit 1; }'


def walk_paths(node, path=()):
    """(path, text) of every string value (keys are not values; comments are not in the document)."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk_paths(v, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk_paths(v, path + (i,))
    elif isinstance(node, str):
        yield path, node


def norm_ws(x):
    return re.sub(r"\s+", " ", str(x or "")).strip()


S1B_UPLOAD = "cf430e030ddbb5b0abf93d22962f4752f3646cd9"     # actions/upload-artifact v7.0.2
S1B_DOWNLOAD = "9000827ccba6bdab643e8b6fd33ac0654aef8333"   # actions/download-artifact v8.0.2
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.abspath(os.path.join(HERE, "..", ".."))
SECRET_ENV = re.compile(r"(TOKEN|KEY|SECRET|PASSWORD|PASS|PUSH_URL|PING|WEBHOOK|AUTH)", re.I)
SHA_PIN = re.compile(r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-/]+)?@[0-9a-f]{40}$")
TOP_KEYS = {"name", "run-name", "on", "permissions", "env", "defaults", "concurrency", "jobs"}
PERM_SCOPES = {"actions", "attestations", "checks", "contents", "deployments", "discussions", "id-token", "issues",
               "models", "packages", "pages", "pull-requests", "repository-projects", "security-events", "statuses"}
BOOL_FIELDS = {"continue-on-error", "cancel-in-progress", "fail-fast"}
NUM_FIELDS = {"timeout-minutes", "max-parallel"}
EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.S)


class Unsupported(Exception):
    pass


# ---- strict loader: every scalar stays text; unsupported structures are refused ------------------------------------
def load_strict(text):
    try:
        docs = list(yaml.compose_all(text, Loader=yaml.BaseLoader))
    except yaml.YAMLError as e:
        raise Unsupported("YAML error: %s" % str(e).split("\n")[0])
    if len(docs) != 1 or docs[0] is None:
        raise Unsupported("exactly one YAML document is required")
    return _convert(docs[0])


def _convert(node):
    if getattr(node, "anchor", None):
        raise Unsupported("anchors are not supported")
    if isinstance(node, yaml.ScalarNode):
        return node.value                    # BaseLoader: plain text, never bool/int/date
    if isinstance(node, yaml.SequenceNode):
        return [_convert(n) for n in node.value]
    if isinstance(node, yaml.MappingNode):
        out = {}
        for k, v in node.value:
            if not isinstance(k, yaml.ScalarNode):
                raise Unsupported("complex keys are not supported")
            if k.value == "<<" and k.style is None:
                raise Unsupported("merge keys are not supported")
            key = _convert(k)
            if key in out:
                raise Unsupported("duplicate key: %s" % key)
            out[key] = _convert(v)
        return out
    raise Unsupported("unknown node")


def _check_aliases(text):
    """Anchors, aliases and explicit tags are refused at the event level (before any conversion)."""
    for ev in yaml.parse(text, Loader=yaml.BaseLoader):
        if isinstance(ev, yaml.AliasEvent):
            raise Unsupported("aliases are not supported")
        if getattr(ev, "anchor", None):
            raise Unsupported("anchors are not supported")
        if isinstance(ev, (yaml.ScalarEvent, yaml.MappingStartEvent, yaml.SequenceStartEvent)) and ev.tag is not None:
            raise Unsupported("explicit tags are not supported")


def load_workflow(text):
    """Parse one workflow file strictly. Raises Unsupported."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise Unsupported("not valid UTF-8")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        raise Unsupported("control characters")
    if text.count("${{") != len(EXPR.findall(text)):
        raise Unsupported("incomplete ${{ }} expression")
    try:
        _check_aliases(text)
    except yaml.YAMLError as e:
        raise Unsupported("YAML error: %s" % str(e).split("\n")[0])
    doc = load_strict(text)
    if not isinstance(doc, dict):
        raise Unsupported("top level is not a mapping")
    unknown = set(doc) - TOP_KEYS
    if unknown:
        raise Unsupported("unknown top-level keys: %s" % ", ".join(sorted(unknown)))
    _check_types(doc, ())
    return doc


def _check_types(node, path):
    if isinstance(node, dict):
        for k, v in node.items():
            p = path + (k,)
            if k in BOOL_FIELDS:
                if not isinstance(v, str) or not (v in ("true", "false") or _is_expr(v)):
                    raise Unsupported("%s: boolean must be true or false" % "/".join(p))
            elif k in NUM_FIELDS:
                if not isinstance(v, str) or not (re.fullmatch(r"[0-9]{1,6}", v) or _is_expr(v)):
                    raise Unsupported("%s: number expected" % "/".join(p))
            elif k == "permissions":
                _check_permissions(v, p)
            _check_types(v, p)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _check_types(v, path + (str(i),))


def _check_permissions(v, p):
    if isinstance(v, str):
        if v not in ("read-all", "write-all"):
            raise Unsupported("%s: unsupported value" % "/".join(p))
        return
    if not isinstance(v, dict):
        raise Unsupported("%s: unsupported value" % "/".join(p))
    for scope, level in v.items():
        if scope not in PERM_SCOPES or level not in ("read", "write", "none"):
            raise Unsupported("%s: unsupported scope or level" % "/".join(p))


def _is_expr(v):
    return v.strip().startswith("${{") and v.strip().endswith("}}")


# ---- helpers over the parsed workflow --------------------------------------------------------------------------------
def walk_strings(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk_strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk_strings(v)
    elif isinstance(node, str):
        yield node


def refs_in(text):
    out = set()
    for m in EXPR.finditer(text):
        e = m.group(1)
        out |= {("secrets", x) for x in re.findall(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)", e)}
        out |= {("vars", x) for x in re.findall(r"\bvars\.([A-Za-z_][A-Za-z0-9_]*)", e)}
        if re.search(r"\bgithub\.token\b|\bsecrets\.GITHUB_TOKEN\b", e):
            out.add(("github", "token"))
    return out


def steps_of(doc):
    for jid, job in (doc.get("jobs") or {}).items():
        for i, st in enumerate(job.get("steps") or []):
            yield jid, job, i, st


def load_inventory(path):
    inv = {}
    for ln in open(path, encoding="utf-8").read().split("\n"):
        if not ln or ln.startswith("#") or ln.startswith("name\t"):
            continue
        n, c, _ = ln.split("\t")
        inv[n] = c
    return inv


# ---- checks ---------------------------------------------------------------------------------------------------------
def check_all(wfdir, inventory):
    fails, passes = [], []
    def res(cid, ok, msg):
        (passes if ok else fails).append("%s %s" % (cid, msg))
    docs = {}
    for f in sorted(os.listdir(wfdir)):
        if not f.endswith((".yml", ".yaml")):
            continue
        text = open(os.path.join(wfdir, f), encoding="utf-8").read()
        try:
            docs[f] = (load_workflow(text), text)
            res("Y-PARSE", True, "%s parsed strictly" % f)
        except Unsupported as e:
            res("Y-PARSE", False, "%s: %s" % (f, e))
    inv = load_inventory(inventory)

    # V-1c: every action pinned by full SHA (in every workflow)
    for f, (doc, _) in docs.items():
        for jid, job, i, st in steps_of(doc):
            u = st.get("uses")
            if u is not None:
                res("V-1c", bool(SHA_PIN.match(u.split("#")[0].strip())), "%s job %s step %d: %s" % (f, jid, i, u))

    site = docs.get("site.yml")
    if site:
        doc, text = site
        # V-1: every secrets./vars./github.token reference is in the inventory; every env name of a step too
        for kind, name in sorted(refs_in(text)):
            if kind == "secrets":
                res("V-1", name in inv, "site.yml secrets.%s in inventory" % name)
            elif kind == "vars":
                res("V-1", name in inv, "site.yml vars.%s in inventory" % name)
                res("V-12", not SECRET_ENV.search(name), "site.yml vars.%s does not look like a secret" % name)
        for jid, job, i, st in steps_of(doc):
            for k in (st.get("env") or {}):
                res("V-1", k in inv, "site.yml step env %s in inventory" % k)
        # V-1b: no command files, no reusable workflows, no secrets: inherit, no workflow_call, no cache/artifacts
        runs = "\n".join(st.get("run", "") for _, _, _, st in steps_of(doc))
        for pat, what in ((r"\$\{?GITHUB_ENV\b", "GITHUB_ENV"), (r"\$\{?GITHUB_OUTPUT\b", "GITHUB_OUTPUT"),
                          (r"\$\{?GITHUB_PATH\b", "GITHUB_PATH")):
            res("V-1b", not re.search(pat, runs), "site.yml run: no write to %s" % what)
        on = doc.get("on")
        res("V-1b", not (isinstance(on, dict) and "workflow_call" in on), "site.yml is not workflow_call")
        for jid, job in (doc.get("jobs") or {}).items():
            res("V-1b", "uses" not in job and job.get("secrets") != "inherit", "site.yml job %s: no reusable workflow" % jid)
        # S1b / R4-6: the only artifact steps allowed are the hand-overs, pinned to the reviewed commits: the build output
        # (uploaded by build, downloaded by publish and deploy) and the two log hand-overs (uploaded by publish and
        # deploy, downloaded by record); no cache at all
        allowed_art = {("upload", "build"): "site-", ("download", "publish"): "site-", ("download", "deploy"): "site-",
                       ("upload", "publish"): "sitelog-publish-", ("upload", "deploy"): "sitelog-deploy-",
                       ("download", "record"): ("sitelog-publish-", "sitelog-deploy-")}
        for jid, _, _, st in steps_of(doc):
            u = (st.get("uses") or "")
            m = re.match(r"actions/(upload|download)-artifact@", u)
            if m:
                kind = m.group(1)
                want = allowed_art.get((kind, jid))
                nm = str((st.get("with") or {}).get("name", ""))
                pin = S1B_UPLOAD if kind == "upload" else S1B_DOWNLOAD
                res("V-1b", want is not None and u == "actions/%s-artifact@%s" % (kind, pin)
                    and nm.startswith(want if isinstance(want, tuple) else (want,)),
                    "site.yml: %s-artifact %s is an allowed hand-over of job %s, pinned" % (kind, nm or "-", jid))
            else:
                res("V-1b", not re.match(r"actions/cache@", u), "site.yml: no %s" % (u or "-"))
        # S1b: who holds which secret. build: no write token, no Cloudflare deploy token. land and post: no bot keys.
        jobs = doc.get("jobs") or {}
        def job_secrets(jid):
            return set(n for k, n in refs_in(str(jobs.get(jid, ""))) if k == "secrets")
        if "build" in jobs:
            gh_w, cf = {"NEXT72H_TOKEN"}, {"CLOUDFLARE_API_TOKEN", "CF_PAGES_TOKEN"}
            res("S1b", not (job_secrets("build") & (gh_w | cf)), "site.yml: build holds no write or Cloudflare token")
            res("S1b", all(j in jobs for j in ("publish", "deploy", "record", "post")) and "land" not in jobs,
                "site.yml: jobs build, publish, deploy, record and post (no single land job holding both tokens)")
            bot_keys = {n for n, c in inv.items() if c in ("S", "W", "U")} - gh_w - cf - {"ARTIFACT_KEY", "CLOUDFLARE_ACCOUNT_ID", "NEXT72H_READ_TOKEN"}
            for j in ("publish", "deploy", "record"):
                res("S1b", not (job_secrets(j) & bot_keys), "site.yml: %s holds none of the bot's keys" % j)
            # R4-6: never both the GitHub write token and a Cloudflare token in one job
            for jid in jobs:
                res("R4-6", not (job_secrets(jid) & gh_w and job_secrets(jid) & cf),
                    "site.yml job %s: never both the GitHub write token and a Cloudflare token" % jid)
            res("R4-6", job_secrets("publish") & gh_w and not job_secrets("publish") & cf, "site.yml: publish holds the GitHub write token only")
            res("R4-6", job_secrets("record") & gh_w and not job_secrets("record") & cf, "site.yml: record holds the GitHub write token only")
            res("R4-6", job_secrets("deploy") & {"CF_PAGES_TOKEN"} and not job_secrets("deploy") & (gh_w | {"CLOUDFLARE_API_TOKEN"}),
                "site.yml: deploy holds the Cloudflare Pages token (CF_PAGES_TOKEN) and no GitHub write token")
            res("R4-6", "secrets.CLOUDFLARE_API_TOKEN" not in text, "site.yml: the broad CLOUDFLARE_API_TOKEN is not used (CF_PAGES_TOKEN instead)")
            res("S1b", not (job_secrets("post") - {"NEXT72H_READ_TOKEN"}), "site.yml: post holds no secret except the read-only checkout token")

            def co_ref(j):
                return str((((jobs.get(j) or {}).get("steps") or [{}])[0].get("with") or {}).get("ref", ""))
            for j in ("publish", "record"):
                res("S1b", co_ref(j) == "main", "site.yml: %s checks out main, never a ref taken from the build job's outputs" % j)
            res("R4-6", co_ref("deploy") == "${{ needs.publish.outputs.saved }}",
                "site.yml: deploy checks out exactly the commit publish saved")
            res("R4-6", "secrets.NEXT72H_READ_TOKEN" in " ".join(walk_strings(((jobs.get("deploy") or {}).get("steps") or [{}])[0])),
                "site.yml: deploy checks out with the read-only token")
        # V-1e: no background process in run: before update.sh
        for _, _, _, st in steps_of(doc):
            r = st.get("run", "")
            res("V-1e", not re.search(r"(?<!&)&(?![&>])|\bnohup\b|\bsetsid\b|\bdisown\b", r),
                "site.yml run %r: no background process" % r[:40])
        # V-4: no Telegram (policy); every W/S inventory name passed to the step has a consumer (from the inventory)
        tel = sorted(x for k, x in refs_in(text) if "TELEGRAM" in x)
        res("V-4", not tel, "site.yml passes no TELEGRAM_* (%s)" % (", ".join(tel) or "none"))
        # P-3 / H3 on site.yml: no secrets. in workflow-level or job-level env, if, concurrency, name, defaults
        for where, node in (("workflow env", doc.get("env")), ("concurrency", doc.get("concurrency")),
                            ("defaults", doc.get("defaults")), ("name", doc.get("name"))):
            s = " ".join(walk_strings(node)) if node is not None else ""
            res("H3", "secrets." not in s, "site.yml %s has no secrets." % where)
        for jid, job in (doc.get("jobs") or {}).items():
            for where in ("env", "if", "concurrency", "name", "defaults", "container", "services"):
                s = " ".join(walk_strings(job.get(where))) if job.get(where) is not None else ""
                res("H3", "secrets." not in s, "site.yml job %s %s has no secrets." % (jid, where))

    # V-16/V-17 (all workflows): no secret inside a URL; every checkout that is given a token keeps no credential
    # V-19 (all workflows, review M1): secrets only as secrets.NAME inside an expression (no secrets['X'], no
    # toJSON(secrets), no secrets passed whole), and never in workflow-level or job-level env (only in the step that uses it)
    for f, (d, t) in docs.items():
        for m in EXPR.finditer(t):
            e = m.group(1)
            # contexts are case-insensitive in GitHub expressions: only the exact lower-case forms are accepted
            bare = re.sub(r"\bsecrets\.[A-Za-z_][A-Za-z0-9_]*", "", e)
            res("V-19", not re.search(r"\bsecrets\b", bare, re.I), "%s: secrets only as secrets.NAME (%s)" % (f, e.strip()[:60]))
            bare = re.sub(r"\bgithub\.token\b", "", e)
            res("V-19", not re.search(r"\bgithub\s*(\.|\[)\s*['\"]?token\b", bare, re.I), "%s: github.token only in lower case (%s)" % (f, e.strip()[:60]))
        res("V-19", "secrets" not in " ".join(walk_strings(d.get("env") or {})), "%s: no secret in workflow-level env" % f)
        for jid, job in (d.get("jobs") or {}).items():
            res("V-19", "secrets" not in " ".join(walk_strings((job or {}).get("env") or {})), "%s job %s: no secret in job-level env" % (f, jid))
    # V-20 (review M1): exact permissions of the jobs that matter (nothing more, ever)
    want_perms = {
        "site.yml": {"": {}, "build": {"contents": "read", "models": "read"}, "publish": {"actions": "read"},
                     "deploy": {"actions": "read"}, "record": {"actions": "read"}, "post": {"contents": "read"},
                     "reader_purge": {}},
        "video.yml": {"": {}, "prep": {"contents": "read"}, "make": {}, "push": {"actions": "read"}, "upload": {"actions": "read", "contents": "read"},
                      "record_uploads": {}},
    }
    for f, spec in want_perms.items():
        if f not in docs:
            continue
        d = docs[f][0]
        res("V-20", d.get("permissions") == spec[""], "%s: top-level permissions are exactly %s" % (f, spec[""]))
        jobs = d.get("jobs") or {}
        res("V-20", set(jobs) == set(spec) - {""}, "%s: exactly the jobs %s" % (f, sorted(set(spec) - {""})))
        for jid, job in jobs.items():
            if jid in spec:
                res("V-20", (job or {}).get("permissions") == spec[jid], "%s job %s: permissions are exactly %s" % (f, jid, spec[jid]))
    # V-21 (review M3): the strongest keys only in jobs that declare their environment (restricted to main in Settings)
    # R4-6: the GitHub write token in github-publish, the Cloudflare Pages token in cloudflare-deploy, the YouTube keys
    # in youtube (a required reviewer approves every upload); all restricted to main in Settings
    env_of = {"NEXT72H_TOKEN": "github-publish", "CF_PAGES_TOKEN": "cloudflare-deploy", "CLOUDFLARE_API_TOKEN": "production",
              "YT_CLIENT_ID": "youtube", "YT_CLIENT_SECRET": "youtube", "YT_REFRESH_TOKEN": "youtube",
              "ARCHIVE_TOKEN": "archive", "ARCHIVE_TOKEN_NEW": "archive", "GITLAB_TOKEN": "backup"}
    for f, (d, t) in docs.items():
        for jid, job in (d.get("jobs") or {}).items():
            jt = " ".join(walk_strings(job))
            for name, envn in env_of.items():
                if re.search(r"\bsecrets\.%s\b" % name, jt):
                    got = (job or {}).get("environment")
                    # R4-10: video.yml push may also run in test mode: then (and only then) environment video-test
                    if f == "video.yml" and jid == "push" and envn == "github-publish":
                        got = {VIDEO_ENV_EXPR % "github-publish": "github-publish"}.get(norm_ws(got), got)
                    res("V-21", got == envn,
                        "%s job %s: uses %s, so it declares environment: %s" % (f, jid, name, envn))
    # R3-2: a failed build/make still hands its log on (upload + land/push run unless the run was cancelled), and the
    # next job is told the previous job's result so that anything but success keeps the log only. Exact forms only.
    norm = norm_ws
    for f, first, second, result in (("site.yml", "build", "publish", "BUILD_RESULT"), ("video.yml", "make", "push", "MAKE_RESULT")):
        if f not in docs:
            continue
        jobs = docs[f][0].get("jobs") or {}
        up = [st for st in (jobs.get(first) or {}).get("steps") or [] if str(st.get("uses", "")).startswith("actions/upload-artifact@")]
        res("R3-2", len(up) == 1 and norm(up[0].get("if")) == "${{ !cancelled() && steps.run.outputs.artifact == 'yes' }}",
            "%s job %s: the artifact is uploaded unless the run was cancelled, also after a failure" % (f, first))
        nxt = jobs.get(second) or {}
        res("R3-2", norm(nxt.get("if")) == "${{ !cancelled() && needs.%s.outputs.artifact == 'yes' }}" % first,
            "%s job %s runs only for an artifact of this run, also after a failed %s (never when cancelled)" % (f, second, first))
        runs = [st for st in nxt.get("steps") or [] if "run" in st and "ci/" in st.get("run", "")]
        res("R3-2", len(runs) == 1 and norm((runs[0].get("env") or {}).get(result)) == "${{ needs.%s.result }}" % first,
            "%s job %s passes %s = needs.%s.result to the script" % (f, second, result, first))
        res("R3-2", "always()" not in docs[f][1], "%s uses no always() (a cancelled run must stop)" % f)
    # R4-6 (review 2026-12-09): the hand-over itself. The receiving job needs exactly the making job; there is exactly
    # one upload (in the making job) and one download (in the receiving job) in the workflow; the download takes the
    # artifact of THIS run only (no run-id, repository, github-token, pattern or merge-multiple: the action's default is
    # the current run) under the very name the upload used, which carries this run's id and attempt; and the file the
    # script writes (ARTIFACT_OUT), the file uploaded, the folder downloaded to and the file the next script reads
    # (ARTIFACT_IN) are one and the same file. BUILD_ORIG comes from the making job's own output.
    # Each hand-over: (workflow, producer job, consumer job, artifact name prefix, file name, env var of the producer's
    # run step that writes it (step id "run"; None: the producer's run step is found by its upload), env var of the
    # consumer's step that reads it, the consumer's step (None: its only step that runs ci/)).
    chains = (
        ("site.yml", "build", "publish", "site", "site-artifact.bin", "ARTIFACT_OUT", "ARTIFACT_IN"),
        ("site.yml", "build", "deploy", "site", "site-artifact.bin", "ARTIFACT_OUT", "ARTIFACT_IN"),
        ("site.yml", "publish", "record", "sitelog-publish", "site-publish-log.bin", "LOG_OUT", "PUBLISH_LOG_IN"),
        ("site.yml", "deploy", "record", "sitelog-deploy", "site-deploy-log.bin", "LOG_OUT", "DEPLOY_LOG_IN"),
        ("video.yml", "make", "push", "video", "video-artifact.bin", "ARTIFACT_OUT", "ARTIFACT_IN"),
        ("video.yml", "make", "upload", "video", "video-artifact.bin", "ARTIFACT_OUT", "ARTIFACT_IN"),
    )
    for f, first, second, prefix, fname, out_var, in_var in chains:
        if f not in docs:
            continue
        jobs = docs[f][0].get("jobs") or {}
        j1, j2 = jobs.get(first) or {}, jobs.get(second) or {}
        nd = j2.get("needs")
        nds = [nd] if isinstance(nd, str) else list(nd or [])
        res("R4-6", first in nds, "%s job %s needs job %s (%r)" % (f, second, first, nd))
        want_name = "%s-${{ github.run_id }}-${{ github.run_attempt }}" % prefix
        # R4-10: video.yml's consumers take the artifact of the attempt that PRODUCED it (make's output)
        want_down = ("%s-${{ github.run_id }}-${{ needs.make.outputs.attempt }}" % prefix) if f == "video.yml" else want_name
        ups = [st for st in j1.get("steps") or [] if str(st.get("uses", "")).startswith("actions/upload-artifact@")
               and norm((st.get("with") or {}).get("name")) == want_name]
        downs = [st for st in j2.get("steps") or [] if str(st.get("uses", "")).startswith("actions/download-artifact@")
                 and norm((st.get("with") or {}).get("name")) == want_down]
        res("R4-6", len(ups) == 1, "%s: job %s uploads %s exactly once" % (f, first, want_name))
        res("R4-6", len(downs) == 1, "%s: job %s downloads %s exactly once" % (f, second, want_down))
        if len(ups) != 1 or len(downs) != 1:
            continue
        uw, dw = ups[0].get("with") or {}, downs[0].get("with") or {}
        extra = sorted(set(dw) - {"name", "path"})
        res("R4-6", not extra, "%s: job %s takes %s of this run only (no %s)" % (f, second, prefix, ", ".join(extra) or "other source"))
        res("R4-6", set(uw) <= {"name", "path", "retention-days", "if-no-files-found", "compression-level"}
            and str(uw.get("if-no-files-found")) == "error" and str(uw.get("retention-days")) == "1" and "overwrite" not in uw,
            "%s: the upload of %s fails without its file, keeps it one day, never overwrites" % (f, prefix))
        upath, dpath = norm(uw.get("path")), norm(dw.get("path"))
        res("R4-6", upath == "${{ runner.temp }}/" + fname, "%s: %s is the file %s in runner.temp (%s)" % (f, prefix, fname, upath))
        res("R4-6", dpath == "${{ runner.temp }}/in", "%s job %s: the download goes to runner.temp/in (%s)" % (f, second, dpath))
        r1 = [st for st in j1.get("steps") or [] if st.get("id") == "run"]
        r2 = [st for st in j2.get("steps") or [] if "run" in st and ("ci/" in st.get("run", ""))]
        out = norm((r1[0].get("env") or {}).get(out_var)) if len(r1) == 1 else ""
        res("R4-6", out == upath, "%s job %s: the script writes the file that is uploaded (%s %s)" % (f, first, out_var, out or "not set"))
        inn = norm((r2[0].get("env") or {}).get(in_var)) if len(r2) == 1 else ""
        res("R4-6", inn == "${{ runner.temp }}/in/" + fname, "%s job %s: the script reads the file that was downloaded (%s %s)" % (f, second, in_var, inn))
        orig = norm((r2[0].get("env") or {}).get("BUILD_ORIG")) if len(r2) == 1 else ""
        src = "build" if f == "site.yml" else "make"
        res("R4-6", orig == "${{ needs.%s.outputs.orig }}" % src, "%s job %s: BUILD_ORIG is job %s's own output (%s)" % (f, second, src, orig))
        perms = j2.get("permissions")
        res("R4-6", isinstance(perms, dict) and perms.get("actions") == "read" and not any(v == "write" for v in perms.values()),
            "%s job %s: may read this run's artifacts, write nothing (%s)" % (f, second, perms))
    for f, first in (("site.yml", "build"), ("video.yml", "make")):
        if f in docs:
            o1 = (docs[f][0].get("jobs") or {}).get(first) or {}
            o1 = o1.get("outputs") or {}
            res("R4-6", norm(o1.get("artifact")) == "${{ steps.run.outputs.artifact }}" and norm(o1.get("orig")) == "${{ steps.run.outputs.orig }}",
                "%s job %s: its outputs artifact and orig come from its run step" % (f, first))
    # R4-6: the exact conditions of the new site jobs, and post after land succeeded or failed (never when cancelled)
    if "site.yml" in docs:
        sj = docs["site.yml"][0].get("jobs") or {}
        res("R4-6", norm((sj.get("deploy") or {}).get("if")) == "${{ needs.publish.outputs.deploy == 'yes' }}",
            "site.yml: deploy runs only when publish saved and asked for it (implicit success)")
        res("R4-6", norm((sj.get("record") or {}).get("if")) == "${{ !cancelled() && needs.publish.outputs.log == 'yes' }}",
            "site.yml: record runs whenever publish handed over its log (also after a failed deploy), never when cancelled")
        res("R4-6", norm((sj.get("post") or {}).get("if")) ==
            "${{ !cancelled() && (needs.publish.result == 'success' || needs.publish.result == 'failure') }}",
            "site.yml: post runs after the land jobs succeeded OR failed, never when cancelled")
        dep = [st for st in (sj.get("deploy") or {}).get("steps") or [] if st.get("id") == "run"]
        de = (dep[0].get("env") or {}) if dep else {}
        res("R4-6", norm(de.get("SAVED_COMMIT")) == "${{ needs.publish.outputs.saved }}" and norm(de.get("SAVED_TREE")) == "${{ needs.publish.outputs.tree }}",
            "site.yml: deploy is told the saved commit and its tree by publish")
    for f, (d, t) in docs.items():
        # V-18: only triggers a stranger cannot start (the runner repository is public and holds every secret)
        on = d.get("on")
        evs = set(on) if isinstance(on, dict) else ({on} if isinstance(on, str) else set(on or []))
        res("V-18", bool(evs) and evs <= {"schedule", "workflow_dispatch", "push"},
            "%s is started only by schedule / workflow_dispatch / push (got %s)" % (f, ",".join(sorted(evs)) or "none"))
        res("V-17", not re.search(r"https?://[^\s\"']*\$\{\{[^}]*(secrets\.|github\.token)", t), "%s puts no secret inside a URL" % f)
        for jid, job, i, st in steps_of(d):
            u = st.get("uses") or ""
            w = st.get("with") or {}
            perms = str((job or {}).get("permissions", d.get("permissions", "")))
            if u.startswith("actions/checkout@") and "token" not in w and "write" in perms:
                res("V-16", str(w.get("persist-credentials", "")).lower() == "false",
                    "%s job %s: a checkout with a write-capable github.token sets persist-credentials: false" % (f, jid))
            if u.startswith("actions/checkout@") and "token" in w:
                res("V-16", str(w.get("persist-credentials", "")).lower() == "false",
                    "%s job %s: a checkout given a token sets persist-credentials: false" % (f, jid))
    # S4: video.yml installs its tools in a step with no secret, before the step that has them
    video = docs.get("video.yml")
    if video:
        vdoc, vtext = video
        res("S4", "PUSH_URL" not in vtext, "video.yml has no PUSH_URL")
        steps = ((vdoc.get("jobs") or {}).get("make") or {}).get("steps") or []   # R4-9: job prep (before) holds the key
        tools = [k for k, st in enumerate(steps) if (st.get("env") or {}).get("VIDEO_PART") == "tools"]
        runs = [k for k, st in enumerate(steps) if "secrets." in " ".join(walk_strings(st)) and not (st.get("uses") or "").startswith("actions/checkout@")]
        res("S4", bool(tools) and all("secrets." not in " ".join(walk_strings(steps[k])) for k in tools)
            and all(min(tools) < k for k in runs), "video.yml: installs in a secret-free step before any step with secrets")
    # R4-9: code in a job can read every secret the job references (runner memory), so job make, which runs the
    # third-party video libraries, never holds VIDEO_ARTIFACT_KEY; job prep (stdlib only) gives it this run's public key
    if video:
        vj = vdoc.get("jobs") or {}
        mk, pr = vj.get("make") or {}, vj.get("prep") or {}
        mtext = " ".join(walk_strings(mk))
        res("R4-9", "VIDEO_ARTIFACT_KEY" not in mtext and "ARTIFACT_KEY:" not in mtext,
            "video.yml job make: no hand-over key in the job that runs the video libraries")
        needs = mk.get("needs")
        res("R4-9", needs == "prep" or (isinstance(needs, list) and "prep" in needs), "video.yml job make needs job prep")
        menv = {}
        for st in mk.get("steps") or []:
            menv.update(st.get("env") or {})
        res("R4-9", menv.get("TRANSPORT_PUB") == "${{ needs.prep.outputs.tpub }}",
            "video.yml job make: encrypts to job prep's key for this run (TRANSPORT_PUB)")
        res("R4-9", (mk.get("outputs") or {}).get("ephpub") == "${{ steps.run.outputs.ephpub }}",
            "video.yml job make: gives its hand-over public half (ephpub)")
        psteps = pr.get("steps") or []
        pruns = [st.get("run", "") for st in psteps if "run" in st]
        puses = [st.get("uses", "") for st in psteps if "uses" in st]
        ptext = " ".join(walk_strings(pr))
        res("R4-9", len(pruns) == 1 and "/usr/bin/python3 -I -S ci/artifact.py tpub " in pruns[0]
            and "pip" not in pruns[0] and "bash ci/" not in pruns[0],
            "video.yml job prep: its only run step is ci/artifact.py tpub (python3 -I -S): no install, no repository code")
        res("R4-9", puses == ["actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09"] or
            [u.split(" ")[0] for u in puses] == ["actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09"],
            "video.yml job prep: only the pinned checkout (no setup-python, nothing else)")
        pchk = [st for st in psteps if str(st.get("uses", "")).startswith("actions/checkout@")]
        res("R4-9", len(pchk) == 1 and "repository" not in (pchk[0].get("with") or {})
            and str((pchk[0].get("with") or {}).get("persist-credentials", "")).lower() == "false",
            "video.yml job prep: checks out only this public repository, without credentials kept")
        psec = set(re.findall(r"secrets\.([A-Z0-9_]+)", ptext))
        res("R4-9", psec == {"VIDEO_ARTIFACT_KEY"}, "video.yml job prep: VIDEO_ARTIFACT_KEY is its only secret (got %s)" % sorted(psec))
        for jid in ("push", "upload"):
            jenv = {}
            for st in (vj.get(jid) or {}).get("steps") or []:
                jenv.update(st.get("env") or {})
            res("R4-9", jenv.get("BUILD_EPHPUB") == "${{ needs.make.outputs.ephpub }}",
                "video.yml job %s: works the hand-over key out from make's ephpub" % jid)
    # R4-9: the video lock job of lockgen.yml holds no secret and installs only from the hash lock
    lg = docs.get("lockgen.yml")
    if lg:
        ld, lt = lg
        lv = (ld.get("jobs") or {}).get("video") or {}
        vt = " ".join(walk_strings(lv))
        res("R4-9", bool(lv) and "secrets." not in lt, "lockgen.yml: a video lock job, and no secret anywhere")
        res("R4-9", lv.get("permissions") == {"contents": "read"}, "lockgen.yml job video: permissions are exactly contents: read")
        res("R4-9", "--require-hashes --no-deps --only-binary :all:" in vt and "lock_from_report.py" in vt
            and "fetchmodels.py pin" in vt and "fetchmodels.py fetch" in vt,
            "lockgen.yml job video: locks with hashes, installs only from the lock, pins and re-checks the models")
    # R4-10 (review of R4-9): attempts of the producers, test mode kept apart, upload only after push, fewer keys in make
    if video:
        vj = vdoc.get("jobs") or {}
        pr, mk, pu, up, ru = (vj.get(k) or {} for k in ("prep", "make", "push", "upload", "record_uploads"))
        res("R4-10", norm_ws(pr.get("environment")) == VIDEO_ENV_EXPR % "video-key",
            "video.yml job prep: the hand-over key only in an environment (video-key; video-test in test mode)")
        res("R4-10", (pr.get("outputs") or {}).get("tattempt") == "${{ steps.key.outputs.tattempt }}"
            and "echo \"tattempt=$GITHUB_RUN_ATTEMPT\" >> \"$GITHUB_OUTPUT\"" in " ".join(walk_strings(pr)),
            "video.yml job prep: gives the attempt its key belongs to (tattempt)")
        res("R4-10", (mk.get("outputs") or {}).get("attempt") == "${{ steps.run.outputs.attempt }}",
            "video.yml job make: gives the attempt that produced the hand-over")
        menv, penv = {}, {}
        for st in mk.get("steps") or []:
            menv.update(st.get("env") or {})
        for st in pu.get("steps") or []:
            penv.update(st.get("env") or {})
        mtext = " ".join(walk_strings(mk))
        res("R4-10", "MISTRAL_API_KEY" not in mtext and "OPENROUTER_API_KEY" not in mtext,
            "video.yml job make: no Mistral or OpenRouter key")
        mk_refs = [norm_ws((st.get("with") or {}).get("ref")) for st in mk.get("steps") or []
                   if (st.get("uses") or "").startswith("actions/checkout@")]
        res("R4-10", mk_refs == ["${{ inputs.next72h_ref }}"], "video.yml job make: checks out the input branch")
        test_expr = "${{ inputs.next72h_ref != 'main' && '1' || '0' }}"
        for jid, job in (("make", mk), ("push", pu)):
            # LF6: every step that runs ci/video.sh (the R4-11 repository check runs in each), not only one of them
            vs = [st for st in job.get("steps") or [] if "ci/video.sh" in str(st.get("run") or "")]
            res("R4-10", bool(vs) and all(norm_ws((st.get("env") or {}).get("VIDEO_TEST")) == test_expr
                                          and (st.get("env") or {}).get("NEXT72H_REF") == "${{ inputs.next72h_ref }}"
                                          for st in vs),
                "video.yml job %s: every ci/video.sh step told test mode and the branch (VIDEO_TEST, NEXT72H_REF)" % jid)
        res("R4-10", penv.get("BUILD_ATTEMPT") == "${{ needs.make.outputs.attempt }}"
            and penv.get("BUILD_TATTEMPT") == "${{ needs.prep.outputs.tattempt }}",
            "video.yml job push: checks the attempts that produced the hand-over and the key")
        nd = up.get("needs")
        nds = [nd] if isinstance(nd, str) else list(nd or [])
        cond = norm_ws(up.get("if"))
        res("R4-10", "push" in nds and "needs.push.outputs.pushed == 'yes'" in cond
            and "needs.push.outputs.outdigest != ''" in cond and "inputs.next72h_ref == 'main'" in cond
            and "always()" not in cond and "!cancelled()" not in cond and "failure()" not in cond,
            "video.yml job upload: production only, after push succeeded and saved the result, with its digest")
        uenv = {}
        for st in up.get("steps") or []:
            uenv.update(st.get("env") or {})
        res("R4-10", uenv.get("OUT_DIGEST") == "${{ needs.push.outputs.outdigest }}",
            "video.yml job upload: sends only the result folder push showed (OUT_DIGEST)")
        res("R4-10", (pu.get("outputs") or {}).get("pushed") == "${{ steps.push.outputs.pushed }}"
            and (pu.get("outputs") or {}).get("outdigest") == "${{ steps.push.outputs.outdigest }}",
            "video.yml job push: gives pushed and outdigest")
        res("R4-10", "inputs.next72h_ref == 'main'" in norm_ws(ru.get("if")), "video.yml job record_uploads: production only")
    # S4b: the write token only in a job that runs no video script and installs nothing; the job that runs the scripts
    # has no write token at all; the hand-over is this run's artifact, pinned actions only; YouTube keys only on upload
    if video:
        vjobs = vdoc.get("jobs") or {}
        for jid, job in vjobs.items():
            jt = " ".join(walk_strings(job))
            runs_video = any((st.get("env") or {}).get("VIDEO_PART") in ("tools", "make", None) and "run" in st
                             for st in job.get("steps") or [])
            has_write = ("secrets.NEXT72H_TOKEN" in jt or "secrets.N72T_WRITE_TOKEN" in jt   # R4-11: the test write token too
                         or "write" in str(job.get("permissions", vdoc.get("permissions", ""))))
            res("S4b", not (runs_video and has_write), "video.yml job %s: never both a video script and a write token" % jid)
            if "secrets.NEXT72H_TOKEN" in jt:
                parts = [(st.get("env") or {}).get("VIDEO_PART") for st in job.get("steps") or [] if "run" in st]
                res("S4b", parts in (["push"], ["record_uploads"]),
                    "video.yml job %s (write token): its only run step is VIDEO_PART=push or record_uploads" % jid)
                refs = [norm_ws((st.get("with") or {}).get("ref")) for st in job.get("steps") or []
                        if (st.get("uses") or "").startswith("actions/checkout@")]
                # R4-10: main, or (job push only) the input next72h_ref, but then ONLY with the environment that sends
                # any ref but main to video-test (never github-publish)
                ok = bool(refs) and (all(r == "main" for r in refs) or (
                    jid == "push" and all(r == "${{ inputs.next72h_ref }}" for r in refs)
                    and norm_ws(job.get("environment")) == VIDEO_ENV_EXPR % "github-publish"))
                res("S4b", ok, "video.yml job %s: checks out main, or the tested branch only in environment video-test" % jid)
            for st in job.get("steps") or []:
                u = st.get("uses") or ""
                if re.match(r"actions/(upload|download)-artifact@", u):
                    res("S4b", u in ("actions/upload-artifact@" + S1B_UPLOAD, "actions/download-artifact@" + S1B_DOWNLOAD),
                        "video.yml job %s: artifact actions pinned to the reviewed commits" % jid)
                    nm = str((st.get("with") or {}).get("name", ""))
                    att = "${{ github.run_attempt }}" if u.startswith("actions/upload-artifact@") else "${{ needs.make.outputs.attempt }}"
                    res("S4b", "${{ github.run_id }}" in nm and att in nm,
                        "video.yml job %s: artifact name is this run's (the producing attempt)" % jid)
            # R4-6: the YouTube keys only in job upload (environment youtube, a person approves every upload), which
            # holds no GitHub token for next72h and no Cloudflare key, runs only this repository's ci/ytupload.py
            # with the runner's python3 -I -S, and installs nothing
            if any(re.search(r"\bsecrets\.YT_", " ".join(walk_strings(st))) for st in job.get("steps") or []):
                runs = [st.get("run", "") for st in job.get("steps") or [] if "run" in st]
                res("R4-6", jid == "upload" and job.get("environment") == "youtube", "video.yml: the YouTube keys only in job upload (environment youtube), not %s" % jid)
                res("R4-6", not re.search(r"secrets\.(NEXT72H_TOKEN|NEXT72H_READ_TOKEN|CLOUDFLARE_API_TOKEN|CF_PAGES_TOKEN|READ_TOKEN)", jt),
                    "video.yml job %s: no GitHub token for next72h and no Cloudflare key next to the YouTube keys" % jid)
                res("R4-6", runs == ['/usr/bin/python3 -I -S ci/ytupload.py --in "$ARTIFACT_IN" --run-id "$GITHUB_RUN_ID" --attempt "$BUILD_ATTEMPT" --transport-attempt "$BUILD_TATTEMPT" --current-attempt "$GITHUB_RUN_ATTEMPT" --orig "$BUILD_ORIG" --tree "$BUILD_TREE" --repo "$GITHUB_REPOSITORY" --sign-pub "$BUILD_SIGPUB" --transport-eph "$BUILD_EPHPUB" --out-digest "$OUT_DIGEST"'],
                    "video.yml job %s: its only run step is ci/ytupload.py (python3 -I -S): no install, no video library" % jid)
                cos = [st for st in job.get("steps") or [] if str(st.get("uses", "")).startswith("actions/checkout@")]
                res("R4-6", len(cos) == 1 and not (cos[0].get("with") or {}).get("repository") and not (cos[0].get("with") or {}).get("token")
                    and str((cos[0].get("with") or {}).get("persist-credentials")).lower() == "false",
                    "video.yml job %s: checks out only this (runner) repository, without credentials kept" % jid)
                res("R4-6", not any(str(st.get("uses", "")).startswith("actions/setup-python@") for st in job.get("steps") or []),
                    "video.yml job %s: sets up no python (the runner's own /usr/bin/python3)" % jid)
        res("S4b", "secrets.ARTIFACT_KEY" not in vtext, "video.yml never uses the site's ARTIFACT_KEY (its own VIDEO_ARTIFACT_KEY)")
        res("S4b", any("secrets.NEXT72H_TOKEN" in " ".join(walk_strings(j)) for j in vjobs.values())
            and len(vjobs) >= 2, "video.yml: make and push are separate jobs")
    for f, (d, t) in docs.items():
        if f != "video.yml":
            res("S4b", "secrets.VIDEO_ARTIFACT_KEY" not in t, "%s does not use the video hand-over key" % f)
    backup = docs.get("backup.yml")
    if backup:
        doc, text = backup
        # V-14: backup.yml does not use NEXT72H_TOKEN (D17-A; design target, pending)
        res("V-14", "secrets.NEXT72H_TOKEN" not in text, "backup.yml does not use secrets.NEXT72H_TOKEN")
        # environment: backup (D17-A, pending decision)
        jobs = doc.get("jobs") or {}
        res("D17", all(j.get("environment") == "backup" for j in jobs.values()), "backup.yml jobs declare environment: backup")
        # P-1/P-3: a verification step (sha256 of ci/backup.sh and ci/secretscan.py) before any step with secrets.
        for jid, job, i, st in steps_of(doc):
            if "secrets." in " ".join(walk_strings(st)):
                before = [s for _, _, j, s in steps_of({"jobs": {jid: job}}) if j < i]
                ok = any("sha256sum" in (s.get("run") or "") and "secretscan.py" in (s.get("run") or "") for s in before)
                res("P-3", ok, "backup.yml step %d with secrets has a hash-verification step before it" % i)
        # P-2: the hashes written in backup.yml are those of the files in this repository (a changed script must be
        # re-pinned on purpose, in the same reviewed change)
        pins = dict((f, h) for h, f in re.findall(r"\b([0-9a-f]{64}) (ci/[A-Za-z0-9_./-]+)", text))
        for f in ("ci/backup.sh", "ci/secretscan.py", "ci/backup-allow.tsv"):
            path = os.path.join(TOP, f)
            actual = hashlib.sha256(open(path, "rb").read()).hexdigest() if os.path.exists(path) else None
            res("P-2", pins.get(f) is not None and pins.get(f) == actual, "backup.yml pins %s to its current sha256" % f)
        # V-15: BACKUP_SKIP_REFS only as a literal in backup.yml
        for m in re.finditer(r"BACKUP_SKIP_REFS\s*:\s*(.*)", text):
            res("V-15", "${{" not in m.group(1), "backup.yml BACKUP_SKIP_REFS is a literal")
        # no other workflow names GitLab secrets
        for f, (_, t) in docs.items():
            if f != "backup.yml":
                res("V-14", "GITLAB_" not in t, "%s does not name GITLAB_*" % f)
    # ---- R4-7 (review 2026-12-09) -------------------------------------------------------------------------------
    secret_envs = {"github-publish", "cloudflare-deploy", "youtube", "backup", "archive", "reader-purge"}
    install_rx = re.compile(r"\b(pip3? install|python3? -m pip|npm (install|i)\b|npx |yarn |pnpm |curl [^|]*\|\s*(ba)?sh)")
    for f, (doc, text) in docs.items():
        on = doc.get("on") or {}
        trig = set(on) if isinstance(on, dict) else ({on} if isinstance(on, str) else set(on))
        # item 8: no trigger that lets someone outside the repository start a run that can reach secrets
        res("R4-7", not trig & {"pull_request", "pull_request_target", "workflow_run", "issue_comment", "issues",
                                "discussion", "fork", "watch", "release"}, "%s: only schedule/dispatch triggers (%s)" % (f, sorted(trig)))
        for jid, job, i, st in steps_of(doc):
            run = st.get("run") or ""
            # item 8: dispatch inputs and event data reach scripts through env only, never pasted into the script text
            res("R4-7", not re.search(r"\$\{\{\s*(inputs\.|github\.event\.|github\.head_ref)", run),
                "%s job %s step %d: no ${{ inputs/github.event }} inside run:" % (f, jid, i))
            uses = st.get("uses") or ""
            if uses.startswith("actions/checkout@"):
                res("R4-7", (st.get("with") or {}).get("persist-credentials") == "false",
                    "%s job %s: checkout with persist-credentials: false" % (f, jid))
            if job.get("environment") in secret_envs:
                res("R4-7", not re.match(r"actions/(setup-python|setup-node|cache)@", uses),
                    "%s job %s (environment %s): no setup-python/setup-node/cache (nothing downloaded where secrets are)" % (f, jid, job.get("environment")))
                res("R4-7", not install_rx.search(run), "%s job %s step %d: no package install where secrets are" % (f, jid, i))
    # item 4: who signs what, as the consumers check it (a job output of the producing job, never anything else)
    want = {"site.yml": {"publish": {"BUILD_SIGPUB": "${{ needs.build.outputs.sigpub }}", "BUILD_TREE": "${{ needs.build.outputs.otree }}"},
                         "deploy": {"BUILD_SIGPUB": "${{ needs.build.outputs.sigpub }}", "BUILD_TREE": "${{ needs.build.outputs.otree }}"},
                         "record": {"PUBLISH_LOG_PUB": "${{ needs.publish.outputs.logpub }}",
                                    "DEPLOY_LOG_PUB": "${{ needs.deploy.outputs.logpub }}",
                                    "BUILD_TREE": "${{ needs.build.outputs.otree }}"}},
            "video.yml": {"push": {"BUILD_SIGPUB": "${{ needs.make.outputs.sigpub }}", "BUILD_TREE": "${{ needs.make.outputs.otree }}"},
                          "upload": {"BUILD_SIGPUB": "${{ needs.make.outputs.sigpub }}", "BUILD_TREE": "${{ needs.make.outputs.otree }}"}}}
    outs = {"site.yml": {"build": ("sigpub", "otree"), "publish": ("logpub",), "deploy": ("logpub",)},
            "video.yml": {"make": ("sigpub", "otree")}}
    for f, per in want.items():
        if f not in docs:
            continue
        jobs = docs[f][0].get("jobs") or {}
        for jid, env_want in per.items():
            env = {}
            for st in (jobs.get(jid) or {}).get("steps") or []:
                env.update(st.get("env") or {})
            for k, v in env_want.items():
                res("R4-7", env.get(k) == v, "%s job %s: %s comes from %s (%r)" % (f, jid, k, v, env.get(k)))
        for jid, names in outs[f].items():
            o = (jobs.get(jid) or {}).get("outputs") or {}
            for n in names:
                res("R4-7", o.get(n) == "${{ steps.run.outputs.%s }}" % n, "%s job %s: output %s is its own step's" % (f, jid, n))
        if f == "video.yml":
            run = " ".join((st.get("run") or "") for st in ((jobs.get("upload") or {}).get("steps") or []))
            res("R4-7", '--sign-pub "$BUILD_SIGPUB"' in run and '--tree "$BUILD_TREE"' in run and '--repo "$GITHUB_REPOSITORY"' in run,
                "video.yml job upload: ytupload.py checks make's signature, tree and this repository")
    # ---- R4-11 (option B): test mode reaches only the temporary test repository, with test tokens only -------------
    from collections import Counter
    seen = {form: Counter() for form in R411_PLACES}
    for f, (doc, _) in docs.items():
        stray, bad_env = [], []
        for path, text in walk_paths(doc):
            v = norm_ws(text)
            jid = path[1] if len(path) > 1 and path[0] == "jobs" else "-"
            field = path[-1] if path else "-"
            if v in R411_PLACES:
                seen[v][(f, jid, field)] += 1
                continue
            # anything else: the test repository, the test tokens and the test environments never appear in another form
            if re.search(r"next72h-r410-test|N72T_|video-test-read|\bread-main\b", text):
                stray.append("%s %s" % (jid, field))
            # environment video-test only through the R4-10 expression (prep and push of video.yml)
            if field == "environment" and "video-test" in v and v not in (VIDEO_ENV_EXPR % "video-key", VIDEO_ENV_EXPR % "github-publish"):
                bad_env.append(jid)
        res("R4-11", not stray, "%s: the test repository, test tokens and test-read environment only in their fixed forms (%s)" % (f, ", ".join(stray) or "none elsewhere"))
        res("R4-11", not bad_env, "%s: environment video-test only in the fixed R4-10 form (%s)" % (f, ", ".join(bad_env) or "ok"))
    for form, want_all in R411_PLACES.items():
        want = {k: n for k, n in want_all.items() if k[0] in docs}   # the files given to the check (all of them in a real run)
        got = {k: n for k, n in seen[form].items()}
        res("R4-11", got == want, "the form %s appears exactly at %s (got %s)" % (form[:60], sorted(want), sorted(got.items())))
    # every checkout of next72h: the production repository by name, or the fixed form (main -> next72h)
    for f, (doc, _) in docs.items():
        for jid, job, i, st in steps_of(doc):
            if not str(st.get("uses", "")).startswith("actions/checkout@"):
                continue
            w = st.get("with") or {}
            repo = norm_ws(w.get("repository"))
            if not repo:
                continue
            res("R4-11", repo in (PROD_REPO, R411_REPO), "%s job %s: checks out next72h or (test mode only) the test repository (%s)" % (f, jid, repo[:70]))
            tok = norm_ws(w.get("token"))
            if repo == R411_REPO:
                want_tok = R411_PUSH_CO if (f, jid) == ("video.yml", "push") else R411_READ
                res("R4-11", tok == want_tok and norm_ws(w.get("ref")) == "${{ inputs.next72h_ref }}",
                    "%s job %s: the test repository only with the test token of its mode and the input branch" % (f, jid))
            else:
                res("R4-11", "N72T_" not in tok, "%s job %s: the production repository never with a test token" % (f, jid))
        # a job that can reach the test repository holds no production GitHub token outside the fixed forms (where the
        # production token is chosen for main only)
        for jid, job in (doc.get("jobs") or {}).items():
            texts = [norm_ws(t) for _, t in walk_paths(job)]
            if R411_REPO in texts:
                rest = " ".join(t for t in texts if t not in R411_PLACES)
                res("R4-11", not re.search(r"secrets\.(NEXT72H_TOKEN|NEXT72H_READ_TOKEN)\b", rest),
                    "%s job %s: no production GitHub token in test mode (only inside the fixed main-or-test forms)" % (f, jid))
            jt = " ".join(walk_strings(job))
            # the test write token: only in video.yml job push, whose environment sends any branch but main to video-test
            if "N72T_WRITE_TOKEN" in jt:
                res("R4-11", (f, jid) == ("video.yml", "push") and norm_ws(job.get("environment")) == VIDEO_ENV_EXPR % "github-publish",
                    "%s job %s: the test write token only in video.yml job push (environment video-test in test mode)" % (f, jid))
            if "N72T_READ_TOKEN" in jt:
                res("R4-11", norm_ws(job.get("environment")) == R411_ENV,
                    "%s job %s: the test read token only in a job of environment video-test-read (test mode)" % (f, jid))
    # the production jobs never reach the test repository: listed explicitly (beyond the fixed places above)
    for f, jid in (("video.yml", "prep"), ("video.yml", "upload"), ("video.yml", "record_uploads"), ("kvcheck.yml", "kvcheck"),
                   ("lockgen.yml", "lockfile"), ("lockgen.yml", "video"), ("lockgen.yml", "pillow"), ("site.yml", "build"), ("site.yml", "publish"),
                   ("site.yml", "deploy"), ("site.yml", "record"), ("site.yml", "post")):
        if f in docs and jid in (docs[f][0].get("jobs") or {}):
            jt = " ".join(walk_strings(docs[f][0]["jobs"][jid]))
            res("R4-11", not re.search(r"next72h-r410-test|N72T_|video-test-read", jt), "%s job %s: never the test repository or a test token" % (f, jid))
    for f in ("site.yml", "archive.yml", "backup.yml", "keepalive.yml", "lockgen.yml", "kvcheck.yml"):
        if f in docs:
            res("R4-11", not re.search(r"next72h-r410-test|N72T_|video-test-read", " ".join(walk_strings(docs[f][0]))),
                "%s: a production workflow never names the test repository or a test token" % f)
    # R4-14 (Reader v10.3, design B): job reader_purge clears the KV queue only after job publish verified the save;
    # it holds the KV token (and the KV identifiers) and the read-only checkout token, nothing else; it checks out
    # main read-only, installs nothing and runs only ci/update.sh with PART=reader_purge
    sd = (docs.get("site.yml") or ({}, ""))[0]
    if sd:
        sj = sd.get("jobs") or {}
        rp = sj.get("reader_purge") or {}
        res("R4-14", bool(rp), "site.yml: a separate job reader_purge")
        if rp:
            rpt = " ".join(walk_strings(rp))
            sec = set(re.findall(r"secrets\.([A-Z0-9_]+)", rpt))
            res("R4-14", sec == {"CF_KV_PURGE_TOKEN", "CF_KV_NAMESPACE_ID", "CLOUDFLARE_ACCOUNT_ID", "NEXT72H_READ_TOKEN"},
                "site.yml job reader_purge: the KV token and identifiers and the read-only checkout token only (got %s)" % sorted(sec))
            res("R4-14", rp.get("environment") == "reader-purge", "site.yml job reader_purge: environment reader-purge (main only)")
            res("R4-14", rp.get("needs") == "publish" or rp.get("needs") == ["publish"], "site.yml job reader_purge: needs job publish")
            res("R4-14", norm_ws(rp.get("if")) == "${{ !cancelled() && needs.publish.result == 'success' && needs.publish.outputs.readercommit != '' }}",
                "site.yml job reader_purge: only after publish succeeded with a verified commit")
            res("R4-14", rp.get("permissions") == {}, "site.yml job reader_purge: no GITHUB_TOKEN permission")
            st = rp.get("steps") or []
            uses = [x.get("uses", "") for x in st if "uses" in x]
            res("R4-14", [u.split(" ")[0] for u in uses] == ["actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09"],
                "site.yml job reader_purge: the pinned checkout is its only action")
            co = (st[0].get("with") or {}) if st else {}
            res("R4-14", co.get("repository") == PROD_REPO and co.get("ref") == "main" and co.get("token") == "${{ secrets.NEXT72H_READ_TOKEN }}"
                and co.get("persist-credentials") == "false", "site.yml job reader_purge: read-only checkout of next72h main, no credential kept")
            runs = [x for x in st if "run" in x]
            env = (runs[0].get("env") or {}) if len(runs) == 1 else {}
            res("R4-14", len(runs) == 1 and env.get("PART") == "reader_purge" and env.get("READER_COMMIT") == "${{ needs.publish.outputs.readercommit }}"
                and not re.search(r"pip|npm|npx|curl|wget|setup-python", runs[0].get("run", ""))
                and runs[0].get("run", "").rstrip().endswith("bash ci/update.sh"),
                "site.yml job reader_purge: one run step, ci/update.sh PART=reader_purge with publish's verified commit, no install")
            # the KV settings under the names ci/update.sh reads (it sets CF_ACCOUNT_ID from CLOUDFLARE_ACCOUNT_ID);
            # another name reaches the job empty, and the job then has nothing to clear with
            kv_env = {k: v for k, v in env.items() if k not in ("PART", "READER_COMMIT")}
            res("R4-14", kv_env == {"CF_KV_TOKEN": "${{ secrets.CF_KV_PURGE_TOKEN }}", "CF_KV_NAMESPACE_ID": "${{ secrets.CF_KV_NAMESPACE_ID }}",
                                    "CLOUDFLARE_ACCOUNT_ID": "${{ secrets.CLOUDFLARE_ACCOUNT_ID }}"},
                "site.yml job reader_purge: KV settings named as ci/update.sh reads them (got %s)" % sorted(kv_env))
            res("R4-14", (sj.get("publish") or {}).get("outputs", {}).get("readercommit") == "${{ steps.run.outputs.readercommit }}",
                "site.yml job publish: gives the verified commit (readercommit) from its own step")
        for jid, job in sj.items():
            if jid != "reader_purge":
                res("R4-14", "readercommit" not in " ".join(walk_strings(job.get("steps") or [])),
                    "site.yml job %s: does not use the reader commit" % jid)
    # R4-16: the pillow lock job of lockgen.yml holds no secret, locks with hashes and installs only from that lock;
    # its version is the one ci/update.sh pins
    if lg:
        lp = (lg[0].get("jobs") or {}).get("pillow") or {}
        lpt = " ".join(walk_strings(lp))
        res("R4-16", bool(lp) and "secrets." not in lpt and lp.get("permissions") == {"contents": "read"},
            "lockgen.yml: a pillow lock job, no secret, permissions exactly contents: read")
        res("R4-16", "--require-hashes --no-deps --only-binary :all: -r out/build-tools.lock" in lpt and "lock_from_report.py" in lpt,
            "lockgen.yml job pillow: locks with hashes and installs only from the lock")
        res("R4-16", norm_ws(((lg[0].get("env") or {}).get("PILLOW_VERSION"))) == "13.0.0",
            "lockgen.yml: PILLOW_VERSION is the one ci/update.sh pins (13.0.0)")
    # R4-16: Cloudflare KV write is account-wide and includes delete. Only job reader_purge holds a KV write key, under a
    # name that exists only in environment reader-purge (CF_KV_PURGE_TOKEN); the old repository-level CF_KV_TOKEN is
    # named by no workflow (so it can be deleted); the build job holds the KV read-only key and the worker's picture
    # upload key, and no other job holds either
    allsec = {}
    for f, (d, _) in docs.items():
        for jid, job in ((d or {}).get("jobs") or {}).items():
            allsec[(f, jid)] = set(re.findall(r"secrets\.([A-Z0-9_]+)", " ".join(walk_strings(job))))
    for (f, jid), sec in sorted(allsec.items()):
        res("R4-16", "CF_KV_TOKEN" not in sec, "%s job %s: never the old repository-level CF_KV_TOKEN" % (f, jid))
        if (f, jid) != ("site.yml", "reader_purge"):
            res("R4-16", "CF_KV_PURGE_TOKEN" not in sec, "%s job %s: no KV write key (reader_purge only)" % (f, jid))
        if (f, jid) != ("site.yml", "build"):
            res("R4-16", not ({"CF_KV_READ_TOKEN", "IMG_UPLOAD_KEY"} & sec), "%s job %s: no KV read key or picture upload key (build only)" % (f, jid))
    if sd:
        benv = {}
        for st in ((sd.get("jobs") or {}).get("build") or {}).get("steps") or []:
            benv.update(st.get("env") or {})
        res("R4-16", benv.get("CF_KV_READ_TOKEN") == "${{ secrets.CF_KV_READ_TOKEN }}" and benv.get("IMG_UPLOAD_KEY") == "${{ secrets.IMG_UPLOAD_KEY }}",
            "site.yml job build: the KV read-only key and the picture upload key")
        res("R4-16", not ({"CF_KV_TOKEN", "CF_KV_PURGE_TOKEN"} & set(benv)), "site.yml job build: no KV write key under any name")
        res("R4-16", ((sd.get("jobs") or {}).get("build") or {}).get("environment") is None,
            "site.yml job build: no environment (it never holds an environment secret)")
    # R4-13 (decision W4): no production service key reaches a test run. In job make each one is given ONLY as
    # "main ? secret : empty"; no other job of video.yml or tests.yml names them; ci/video.sh refuses them in test mode
    if video:
        vj = vdoc.get("jobs") or {}
        menv = {}
        for st in (vj.get("make") or {}).get("steps") or []:
            menv.update(st.get("env") or {})
        for envn, sec in W4_KEYS.items():
            res("R4-13", norm_ws(menv.get(envn)) == W4_EXPR % sec, "video.yml job make: %s only for main (%s)" % (envn, W4_EXPR % sec))
        mtext = " ".join(walk_strings(vj.get("make") or {}))
        for sec in set(re.findall(r"secrets\.([A-Z0-9_]+)", mtext)):
            allowed = sec in W4_KEYS.values() or sec in ("NEXT72H_READ_TOKEN", "N72T_READ_TOKEN")
            res("R4-13", allowed, "video.yml job make: secret %s is a read token or a W4-gated key" % sec)
        gated = [W4_EXPR % sec for sec in W4_KEYS.values()]
        rest = " ".join(t for t in (norm_ws(x) for x in walk_strings(vj.get("make") or {})) if t not in gated)
        res("R4-13", not re.search(r"secrets\.(%s)\b" % "|".join(W4_KEYS.values()), rest), "video.yml job make: no production service key outside its main-only form")
    tdoc = (docs.get("tests.yml") or ({}, ""))[0]
    if tdoc:
        res("R4-13", not re.search(r"secrets\.(%s)\b" % "|".join(W4_KEYS.values()), " ".join(walk_strings(tdoc))), "tests.yml: no production service key")
    # R4-12: the local-test switches of ci/video.sh (file:// origin, file protocol) are never set by any workflow
    for f, (doc, _) in docs.items():
        res("R4-12", not re.search(r"N72_LOCAL_GIT_TEST|GH_GIT_FILE_PROTOCOL", " ".join(walk_strings(doc)) + " " + " ".join(
            str(k) for _, st in [(0, x) for _, _, _, x in steps_of(doc)] for k in (st.get("env") or {}))),
            "%s: never sets the local-test switches N72_LOCAL_GIT_TEST / GH_GIT_FILE_PROTOCOL" % f)
    # kv check (decision K1, approved): a branch other than main is refused before anything else; next72h main only
    kv = docs.get("kvcheck.yml")
    if kv:
        kj = (kv[0].get("jobs") or {}).get("kvcheck") or {}
        st0 = (kj.get("steps") or [{}])[0]
        res("R4-11", norm_ws(st0.get("run")) == KV_HOLD_RUN and (st0.get("env") or {}) == {"NEXT72H_REF": "${{ inputs.next72h_ref }}"}
            and "uses" not in st0, "kvcheck.yml: its first step refuses a branch other than main (decision K1)")
        res("R4-11", "N72T_WRITE_TOKEN" not in " ".join(walk_strings(kj)) and "secrets.NEXT72H_TOKEN" not in " ".join(walk_strings(kj)),
            "kvcheck.yml: no write token")
    tj = ((docs.get("tests.yml") or ({}, ""))[0].get("jobs") or {}).get("tests") or {}
    if tj:
        tt = " ".join(walk_strings(tj))
        res("R4-11", "N72T_WRITE_TOKEN" not in tt and "secrets.NEXT72H_TOKEN" not in tt, "tests.yml: no write token")
    if video:
        mt = " ".join(walk_strings((vdoc.get("jobs") or {}).get("make") or {}))
        res("R4-11", "N72T_WRITE_TOKEN" not in mt and "secrets.NEXT72H_TOKEN" not in mt, "video.yml job make: no write token")
    return passes, fails


def main(argv):
    wfdir = argv[0] if argv else os.path.join(TOP, ".github", "workflows")
    inventory = argv[1] if len(argv) > 1 else os.path.join(TOP, "ci", "secrets-inventory.tsv")
    passes, fails = check_all(wfdir, inventory)
    for p in passes:
        print("PASS", p)
    for f in fails:
        print("FAIL", f)
    print("checks: %d passed, %d failed" % (len(passes), len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
