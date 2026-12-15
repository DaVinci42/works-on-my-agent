---
name: nixpkgs-version-bump
description: >-
  Automate Nixpkgs package version updates from a GitHub issue or package request through local verification, Draft PR preparation, and user-authorized post-Eval nixpkgs-review-gha multi-platform CI triggering (自动完成 Nixpkgs 软件包版本更新：解析 Issue、查重 Open PR、查看 nixpkgs-update 日志、评估目标软件包支持的平台、同步 upstream/master、运行 nix-update、修复沙盒测试、nixfmt 与 nixpkgs-review 验证、准备 Draft PR；仅在用户明确授权时，等 PR Eval CI 通过后按支持平台触发 nixpkgs-review-gha review.yml 且始终排除 x86_64-darwin).
  Use whenever the user shares a NixOS/nixpkgs update issue link, asks to bump a package in a local nixpkgs checkout, wants to fix a failing r-ryantm / nixpkgs-update bump and prepare an upstream PR, or asks to run remote multi-platform nixpkgs-review GitHub Actions after PR evaluation passes.
---

# Nixpkgs Package Version Bump & PR Preparation

## Core Rules

1. **Default to latest**: Run `nix-update --commit <pkg>` without `--version` unless a specific version is requested.
2. **Gate remote GitHub actions**: Never run `git push`, `gh pr create`, `gh pr ready`, or `gh workflow run` without explicit user authorization; print the prepared PR body, `gh auth status`, and commands first.
3. **Single commit & AI policy**: Squash into one `<pkg>: <old> -> <new>` commit before `nixpkgs-review rev HEAD`. Per `CONTRIBUTING.md#automationai-policy`, only generate the subject, trailers (`Fix:`, `Changelog:`, `Diff:`, `Assisted-by:`), and factual verification lists—**never write LLM prose into commits or PR descriptions** (ask the user for their own wording when non-trivial fixes need explanation). Add `Assisted-by: <Tool> (<Model-with-version>)` (no emojis, never `Co-authored-by:`) when LLM edits contributed (pure `nix-update` bumps are exempt).
4. **Preserve PR template verbatim**: Keep all HTML comments and sections of `.github/PULL_REQUEST_TEMPLATE.md`; check `[x]` only for verified items, and leave `Follows the [automation/AI policy]` unchecked until the user reviews the diff.
5. **Respect platforms & exclude `x86_64-darwin`**: Check `lib.meta.availableOn`, skip local builds if unsupported on the host, and **always set `x86_64-darwin=no`** in `nixpkgs-review-gha`.

## Workflow

### 1. Pre-check (Run in Parallel)

1. **Issue**: `gh issue view <ISSUE> -R NixOS/nixpkgs` (fallback: `fetch`).
2. **Duplicate PRs**: `gh pr list -R NixOS/nixpkgs --state open --search "<pkg>: in:title"` — stop if one exists.
3. **Bot logs**: Fetch `https://nixpkgs-update-logs.nixos.org/<pkg>/` and read the **last** log entry.
4. **Supported platforms**:
   ```bash
   nix eval --impure --json --expr '
     let pkgs = import ./. {}; p = pkgs.<pkg>; in {
       platforms = p.meta.platforms or null;
       badPlatforms = p.meta.badPlatforms or [];
       supported = builtins.listToAttrs (map (s: {
         name = s;
         value = pkgs.lib.meta.availableOn { system = s; } p;
       }) [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ]);
     }'
   ```

### 2. Sync `upstream/master` & Create Branch

Check `git status --porcelain` first; if dirty, ask the user (`git worktree`, stash, or discard) before switching branches. Expand `gprum` explicitly:

```bash
git status --porcelain
git checkout master
git pull --rebase upstream master
git checkout -b "update-<pkg>"
```

### 3. Update, Triage & Verify Locally

Offload slow builds (`nix-update`, `nix-build`, `nixpkgs-review`) via `agent_dispatch` (raised `auto_background_after`) so the foreground never `sleep`-polls.

```bash
nix-update --commit "<pkg>"
printf 'nix_update_exit_status=%s\n' "$?"
```

When triaging failures or improving automation:
- **Host network vs. package bug**: Socket errors like `Errno 57` on PyPI/npm registries indicate macOS endpoint filtering (e.g. Defender `netext`), not a broken fetcher—do not rewrite valid fetchers.
- **Patches & licenses**: Drop upstreamed patches, refresh conflicts, and check sub-crates for new unfree licenses (e.g. `bsl11`).
- **Sandbox tests (fix env before skipping)**:
  - Darwin localhost bind -> `__darwinAllowLocalNetworking = true;`
  - Unwritable `$HOME` -> `writableTmpDirAsHomeHook` in `nativeCheckInputs`
  - Hardcoded `/bin` or `/usr/bin` -> `substituteInPlace ... --replace-fail` with `lib.getExe'` (`patchShebangs` only rewrites `#!`)
  - Local services / concurrency -> `redisTestHook` / `postgresqlTestHook` / `memcachedTestHook`, or `checkPhaseThreadLimitHook`
  - Skip narrow tests (`disabledTests` / `cargoTestFlags`) only as a last resort.
- **`updateScript`**: If bot logs show multi-hash / missing `updateScript` failure and `nix-update` works cleanly, consider adding `passthru.updateScript = nix-update-script { };` and verifying via `nix-shell maintainers/scripts/update.nix --argstr package "<pkg>" --argstr skip-prompt true`.
- **Format, build & smoke test**:
  ```bash
  nixfmt --check <modified-nix-files>
  nix-build -A "<pkg>"   # match host sandbox policy (Linux default; Darwin true or relaxed; add --arg config '{ allowUnfree = true; }' if unfree)
  ```
  Verify output appropriately (`./result/bin/<bin>` with `--version`/`--help`/subcommand, or `passthru.tests`). Cached Linux outputs do not verify Darwin.

### 4. Squash Commit & Run `nixpkgs-review`

If `nix-update --commit` did not commit, run `nix-update --commit --version=skip "<pkg>"` (or `git commit`), then amend into one commit (subject + trailers only; include user notes only if user-provided):

```bash
git add -u
git commit --amend -m "$(cat <<'EOF'
<pkg>: <old-version> -> <new-version>

Fix: <nixpkgs-update-log-url-if-applicable>
Changelog: <changelog-url>
Diff: https://github.com/<owner>/<repo>/compare/<old-tag>...<new-tag>

Assisted-by: <Tool> (<Model-with-version>)  # only when LLM edits contributed
EOF
)"
nixpkgs-review rev HEAD --no-shell
```

### 5. Prepare PR Material

1. Read `.github/PULL_REQUEST_TEMPLATE.md` verbatim and prepend:
   - `Resolves #<ISSUE>`, `Fix: <log-url>` (if applicable), `Changelog:` / `Diff:`
   - Factual `Local verification on \`<host-system>\`:` bullets with exact commands run and observed results (no prose):
     ```markdown
     Local verification on `<host-system>`:
     - `<actual nix-build command>`: passed
     - `<actual smoke test / passthru.tests / update.nix command>`: `<observed result>`
     ```
   - User-authored notes only (if any); check `[x]` only for verified items.
2. Write to `"${TMPDIR:-/tmp}/nixpkgs-pr-<pkg>.md"`, display it, run `gh auth status`, and output:
   ```bash
   gh auth status
   git push -u origin "update-<pkg>"
   gh pr create --repo NixOS/nixpkgs --draft \
     --head "<github-user>:update-<pkg>" --base master \
     --title "<pkg>: <old-version> -> <new-version>" \
     --body-file "${TMPDIR:-/tmp}/nixpkgs-pr-<pkg>.md"
   ```

### 6. Post-PR (Explicit Authorization Required): Eval CI & `nixpkgs-review-gha`

Once authorized (resolve `<github-user>` via `gh api user --jq .login` or `origin`):

1. **Map final supported platforms** (skip dispatch if none of the 3 are supported):
   `x86_64-linux` (`true|false`), `aarch64-linux` (`true|false`), `x86_64-darwin` (**always `no`**), `aarch64-darwin` (`yes_sandbox_relaxed|no`).
2. **Wait for Eval & dispatch asynchronously via `agent_dispatch`** (never `sleep` in the foreground session—keep all 20s/5m/16m waits inside the async subagent so the main chat stays responsive):
   - Poll `gh pr checks <PR> -R NixOS/nixpkgs --json name,state,bucket` every 20s (`auto_background_after: 600`; ignore non-zero exit codes when checks are pending).
   - Abort on any Eval failure/cancel: `jq -e 'any(.[]; (.name | startswith("Eval")) and (.bucket == "fail" or .bucket == "cancel"))'`.
   - Proceed on `jq -e 'any(.[]; .name == "Eval Summary" and .state == "SUCCESS")'` (or all `Eval / *` pass/skipping with `Eval / compare` `SUCCESS`).
   - Dispatch and capture the matching run ID (`displayTitle` containing `#<PR>`):
     ```bash
     gh workflow run review.yml -R "<github-user>/nixpkgs-review-gha" \
       -f pr="<PR>" -f x86_64-linux="<true|false>" -f aarch64-linux="<true|false>" \
       -f x86_64-darwin=no -f aarch64-darwin="<yes_sandbox_relaxed|no>"
     printf 'workflow_dispatch_exit_status=%s\n' "$?"
     gh run list -R "<github-user>/nixpkgs-review-gha" -w review.yml -L 5 --json databaseId,displayTitle,status,url
     ```
3. **Monitor GHA run with Darwin runner-timeout retry (in the same subagent)**:
   - Wait for `prepare` to finish and confirm expected `review (<system>)` jobs spawned (never `x86_64-darwin`).
   - Poll `gh run view <run_id> -R "<github-user>/nixpkgs-review-gha" --json status,conclusion,jobs` every **5m (`300s`)** (run each wait+check as its own bash call with `auto_background_after: 1200` so multi-hour retries never get auto-backgrounded).
   - Wait until `status == "completed"` before rerunning (GitHub rejects `rerun --failed` while the run is still `in_progress`).
   - If `conclusion != "success"`: check `prepare` and all non-Darwin `review (*)` jobs (ignoring downstream `report`). If all of them succeeded and `review (aarch64-darwin)` failed/cancelled/timed out from runner acquisition timeout (no completed build step or log shows runner wait/timeout), run `gh run rerun <run_id> -R "<github-user>/nixpkgs-review-gha" --failed` and switch to **16m (`960s`)** polling (repeating `rerun --failed` after each completed timeout) until `conclusion == "success"`.
   - Abort immediately with the failing job summary on any real build/test error.
   - Once the subagent reports `conclusion == "success"`, the main session updates PR platform checkboxes with the run URL and (after user confirms) checks `Follows the [automation/AI policy]` and runs `gh pr ready <PR> -R NixOS/nixpkgs`.
