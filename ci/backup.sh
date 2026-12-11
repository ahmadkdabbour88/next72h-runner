#!/usr/bin/env bash
# Weekly backup of the private repository next72h to GitLab (called by .github/workflows/backup.yml).
#
# What it guarantees:
#   * main is never force-pushed. A fast-forward updates GitLab's main; anything else (main was rewritten on GitHub)
#     leaves GitLab's main exactly as it was, keeps GitHub's new main under diverged/main-<date>-<sha> and fails.
#   * every run tags GitHub's main as backup/main/<date> (backup/main/<date>-2, -3 … if that name is already taken by
#     another commit). An existing tag is never moved or replaced.
#   * only branches the code itself rebuilds with a force push (REPLACEABLE below) are replaced on GitLab, and only
#     if GitLab still has what was read a moment before (lease). Every other branch is pushed without force.
#   * nothing is ever deleted on GitLab: no --mirror, no --prune, no delete refspecs.
#   * a branch, tag or main that is not on GitLab afterwards (read back) makes the run fail and is named.
#   * tokens travel only in GIT_CONFIG_* environment variables of the git command that needs them: never in a URL,
#     never on a command line, never in a git config file. Checked at the end, as archive.yml does.
set -u

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)            # ci/ of this repository (secretscan.py lives here)
SRC_URL="${SRC_URL:-https://github.com/ahmadkdabbour88/next72h.git}"
DST_URL="${DST_URL:-https://gitlab.com/${GITLAB_REPO:-}.git}"
DATE="${BACKUP_DATE:-$(date -u +%Y-%m-%d)}"
# The local copy lives in a NEW directory made by this run (mktemp) inside a temporary base directory: RUNNER_TEMP on
# GitHub, /tmp otherwise, or BACKUP_TMPDIR when given. Nothing outside that one new directory is ever removed.
WORK=""
# Branches the code rebuilds as ONE fresh commit (no parent) made by next72h-bot <bot@next72h.com> and force-pushes on
# GitHub, so their new state can never be a fast-forward of the old one (evidence, all in next72h):
#   ci-log         ci/video.sh push_dir, the private video log ("log <mode>")
#   ci-log-update  ci/update.sh, the private site log ("update log <run>"), --force-with-lease
#   shorts-log     ci/video.sh push_dir, the upload list of the shorts ("shorts log", "shorts log: uploads")
#   shorts-out     ci/video.sh push_dir, the video files of the default mode
#   out-<name>     ci/video.sh push_dir: branch_name() builds it from dispatch inputs, and safe_branch() allows only
#                  out-[A-Za-z0-9._-]{1,120}; the set of names is open, so the NAME alone proves nothing (R4-7, item 3)
#   media-out      media.yml ("media output");  ai-trial  ai-image-test.yml ("AI picture samples")
# R4-7: a branch is replaced only if its name is one of these AND both GitLab's current commit and GitHub's new one are
# bot_built (one commit, no parent, author and committer next72h-bot <bot@next72h.com>). A branch a person made or
# extended (it has a parent, or another author) is never replaced, whatever its name: it is copied as any other branch
# (new, fast-forward, or not copied and named). The lease (GitLab must still have what was read) stays.
REPLACEABLE='^(ci-log|ci-log-update|shorts-log|shorts-out|media-out|ai-trial|out-[A-Za-z0-9._-]{1,120})$'
BOT_ID='next72h-bot <bot@next72h.com>'
bot_built() {   # COMMIT: one commit with no parent, author and committer exactly BOT_ID
  [ "$(g log -1 --format='%P|%an <%ae>|%cn <%ce>' "$1" 2> /dev/null)" = "|$BOT_ID|$BOT_ID" ] && [ "$(g cat-file -t "$1" 2> /dev/null)" = commit ]
}
FAIL=0; PROBLEMS=()
problem() { FAIL=1; PROBLEMS+=("$1"); echo "PROBLEM: $1"; }

[ -n "${SRC_TOKEN:-}" ] && [ -n "${GITLAB_TOKEN:-}" ] && [ -n "${GITLAB_REPO:-}" ] \
  || { echo "backup not set up: SRC_TOKEN (the read token), GITLAB_TOKEN or GITLAB_REPO is missing"; exit 1; }
# R4-6 (review 2026-12-09): the raw tokens arrive in this process's environment, so every child would inherit them.
# They are turned at once into the two header values git needs (base64, built inside the shell: printf is a builtin,
# the value reaches base64 on a pipe, never as an argument), then REMOVED from the environment before any other
# command runs. The header values are plain, NOT exported shell variables (export -n also clears an export flag an
# outer environment may have set): they reach a git process only through src_git/dst_git, as GIT_CONFIG_VALUE_0 of
# that one remote command (fetch, ls-remote, push). Local git commands, the scanner and every helper get neither.
export -n SRC_TOKEN GITLAB_TOKEN SRC_B64 DST_B64 2> /dev/null; unset SRC_B64 DST_B64   # first: even base64 below inherits nothing
SRC_B64=$(printf 'x-access-token:%s' "$SRC_TOKEN" | base64 -w0)
DST_B64=$(printf 'oauth2:%s' "$GITLAB_TOKEN" | base64 -w0)
unset SRC_TOKEN GITLAB_TOKEN

# ---- 0. the working directory: checked before anything is created or removed ----
# safe_base PATH: the base must be an existing, absolute, real directory (no symlink anywhere in it, no "." or "..")
# that is /tmp, RUNNER_TEMP, or inside one of them, and must not be / itself. Anything else is refused.
safe_base() {
  local b=$1 real allowed a
  [ -n "$b" ] || { echo "empty"; return 1; }
  case $b in /*) ;; *) echo "not an absolute path"; return 1;; esac
  case "/$b/" in */../*|*/./*) echo "contains . or .."; return 1;; esac
  [ "$b" != / ] || { echo "is the root directory"; return 1; }
  [ -d "$b" ] || { echo "not an existing directory"; return 1; }
  real=$(realpath -e -- "$b" 2> /dev/null) || { echo "cannot be resolved"; return 1; }
  [ "$real" = "${b%/}" ] || { echo "goes through a symbolic link (resolves to another place)"; return 1; }
  allowed=0
  for a in /tmp "${RUNNER_TEMP:-}"; do
    [ -n "$a" ] || continue
    a=$(realpath -e -- "$a" 2> /dev/null) || continue
    [ "$a" != / ] || continue
    case "$real/" in "$a"/*) allowed=1;; esac
  done
  [ $allowed = 1 ] || { echo "is not /tmp or RUNNER_TEMP or inside them"; return 1; }
}
BASE="${BACKUP_TMPDIR-${RUNNER_TEMP:-/tmp}}"
if ! why=$(safe_base "$BASE"); then echo "unsafe working directory base ($why): nothing was done"; exit 1; fi
BASE=$(realpath -e -- "$BASE")
# cleanup is defined, and installed as the EXIT trap, before anything can go wrong after the directory exists.
# It removes only the directory this run created. ALL of these must hold, or nothing is removed (with a WARNING):
#   the identity of the directory, of its marker and this run's value were all recorded (a run that could not record
#   them can never prove what it would remove); the path has the exact pattern; the path is a real directory, not a
#   symbolic link; it is the SAME directory that was created (device:inode); the marker is a regular file, not a
#   symbolic link, is the same file that was written (device:inode), and holds this run's value.
# R4-2: before removing, the directory is first RENAMED to a new private name (one atomic step), and the identity checks
# are repeated on what was renamed: a directory swapped in before the rename is renamed, found to be foreign, and left
# (under the new name, with a warning) instead of being removed.
# Limits (documented, not closable in a shell script), all for another process of the SAME user only:
#   - an empty directory of this user with mode 700 put at the path between mktemp and the first stat is
#     indistinguishable from the one mktemp made: the run then works in it (inside the base) and removes it;
#   - after the marker, git and the scan work by path: between one still_ours checkpoint and the next step, a swapped
#     directory receives writes until the next checkpoint (inside the base, or through a link until then);
#   - between the last check of the renamed directory and rm, it could still be swapped.
# On a GitHub runner the only such processes are this job's own; /tmp is sticky, so another user cannot rename it.
# The marker itself (R4-5) is written relative to the entered directory, so it can no longer land outside the base.
# everything cleanup() reads is set here, before it can run (the script runs with set -u)
WORK_ID=""
MARK_ID=""
OWNER=""
cleanup() {
  local m why=""
  [ -n "$WORK" ] || return 0
  m="$WORK/.made-by-backup"
  case $WORK in "$BASE"/next72h-backup.??????????) ;; *) why="unexpected path";; esac
  if [ -n "$why" ]; then :
  elif [ -z "$WORK_ID" ] || [ -z "$MARK_ID" ] || [ -z "$OWNER" ]; then why="its identity was never fully recorded"
  elif [ -L "$WORK" ] || [ ! -d "$WORK" ]; then why="it is not a real directory"
  elif [ "$(stat -c '%d:%i' -- "$WORK" 2> /dev/null)" != "$WORK_ID" ]; then why="it is not the directory this run created"
  elif [ -L "$m" ] || [ ! -f "$m" ]; then why="its marker is missing, not a regular file, or a symbolic link"
  elif [ "$(stat -c '%d:%i' -- "$m" 2> /dev/null)" != "$MARK_ID" ]; then why="its marker is not the one this run wrote"
  elif [ "$(cat -- "$m" 2> /dev/null)" != "$OWNER" ]; then why="its marker does not hold this run's value"; fi
  if [ -n "$why" ]; then echo "WARNING: could not clean up safely: not removing $WORK: $why (left in place)"; return 0; fi
  local g="$WORK.removing"
  if [ -e "$g" ] || [ -L "$g" ] || ! mv -T -n -- "$WORK" "$g" 2> /dev/null || [ -e "$WORK" ] || [ -L "$WORK" ]; then
    echo "WARNING: could not clean up safely: not removing $WORK: it could not be moved aside on its own (left in place)"; return 0; fi
  if [ -L "$g" ] || [ ! -d "$g" ] || [ "$(stat -c '%d:%i' -- "$g" 2> /dev/null)" != "$WORK_ID" ] || [ -L "$g/.made-by-backup" ] \
     || [ "$(stat -c '%d:%i' -- "$g/.made-by-backup" 2> /dev/null)" != "$MARK_ID" ] || [ "$(cat -- "$g/.made-by-backup" 2> /dev/null)" != "$OWNER" ]; then
    echo "WARNING: could not clean up safely: what was moved aside to $g is not the directory this run created (left in place)"; return 0; fi
  # R4-7 (item 11): the checks above narrow the window between check and removal; they cannot close it, because a
  # path can be swapped after any check made through it. So nothing is ever removed THROUGH the path:
  #  * on a GitHub-hosted runner the work folder lives in RUNNER_TEMP of a machine that is thrown away after the job:
  #    it is simply left there (no recursive removal at all);
  #  * elsewhere this process ENTERS the folder, checks that the folder it is in (".") is the one it created, and removes
  #    the entries relative to it: a link or another folder put at the path afterwards is never followed or touched.
  #    rm itself never follows links below that (coreutils rm works with openat on the folder it holds open). The now
  #    empty folder is then removed with rmdir, which can only remove an empty folder.
  if [ "${GITHUB_ACTIONS:-}" = true ] && [ -n "${RUNNER_TEMP:-}" ] && [ "$BASE" = "$RUNNER_TEMP" ]; then
    echo "the work folder is left in RUNNER_TEMP for the runner to discard with the machine (not removed by this script)"; return 0
  fi
  local here=$PWD
  if ! cd -- "$g" 2> /dev/null || [ "$(stat -c '%d:%i' .)" != "$WORK_ID" ] || [ "$(stat -c '%d:%i' ./.made-by-backup 2> /dev/null)" != "$MARK_ID" ]; then
    cd -- "$here" 2> /dev/null; echo "WARNING: could not clean up safely: the folder entered is not the one this run created (left in place)"; return 0
  fi
  find . -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2> /dev/null
  cd -- "$here" 2> /dev/null || cd /
  rmdir -- "$g" 2> /dev/null || echo "WARNING: the work folder could not be removed completely: $g (left in place)"
}
WORK=$(mktemp -d -- "$BASE/next72h-backup.XXXXXXXXXX") || { WORK=""; echo "could not create a working directory: nothing was done"; exit 1; }
trap cleanup EXIT
OWNER="$$-$(date +%s%N)-$RANDOM"
# R4-2: the directory's identity is read FIRST, before anything is written into it, and it must look exactly like what
# mktemp -d makes: a real directory (not a link), owned by this user, mode 700, empty. Only then is the marker written
# (noclobber: never through a planted file or link; R4-5: relative to the entered directory, never through the path),
# and the directory is read again: it must still be the same one.
# A swap right after mktemp (a link to elsewhere, another directory) is caught here, before git writes anything.
id0=$(stat -c '%d:%i' -- "$WORK") && [ ! -L "$WORK" ] && [ -d "$WORK" ] \
  && [ "$(stat -c '%u %a' -- "$WORK")" = "$(id -u) 700" ] && [ -z "$(ls -A -- "$WORK")" ] \
  || { echo "the working directory is not the one mktemp just made (identity, owner, mode or content): nothing was done"; WORK_ID=""; exit 1; }
# R4-5: the marker is written RELATIVE to the directory this process has entered, never through the outside path. After
# "cd" the current directory is the directory itself (held open by the process), so a link or another directory put at
# $WORK afterwards cannot redirect the write. The directory entered must be the one checked above (same device:inode);
# if the path was swapped before "cd", "cd" lands elsewhere, the identity differs and nothing is written at all.
OLD_PWD=$PWD
cd -- "$WORK" 2> /dev/null && [ "$(stat -c '%d:%i' .)" = "$id0" ] \
  || { cd -- "$OLD_PWD" 2> /dev/null; WORK_ID=""; echo "the working directory changed before it was marked: nothing was done"; exit 1; }
( set -o noclobber; printf '%s\n' "$OWNER" > ./.made-by-backup ) 2> /dev/null || { cd -- "$OLD_PWD"; echo "could not mark the working directory: nothing was done"; exit 1; }
MARK_ID=$(stat -c '%d:%i' -- ./.made-by-backup) || { cd -- "$OLD_PWD"; MARK_ID=""; echo "could not read the identity of the marker: nothing was done"; exit 1; }
cd -- "$OLD_PWD" || { echo "could not return to the starting directory: nothing was done"; exit 1; }
# identity of what this run created (device:inode), read without following links: the directory and its marker, now read
# again through the path: the path must still lead to the very directory (and marker) that was written into
WORK_ID=$(stat -c '%d:%i' -- "$WORK") || { WORK_ID=""; echo "could not read the identity of the working directory: nothing was done"; exit 1; }
if [ "$WORK_ID" != "$id0" ] || [ -L "$WORK" ] || [ "$(stat -c '%d:%i' -- "$WORK/.made-by-backup" 2> /dev/null)" != "$MARK_ID" ]; then
  WORK_ID=""; echo "the working directory changed while it was being marked: nothing was done"; exit 1; fi
# still_ours: the same checks as cleanup(), repeated before each step that writes into the directory (git init, the
# scan, the push). A failure stops the run there: nothing more is written, fetched or pushed.
still_ours() {
  [ ! -L "$WORK" ] && [ -d "$WORK" ] && [ "$(stat -c '%d:%i' -- "$WORK" 2> /dev/null)" = "$WORK_ID" ] \
    && [ ! -L "$WORK/.made-by-backup" ] && [ "$(stat -c '%d:%i' -- "$WORK/.made-by-backup" 2> /dev/null)" = "$MARK_ID" ] \
    && [ "$(cat -- "$WORK/.made-by-backup" 2> /dev/null)" = "$OWNER" ] && return 0
  echo "the working directory is no longer the one this run created ($1): stopping, nothing more is written or pushed"
  exit 1
}
REPO="$WORK/repo.git"

if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::add-mask::$SRC_B64"; echo "::add-mask::$DST_B64"; fi
# one git call with the credential of one side, given as config in the environment of that call only
# R4-7 (item 10): every remote command has a time limit (BACKUP_NET_TIMEOUT seconds, default 900): a stalled GitHub or
# GitLab (rate limit, dead connection) ends that command; the run then fails as for any other network error
NET_TO=${BACKUP_NET_TIMEOUT:-900}; [[ $NET_TO =~ ^[1-9][0-9]{0,4}$ ]] || NET_TO=900
src_git() { GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="http.$SRC_URL.extraheader" GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $SRC_B64" timeout -k 10 "$NET_TO" git "$@"; }
dst_git() { GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="http.$DST_URL.extraheader" GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $DST_B64" timeout -k 10 "$NET_TO" git "$@"; }
g() { git --git-dir "$REPO" "$@"; }

# ---- 0. R4-8 (item 5): disk space, before anything is read, and again before the secret check writes its input ----
# free_mb DIR: the space left on the file system of DIR, in MiB (df -P: POSIX output, one line). Empty = unknown.
free_mb() { df -Pk -- "$1" 2> /dev/null | awk 'NR == 2 && $4 ~ /^[0-9]+$/ {print int($4 / 1024)}'; }
MIN_FREE=${BACKUP_MIN_FREE_MB:-2048}; [[ $MIN_FREE =~ ^[0-9]{1,7}$ ]] || MIN_FREE=2048
have=$(free_mb "$WORK")
if [ -z "$have" ]; then echo "the free disk space could not be read: nothing was done"; exit 1; fi
if [ "$have" -lt "$MIN_FREE" ]; then
  echo "NOT ENOUGH DISK SPACE: $have MiB free where the copy is made, at least $MIN_FREE MiB are needed before starting: nothing was done"; exit 1
fi
echo "disk: $have MiB free (at least $MIN_FREE MiB needed to start)"

# ---- 1. read GitHub: branches and tags into a fresh bare copy (nothing on GitLab is touched before this works) ----
still_ours "before the local copy"
git init -q --bare "$REPO" > /dev/null || { echo "could not prepare the local copy"; exit 1; }
if ! src_git --git-dir "$REPO" fetch -q "$SRC_URL" '+refs/heads/*:refs/heads/*' 'refs/tags/*:refs/tags/*' > /dev/null 2>&1; then
  echo "could not read the source on GitHub: nothing was sent to GitLab"; exit 1
fi
SRC_MAIN=$(g rev-parse -q --verify refs/heads/main) || { echo "the source has no main branch: nothing was sent"; exit 1; }
echo "source read: $(g for-each-ref refs/heads | wc -l) branches, $(g for-each-ref refs/tags | wc -l) tags, main at ${SRC_MAIN:0:12}"

# ---- 2. read GitLab COMPLETELY (S3, design 6.1.1): every advertised ref with its whole history ----
# G0 = what GitLab advertises to this token, fetched into refs/gitlab/* (never pushed back). Everything the push could make
# newly reachable on GitLab is then exactly what is not reachable from refs/gitlab/*, so that is what gets scanned.
dst_refs() { dst_git ls-remote "$DST_URL" 2> /dev/null; }
gitlab_view() { printf '%s\n' "$1" | awk '$2 ~ /^refs\// && $2 !~ /\^\{\}$/ {print $1, $2}' | sort -k2; }
local_view() { g for-each-ref --format='%(objectname) %(refname)' refs/gitlab/ | sed 's# refs/gitlab/# refs/#' | sort -k2; }
fetch_gitlab() { dst_git --git-dir "$REPO" fetch -q --no-tags --no-write-fetch-head "$DST_URL" '+refs/*:refs/gitlab/*' > /dev/null 2>&1; }
if ! fetch_gitlab; then echo "could not reach GitLab: nothing was sent, nothing there was changed"; exit 1; fi
ADV=$(dst_refs) || { echo "could not reach GitLab: nothing was sent, nothing there was changed"; exit 1; }
if [ "$(gitlab_view "$ADV")" != "$(local_view)" ]; then            # GitLab changed during the read: read once more
  fetch_gitlab && ADV=$(dst_refs) || { echo "could not reach GitLab: nothing was sent, nothing there was changed"; exit 1; }
  [ "$(gitlab_view "$ADV")" = "$(local_view)" ] || { echo "GitLab history incomplete: not pushing (what GitLab advertises changed while it was read)"; exit 1; }
fi
if [ "$(g rev-parse --is-shallow-repository)" != false ] || g config --get-regexp '^remote\..*\.promisor|^extensions\.partialclone' > /dev/null 2>&1 \
   || g rev-list --objects --missing=print --glob='refs/gitlab/*' 2> /dev/null | grep -q '^?' \
   || ! g fsck --connectivity-only --no-dangling > /dev/null 2>&1; then
  echo "GitLab history incomplete: not pushing"; exit 1
fi
DST=$ADV
dst_sha() { printf '%s\n' "$DST" | awk -v r="$1" '$2==r {print $1}'; }
echo "GitLab read: $(gitlab_view "$ADV" | wc -l) refs, history complete"

# ---- 3. the plan P: every update with the value GitLab must still have (old; empty = must not exist) ----
P_REF=(); P_OLD=(); P_NEW=(); P_KIND=()
plan() { P_REF+=("$1"); P_OLD+=("$2"); P_NEW+=("$3"); P_KIND+=("$4"); }
DST_MAIN=$(dst_sha refs/heads/main)
if [ "$DST_MAIN" = "$SRC_MAIN" ]; then echo "main: already on GitLab"
elif [ -z "$DST_MAIN" ] || g merge-base --is-ancestor "$DST_MAIN" "$SRC_MAIN" 2> /dev/null; then plan refs/heads/main "$DST_MAIN" "$SRC_MAIN" ff
else
  # GitHub's main does not contain what GitLab has: it was rewritten. GitLab's main is left exactly as it is.
  DIV="diverged/main-$DATE-${SRC_MAIN:0:12}"
  [ -z "$(dst_sha "refs/heads/$DIV")" ] && plan "refs/heads/$DIV" "" "$SRC_MAIN" new
  problem "main on GitHub was REWRITTEN (GitLab's main ${DST_MAIN:0:12} is not in it): GitLab's main kept as it was; GitHub's main kept as $DIV"
fi
# dated tag of GitHub's main; never moved, never replaced
TAG=""; n=1
while [ $n -le 50 ]; do
  name="backup/main/$DATE"; [ $n -gt 1 ] && name="$name-$n"
  have=$(dst_sha "refs/tags/$name")
  if [ -z "$have" ]; then TAG=$name; plan "refs/tags/$TAG" "" "$SRC_MAIN" new; break; fi
  if [ "$have" = "$SRC_MAIN" ]; then TAG=$name; echo "tag $name: already on GitLab for this commit"; break; fi
  n=$((n + 1))
done
[ -n "$TAG" ] || problem "no free tag name for $DATE"
NOTCOPIED=()
while read -r ref; do
  b=${ref#refs/heads/}; [ "$b" = main ] && continue
  new=$(g rev-parse "$ref"); old=$(dst_sha "$ref")
  [ "$old" = "$new" ] && continue
  if [ -n "$old" ] && [[ $b =~ $REPLACEABLE ]] && [[ $b != *..* ]] && bot_built "$new" && bot_built "$old"; then plan "$ref" "$old" "$new" replace
  elif [ -z "$old" ]; then plan "$ref" "" "$new" new
  elif g merge-base --is-ancestor "$old" "$new" 2> /dev/null; then plan "$ref" "$old" "$new" ff
  else NOTCOPIED+=("${ref#refs/}")                       # its own history on GitHub was rewritten: never replaced
    [[ $b =~ $REPLACEABLE ]] && echo "${ref#refs/}: not replaced: GitLab's or GitHub's commit is not one bot-built commit"; fi
done < <(g for-each-ref --format='%(refname)' refs/heads)
while read -r ref; do
  case $ref in refs/tags/backup/*) problem "source tag $ref uses the reserved backup/ prefix: not copied"; continue;; esac
  new=$(g rev-parse "$ref"); old=$(dst_sha "$ref")
  [ "$old" = "$new" ] && continue
  if [ -z "$old" ]; then plan "$ref" "" "$new" new; else NOTCOPIED+=("${ref#refs/}"); fi    # a tag is never moved
done < <(g for-each-ref --format='%(refname)' refs/tags)

# R3-1: the reviewed allow-list (ci/backup-allow.tsv, pinned by sha256 in backup.yml). A flagged object stops being a
# finding only if ALL hold: it is listed by its exact git id, it is a blob, the sha256 of its content equals the listed one,
# and EVERY place it appears in what this run would push is a listed path for that id (R4-4: all paths, not only the
# first one git happens to print; a blob reachable without a path, e.g. a tag pointing at it, has the empty path, which
# is never listed; R4-5: paths are compared as raw bytes, and a path with a control character or that is not UTF-8
# refuses the exemption). One changed byte changes the id: the object is checked as usual. A malformed list, or places that
# could not be listed, exempt nothing. Everything else stays in bad.ids and holds its ref back as before.
# new_places TYPES: the places each NEW commit adds, as raw "mode type oid<TAB>path" records, NUL-separated. A place of
# commit C is new when no parent of C has that same (id, path): it is in the diff of C against EVERY parent (for a
# root commit: its whole tree). A place C shares with a parent was added by that parent (also new, so listed there)
# or is already on GitLab (an older commit), so nothing that becomes newly reachable at a path is ever skipped, and
# a secret already exposed before is not counted again at the place it already had (s3_already_exposed).
new_places() {
  GIT_DIR="$REPO" /usr/bin/python3 -I -S -c '
import sys, subprocess
def git(*a):
    r = subprocess.run(("git",) + a, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if r.returncode != 0:
        sys.exit(1)
    return r.stdout
def kind(mode):
    return b"tree" if mode == b"040000" else b"commit" if mode == b"160000" else b"blob"
out = sys.stdout.buffer
for ln in open(sys.argv[1], "rb").read().split(b"\n"):
    if not ln.endswith(b" commit"):
        continue
    c = ln.split(b" ")[0].decode()
    parents = git("rev-list", "--parents", "-n", "1", c).split()[1:]
    if not parents:
        for rec in git("ls-tree", "-r", "-t", "-z", "--full-tree", c).split(b"\0"):
            if rec:
                out.write(rec + b"\0")
        continue
    common = None
    for p in parents:
        f = git("diff-tree", "-r", "-t", "-z", "--no-commit-id", "--no-renames", p.decode(), c).split(b"\0")
        got, i = set(), 0
        while i < len(f) - 1:
            meta = f[i].split(b" ")
            if len(meta) != 5 or not meta[0].startswith(b":"):
                sys.exit(1)
            path = f[i + 1]; i += 2
            if meta[4][:1] in (b"A", b"M", b"T"):
                got.add((meta[1], meta[3], path))
        common = got if common is None else common & got
    for mode, oid, path in sorted(common):
        out.write(mode + b" " + kind(mode) + b" " + oid + b"\t" + path + b"\0")
' "$@"
}
allow_places() {   # -> on stdout, the raw "mode type oid<TAB>path" records of every NEW place in this push, NUL-separated; 1 = failed
  # R4-5: the records stay NUL-separated bytes end to end (never turned into lines), so a path that holds a newline or
  # a tab is compared whole, as git holds it.
  local c o t i
  (                                         # a subshell: "exit 1" below ends only this listing, not the run
    new_places "$SCAN/A.types" || exit 1
    for o in "${P_NEW[@]}"; do            # what a ref points at without a commit: a tree, or a blob (no path)
      t=$(g cat-file -t "$o") || exit 1; i=0
      while [ "$t" = tag ]; do
        i=$((i + 1)); [ $i -le 10 ] || exit 1
        o=$(g cat-file tag "$o" | awk 'NR==1 && $1=="object" {print $2}') && [ -n "$o" ] || exit 1
        t=$(g cat-file -t "$o") || exit 1
      done
      case $t in
        tree) g ls-tree -r -t -z --full-tree "$o" || exit 1 ;;
        blob) printf '100644 blob %s\t\0' "$o" ;;
      esac
    done
  )
}
# allow_judge LIST CANDIDATES PLACES WHY: the path rule, decided in one place on the raw bytes. Prints the ids (40 hex,
# nothing else) whose EVERY place is a listed path for that id; writes one fixed reason per refused id to WHY (never a
# path). A place whose path holds a control character (0x00-0x1F, 0x7F: newline, tab, CR, ESC, DEL ...) or is not valid
# UTF-8 refuses the id outright, whatever else is listed.
allow_judge() {
  /usr/bin/python3 -I -S -c '
import sys, re
lst, cand, places, why = sys.argv[1:5]
listed = {}
for ln in open(lst, "rb").read().split(b"\n"):
    if not ln or ln.startswith(b"#"):
        continue
    f = ln.split(b"\t")
    if len(f) != 4:
        sys.exit(3)
    listed.setdefault(f[0].decode("ascii"), set()).add(f[2])
want = set(open(cand).read().split())
seen = {o: set() for o in want}
for rec in open(places, "rb").read().split(b"\0"):
    if not rec:
        continue
    meta, tab, path = rec.partition(b"\t")
    f = meta.split(b" ")
    if not tab or len(f) != 3 or f[1] != b"blob":
        continue
    o = f[2].decode("ascii", "replace")
    if o in seen:
        seen[o].add(path)
ctl = re.compile(rb"[\x00-\x1f\x7f]")
out, reasons = [], []
for o in sorted(want):
    ps = seen[o]
    bad = [p for p in ps if ctl.search(p)]
    try:
        for p in ps:
            p.decode("utf-8")
        undecodable = False
    except UnicodeDecodeError:
        undecodable = True
    if not ps:
        reasons.append("an allow-listed object was not found at any place in this push: not exempted")
    elif bad or undecodable:
        reasons.append("an allow-listed object appears at a path with a control character or an invalid name: not exempted")
    elif not ps <= listed.get(o, set()):
        reasons.append("an allow-listed object also appears at a path that is not listed for it: not exempted")
    else:
        out.append(o)
open(why, "w").write("".join("S3: %s\n" % r for r in reasons))
sys.stdout.write("".join(o + "\n" for o in out))
' "$@"
}
allow_reviewed() {
  local f="$HERE/backup-allow.tsv" oid sha n=0 ok
  [ -f "$f" ] || return 0
  if grep -v '^#' "$f" | grep -v '^$' | grep -qvP '^[0-9a-f]{40}\t[0-9a-f]{64}\t[^\t]+\t[^\t]+$'; then
    problem "S3: ci/backup-allow.tsv is malformed: no object is exempted"; return 0
  fi
  : > "$SCAN/allowed.ids"
  grep -v '^#' "$f" | awk -F'\t' 'NF {print $1}' | sort -u | comm -12 - "$SCAN/hit.ids" > "$SCAN/allow.cand"
  [ -s "$SCAN/allow.cand" ] || { echo "S3: 0 flagged object(s) matched the reviewed allow-list exactly (id, content sha256, every path)"; return 0; }
  if ! allow_judge "$f" "$SCAN/allow.cand" "$SCAN/places" "$SCAN/allow.why" > "$SCAN/allow.path-ok" \
     || grep -qvE '^[0-9a-f]{40}$' "$SCAN/allow.path-ok"; then
    problem "S3: the places of the allow-listed objects could not be checked: no object is exempted"; return 0
  fi
  cat "$SCAN/allow.why"
  while read -r oid; do
    ok=yes
    # every listed line for this id must carry the content sha256 of the object git holds
    while IFS=$'\t' read -r _ sha _ _; do
      [ "$(g cat-file -t "$oid" 2> /dev/null)" = blob ] && [ "$(g cat-file blob "$oid" | sha256sum | cut -c1-64)" = "$sha" ] || ok=no
    done < <(awk -F'\t' -v o="$oid" '$1 == o' "$f")
    [ $ok = yes ] && { echo "$oid" >> "$SCAN/allowed.ids"; n=$((n+1)); }
  done < "$SCAN/allow.path-ok"
  if [ -s "$SCAN/allowed.ids" ]; then
    sort -u "$SCAN/allowed.ids" | comm -23 "$SCAN/bad.ids" - > "$SCAN/bad.ids.new" && mv "$SCAN/bad.ids.new" "$SCAN/bad.ids"
  fi
  echo "S3: $n flagged object(s) matched the reviewed allow-list exactly (id, content sha256, every path)"
}

# ---- 4. S3: scan everything the push would make newly reachable on GitLab (design 6.1.2, patterns only: D8) ----
# A: per ref, the objects reachable from its new value and not from refs/gitlab/* (annotated tags followed explicitly).
# B: what pack-objects would send for all of P minus refs/gitlab/*, as a cross-check: it must be a subset of A.
still_ours "before the secret check"
SCAN="$WORK/s3"; mkdir -p "$SCAN"
# scan_records TYPES PLACES LIST IDS: TYPES = "<oid> <type>" lines of every new object; PLACES = raw ls-tree -z
# records ("<mode> <type> <oid>\t<path>\0"). Writes LIST (scanner records "<oid> <type> <path>\0", one per distinct
# place, plus "<oid> <type>\0" for each new object that has no place) and IDS (the ids in LIST order, one per line).
# Exit 2 on a gitlink or a malformed record. Python 3, standard library only, raw bytes.
scan_records() {
  /usr/bin/python3 -I -S -c '
import sys, re
types_f, places_f, list_f, ids_f = sys.argv[1:5]
oid_rx = re.compile(rb"^[0-9a-f]{40}$")
types = {}
for ln in open(types_f, "rb").read().split(b"\n"):
    if ln:
        o, t = ln.split(b" ")
        types[o] = t
recs = set(); placed = set()
for rec in open(places_f, "rb").read().split(b"\0"):
    if not rec:
        continue
    meta, tab, path = rec.partition(b"\t")
    f = meta.split(b" ")
    if not tab or len(f) != 3 or not oid_rx.match(f[2]) or f[1] not in (b"blob", b"tree", b"commit"):
        sys.exit(2)
    if f[1] == b"commit":
        sys.stderr.write("S3: a submodule (gitlink) cannot be checked\n"); sys.exit(2)
    recs.add((f[2], f[1], path)); placed.add(f[2])
for o, t in types.items():
    if o not in placed:
        recs.add((o, t, None))
out, ids = [], []
for o, t, p in sorted(recs, key=lambda r: (r[0], r[1], r[2] is not None, r[2] or b"")):
    out.append(o + b" " + t + (b" " + p if p is not None else b"") + b"\0"); ids.append(o + b"\n")
open(list_f, "wb").write(b"".join(out)); open(ids_f, "wb").write(b"".join(ids))
' "$@"
}
ref_place_ids() {   # I -> the sorted ids of every place in the full trees of ref I's new commits; 1 = failed
  ( set -o pipefail
    awk '{print $1}' "$SCAN/ref$1" | g cat-file --batch-check='%(objectname) %(objecttype)' | awk '$2 == "commit" {print $1}' \
      | sed 's/$/ commit/' > "$SCAN/rt$1" && new_places "$SCAN/rt$1" | tr '\0' '\n' | awk '{print $3}' | sort -u )
}
objs_of() {   # NEW -> object ids, one per line (R4-7: --no-object-names: a path never shares a line with an id); 1 = failed
  local o=$1 t i=0
  t=$(g cat-file -t "$o" 2> /dev/null) || return 1
  while [ "$t" = tag ]; do
    printf '%s \n' "$o"
    i=$((i + 1)); [ $i -le 10 ] || return 1
    o=$(g cat-file tag "$o" | awk 'NR==1 && $1=="object" {print $2}') && [ -n "$o" ] || return 1
    t=$(g cat-file -t "$o" 2> /dev/null) || return 1
  done
  case $t in
    commit) g rev-list --objects --no-object-names --missing=error "$o" --not --glob='refs/gitlab/*' 2> /dev/null || return 1 ;;
    tree) g rev-list --objects --no-object-names --missing=error --no-walk "$o" --not --glob='refs/gitlab/*' 2> /dev/null || return 1 ;;
    blob) printf '%s \n' "$o" ;;
    *) return 1 ;;
  esac
}
ISOLATE=(); BADENUM=0
for i in "${!P_REF[@]}"; do
  objs_of "${P_NEW[$i]}" > "$SCAN/ref$i" || { BADENUM=1; echo "S3: ${P_REF[$i]#refs/} could not be enumerated" ; }
done
if [ ${#P_REF[@]} -gt 0 ]; then
  cat "$SCAN"/ref* 2> /dev/null | awk '{print $1}' | sort -u > "$SCAN/A.ids"
  { printf '%s\n' "${P_NEW[@]}"; echo --not; g for-each-ref --format='%(objectname)' refs/gitlab/; } \
    | g pack-objects --revs --stdout > "$SCAN/b.pack" 2> /dev/null \
    && g index-pack -o "$SCAN/b.idx" "$SCAN/b.pack" > /dev/null 2>&1 \
    && g verify-pack -v "$SCAN/b.idx" 2> /dev/null | awk '$2 ~ /^(commit|tree|blob|tag)$/ {print $1}' | sort -u > "$SCAN/B.ids" \
    || BADENUM=1
  [ $BADENUM = 0 ] && [ -n "$(comm -13 "$SCAN/A.ids" "$SCAN/B.ids")" ] && { echo "S3: enumeration mismatch"; BADENUM=1; }
  # R4-7 (item 2): the scanner's input is one record per PLACE, not one per object. A place is an (object id, path)
  # pair from the full tree of every new commit (and of a tree a ref points at), so a blob that sits at two paths is
  # checked at both: the path decides the name rule and whether the class P rule applies (public/), and one path
  # can never stand for another. Old objects at a new path are places too (the path is new on GitLab). Objects with
  # no place (commits, tags, a blob or tree reached only through a tag) get one record without a path, which is
  # the strictest context. Records are built from NUL-separated raw bytes end to end (scan_records), sorted on the
  # whole record, so the result never depends on the order git lists paths in. A gitlink (submodule) has no object
  # here to check: it stops the copy.
  { [ $BADENUM = 0 ] && g cat-file --batch-check='%(objectname) %(objecttype)' < "$SCAN/A.ids" > "$SCAN/A.types" \
      && ! grep -qv -E '^[0-9a-f]{40} (commit|tree|blob|tag)$' "$SCAN/A.types" \
      && allow_places > "$SCAN/places" \
      && scan_records "$SCAN/A.types" "$SCAN/places" "$SCAN/list" "$SCAN/list.ids"; } || BADENUM=1
  # R4-8: the scanner's input holds every listed object in full (once per place): it must fit, with 512 MiB to spare,
  # or the check stops here, clearly, before writing it (a full disk must never look like "nothing found")
  if [ $BADENUM = 0 ]; then
    need=$(g cat-file --batch-check='%(objectsize)' < "$SCAN/list.ids" 2> /dev/null | awk '{s += $1} END {printf "%d", s / 1048576 + 512}')
    have=$(free_mb "$WORK")
    if [ -z "$need" ] || [ -z "$have" ]; then problem "S3: the space the secret check needs could not be worked out: nothing is pushed"; BADENUM=1
    elif [ "$have" -lt "$need" ]; then
      problem "NOT ENOUGH DISK SPACE for the secret check: it needs about $need MiB, $have MiB are free: nothing is pushed"; BADENUM=1
    else echo "S3: about $need MiB of the $have MiB free are needed for the check"; fi
  fi
  [ $BADENUM = 1 ] || g cat-file --batch < "$SCAN/list.ids" > "$SCAN/batch" 2> /dev/null || BADENUM=1
  N=$(tr -cd '\0' < "$SCAN/list" | wc -c)
  [ "$N" = "$(wc -l < "$SCAN/list.ids")" ] || BADENUM=1
  # R4-8: a thin bundle (the rescue bundles ci-log-update carries) is scanned with its bases read from this copy; only a
  # bundle whose bases are not here at all stays unscannable (and stops the copy, as before)
  /usr/bin/python3 -I -S "$HERE/secretscan.py" --objects "$SCAN/batch" --list "$SCAN/list" --findings "$SCAN/findings.jsonl" --bundle-base "$REPO" \
    < /dev/null > "$SCAN/out" 2> "$SCAN/err"; SRC_RC=$?
  if [ $BADENUM = 1 ] || ! tail -1 "$SCAN/out" | grep -qx "SCAN COMPLETE $N" || [ "$(grep -c '^#' "$SCAN/out")" != "$N" ] \
     || { [ $SRC_RC != 0 ] && [ $SRC_RC != 1 ]; }; then
    problem "S3: the secret check could not be completed: nothing is pushed"
    P_REF=()                                            # fail closed: no ref at all
  else
    awk '/^#/ && $3 != "clean" {sub(/^#[0-9]+:/, "", $1); print $1}' "$SCAN/out" | sort -u > "$SCAN/bad.ids"
    awk '/^#/ && $3 == "hit" {sub(/^#[0-9]+:/, "", $1); print $1}' "$SCAN/out" | sort -u > "$SCAN/hit.ids"
    allow_reviewed                                      # R3-1: exact, reviewed fixture blobs only (hits, never unscannable)
    if grep -qE "^#[0-9]+:[0-9a-f]+ [a-z]+ unscannable$" "$SCAN/out"; then
      # R3-1 (5): a ref that cannot be fully checked fails the whole copy: no partial backup counts as a good one
      problem "S3: something could not be checked (unscannable): nothing is pushed"
      P_REF=()
    fi
    # R4-7: a not-clean record may be an OLD object at a new place (a name hit, or class P content moved out of
    # public/): such an id is in no ref's new-object list, so each ref's new commits are listed and checked too.
    awk '{print $1}' "$SCAN/A.types" | sort -u | comm -13 - "$SCAN/bad.ids" > "$SCAN/bad.old"
    for i in "${!P_REF[@]}"; do
      if awk '{print $1}' "$SCAN/ref$i" | sort -u | comm -12 - "$SCAN/bad.ids" | grep -q .; then ISOLATE+=("$i"); continue; fi
      [ -s "$SCAN/bad.old" ] || continue
      ref_place_ids "$i" > "$SCAN/places$i" || { ISOLATE+=("$i"); continue; }   # could not be listed: held back
      comm -12 "$SCAN/places$i" "$SCAN/bad.old" | grep -q . && ISOLATE+=("$i")
    done
    echo "S3: $N object(s) checked, $(wc -l < "$SCAN/bad.ids") not clean, ${#ISOLATE[@]} ref(s) held back"
    for i in "${ISOLATE[@]}"; do
      problem "S3: ${P_REF[$i]#refs/} held back: the secret check found something in what it would add (details withheld)"
      unset "P_REF[$i]"
    done
  fi
fi

# ---- 5. one atomic push of P, each ref with its expected old value (lease); no second push in this run (D20-A) ----
# No skip list (D19-A): any refusal stops the whole push. The result is read only from --porcelain (never from stderr).
PUSHED=0
if [ ${#P_REF[@]} -eq 0 ]; then echo "nothing to push"
else
  still_ours "before the push"
  LEASES=(); SPECS=()
  for i in "${!P_REF[@]}"; do LEASES+=("--force-with-lease=${P_REF[$i]}:${P_OLD[$i]}"); SPECS+=("${P_NEW[$i]}:${P_REF[$i]}"); done
  dst_git --git-dir "$REPO" push --porcelain --atomic --no-follow-tags "$DST_URL" "${LEASES[@]}" "${SPECS[@]}" > "$SCAN/push" 2> /dev/null; PRC=$?
  # strict reading: "To <url>" once; one TAB line per ref in P; flags ' ' '*' '=' ('+' only for replaceable refs)
  verdict=$(awk -F'\t' -v url="$DST_URL" -v want="$(for i in "${!P_REF[@]}"; do printf '%s:%s;' "${P_REF[$i]}" "${P_KIND[$i]}"; done)" '
    BEGIN { n = split(want, w, ";"); for (k = 1; k <= n; k++) if (w[k] != "") { split(w[k], q, ":"); kind[q[1]] = q[2]; total++ } }
    $0 == "To " url { to++; next }
    $0 == "Done" { next }
    NF == 3 { split($2, ft, ":"); ref = ft[2]; f = $1
      if (!(ref in kind) || (ref in seen)) { bad = 1; next } seen[ref] = 1
      if (f == "!") { rej[ref] = 1; refused = 1; next }
      if (f == "+" && kind[ref] != "replace") { bad = 1; next }
      if (f != " " && f != "*" && f != "=" && f != "+") { bad = 1; next }
      ok++; next }
    { bad = 1 }
    END { for (r in rej) printf "REJ %s\n", r
          if (to != 1 || bad) print "AMBIGUOUS"; else if (refused) print "REFUSED"; else if (ok == total) print "OK"; else print "AMBIGUOUS" }' "$SCAN/push")
  if [ $PRC = 0 ] && [ "$(printf '%s\n' "$verdict" | tail -1)" = OK ]; then PUSHED=1; echo "pushed ${#P_REF[@]} ref(s) in one atomic push"
  else
    for r in $(printf '%s\n' "$verdict" | awk '$1=="REJ" {print $2}'); do NOTCOPIED+=("${r#refs/}"); done
    problem "the push was not a clean success ($(printf '%s\n' "$verdict" | tail -1)): with --atomic nothing of it was applied; no second push in this run, the next run starts from what GitLab then has"
  fi
fi

# ---- 6. read GitLab back: every ref of P must now be its new value; nothing else may have changed ----
if ! DST2=$(dst_refs); then problem "GitLab could not be read back: the result is unknown"
else
  bad=()
  if [ $PUSHED = 1 ]; then
    for i in "${!P_REF[@]}"; do [ "$(printf '%s\n' "$DST2" | awk -v r="${P_REF[$i]}" '$2==r {print $1}')" = "${P_NEW[$i]}" ] || bad+=("${P_REF[$i]#refs/}"); done
  fi
  [ ${#bad[@]} -gt 0 ] && problem "${#bad[@]} pushed ref(s) are not on GitLab as pushed: ${bad[*]}"
  [ "$(printf '%s\n' "$DST2" | awk -v r=refs/heads/main '$2==r {print $1}')" = "$SRC_MAIN" ] || [ $FAIL = 1 ] || problem "main is not on GitLab as on GitHub after the push"
  [ ${#NOTCOPIED[@]} -gt 0 ] && problem "${#NOTCOPIED[@]} not copied (left on GitLab as they were): ${NOTCOPIED[*]}"
fi

# ---- 7. proof that no credential was stored anywhere ----
# E5: the values reach grep as a pattern file read from a pipe (never as arguments, which /proc/<pid>/cmdline shows)
# R4-6: the raw tokens are no longer held: they are recovered from the header values on a pipe for this check only
if grep -rqF -f <({ printf '%s\n' "$SRC_B64" "$DST_B64"
                    printf '%s' "$SRC_B64" | base64 -d | sed 's/^x-access-token://'; echo
                    printf '%s' "$DST_B64" | base64 -d | sed 's/^oauth2://'; echo; } | grep -v '^$') "$WORK" 2> /dev/null \
   || g config --local --get-regexp 'extraheader|credential|url\..*insteadof' > /dev/null 2>&1; then
  problem "a credential was found in the local copy"
fi
unset SRC_B64 DST_B64

if [ $FAIL = 0 ]; then echo "backup complete: main ${SRC_MAIN:0:12}, tag $TAG, all branches"; exit 0; fi
echo "backup NOT complete (${#PROBLEMS[@]} problem(s)); nothing on GitLab was deleted or overwritten"
exit 1
