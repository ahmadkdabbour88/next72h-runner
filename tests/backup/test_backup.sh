#!/usr/bin/env bash
# Tests for ci/backup.sh and .github/workflows/backup.yml. No network: "GitHub" and "GitLab" are two local bare
# repositories reached through file:// URLs; real git does every fetch and push. A git wrapper records, for each
# network command, whether the credential came through GIT_CONFIG_* (as it must) and whether a token ever appeared
# on a command line. Usage: tests/backup/test_backup.sh [name-filter]
set -u
# R4-7: the tests own their environment: git configuration or tokens of the machine running them never reach the
# code under test (an inherited GIT_CONFIG_COUNT changed what E1 measured on a sandbox that had one).
for __v in $(env | sed -n 's/^\(GIT_CONFIG_COUNT\|GIT_CONFIG_KEY_[0-9]*\|GIT_CONFIG_VALUE_[0-9]*\|GH_TOKEN\|GITHUB_TOKEN\|GH_ENTERPRISE_TOKEN\|GIT_ASKPASS\|SSH_ASKPASS\)=.*/\1/p'); do unset "$__v"; done; unset __v
SUT=${SUT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}
REALGIT=$(command -v git)
ONLY=${1:-}
PASS=0; FAIL=0; FAILED=()
# cleanup: only the directories this run of the tests created (recorded in MADE), each checked again before removal;
# runs on normal exit, on failure and on interruption. KEEP=1 keeps them for inspection.
MADE=()
cleanup_tests() {
  local d
  [ "${KEEP:-}" = 1 ] && { echo "kept: ${MADE[*]}"; return 0; }      # only KEEP=1 keeps them
  for d in "${MADE[@]}"; do
    case $d in /tmp/bk.??????) ;; *) continue;; esac
    [ -d "$d" ] && [ ! -L "$d" ] && rm -rf -- "$d"
  done
}
trap cleanup_tests EXIT
trap 'exit 130' INT TERM
FAKE_SRC=test-src-token-not-real-0001
FAKE_DST=test-gl-token-not-real-0002
want() { [ -z "$ONLY" ] || [[ "$1" == *$ONLY* ]]; }
check() { if eval "$1"; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); FAILED+=("$CUR: $2"); echo "    FAIL: $2"; fi; }
s() { "$REALGIT" -C "$T/src.git" "$@"; }        # "GitHub"
d() { "$REALGIT" -C "$T/dst.git" "$@"; }        # "GitLab"
w() { "$REALGIT" -C "$T/w" "$@"; }              # a person's working copy of the source
has() { grep -qF -- "$1" "$T/out.txt"; }
dref() { d rev-parse -q --verify "$1" 2>/dev/null; }
sref() { s rev-parse -q --verify "$1" 2>/dev/null; }

orphan() {   # BRANCH TEXT: a one-commit branch, rebuilt from scratch (as ci/video.sh does), force-pushed to the source
  ( cd "$T" && rm -rf o && "$REALGIT" init -q -b "$1" o && cd o && echo "$2" > f.txt && "$REALGIT" add . \
    && "$REALGIT" -c user.name=next72h-bot -c user.email=bot@next72h.com commit -q -m "$1" && "$REALGIT" push -q -f "$T/src.git" "$1" ) >/dev/null 2>&1
}
commit_on() {  # BRANCH TEXT: a normal commit on top of BRANCH in the source
  w fetch -q origin && w checkout -q -B "$1" "origin/$1" && echo "$2" >> "$T/w/$1.txt" && w add -A \
    && w commit -q -m "$2" && w push -q origin "$1"
}

# R4-6: one line added at the top of every stub (git, mktemp, stat, ls, mv, grep): it reads the stub's OWN process
# environment (/proc/$$/environ, bash only: no command gets a value as an argument) and records, in $T/env.log:
#   ENV_RAW         a raw token value is in the environment of this process;
#   ENV_B64_OTHER   a header value (base64) is in some variable other than GIT_CONFIG_VALUE_0;
#   ENV_B64_LOCAL   a header value reaches a command that is not a remote git command (fetch, push, ls-remote);
#   ENV_SEEN        the check ran (so an empty log can be told from a check that never ran).
envcheck() {
  printf '%s\n' '__ec() { local kv raw=0 b64=0 oth=0 n=${0##*/} net=0; while IFS= read -r -d "" kv; do case $kv in *'"$FAKE_SRC"'*|*'"$FAKE_DST"'*) raw=1;; esac; case $kv in *'"eC1hY2Nlc3MtdG9rZW46dGVzdC1zcmMtdG9rZW4tbm90LXJlYWwtMDAwMQ=="'*|*'"b2F1dGgyOnRlc3QtZ2wtdG9rZW4tbm90LXJlYWwtMDAwMg=="'*) case $kv in GIT_CONFIG_VALUE_0=*) b64=1;; *) oth=1;; esac;; esac; done < /proc/$$/environ; case " $* " in *" fetch "*|*" push "*|*" ls-remote "*) [ $n = git ] && net=1;; esac; [ $raw = 1 ] && echo "ENV_RAW $n ${1:-}" >> "$T/env.log"; [ $oth = 1 ] && echo "ENV_B64_OTHER $n ${1:-}" >> "$T/env.log"; [ $b64 = 1 ] && [ $net = 0 ] && echo "ENV_B64_LOCAL $n ${1:-}" >> "$T/env.log"; echo "ENV_SEEN $n" >> "$T/env.log"; }; __ec "$@"'
}
setup() {
  CUR=$1; T=$(mktemp -d /tmp/bk.XXXXXX); export T; MADE+=("$T")
  "$REALGIT" init -q --bare -b main "$T/src.git"; "$REALGIT" init -q --bare -b main "$T/dst.git"
  "$REALGIT" clone -q "$T/src.git" "$T/w" 2>/dev/null; w config user.name p; w config user.email p@x
  ( cd "$T/w" && for i in 1 2 3; do echo "data $i" > data.txt; "$REALGIT" add .; "$REALGIT" commit -q -m "main $i"; done
    "$REALGIT" push -q origin main
    "$REALGIT" checkout -q -b phase-1.5-archive-hardening && echo x > p.txt && "$REALGIT" add . && "$REALGIT" commit -q -m p && "$REALGIT" push -q origin HEAD
    "$REALGIT" checkout -q -b starfighter-files main && echo y > s.txt && "$REALGIT" add . && "$REALGIT" commit -q -m s && "$REALGIT" push -q origin HEAD
    "$REALGIT" checkout -q main ) >/dev/null 2>&1
  for b in ci-log ci-log-update shorts-log shorts-out media-out ai-trial out-barca-tiko samples-out; do orphan $b "v1 $b"; done
  mkdir -p "$T/bin"
  cat > "$T/bin/git" <<EOF
#!/usr/bin/env bash
REAL=$REALGIT
EOF
  cat >> "$T/bin/git" <<'EOF'
a="$*"
case "$a" in *"$FAKE_SRC"*|*"$FAKE_DST"*|*dGVzdC1*|*b2F1dGgyOnRlc3Qt*) echo "ARGV_LEAK $a" >> "$T/git.log";; esac
case "${FAULT:-}" in swap_*)
  case "$a" in *" fetch "*) wd=$(printf '%s' "$a" | grep -oE -- '--git-dir [^ ]+' | head -1 | cut -d' ' -f2); wd=${wd%/repo.git}
    if [ -n "$wd" ] && [ -f "$wd/.made-by-backup" ] && [ ! -e "$T/swapped" ]; then
      echo "$wd" > "$T/swapped"
      case $FAULT in
        swap_link) mv "$wd" "$wd.moved"; ln -s "$T/outside" "$wd";;
        swap_dir)  mv "$wd" "$wd.moved"; mkdir "$wd" && echo "not yours" > "$wd/sentinel.txt";;
        swap_copy) cp -a "$wd" "$wd.copy" && mv "$wd" "$wd.moved" && mv "$wd.copy" "$wd" && echo "not yours" > "$wd/sentinel.txt";;   # R4-2: a perfect copy (new inodes)
        swap_marker_link)   # A: another directory, whose marker is a link to the run's real marker (moved away)
          mv "$wd" "$wd.moved"; mkdir "$wd" && echo "not yours" > "$wd/sentinel.txt" && ln -s "$wd.moved/.made-by-backup" "$wd/.made-by-backup";;
        swap_marker_copy)   # B: another directory, with a regular marker holding the same value
          mv "$wd" "$wd.moved"; mkdir "$wd" && echo "not yours" > "$wd/sentinel.txt" && cp "$wd.moved/.made-by-backup" "$wd/.made-by-backup";;
        swap_marker_inplace) # the run's own directory, but its marker replaced by a link to a file with the same value
          cp "$wd/.made-by-backup" "$T/outside/fake-marker"; rm "$wd/.made-by-backup"; ln -s "$T/outside/fake-marker" "$wd/.made-by-backup"
          echo "still mine" > "$wd/sentinel.txt";;
      esac
    fi;; esac;;
esac
if [ "${FAULT:-}" = gl_moves ] && case "$a" in "ls-remote "*dst.git*|*" ls-remote "*dst.git*) true;; *) false;; esac; then
  ( cd "$T" && rm -rf mv && "$REAL" init -q -b mv mv && cd mv && echo "$RANDOM$RANDOM" > m.txt && "$REAL" add . \
    && "$REAL" -c user.name=x -c user.email=x@x commit -q -m mv && "$REAL" push -q "$T/dst.git" "mv:refs/heads/moved-$RANDOM$RANDOM" ) >/dev/null 2>&1
fi
case "$a" in *" fetch "*|*" push "*|"ls-remote "*|*" ls-remote "*)
  echo "NET cfgcount=${GIT_CONFIG_COUNT:-0} key=${GIT_CONFIG_KEY_0:-} val=$( [ -n "${GIT_CONFIG_VALUE_0:-}" ] && echo set || echo none ) :: ${a%% *} ${a#* }" | cut -c1-200 >> "$T/git.log";;
esac
if [ "${FAULT:-}" = gl_hang ] && case "$a" in *ls-remote*dst.git*) true;; *) false;; esac; then sleep 120; fi
if [ "${FAULT:-}" = src_moves ] && case "$a" in *" fetch "*src.git*) true;; *) false;; esac; then
  "$REAL" "$@"; rc=$?                                   # the copy is read, THEN GitHub moves on (a run in between)
  ( cd "$T" && rm -rf mv2 && "$REAL" clone -q "$T/src.git" mv2 && cd mv2 && echo later > later.txt && "$REAL" add . \
    && "$REAL" -c user.name=x -c user.email=x@x commit -q -m later && "$REAL" push -q origin HEAD:main ) >/dev/null 2>&1
  exit $rc
fi
if [ "${FAULT:-}" = race_lease ] && case "$a" in *--force-with-lease*) true;; *) false;; esac; then
  ( cd "$T" && rm -rf r && "$REAL" init -q -b ci-log r && cd r && echo "someone else" > f.txt && "$REAL" add . \
    && "$REAL" -c user.name=x -c user.email=x@x commit -q -m race && "$REAL" push -q -f "$T/dst.git" ci-log ) >/dev/null 2>&1
fi
exec "$REAL" "$@"
EOF
  chmod +x "$T/bin/git"
  # mktemp and stat pass through, except when a test asks them to fail at one precise step
  cat > "$T/bin/mktemp" <<EOF
#!/usr/bin/env bash
d=\$($(command -v mktemp) "\$@") || exit 1
[ "\${FAULT:-}" = marker_fail ] && case "\$d" in */next72h-backup.*) mkdir "\$d/.made-by-backup";; esac   # writing the marker will fail
case "\${FAULT:-}:\$d" in      # R4-2: the directory is replaced right after mktemp made it, before the marker is written
  swap_after_mktemp_link:*/next72h-backup.*) echo "\$d" > "\$T/swapped"; mv "\$d" "\$d.moved"; ln -s "\$T/outside" "\$d";;
  swap_after_mktemp_dir:*/next72h-backup.*)  echo "\$d" > "\$T/swapped"; mv "\$d" "\$d.moved"; mkdir "\$d"; echo "not yours" > "\$d/sentinel.txt";;
  swap_after_mktemp_mimic:*/next72h-backup.*) echo "\$d" > "\$T/swapped"; mv "\$d" "\$d.moved"; mkdir -m 700 "\$d";;
esac
echo "\$d"
EOF
  cat > "$T/bin/stat" <<EOF
#!/usr/bin/env bash
last=\${@: -1}
if [ "\${FAULT:-}:\$last" = "swap_dir_after_cd:." ] && [ ! -e "\$T/swapped" ]; then
  for w in "\$T"/base/next72h-backup.??????????; do
    [ -d "\$w" ] && [ ! -L "\$w" ] && [ "\$w" != "\$T/base/next72h-backup.AAAAAAAAAA" ] || continue
    echo "\$w" > "\$T/swapped"; mv "\$w" "\$w.moved"; ln -s "\$T/outside" "\$w"; break
  done
fi
case "\${FAULT:-}:\$last" in
  swap_after_marker:*/next72h-backup.??????????)   # R4-2: between writing the marker and recording the identities
    if [ -f "\$last/.made-by-backup" ] && [ ! -e "\$T/swapped" ]; then echo "\$last" > "\$T/swapped"
      mv "\$last" "\$last.moved"; mkdir -m 700 "\$last"; cp "\$last.moved/.made-by-backup" "\$last/"; echo "not yours" > "\$last/sentinel.txt"; fi;;
  id_dir_fail:*/next72h-backup.??????????) exit 1;;
  id_mark_fail:*/.made-by-backup) exit 1;;
  # R4-5: the identities can be read while the directory is checked, then stat stops working (the marker at once,
  # the directory from its third read on): cleanup then has nothing to compare with but the empty values
  id_late_fail:*/.made-by-backup) exit 1;;
  id_late_fail:*/next72h-backup.??????????) n=\$(( \$(cat "\$T/statcount" 2>/dev/null || echo 0) + 1 )); echo \$n > "\$T/statcount"; [ \$n -le 2 ] || exit 1;;
esac
exec $(command -v stat) "\$@"
EOF
  # E5: grep's command line is recorded the same way as git's (a token or its base64 form there is a leak)
  cat > "$T/bin/grep" <<GREPSTUB
#!/usr/bin/env bash
case "\$*" in *"\$FAKE_SRC"*|*"\$FAKE_DST"*|*dGVzdC1*|*b2F1dGgyOnRlc3Qt*|*eC1hY2Nlc3MtdG9rZW46dGVzdC*) echo "ARGV_LEAK grep" >> "\$T/grep.log";; esac
exec $(command -v grep) "\$@"
GREPSTUB
  # R4-2: mv passes through, except that it can swap the directory right before cleanup moves it aside
  cat > "$T/bin/mv" <<MVSTUB
#!/usr/bin/env bash
if [ "\${FAULT:-}" = swap_before_remove ] && [ "\$1" = -T ]; then
  w=\${@: -2:1}; case "\$w" in */next72h-backup.??????????) echo "\$w" > "\$T/swapped"
    $(command -v mv) "\$w" "\$w.moved"; mkdir -m 700 "\$w"; cp "\$w.moved/.made-by-backup" "\$w/"; echo "not yours" > "\$w/sentinel.txt";; esac
fi
exec $(command -v mv) "\$@"
MVSTUB
  # R4-2: ls passes through, except that it can plant a link as the marker right after the "empty" check
  cat > "$T/bin/ls" <<LSSTUB
#!/usr/bin/env bash
$(command -v ls) "\$@"; rc=\$?
if [ "\${FAULT:-}" = swap_dir_after_check ]; then w=\${@: -1}
  case "\$w" in */next72h-backup.??????????) [ -e "\$T/swapped" ] || { echo "\$w" > "\$T/swapped"; mv "\$w" "\$w.moved"; ln -s "\$T/outside" "\$w"; };; esac
fi
if [ "\${FAULT:-}" = plant_marker_link ]; then w=\${@: -1}
  case "\$w" in */next72h-backup.??????????) [ -e "\$T/swapped" ] || { echo "\$w" > "\$T/swapped"; ln -s "\$T/outside/planted" "\$w/.made-by-backup"; };; esac
fi
exit \$rc
LSSTUB
  # R4-7: find passes through, except that it can swap the folder's PATH for a link to outside right when the removal
  # of its entries starts (the process is already inside the folder)
  cat > "$T/bin/find" <<FINDSTUB
#!/usr/bin/env bash
if [ "\${FAULT:-}" = inside_delete_swap ] && [ "\$1" = . ]; then
  w=\$PWD
  if [ "\${w%.removing}" != "\$w" ] && [ ! -e "\$T/swapped" ]; then echo "\$w" > "\$T/swapped"; $(command -v mv) "\$w" "\$w.moved2"; ln -s "\$T/outside" "\$w"; fi
fi
exec $(command -v find) "\$@"
FINDSTUB
  # R4-8: df passes through, except that it can report too little space (at the start, or only from its 2nd call on)
  cat > "$T/bin/df" <<DFSTUB
#!/usr/bin/env bash
n=\$(( \$(cat "\$T/df.n" 2>/dev/null || echo 0) + 1 )); echo \$n > "\$T/df.n"
case "\${FAULT:-}" in
  disk_low) printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\nfake 2000000 1000000 1048576 50%% /\n'; exit 0;;
  disk_scan) [ \$n -ge 2 ] && { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\nfake 2000000 1000000 307200 90%% /\n'; exit 0; };;
  df_broken) echo "df: cannot read" >&2; exit 1;;
esac
exec $(command -v df) "\$@"
DFSTUB
  chmod +x "$T/bin/df"
  # R4-7: a remote command that never answers (rate limit, dead connection)
  if [ "${FAULT:-}" = gl_hang ]; then :; fi
  chmod +x "$T/bin/mktemp" "$T/bin/stat" "$T/bin/grep" "$T/bin/mv" "$T/bin/ls" "$T/bin/find"
  mkdir -p "$T/base"
  export SRC_URL="file://$T/src.git" DST_URL="file://$T/dst.git" BACKUP_TMPDIR="$T/base" BACKUP_DATE=2026-12-13
  export SRC_TOKEN=$FAKE_SRC GITLAB_TOKEN=$FAKE_DST GITLAB_REPO=next72h-vault/next72h-backup
  # R4-6: the fake values are NOT exported: the stubs carry them written into their own text, so that the environment
  # of every process can be checked for them (a value that was exported here would be everywhere and prove nothing)
  for f in "$T"/bin/*; do
    sed -i "s|\"\$FAKE_SRC\"|$FAKE_SRC|g; s|\"\$FAKE_DST\"|$FAKE_DST|g" "$f"
    { head -1 "$f"; envcheck; tail -n +2 "$f"; } > "$f.new" && mv "$f.new" "$f" && chmod +x "$f"
  done
  unset FAULT RUNNER_TEMP
  # files that must never be touched: a directory outside the allowed base, and neighbours inside the base
  mkdir -p "$T/outside/sub" "$T/base/next72h-backup.AAAAAAAAAA"
  echo keep > "$T/outside/keep.txt"; echo keep > "$T/outside/sub/deep.txt"
  echo neighbour > "$T/base/neighbour.txt"; echo look-alike > "$T/base/next72h-backup.AAAAAAAAAA/mine.txt"
  echo "== $CUR"
}
run() { ( cd "$T" && PATH="$T/bin:$PATH" bash "$SUT/ci/backup.sh" ) > "$T/out.txt" 2>&1; RC=$?
  # R4-5: for tests/backup/mutations.sh: every output of the code under test, so the harness can see how far it ran
  if [ -n "${WITNESS_LOG:-}" ]; then { echo "== run ($CUR) exit $RC"; cat "$T/out.txt"; } >> "$WITNESS_LOG"; fi; }

ALLB="main phase-1.5-archive-hardening starfighter-files samples-out ci-log ci-log-update shorts-log shorts-out media-out ai-trial out-barca-tiko"
same_all() { for b in $ALLB; do [ "$(dref refs/heads/$b)" = "$(sref refs/heads/$b)" ] || return 1; done; }

# ---------------------------------------------------------------------------------------------------------------
if want first; then setup first_backup
  run
  check '[ "$RC" = 0 ]' "exit 0"
  check 'has "backup complete"' "says complete"
  check 'same_all' "main and every branch on GitLab exactly as on GitHub"
  check '[ "$(dref refs/tags/backup/main/2026-12-13)" = "$(sref main)" ]' "dated tag backup/main/2026-12-13 on GitHub's main"
  check '[ "$(ls -A "$T/base" | sort | tr "\n" " ")" = "neighbour.txt next72h-backup.AAAAAAAAAA " ]' "its own working directory is removed; nothing else in the base is"
  check '[ "$(cat "$T/base/next72h-backup.AAAAAAAAAA/mine.txt")" = look-alike ]' "a look-alike directory in the base is untouched"
fi

if want same_day; then setup same_day
  run; T1=$(dref refs/tags/backup/main/2026-12-13)
  run
  check '[ "$RC" = 0 ] && has "tag backup/main/2026-12-13: already on GitLab for this commit"' "a second run the same day with the same main: tag kept, nothing new"
  check '[ -z "$(dref refs/tags/backup/main/2026-12-13-2)" ]' "no second tag for the same commit"
  commit_on main "later the same day" >/dev/null 2>&1
  run
  check '[ "$RC" = 0 ]' "exit 0 after main moved on the same day"
  check '[ "$(dref refs/tags/backup/main/2026-12-13)" = "$T1" ]' "the first tag of the day is not moved"
  check '[ "$(dref refs/tags/backup/main/2026-12-13-2)" = "$(sref main)" ]' "the new main gets backup/main/2026-12-13-2"
  check '[ "$(dref refs/heads/main)" = "$(sref main)" ]' "main fast-forwarded on GitLab"
fi

if want taken_names; then setup taken_names
  run; commit_on main a >/dev/null 2>&1; run; commit_on main b >/dev/null 2>&1; run
  check '[ "$(dref refs/tags/backup/main/2026-12-13-3)" = "$(sref main)" ] && [ -n "$(dref refs/tags/backup/main/2026-12-13-2)" ]' "third commit of the day gets -3; -2 stays"
fi

if want next_week; then setup next_week
  run; T1=$(dref refs/tags/backup/main/2026-12-13)
  commit_on main "next week" >/dev/null 2>&1; export BACKUP_DATE=2026-12-20; run
  check '[ "$RC" = 0 ] && [ "$(dref refs/tags/backup/main/2026-12-13)" = "$T1" ] && [ "$(dref refs/tags/backup/main/2026-12-20)" = "$(sref main)" ]' "a new week adds a tag; last week's stays"
fi

if want rewritten_main; then setup rewritten_main
  run; OLD=$(dref refs/heads/main); T1=$(dref refs/tags/backup/main/2026-12-13)
  # someone replaces main on GitHub with a different history
  ( cd "$T" && rm -rf rw && "$REALGIT" init -q -b main rw && cd rw && echo evil > data.txt && "$REALGIT" add . \
    && "$REALGIT" -c user.name=x -c user.email=x@x commit -q -m rewritten && "$REALGIT" push -q -f "$T/src.git" main ) >/dev/null 2>&1
  export BACKUP_DATE=2026-12-20; run
  NEW=$(sref main)
  check '[ "$RC" = 1 ]' "exit 1"
  check 'has "main on GitHub was REWRITTEN"' "says main was rewritten"
  check '[ "$(dref refs/heads/main)" = "$OLD" ]' "GitLab's main is left exactly as it was"
  check '[ "$(dref refs/heads/diverged/main-2026-12-20-${NEW:0:12})" = "$NEW" ]' "GitHub's new main kept as diverged/main-<date>-<sha>"
  check '[ "$(dref refs/tags/backup/main/2026-12-13)" = "$T1" ]' "last week's tag untouched"
  check '[ "$(dref refs/tags/backup/main/2026-12-20)" = "$NEW" ]' "this week's tag records what GitHub had"
  check 'd cat-file -e "$OLD^{commit}" 2>/dev/null && d merge-base --is-ancestor "$OLD~2" "$OLD"' "the old history is still complete on GitLab"
fi

if want replaceable; then setup replaceable
  run; orphan ci-log "v2 ci-log"; orphan out-barca-tiko "v2 video"; run
  check '[ "$RC" = 0 ]' "exit 0"
  check '[ "$(dref refs/heads/ci-log)" = "$(sref ci-log)" ] && [ "$(dref refs/heads/out-barca-tiko)" = "$(sref out-barca-tiko)" ]' "branches the code rebuilds are replaced"
fi

if want not_replaceable; then setup not_replaceable
  run; OLD=$(dref refs/heads/starfighter-files)
  ( cd "$T/w" && "$REALGIT" fetch -q && "$REALGIT" checkout -q -B starfighter-files main && echo z > other.txt && "$REALGIT" add . \
    && "$REALGIT" commit -q -m rewritten && "$REALGIT" push -q -f origin starfighter-files ) >/dev/null 2>&1
  orphan samples-out "rebuilt by hand"
  run
  check '[ "$RC" = 1 ]' "exit 1"
  check '[ "$(dref refs/heads/starfighter-files)" = "$OLD" ]' "a branch with its own history is not replaced"
  check 'has "not copied" && has "heads/starfighter-files" && has "heads/samples-out"' "both named as not copied"
  check '[ "$(dref refs/heads/main)" = "$(sref main)" ] && [ -n "$(dref refs/tags/backup/main/2026-12-13)" ]' "main and the tag are still backed up"
fi

if want branch_rejected; then setup branch_rejected
  # an update hook refuses ONE ref (as a size limit would): only --atomic keeps the others from being applied
  printf '%s\n' '#!/usr/bin/env bash' '[ "$1" = refs/heads/out-barca-tiko ] && { echo "too large" >&2; exit 1; }; exit 0' > "$T/dst.git/hooks/update"
  chmod +x "$T/dst.git/hooks/update"
  run
  check '[ "$RC" = 1 ]' "exit 1: not reported as a full success"
  check 'has "backup NOT complete" && ! has "backup complete:"' "says not complete"
  check 'has "heads/out-barca-tiko"' "names the branch that did not arrive"
  check '[ -z "$(d for-each-ref)" ]' "D19-A/D20-A: one atomic push, so a refused ref means nothing of it applied (no skip list)"
  check '[ "$(grep "^NET" "$T/git.log" | grep -c " push ")" = 1 ]' "D20-A: exactly one push in the run (no second try)"
fi

if want gitlab_down; then setup gitlab_down
  run; BEFORE=$(d for-each-ref --format='%(refname) %(objectname)')
  commit_on main more >/dev/null 2>&1
  export DST_URL="file://$T/missing.git"; run
  check '[ "$RC" = 1 ] && has "could not reach GitLab"' "GitLab unreachable: exit 1 and says so"
  check '[ "$(d for-each-ref --format="%(refname) %(objectname)")" = "$BEFORE" ]' "the existing backup is untouched"
fi

if want github_down; then setup github_down
  run; BEFORE=$(d for-each-ref --format='%(refname) %(objectname)')
  export SRC_URL="file://$T/missing.git"; run
  check '[ "$RC" = 1 ] && has "could not read the source"' "GitHub unreachable: exit 1, nothing sent"
  check '[ "$(d for-each-ref --format="%(refname) %(objectname)")" = "$BEFORE" ]' "the existing backup is untouched"
fi

if want never_deletes; then setup never_deletes
  run
  ( cd "$T" && rm -rf x && "$REALGIT" init -q -b gone x && cd x && echo g > g.txt && "$REALGIT" add . \
    && "$REALGIT" -c user.name=x -c user.email=x@x commit -q -m g && "$REALGIT" push -q "$T/dst.git" gone && "$REALGIT" push -q "$T/dst.git" gone:refs/tags/old-tag ) >/dev/null 2>&1
  s branch -D -q out-barca-tiko 2>/dev/null; s branch -D -q shorts-out
  run
  check '[ -n "$(dref refs/heads/gone)" ] && [ -n "$(dref refs/tags/old-tag)" ]' "refs only on GitLab are kept"
  check '[ -n "$(dref refs/heads/out-barca-tiko)" ] && [ -n "$(dref refs/heads/shorts-out)" ]' "branches deleted on GitHub stay on GitLab"
fi

if want lease; then setup lease
  run; export FAULT=race_lease; orphan ci-log "v2 ci-log"; run
  check '[ "$RC" = 1 ]' "exit 1"
  check '[ "$(d log -1 --format=%s ci-log)" = race ]' "a branch changed on GitLab after it was read is not overwritten"
  check 'has "heads/ci-log"' "named as not copied"
fi

if want credentials; then setup credentials
  run
  check '! grep -q ARGV_LEAK "$T/git.log"' "no token on any git command line"
  check '[ ! -e "$T/grep.log" ]' "E5: no token or base64 form on grep's command line (the final credential check)"
  check '[ "$(grep -c "^NET" "$T/git.log")" -ge 5 ] && ! grep "^NET" "$T/git.log" | grep -qv "cfgcount=1 key=http\.file://.*\.extraheader val=set"' "every fetch, push and ls-remote got its credential through GIT_CONFIG_* only"
  check 'grep "^NET" "$T/git.log" | grep "fetch" | grep -q "key=http.file://$T/src.git.extraheader" && grep "^NET" "$T/git.log" | grep "push" | grep -vq "src.git.extraheader"' "the GitHub credential goes only to GitHub, the GitLab one only to GitLab"
  check '! grep -rqF -e "$FAKE_SRC" -e "$FAKE_DST" "$T/out.txt" "$T/dst.git" "$T/src.git" 2>/dev/null' "no token in the output or in either repository"
  check '! d config --list --show-origin | grep "^file:" | grep -qiE "extraheader|credential"' "no credential stored in any config file"
  check 'grep -q "^unset SRC_B64 DST_B64" "$SUT/ci/backup.sh" && grep -q "^unset SRC_TOKEN GITLAB_TOKEN$" "$SUT/ci/backup.sh"' "raw tokens unset right after the header values are made; header values unset before the end (R4-6)"
fi

if want not_set_up; then setup not_set_up
  unset GITLAB_TOKEN; run
  check '[ "$RC" = 1 ] && has "backup not set up"' "missing secret: exit 1, says so"
fi

if want workflow; then CUR=workflow; echo "== workflow"
  Y="$SUT/.github/workflows/backup.yml"
  check '! grep -nE -- "--force|--mirror|--prune|push .* :refs|--delete" "$Y"' "backup.yml itself forces, mirrors, prunes or deletes nothing"
  check '! grep -nE "x-access-token:\\$\\{\\{|oauth2:\\$\\{\\{|https://[^ ]*\\$\\{\\{ *secrets" "$Y"' "no secret inside a URL in backup.yml"
  check 'grep -q "persist-credentials: false" "$Y"' "checkout keeps no credential"
  check 'grep -qE "uses: actions/checkout@[0-9a-f]{40} " "$Y"' "checkout pinned to a full SHA"
  check 'grep -q "^  contents: read" "$Y"' "token permissions: contents read"
  check '! grep -vE "^ *#" "$SUT/ci/backup.sh" | grep -E "(push|fetch|clone)[^#]*(--mirror|--prune|--delete| -d | \"?:refs/)"' "backup.sh never mirrors, prunes or deletes in a git push/fetch/clone"
  # R4-7: the only removal is cleanup's, of the entries of the folder it has entered and checked (never through a path)
  check '[ "$(grep -vE "^ *#" "$SUT/ci/backup.sh" | grep -c "rm -")" = 1 ] && grep -qxF "  find . -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2> /dev/null" "$SUT/ci/backup.sh"' "the only removal in backup.sh is the guarded one in cleanup()"
  check '[ "$(grep -cE -- "--force|-f " "$SUT/ci/backup.sh" | head -1)" -ge 1 ] && ! grep -nE "push[^#]*(--force[^-]| -f )" "$SUT/ci/backup.sh"' "the only force in backup.sh is --force-with-lease"
fi

# ---------------- S3: nothing newly reachable on GitLab without passing the secret check (patterns only, D8) ----------------
FAKE_GH="ghp_$(printf 'S3fakeTOKENnotREAL%018d' 0)"        # a GitHub token SHAPE (40 chars), not a real token
branch_with() {   # BRANCH FILE CONTENT [MESSAGE]: a new branch from main with one file, pushed to the source
  w fetch -q origin && w checkout -q -B "$1" origin/main && printf '%s\n' "$3" > "$T/w/$2" && w add -A \
    && w commit -q -m "${4:-add $2}" && w push -q origin "$1" >/dev/null 2>&1
}
not_on_gitlab() { ! d cat-file -e "$1" 2>/dev/null; }
foreign_thin_bundle() {   # FILE: a thin bundle whose prerequisite commit exists only in a throw-away repository
  ( cd "$T" && rm -rf fb && "$REALGIT" init -q -b x fb && cd fb && echo 1 > a && "$REALGIT" add a \
    && "$REALGIT" -c user.name=f -c user.email=f@x commit -q -m one && echo 2 > a && "$REALGIT" -c user.name=f -c user.email=f@x commit -qam two \
    && "$REALGIT" bundle create "$1" HEAD~1..HEAD ) >/dev/null 2>&1
}
at_paths() {   # BRANCH TEXT PATH...: a branch from main where the SAME blob (TEXT) sits at every PATH, pushed to the source
  local oid; oid=$(printf '%s\n' "$2" | "$REALGIT" -C "$T/w" hash-object -w --stdin) || return 1
  w fetch -q origin && w checkout -q -B "$1" origin/main || return 1
  local b=$1; shift 2
  for p in "$@"; do w update-index --add --cacheinfo "100644,$oid,$p" || return 1; done
  w commit -q -m "one blob, $# paths" && w push -q -f origin "$b" >/dev/null 2>&1
}
if want s3_secret_new_branch; then setup s3_secret_new_branch
  branch_with leaky notes.txt "key = $FAKE_GH"; BLOB=$(s rev-parse leaky:notes.txt)
  run
  check '[ "$RC" = 1 ] && has "S3: heads/leaky held back"' "S3: a new branch with a token shape is held back, and the run fails"
  check '[ -z "$(dref refs/heads/leaky)" ] && not_on_gitlab $BLOB' "S3: neither the branch nor the blob reached GitLab"
  check '[ "$(dref refs/heads/main)" = "$(sref main)" ] && [ "$(dref refs/heads/ci-log)" = "$(sref ci-log)" ] && [ -n "$(dref refs/tags/backup/main/2026-12-13)" ]' "S3: everything else is backed up in the same atomic push"
  check '! grep -qF "$FAKE_GH" "$T/out.txt"' "S3: the finding is not printed"
fi
if want s3_secret_on_main; then setup s3_secret_on_main
  run; OLDMAIN=$(dref refs/heads/main)
  commit_on main "token: $FAKE_GH" >/dev/null 2>&1
  run
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && has "S3: tags/backup/main/2026-12-13-2 held back"' "S3: main and its new dated tag are held back"
  check '[ "$(dref refs/heads/main)" = "$OLDMAIN" ] && not_on_gitlab "$(sref main)"' "S3: GitLab keeps its main; the new commit is not there"
fi
if want s3_secret_in_message; then setup s3_secret_in_message
  branch_with msgleak ok.txt "clean" "debug $FAKE_GH"
  run
  check '[ "$RC" = 1 ] && has "S3: heads/msgleak held back" && [ -z "$(dref refs/heads/msgleak)" ]' "S3: a token shape in a commit message is caught"
fi
if want s3_secret_in_tag; then setup s3_secret_in_tag
  ( cd "$T/w" && "$REALGIT" fetch -q && "$REALGIT" tag -a v1 -m "release $FAKE_GH" origin/main && "$REALGIT" push -q origin v1 ) >/dev/null 2>&1
  run
  check '[ "$RC" = 1 ] && has "S3: tags/v1 held back" && [ -z "$(dref refs/tags/v1)" ]' "S3: a token shape in an annotated tag message is caught"
  check '[ "$(dref refs/heads/main)" = "$(sref main)" ]' "S3: main still backed up"
fi
if want s3_secret_in_path; then setup s3_secret_in_path
  branch_with pathleak "$FAKE_GH.txt" "clean content"
  run
  check '[ "$RC" = 1 ] && has "S3: heads/pathleak held back"' "S3: a token shape in a file NAME is caught"
fi
if want s3_already_exposed; then setup s3_already_exposed
  # the secret is already reachable on GitLab (an older backup): it is not blocked again, new clean work on top is copied
  branch_with old leak.txt "x $FAKE_GH"; s update-ref refs/heads/old2 "$(s rev-parse old)"
  ( cd "$T" && "$REALGIT" -C "$T/src.git" push -q "$T/dst.git" old:refs/heads/old ) >/dev/null 2>&1
  s branch -D -q old2; w fetch -q origin && w checkout -q -B feat origin/old && echo clean > "$T/w/f.txt" && w add -A && w commit -q -m f && w push -q origin feat >/dev/null 2>&1
  run
  check '[ "$(dref refs/heads/feat)" = "$(sref feat)" ]' "S3: clean work on top of an already-exposed commit is copied (only newly reachable objects are checked)"
fi
if want s3_unscannable; then setup s3_unscannable
  # a thin git bundle cannot be checked without its base: unscannable counts as a finding
  foreign_thin_bundle "$T/thin.bundle"     # R4-8: its base is in no repository the backup has (truly unscannable)
  ( cd "$T/w" && "$REALGIT" fetch -q && "$REALGIT" checkout -q -B bun origin/main \
    && cp "$T/thin.bundle" x.bundle && "$REALGIT" add x.bundle && "$REALGIT" commit -q -m b && "$REALGIT" push -q origin bun ) >/dev/null 2>&1
  run
  check '[ "$RC" = 1 ] && has "S3: something could not be checked (unscannable): nothing is pushed" && [ -z "$(dref refs/heads/bun)" ] && [ -z "$(dref refs/heads/main)" ]' "S3: an object that cannot be checked stops the whole copy (R3-1 (5))"
fi
if want s3_scanner_missing; then setup s3_scanner_missing
  mkdir -p "$T/sut/ci" && cp "$SUT/ci/backup.sh" "$T/sut/ci/"; SAVED_SUT=$SUT; SUT=$T/sut; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: the secret check could not be completed: nothing is pushed" && has "nothing to push"' "S3: without the scanner nothing at all is pushed"
  check '[ -z "$(d for-each-ref)" ]' "S3: GitLab untouched"
fi
if want s3_gitlab_moves; then setup s3_gitlab_moves
  run; BEFORE=$(d for-each-ref --format='%(refname) %(objectname)' | grep -v moved-); commit_on main more >/dev/null 2>&1
  export FAULT=gl_moves; run; unset FAULT
  check '[ "$RC" = 1 ] && has "GitLab history incomplete: not pushing"' "S3: GitLab changing while it is read stops the run (read twice, then fail closed)"
  check '[ "$(d for-each-ref --format="%(refname) %(objectname)" | grep -v moved-)" = "$BEFORE" ]' "S3: nothing pushed"
fi
if want s3_static; then CUR=s3_static; echo "== s3_static"
  B="$SUT/ci/backup.sh"
  check '! grep -q BACKUP_SKIP_REFS "$B" "$SUT/.github/workflows/backup.yml"' "D19-A: no skip list anywhere"
  check '[ "$(grep -v "^ *#" "$B" | grep -cF "push --porcelain")" = 1 ] && grep -qF "push --porcelain --atomic --no-follow-tags" "$B"' "D20-A: one push command, atomic, porcelain, no tag following"
  check 'grep -q "/usr/bin/python3 -I -S \"\$HERE/secretscan.py\" --objects" "$B" && grep -q "< /dev/null" "$B"' "P-5/D8: the scanner runs with the system python -I -S, patterns only (no values given)"
  check 'grep -qF "+refs/*:refs/gitlab/*" "$B" && ! grep -v "^ *#" "$B" | grep -F "push" | grep -qF "refs/gitlab"' "refs/gitlab/* is read, never pushed"
fi

if want p1_verify_step; then CUR=p1_verify_step; echo "== p1_verify_step"
  # the verification step of backup.yml, run exactly as written, on the real files and on a changed copy
  STEP=$(awk '/name: Verify the code that will receive the keys/{f=1;next} f && /run: \|/{r=1;next} r && /^      - name:/{exit} r' "$SUT/.github/workflows/backup.yml")
  check '( cd "$SUT" && bash -c "$STEP" ) >/dev/null 2>&1' "P-1: the verification step passes on the reviewed files"
  T=$(mktemp -d /tmp/bk.XXXXXX); MADE+=("$T"); mkdir -p "$T/ci"; cp "$SUT/ci/backup.sh" "$SUT/ci/secretscan.py" "$T/ci/"
  echo "# changed" >> "$T/ci/backup.sh"
  check '! ( cd "$T" && bash -c "$STEP" ) >/dev/null 2>&1' "P-1: one changed byte in backup.sh stops the job before any key is given"
  cp "$SUT/ci/backup.sh" "$T/ci/"; echo "# changed" >> "$T/ci/secretscan.py"
  check '! ( cd "$T" && bash -c "$STEP" ) >/dev/null 2>&1' "P-1: a changed secretscan.py stops it too"
fi

# ---------------- the working directory: only a directory this run made is ever removed ----------------
tree_sum() { ( cd "$T/outside" && find . -type f -o -type l | sort | xargs -r sha256sum ) | sha256sum; }
for CASE in empty root etc home relative dotdot symlink missing file usr runner_root; do
  if want "path_$CASE"; then setup "path_$CASE"
    ln -s "$T/outside" "$T/link"; echo f > "$T/afile"
    BEFORE=$(tree_sum); DBEFORE=$(d for-each-ref --format='%(refname) %(objectname)')
    case $CASE in
      empty) export BACKUP_TMPDIR="";; root) export BACKUP_TMPDIR=/;; etc) export BACKUP_TMPDIR=/etc;;
      home) export BACKUP_TMPDIR="$HOME";; relative) export BACKUP_TMPDIR=base;; dotdot) export BACKUP_TMPDIR="$T/base/../outside";;
      symlink) export BACKUP_TMPDIR="$T/link";; missing) export BACKUP_TMPDIR="$T/nothing-here";; file) export BACKUP_TMPDIR="$T/afile";;
      usr) export BACKUP_TMPDIR=/usr;; runner_root) unset BACKUP_TMPDIR; export RUNNER_TEMP=/;;
    esac
    ETC_BEFORE=$(ls -A /etc | grep -c next72h-backup); run
    check '[ "$RC" = 1 ] && has "unsafe working directory base" && has "nothing was done"' "refused: $CASE"
    check '! grep -q "^NET" "$T/git.log" 2>/dev/null' "no fetch or push happened"
    check '[ "$(tree_sum)" = "$BEFORE" ] && [ -f "$T/outside/keep.txt" ]' "files outside the allowed base unchanged"
    check '[ "$(d for-each-ref --format="%(refname) %(objectname)")" = "$DBEFORE" ]' "GitLab untouched"
    check '[ "$(ls -A /etc | grep -c next72h-backup)" = "$ETC_BEFORE" ] && [ -z "$(ls -A / | grep next72h-backup)" ]' "nothing created in / or /etc"
  fi
done

if want path_runner_temp; then setup path_runner_temp
  mkdir -p "$T/rt"; unset BACKUP_TMPDIR; export RUNNER_TEMP="$T/rt"; run
  check '[ "$RC" = 0 ] && [ -z "$(ls -A "$T/rt")" ]' "RUNNER_TEMP is used when no base is given, and left empty"
fi

if want path_swapped_dir; then setup path_swapped_dir
  export FAULT=swap_dir; run; W=$(cat "$T/swapped")
  check '[ -f "$W/sentinel.txt" ] && [ "$(cat "$W/sentinel.txt")" = "not yours" ]' "a directory that replaced the working directory is not removed"
  check 'has "not removing" && has "it is not the directory this run created"' "and the run says why"
  check '[ "$RC" = 1 ]' "exit 1"
fi

for SW in marker_link marker_copy; do
  if want "path_swapped_$SW"; then setup "path_swapped_$SW"
    BEFORE=$(tree_sum); export FAULT=swap_$SW; run; W=$(cat "$T/swapped")
    check '[ -d "$W" ] && [ ! -L "$W" ] && [ "$(cat "$W/sentinel.txt")" = "not yours" ]' "the replacing directory and its content are not removed"
    check '[ -e "$W/.made-by-backup" ] && [ -d "$W.moved" ] && [ -f "$W.moved/.made-by-backup" ]' "its marker and the moved original are not removed either"
    check 'has "not removing $W: it is not the directory this run created"' "refused because it is another directory"
    check '[ "$(tree_sum)" = "$BEFORE" ]' "files outside the base unchanged"
    check '[ "$RC" = 1 ]' "exit 1"
  fi
done
if want path_swapped_marker_inplace; then setup path_swapped_marker_inplace
  export FAULT=swap_marker_inplace; run; W=$(cat "$T/swapped")
  check '[ -L "$W/.made-by-backup" ] && [ -f "$T/outside/fake-marker" ] && [ -f "$W/sentinel.txt" ]' "a marker that became a symbolic link stops the removal"
  check 'has "its marker is missing, not a regular file, or a symbolic link"' "and the reason is given"
fi

# ---------------- R4-2: the directory swapped at the other moments (after mktemp, after the marker, before removal) -------
if want r42_swap_after_mktemp; then
  for k in link dir; do setup "r42_swap_after_mktemp_$k"
    BEFORE=$(tree_sum); export FAULT=swap_after_mktemp_$k; run; W=$(cat "$T/swapped")
    check '[ "$RC" = 1 ] && has "is not the one mktemp just made" && has "nothing was done"' "R4-2 ($k): a swap right after mktemp is caught before the marker is written"
    check '[ "$(tree_sum)" = "$BEFORE" ] && [ ! -e "$T/outside/.made-by-backup" ] && [ ! -e "$T/outside/repo.git" ]' "R4-2 ($k): nothing is written outside (no marker, no repository through the link)"
    check '[ -e "$W" ] && [ -d "$W.moved" ] && ! grep -q "^NET" "$T/git.log" 2>/dev/null' "R4-2 ($k): nothing is removed, fetched or pushed"
    [ $k = dir ] && check '[ "$(cat "$W/sentinel.txt")" = "not yours" ]' "R4-2 (dir): the other directory keeps its content"
  done
  setup r42_swap_after_mktemp_mimic
  BEFORE=$(tree_sum); export FAULT=swap_after_mktemp_mimic; run; W=$(cat "$T/swapped")
  # documented LIMIT: an empty directory of the same user with mode 700 put in place within that instant cannot be told
  # apart from the one mktemp made; the run then works in it. Still: nothing outside the base, nothing else removed.
  check '[ "$(tree_sum)" = "$BEFORE" ] && [ -d "$W.moved" ] && [ -f "$T/base/neighbour.txt" ] && [ -f "$T/base/next72h-backup.AAAAAAAAAA/mine.txt" ]' "R4-2 (limit): a perfect look-alike swap stays inside the base and removes nothing else"
fi
if want r42_marker_planted_link; then setup r42_marker_planted_link
  BEFORE=$(tree_sum); export FAULT=plant_marker_link; run; W=$(cat "$T/swapped")
  check '[ "$RC" = 1 ] && has "could not mark the working directory: nothing was done"' "R4-2: a link planted as the marker is never written through (noclobber), exit $RC"
  check '[ ! -e "$T/outside/planted" ] && [ "$(tree_sum)" = "$BEFORE" ] && ! grep -q "^NET" "$T/git.log" 2>/dev/null' "R4-2: nothing is written outside; no fetch or push"
fi
# R4-5: the directory turned into a link AFTER the first check, before the marker (the window the review found)
if want r45_dir_link_before_marker; then
  for F in swap_dir_after_check swap_dir_after_cd; do setup "r45_dir_link_before_marker_$F"
    BEFORE=$(tree_sum); export FAULT=$F; run; W=$(cat "$T/swapped" 2>/dev/null)
    check '[ -n "$W" ] && [ -L "$W" ]' "R4-5 ($F, setup): the path was turned into a link to a folder outside"
    check '[ "$(tree_sum)" = "$BEFORE" ] && [ ! -e "$T/outside/.made-by-backup" ] && [ ! -e "$T/outside/repo.git" ]' "R4-5 ($F): NOTHING is created outside (no marker, no repository)"
    check '[ "$RC" = 1 ] && has "nothing was done"' "R4-5 ($F): the run stops (exit $RC)"
    check '[ ! -e "$W.moved/repo.git" ] && ! grep -q "^NET" "$T/git.log" 2>/dev/null' "R4-5 ($F): no git init, no fetch, no push"
    check '[ -L "$W" ] && [ -d "$W.moved" ] && [ ! -e "$W.removing" ] && has "not removing"' "R4-5 ($F): no cleanup: neither the link nor the real directory is removed or moved"
  done
fi
if want r42_swap_after_marker; then setup r42_swap_after_marker
  BEFORE=$(tree_sum); export FAULT=swap_after_marker; run; W=$(cat "$T/swapped")
  check '[ "$RC" = 1 ] && has "changed while it was being marked" && has "nothing was done"' "R4-2: a swap between the marker and recording the identity is caught (exit $RC)"
  check '[ -f "$W/sentinel.txt" ] && [ -d "$W.moved" ] && [ "$(tree_sum)" = "$BEFORE" ] && ! grep -q "^NET" "$T/git.log" 2>/dev/null' "R4-2: neither directory is removed; nothing outside changed; no fetch or push"
fi
if want r42_swap_before_remove; then setup r42_swap_before_remove
  BEFORE=$(tree_sum); export FAULT=swap_before_remove; run; W=$(cat "$T/swapped")
  check 'has "what was moved aside to $W.removing is not the directory this run created"' "R4-2: a directory swapped in just before removal is moved aside, found foreign, and NOT removed"
  check '[ "$(cat "$W.removing/sentinel.txt")" = "not yours" ] && [ -d "$W.moved" ] && [ "$(tree_sum)" = "$BEFORE" ]' "R4-2: its content is intact; nothing outside changed"
fi
if want r42_swap_midrun; then setup r42_swap_midrun
  BEFORE=$(tree_sum); export FAULT=swap_copy; run; W=$(cat "$T/swapped")
  check '[ "$RC" = 1 ] && has "is no longer the one this run created (before the secret check)"' "R4-2: a copy swapped in during the run is caught at the next checkpoint (exit $RC)"
  check '[ ! -e "$W/s3" ] && ! grep -q ":: push" "$T/git.log" && [ "$(cat "$W/sentinel.txt")" = "not yours" ] && [ -d "$W.moved" ] && [ "$(tree_sum)" = "$BEFORE" ]' "R4-2: nothing more is written into it, nothing is pushed, neither directory is removed"
fi
if want r42_checkpoints; then CUR=r42_checkpoints; echo "== r42_checkpoints"
  for st in "before the local copy" "before the secret check" "before the push"; do
    check 'grep -q "still_ours \"$st\"" "$SUT/ci/backup.sh"' "R4-2: the identity is checked again $st"
  done
fi

# ---------------- the directory exists but its identity could not be proven: it is never removed ----------------
for F in marker_fail id_dir_fail id_mark_fail id_late_fail; do
  if want "ident_$F"; then setup "ident_$F"
    export FAULT=$F; run
    W=$(ls -d "$T"/base/next72h-backup.?????????? 2>/dev/null | grep -v '/next72h-backup.AAAAAAAAAA$' | head -1)   # not the look-alike
    check '[ "$RC" = 1 ] && has "nothing was done"' "exit 1, nothing done"
    check '[ -n "$W" ] && [ -d "$W" ]' "the directory whose identity could not be proven is left in place"
    check 'has "WARNING: could not clean up safely: not removing $W"' "a clear warning names it"
    check '! grep -qiE "unbound variable|command not found|syntax error" "$T/out.txt"' "no shell error (unbound variable or other) on the failure path"
    check '! grep -q "^NET" "$T/git.log" 2>/dev/null' "no fetch or push"
    check '[ -f "$T/base/neighbour.txt" ] && [ -f "$T/base/next72h-backup.AAAAAAAAAA/mine.txt" ]' "neighbours untouched"
  fi
done
if want ident_messages; then CUR=ident_messages; echo "== ident_messages"
  L_CLEAN=$(grep -n "^cleanup() {" "$SUT/ci/backup.sh" | cut -d: -f1)
  for v in WORK_ID MARK_ID OWNER; do
    check '[ -n "$(grep -n "^$v=\"\"$" "$SUT/ci/backup.sh" | cut -d: -f1)" ] && [ "$(grep -n "^$v=\"\"$" "$SUT/ci/backup.sh" | cut -d: -f1)" -lt "$L_CLEAN" ]' "$v is set to empty before cleanup() is defined"
  done
  check 'grep -q "its identity was never fully recorded" "$SUT/ci/backup.sh"' "the reason exists in cleanup()"
  check '[ "$(grep -n "^trap cleanup EXIT" "$SUT/ci/backup.sh" | cut -d: -f1)" -eq "$(( $(grep -n "^WORK=\$(mktemp" "$SUT/ci/backup.sh" | cut -d: -f1) + 1 ))" ]' "the EXIT trap is installed on the line right after mktemp"
  check '[ "$(grep -n "^cleanup() {" "$SUT/ci/backup.sh" | cut -d: -f1)" -lt "$(grep -n "^WORK=\$(mktemp" "$SUT/ci/backup.sh" | cut -d: -f1)" ]' "cleanup() is defined before the directory is created"
fi

# ---------------- KEEP keeps test directories only when it is exactly 1 ----------------
if want keep_flag; then CUR=keep_flag; echo "== keep_flag"
  for v in yes 0 true 1; do
    o=$(KEEP=$v bash "$0" not_set_up 2>&1); d=$(printf '%s' "$o" | sed -n 's/^kept: //p')
    if [ "$v" = 1 ]; then check '[ -n "$d" ] && [ -d "$d" ] && [ -d "$d/src.git" ] && [ -f "$d/out.txt" ]' "KEEP=1 keeps the directory, with the test's files in it"
    else check '[ -z "$d" ] && ! printf "%s" "$o" | grep -q "^kept:"' "KEEP=$v does not keep anything"; fi
    for k in $d; do case $k in /tmp/bk.??????) [ -d "$k" ] && [ ! -L "$k" ] && rm -rf -- "$k";; esac; done   # whatever was kept, even by a broken KEEP check
    [ "$v" = 1 ] && check '[ ! -e "$d" ]' "and it is removed after the check"
  done
fi

if want path_swapped_link; then setup path_swapped_link
  BEFORE=$(tree_sum); export FAULT=swap_link; run; W=$(cat "$T/swapped")
  check '[ -L "$W" ] && [ "$(tree_sum)" = "$BEFORE" ]' "a symbolic link that replaced the working directory is not followed or removed"
  check 'has "not removing"' "and the run says so"
fi

# ---- R3-1: the reviewed allow-list (exact blob id + content sha256 + path; hits only) ---------------------------------
put_on_main() {   # PATH TEXT: one commit on main adding/replacing PATH with TEXT
  w fetch -q origin && w checkout -q -B main origin/main && mkdir -p "$(dirname "$T/w/$1")" && printf '%s\n' "$2" > "$T/w/$1" \
    && w add -A && w commit -q -m "fx $1" && w push -q origin main >/dev/null 2>&1
}
allow_sut() {   # LINE...: a copy of the SUT whose ci/backup-allow.tsv holds exactly these lines; SUT points at it
  mkdir -p "$T/sut/ci" && cp "$SUT/ci/backup.sh" "$SUT/ci/secretscan.py" "$T/sut/ci/"
  printf '# test allow-list\n' > "$T/sut/ci/backup-allow.tsv"; for l in "$@"; do printf '%s\n' "$l" >> "$T/sut/ci/backup-allow.tsv"; done
  SAVED_SUT=$SUT; SUT=$T/sut
}
entry() {   # REV PATH: the allow-list line for the blob at REV:PATH in the source
  printf '%s\t%s\t%s\t%s' "$(s rev-parse "$1:$2")" "$(s cat-file blob "$1:$2" | sha256sum | cut -c1-64)" "$2" "test fixture"
}
FX="TOKV=$FAKE_GH   # fixture"
if want r31_allowed_fixture; then setup r31_allowed_fixture
  run; put_on_main tests/fx.sh "$FX"
  mkdir -p "$T/none/ci" && cp "$SUT/ci/backup.sh" "$SUT/ci/secretscan.py" "$T/none/ci/"; SAVED_SUT=$SUT; SUT=$T/none; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && [ "$(dref refs/heads/main)" != "$(sref main)" ]' "R3-1 (control): without the allow-list the fixture holds main back"
  allow_sut "$(entry main tests/fx.sh)"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 0 ] && [ "$(dref refs/heads/main)" = "$(sref main)" ] && [ "$(dref refs/tags/backup/main/2026-12-20)" = "$(sref main)" ]' "R3-1 (1): the reviewed fixture blob no longer stops main or its dated tag (exit $RC)"
  check 'has "S3: 1 flagged object(s) matched the reviewed allow-list exactly"' "R3-1 (1): the exemption is reported"
fi
if want r31_byte_changed; then setup r31_byte_changed
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  put_on_main tests/fx.sh "$FX " ; allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && [ "$(dref refs/heads/main)" != "$(sref main)" ]' "R3-1 (2): one changed byte (new blob id) voids the exemption: checked again and held"
  # right id, wrong content hash / right id and hash, wrong path: no exemption either
  setup r31_byte_changed_b; run; put_on_main tests/fx.sh "$FX"
  allow_sut "$(entry main tests/fx.sh | awk -F'\t' -v OFS='\t' '{$2="0000000000000000000000000000000000000000000000000000000000000000"; print}')"; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back"' "R3-1 (2): a listed id whose content sha256 does not match is not exempted"
  setup r31_byte_changed_c; run; put_on_main tests/fx.sh "$FX"
  allow_sut "$(entry main tests/fx.sh | awk -F'\t' -v OFS='\t' '{$3="tests/other.sh"; print}')"; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back"' "R3-1 (2): the same blob listed under another path is not exempted"
fi
if want r31_secret_same_path; then setup r31_secret_same_path
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  REAL="ghp_$(printf 'R31realSHAPEdTOKENxx%016d' 7)"
  put_on_main tests/fx.sh "$FX
DEPLOY=$REAL"; allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && not_on_gitlab "$(sref main:tests/fx.sh)"' "R3-1 (3): a new secret in the allow-listed file (same path) is caught"
  check '! grep -qF "$REAL" "$T/out.txt"' "R3-1 (3): and not printed"
fi
if want r31_secret_other_path; then setup r31_secret_other_path
  run; put_on_main tests/fx.sh "$FX"; allow_sut "$(entry main tests/fx.sh)"
  branch_with leaky notes.txt "key = ghp_$(printf 'R31otherPATHtokenxx%017d' 3)"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/leaky held back" && [ -z "$(dref refs/heads/leaky)" ]' "R3-1 (4): a secret in any other path is caught while the fixture is exempted"
  check '[ "$(dref refs/heads/main)" = "$(sref main)" ]' "R3-1 (4): main (fixture only) is still copied in the same push"
fi
if want r31_unscannable_all; then setup r31_unscannable_all
  run; BEFORE=$(d for-each-ref --format='%(objectname) %(refname)')
  foreign_thin_bundle "$T/thin.bundle"     # R4-8: its base is in no repository the backup has (truly unscannable)
  ( cd "$T/w" && "$REALGIT" fetch -q && "$REALGIT" checkout -q -B bun origin/main \
    && cp "$T/thin.bundle" x.bundle && "$REALGIT" add x.bundle && "$REALGIT" commit -q -m b && "$REALGIT" push -q origin bun ) >/dev/null 2>&1
  commit_on main "clean work" >/dev/null 2>&1
  allow_sut "$(entry bun x.bundle)"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: something could not be checked (unscannable): nothing is pushed" && has "nothing to push"' "R3-1 (5): one ref that cannot be checked fails the whole copy (even if its blob is allow-listed)"
  check '[ "$(d for-each-ref --format="%(objectname) %(refname)")" = "$BEFORE" ]' "R3-1 (5): GitLab keeps its last good copy unchanged (no partial backup)"
fi
if want r31_malformed_allow; then setup r31_malformed_allow
  run; put_on_main tests/fx.sh "$FX"; allow_sut "$(entry main tests/fx.sh)" "not a valid line"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "ci/backup-allow.tsv is malformed: no object is exempted" && has "S3: heads/main held back"' "R3-1: a malformed allow-list exempts nothing"
fi
# R4-4 (review 2026-12-09): an allow-listed blob is exempted only if EVERY place it appears in the push is listed
if want r44_same_blob_two_paths; then setup r44_same_blob_two_paths
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  put_on_main a/copy.sh "$FX"; put_on_main z/copy.sh "$FX"            # the same blob id at two more paths (before and after)
  check '[ "$(sref main:a/copy.sh)" = "$(sref main:tests/fx.sh)" ] && [ "$(sref main:z/copy.sh)" = "$(sref main:tests/fx.sh)" ]' "R4-4 (setup): one blob id at three paths"
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && [ "$(dref refs/heads/main)" != "$(sref main)" ] && not_on_gitlab "$(sref main:tests/fx.sh)"' "R4-4: a listed blob that also appears at an unlisted path is NOT exempted (main held back)"
  check 'has "appears at a path that is not listed for it" && has "S3: 0 flagged object(s) matched"' "R4-4: and the run says why (no path printed)"
  setup r44_same_blob_two_paths_b; run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  branch_with other copy.sh "$FX"                                    # the extra path only on ANOTHER ref
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/other held back" && has "S3: heads/main held back"' "R4-4: the extra path on another ref voids the exemption for every ref that carries the blob"
  setup r44_same_blob_two_paths_c; run; put_on_main tests/fx.sh "$FX"; put_on_main a/copy.sh "$FX"
  allow_sut "$(entry main tests/fx.sh)" "$(entry main a/copy.sh)"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 0 ] && [ "$(dref refs/heads/main)" = "$(sref main)" ] && has "S3: 1 flagged object(s) matched"' "R4-4 (control): with BOTH paths reviewed and listed, the blob is exempted (exit $RC)"
fi
if want r44_blob_without_path; then setup r44_blob_without_path
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  run                                                                # main (with the fixture) is not on GitLab yet: held
  w tag fxblob "$(sref main:tests/fx.sh)" && w push -q origin refs/tags/fxblob >/dev/null 2>&1
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: tags/fxblob held back" && [ -z "$(dref refs/tags/fxblob)" ]' "R4-4: a tag pointing straight at the listed blob (no path) voids the exemption"
fi
# R4-5 (review 2026-12-09): paths are compared whole, as raw bytes; a control character or an invalid name refuses
add_path() {   # PATH: the fixture blob (already at tests/fx.sh on main) also added at PATH, through git's index
  local oid; oid=$(s rev-parse main:tests/fx.sh)
  w fetch -q origin && w checkout -q -B main origin/main && w update-index --add --cacheinfo "100644,$oid,$1" \
    && w commit -q -m "fx at an odd path" && w push -q origin main >/dev/null 2>&1
}
move_path() {   # PATH: the fixture blob moved from tests/fx.sh to PATH (its only place afterwards)
  local oid; oid=$(s rev-parse main:tests/fx.sh)
  w fetch -q origin && w checkout -q -B main origin/main && w update-index --add --cacheinfo "100644,$oid,$1" \
    && w rm -q --cached tests/fx.sh && w commit -q -m "fx moved to an odd path" && w push -q origin main >/dev/null 2>&1
}
if want r45_newline_path; then setup r45_newline_path
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  add_path $'tests/fx.sh\nunlisted/elsewhere.sh'
  check '[ "$(s ls-tree -r -z --name-only main | tr "\0" "\n" | grep -c "^unlisted/elsewhere.sh$")" = 1 ]' "R4-5 (setup): the same blob also at \"tests/fx.sh<newline>unlisted/elsewhere.sh\""
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && [ "$(dref refs/heads/main)" != "$(sref main)" ] && not_on_gitlab "$(sref main:tests/fx.sh)"' "R4-5: a path that starts with the listed path and goes on after a newline is NOT exempted (main held)"
  check 'has "a path with a control character or an invalid name: not exempted" && has "S3: 0 flagged object(s) matched"' "R4-5: the run says why, without printing the path"
  check '! grep -q "unlisted/elsewhere" "$T/out.txt"' "R4-5: the odd path itself is not printed"
fi
if want r45_control_paths; then
  for cc in tab cr esc del; do setup "r45_control_paths_$cc"
    case $cc in tab) c=$'\t';; cr) c=$'\r';; esc) c=$'\e';; del) c=$'\x7f';; esac
    run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
    add_path "tests/fx.sh${c}x"
    allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
    check '[ "$RC" = 1 ] && has "S3: heads/main held back" && [ "$(dref refs/heads/main)" != "$(sref main)" ] && has "a path with a control character or an invalid name"' "R4-5 ($cc): an extra place whose path holds this control character refuses the exemption"
  done
fi
if want r45_listed_control_path; then
  # the listed path ITSELF holds a control character (the list format allows ESC or CR inside a field): still refused
  for cc in esc cr; do setup "r45_listed_control_path_$cc"
    case $cc in esc) c=$'\e';; cr) c=$'\r';; esac
    run; put_on_main tests/fx.sh "$FX"; move_path "tests/fx${c}.sh"
    L=$(printf '%s\t%s\t%s\t%s' "$(s rev-parse "main:tests/fx${c}.sh")" "$(s cat-file blob "main:tests/fx${c}.sh" | sha256sum | cut -c1-64)" "tests/fx${c}.sh" "listed with a control character")
    allow_sut "$L"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
    check '[ "$RC" = 1 ] && has "S3: heads/main held back" && has "a path with a control character or an invalid name" && has "S3: 0 flagged object(s) matched"' "R4-5 ($cc): even a LISTED path with a control character is never exempted"
  done
fi
if want r45_invalid_utf8_path; then setup r45_invalid_utf8_path
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  add_path "$(printf 'tests/bad\xff.sh')"
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && has "a path with a control character or an invalid name"' "R4-5: a place whose path is not valid UTF-8 refuses the exemption (and says why)"
fi
if want r45_tag_cases; then
  setup r45_tag_cases_tree_root
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  w tag -a -m t treetag "$(s rev-parse 'main^{tree}')" && w push -q origin refs/tags/treetag >/dev/null 2>&1
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 0 ] && [ "$(dref refs/heads/main)" = "$(sref main)" ] && [ -n "$(dref refs/tags/treetag)" ]' "R4-5 (control): an annotated tag of the root tree gives the same listed path: exempted (exit $RC)"
  setup r45_tag_cases_subtree
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  w tag subtag "$(s rev-parse 'main:tests')" && w push -q origin refs/tags/subtag >/dev/null 2>&1
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: tags/subtag held back" && has "appears at a path that is not listed"' "R4-5: a tag of a sub-tree (path fx.sh, not tests/fx.sh) is not exempted"
  setup r45_tag_cases_annotated_blob
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  w tag -a -m b blobtag "$(s rev-parse main:tests/fx.sh)" && w push -q origin refs/tags/blobtag >/dev/null 2>&1
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: tags/blobtag held back" && [ -z "$(dref refs/tags/blobtag)" ]' "R4-5: an annotated tag pointing at the blob (no path) is not exempted"
fi
if want r45_first_place_listed; then setup r45_first_place_listed
  # the LISTED place is the first one git lists (a/...), the unlisted one comes after it (z/...): every place counts
  # R4-7: both places in ONE commit, so the order of the places is the order within it (a/ before z/), not the
  # order of two commit ids
  run; at_paths main "$FX" a/fx.sh z/copy.sh; GOOD=$(entry main a/fx.sh)
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && has "appears at a path that is not listed"' "R4-5: an unlisted place that comes AFTER the listed one still refuses the exemption"
fi
# R4-6: the raw tokens and the header values never reach a process that does not need them
if want r46_env_no_tokens; then setup r46_env_no_tokens
  # the scanner is run as /usr/bin/python3 (no stub on PATH can see it): a copy of the code under test whose
  # secretscan.py first records its own environment, then runs the real scanner unchanged
  mkdir -p "$T/sut/ci" && cp "$SUT/ci/backup.sh" "$SUT/ci/backup-allow.tsv" "$T/sut/ci/" && cp "$SUT/ci/secretscan.py" "$T/sut/ci/secretscan_real.py"
  cat > "$T/sut/ci/secretscan.py" <<PYW
import os, sys
env = b"\0".join(k + b"=" + v for k, v in os.environb.items())
bad = [t for t in (b"$FAKE_SRC", b"$FAKE_DST", b"eC1hY2Nlc3MtdG9rZW46dGVzdC1zcmMtdG9rZW4tbm90LXJlYWwtMDAwMQ==", b"b2F1dGgyOnRlc3QtZ2wtdG9rZW4tbm90LXJlYWwtMDAwMg==") if t in env]
open(os.path.join(os.environ["T"], "scanner_env"), "w").write("LEAK %d\n" % len(bad) if bad else "clean\n")
os.execv(sys.executable, [sys.executable, "-I", "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "secretscan_real.py")] + sys.argv[1:])
PYW
  SAVED_SUT=$SUT; SUT=$T/sut; branch_with leaky notes.txt "key = $FAKE_GH"; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/leaky held back"' "R4-6 (setup): a full run, with the scanner and a held-back ref (exit $RC)"
  check '[ "$(cat "$T/scanner_env" 2>/dev/null)" = clean ]' "R4-6: the secret scanner's environment holds no raw token and no header value"
  check '[ "$(grep -c "^ENV_SEEN git" "$T/env.log")" -gt 10 ] && [ "$(grep -c "^ENV_SEEN \(mktemp\|stat\|ls\|grep\)" "$T/env.log")" -gt 3 ]' "R4-6 (witness): the environment check ran in git and in the helpers"
  check '! grep -q "^ENV_RAW" "$T/env.log"' "R4-6: no process (git, mktemp, stat, ls, mv, grep) inherits a raw token"
  check '! grep -q "^ENV_B64_OTHER" "$T/env.log" && ! grep -q "^ENV_B64_LOCAL" "$T/env.log"' "R4-6: the header values reach ONLY remote git commands, and only as GIT_CONFIG_VALUE_0"
  check 'grep -q "^NET cfgcount=1 .* val=set :: .*fetch" "$T/git.log" && grep -q "^NET cfgcount=1 .* val=set :: .*push" "$T/git.log"' "R4-6: the remote commands still get their credential"
fi
# R4-6: a restore from the GitLab copy into a fresh folder gives back the same repository (refs, objects, integrity)
if want r46_restore_roundtrip; then setup r46_restore_roundtrip
  run; FIRST=$RC
  R=$(mktemp -d /tmp/restore.XXXXXX); MADE+=("$R")
  "$REALGIT" clone -q --mirror "file://$T/dst.git" "$R/restored.git" 2>/dev/null
  rr() { "$REALGIT" -C "$R/restored.git" "$@"; }
  check '[ "$FIRST" = 0 ] && [ -d "$R/restored.git" ]' "R4-6 (restore): a mirror clone of the GitLab copy into a fresh folder (backup exit $FIRST)"
  check 'rr fsck --full --strict --no-dangling >/dev/null 2>&1 && s fsck --full --strict --no-dangling >/dev/null 2>&1' "R4-6 (restore): git fsck --full --strict passes on the restored copy (and on the source)"
  # every branch and tag of the source, by name and object id, except the refs the backup adds itself (backup/*, diverged/*)
  check '[ "$(s for-each-ref --format="%(objectname) %(refname)" refs/heads refs/tags)" = "$(rr for-each-ref --format="%(objectname) %(refname)" refs/heads refs/tags | grep -vE " refs/tags/backup/| refs/heads/diverged/")" ]' "R4-6 (restore): every branch and tag of the source is restored with the same object id"
  check '[ -n "$(rr for-each-ref refs/tags/backup/main/)" ] && [ "$(rr rev-parse refs/tags/backup/main/2026-12-13^{commit})" = "$(s rev-parse main)" ]' "R4-6 (restore): the dated tag of main is restored and points at the source's main"
  check '[ -z "$(s rev-list --objects --all | cut -d" " -f1 | rr cat-file --batch-check | grep " missing$")" ]' "R4-6 (restore): every object reachable from the source is in the restored copy"
  check 'w clone -q "$R/restored.git" "$R/work" 2>/dev/null && [ "$("$REALGIT" -C "$R/work" rev-parse HEAD)" = "$(s rev-parse main)" ] && [ -z "$("$REALGIT" -C "$R/work" status --porcelain)" ]' "R4-6 (restore): a working copy checked out from it is clean and at the source's main"
fi
if want r31_real_allowlist; then CUR=r31_real_allowlist; echo "== r31_real_allowlist"
  # the shipped list: only exact 40/64-hex ids, a path and a reason; no wildcard, no directory, no ref name
  check '! grep -v "^#" "$SUT/ci/backup-allow.tsv" | grep -v "^$" | grep -qvP "^[0-9a-f]{40}\t[0-9a-f]{64}\t[^\t*?]+\t[^\t]+$"' "R3-1: every line of ci/backup-allow.tsv is one exact blob (id, sha256, literal path, reason)"
  check '! grep -qiE "skip|BACKUP_SKIP|refs/" "$SUT/ci/backup-allow.tsv" && ! grep -q "BACKUP_SKIP_REFS" "$SUT/ci/backup.sh"' "R3-1: no ref skipping anywhere"
fi

# R4-7 (item 2): the scanner sees every PLACE (object id + path), not one path per object
if want r47_place_name_first; then setup r47_place_name_first
  # clean content at "a.txt" (listed FIRST by git) and at a path NAMED like a token: the name must still be checked
  at_paths twin "clean words" a.txt "$FAKE_GH.txt"; BLOB=$(s rev-parse twin:a.txt)
  check '[ "$(s rev-parse twin:$FAKE_GH.txt)" = "$BLOB" ]' "R4-7 (setup): one blob at a.txt and at a token-shaped name"
  run
  check '[ "$RC" = 1 ] && has "S3: heads/twin held back" && [ -z "$(dref refs/heads/twin)" ]' "R4-7: a blob whose FIRST path is clean but whose other path is a token-shaped name is held back"
  check '[ "$(dref refs/heads/main)" = "$(sref main)" ] && ! grep -qF "$FAKE_GH" "$T/out.txt"' "R4-7: main still copied; the name is not printed"
fi
if want r47_place_name_last; then setup r47_place_name_last
  at_paths twin "clean words" "$FAKE_GH.txt" zz/z.txt                  # same two kinds of place, the other order
  run
  check '[ "$RC" = 1 ] && has "S3: heads/twin held back" && [ -z "$(dref refs/heads/twin)" ]' "R4-7: the same result whatever order git lists the paths in"
fi
if want r47_place_three_listed; then setup r47_place_three_listed
  run; at_paths main "$FX" tests/fx.sh a/fx.sh z/fx.sh
  allow_sut "$(entry main tests/fx.sh)" "$(entry main a/fx.sh)" "$(entry main z/fx.sh)"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 0 ] && [ "$(dref refs/heads/main)" = "$(sref main)" ] && has "S3: 1 flagged object(s) matched"' "R4-7: one blob listed at all three of its paths is exempted at all three (exit $RC)"
fi
if want r47_place_listed_and_named; then setup r47_place_listed_and_named
  run; at_paths main "$FX" tests/fx.sh "$FAKE_GH.sh"
  allow_sut "$(entry main tests/fx.sh)"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && not_on_gitlab "$(sref main:tests/fx.sh)"' "R4-7: a listed path never exempts the same blob at a token-shaped, unlisted path"
fi
if want r47_place_content_changed; then setup r47_place_content_changed
  run; put_on_main tests/fx.sh "$FX"; GOOD=$(entry main tests/fx.sh)
  put_on_main tests/fx.sh "$FX changed"                               # same path, other content: a new blob id
  allow_sut "$GOOD"; export BACKUP_DATE=2026-12-20; run; SUT=$SAVED_SUT
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && not_on_gitlab "$(sref main:tests/fx.sh)"' "R4-7: changed content at the listed path is checked as usual (held back)"
fi
if want r47_place_two_refs; then setup r47_place_two_refs
  # the same clean blob: on one branch at a plain path, on another at a token-shaped name
  at_paths plain "shared words" plain.txt; at_paths named "shared words" "$FAKE_GH.txt"; BLOB=$(s rev-parse plain:plain.txt)
  run
  check '[ "$RC" = 1 ] && has "S3: heads/named held back" && [ -z "$(dref refs/heads/named)" ]' "R4-7: the ref that carries the blob at the token-shaped name is held back"
  check '! d ls-tree -r --name-only --all 2>/dev/null | grep -qF "$FAKE_GH" && [ "$(dref refs/heads/main)" = "$(sref main)" ]' "R4-7: the token-shaped name is nowhere on GitLab; main copied"
fi
if want r47_place_old_blob_new_name; then setup r47_place_old_blob_new_name
  # a blob ALREADY on GitLab (clean, at a plain path) appears in a new commit at a token-shaped name: a new place
  at_paths main "old words" old.txt; run; [ "$(dref refs/heads/main)" = "$(sref main)" ] || echo "setup: main not copied"
  at_paths main "old words" old.txt "$FAKE_GH.txt"
  export BACKUP_DATE=2026-12-20; run
  check '[ "$RC" = 1 ] && has "S3: heads/main held back" && [ "$(dref refs/heads/main)" != "$(sref main)" ]' "R4-7: an old object at a NEW token-shaped path holds its ref back (not skipped as already copied)"
fi
if want r47_place_gitlink; then setup r47_place_gitlink
  w fetch -q origin && w checkout -q -B sub origin/main && w update-index --add --cacheinfo "160000,$(s rev-parse main),vendor/x" \
    && w commit -q -m gitlink && w push -q origin sub >/dev/null 2>&1
  run
  check '[ "$RC" = 1 ] && has "S3: the secret check could not be completed: nothing is pushed" && [ -z "$(dref refs/heads/sub)" ]' "R4-7: a submodule entry (no object to check) stops the copy"
fi
if want r47_place_newline_name; then setup r47_place_newline_name
  at_paths odd "clean words" a.txt $'x\n'"$FAKE_GH"                    # a token-shaped name after a newline
  run
  check '[ "$RC" = 1 ] && has "S3: heads/odd held back" && [ -z "$(dref refs/heads/odd)" ]' "R4-7: a name after a newline is checked whole (raw bytes)"
fi
if want r47_place_scanner_input; then setup r47_place_scanner_input
  # what the scanner is GIVEN: one record per place. A copy of the code under test whose secretscan.py first keeps its
  # --list input, then runs the real scanner unchanged.
  mkdir -p "$T/sut/ci" && cp "$SUT/ci/backup.sh" "$SUT/ci/backup-allow.tsv" "$T/sut/ci/" && cp "$SUT/ci/secretscan.py" "$T/sut/ci/secretscan_real.py"
  cat > "$T/sut/ci/secretscan.py" <<'PYW'
import os, shutil, sys
shutil.copy(sys.argv[sys.argv.index("--list") + 1], os.path.join(os.environ["T"], "scanner_list"))
os.execv(sys.executable, [sys.executable, "-I", "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "secretscan_real.py")] + sys.argv[1:])
PYW
  at_paths twin "same words" a.txt b/c.txt z.txt; BLOB=$(s rev-parse twin:a.txt)
  SAVED_SUT=$SUT; SUT=$T/sut; run; SUT=$SAVED_SUT
  check '[ "$RC" = 0 ] && [ "$(tr "\0" "\n" < "$T/scanner_list" | grep -c "^$BLOB blob ")" = 3 ]' "R4-7: the scanner gets the blob once per path (3 records), not once per object"
  check 'tr "\0" "\n" < "$T/scanner_list" | grep -qx "$BLOB blob b/c.txt" && tr "\0" "\n" < "$T/scanner_list" | grep -qx "$BLOB blob z.txt" && tr "\0" "\n" < "$T/scanner_list" | grep -qx "$BLOB blob a.txt"' "R4-7: each record carries its own full path"
  check '[ "$(tr "\0" "\n" < "$T/scanner_list" | sort | uniq -d | wc -l)" = 0 ]' "R4-7: no record twice"
fi
if want r47_place_scan_static; then CUR=r47_place_scan_static; echo "== r47_place_scan_static"
  check '! grep -q "sort -u -k1,1" "$SUT/ci/backup.sh" && grep -q -- "--no-object-names" "$SUT/ci/backup.sh"' "R4-7: no per-object reduction of places; ids never share a line with a path"
fi

# R4-7 (item 3): a branch is replaced only if its name is listed AND both commits are one bot-built commit
person_orphan() {   # BRANCH TEXT: like orphan, but made by a person (other author)
  ( cd "$T" && rm -rf o && "$REALGIT" init -q -b "$1" o && cd o && echo "$2" > f.txt && "$REALGIT" add . \
    && "$REALGIT" -c user.name=ahmad -c user.email=a@x commit -q -m "$1" && "$REALGIT" push -q -f "$T/src.git" "$1" ) >/dev/null 2>&1
}
if want r47_repl_bot_branches; then setup r47_repl_bot_branches
  run; for b in ci-log ci-log-update shorts-log shorts-out media-out ai-trial out-barca-tiko; do orphan $b "v2 $b"; done; run
  check '[ "$RC" = 0 ] && for b in ci-log ci-log-update shorts-log shorts-out media-out ai-trial out-barca-tiko; do [ "$(dref refs/heads/$b)" = "$(sref $b)" ] || exit 1; done' "R4-7: every bot-rebuilt branch (all 7 kinds) is replaced (exit $RC)"
fi
if want r47_repl_manual_out; then setup r47_repl_manual_out
  # a person makes out-mywork with real history; later rewrites it: never replaced, though the name looks automatic
  run; w fetch -q origin && w checkout -q -B out-mywork origin/main && echo a > "$T/w/m.txt" && w add -A && w commit -q -m mine && w push -q origin out-mywork >/dev/null 2>&1
  export BACKUP_DATE=2026-12-14; run; OLD=$(dref refs/heads/out-mywork)
  check '[ -n "$OLD" ] && [ "$OLD" = "$(sref out-mywork)" ]' "R4-7 (setup): a person's out-mywork is copied as a new branch"
  ( cd "$T/w" && "$REALGIT" checkout -q -B out-mywork origin/main && echo b > m.txt && "$REALGIT" add . && "$REALGIT" commit -q -m redo && "$REALGIT" push -q -f origin out-mywork ) >/dev/null 2>&1
  export BACKUP_DATE=2026-12-20; run
  check '[ "$RC" = 1 ] && [ "$(dref refs/heads/out-mywork)" = "$OLD" ] && has "heads/out-mywork: not replaced"' "R4-7: a person's out-* branch with other history is NOT replaced on GitLab (exit $RC)"
fi
if want r47_repl_new_out_not_auto; then setup r47_repl_new_out_not_auto
  # a bot-shaped name on GitLab that a PERSON made as one commit: GitHub's bot rebuild does not overwrite it
  run; person_orphan out-handmade "by hand"; export BACKUP_DATE=2026-12-14; run; OLD=$(dref refs/heads/out-handmade)
  orphan out-handmade "bot output"; export BACKUP_DATE=2026-12-20; run
  check '[ "$RC" = 1 ] && [ "$(dref refs/heads/out-handmade)" = "$OLD" ] && has "heads/out-handmade: not replaced"' "R4-7: a new out-* name is not replaceable by its name alone (GitLab's commit was a person's)"
fi
if want r47_repl_person_new_commit; then setup r47_repl_person_new_commit
  # GitLab has the bot's ci-log; GitHub now has a person's single commit under that name: not replaced
  run; OLD=$(dref refs/heads/ci-log); person_orphan ci-log "edited by hand"; run
  check '[ "$RC" = 1 ] && [ "$(dref refs/heads/ci-log)" = "$OLD" ] && has "heads/ci-log: not replaced"' "R4-7: a listed name whose new commit is not bot-built is not replaced"
fi
if want r47_repl_bot_with_parent; then setup r47_repl_bot_with_parent
  # the bot identity, but a commit WITH history (not a rebuild): a fast-forward is copied, a rewrite is not replaced
  run; OLD=$(dref refs/heads/shorts-out)
  ( cd "$T" && rm -rf o && "$REALGIT" clone -q -b shorts-out "$T/src.git" o && cd o && echo x >> f.txt && "$REALGIT" add . \
    && "$REALGIT" -c user.name=next72h-bot -c user.email=bot@next72h.com commit -q -m more && "$REALGIT" push -q "$T/src.git" shorts-out ) >/dev/null 2>&1
  run
  check '[ "$RC" = 0 ] && [ "$(dref refs/heads/shorts-out)" = "$(sref shorts-out)" ]' "R4-7: a bot commit on top (fast-forward) is copied without force"
  OLD=$(dref refs/heads/shorts-out)
  ( cd "$T/o" && "$REALGIT" reset -q --hard HEAD~1 && echo y >> f.txt && "$REALGIT" add . \
    && "$REALGIT" -c user.name=next72h-bot -c user.email=bot@next72h.com commit -q -m other && "$REALGIT" push -q -f "$T/src.git" shorts-out ) >/dev/null 2>&1
  export BACKUP_DATE=2026-12-20; run
  check '[ "$RC" = 1 ] && [ "$(dref refs/heads/shorts-out)" = "$OLD" ]' "R4-7: a rewritten history (bot identity, but with a parent) is not replaced"
fi
if want r47_repl_name_shapes; then CUR=r47_repl_name_shapes; echo "== r47_repl_name_shapes"
  R=$(sed -n "s/^REPLACEABLE='\(.*\)'$/\1/p" "$SUT/ci/backup.sh")
  check '[[ out-a =~ $R ]] && [[ ci-log =~ $R ]] && ! [[ out- =~ $R ]] && ! [[ "out-a/b" =~ $R ]] && ! [[ "out-a b" =~ $R ]] && ! [[ ci-logs =~ $R ]] && ! [[ xout-a =~ $R ]]' "R4-7: the name rule is the exact list plus out-[A-Za-z0-9._-]{1,120} (no slash, space, prefix or suffix)"
  check 'grep -q "force-with-lease" "$SUT/ci/backup.sh" && ! grep -qE "push[^#]* (-f|--force)( |$)" "$SUT/ci/backup.sh"' "R4-7: replacing still goes through --force-with-lease, never an unconditional force"
fi

# R4-7 (items 10, 11): network time limit; removal never through the path
if want r47_net_timeout; then setup r47_net_timeout
  export FAULT=gl_hang BACKUP_NET_TIMEOUT=3; S0=$(date +%s); run; S1=$(date +%s); unset BACKUP_NET_TIMEOUT
  check '[ "$RC" = 1 ] && [ $((S1 - S0)) -lt 90 ] && [ -z "$(dref refs/heads/main)" ]' "R4-7: a GitLab that never answers ends the run in time ($((S1 - S0))s), failed, nothing pushed"
fi
if want r47_cleanup_on_github; then setup r47_cleanup_on_github
  mkdir -p "$T/rt"; unset BACKUP_TMPDIR; export RUNNER_TEMP="$T/rt" GITHUB_ACTIONS=true; run; unset GITHUB_ACTIONS
  check '[ "$RC" = 0 ] && has "left in RUNNER_TEMP for the runner to discard" && [ -n "$(ls -A "$T/rt")" ]' "R4-7: on GitHub the work folder is left to the throw-away machine (no recursive removal)"
  check '! grep -rqF -e "$FAKE_SRC" -e "$FAKE_DST" "$T/rt"' "R4-7: and it holds no token"
fi
if want r47_cleanup_swap_inside; then setup r47_cleanup_swap_inside
  BEFORE=$(tree_sum); export FAULT=inside_delete_swap; run; W=$(cat "$T/swapped" 2>/dev/null)
  check '[ -n "$W" ] && [ -L "$W" ] && [ "$(tree_sum)" = "$BEFORE" ]' "R4-7: the path swapped for a link to outside while removing: nothing outside changed"
  check '[ -d "$W.moved2" ] && [ -z "$(ls -A "$W.moved2")" ]' "R4-7: the entries removed were those of the folder this run created (entered, checked)"
  check 'has "could not be removed completely"' "R4-7: the run says the folder path could not be removed (the link is left)"
fi
if want r47_cleanup_normal; then setup r47_cleanup_normal
  B0=$(ls -A "$T/base"); run
  check '[ "$RC" = 0 ] && [ "$(ls -A "$T/base")" = "$B0" ]' "R4-7: off GitHub, a normal run leaves its base folder as it found it"
fi

# R4-7 (item 12): the restore procedure of docs/RESTORE.md, run exactly as written, in an empty environment
if want r47_restore_as_documented; then setup r47_restore_as_documented
  run; FIRST=$RC
  d symbolic-ref HEAD refs/heads/master          # as on a real copy whose HEAD names a branch it does not have
  R=$(mktemp -d /tmp/restore.XXXXXX); MADE+=("$R"); mkdir -p "$R/home" "$R/work"
  awk '/^```sh restore$/ {f=1; next} f && /^```$/ {exit} f' "$SUT/docs/RESTORE.md" > "$R/restore.sh"
  ( cd "$R/work" && env -i PATH=/usr/bin:/bin HOME="$R/home" GITLAB_URL="file://$T/dst.git" GITLAB_READ_TOKEN=not-needed-for-file \
      bash -e "$R/restore.sh" ) > "$R/out.txt" 2>&1; RRC=$?
  rr() { "$REALGIT" -C "$R/work/next72h-restored.git" "$@"; }
  check '[ "$FIRST" = 0 ] && [ -s "$R/restore.sh" ] && [ "$RRC" = 0 ] && [ "$(tail -1 "$R/out.txt")" = 0 ]' "R4-7: the documented commands run as written and end with a clean working copy (exit $RRC)"
  check '[ "$(s for-each-ref --format="%(objectname) %(refname)" refs/heads refs/tags)" = "$(grep -vE " refs/tags/backup/| refs/heads/diverged/" "$R/work/restored-refs.txt")" ]' "R4-7: restored-refs.txt lists every branch and tag of the source with the same id"
  check 'rr fsck --full --strict --no-dangling >/dev/null 2>&1 && [ -z "$(s rev-list --objects --all | cut -d" " -f1 | rr cat-file --batch-check | grep " missing$")" ]' "R4-7: fsck --full --strict passes; every object of the source is there"
  check '[ "$("$REALGIT" -C "$R/work/next72h" rev-parse HEAD)" = "$(s rev-parse main)" ] && [ -z "$(ls -A "$R/home")" ]' "R4-7: the working copy is at the source's main; nothing was written to HOME (no hidden configuration)"
  check '! grep -q "not-needed-for-file" "$R/out.txt" && ! grep -rq "not-needed-for-file" "$R/work/next72h-restored.git/config" "$R/work/next72h/.git/config"' "R4-7: the read token is printed nowhere and stored in no git config"
  check '! grep -q "extraheader" "$R/work/next72h-restored.git/config"' "R4-7: no credential header is stored in the restored copy"
fi
if want r47_restore_lfs_guard; then setup r47_restore_lfs_guard
  # control: the documented LFS check does notice a branch whose .gitattributes uses LFS
  branch_with lfsbr .gitattributes "*.bin filter=lfs diff=lfs merge=lfs -text"; run
  R=$(mktemp -d /tmp/restore.XXXXXX); MADE+=("$R"); mkdir -p "$R/home" "$R/work"
  awk '/^```sh restore$/ {f=1; next} f && /^```$/ {exit} f' "$SUT/docs/RESTORE.md" > "$R/restore.sh"
  ( cd "$R/work" && env -i PATH=/usr/bin:/bin HOME="$R/home" GITLAB_URL="file://$T/dst.git" bash -e "$R/restore.sh" ) > "$R/out.txt" 2>&1; RRC=$?
  check '[ "$RRC" != 0 ] && [ ! -d "$R/work/next72h" ]' "R4-7 (control): a branch that uses LFS stops the documented restore at step 4 (exit $RRC)"
fi
if want r412_restore_lfs_nested; then setup r412_restore_lfs_nested
  # R4-12: a .gitattributes deeper in the tree that uses LFS stops the documented restore too
  w fetch -q origin && w checkout -q -B lfsdeep origin/main && mkdir -p "$T/w/media/big" \
    && printf '*.bin filter=lfs diff=lfs merge=lfs -text\n' > "$T/w/media/big/.gitattributes" && w add -A \
    && w commit -q -m "nested lfs" && w push -q origin lfsdeep >/dev/null 2>&1; run
  R=$(mktemp -d /tmp/restore.XXXXXX); MADE+=("$R"); mkdir -p "$R/home" "$R/work"
  awk '/^```sh restore$/ {f=1; next} f && /^```$/ {exit} f' "$SUT/docs/RESTORE.md" > "$R/restore.sh"
  ( cd "$R/work" && env -i PATH=/usr/bin:/bin HOME="$R/home" GITLAB_URL="file://$T/dst.git" bash -e "$R/restore.sh" ) > "$R/out.txt" 2>&1; RRC=$?
  check '[ "$RRC" != 0 ] && grep -q "uses Git LFS" "$R/out.txt" && [ ! -d "$R/work/next72h" ]' "R4-12: a nested .gitattributes with LFS stops the documented restore (exit $RRC)"
fi
if want r412_restore_ignores_shell_git_env; then setup r412_restore_ignores_shell_git_env
  # R4-12: git settings left in the shell (a GIT_DIR, -c settings, an extra config pair) do not change the restore
  run
  R=$(mktemp -d /tmp/restore.XXXXXX); MADE+=("$R"); mkdir -p "$R/home" "$R/work" "$R/bogus"
  awk '/^```sh restore$/ {f=1; next} f && /^```$/ {exit} f' "$SUT/docs/RESTORE.md" > "$R/restore.sh"
  ( cd "$R/work" && env -i PATH=/usr/bin:/bin HOME="$R/home" GITLAB_URL="file://$T/dst.git" GIT_DIR="$R/bogus" \
      GIT_CONFIG_PARAMETERS="'url.file://$R/bogus/.insteadof'='file://$T/'" GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.bare GIT_CONFIG_VALUE_0=true \
      bash -e "$R/restore.sh" ) > "$R/out.txt" 2>&1; RRC=$?
  check '[ "$RRC" = 0 ] && [ "$(tail -1 "$R/out.txt")" = 0 ] && [ "$("$REALGIT" -C "$R/work/next72h" rev-parse HEAD)" = "$(s rev-parse main)" ]' "R4-12: inherited git settings change nothing: same clean copy of main (exit $RRC)"
fi

# R4-8 (item 3): the identity backup.sh trusts is the one the producers write; unexpected metadata is never replaced
if want r48_bot_id_matches_producers; then CUR=r48_bot_id_matches_producers; echo "== r48_bot_id_matches_producers"
  N=${NEXT72H_DIR:-}
  check '[ -n "$N" ] && [ -f "$N/ci/update.sh" ]' "R4-8: NEXT72H_DIR names a next72h copy (a failure, not a skip, when it does not)"
  check '[ "$(sed -n "s/^BOT_ID=.\(.*\).$/\1/p" "$SUT/ci/backup.sh")" = "next72h-bot <bot@next72h.com>" ]' "R4-8: backup.sh trusts next72h-bot <bot@next72h.com>"
  for f in ci/update.sh ci/video.sh .github/workflows/media.yml .github/workflows/ai-image-test.yml; do
    check 'grep -q "user.name=next72h-bot -c user.email=bot@next72h.com" "$N/'"$f"'"' "R4-8: $f builds its replaceable branch as next72h-bot <bot@next72h.com>"
  done
  check '! grep -hoE "user.email=[^ ]+" "$N/ci/update.sh" "$N/ci/video.sh" "$N/.github/workflows/media.yml" "$N/.github/workflows/ai-image-test.yml" | sort -u | grep -v "^user.email=bot@next72h.com$" | grep -q .' "R4-8: no other e-mail is used with -c user.email (main commits use git config, and main is never replaced)"
fi
meta_orphan() {   # BRANCH AUTHOR-NAME AUTHOR-MAIL COMMITTER-NAME COMMITTER-MAIL
  ( cd "$T" && rm -rf o && "$REALGIT" init -q -b "$1" o && cd o && echo "x$RANDOM" > f.txt && "$REALGIT" add . \
    && GIT_AUTHOR_NAME="$2" GIT_AUTHOR_EMAIL="$3" GIT_COMMITTER_NAME="$4" GIT_COMMITTER_EMAIL="$5" "$REALGIT" commit -q -m "$1" \
    && "$REALGIT" push -q -f "$T/src.git" "$1" ) >/dev/null 2>&1
}
if want r48_repl_metadata; then setup r48_repl_metadata
  run
  for v in "committer:next72h-bot:bot@next72h.com:ahmad:a@x" "author:ahmad:a@x:next72h-bot:bot@next72h.com" \
           "mailcase:next72h-bot:Bot@Next72h.com:next72h-bot:Bot@Next72h.com" "noreply:next72h-bot:bot@users.noreply.github.com:next72h-bot:bot@users.noreply.github.com" \
           "name:next72h-bot2:bot@next72h.com:next72h-bot2:bot@next72h.com"; do
    IFS=: read -r tag an ae cn ce <<< "$v"
    setup "r48_repl_metadata_$tag"; run; OLD=$(dref refs/heads/shorts-out)
    meta_orphan shorts-out "$an" "$ae" "$cn" "$ce"; export BACKUP_DATE=2026-12-20; run
    check '[ "$RC" = 1 ] && [ "$(dref refs/heads/shorts-out)" = "$OLD" ] && has "heads/shorts-out: not replaced"' "R4-8: a one-commit shorts-out with unexpected metadata ($tag) is not replaced"
  done
  setup r48_repl_metadata_control; run; meta_orphan shorts-out next72h-bot bot@next72h.com next72h-bot bot@next72h.com; export BACKUP_DATE=2026-12-20; run
  check '[ "$RC" = 0 ] && [ "$(dref refs/heads/shorts-out)" = "$(sref shorts-out)" ]' "R4-8 (control): the exact identity, author and committer, is replaced"
fi

# R4-8 (item 5): disk space is checked before anything is read, and again before the scanner's input is written
if want r48_disk_low; then setup r48_disk_low
  B0=$(ls -A "$T/base"); export FAULT=disk_low; run
  check '[ "$RC" = 1 ] && has "NOT ENOUGH DISK SPACE: 1024 MiB free" && has "at least 2048 MiB are needed before starting: nothing was done"' "R4-8: too little space at the start: a clear failure (exit $RC)"
  check '[ -z "$(d for-each-ref)" ] && ! grep -q " fetch " "$T/git.log" 2>/dev/null && [ "$(ls -A "$T/base")" = "$B0" ]' "R4-8: nothing read, nothing sent, the base folder left as found"
fi
if want r48_disk_scan; then setup r48_disk_scan
  export FAULT=disk_scan; run
  check '[ "$RC" = 1 ] && has "NOT ENOUGH DISK SPACE for the secret check" && has "nothing is pushed" && [ -z "$(d for-each-ref)" ]' "R4-8: enough to start but not for the scanner's input: nothing pushed, and the reason given (exit $RC)"
  check '! has "backup complete"' "R4-8: a full disk is never reported as a good copy"
fi
if want r48_disk_unknown; then setup r48_disk_unknown
  export FAULT=df_broken; run
  check '[ "$RC" = 1 ] && has "the free disk space could not be read: nothing was done" && [ -z "$(d for-each-ref)" ]' "R4-8: when the free space cannot be read, nothing is done"
fi
if want r48_disk_ok; then setup r48_disk_ok
  run
  check '[ "$RC" = 0 ] && has "disk: " && has "MiB free (at least 2048 MiB needed to start)" && grep -q "^S3: about [0-9]* MiB of the [0-9]* MiB free are needed for the check$" "$T/out.txt"' "R4-8: a normal run states both checks"
  check 'grep -q "timeout-minutes: 60" "$SUT/.github/workflows/backup.yml" && grep -q "BACKUP_MIN_FREE_MB: \"2048\"" "$SUT/.github/workflows/backup.yml"' "R4-8: backup.yml allows 60 minutes and sets the minimum free space"
fi

# R4-8 (phase 3): rescue (thin) bundles, and GitHub moving during the copy
rescue_like() {   # BRANCH CONTENT: a branch whose commit carries a thin bundle based on the source's main (as ci-log-update does)
  ( cd "$T/w" && "$REALGIT" fetch -q && "$REALGIT" checkout -q -B tmpb origin/main && printf '%s\n' "$2" > r.txt && "$REALGIT" add r.txt \
    && "$REALGIT" commit -q -m rescue && "$REALGIT" bundle create "$T/rescue.bundle" origin/main..HEAD \
    && "$REALGIT" checkout -q -B "$1" origin/main && cp "$T/rescue.bundle" rescue-1.bundle && "$REALGIT" add rescue-1.bundle \
    && "$REALGIT" commit -q -m "log with a rescue bundle" && "$REALGIT" push -q origin "$1" ) >/dev/null 2>&1
}
if want r48_rescue_bundle_scanned; then setup r48_rescue_bundle_scanned
  rescue_like logs "clean rescued data"; run
  check '[ "$RC" = 0 ] && [ "$(dref refs/heads/logs)" = "$(sref logs)" ] && ! has "unscannable"' "R4-8: a thin bundle whose base is in the copy is checked (not unscannable) and copied (exit $RC)"
fi
if want r48_rescue_bundle_secret; then setup r48_rescue_bundle_secret
  rescue_like logs "token $FAKE_GH"; run
  check '[ "$RC" = 1 ] && has "S3: heads/logs held back" && [ -z "$(dref refs/heads/logs)" ]' "R4-8: a token inside a thin bundle is found (the bundle is opened with its base): the ref is held back"
fi
if want r48_source_moves_midrun; then setup r48_source_moves_midrun
  export FAULT=src_moves; run; unset FAULT; READ=$(dref refs/heads/main)
  check '[ "$RC" = 0 ] && [ -n "$READ" ] && [ "$READ" != "$(sref main)" ] && "$REALGIT" -C "$T/src.git" merge-base --is-ancestor "$READ" "$(sref main)"' "R4-8: GitHub moving during the copy: the copy is the consistent state that was read (exit $RC)"
  check 'd fsck --no-dangling >/dev/null 2>&1' "R4-8: GitLab's copy is consistent (fsck)"
  export BACKUP_DATE=2026-12-20; run
  check '[ "$RC" = 0 ] && [ "$(dref refs/heads/main)" = "$(sref main)" ]' "R4-8: the next run copies what came later"
fi

echo "  passed $PASS, failed $FAIL"; for f in "${FAILED[@]}"; do echo "   - $f"; done
[ "$FAIL" = 0 ]
