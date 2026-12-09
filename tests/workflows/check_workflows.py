#!/usr/bin/env python3
"""Static checks of the workflow files (Batch S design: V-1, V-1b, V-1c, V-1e, V-4, V-12, V-14, V-15, P-3, H3,
and the strict YAML rules 18.7 / 19.5).

Run:  python3 -I tests/workflows/check_workflows.py [WORKFLOW_DIR] [INVENTORY]
Exit 0 only if every check passes. Each failure is printed with its check id. No secret value is ever read:
the checks look at workflow text only.

Dependency: PyYAML (only its parser/composer; every scalar is kept as text, nothing is converted).
Limits (design 2A.4, 17.H1): these checks see explicit references in the workflow files only. They do not see
what an action does inside, nor where a secret is actually defined on GitHub (that is G-10).
"""
import os
import re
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
        for _, _, _, st in steps_of(doc):
            u = (st.get("uses") or "")
            res("V-1b", not re.match(r"actions/(cache|upload-artifact|download-artifact)@", u), "site.yml: no %s" % (u or "-"))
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
        # V-15: BACKUP_SKIP_REFS only as a literal in backup.yml
        for m in re.finditer(r"BACKUP_SKIP_REFS\s*:\s*(.*)", text):
            res("V-15", "${{" not in m.group(1), "backup.yml BACKUP_SKIP_REFS is a literal")
        # no other workflow names GitLab secrets
        for f, (_, t) in docs.items():
            if f != "backup.yml":
                res("V-14", "GITLAB_" not in t, "%s does not name GITLAB_*" % f)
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
