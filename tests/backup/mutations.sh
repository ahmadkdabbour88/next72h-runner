#!/usr/bin/env bash
# Mutation tests for ci/backup.sh: each mutant breaks one rule; the named tests must then FAIL, and fail for the RIGHT
# reason, after the code under test really ran. Usage: tests/backup/mutations.sh [number] | --selftest
#
# A mutant is counted KILLED only when ALL of these hold (R4-5, review 2026-12-09):
#   1. the changed file is still valid code (bash -n for shell, py_compile for Python): a mutant that only breaks the
#      syntax proves nothing about the rule, so it is an ERROR;
#   2. every named test ran to its summary line, and its exit code agrees with that summary (0 with "failed 0",
#      non-zero otherwise): an exit code that contradicts the summary, even one that comes after it, is an ERROR;
#   3. no shell error (unbound variable, syntax error, command not found) in the tests' own output;
#   4. WITNESS: the output of the code under test, in these tests, contains the WITNESS text: proof that it ran at least
#      as far as the stage where the broken rule acts. A mutant that makes the code exit early (even with 0) or do
#      nothing cannot show it: ERROR, never KILLED. ("*": any output at all; "-": the mutant changes the test itself);
#   5. at least one FAIL line is the EXPECTED check, AND (R4-6) every named test that failed has the expected check
#      among its own FAIL lines: a named test that failed only for some other reason makes the verdict WRONG REASON,
#      even when another named test failed for the expected one.
# Other verdicts: SURVIVED (every named test passed), NOT APPLIED (text not found exactly once), BASELINE (a named test
# already fails, or has no check, on the unchanged code). Only KILLED counts; the run fails otherwise.
#
# Mutant lines: NAME ~ FILE ~ OLD==>NEW [&&& OLD==>NEW ...] ~ TESTS ~ EXPECT ~ WITNESS
#   EXPECT is a fixed text that must appear in a FAIL line ("=text": the whole FAIL message must equal it).
#   Several changes (&&&) break several layers of the same rule at once, when one layer alone is covered by another.
# Equivalent mutants (documented, not run, not counted):
#   B28 "allow-list also exempts unscannable objects": any unscannable object stops the whole copy before the
#       allow-list could matter (B25). The hit-only rule is a second layer, kept on purpose.
#   B38 "an allow-listed blob need not appear anywhere": a candidate is a flagged object of this push, so it always
#       appears (with a path, or with the empty path through a tag); the check is a second layer.
#   B52 "an OLD object at a new place is not checked for holding a ref back" (R4-7): a new place always comes with a
#       new tree object that holds its name and is itself scanned and in the ref's new-object list, so the ref is held
#       back through the tree. The per-ref check of old objects is a second layer, kept on purpose.
#
# --selftest runs the harness on mutants built to fool it and checks the VERDICT it gives each one (they are not part of
# the count above): a syntax break must be ERROR, an early exit 0 must not be KILLED, an exit code that contradicts the
# summary must be ERROR, and a real rule break must still be KILLED.
set -u
ROOT=$(cd "$(dirname "$0")/../.." && pwd); ONLY=${1:-}
KILLED=0; OTHER=0; RESULTS=()
MUTANTS=$(cat <<'MUT'
B01 main pushed although it is not a fast-forward~ci/backup.sh~g merge-base --is-ancestor "$DST_MAIN" "$SRC_MAIN" 2> /dev/null; then plan refs/heads/main==>true; then plan refs/heads/main~rewritten_main~says main was rewritten~GitLab read:
B02 main updated without its expected old value (lease)~ci/backup.sh~plan refs/heads/main "$DST_MAIN" "$SRC_MAIN" ff==>plan refs/heads/main "" "$SRC_MAIN" ff~same_day~exit 0 after main moved on the same day~GitLab read:
B03 tag name reused instead of a new one~ci/backup.sh~  if [ -z "$have" ]; then TAG=$name;==>  if true; then TAG=$name;~same_day~a second run the same day with the same main: tag kept~GitLab read:
B04 every branch treated as replaceable~ci/backup.sh~REPLACEABLE='^(ci-log|ci-log-update|shorts-log|shorts-out|media-out|ai-trial|out-[A-Za-z0-9._-]{1,120})$'==>REPLACEABLE='.+'~not_replaceable~both named as not copied~GitLab read:
B05 replaceable branches forced without a lease~ci/backup.sh~LEASES+=("--force-with-lease=${P_REF[$i]}:${P_OLD[$i]}")==>LEASES+=("--force")~lease~a branch changed on GitLab after it was read is not overwritten~GitLab read:
B06 refs that were not copied not counted as a failure~ci/backup.sh~[ ${#NOTCOPIED[@]} -gt 0 ] && problem==>[ ${#NOTCOPIED[@]} -gt 999 ] && problem~not_replaceable~=exit 1~GitLab read:
B07 D20-A: a second push after a refused one~ci/backup.sh~    problem "the push was not a clean success==>    dst_git --git-dir "$REPO" push -q "$DST_URL" "${SPECS[@]}" > /dev/null 2>&1; problem "the push was not a clean success~branch_rejected~one atomic push, so a refused ref means nothing of it applied~object(s) checked
B08 GitLab credential on the command line~ci/backup.sh~dst_git() { GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="http.$DST_URL.extraheader" GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $DST_B64" timeout -k 10 "$NET_TO" git "$@"; }==>dst_git() { timeout -k 10 "$NET_TO" git -c "http.$DST_URL.extraheader=AUTHORIZATION: basic $DST_B64" "$@"; }~credentials~no token on any git command line~GitLab read:
B09 success reported whatever happened~ci/backup.sh~if [ $FAIL = 0 ]; then echo "backup complete==>if true; then echo "backup complete~branch_rejected~exit 1: not reported as a full success~object(s) checked
B10 rewritten main not kept under diverged/~ci/backup.sh~[ -z "$(dst_sha "refs/heads/$DIV")" ] && plan==>false && plan~rewritten_main~GitHub's new main kept as diverged/main-~GitLab read:
B11 GitHub credential sent to GitLab too~ci/backup.sh~src_git() { GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="http.$SRC_URL.extraheader"==>src_git() { GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="http.extraheader"~credentials~got its credential through GIT_CONFIG_* only~source read:
B12 working-directory base not checked~ci/backup.sh~if ! why=$(safe_base "$BASE"); then==>if false; then~path_etc path_symlink~refused:~*
B13 cleanup removes whatever is at the path (both layers)~ci/backup.sh~  if [ -n "$why" ]; then echo "WARNING: could not clean up safely: not removing $WORK: $why (left in place)"; return 0; fi==>  true&&&    echo "WARNING: could not clean up safely: what was moved aside to $g is not the directory this run created (left in place)"; return 0; fi==>    :; fi~path_swapped_dir path_swapped_marker_copy~not removed~could not read the source on GitHub
B14 a base reached through a symbolic link accepted~ci/backup.sh~  [ "$real" = "${b%/}" ] ||==>  true ||~path_symlink~refused: symlink~*
B15 a base outside /tmp and RUNNER_TEMP accepted~ci/backup.sh~  [ $allowed = 1 ] ||==>  true ||~path_etc~refused: etc~*
B16 a marker that is a symbolic link accepted~ci/backup.sh~  elif [ -L "$m" ] || [ ! -f "$m" ]; then why===>  elif false; then why=~path_swapped_marker_inplace~and the reason is given~source read:
B17 directory identity not compared~ci/backup.sh~  elif [ "$(stat -c '%d:%i' -- "$WORK" 2> /dev/null)" != "$WORK_ID" ]; then why===>  elif false; then why=~path_swapped_marker_copy~refused because it is another directory~could not read the source on GitHub
B18 cleanup does not require the identities to be recorded~ci/backup.sh~  elif [ -z "$WORK_ID" ] || [ -z "$MARK_ID" ] || [ -z "$OWNER" ]; then why="its identity was never fully recorded"==>  elif false; then why=x~ident_id_late_fail~a clear warning names it~nothing was done
B19 KEEP keeps for any non-empty value~tests/backup/test_backup.sh~  [ "${KEEP:-}" = 1 ] && {==>  [ -n "${KEEP:-}" ] && {~keep_flag~KEEP=yes does not keep anything~-
B20 tokens on grep's command line again~ci/backup.sh~if grep -rqF -f <({ printf '%s\n' "$SRC_B64" "$DST_B64"==>if grep -rqF -e "$SRC_B64" -e "$DST_B64" -f <({ printf '%s\n' "$SRC_B64" "$DST_B64"~credentials~no token or base64 form on grep's command line~object(s) checked
B21 S3: refs with a finding pushed anyway~ci/backup.sh~    for i in "${ISOLATE[@]}"; do==>    for i in; do~s3_secret_new_branch~a new branch with a token shape is held back~object(s) checked
B22 S3: a scan that could not complete does not stop the push~ci/backup.sh~    P_REF=()                                            # fail closed: no ref at all==>    true~s3_scanner_missing~without the scanner nothing at all is pushed~could not be completed
B23 S3: GitLab changing during the read is ignored~ci/backup.sh~  [ "$(gitlab_view "$ADV")" = "$(local_view)" ] ==>  true ~s3_gitlab_moves~GitLab changing while it is read stops the run~source read:
B24 D19-A: push not atomic (a refused ref lets the others through)~ci/backup.sh~push --porcelain --atomic --no-follow-tags==>push --porcelain --no-follow-tags~branch_rejected~one atomic push, so a refused ref means nothing of it applied~object(s) checked
B25 S3: an object that cannot be checked does not stop the whole copy~ci/backup.sh~if grep -qE "^#[0-9]+:[0-9a-f]+ [a-z]+ unscannable$" "$SCAN/out"; then==>if false; then~r31_unscannable_all~one ref that cannot be checked fails the whole copy~object(s) checked
B26 R3-1: content sha256 not compared~ci/backup.sh~[ "$(g cat-file blob "$oid" | sha256sum | cut -c1-64)" = "$sha" ]==>true~r31_byte_changed~a listed id whose content sha256 does not match is not exempted~flagged object(s) matched
B27 R3-1/R4-4: paths not compared (any place accepted)~ci/backup.sh~    elif not ps <= listed.get(o, set()):==>    elif False:~r31_byte_changed~the same blob listed under another path is not exempted~flagged object(s) matched
B29 R3-1: malformed list still used~ci/backup.sh~    problem "S3: ci/backup-allow.tsv is malformed: no object is exempted"; return 0==>    :~r31_malformed_allow~a malformed allow-list exempts nothing~object(s) checked
B30 R3-1: exemption removes every finding~ci/backup.sh~comm -23 "$SCAN/bad.ids" - > "$SCAN/bad.ids.new"==>: > "$SCAN/bad.ids.new"~r31_secret_other_path~a secret in any other path is caught while the fixture is exempted~flagged object(s) matched
B31 R3-1: allow-list ignored (exempts nothing)~ci/backup.sh~{ echo "$oid" >> "$SCAN/allowed.ids"; n=$((n+1)); }==>:~r31_allowed_fixture~the reviewed fixture blob no longer stops main or its dated tag~flagged object(s) matched
B32 R4-4: only the first place of a blob counts again~ci/backup.sh~        seen[o].add(path)==>        seen[o] = seen[o] or {path}~r45_first_place_listed~an unlisted place that comes AFTER the listed one still refuses the exemption~flagged object(s) matched
B33 R4-4: a blob reached without a path (tag) is not counted~ci/backup.sh~        blob) printf==>        blob) : printf~r44_blob_without_path~a tag pointing straight at the listed blob (no path) voids the exemption~flagged object(s) matched
B34 R4-2: the directory is not checked before the marker is written~ci/backup.sh~  || { echo "the working directory is not the one mktemp just made==>  || true || { echo "the working directory is not the one mktemp just made~r42_swap_after_mktemp~a swap right after mktemp is caught before the marker is written~nothing was done
B35 R4-2: the identity is not compared after the marker~ci/backup.sh~if [ "$WORK_ID" != "$id0" ] || [ -L "$WORK" ] || ==>if false && ~r42_swap_after_marker~a swap between the marker and recording the identity is caught~is no longer the one this run created
B36 R4-2: cleanup removes what it moved aside without checking it again~ci/backup.sh~    echo "WARNING: could not clean up safely: what was moved aside to $g is not the directory this run created (left in place)"; return 0; fi==>    :; fi~r42_swap_before_remove~moved aside, found foreign, and NOT removed~source read:
B37 R4-2: the checkpoints during the run do not stop it~ci/backup.sh~stopping, nothing more is written or pushed"==>stopping, nothing more is written or pushed"; return 0~r42_swap_midrun~nothing more is written into it, nothing is pushed~source read:
B39 R4-2: the marker can be written through a planted file or link~ci/backup.sh~( set -o noclobber; printf==>( printf~r42_marker_planted_link~is never written through (noclobber)~*
B40 R4-5: control characters in a path no longer refuse the exemption~ci/backup.sh~    elif bad or undecodable:==>    elif undecodable:~r45_listed_control_path~even a LISTED path with a control character is never exempted~flagged object(s) matched
B41 R4-5: invalid UTF-8 in a path no longer refuses the exemption~ci/backup.sh~    elif bad or undecodable:==>    elif bad:~r45_invalid_utf8_path~a place whose path is not valid UTF-8 refuses the exemption~flagged object(s) matched
B42 R4-5: the marker written through the outside path again~ci/backup.sh~printf '%s\n' "$OWNER" > ./.made-by-backup )==>printf '%s\n' "$OWNER" > "$WORK/.made-by-backup" )~r45_dir_link_before_marker~NOTHING is created outside~nothing was done
B43 R4-5: the entered directory is not compared with the checked one~ci/backup.sh~cd -- "$WORK" 2> /dev/null && [ "$(stat -c '%d:%i' .)" = "$id0" ] \==>cd -- "$WORK" 2> /dev/null && true \~r45_dir_link_before_marker~NOTHING is created outside~nothing was done
B44 R4-7: the scanner gets one record per object again~ci/backup.sh~    recs.add((f[2], f[1], path)); placed.add(f[2])==>    (f[2] in placed) or recs.add((f[2], f[1], path)); placed.add(f[2])~r47_place_scanner_input~the scanner gets the blob once per path~object(s) checked
B45 R4-7: the name alone makes a branch replaceable~ci/backup.sh~ && bot_built "$new" && bot_built "$old"; then plan "$ref" "$old" "$new" replace==>; then plan "$ref" "$old" "$new" replace~r47_repl_manual_out~is NOT replaced on GitLab~GitLab read:
B46 R4-7: any out-* name matches again~ci/backup.sh~|out-[A-Za-z0-9._-]{1,120})$'==>|out-.+)$'~r47_repl_name_shapes~the name rule is the exact list~-
B47 R4-7: only GitHub's new commit is checked, not what GitLab has~ci/backup.sh~bot_built "$new" && bot_built "$old"; then==>bot_built "$new"; then~r47_repl_new_out_not_auto~not replaceable by its name alone~GitLab read:
B48 R4-7: cleanup removes through the path again~ci/backup.sh~  find . -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2> /dev/null==>  rm -rf -- "$g"~r47_cleanup_swap_inside~the path swapped for a link to outside while removing~GitLab read:
B49 R4-7: the work folder removed on a GitHub runner anyway~ci/backup.sh~  if [ "${GITHUB_ACTIONS:-}" = true ] && [ -n "${RUNNER_TEMP:-}" ] && [ "$BASE" = "$RUNNER_TEMP" ]; then==>  if false; then~r47_cleanup_on_github~left to the throw-away machine~GitLab read:
B50 R4-7: no time limit on GitLab commands~ci/backup.sh~GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $DST_B64" timeout -k 10 "$NET_TO" git "$@"; }==>GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $DST_B64" git "$@"; }~r47_net_timeout~ends the run in time~*
B51 R4-7: every place of a new commit counted, not only the ones it adds~ci/backup.sh~    if not parents:==>    if True:~s3_already_exposed~clean work on top of an already-exposed commit is copied~object(s) checked
B53 R4-8: no disk check before starting~ci/backup.sh~if [ "$have" -lt "$MIN_FREE" ]; then==>if false; then~r48_disk_low~too little space at the start~*
B54 R4-8: no disk check before the scanner's input is written~ci/backup.sh~    elif [ "$have" -lt "$need" ]; then==>    elif false; then~r48_disk_scan~not for the scanner's input~*
B55 R4-8: an unreadable free space taken as enough~ci/backup.sh~if [ -z "$have" ]; then echo "the free disk space could not be read==>if false; then echo "the free disk space could not be read~r48_disk_unknown~nothing is done~*
B56 R4-8: only the author is checked, not the committer~ci/backup.sh~--format='%P|%an <%ae>|%cn <%ce>'==>--format='%P|%an <%ae>|%an <%ae>'~r48_repl_metadata~unexpected metadata (committer) is not replaced~GitLab read:
B57 R4-8: thin (rescue) bundles scanned without their base again~ci/backup.sh~--findings "$SCAN/findings.jsonl" --bundle-base "$REPO" \==>--findings "$SCAN/findings.jsonl" \~r48_rescue_bundle_scanned~is checked (not unscannable) and copied~*
MUT
)
SELFTEST=$(cat <<'MUT'
S1 harness: a mutant that only breaks the syntax~ci/backup.sh~g merge-base --is-ancestor "$DST_MAIN" "$SRC_MAIN" 2> /dev/null; then plan refs/heads/main==>g merge-base (( ; then plan refs/heads/main~rewritten_main~says main was rewritten~GitLab read:~ERROR
S2 harness: a mutant that makes the code exit at once with 0~ci/backup.sh~SRC_URL="${SRC_URL:-==>exit 0; SRC_URL="${SRC_URL:-~rewritten_main~says main was rewritten~GitLab read:~ERROR
S3 harness: a test whose exit code contradicts its summary (exit 7 after "failed 0")~tests/backup/test_backup.sh~echo "  passed $PASS, failed $FAIL"; for f in "${FAILED[@]}"; do echo "   - $f"; done==>echo "  passed $PASS, failed $FAIL"; for f in "${FAILED[@]}"; do echo "   - $f"; done; exit 7~ident_messages~=never~-~ERROR
S5 harness: one named test fails for the expected check, another named test for a different reason~ci/backup.sh~g merge-base --is-ancestor "$DST_MAIN" "$SRC_MAIN" 2> /dev/null; then plan refs/heads/main==>true; then plan refs/heads/main&&&  if [ -z "$have" ]; then TAG=$name;==>  if true; then TAG=$name;~rewritten_main same_day~says main was rewritten~GitLab read:~WRONG REASON
S4 harness: a real rule break is still KILLED~ci/backup.sh~g merge-base --is-ancestor "$DST_MAIN" "$SRC_MAIN" 2> /dev/null; then plan refs/heads/main==>true; then plan refs/heads/main~rewritten_main~says main was rewritten~GitLab read:~KILLED
MUT
)

# ---- baseline: every named test must pass on the unchanged code -------------------------------------------------------
declare -A BASE_OK=()
fresh() { local W; W=$(mktemp -d /tmp/bmut.XXXXXX); cp -r "$ROOT/ci" "$ROOT/tests" "$W/"; mkdir -p "$W/.github"; cp -r "$ROOT/.github/workflows" "$W/.github/"; echo "$W"; }
baseline() {   # TEST -> 0 passed, 1 failed
  local t=$1 W rc
  [ -n "${BASE_OK[$t]:-}" ] && return "${BASE_OK[$t]}"
  W=$(fresh)
  SUT_DIR="$W" bash "$W/tests/backup/test_backup.sh" "$t" > "$W/res" 2>&1; rc=$?
  if [ $rc = 0 ] && grep -q "^  passed [1-9][0-9]*, failed 0$" "$W/res"; then BASE_OK[$t]=0
  else BASE_OK[$t]=1; echo "BASELINE FAILED: $t (exit $rc)"; grep -E "FAIL|error" "$W/res" | head -5 | sed 's/^/    /'; fi
  rm -rf "$W"; return "${BASE_OK[$t]}"
}

valid_code() {   # FILE: 0 = still valid code of its kind
  case $1 in
    *.sh) bash -n "$1" 2> /dev/null ;;
    *.py) python3 -c 'import py_compile, sys; py_compile.compile(sys.argv[1], doraise=True)' "$1" 2> /dev/null ;;
    *) return 0 ;;
  esac
}

judge() {   # NAME FILE REPL TESTS EXPECT WITNESS -> sets VERDICT and WHY
  local name=$1 file=$2 repl=$3 tests=$4 expect=$5 witness=$6 W t rc lines
  VERDICT=""; WHY=""
  local bad=""; for t in $tests; do baseline "$t" || bad="$bad $t"; done
  if [ -n "$bad" ]; then VERDICT=BASELINE; WHY="fails unmutated:$bad"; return; fi
  W=$(fresh)
  if ! python3 - "$W/$file" "$repl" <<'PY'
import sys
p, r = sys.argv[1], sys.argv[2]
s = open(p).read()
for part in r.split("&&&"):
    old, new = part.split("==>", 1)
    if s.count(old) != 1:
        print("    mutation text found", s.count(old), "times:", old[:70]); sys.exit(1)
    s = s.replace(old, new)
open(p, "w").write(s)
PY
  then VERDICT="NOT APPLIED"; rm -rf "$W"; return; fi
  lines=$(diff "$ROOT/$file" "$W/$file" | grep -c '^[<>]')
  if ! valid_code "$W/$file"; then VERDICT=ERROR; WHY="diff $lines lines; the mutated $file is not valid code"; rm -rf "$W"; return; fi
  : > "$W/all"; : > "$W/witness"
  for t in $tests; do
    WITNESS_LOG="$W/witness" SUT_DIR="$W" bash "$W/tests/backup/test_backup.sh" "$t" > "$W/res.$t" 2>&1; rc=$?
    cat "$W/res.$t" >> "$W/all"
    if ! grep -qE "^  passed [0-9]+, failed [0-9]+$" "$W/res.$t"; then VERDICT=ERROR; WHY="$t did not reach its summary line (exit $rc)"
    elif grep -qE "^  passed 0, failed 0$" "$W/res.$t"; then VERDICT=ERROR; WHY="$t ran no check"
    elif { grep -qE "^  passed [0-9]+, failed 0$" "$W/res.$t" && [ $rc != 0 ]; } || { ! grep -qE "^  passed [0-9]+, failed 0$" "$W/res.$t" && [ $rc = 0 ]; }; then
      VERDICT=ERROR; WHY="$t exit code $rc contradicts its summary"; fi
  done
  if [ -z "$VERDICT" ] && grep -qE "unbound variable|syntax error|command not found" "$W/all"; then
    VERDICT=ERROR; WHY="shell error: $(grep -m1 -oE "[^ ]*(unbound variable|syntax error|command not found).*" "$W/all" | cut -c1-80)"; fi
  if [ -z "$VERDICT" ] && grep -q "^    FAIL: " "$W/all"; then
    case $witness in
      -) : ;;
      "*") grep -qv '^== run ' "$W/witness" || { VERDICT=ERROR; WHY="no witness: the code under test printed nothing"; } ;;
      *) grep -qF -- "$witness" "$W/witness" || { VERDICT=ERROR; WHY="no witness: the code under test never printed \"$witness\" (did it run that far?)"; } ;;
    esac
  fi
  if [ -z "$VERDICT" ]; then
    if ! grep -q "^    FAIL: " "$W/all"; then VERDICT=SURVIVED; WHY="all named tests passed"
    elif other=$(for t in $tests; do grep -q "^    FAIL: " "$W/res.$t" || continue
                   case $expect in =*) grep -qxF "    FAIL: ${expect#=}" "$W/res.$t";; *) grep "^    FAIL: " "$W/res.$t" | grep -qF -- "$expect";; esac \
                     || echo "$t"; done); [ -n "$other" ]
    then VERDICT="WRONG REASON"; WHY="named test(s) failed without the expected check: $(echo $other) ($(grep -m1 '^    FAIL: ' "$W/res.$(echo $other | cut -d' ' -f1)" | sed 's/^ *FAIL: //' | cut -c1-70)); expected: ${expect#=}"
    elif case $expect in =*) grep -qxF "    FAIL: ${expect#=}" "$W/all";; *) grep "^    FAIL: " "$W/all" | grep -qF -- "$expect";; esac
    then VERDICT=KILLED; WHY="diff $lines lines; $(grep "^    FAIL: " "$W/all" | grep -m1 -F -- "${expect#=}" | sed 's/^ *FAIL: //' | cut -c1-110)"
    else VERDICT="WRONG REASON"; WHY="failed: $(grep -m1 '^    FAIL: ' "$W/all" | sed 's/^ *FAIL: //' | cut -c1-90); expected: ${expect#=}"; fi
  fi
  rm -rf "$W"
}

if [ "$ONLY" = --selftest ]; then
  ok=0; bad=0
  while IFS= read -r mu; do
    [ -n "$mu" ] || continue
    IFS='~' read -r name file repl tests expect witness want <<< "$mu"
    judge "$name" "$file" "$repl" "$tests" "$expect" "$witness"
    if [ "$VERDICT" = "$want" ]; then ok=$((ok+1)); echo "selftest ok   $name: $VERDICT ($WHY)"
    else bad=$((bad+1)); echo "selftest FAIL $name: got $VERDICT, wanted $want ($WHY)"; fi
  done <<< "$SELFTEST"
  echo "harness selftest: $ok as expected, $bad not"
  [ $bad = 0 ]; exit
fi

while IFS= read -r mu; do
  [ -n "$mu" ] || continue
  IFS='~' read -r name file repl tests expect witness <<< "$mu"
  n=${name%% *}; [ -n "$ONLY" ] && [ "$ONLY" != "$n" ] && continue
  judge "$name" "$file" "$repl" "$tests" "$expect" "$witness"
  if [ "$VERDICT" = KILLED ]; then KILLED=$((KILLED+1)); else OTHER=$((OTHER+1)); fi
  RESULTS+=("$(printf '%-12s %s (%s)' "$VERDICT" "$name" "$WHY")")
  printf '%-12s %s (%s)\n' "$VERDICT" "$name" "$WHY"
done <<< "$MUTANTS"
c() { printf '%s\n' "${RESULTS[@]}" | grep -c "^$1"; }
echo "mutants: killed $KILLED, not killed $OTHER (survived $(c SURVIVED), wrong reason $(c WRONG), error $(c ERROR), not applied $(c 'NOT APPLIED'), baseline $(c BASELINE)); equivalent (not run, not counted): B28, B38, B52"
[ "$OTHER" = 0 ]
