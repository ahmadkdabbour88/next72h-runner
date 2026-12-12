#!/usr/bin/env python3
"""ci/artifact.py - the encrypted, authenticated hand-over from job build to job land (S1b, design 3.3 and 17.B).

Run with python3 -I -S. Standard library only, plus /usr/bin/openssl for AES-256-CTR.

    artifact.py keygen --key-out FILE                      (prints the public key, base64 of 32 bytes)
    artifact.py pack   --root DIR --out FILE  --run-id N --attempt N --orig SHA --tree SHA --repo OWNER/NAME
                       --label L --sign-key FILE [--max-bytes N] [--kind K]
    artifact.py unpack --in FILE  --dest DIR  --run-id N --attempt N --orig SHA --tree SHA --repo OWNER/NAME
                       --label L --sign-pub B64 [--max-bytes N] [--max-files N] [--kind K]
                       [--transport-eph B64 --transport-attempt N] [--current-attempt N]
    artifact.py tpub   --run-id N --attempt N --repo OWNER/NAME          (R4-9: job prep, holds the key)

R4-10 (review of R4-9): --attempt is the attempt of the run in which the PRODUCING job ran (its own job output), not
the attempt of the consumer: after "Re-run failed jobs" the jobs that are not re-run keep their outputs and their
artifacts, so the consumer may be in a later attempt than the producer. --transport-attempt is the attempt in which job
prep ran (its output). Both are checked: 1 <= transport attempt <= producer attempt <= --current-attempt (the
consumer's GITHUB_RUN_ATTEMPT). The header still binds the producer's exact attempt and the hand-over key still binds
prep's attempt, run and repository: nothing that was bound before is unbound.

R4-7 (review 2026-12-09, item 4): who MAKES an artifact and who may CHECK it are separated by an Ed25519 signature.
The producing job runs keygen once (a new key pair for that job only, made by /usr/bin/openssl, the private key in a
private file that is deleted after pack), signs what it packs, and hands the public key to the jobs that consume the
artifact as a JOB OUTPUT. GitHub writes a job's outputs from that job only: no other job of the run can change them,
so a consumer that verifies with needs.<producer>.outputs.<pub> accepts only what that one job signed. The shared
ARTIFACT_KEY (or VIDEO_ARTIFACT_KEY) now only keeps the content private (artifacts of a public repository can be
downloaded) and adds the HMAC: a job that holds it can read an artifact, but can no longer make one that is accepted.

--kind site (default: build -> land, folders data/ public/ meta/) or video (S4b: make -> push of video.yml, folders
out/ logb/ clog/ state/ meta/). Each kind has its own magic and its own HKDF labels, so an artifact of one kind is
refused as the other (bad-magic, and its tag could not match either).

The key is ARTIFACT_KEY in this process's environment (base64 of at least 32 random bytes). It is never taken from
argv, never written to a file, and never given to openssl on its command line: openssl reads a per-artifact
passphrase from an inherited pipe (-pass fd:N). (This resolves the argv conflict of design 19.8 / D10.)

pack: a tar.gz of the top-level folders data/, public/ and meta/ of DIR (regular files and folders only; anything
else, or anything outside those folders, refuses the pack), with meta/manifest.json (sha256 and size of every file).

Format version 2 (R4-7; big-endian, fixed):
    0   8  magic        b"N72ART\\0\\1" (site), b"N72VID\\0\\1" (video), b"N72LOG\\0\\1" (log)
    8   2  version      2 (version 1, without signature, is refused)
    10  8  run_id       uint64  (GITHUB_RUN_ID)
    18  2  run_attempt  uint16  (GITHUB_RUN_ATTEMPT)
    20  20 orig         raw SHA-1 of the commit the producing job worked from
    40  20 tree         raw SHA-1 of that commit's tree
    60  32 repo         SHA-256 of the repository the run belongs to ("owner/name", GITHUB_REPOSITORY)
    92  16 label        which hand-over this is (ASCII, NUL padded): e.g. site, log-publish, log-deploy, video
    108 16 nonce        16 bytes from os.urandom, new for every artifact
    124 8  ct_len       uint64
    132 .. ciphertext   AES-256-CTR (openssl), key and IV from a passphrase = HKDF(key, salt=nonce, info=ENC_INFO)
    ..  32 tag          HMAC-SHA256(k_mac, bytes[0 : 132 + ct_len]), k_mac = HKDF(key, salt=zeros, info=MAC_INFO)
    ..  64 signature    Ed25519 over SIG_PREFIX + SHA-256(every byte before it), by the producing job's key

unpack checks, in this order, and stops at the first failure (exit 1, one fixed reason on stderr, nothing extracted):
total length, magic, version, signature (with the public key the caller got from the producer's job output, before
anything else is read from the content), tag (hmac.compare_digest, before ANY decryption), run_id, run_attempt, orig,
tree, repo, label; then
decrypts into a private temporary folder, checks every tar member (only data/ public/ meta/, regular files and
folders, no absolute path, no "..", no links, no devices, no git metadata name (.git*), no control character or
non-UTF-8 or over-long name, no execute/setuid/setgid/sticky bit, size limits per file and in total, a count limit), extracts with the standard
library's "data" filter, and compares every file with meta/manifest.json (no file missing, none extra).
Exit 2: usage. Exit 3: internal error. Nothing is ever printed about the key or the content.
"""
import base64
import gzip
import hashlib
import hmac
import io
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile

MAGIC = b"N72ART\0\1"
VERSION = 2
HDR = struct.Struct(">8sHQH20s20s32s16s16sQ")   # 132 bytes
assert HDR.size == 132
TAG_LEN = 32
SIG_LEN = 64
SIG_PREFIX = b"n72-artifact v2 ed25519\0"
ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")   # DER prefix of an Ed25519 public key (RFC 8410)
LABEL_LEN = 16
ENC_INFO = b"n72-artifact v1 enc aes-256-ctr"
MAC_INFO = b"n72-artifact v1 mac hmac-sha256"
ALLOWED_TOP = ("data", "public", "meta")
KINDS = {   # kind: (magic, enc info, mac info, allowed top-level folders)
    "site": (MAGIC, ENC_INFO, MAC_INFO, ALLOWED_TOP),
    "video": (b"N72VID\0\1", b"n72-artifact v1 video enc aes-256-ctr", b"n72-artifact v1 video mac hmac-sha256",
              ("out", "logb", "clog", "state", "meta")),
    # R4-6: the private log of one job of site.yml (publish, deploy) handed to job record, which saves the run's log.
    # Its own magic and keys: a log hand-over can never be taken for the site's output, nor the other way round.
    "log": (b"N72LOG\0\1", b"n72-artifact v1 log enc aes-256-ctr", b"n72-artifact v1 log mac hmac-sha256", ("meta",)),
}
OPENSSL = "/usr/bin/openssl"
DEFAULT_MAX_BYTES = 1 << 30                # 1 GiB of ciphertext / of extracted content
DEFAULT_MAX_FILES = 200000
DEFAULT_MAX_FILE_BYTES = 100 << 20         # one file (GitHub refuses larger; video.sh splits at 90 MiB)
MAX_NAME_BYTES, MAX_PATH_BYTES = 255, 1024
CHUNK = 1 << 20


class Refused(Exception):
    """A check failed: the artifact (or the folder to pack) is refused. Message = fixed reason slug."""


class Usage(Exception):
    pass


# ---- keys ------------------------------------------------------------------------------------------
def hkdf(ikm, salt, info, length=32):
    """RFC 5869 HKDF-SHA256."""
    prk = hmac.new(salt if salt else b"\0" * 32, ikm, hashlib.sha256).digest()
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def master_key(environ=None):
    env = os.environ if environ is None else environ
    raw = env.get("ARTIFACT_KEY", "")
    try:
        k = base64.b64decode(raw.strip(), validate=True)
    except Exception:
        raise Refused("key-not-base64")
    if len(k) < 32:
        raise Refused("key-too-short")
    return k


def enc_pass(key, nonce, kind="site"):
    """The per-artifact passphrase openssl turns into the AES key and counter (PBKDF2, 1 round, no salt)."""
    return hkdf(key, nonce, KINDS[kind][1]).hex().encode()


def mac_key(key, kind="site"):
    return hkdf(key, b"\0" * 32, KINDS[kind][2])


def _openssl(decrypt, passphrase, src, dst):
    r, w = os.pipe()
    try:
        os.write(w, passphrase)
    finally:
        os.close(w)
    try:
        args = [OPENSSL, "enc", "-d" if decrypt else "-e", "-aes-256-ctr", "-pbkdf2", "-iter", "1", "-md", "sha256",
                "-nosalt", "-pass", "fd:%d" % r]
        p = subprocess.run(args, stdin=src, stdout=dst, stderr=subprocess.DEVNULL, pass_fds=(r,),
                           env={"PATH": "/usr/bin:/bin"})
    finally:
        os.close(r)
    if p.returncode != 0:
        raise Refused("cipher-failed")


# ---- R4-7: Ed25519, through /usr/bin/openssl (standard library only on our side) --------------------------------------
def _ossl(args, stdin=None):
    p = subprocess.run([OPENSSL] + args, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       env={"PATH": "/usr/bin:/bin"})
    return p.returncode, p.stdout


def keygen(key_out):
    """A new Ed25519 key pair: the private key into KEY_OUT (created new, mode 0600), the public key returned (base64)."""
    if os.path.lexists(key_out):
        raise Refused("key-file-exists")
    fd = os.open(key_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    rc, _ = _ossl(["genpkey", "-algorithm", "ed25519", "-out", key_out])
    if rc != 0:
        raise Refused("keygen-failed")
    return base64.b64encode(public_key(key_out)).decode()


def public_key(key_file):
    rc, der = _ossl(["pkey", "-in", key_file, "-pubout", "-outform", "DER"])
    if rc != 0 or len(der) != len(ED25519_SPKI) + 32 or not der.startswith(ED25519_SPKI):
        raise Refused("sign-key-not-ed25519")
    return der[len(ED25519_SPKI):]


def parse_pub(b64):
    try:
        raw = base64.b64decode((b64 or "").strip(), validate=True)
    except Exception:
        raise Refused("sign-pub-not-base64")
    if len(raw) != 32:
        raise Refused("sign-pub-bad-length")
    return raw


def _sign(key_file, digest):
    work = tempfile.mkdtemp(prefix="sig-")
    try:
        m = os.path.join(work, "m")
        with open(m, "wb") as f:
            f.write(SIG_PREFIX + digest)
        rc, sig = _ossl(["pkeyutl", "-sign", "-inkey", key_file, "-rawin", "-in", m])
        if rc != 0 or len(sig) != SIG_LEN:
            raise Refused("sign-failed")
        return sig
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _verify(pub_raw, digest, sig):
    work = tempfile.mkdtemp(prefix="sig-")
    try:
        k, m, s_ = (os.path.join(work, n) for n in ("k.der", "m", "s"))
        with open(k, "wb") as f:
            f.write(ED25519_SPKI + pub_raw)
        with open(m, "wb") as f:
            f.write(SIG_PREFIX + digest)
        with open(s_, "wb") as f:
            f.write(sig)
        rc, _ = _ossl(["pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", k, "-rawin", "-in", m, "-sigfile", s_])
        return rc == 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---- R4-9: the video hand-over key for one run (X25519 through /usr/bin/openssl) -------------------------------------
# Job make runs third-party libraries (torch, kokoro, piper...). Any secret the job references can be read from the
# runner's memory by such code, so job make must NOT hold VIDEO_ARTIFACT_KEY. Instead job prep (stdlib only, holds the
# key) publishes a public key derived from the key, this run and attempt and this repository; job make encrypts to it
# with a key pair of its own made for this run (its public half: output ephpub); jobs push and upload, which hold the
# key, work the same hand-over key out again. A key stolen in job make opens this one hand-over only.
X25519_SPKI = bytes.fromhex("302a300506032b656e032100")
X25519_PKCS8 = bytes.fromhex("302e020100300506032b656e04220420")
T_PRIV_INFO = b"n72 transport v1 x25519 private"
T_KEY_INFO = b"n72 transport v1 hand-over key"


def _t_priv(environ, run_id, attempt, repo):
    if not (0 <= int(run_id) < 2 ** 64 and 0 <= int(attempt) < 2 ** 16):
        raise Refused("transport-bad-run")
    info = T_PRIV_INFO + struct.pack(">QH", int(run_id), int(attempt))
    return hkdf(master_key(environ), repo_hash(repo), info)


def _t_pub_of(priv_raw, work):
    k = os.path.join(work, "p.der")
    with open(k, "wb") as f:
        f.write(X25519_PKCS8 + priv_raw)
    rc, der = _ossl(["pkey", "-inform", "DER", "-in", k, "-pubout", "-outform", "DER"])
    if rc != 0 or len(der) != len(X25519_SPKI) + 32 or not der.startswith(X25519_SPKI):
        raise Refused("transport-key-failed")
    return der[len(X25519_SPKI):]


def _t_derive(priv_raw, peer_raw, work):
    k, pk = os.path.join(work, "k.der"), os.path.join(work, "peer.der")
    with open(k, "wb") as f:
        f.write(X25519_PKCS8 + priv_raw)
    with open(pk, "wb") as f:
        f.write(X25519_SPKI + peer_raw)
    rc, shared = _ossl(["pkeyutl", "-derive", "-keyform", "DER", "-inkey", k, "-peerform", "DER", "-peerkey", pk])
    if rc != 0 or len(shared) != 32 or shared == b"\0" * 32:
        raise Refused("transport-derive-failed")
    return shared


def _t_parse(b64):
    try:
        raw = base64.b64decode((b64 or "").strip(), validate=True)
    except Exception:
        raise Refused("transport-pub-not-base64")
    if len(raw) != 32:
        raise Refused("transport-pub-bad-length")
    return raw


def transport_pub(environ, run_id, attempt, repo):
    """The public key job make encrypts to (base64), from the key, this run and attempt and this repository."""
    work = tempfile.mkdtemp(prefix="tp-")
    try:
        return base64.b64encode(_t_pub_of(_t_priv(environ, run_id, attempt, repo), work)).decode()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def transport_send(peer_b64):
    """Job make: a key pair for this hand-over only. Returns (its public half in base64, the hand-over key)."""
    peer = _t_parse(peer_b64)
    work = tempfile.mkdtemp(prefix="ts-")
    try:
        eph = os.urandom(32)
        eph_pub = _t_pub_of(eph, work)
        shared = _t_derive(eph, peer, work)
        return base64.b64encode(eph_pub).decode(), hkdf(shared, eph_pub + peer, T_KEY_INFO)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def transport_key(environ, run_id, attempt, repo, eph_b64):
    """Jobs push and upload: the hand-over key again, from the key and job make's public half."""
    eph_pub = _t_parse(eph_b64)
    work = tempfile.mkdtemp(prefix="tr-")
    try:
        priv = _t_priv(environ, run_id, attempt, repo)
        mine = _t_pub_of(priv, work)
        return hkdf(_t_derive(priv, eph_pub, work), eph_pub + mine, T_KEY_INFO)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def check_attempts(attempt, transport_attempt=None, current_attempt=None):
    """R4-10: 1 <= prep's attempt <= the producer's attempt <= the consumer's attempt (any given)."""
    if not (1 <= attempt < 2 ** 16):
        raise Refused("bad-attempt")
    if transport_attempt is not None and not (1 <= transport_attempt <= attempt):
        raise Refused("transport-attempt-out-of-order")
    if current_attempt is not None and not (attempt <= current_attempt < 2 ** 16):
        raise Refused("attempt-from-the-future")


def out_digest(folder):
    """R4-10: one SHA-256 over the files of a result folder (sorted "sha256 size path" lines). Job push shows it with
    every file's SHA-256 (the person who approves the upload compares it with what they watched on the branch); job
    upload refuses a hand-over whose result folder gives another digest."""
    lines = []
    for dp, dns, fns in os.walk(folder):
        dns.sort()
        for n in sorted(fns):
            p = os.path.join(dp, n)
            if os.path.islink(p) or not os.path.isfile(p):
                raise Refused("digest-not-a-regular-file")
            lines.append("%s %d %s\n" % (_sha256_file(p), os.path.getsize(p), os.path.relpath(p, folder)))
    lines.sort(key=lambda x: x.split(" ", 2)[2])
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest(), lines


def _key_env(k):
    return {"ARTIFACT_KEY": base64.b64encode(k).decode()}


def repo_hash(repo):
    if not repo or len(repo) > 200 or repo.count("/") != 1:
        raise Usage("--repo must be owner/name")
    return hashlib.sha256(repo.encode("utf-8")).digest()


def label_bytes(label):
    if not label or len(label) > LABEL_LEN or not all(c.isascii() and (c.isalnum() or c in "-_.") for c in label):
        raise Usage("--label must be 1-16 of [A-Za-z0-9._-]")
    return label.encode("ascii").ljust(LABEL_LEN, b"\0")


# ---- names: one rule for pack and unpack (R4 review) --------------------------------------------------
# R4-8 (item 4): the characters git itself ignores when it compares a name with ".git" (core.protectHFS/NTFS)
_IGNORED = dict.fromkeys(map(ord, "\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
                              "\u206a\u206b\u206c\u206d\u206e\u206f\ufeff"))


def _name_problem(parts):
    """None, or the reason a path (its components) is never handed over. Besides "..", links and the like (checked
    elsewhere): control characters (a newline in a name splits the line-based lists git and the checks read), names
    that are not valid UTF-8, over-long names, and the git names that are dangerous wherever they are:
      .git   (any letter case, trailing dots or spaces, NTFS alternate streams ".git::$...", the 8.3 name "git~1",
              ignorable Unicode characters inside it): a planted repository or configuration (hooks, fsmonitor);
      .gitmodules: submodules.
    R4-8: other names that begin with ".git" are ordinary files and folders and are handed over: .gitignore,
    .gitattributes, .gitkeep, .github, .gitlab-ci.yml ... The two that change how git treats the files around them
    (.gitattributes, .gitignore) are not taken from the artifact by the job that commits: ci/update.sh (land_pin)
    replaces them with main's copy or drops them, and ci/video.sh (push_dir) drops them."""
    for p in parts:
        try:
            b = p.encode("utf-8")
        except UnicodeEncodeError:
            return "bad-member-name"
        if len(b) > MAX_NAME_BYTES or any(c < 0x20 or c == 0x7F for c in b):
            return "bad-member-name"
        low = p.translate(_IGNORED).lower().split(":", 1)[0].rstrip(". ")
        if low in (".git", "git~1"):
            return "git-folder"
        if low == ".gitmodules":
            return "git-metadata"
    if len("/".join(parts).encode("utf-8", "surrogateescape")) > MAX_PATH_BYTES:
        return "bad-member-name"
    return None


# ---- pack ------------------------------------------------------------------------------------------
def _walk_checked(root, kind="site"):
    """Every regular file under the allowed top folders, as relative paths; refuses anything else."""
    files = []
    for top in sorted(os.listdir(root)):
        p = os.path.join(root, top)
        st = os.lstat(p)
        if top not in KINDS[kind][3]:
            raise Refused("pack-unexpected-top-level")
        if not stat.S_ISDIR(st.st_mode):
            raise Refused("pack-top-not-a-folder")
        for dp, dns, fns in os.walk(p, followlinks=False):
            for n in dns + fns:
                q = os.path.join(dp, n)
                why = _name_problem(os.path.relpath(q, root).split(os.sep))
                if why:
                    raise Refused("pack-" + why)
                st_q = os.lstat(q)
                m = st_q.st_mode
                if stat.S_ISDIR(m):
                    continue
                if not stat.S_ISREG(m):
                    raise Refused("pack-not-a-regular-file")
                if st_q.st_size > DEFAULT_MAX_FILE_BYTES:
                    raise Refused("pack-file-too-large")
                files.append(os.path.relpath(q, root))
    return sorted(files)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def pack(root, out, run_id, attempt, orig, max_bytes, environ=None, kind="site", tree=None, repo=None, label=None,
         sign_key=None):
    key = master_key(environ)
    if not sign_key:
        raise Usage("pack needs --sign-key")
    public_key(sign_key)                         # an Ed25519 private key, or refused before anything is made
    rh, lb = repo_hash(repo), label_bytes(label)
    os.makedirs(os.path.join(root, "meta"), exist_ok=True)
    man_path = os.path.join(root, "meta", "manifest.json")
    if os.path.lexists(man_path):
        os.remove(man_path)
    files = _walk_checked(root, kind)
    manifest = {"version": 1, "files": {f: {"sha256": _sha256_file(os.path.join(root, f)),
                                            "size": os.path.getsize(os.path.join(root, f))} for f in files}}
    with open(man_path, "w") as f:
        json.dump(manifest, f, sort_keys=True)
    work = tempfile.mkdtemp(prefix="art-")
    try:
        plain = os.path.join(work, "p.tgz")
        with tarfile.open(plain, "w:gz", format=tarfile.PAX_FORMAT) as t:
            for f in files + ["meta/manifest.json"]:
                ti = t.gettarinfo(os.path.join(root, f), arcname=f)
                ti.uid = ti.gid = 0
                ti.uname = ti.gname = ""
                ti.mode = 0o644                      # no execute or special bit is ever handed over (land refuses them)
                with open(os.path.join(root, f), "rb") as fh:
                    t.addfile(ti, fh)
        if os.path.getsize(plain) > max_bytes:
            raise Refused("pack-too-large")
        nonce = os.urandom(16)
        ct = os.path.join(work, "c.bin")
        with open(plain, "rb") as src, open(ct, "wb") as dst:
            _openssl(False, enc_pass(key, nonce, kind), src, dst)
        ct_len = os.path.getsize(ct)
        header = HDR.pack(KINDS[kind][0], VERSION, run_id, attempt, bytes.fromhex(orig), bytes.fromhex(tree), rh, lb,
                          nonce, ct_len)
        mac = hmac.new(mac_key(key, kind), header, hashlib.sha256)
        whole = hashlib.sha256(header)
        tmp_out = out + ".part"
        with open(ct, "rb") as src, open(tmp_out, "wb") as dst:
            dst.write(header)
            for b in iter(lambda: src.read(CHUNK), b""):
                mac.update(b)
                whole.update(b)
                dst.write(b)
            tag = mac.digest()
            whole.update(tag)
            dst.write(tag)
            dst.write(_sign(sign_key, whole.digest()))
        os.replace(tmp_out, out)
        return len(files)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---- unpack ----------------------------------------------------------------------------------------
def _check_member(ti, max_files, count, total, max_bytes, kind="site", max_file_bytes=DEFAULT_MAX_FILE_BYTES):
    name = ti.name
    if count > max_files:
        raise Refused("too-many-files")
    if name.startswith("/") or "\\" in name or "\0" in name:
        raise Refused("bad-member-path")
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise Refused("bad-member-path")
    if parts[0] not in KINDS[kind][3]:
        raise Refused("member-outside-allowed-folders")
    why = _name_problem(parts)                 # a planted repository (.git), git metadata, control characters
    if why:
        raise Refused("member-" + why)
    if ti.issym() or ti.islnk():
        raise Refused("member-is-a-link")
    if not (ti.isreg() or ti.isdir()):
        raise Refused("member-not-a-regular-file")
    if ti.mode & (0o7000 | (0o111 if ti.isreg() else 0)):   # setuid/setgid/sticky anywhere; execute on a file
        raise Refused("member-special-mode")
    if ti.isreg() and ti.size > max_file_bytes:
        raise Refused("file-too-large")
    if total + max(ti.size, 0) > max_bytes:
        raise Refused("content-too-large")
    return total + max(ti.size, 0)


def unpack(src_path, dest, run_id, attempt, orig, max_bytes, max_files, environ=None, kind="site",
           max_file_bytes=DEFAULT_MAX_FILE_BYTES, tree=None, repo=None, label=None, sign_pub=None):
    key = master_key(environ)
    pub = parse_pub(sign_pub)
    rh, lb = repo_hash(repo), label_bytes(label)
    work = tempfile.mkdtemp(prefix="art-")
    try:
        return _unpack_copy(src_path, work, dest, run_id, attempt, orig, max_bytes, max_files, key, pub, rh, lb, kind,
                            max_file_bytes, tree)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _private_copy(src_path, dst, limit):
    """R4-10: the artifact is read from its download place ONCE, into this process's private folder; every check and
    the decryption then use that copy, so the bytes decrypted are the bytes verified."""
    n = 0
    with open(src_path, "rb") as f, open(dst, "wb") as out:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            n += len(b)
            if n > limit:
                raise Refused("length-mismatch")
            out.write(b)
    return n


def _valid_manifest(m):
    """R4-10: {"files": {relative path: {"sha256": 64 hex, "size": int >= 0}}}, nothing else accepted."""
    if not isinstance(m, dict) or not isinstance(m.get("files"), dict):
        return None
    for rel, v in m["files"].items():
        if not (isinstance(rel, str) and isinstance(v, dict) and set(v) == {"sha256", "size"}
                and isinstance(v["size"], int) and not isinstance(v["size"], bool) and v["size"] >= 0
                and isinstance(v["sha256"], str) and len(v["sha256"]) == 64
                and all(c in "0123456789abcdef" for c in v["sha256"])):
            return None
    return m["files"]


def _unpack_copy(src_path, work, dest, run_id, attempt, orig, max_bytes, max_files, key, pub, rh, lb, kind,
                 max_file_bytes, tree):
    copy = os.path.join(work, "in.bin")
    size = _private_copy(src_path, copy, max_bytes + HDR.size + TAG_LEN + SIG_LEN)
    with open(copy, "rb") as f:
        head = f.read(HDR.size)
        if len(head) < 10:
            raise Refused("too-short")
        if head[:8] != KINDS[kind][0]:
            raise Refused("bad-magic")
        if struct.unpack(">H", head[8:10])[0] != VERSION:
            raise Refused("bad-version")             # version 1 (no signature) included
        if len(head) != HDR.size:
            raise Refused("too-short")
        magic, version, r_id, r_att, r_orig, r_tree, r_repo, r_label, nonce, ct_len = HDR.unpack(head)
        if ct_len > max_bytes or size != HDR.size + ct_len + TAG_LEN + SIG_LEN:
            raise Refused("length-mismatch")
        mac = hmac.new(mac_key(key, kind), head, hashlib.sha256)
        whole = hashlib.sha256(head)
        left = ct_len
        while left:
            b = f.read(min(CHUNK, left))
            if not b:
                raise Refused("length-mismatch")
            mac.update(b)
            whole.update(b)
            left -= len(b)
        tag = f.read(TAG_LEN)
        whole.update(tag)
        sig = f.read(SIG_LEN)
    if len(sig) != SIG_LEN or not _verify(pub, whole.digest(), sig):   # first: only the producing job could sign it
        raise Refused("bad-signature")
    if not hmac.compare_digest(mac.digest(), tag):          # before any decryption
        raise Refused("bad-tag")
    if r_id != run_id:
        raise Refused("other-run")
    if r_att != attempt:
        raise Refused("other-attempt")
    if r_orig != bytes.fromhex(orig):
        raise Refused("other-commit")
    if r_tree != bytes.fromhex(tree):
        raise Refused("other-tree")
    if not hmac.compare_digest(r_repo, rh):
        raise Refused("other-repository")
    if r_label != lb:
        raise Refused("other-label")
    if True:   # R4-10: the private copy (verified above) is the one decrypted
        plain = os.path.join(work, "p.tgz")
        with open(copy, "rb") as f, open(plain, "wb") as out:
            f.seek(HDR.size)
            # the ciphertext only (the tag is not part of it), exactly ct_len bytes
            ctf = os.path.join(work, "c.bin")
            with open(ctf, "wb") as c:
                left = ct_len
                while left:
                    b = f.read(min(CHUNK, left))
                    if not b:                         # R4-10: a short read stops (never loops)
                        raise Refused("length-mismatch")
                    c.write(b)
                    left -= len(b)
            with open(ctf, "rb") as c:
                _openssl(True, enc_pass(key, nonce, kind), c, out)
        stage = os.path.join(work, "x")
        os.mkdir(stage)
        try:
            t = tarfile.open(plain, "r:gz")
        except (tarfile.TarError, OSError, EOFError):
            raise Refused("not-a-tar")
        with t:
            count, total, members = 0, 0, []
            try:
                for ti in t:
                    count += 1
                    total = _check_member(ti, max_files, count, total, max_bytes, kind, max_file_bytes)
                    members.append(ti)
            except (tarfile.TarError, EOFError, gzip.BadGzipFile, OSError):
                raise Refused("not-a-tar")
            try:
                t.extractall(stage, members=members, filter="data")
            except (tarfile.TarError, OSError):
                raise Refused("extract-failed")
        man_p = os.path.join(stage, "meta", "manifest.json")
        try:
            with open(man_p) as mf:
                raw_manifest = json.load(mf)
        except Exception:
            raise Refused("no-manifest")
        manifest = _valid_manifest(raw_manifest)
        if manifest is None:
            raise Refused("bad-manifest")
        found = set()
        for dp, dns, fns in os.walk(stage):
            for n in fns:
                q = os.path.relpath(os.path.join(dp, n), stage)
                if q != "meta/manifest.json":
                    found.add(q)
        if found != set(manifest):
            raise Refused("manifest-file-list-differs")
        for rel, m in manifest.items():
            p = os.path.join(stage, rel)
            if os.path.getsize(p) != m["size"] or _sha256_file(p) != m["sha256"]:
                raise Refused("manifest-hash-differs")
        if os.path.lexists(dest):
            raise Refused("destination-exists")
        shutil.move(stage, dest)
        return len(manifest)


def main(argv):
    if not argv or argv[0] not in ("pack", "unpack", "keygen", "tpub", "digest"):
        raise Usage("pack, unpack, keygen, tpub or digest")
    if argv[0] == "digest":                # R4-10: digest --dir DIR [--list]  (the list: one line per file)
        if len(argv) not in (3, 4) or argv[1] != "--dir" or (len(argv) == 4 and argv[3] != "--list"):
            raise Usage("digest --dir DIR [--list]")
        d, lines = out_digest(argv[2])
        if len(argv) == 4:
            sys.stdout.write("".join(lines))
        print(d)
        return 0
    if argv[0] == "keygen":
        if len(argv) != 3 or argv[1] != "--key-out":
            raise Usage("keygen --key-out FILE")
        print(keygen(argv[2]))
        return 0
    cmd, args = argv[0], {}
    known = {"--root", "--out", "--in", "--dest", "--run-id", "--attempt", "--orig", "--max-bytes", "--max-files",
             "--max-file-bytes", "--kind", "--tree", "--repo", "--label", "--sign-key", "--sign-pub",
             "--transport-to", "--eph-out", "--transport-eph", "--transport-attempt", "--current-attempt"}
    it = iter(argv[1:])
    for a in it:
        if a not in known or a in args:
            raise Usage("unknown or repeated argument")
        try:
            args[a] = next(it)
        except StopIteration:
            raise Usage("missing value")
    if cmd == "tpub":                     # R4-9: job prep (holds the key): the public key job make encrypts to
        if set(args) != {"--run-id", "--attempt", "--repo"}:
            raise Usage("tpub --run-id N --attempt N --repo OWNER/NAME")
        try:
            run_id, attempt = int(args["--run-id"]), int(args["--attempt"])
        except ValueError:
            raise Usage("bad --run-id / --attempt")
        print(transport_pub(None, run_id, attempt, args["--repo"]))
        return 0
    try:
        run_id, attempt = int(args["--run-id"]), int(args["--attempt"])
        orig, tree = args["--orig"], args["--tree"]
        bytes.fromhex(orig)
        bytes.fromhex(tree)
        if len(orig) != 40 or len(tree) != 40 or not (0 <= run_id < 2 ** 64) or not (0 <= attempt < 2 ** 16):
            raise ValueError
        max_bytes = int(args.get("--max-bytes", DEFAULT_MAX_BYTES))
        max_files = int(args.get("--max-files", DEFAULT_MAX_FILES))
        max_file_bytes = int(args.get("--max-file-bytes", DEFAULT_MAX_FILE_BYTES))
    except (KeyError, ValueError):
        raise Usage("bad or missing --run-id / --attempt / --orig / --tree / limits")
    kind = args.get("--kind", "site")
    if kind not in KINDS:
        raise Usage("--kind must be site, video or log")
    if cmd == "pack":
        if "--root" not in args or "--out" not in args:
            raise Usage("pack needs --root and --out")
        env = None
        if "--transport-attempt" in args or "--current-attempt" in args:
            raise Usage("--transport-attempt / --current-attempt are for unpack")
        if "--transport-to" in args or "--eph-out" in args:     # R4-9: job make, which must not hold the key
            if "--transport-to" not in args or "--eph-out" not in args:
                raise Usage("--transport-to needs --eph-out")
            if os.environ.get("ARTIFACT_KEY"):
                raise Refused("key-and-transport")
            if os.path.lexists(args["--eph-out"]):
                raise Refused("eph-file-exists")
            eph, k = transport_send(args["--transport-to"])
            env = _key_env(k)
        elif "--transport-eph" in args:
            raise Usage("--transport-eph is for unpack")
        n = pack(args["--root"], args["--out"], run_id, attempt, orig, max_bytes, environ=env, kind=kind, tree=tree,
                 repo=args.get("--repo"), label=args.get("--label"), sign_key=args.get("--sign-key"))
        if env is not None:
            fd = os.open(args["--eph-out"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, "w") as f:
                f.write(eph + "\n")
    else:
        if "--in" not in args or "--dest" not in args:
            raise Usage("unpack needs --in and --dest")
        env = None
        if "--transport-to" in args or "--eph-out" in args:
            raise Usage("--transport-to is for pack")
        cur = None
        if "--current-attempt" in args:                         # R4-10: never an attempt later than the consumer's
            try:
                cur = int(args["--current-attempt"])
            except ValueError:
                raise Usage("bad --current-attempt")
        if ("--transport-eph" in args) != ("--transport-attempt" in args):
            raise Usage("--transport-eph and --transport-attempt go together")
        if "--transport-eph" in args:                           # R4-9: the hand-over key from job make's public half
            try:
                t_att = int(args["--transport-attempt"])
            except ValueError:
                raise Usage("bad --transport-attempt")
            check_attempts(attempt, t_att, cur)                 # R4-10: prep's attempt, the producer's, the consumer's
            env = _key_env(transport_key(None, run_id, t_att, args.get("--repo"), args["--transport-eph"]))
        else:
            check_attempts(attempt, None, cur)
        n = unpack(args["--in"], args["--dest"], run_id, attempt, orig, max_bytes, max_files, environ=env, kind=kind,
                   max_file_bytes=max_file_bytes, tree=tree, repo=args.get("--repo"), label=args.get("--label"),
                   sign_pub=args.get("--sign-pub"))
    print("%s: %d file(s)" % (cmd, n))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Refused as e:
        sys.stderr.write("artifact: REFUSED: %s\n" % e)
        sys.exit(1)
    except Usage as e:
        sys.stderr.write("artifact: usage: %s\n" % e)
        sys.exit(2)
    except SystemExit:
        raise
    except BaseException as e:            # no traceback: it could carry content
        sys.stderr.write("artifact: internal error %s\n" % type(e).__name__)
        sys.exit(3)
