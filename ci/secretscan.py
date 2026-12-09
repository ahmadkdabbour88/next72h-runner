#!/usr/bin/env python3
"""ci/secretscan.py - secret scanner for Batch S (design v15: 5.1, 5.3, 5.4, 6.1.3, 17.C5).

Phase 1A: derived forms of secret values, byte matching, critical and warning rules, the result
protocol and path-name scanning. Phase 1B: containers (gzip, bz2, xz, zip, tar, PNG zlib chunks,
git bundle), resource limits counted across all levels, and git object types (blob, commit, tag,
tree) read from `git cat-file --batch` output with every object re-hashed before it is scanned.

Run with python3 -I. Two input modes:

  files mode:    secretscan.py --root DIR --list LISTFILE [--findings FILE]
      LISTFILE  paths relative to DIR, each terminated by NUL (raw bytes).

  objects mode:  secretscan.py --objects BATCHFILE --list LISTFILE [--findings FILE]

  --bundle-base GITDIR (either mode): a git bundle with prerequisites (a thin bundle, as rescue bundles are) is
            indexed with its bases read from GITDIR through alternates; only the bundle's own pack is scanned.
            Without it such a bundle is unscannable (design 5.3).
      BATCHFILE output of `git cat-file --batch` for exactly the listed objects, in list order.
      LISTFILE  records terminated by NUL: "<oid> <type>" or "<oid> <type> <path>" (path = raw
                bytes, used for name scanning and the class P rule; may be absent).

  stdin     secret values, one per line: NAME <TAB> CLASS <TAB> BASE64(value). May be empty.
            Values are never accepted on the command line.
  FILE      private findings log (JSON lines, created new, mode 0600): rule names, locations and
            offsets only. Never a value, never a matched string; a matching path or archive
            member name is written as "<name withheld>".

stdout (protocol 6.1.3): one line per input, in input order:
    #<n>:<id> <type> <clean|hit|unscannable>
  id = git object id (objects mode) or git blob id of the file content (files mode);
  type = blob|commit|tree|tag. Then exactly one last line: SCAN COMPLETE <count>.
Exit 0: every input clean. Exit 1: at least one hit or unscannable. Any other exit code
(2 = bad usage or input, 3 = internal error) comes without the SCAN COMPLETE line and must be
treated by the caller as a protocol breach.
"""
import base64
import binascii
import bz2
import hashlib
import json
import lzma
import os
import re
import resource
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import zipfile
import zlib

# ---- limits (design 5.3 items 3, 17.C5) ----------------------------------------------------
LIMITS = {
    "bytes_out": 2 * 1024 ** 3,     # all decompressed output of the whole run, every level
    "file_out": 256 * 1024 ** 2,    # decompressed output under one top-level input
    "ratio": 100,                   # file_out / size of the top-level input
    "entries": 10000,               # archive members under one top-level input, all levels
    "depth": 4,                     # container nesting
}
CHUNK = 1 << 20          # read size for plain data
DCHUNK = 64 * 1024       # max output of one decompression step (checked before it is counted)
MIN_VALUE_LEN = 8        # shorter secret values are refused (exit 2): too many false hits
MAX_VALUE_LEN = 64 * 1024
MAX_STDIN = 4 * 1024 * 1024       # all secret values together
MAX_LIST = 64 * 1024 * 1024       # the input list file
OVERLAP_PATTERN = 512    # longest regex match we must catch across a chunk boundary
WITHHELD = "<name withheld>"
GIT = "/usr/bin/git"
TYPES = ("blob", "commit", "tree", "tag")
TREE_MODES = {b"100644", b"100755", b"120000", b"40000", b"040000", b"160000"}

# ---- rules (design 5.4; formats calibrated in phase 0) -------------------------------------
_NW = rb"(?<![A-Za-z0-9_])"
CRITICAL = [
    ("pattern:github-classic", rb"%s(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}(?![A-Za-z0-9_])" % _NW),
    ("pattern:github-fine", rb"%sgithub_pat_[A-Za-z0-9_]{70,}" % _NW),
    ("pattern:gitlab", rb"%sgl(?:pat|oas|dt|rt|ptt|ft|soat|cbt|imt|agent)-[A-Za-z0-9_\-]{20,}" % _NW),
    ("pattern:google-api", rb"%sAIza[0-9A-Za-z_\-]{35}(?![0-9A-Za-z_\-])" % _NW),
    ("pattern:anthropic", rb"%ssk-ant-[A-Za-z0-9_\-]{20,}" % _NW),
    ("pattern:openrouter", rb"%ssk-or-v1-[0-9a-f]{64}(?![0-9a-f])" % _NW),
    ("pattern:openai-project", rb"%ssk-proj-[A-Za-z0-9_\-]{20,}" % _NW),
    ("pattern:groq", rb"%sgsk_[A-Za-z0-9]{40,}" % _NW),
    ("pattern:cerebras", rb"%scsk-[A-Za-z0-9]{30,}" % _NW),        # length assumed (phase 0 report)
    ("pattern:tavily", rb"%stvly-[A-Za-z0-9_\-]{20,}" % _NW),        # length assumed (phase 0 report)
    ("pattern:url-userinfo", rb"[A-Za-z][A-Za-z0-9+.\-]{1,15}://[^/\s:@\"'<>\\]{1,64}:[^/\s@\"'<>\\]{1,128}@"),
]
# Warning rules: logged in the findings file only, never change the status (design 5.4).
# "token" alone is NOT a rule: phase 0 measured 100% false positives. Assignment form only.
WARNING = [
    ("warning:token-assignment", rb"(?i)(?<![A-Za-z])token[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-.]{16,}"),
    ("warning:bearer", rb"(?i)(?<![A-Za-z])bearer\s+[A-Za-z0-9_\-.=+/]{16,}"),
    ("warning:key-parameter", rb"[?&](?:api_?)?key=[^&\s\"'<>]{8,}"),
    ("warning:x-auth-key", rb"(?i)x-auth-key"),
]
CRITICAL_RX = [(n, re.compile(p)) for n, p in CRITICAL]
WARNING_RX = [(n, re.compile(p)) for n, p in WARNING]


class Usage(Exception):
    pass


class Unscannable(Exception):
    """A per-input condition that makes the input unscannable (design 5.3). Message = reason slug."""


# ---- derived forms (design 5.3 item 1) ------------------------------------------------------
def _b64_cores(v):
    """Substrings of base64(prefix+v) that depend only on v, for the three alignments,
    in the standard and the URL-safe alphabet."""
    out = []
    for k in (0, 1, 2):
        enc = base64.b64encode(b"\0" * k + v).rstrip(b"=")
        start = -(-8 * k // 6)                      # first char whose 6 bits all come from v
        end = (8 * (k + len(v))) // 6               # chars [start, end) are fully inside v
        core = enc[start:end]
        if len(core) >= MIN_VALUE_LEN:
            out.append(("base64-%d" % k, core))
            alt = core.translate(bytes.maketrans(b"+/", b"-_"))
            if alt != core:
                out.append(("base64url-%d" % k, alt))
    return out


def derived_forms(v):
    """Return [(form, needle)] for one secret value. Needles are distinct."""
    forms = [("text", v)]
    forms += _b64_cores(v)
    forms.append(("url", urllib.parse.quote(v, safe=b"").encode()))
    forms.append(("url-plus", urllib.parse.quote_plus(v, safe=b"").encode()))
    forms.append(("url-all", "".join("%%%02X" % c for c in v).encode()))
    forms.append(("url-all-lower", "".join("%%%02x" % c for c in v).encode()))
    forms.append(("hex", binascii.hexlify(v)))
    forms.append(("hex-upper", binascii.hexlify(v).upper()))
    try:
        s = v.decode("utf-8")
        forms.append(("json", json.dumps(s, ensure_ascii=True)[1:-1].encode()))
        forms.append(("json-utf8", json.dumps(s, ensure_ascii=False)[1:-1].encode("utf-8")))
        forms.append(("json-slash", json.dumps(s, ensure_ascii=True)[1:-1].replace("/", "\\/").encode()))
        forms.append(("utf16le", s.encode("utf-16-le")))
    except UnicodeDecodeError:
        forms.append(("utf16le", b"".join(bytes([c, 0]) for c in v)))
    seen, out = set(), []
    for name, needle in forms:
        if needle and needle not in seen:
            seen.add(needle)
            out.append((name, needle))
    return out


# ---- values from stdin ----------------------------------------------------------------------
_NAME_RX = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_CLASSES = {"W", "S", "I", "P", "C", "U"}   # U = unlisted variable treated as S (2A.3 rule b)


def read_values(stream):
    values = []
    data = stream.read(MAX_STDIN + 1)
    if len(data) > MAX_STDIN:
        raise Usage("stdin larger than %d bytes" % MAX_STDIN)
    for lineno, raw in enumerate(data.split(b"\n"), 1):
        if not raw:
            continue
        parts = raw.split(b"\t")
        if len(parts) != 3:
            raise Usage("stdin line %d: expected NAME<TAB>CLASS<TAB>BASE64" % lineno)
        name, cls = parts[0].decode("ascii", "replace"), parts[1].decode("ascii", "replace")
        if not _NAME_RX.match(name) or cls not in _CLASSES:
            raise Usage("stdin line %d: bad name or class" % lineno)
        try:
            v = base64.b64decode(parts[2], validate=True)
        except (binascii.Error, ValueError):
            raise Usage("stdin line %d (%s): value is not valid base64" % (lineno, name))
        if len(v) < MIN_VALUE_LEN or len(v) > MAX_VALUE_LEN:
            raise Usage("stdin line %d (%s): value length outside %d..%d bytes"
                        % (lineno, name, MIN_VALUE_LEN, MAX_VALUE_LEN))
        values.append((name, cls, v))
    return values


class ValueMatcher:
    """One compiled alternation over every needle of every value."""

    def __init__(self, values):
        self.meta = {}
        needles = []
        for name, cls, v in values:
            for form, needle in derived_forms(v):
                self.meta.setdefault(needle, []).append((name, cls, form))
                needles.append(needle)
        needles = sorted(set(needles), key=len, reverse=True)
        self.longest = max((len(n) for n in needles), default=0)
        self.rx = re.compile(b"|".join(re.escape(n) for n in needles)) if needles else None

    def finditer(self, data):
        if self.rx is None:
            return
        pos = 0
        while True:
            m = self.rx.search(data, pos)
            if not m:
                return
            yield m.start(), m.end(), self.meta[m.group(0)]
            pos = m.start() + 1


# ---- helpers --------------------------------------------------------------------------------
def is_public(relpath):
    return relpath == b"public" or relpath.startswith(b"public/")


def safe_path(relpath):
    """Printable form of a name that matched no rule: UTF-8 kept, invalid bytes and controls as \\xNN."""
    out = []
    for ch in relpath.decode("utf-8", "surrogateescape"):
        o = ord(ch)
        if 0xDC80 <= o <= 0xDCFF:
            out.append("\\x%02x" % (o - 0xDC00))
        elif o < 0x20 or o == 0x7F or ch == "\\":
            out.append("\\x%02x" % o)
        else:
            out.append(ch)
    return "".join(out)


class Budget:
    """Decompression accounting. Checked BEFORE a chunk is counted or passed on."""

    def __init__(self, limits):
        self.limits = limits
        self.bytes_out = 0
        self.reset_input(0)

    def reset_input(self, top_size):
        self.file_out = 0
        self.entries = 0
        self.top_size = max(top_size, 1)

    def take(self, n):
        if self.bytes_out + n > self.limits["bytes_out"]:
            raise Unscannable("limit-run-total-decompressed")
        if self.file_out + n > self.limits["file_out"]:
            raise Unscannable("limit-file-decompressed")
        if self.file_out + n > self.limits["ratio"] * self.top_size:
            raise Unscannable("limit-ratio")
        self.bytes_out += n
        self.file_out += n

    def entry(self):
        if self.entries + 1 > self.limits["entries"]:
            raise Unscannable("limit-entries")
        self.entries += 1


# ---- the scanner ----------------------------------------------------------------------------
class Scanner:
    def __init__(self, values, limits, workdir, bundle_base=None):
        self.bundle_base = bundle_base
        self.vm = ValueMatcher(values)
        self.budget = Budget(limits)
        self.depth_limit = limits["depth"]
        self.work = workdir
        self.findings = []

    # -- byte matching -------------------------------------------------------------------
    def scan_stream(self, fh, ctx, public):
        """Match values and rules over a readable binary stream, chunk by chunk with an overlap.
        Returns (hit, size, head)."""
        overlap = max(self.vm.longest - 1, OVERLAP_PATTERN)
        size, head, tail, tail_off, hit, seen = 0, b"", b"", 0, False, set()
        while True:
            chunk = fh.read(CHUNK_SIZE[0])
            if not chunk:
                break
            if len(head) < 512:
                head += chunk[:512 - len(head)]
            size += len(chunk)
            buf = tail + chunk
            base = tail_off
            for a, b, metas in self.vm.finditer(buf):
                for name, cls, form in metas:
                    if public and cls == "P":
                        continue          # class P is exempt by literal name inside public/ only (2A.3 c)
                    key = ("value:%s/%s" % (name, form), base + a)
                    if key in seen:
                        continue
                    seen.add(key)
                    hit = True
                    self.findings.append({"where": ctx, "rule": key[0], "offset": base + a, "length": b - a})
            for rule, rx in CRITICAL_RX:
                for m in rx.finditer(buf):
                    key = (rule, base + m.start())
                    if key in seen:
                        continue
                    seen.add(key)
                    hit = True
                    self.findings.append({"where": ctx, "rule": rule, "offset": base + m.start(),
                                          "length": m.end() - m.start()})
            for rule, rx in WARNING_RX:
                for m in rx.finditer(buf):
                    key = (rule, base + m.start())
                    if key in seen:
                        continue
                    seen.add(key)
                    self.findings.append({"where": ctx, "rule": rule, "offset": base + m.start(),
                                          "length": m.end() - m.start(), "level": "warning"})
            keep = min(overlap, len(buf))
            tail = buf[len(buf) - keep:] if keep else b""
            tail_off = base + len(buf) - keep
        return hit, size, head

    def scan_name(self, name, public):
        """Path or member names (design 5.3 item 3.5): the whole name and every component, raw bytes."""
        rules = []
        for t in [name] + name.split(b"/"):
            for a, b, metas in self.vm.finditer(t):
                for vname, cls, form in metas:
                    if public and cls == "P":
                        continue
                    rules.append("value:%s/%s" % (vname, form))
            for rule, rx in CRITICAL_RX:
                if rx.search(t):
                    rules.append(rule)
        return sorted(set(rules))

    # -- files on disk (top level or spooled member) -------------------------------------
    def scan_file(self, path, ctx, public, depth):
        """Raw scan of a regular file, then container handling. Returns hit (bool).
        Raises Unscannable."""
        with open(path, "rb") as fh:
            hit, size, head = self.scan_stream(fh, ctx, public)
        kind = detect(head)
        if kind is None:
            return hit
        if depth >= self.depth_limit:
            if hit:
                self.findings.append({"where": ctx, "rule": "unscannable:limit-depth"})
                return True
            raise Unscannable("limit-depth")
        handler = getattr(self, "_c_" + kind.replace("-", "_"))
        try:
            return handler(path, ctx, public, depth + 1) or hit
        except Unscannable as e:
            if not hit:
                raise
            # the raw bytes already hit: keep "hit" (the stronger result) and log why the inside was not read
            self.findings.append({"where": ctx, "rule": "unscannable:%s" % e})
            return True

    def _spool(self, reader, ctx, public, depth, label):
        """Write a decompressed stream to a private temp file through the budget, then scan it."""
        fd, p = tempfile.mkstemp(dir=self.work)
        try:
            with os.fdopen(fd, "wb") as out:
                for chunk in reader:
                    self.budget.take(len(chunk))
                    out.write(chunk)
            return self.scan_file(p, dict(ctx, layer=ctx.get("layer", "") + "/" + label), public, depth)
        finally:
            os.unlink(p)

    # -- stream codecs ---------------------------------------------------------------------
    def _c_gzip(self, path, ctx, public, depth):
        try:
            return self._spool(self._zlib_reader(path, 31), ctx, public, depth, "gzip")
        except (zlib.error, EOFError):
            raise Unscannable("container-gzip-corrupt")

    @staticmethod
    def _zlib_reader(path, wbits):
        with open(path, "rb") as fh:
            d = zlib.decompressobj(wbits)
            data = b""
            while True:
                if not data:
                    data = fh.read(DCHUNK)
                    if not data:
                        if not d.eof:
                            raise Unscannable("truncated-compressed-stream")
                        return
                out = d.decompress(data, DCHUNK)
                data = d.unconsumed_tail
                if out:
                    yield out
                if d.eof:
                    data = d.unused_data + data
                    if not data:
                        data = fh.read(DCHUNK)
                        if not data:
                            return
                    d = zlib.decompressobj(wbits)    # next gzip member

    def _c_bz2(self, path, ctx, public, depth):
        try:
            return self._spool(self._bc_reader(path, bz2.BZ2Decompressor), ctx, public, depth, "bz2")
        except (OSError, EOFError, ValueError):
            raise Unscannable("container-bz2-corrupt")

    def _c_xz(self, path, ctx, public, depth):
        try:
            return self._spool(self._bc_reader(path, lambda: lzma.LZMADecompressor(lzma.FORMAT_XZ)),
                               ctx, public, depth, "xz")
        except (lzma.LZMAError, EOFError, ValueError):
            raise Unscannable("container-xz-corrupt")

    @staticmethod
    def _bc_reader(path, make):
        """bz2 / lzma decompressors: max_length bounded, needs_input aware, multi-stream."""
        with open(path, "rb") as fh:
            d = make()
            data = fh.read(DCHUNK)
            if not data:
                raise Unscannable("truncated-compressed-stream")
            while True:
                out = d.decompress(data, DCHUNK)
                data = b""
                if out:
                    yield out
                if d.eof:
                    rest = d.unused_data or fh.read(DCHUNK)
                    if not rest:
                        return
                    d = make()
                    data = rest
                    continue
                if d.needs_input:
                    data = fh.read(DCHUNK)
                    if not data:
                        raise Unscannable("truncated-compressed-stream")

    def _c_zip(self, path, ctx, public, depth):
        hit = False
        try:
            with zipfile.ZipFile(path) as zf:
                for info in zf.infolist():
                    self.budget.entry()
                    if info.flag_bits & 0x1:
                        raise Unscannable("container-zip-encrypted")
                    name = info.filename.encode("utf-8", "surrogateescape")
                    nrules = self.scan_name(name, public)
                    mctx = dict(ctx, member=WITHHELD if nrules else safe_path(name))
                    for r in nrules:
                        self.findings.append({"where": dict(mctx, part="member-name"), "rule": r})
                        hit = True
                    if info.is_dir():
                        continue
                    if info.file_size > self.budget.limits["file_out"]:
                        raise Unscannable("limit-file-decompressed")   # early reject only, never trusted to accept
                    with zf.open(info) as member:
                        hit = self._spool(_chunks(member), mctx, public, depth, "zip") or hit
        except Unscannable:
            raise
        except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError,
                zlib.error, OSError, EOFError, ValueError, lzma.LZMAError):
            raise Unscannable("container-zip-corrupt-or-unsupported")
        return hit

    def _c_tar(self, path, ctx, public, depth):
        hit = False
        try:
            with tarfile.open(path, mode="r:") as tf:
                while True:
                    m = tf.next()
                    if m is None:
                        break
                    self.budget.entry()
                    name = m.name.encode("utf-8", "surrogateescape")
                    nrules = self.scan_name(name, public)
                    mctx = dict(ctx, member=WITHHELD if nrules else safe_path(name))
                    for r in nrules:
                        self.findings.append({"where": dict(mctx, part="member-name"), "rule": r})
                        hit = True
                    if m.isdir():
                        continue
                    if not m.isfile():
                        raise Unscannable("container-tar-special-member")
                    f = tf.extractfile(m)
                    hit = self._spool(_chunks(f), mctx, public, depth, "tar") or hit
        except Unscannable:
            raise
        except (tarfile.TarError, OSError, EOFError, ValueError):
            raise Unscannable("container-tar-corrupt")
        return hit

    def _c_png(self, path, ctx, public, depth):
        """zTXt, compressed iTXt and iCCP chunks hold zlib data: decompress and scan them."""
        hit = False
        with open(path, "rb") as fh:
            if fh.read(8) != b"\x89PNG\r\n\x1a\n":
                raise Unscannable("container-png-corrupt")
            while True:
                hdr = fh.read(8)
                if not hdr:
                    raise Unscannable("container-png-truncated")     # no IEND
                if len(hdr) < 8:
                    raise Unscannable("container-png-truncated")
                n = int.from_bytes(hdr[:4], "big")
                ctype = hdr[4:]
                if n > 0x7FFFFFFF:
                    raise Unscannable("container-png-corrupt")
                if ctype in (b"zTXt", b"iTXt", b"iCCP"):
                    if n > self.budget.limits["file_out"]:
                        raise Unscannable("limit-file-decompressed")
                    data = _read_exact(fh, n)
                    comp = _png_compressed_part(ctype, data)
                    if comp is not None:
                        fd, p = tempfile.mkstemp(dir=self.work)
                        try:
                            with os.fdopen(fd, "wb") as out:
                                out.write(comp)
                            reader = self._zlib_reader(p, 15)
                            try:
                                hit = self._spool(reader, dict(ctx, chunk=ctype.decode()), public, depth,
                                                  "png-" + ctype.decode()) or hit
                            except zlib.error:
                                raise Unscannable("container-png-zlib-corrupt")
                        finally:
                            os.unlink(p)
                    _read_exact(fh, 4)          # CRC
                else:
                    _skip(fh, n + 4)
                if ctype == b"IEND":
                    return hit

    def _c_git_bundle(self, path, ctx, public, depth):
        """Index the bundle's pack in a private temporary repository and scan every object by
        type. A bundle with prerequisites cannot be indexed alone: unscannable (design 5.3)."""
        with open(path, "rb") as fh:
            first = fh.readline(200)
            fmt = "sha1"
            if first == b"# v3 git bundle\n":
                while True:
                    ln = fh.readline(4096)
                    if not ln.startswith(b"@"):
                        break
                    if ln.startswith(b"@object-format="):
                        fmt = ln.split(b"=", 1)[1].strip().decode("ascii", "replace")
                        if fmt not in ("sha1", "sha256"):
                            raise Unscannable("container-bundle-unknown-format")
                    elif not ln.startswith(b"@filter="):
                        pass
                    if ln.startswith(b"@filter="):
                        raise Unscannable("container-bundle-filtered")
            elif first == b"# v2 git bundle\n":
                ln = fh.readline(4096)
            else:
                raise Unscannable("container-bundle-corrupt")
            prereq = False
            while ln not in (b"\n", b""):
                if ln.startswith(b"-"):
                    if not self.bundle_base:
                        raise Unscannable("container-bundle-has-prerequisites")
                    prereq = True
                if not ln.endswith(b"\n"):
                    raise Unscannable("container-bundle-corrupt")
                ln = fh.readline(4096)
            if ln != b"\n":
                raise Unscannable("container-bundle-corrupt")
            pack_off = fh.tell()
        repo = tempfile.mkdtemp(dir=self.work)
        try:
            _run_git(["init", "-q", "--bare", "--object-format=" + fmt, repo], repo)
            args = ["-C", repo, "index-pack", "--stdin", "--strict"]
            if prereq:
                # a thin bundle (rescue bundles are): its bases come from the repository given with --bundle-base,
                # read through alternates; only the objects of the bundle's own pack are scanned
                with open(os.path.join(repo, "objects", "info", "alternates"), "w") as al:
                    al.write(os.path.join(self.bundle_base, "objects") + "\n")
                args.append("--fix-thin")
            with open(path, "rb") as fh:
                fh.seek(pack_off)
                rc = _run_git(args, repo, stdin=fh)
            if rc != 0:
                raise Unscannable("container-bundle-pack-corrupt")
            return self._scan_repo_objects(repo, ctx, public, depth, own_pack_only=prereq)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def _scan_repo_objects(self, repo, ctx, public, depth, own_pack_only=False):
        out_path = os.path.join(repo, "batch.out")
        if own_pack_only:
            # the ids in the pack index (the bundle's objects plus the bases --fix-thin appended), not the alternates
            ids_path = os.path.join(repo, "ids.txt")
            packdir = os.path.join(repo, "objects", "pack")
            idx = [f for f in os.listdir(packdir) if f.endswith(".idx")]
            if len(idx) != 1:
                raise Unscannable("container-bundle-read-failed")
            with open(os.path.join(packdir, idx[0]), "rb") as src, open(ids_path, "wb") as ids:
                rc = _run_git(["-C", repo, "show-index"], repo, stdin=src, stdout=ids)
            if rc != 0:
                raise Unscannable("container-bundle-read-failed")
            with open(ids_path, "rb") as fh:
                lines = [ln.split()[1] for ln in fh.read(self.budget.limits["file_out"]).splitlines() if ln.strip()]
            with open(ids_path, "wb") as fh:
                fh.write(b"".join(x + b"\n" for x in lines))
            with open(ids_path, "rb") as src, open(out_path, "wb") as out:
                rc = _run_git(["-C", repo, "cat-file", "--batch"], repo, stdin=src, stdout=out)
        else:
            with open(out_path, "wb") as out:
                rc = _run_git(["-C", repo, "cat-file", "--batch-all-objects", "--batch", "--unordered"], repo,
                              stdout=out)
        if rc != 0:
            raise Unscannable("container-bundle-read-failed")
        hit = False
        with open(out_path, "rb") as fh:
            while True:
                hdr = fh.readline(200)
                if not hdr:
                    break
                parts = hdr.split()
                if len(parts) != 3 or parts[1].decode("ascii", "replace") not in TYPES:
                    raise Unscannable("container-bundle-read-failed")
                oid, typ, size = parts[0].decode(), parts[1].decode(), int(parts[2])
                self.budget.entry()
                self.budget.take(size)
                hit = self.scan_object_stream(fh, oid, typ, size, dict(ctx, object=oid), public, depth,
                                              verify=True) or hit
                if fh.read(1) != b"\n":
                    raise Unscannable("container-bundle-read-failed")
        return hit

    # -- git objects -----------------------------------------------------------------------
    def scan_object_stream(self, fh, oid, typ, size, ctx, public, depth, verify=True):
        """Spool one object (exact size), verify its id, then scan it by type."""
        algo = hashlib.sha1 if len(oid) == 40 else hashlib.sha256
        h = algo(b"%s %d\0" % (typ.encode(), size))
        fd, p = tempfile.mkstemp(dir=self.work)
        try:
            with os.fdopen(fd, "wb") as out:
                left = size
                while left:
                    c = fh.read(min(CHUNK, left))
                    if not c:
                        raise Unscannable("object-truncated")
                    h.update(c)
                    out.write(c)
                    left -= len(c)
            if verify and h.hexdigest() != oid:
                raise Unscannable("object-id-mismatch")
            if typ == "blob":
                return self.scan_file(p, ctx, public, depth)
            hit = self.scan_file_raw_only(p, ctx, public)
            if typ == "tree":
                hit = self._scan_tree(p, len(oid) // 2, ctx, public) or hit
            return hit
        finally:
            os.unlink(p)

    def scan_file_raw_only(self, path, ctx, public):
        with open(path, "rb") as fh:
            hit, _, _ = self.scan_stream(fh, ctx, public)
        return hit

    def _scan_tree(self, path, oidlen, ctx, public):
        """Entry names are path names (3.5); modes from a closed set; gitlink: name only (17.E6)."""
        with open(path, "rb") as fh:
            data = fh.read(self.budget.limits["file_out"] + 1)
        if len(data) > self.budget.limits["file_out"]:
            raise Unscannable("limit-file-decompressed")
        hit, i = False, 0
        while i < len(data):
            sp = data.find(b" ", i)
            nul = data.find(b"\0", sp + 1) if sp >= 0 else -1
            if sp < 0 or nul < 0 or nul + 1 + oidlen > len(data):
                raise Unscannable("tree-corrupt")
            mode, name = data[i:sp], data[sp + 1:nul]
            if mode not in TREE_MODES:
                raise Unscannable("tree-unknown-mode")
            rules = self.scan_name(name, public)
            for r in rules:
                hit = True
                self.findings.append({"where": dict(ctx, part="tree-entry-name", entry=WITHHELD), "rule": r})
            i = nul + 1 + oidlen
        return hit


# ---- small helpers --------------------------------------------------------------------------
def _chunks(f):
    while True:
        c = f.read(DCHUNK)
        if not c:
            return
        yield c


def _read_exact(fh, n):
    out = []
    while n:
        c = fh.read(min(n, CHUNK))
        if not c:
            raise Unscannable("container-png-truncated")
        out.append(c)
        n -= len(c)
    return b"".join(out)


def _skip(fh, n):
    while n:
        c = fh.read(min(n, CHUNK))
        if not c:
            raise Unscannable("container-png-truncated")
        n -= len(c)


def _png_compressed_part(ctype, data):
    if ctype in (b"zTXt", b"iCCP"):
        k = data.find(b"\0")
        if k < 0 or k + 2 > len(data) or data[k + 1] != 0:
            raise Unscannable("container-png-corrupt")
        return data[k + 2:]
    # iTXt: keyword \0 compflag method lang \0 translated \0 text
    k = data.find(b"\0")
    if k < 0 or k + 3 > len(data):
        raise Unscannable("container-png-corrupt")
    compflag, method = data[k + 1], data[k + 2]
    rest = data[k + 3:]
    a = rest.find(b"\0")
    b = rest.find(b"\0", a + 1) if a >= 0 else -1
    if a < 0 or b < 0:
        raise Unscannable("container-png-corrupt")
    if compflag == 0:
        return None          # plain text: already covered by the raw scan
    if method != 0:
        raise Unscannable("container-png-corrupt")
    return rest[b + 1:]


def detect(head):
    if head.startswith(b"\x1f\x8b"):
        return "gzip"
    if head.startswith(b"BZh") and len(head) >= 4 and head[3:4] in b"123456789":
        return "bz2"
    if head.startswith(b"\xfd7zXZ\x00"):
        return "xz"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return "zip"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"# v2 git bundle\n") or head.startswith(b"# v3 git bundle\n"):
        return "git-bundle"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "tar"
    return None


def _limit_child():
    resource.setrlimit(resource.RLIMIT_CPU, (300, 300))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024 ** 3, 1024 ** 3))
    resource.setrlimit(resource.RLIMIT_AS, (4 * 1024 ** 3, 4 * 1024 ** 3))


def _run_git(args, home, stdin=None, stdout=None):
    """The only place that starts a process: git, absolute path, fixed arguments, clean
    environment, no system or global configuration, resource limits."""
    if not os.path.isfile(GIT):
        raise Unscannable("git-unavailable")
    env = {"PATH": "/usr/bin:/bin", "HOME": home, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        p = subprocess.run([GIT] + args, stdin=stdin if stdin is not None else subprocess.DEVNULL,
                           stdout=stdout if stdout is not None else subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, env=env, timeout=600, preexec_fn=_limit_child)
    except subprocess.TimeoutExpired:
        raise Unscannable("git-timeout")
    return p.returncode


CHUNK_SIZE = [CHUNK]


# ---- inputs ---------------------------------------------------------------------------------
def parent_is_symlink(root_fd, relpath):
    cur = b""
    for p in relpath.split(b"/")[:-1]:
        cur = p if not cur else cur + b"/" + p
        try:
            st = os.stat(cur, dir_fd=root_fd, follow_symlinks=False)
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return True
    return False


def bad_relpath(relpath):
    return (relpath == b"" or relpath.startswith(b"/") or b"\0" in relpath
            or any(p in (b"", b".", b"..") for p in relpath.split(b"/")))


def scan_files_mode(sc, root, inputs):
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    lines, bad = [], False
    try:
        for i, rel in enumerate(inputs, 1):
            public = is_public(rel)
            nrules = sc.scan_name(rel, public)
            ctx = {"input": i, "path": WITHHELD if nrules else safe_path(rel)}
            for r in nrules:
                sc.findings.append({"where": dict(ctx, part="name"), "rule": r})
            status, blob = "clean", "0" * 40
            try:
                if bad_relpath(rel):
                    raise Unscannable("bad-path")
                if parent_is_symlink(root_fd, rel):
                    raise Unscannable("parent-not-a-directory")
                try:
                    fd = os.open(rel, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=root_fd)
                except OSError:
                    raise Unscannable("open-failed")
                spool_fd, spool = tempfile.mkstemp(dir=sc.work)
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode):
                        raise Unscannable("not-a-regular-file")
                    # copy once through the hash into a private spool: every later pass reads the copy,
                    # so the file cannot change between hashing and scanning
                    h = hashlib.sha1(b"blob %d\0" % st.st_size)
                    n = 0
                    with os.fdopen(fd, "rb", closefd=False) as src, os.fdopen(spool_fd, "wb") as dst:
                        while True:
                            c = src.read(CHUNK)
                            if not c:
                                break
                            n += len(c)
                            h.update(c)
                            dst.write(c)
                    if n != st.st_size:
                        raise Unscannable("size-changed-while-reading")
                    blob = h.hexdigest()
                    sc.budget.reset_input(n)
                    hit = sc.scan_file(spool, dict(ctx, part="content"), public, 0)
                    status = "hit" if hit else "clean"
                finally:
                    os.close(fd)
                    os.unlink(spool)
            except Unscannable as e:
                sc.findings.append({"where": ctx, "rule": "unscannable:%s" % e})
                status = "unscannable"
            except OSError:
                sc.findings.append({"where": ctx, "rule": "unscannable:read-failed"})
                status = "unscannable"
            if nrules and status == "clean":
                status = "hit"
            bad = bad or status != "clean"
            lines.append("#%d:%s blob %s" % (i, blob, status))
    finally:
        os.close(root_fd)
    return lines, bad


_OID_RX = re.compile(rb"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def parse_object_list(raw):
    out = []
    for rec in raw.split(b"\0")[:-1]:
        parts = rec.split(b" ", 2)
        if len(parts) < 2 or not _OID_RX.match(parts[0]) or parts[1].decode("ascii", "replace") not in TYPES:
            raise Usage("objects list: each record must be '<oid> <type>[ <path>]'")
        path = parts[2] if len(parts) == 3 else None
        out.append((parts[0].decode(), parts[1].decode(), path))
    return out


def scan_objects_mode(sc, batch_path, items):
    lines, bad = [], False
    with open(batch_path, "rb") as fh:
        for i, (oid, typ, path) in enumerate(items, 1):
            public = path is not None and is_public(path)
            nrules = sc.scan_name(path, public) if path else []
            ctx = {"input": i, "object": oid}
            if path is not None:
                ctx["path"] = WITHHELD if nrules else safe_path(path)
            for r in nrules:
                sc.findings.append({"where": dict(ctx, part="name"), "rule": r})
            status = "clean"
            hdr = fh.readline(200)
            parts = hdr.split()
            if len(parts) == 2 and parts[1] == b"missing" and parts[0].decode("ascii", "replace") == oid:
                sc.findings.append({"where": ctx, "rule": "unscannable:object-missing"})
                status = "unscannable"
            elif len(parts) != 3 or parts[0].decode("ascii", "replace") != oid or not parts[2].isdigit():
                raise Usage("objects batch does not match the list at record %d" % i)
            else:
                btyp, size = parts[1].decode("ascii", "replace"), int(parts[2])
                if btyp != typ:
                    # the object exists with another type: read it away, report unscannable
                    _skip_exact(fh, size)
                    sc.findings.append({"where": ctx, "rule": "unscannable:object-type-mismatch"})
                    status = "unscannable"
                else:
                    sc.budget.reset_input(size)
                    try:
                        hit = sc.scan_object_stream(fh, oid, typ, size, dict(ctx, part="content"), public, 0)
                        status = "hit" if hit else "clean"
                    except Unscannable as e:
                        sc.findings.append({"where": ctx, "rule": "unscannable:%s" % e})
                        status = "unscannable"
                        if str(e) == "object-truncated":
                            raise Usage("objects batch truncated at record %d" % i)
                if fh.read(1) != b"\n":
                    raise Usage("objects batch framing broken at record %d" % i)
            if nrules and status == "clean":
                status = "hit"
            bad = bad or status != "clean"
            lines.append("#%d:%s %s %s" % (i, oid, typ, status))
        if fh.read(1):
            raise Usage("objects batch has more records than the list")
    return lines, bad


def _skip_exact(fh, n):
    while n:
        c = fh.read(min(n, CHUNK))
        if not c:
            raise Usage("objects batch truncated")
        n -= len(c)


# ---- main -----------------------------------------------------------------------------------
_TEST_LIMIT_KEYS = set(LIMITS)


def main(argv):
    args = {"--root": None, "--objects": None, "--list": None, "--findings": None, "--chunk-size": None,
            "--test-limits": None, "--bundle-base": None}
    it = iter(argv)
    for a in it:
        if a not in args or args[a] is not None:
            raise Usage("unknown or repeated argument")
        try:
            args[a] = next(it)
        except StopIteration:
            raise Usage("missing value for %s" % a)
    if not args["--list"] or (args["--root"] is None) == (args["--objects"] is None):
        raise Usage("--list and exactly one of --root or --objects are required")
    if args["--chunk-size"] is not None:          # test hook only; still must be sane
        if not args["--chunk-size"].isdigit() or int(args["--chunk-size"]) < 64:
            raise Usage("--chunk-size must be a number >= 64")
        CHUNK_SIZE[0] = int(args["--chunk-size"])
    limits = dict(LIMITS)
    if args["--test-limits"] is not None:         # test hook only: may LOWER limits, never raise them
        for kv in args["--test-limits"].split(","):
            k, _, v = kv.partition("=")
            if k not in _TEST_LIMIT_KEYS or not v.isdigit() or int(v) > LIMITS[k] or int(v) < 1:
                raise Usage("--test-limits: only lowering known limits is allowed")
            limits[k] = int(v)
    values = read_values(sys.stdin.buffer)
    with open(args["--list"], "rb") as fh:
        raw = fh.read(MAX_LIST + 1)
    if len(raw) > MAX_LIST:
        raise Usage("list larger than %d bytes" % MAX_LIST)
    if raw and not raw.endswith(b"\0"):
        raise Usage("list must be NUL-terminated")
    work = tempfile.mkdtemp(prefix="secretscan-")
    os.chmod(work, 0o700)
    try:
        base = args["--bundle-base"]
        if base is not None and not os.path.isdir(os.path.join(base, "objects")):
            raise Usage("--bundle-base must be a git directory (with objects/)")
        sc = Scanner(values, limits, work, os.path.abspath(base) if base else None)
        if args["--root"] is not None:
            inputs = raw.split(b"\0")[:-1] if raw else []
            lines, bad = scan_files_mode(sc, args["--root"], inputs)
        else:
            inputs = parse_object_list(raw) if raw else []
            lines, bad = scan_objects_mode(sc, args["--objects"], inputs)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if args["--findings"]:
        fd = os.open(args["--findings"], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for f in sc.findings:
                fh.write(json.dumps(f, ensure_ascii=True, sort_keys=True) + "\n")
    sys.stdout.write("\n".join(lines + ["SCAN COMPLETE %d" % len(inputs)]) + "\n")
    sys.stdout.flush()
    return 1 if bad else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Usage as e:
        sys.stderr.write("secretscan: usage error: %s\n" % e)
        sys.exit(2)
    except SystemExit:
        raise
    except BaseException as e:   # never print a traceback: it could carry data
        sys.stderr.write("secretscan: internal error: %s\n" % type(e).__name__)
        sys.exit(3)
