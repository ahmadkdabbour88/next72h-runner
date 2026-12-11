# Restoring next72h from the GitLab backup

This is the procedure for getting the repository next72h back from its GitLab copy (made by
`.github/workflows/backup.yml` and `ci/backup.sh`). It needs nothing from GitHub, nothing from an earlier copy and
nothing on the machine you run it on except git. The test `r47_restore_as_documented` (tests/backup/test_backup.sh)
runs the commands of section 2 exactly as written here, against a backup it has just made.

## 1. What the backup holds, and what it does not

Held: every branch and every tag of next72h, by name and object id, with their whole history; and per run a dated tag
`backup/main/<date>` (or `<date>-2`, `-3` …) pointing at GitHub's main of that day. When GitHub's main was rewritten,
GitHub's new main is kept as `diverged/main-<date>-<sha>` and GitLab's `main` stays as it was.

Not held: anything that is not git data. Issues, pull requests, Actions secrets, environments, settings, workflow
runs and their artifacts, releases' uploaded files, the Cloudflare project. Git LFS is not used by next72h (no
`.gitattributes` with `filter=lfs`, no pointer files; checked on the real data on 2026-12-09), so there is no LFS
store to restore. A ref the backup HELD BACK (its run said `S3: … held back`) is not on GitLab: its last copied state
is, if it had one.

## 2. Restore commands

Replace nothing below by hand except the two values at the top. `GITLAB_URL` is the project's HTTPS address (no user
name or token in it), written exactly as GitLab shows it for cloning, **ending in `.git`**: the token header is sent
only to addresses that start with `GITLAB_URL`, so a different spelling (or a redirect to another address) means no
header and a refused clone, never a token sent elsewhere. `GITLAB_READ_TOKEN` is a GitLab token with `read_repository` on this one project only; it is
given to git as a header in its environment, never in the URL, on the command line or in a file.

```sh restore
GITLAB_URL=${GITLAB_URL:?set GITLAB_URL}
GITLAB_READ_TOKEN=${GITLAB_READ_TOKEN:-}
# the git configuration of this machine plays no part (R4-12: nor git settings inherited from the shell)
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_NAMESPACE \
  GIT_CONFIG GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT GIT_SSH GIT_SSH_COMMAND GIT_PROXY_COMMAND GIT_ASKPASS
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
H=$(printf 'oauth2:%s' "$GITLAB_READ_TOKEN" | base64 -w0)
# 1. every ref and object, into a new folder
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="http.$GITLAB_URL.extraheader" GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $H" \
  git clone -q --mirror "$GITLAB_URL" next72h-restored.git
unset H GITLAB_READ_TOKEN
# 2. integrity: every object present and well-formed
git -C next72h-restored.git fsck --full --strict --no-dangling
# 3. the list of what was restored (compare it with the refs of the last backup run)
git -C next72h-restored.git for-each-ref --format='%(objectname) %(refname)' > restored-refs.txt
# 4. no Git LFS content to fetch: no .gitattributes (at any depth) with filter=lfs on any branch or tag; a check that
#    cannot run stops too (R4-12: it never passes by failing)
REFS=$(git -C next72h-restored.git for-each-ref --format='%(objectname)' refs/heads refs/tags)
[ -n "$REFS" ] || { echo "STOP: the copy holds no branch or tag" >&2; exit 1; }
LFS=0; git -C next72h-restored.git grep -q 'filter=lfs' $REFS -- ':(glob)**/.gitattributes' || LFS=$?
case $LFS in
  0) echo "STOP: a branch or tag uses Git LFS: its LFS files are not in this copy" >&2; exit 1 ;;
  1) ;;
  *) echo "STOP: the LFS check could not run" >&2; exit 1 ;;
esac
# 5. a working copy of main (named: the copy's HEAD may point at another default branch, or at none)
git clone -q --branch main next72h-restored.git next72h
[ "$(git -C next72h rev-parse HEAD)" = "$(git -C next72h-restored.git rev-parse refs/heads/main)" ]
git -C next72h status --porcelain | wc -l
```

The last line prints `0`. `restored-refs.txt` lists every branch and tag with its object id.

## 3. Putting it back on GitHub (only after review)

Push to a NEW, EMPTY repository, never over an existing one: `git push --mirror` makes the destination equal to the
restored copy, which deletes there whatever the copy does not have. From `next72h-restored.git`, with a GitHub
token for that new repository given the same way (header in the environment):

    git push --mirror https://github.com/<owner>/<new-repository>.git

The `backup/*` tags and any `diverged/*` branch can be deleted there afterwards if they are not wanted.

## 4. Checking a real GitLab copy (not done by the tests)

The tests use a local bare repository in GitLab's place. To check the real one, on a machine that holds no other
credential: create a NEW, separate GitLab project for the test; run the backup against it once with a token limited
to that project (Download + Push); run section 2 against it with a `read_repository` token; compare
`restored-refs.txt` with `git ls-remote` of GitHub's next72h at the time of the backup (same ids for every branch and
tag, plus `backup/main/<date>`). Delete the test project and both tokens afterwards. Until this is done once, the
backup is proven against git's own transport and protocol, not against GitLab's server.

## 5. What "restored" means at each level

| Level | Restored by section 2 alone? | What else it takes |
|---|---|---|
| The git repository (every branch, tag, commit, object) | **Yes**, checked by `fsck --full --strict` and `restored-refs.txt` | nothing |
| The project's files (a working copy of main: code, data/, worker/, media/) | **Yes** (step 5) | nothing |
| Rescue bundles in `ci-log-update` (thin: their base commits are on main) | **Yes, as files**; to use one: `git bundle verify` inside the restored copy (its base must be there), then `git fetch <bundle>` | the copy of section 2 (it holds the bases) |
| The run settings: Actions variables, schedules, environments, branch protection, the Cloudflare project, KV namespace, Worker, DNS, the cron timer | **No** (not git data) | the next72h-archive repository: `docs/INFRA.md` and `infra/cloudflare/next72h-cron/` describe them; set them up by hand |
| Secrets and tokens | **No, never** (no value is in any backup) | create NEW tokens with the scopes in SETTINGS-REGISTER.md (§5 environments, §6 secrets; R4-11/R4-12) and `docs/SECRETS.md` of next72h-archive; never reuse an old value. The temporary test repository and its N72T_ tokens of R4-11 are never restored |
| A project that actually runs (site updates, deploys, videos) | **No** | all of the above, then one manual run of each workflow, watched |
