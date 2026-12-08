# Rex Taxonomy, Blueprints & Lifecycle Reference

## Table of Contents
1. [Target Resolution & Exit Codes](#1-target-resolution--exit-codes)
2. [Workflow Blueprints](#2-workflow-blueprints)
   - [Blueprint A: Feature Dev](#blueprint-a-feature-dev)
   - [Blueprint B: Parallel Agents / Worktrees](#blueprint-b-parallel-agents--worktrees)
   - [Blueprint C: Debug & Incident Triage](#blueprint-c-debug--incident-triage)
   - [Blueprint D: Remote Build & Preview](#blueprint-d-remote-build--preview)
3. [Client Cockpit Operations](#3-client-cockpit-operations)
4. [Safe Teardown & Hygiene Checklist](#4-safe-teardown--hygiene-checklist)

---

## 1. Target Resolution & Exit Codes

Rex resolves `-s`, `-w`, `-b`, and `-C` targets in strict priority order, stopping at the first match tier:
1. **Full immutable ID** (e.g., `session:01a24544-...`, `block:01a24544-...`) — *always prefer in workflows*.
2. **Case-insensitive label** (e.g., `Logs`, `Verify`).
3. **1-based position** (tabs/windows are numbered from `1`, e.g., `-w 2`).
4. **ID suffix** (at least 4 hex characters from the end of the UUID, e.g., `c2a9f3`).

`-S` (server) is the exception: it accepts only a host's exact label from `rex hosts` or an address (`ssh://user@host`, `host:port`). Always pass `-S` and `-C` *before* the subcommand.

### Context Awareness Caveats
- Commands without `-s` act on the session holding `$REX_BLOCK` **except** `rex events`, `rex client ls` (which span all sessions), and `rex api call` (which requires `-s`). Pass `-s "$REX_BLOCK"` explicitly to scope them to the current session.
- With `-S <host>`, Rex ignores `$REX_BLOCK` completely. Always pass `-s <remote_session>`.

### Standard CLI Exit Codes
| Exit Code | Meaning | Workflow Handling |
| :--- | :--- | :--- |
| `0` | Command succeeded | Parse `--json`, save IDs, proceed to Verify |
| `1` | Command failed (or wait timeout) | Inspect stderr/state; do not blindly retry without checking for partial creation |
| `2` | Invalid command line / flags | Check `rex <cmd> --help`; never use tmux flags |
| `3` | Target not found or ambiguous | Re-run `<skill-dir>/scripts/rex_snapshot.py` and disambiguate with full IDs via `AskQuestion` |
| `4` | Server unreachable | Gate via `AskQuestion` to choose another `-S` host or troubleshoot |
| `130` | Interrupted (`SIGINT`) | Report interruption and gate next step |

> Note: `rex wait` and `rex run --wait` exit with the **child program's exit status** (modulo 256), even if it matches `2` or `3`. Use `--json` so a valid child exit writes its JSON payload while an invalid CLI invocation writes nothing to stdout.

---

## 2. Workflow Blueprints

Before executing any blueprint below, confirm the **target host**, **session name** (new vs. existing), **project directory (`$project_dir`)**, and **commands** through one `AskQuestion` gate. Save every returned ID.

### Blueprint A: Feature Dev

**Topology:**
- Session: `<feature-name>`
- Window `Dev`: Editor (`70%` left) + interactive Shell (`30%` right)
- Window `Runtime`: Dev server (interactive shell, `--focus=false`) + Logs (`25%` below)
- Window `Verify`: Test runner (`--keep-open --focus=false`)

```sh
# 1. Create workflow session
created=$(rex new "$feature_name" -c "$project_dir" --window Dev --json) || exit 1
session_id=$(printf '%s' "$created" | jq -er '.session_id')
editor_block=$(printf '%s' "$created" | jq -er '.initial_windows[0].block_ids[0]')

# 2. Label primary block and split companion shell
rex block rename -s "$session_id" "$editor_block" editor
shell_block=$(rex split -s "$session_id" -b "$editor_block" --split=right --ratio 30 \
  --label shell --focus=false -c "$project_dir" --json | jq -er '.block_ids[0]')

# 3. Runtime window: start server in an interactive shell so Ctrl-C returns to prompt
server_block=$(rex window new -s "$session_id" Runtime -c "$project_dir" \
  --focus=false --json | jq -er '.block_ids[0]')
rex block rename -s "$session_id" "$server_block" server
rex send -s "$session_id" -b "$server_block" 'npm run dev' &&
  rex send-key -s "$session_id" -b "$server_block" enter

# Optional logs split below server
logs_block=$(rex split -s "$session_id" -b "$server_block" --split=below --ratio 25 \
  --label logs --focus=false -c "$project_dir" --json -- tail -n 100 -f "$log_file" | jq -er '.block_ids[0]')

# 4. Verify window: pass simple commands directly without sh -c; use --keep-open for output.
#    If shell operators (&&, |) are needed, use single quotes and put exec before the FINAL command:
#    -- sh -c 'make build && exec make test'
test_block=$(rex window new -s "$session_id" Verify -c "$project_dir" \
  --keep-open --focus=false --json -- npm test | jq -er '.block_ids[0]')
rex block rename -s "$session_id" "$test_block" tests
```

> For complex nested layouts created atomically (all-or-nothing), prefer [../assets/lua/workflow-template.lua](../assets/lua/workflow-template.lua) via `rex do -s "$session_id"`.

### Blueprint B: Parallel Agents / Worktrees

**Topology:**
- Session: `<epic-name>`
- Window `Agents`: Horizontal split (`agent-a` in worktree A, `agent-b` in worktree B) with `--focus=false`
- Window `Review`: Diff/verification shell in the main repo

```sh
# Create parallel worker panes in one tab
created=$(rex window new -s "$session_id" Agents -c "$worktree_a" --focus=false --json -- "$agent_cmd") || exit 1
agent_a=$(printf '%s' "$created" | jq -er '.block_ids[0]')
rex block rename -s "$session_id" "$agent_a" agent-a

agent_b=$(rex split -s "$session_id" -b "$agent_a" --split=right --ratio 50 \
  --label agent-b --focus=false -c "$worktree_b" --json -- "$agent_cmd" | jq -er '.block_ids[0]')
```

**Monitoring & Next-Event Gating:**
- Poll/snapshot workers with `uv run <skill-dir>/scripts/rex_snapshot.py -s "$session_id" --include-status`.
- Check OSC 7501 `program_status` records (`working`, `blocked` with `kind`/`msg`, `done`, `error`).
- When a worker reports `blocked` or `done`, capture its screen (`rex capture -s "$session_id" -b "$agent_a" --trim | tail -n 60`) and gate the next action via `AskQuestion`.
- Before sending a reply into a pane, verify `rex block call -s "$session_id" -b "$agent_a" modes`, then send exact text and press Enter explicitly (`rex send` adds no newline):
  ```sh
  rex send -s "$session_id" -b "$agent_a" '<reply>' &&
    rex send-key -s "$session_id" -b "$agent_a" enter
  ```

### Blueprint C: Debug & Incident Triage

**Topology:**
- Window `Triage`: Live logs (`65%` top) + diagnostic shell (`35%` bottom)
- Window `Diff`: Non-interactive VCS diff (`git --no-pager diff` or `jj --no-pager diff` with `--keep-open`)

```sh
# Check VCS (.jj/ vs .git/) before choosing diff command
logs_block=$(rex window new -s "$session_id" Triage -c "$project_dir" --json -- \
  tail -n 200 -f "$log_path" | jq -er '.block_ids[0]')
rex block rename -s "$session_id" "$logs_block" logs

diag_block=$(rex split -s "$session_id" -b "$logs_block" --split=below --ratio 35 \
  --label diag -c "$project_dir" --json | jq -er '.block_ids[0]')

# Snapshot current working tree diff in a dedicated tab
rex window new -s "$session_id" Diff -c "$project_dir" --keep-open --focus=false --json -- \
  git --no-pager diff
```

### Blueprint D: Remote Build & Preview

**Topology:**
- Remote Host (`-S <host>` or `-S ssh://<host>`): Session `<workflow-name>`, `Build` block (`--keep-open` + `rex wait`), optional `Server` block (interactive shell), and a local background/dedicated-pane `rex forward open --url-only` tunnel.

```sh
# 1. Verify host health first (read-only)
rex hosts check --json

# 2. Gate via AskQuestion before creating remote session or running remote jobs
remote_session=$(rex -S "$host" new "$workflow_name" --json | jq -er '.session_id')

# 3. Always cd inside remote command (remote -c silently falls back to $HOME if missing)
build_block=$(rex -S "$host" run -s "$remote_session" --label Build --keep-open --focus=false \
  --json -- sh -c 'cd -- "$HOME/code/app" && exec make test' | jq -er '.block_ids[0]')

# 4. Wait with bounded timeout and inspect result
rex -S "$host" wait -s "$remote_session" --for 10m --json "$build_block"
rex -S "$host" capture -s "$remote_session" -b "$build_block" --trim | tail -n 80

# 5. Optional: start a preview server on the remote host (after AskQuestion confirmation)
server_block=$(rex -S "$host" window new -s "$remote_session" Server --focus=false --json | jq -er '.block_ids[0]')
rex -S "$host" send -s "$remote_session" -b "$server_block" 'cd -- "$HOME/code/app" && npm run dev' &&
  rex -S "$host" send-key -s "$remote_session" -b "$server_block" enter

# 6. Forward runs in the foreground until closed: launch it in a dedicated local Rex pane (or background task)
fwd_block=$(rex run --label Forward --focus=false --json -- \
  rex -S "$host" forward open --url-only -s "$remote_session" "$server_block" | jq -er '.block_ids[0]')
# Read the local URL from the forward pane once ready, and close via `rex forward close` at teardown:
rex capture -b "$fwd_block" --trim
```

---

## 3. Client Cockpit Operations

Client actions control connected Rex GUI apps (Mac, iOS, Windows). Always gate client-visible UI switches via `AskQuestion` so you never yank focus unexpectedly.

```sh
# Discover connected GUI apps (filter info.kind == "app")
rex client ls --json

# Verify supported actions on the chosen client before calling
rex -C "$client_id" actions --json

# Switch the user's app to a workflow session (and optionally a specific window)
rex -C "$client_id" do session.select session_id="$session_id" window_id="$window_id"

# Zoom a pane for review, or restore split layout
rex zoom -s "$session_id" "$block_id" --on
rex zoom -s "$session_id" "$block_id" --off

# Open a URL or local/remote file on the user's computer (forwards localhost automatically)
rex open "http://localhost:3000"
```

> **Note:** Client actions and `rex open` require **Remote Control** enabled in the Rex app's settings. If multiple app clients are connected, ask the user which device (`-C`) to target.

---

## 4. Safe Teardown & Hygiene Checklist

Before closing or stopping any resource:
1. **Inventory first:** Run `uv run <skill-dir>/scripts/rex_snapshot.py --include-status` to inspect every candidate block's `foreground` process, `last_exit`, and `program_status`.
2. **Exclude protected targets:** Never include `$REX_BLOCK` (the agent's pane) or unrelated sessions/windows unless the user explicitly requested them.
3. **Gate via `AskQuestion`:** List the exact labels, full/short IDs, and running commands to be interrupted or closed. Offer safe options (*Interrupt process with Ctrl-C only*, *Close completed/exited panes only*, *Close entire workflow window/session*, *Cancel*).
4. **Stop gracefully when needed:**
   ```sh
   rex send-key -s "$session_id" -b "$block_id" ctrl+c
   ```
   Wait briefly and verify with `rex block call -s "$session_id" -b "$block_id" process` (or handle exit `3` if the pane auto-closed upon exit).
5. **Close by exact full ID at the right taxonomy level:**
   ```sh
   rex block close -s "$session_id" "$block_id"     # single pane
   rex window close -s "$session_id" "$window_id"   # tab + all its panes
   rex kill "$session_id"                           # entire session + all tabs
   ```
   If you opened port forwards, also close them (`rex forward ls` → `rex forward close <id>`).
6. **Verify cleanup:** Re-run `rex session inspect -s "$session_id" --json` (or `rex ls --json`) and report what was closed and what remains running.
