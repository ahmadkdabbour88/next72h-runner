#!/usr/bin/python3 -I -S
"""R4-9: the model and voice files the video job uses, pinned and checked (standard library only).

An exact copy of this file is ci/fetchmodels.py in next72h and in next72h-runner.

    fetchmodels.py fetch  --manifest ci/video-models.tsv --root DIR --hf-home DIR
    fetchmodels.py verify --manifest ci/video-models.tsv --root DIR --hf-home DIR
    fetchmodels.py pin    --spec ci/video-models.spec --out video-models.tsv      (lockgen only, no secret)

The manifest (tab separated, '#' comments) has one row per file:

    kind  repo  revision  path  dest  sha256  bytes

  kind      hf   : a Hugging Face model file, placed in the offline cache HF_HOME/hub (the library finds it there with
                   HF_HUB_OFFLINE=1 and never downloads)
            file : a file placed at DEST, a path relative to --root under media/voices/
  repo      owner/name on huggingface.co
  revision  the 40-hex commit: the URL is https://huggingface.co/REPO/resolve/REVISION/PATH, so the bytes cannot
            change under the same row
  sha256    64 hex, bytes: the exact size

fetch refuses the whole manifest before downloading anything if a row is not complete (a "-" left by hand, a branch
name instead of a commit, a path with "..", a destination outside media/voices/). A file whose size or SHA-256 differs
is deleted and the run stops (exit 1): no file that was not checked is ever left where the video scripts look.
verify checks the placed files again (right before the scripts run). Nothing here reads a secret.
"""
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
import urllib.request

HOST = "https://huggingface.co"
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}\Z")
PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
MAX_BYTES = 2 << 30
CHUNK = 1 << 20


class Bad(Exception):
    pass


def _rel_ok(p):
    parts = p.split("/")
    return 0 < len(p) <= 400 and all(PART.match(x) and x not in (".", "..") for x in parts)


def parse_manifest(path):
    rows, seen = [], set()
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        raise Bad("manifest not readable")
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        f = line.split("\t")
        if len(f) != 7:
            raise Bad("line %d: 7 tab-separated fields expected" % n)
        kind, repo, rev, rpath, dest, sha, size = f
        if kind not in ("hf", "file"):
            raise Bad("line %d: kind must be hf or file" % n)
        if not REPO.match(repo):
            raise Bad("line %d: repo is not owner/name" % n)
        if not HEX40.match(rev):
            raise Bad("line %d: revision is not a 40-hex commit (not pinned)" % n)
        if not _rel_ok(rpath):
            raise Bad("line %d: path is not a plain relative path" % n)
        if kind == "file":
            if not (_rel_ok(dest) and dest.startswith("media/voices/")):
                raise Bad("line %d: dest must be a plain path under media/voices/" % n)
        elif dest != "-":
            raise Bad("line %d: an hf row has dest -" % n)
        if not HEX64.match(sha):
            raise Bad("line %d: sha256 is not 64 hex (not pinned)" % n)
        if not size.isdigit() or not (0 < int(size) <= MAX_BYTES):
            raise Bad("line %d: bytes is not a size" % n)
        key = (kind, repo, rpath) if kind == "hf" else (kind, dest)
        if key in seen:
            raise Bad("line %d: the same file twice" % n)
        seen.add(key)
        rows.append({"kind": kind, "repo": repo, "rev": rev, "path": rpath, "dest": dest, "sha": sha,
                     "bytes": int(size)})
    if not rows:
        raise Bad("manifest has no file")
    revs = {}
    for r in rows:
        if r["kind"] == "hf" and revs.setdefault(r["repo"], r["rev"]) != r["rev"]:
            raise Bad("repo %s pinned to two revisions" % r["repo"])
    return rows


def url_of(r):
    return "%s/%s/resolve/%s/%s" % (HOST, r["repo"], r["rev"], urllib.parse.quote(r["path"]))


def target(r, root, hf_home):
    if r["kind"] == "file":
        return os.path.join(root, r["dest"])
    owner, name = r["repo"].split("/")
    return os.path.join(hf_home, "hub", "models--%s--%s" % (owner, name), "snapshots", r["rev"], r["path"])


def _no_links(path, stop):
    """No symbolic link on the way from STOP down to PATH (a link could send the write elsewhere)."""
    p = os.path.abspath(path)
    stop = os.path.abspath(stop)
    while p != stop and p.startswith(stop + os.sep):
        if os.path.islink(p):
            raise Bad("a symbolic link on the way to %s" % os.path.relpath(path, stop))
        p = os.path.dirname(p)


def sha_of(path):
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


def download(url, dst, limit, opener=None):
    opener = opener or urllib.request.urlopen
    req = urllib.request.Request(url, headers={"User-Agent": "next72h-video/1"})
    n = 0
    with opener(req, timeout=120) as resp, open(dst, "wb") as out:
        for b in iter(lambda: resp.read(CHUNK), b""):
            n += len(b)
            if n > limit:
                raise Bad("larger than pinned")
            out.write(b)
    return n


def place(r, root, hf_home, opener=None):
    dst = target(r, root, hf_home)
    base = root if r["kind"] == "file" else hf_home
    _no_links(dst, base)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    _no_links(dst, base)
    if os.path.lexists(dst):
        if os.path.islink(dst) or not os.path.isfile(dst):
            raise Bad("%s exists and is not a plain file" % r["path"])
        if sha_of(dst) == (r["sha"], r["bytes"]):
            return "kept"
        os.unlink(dst)                                   # a stale or changed file is never kept
    fd, tmp = tempfile.mkstemp(prefix=".dl-", dir=os.path.dirname(dst))
    os.close(fd)
    try:
        try:
            download(url_of(r), tmp, r["bytes"], opener)
        except Bad:
            raise
        except Exception as e:
            raise Bad("download failed for %s (%s)" % (r["path"], type(e).__name__))
        got = sha_of(tmp)
        if got != (r["sha"], r["bytes"]):
            raise Bad("SHA-256 or size differs for %s: refused" % r["path"])
        os.chmod(tmp, 0o444)
        os.replace(tmp, dst)
        tmp = None
        return "fetched"
    finally:
        if tmp and os.path.lexists(tmp):
            os.unlink(tmp)


def write_refs(rows, hf_home):
    for repo, rev in sorted({(r["repo"], r["rev"]) for r in rows if r["kind"] == "hf"}):
        owner, name = repo.split("/")
        d = os.path.join(hf_home, "hub", "models--%s--%s" % (owner, name), "refs")
        _no_links(os.path.join(d, "main"), hf_home)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "main")
        if os.path.lexists(p):
            os.unlink(p)
        with open(p, "w") as f:
            f.write(rev)


def fetch(manifest, root, hf_home, opener=None):
    rows = parse_manifest(manifest)                      # all rows checked before the first download
    os.makedirs(hf_home, exist_ok=True)
    for r in rows:
        try:
            state = place(r, root, hf_home, opener)
        except Bad:
            dst = target(r, root, hf_home)
            if os.path.isfile(dst) and not os.path.islink(dst) and sha_of(dst) != (r["sha"], r["bytes"]):
                os.unlink(dst)
            raise
        print("%s %s" % (state, r["path"]))
    write_refs(rows, hf_home)
    return len(rows)


def verify(manifest, root, hf_home):
    rows = parse_manifest(manifest)
    for r in rows:
        dst = target(r, root, hf_home)
        _no_links(dst, root if r["kind"] == "file" else hf_home)
        if not os.path.isfile(dst) or os.path.islink(dst):
            raise Bad("missing: %s" % r["path"])
        if sha_of(dst) != (r["sha"], r["bytes"]):
            raise Bad("changed since it was checked: %s" % r["path"])
    for repo, rev in {(r["repo"], r["rev"]) for r in rows if r["kind"] == "hf"}:
        owner, name = repo.split("/")
        p = os.path.join(hf_home, "hub", "models--%s--%s" % (owner, name), "refs", "main")
        try:
            with open(p) as fh:
                ok = fh.read().strip() == rev
        except OSError:
            ok = False
        if not ok:
            raise Bad("offline cache does not point at the pinned revision of %s" % repo)
    return len(rows)


# ---- lockgen only: resolve the spec to commits, download, hash ----------------------------------------------------------
def _get_json(url, opener):
    req = urllib.request.Request(url, headers={"User-Agent": "next72h-lockgen/1"})
    with (opener or urllib.request.urlopen)(req, timeout=60) as r:
        return json.loads(r.read(16 << 20).decode("utf-8"))


def pin(spec, out, opener=None):
    """SPEC lines: 'hf REPO PATTERN' (files of the repo matching PATTERN go to the offline cache) or
    'file REPO PATH DEST'. Each repo is pinned to the commit its main branch has now."""
    rows, revs, work = [], {}, tempfile.mkdtemp(prefix="pin-")
    try:
        with open(spec, encoding="utf-8") as fh:
            spec_lines = fh.read().splitlines()
        for n, line in enumerate(spec_lines, 1):
            f = line.split()
            if not f or f[0].startswith("#"):
                continue
            kind, repo = f[0], f[1] if len(f) > 1 else ""
            if kind not in ("hf", "file") or not REPO.match(repo) or len(f) != (3 if kind == "hf" else 4):
                raise Bad("spec line %d not understood" % n)
            if repo not in revs:
                info = _get_json("%s/api/models/%s" % (HOST, repo), opener)
                sha = info.get("sha", "")
                if not HEX40.match(sha):
                    raise Bad("no commit for %s" % repo)
                names = [s.get("rfilename", "") for s in info.get("siblings") or []]
                revs[repo] = (sha, names)
            sha, names = revs[repo]
            paths = sorted(p for p in names if fnmatch.fnmatchcase(p, f[2])) if kind == "hf" else [f[2]]
            if not paths or (kind == "file" and f[2] not in names):
                raise Bad("spec line %d matches no file in %s" % (n, repo))
            for p in paths:
                r = {"kind": kind, "repo": repo, "rev": sha, "path": p, "dest": f[3] if kind == "file" else "-"}
                tmp = os.path.join(work, "x")
                download(url_of(r), tmp, MAX_BYTES, opener)
                h, size = sha_of(tmp)
                os.unlink(tmp)
                rows.append("\t".join((kind, repo, sha, p, r["dest"], h, str(size))))
        text = "# made by lockgen (fetchmodels.py pin); review before committing to next72h ci/video-models.tsv\n" \
               "# kind\trepo\trevision\tpath\tdest\tsha256\tbytes\n" + "\n".join(rows) + "\n"
        with open(out, "w", encoding="utf-8") as fo:
            fo.write(text)
        parse_manifest(out)                              # what was written is a valid manifest
        return len(rows)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv):
    if not argv or argv[0] not in ("fetch", "verify", "pin"):
        raise Bad("usage: fetchmodels.py fetch|verify|pin ...")
    args, it = {}, iter(argv[1:])
    for a in it:
        if a not in ("--manifest", "--root", "--hf-home", "--spec", "--out") or a in args:
            raise Bad("unknown or repeated argument")
        args[a] = next(it, None)
        if args[a] is None:
            raise Bad("missing value")
    if argv[0] == "pin":
        n = pin(args["--spec"], args["--out"])
    else:
        need = {"--manifest", "--root", "--hf-home"}
        if set(args) != need:
            raise Bad("needs --manifest --root --hf-home")
        n = (fetch if argv[0] == "fetch" else verify)(args["--manifest"], args["--root"], args["--hf-home"])
    print("%s: %d file(s) pinned and checked" % (argv[0], n))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Bad as e:
        sys.stderr.write("fetchmodels: STOPPED: %s\n" % e)
        sys.exit(1)
    except BaseException as e:
        if isinstance(e, SystemExit):
            raise
        sys.stderr.write("fetchmodels: STOPPED: internal error %s\n" % type(e).__name__)
        sys.exit(3)
