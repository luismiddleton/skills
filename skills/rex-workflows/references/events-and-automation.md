# Rex Events, Lua Automation, Program Status & Remote Continuity

## Table of Contents
1. [Automation Tier Decision Ladder](#1-automation-tier-decision-ladder)
2. [Waiting & Streaming Events from the CLI](#2-waiting--streaming-events-from-the-cli)
3. [Lua Workflow Scripts (`rex do`)](#3-lua-workflow-scripts-rex-do)
4. [Program Status Protocol (OSC 7501)](#4-program-status-protocol-osc-7501)
5. [Interactive `init.lua` Custom Actions (`rex.ui.pick` / `input`)](#5-interactive-initlua-custom-actions-rexuipick--input)
6. [Remote Hosts, Forwarding & Session Restore](#6-remote-hosts-forwarding--session-restore)

---

## 1. Automation Tier Decision Ladder

Choose the simplest mechanism that fits the workflow; confirm the choice at an `AskQuestion` gate before writing or running scripts:

| Tier | Tooling | Use When | Avoid When |
| :--- | :--- | :--- | :--- |
| **1. Direct CLI** | `rex new`, `window new`, `split`, `run`, `wait`, `capture` | Interactive, human-gated 1–3 pane stages where each step pauses at `AskQuestion` | Complex nested 4+ pane layouts or reactive multi-event listeners |
| **2. Shell Script** | `#!/bin/sh` + `rex ... --json` + `jq` | Simple linear CI/local wrappers (run tests in split, wait, zoom on fail) | Long-lived event loops (shell JSON pipelines are brittle) |
| **3. `rex do` Lua Script** | `rex do workflow.lua key=val` (`rex.layout`, `rex.wait`, `rex.on`, timers) | Atomic multi-pane layouts, reacting to `terminal.child_exited` / `program_status_changed` / `bell`, or cross-session watchers | Permanent keybindings or native command-palette menus |
| **4. `init.lua` Custom Action** | `rex.action{ ... }` + `rex.ui.pick` / `rex.ui.input` + `rex.bind` | User-triggered command-palette workflows with native Rex prompts and keyboard shortcuts | Event handlers (`rex.on` is invalid in `init.lua`) |

---

## 2. Waiting & Streaming Events from the CLI

### Bounded Stage Wait (`rex wait`)
Always pass `--for <duration>` and `--json` so waits cannot hang indefinitely:

```sh
# Wait up to 10m for a terminal block's child process to exit (works with --keep-open)
rex wait -s "$session_id" --for 10m --json "$block_id"
```

- For a terminal block, `rex wait` returns the child process's exit status (modulo 256).
- For a window or session, `rex wait` returns `0` when that resource closes/destroys.
- A timeout exits with status `1` — **never assume failure on timeout**; inspect `rex block call -s "$session_id" -b "$block_id" process` to check whether the program is still running (`last_exit == null`) and gate the next step via `AskQuestion` (*Keep waiting*, *Inspect live output*, *Interrupt with Ctrl-C*).

### Streaming Server Events (`rex events`)
`rex events` follows **all** sessions unless scoped with `-s`:

```sh
# Scope to current session as NDJSON
rex events -s "$REX_BLOCK" --json
```

Use `rex events` only for targeted observation and always stop it when done. For event-driven reactions, prefer a `rex do` Lua script with `rex.on` and `--for <duration>`.

---

## 3. Lua Workflow Scripts (`rex do`)

`rex do` executes Lua 5.1 scripts locally against the target Rex server (`-s`, `-b`, `-S`). When documentation and the connected server differ, check `rex api list` / `rex api describe` and test against the connected server version.

```sh
rex do ./workflow.lua name=Dev cwd="$PWD" --json
rex do -s "$session_id" ./watch.lua --for 15m --fail-fast
rex do ./watch.lua --all --for 30m
rex do -e 'return rex.call("session.list")' --json
```

### Key Lua Primitives (`v1.0+` Compatible)
- **Context globals:** `rex.session_id`, `rex.block_id`, `rex.args` (typed scalars from `key=val`, or JSON via `--args '{...}'` / `@args.json`).
- **Session API helpers:** `rex.session.new_window{ ... }`, `rex.session.new_split{ ... }`, `rex.session.set_block_label{ ... }`, `rex.session.zoom_block{ ... }`, `rex.session.view{}`. Every call returns `result, err` — always check `if err ~= nil then error(err, 0) end`.
- **Calling block methods (`v1.0+` portable):**
  ```lua
  local terminal = "com.superlogical.terminal"
  local proc, err = rex.block.call(terminal, "process", { block_id = block_id })
  if err ~= nil then error(err, 0) end
  local status, serr = rex.block.call(terminal, "program_status", { block_id = block_id })
  if serr ~= nil then error(serr, 0) end
  ```
  *(Newer snapshot/post-1.0.1 Rex servers also add `rex.block(target)` handle shorthand; prefer `rex.block.call(...)` for `v1.0+` compatibility unless verified on the connected server.)*
- **Sequential event wait (`rex.wait`):**
  ```lua
  local ev, ctx = rex.wait("terminal.child_exited", { block_id = block_id }, 600)
  if ev == nil then error("timed out waiting for block", 0) end
  ```
- **Reactive event handler (`rex.on`):**
  ```lua
  -- React to blocked or failed programs across sessions
  rex.on("terminal.program_status_changed", function(ctx, ev)
    -- Handlers must be registered at top level, never inside another handler.
    -- API calls inside a handler default to ctx.session_id.
  end)
  ```
- **Common event names:** `terminal.child_exited` (`exit_code`), `terminal.program_status_changed`, `terminal.pwd_changed` (`pwd`), `terminal.title_changed` (`title`), `terminal.bell`, `block_created`, `block_closed`, `window_created`, `window_closed`, `session_created`, `session_destroyed`, `session_view_changed`.
  - *Gotcha:* Rex does not validate event names at registration; a typo registers silently and never fires. `rex block inspect --json | jq '.api.events | keys'` returns bare event names (`child_exited`, `program_status_changed`), so prepend `terminal.` (or `com.superlogical.terminal.`) when passing block events to `rex.on` / `rex.wait`.
- **Timers (`rex.after`, `rex.every`):** Use `rex.after` to debounce bursty events like `session_view_changed`. Always cancel replaced timers (`t:cancel()`); hitting the 1,024-timer cap aborts the script with exit `1`. Pass `ctx.session_id` explicitly inside timer callbacks created from handlers.
- **Running commands from Lua:** Never use `os.execute` or `io.popen` (unavailable). Use `rex.exec{ "git", "status" }` (runs locally where `rex do` executes; `rex.exec.start` streams stdout/stderr). To run on a remote session's host, use `rex.session.new_window` / `new_split` or check `type(rex.exec.session) == "function"` on newer servers that expose `rex.exec.session`.
- **Clean exit:** Call `rex.stop(code)` from a handler to terminate with exit status `code`.

---

## 4. Program Status Protocol (OSC 7501)

Programs and workflow scripts can report structured status to Rex via OSC 7501, which Rex displays on tabs/session pickers and exposes via `rex block call -b <id> program_status` and `terminal.program_status_changed` events.

### States & Kinds
| `state` | Meaning | Survives Exit / New Prompt? |
| :--- | :--- | :--- |
| `idle` | Waiting for next user instruction | Until replaced/cleared |
| `working` | Actively running (optional `progress=0..100`) | Cleared on exit/prompt |
| `blocked` | Needs user action (`kind=permission\|question\|auth`, `msg`) | Cleared on exit/prompt |
| `done` | Finished; result ready to inspect | **Yes** (survives exit/prompt) |
| `error` | Failed and stopped | **Yes** (survives exit/prompt) |
| `clear` | Removes record (and child `id` records beneath it) | N/A |

### Emitting OSC 7501 from Workflow Scripts
`msg` and `title` must be single-line UTF-8 encoded as standard base64 (no control characters):

```sh
rex_status() {
  state="$1"; app="$2"; msg="$3"; extra="${4:-}"
  b64=$(printf '%s' "$msg" | base64 | tr -d '\n')
  if [ -n "$extra" ]; then
    printf '\033]7501;state=%s:app=%s:%s:msg=%s\033\\' "$state" "$app" "$extra" "$b64"
  else
    printf '\033]7501;state=%s:app=%s:msg=%s\033\\' "$state" "$app" "$b64"
  fi
}

rex_status working deploy "Running smoke tests" "progress=50"
rex_status blocked deploy "Approve prod rollout?" "kind=permission"
rex_status done deploy "Deploy verified"
```

---

## 5. Interactive `init.lua` Custom Actions (`rex.ui.pick` / `input`)

When the user wants a reusable workflow directly inside the **Rex command palette** or bound to a key, author a `rex.action` in `init.lua` (confirm via `AskQuestion` before editing `init.lua` and reloading with `rex config reload`):

```lua
rex.action{
  name  = "workflow_launch",
  title = "Workflow: Launch Stage…",
  args  = { stage = "string?" },
  run   = function(ctx, args)
    local stage = args.stage or rex.ui.pick{
      title = "Select workflow stage",
      items = {
        { id = "dev", title = "Dev (Editor + Shell)", icon = "code" },
        { id = "verify", title = "Verify (Test Suite)", icon = "terminal" },
      },
    }
    if stage == nil then return end -- cancelled, timeout, no_client, busy, etc.
    -- Provision window/split for chosen stage...
  end,
}
```

### Critical `rex.ui` Constraints
- Only works inside a `rex.action`'s `run` function (and direct calls from it).
- **Fails (`nil, "failed"`)** inside: direct `rex.bind(key, fn)` closures, `rex.on` handlers, `init.lua` top level, `pcall`/`xpcall`, or `rex.invoke`.
- Always support optional `args` so `rex do workflow_launch stage=verify` can run non-interactively when desired.

---

## 6. Remote Hosts, Forwarding & Session Restore

### Remote Hosts (`-S`)
1. Inspect configured hosts first: `rex hosts check --json`.
2. Direct hosts use `-S <label>`; SSH fallback uses `-S ssh://[user@]host[:port]`.
3. Never run `ssh host rex ...` or manual `ssh -L` tunnels—use `rex -S` and `rex forward`.
4. Gate before running `rex server install --yes --label <name> ssh://<host>` (modifies remote host, Linux-only today) or `rex cp` (overwrites destination files without prompting—check destination first).
5. **Port forwarding (runs in the foreground until interrupted/closed):**
   - Launch `rex -S <host> forward open --url-only -s <remote_session> <block_id|port>` or `rex -S <host> forward share 3000` in a background task or dedicated local Rex pane (`rex run --label Forward --focus=false -- ...`) so the agent shell does not hang.
   - Read the forwarded URL from stdout/pane capture (omit `--url-only` only when the user wants it opened in their browser).
   - List and tear down active forwards with `rex forward ls` and `rex forward close <id>`.
   - Only run `rex forward ssh-agent --session <id>` when explicitly requested and confirmed (lends local SSH signing keys to every terminal in that session).

### Session Restore & Resume Diagnostics
Multi-day Rex workflows survive server restarts, restoring sessions, windows, labels, and trusted programs (e.g., Claude Code, Pi, or custom `detect` rules).
- Check what a block will resume on restart:
  ```sh
  rex block call -s "$session_id" -b "$block_id" program_resume_records
  ```
- Inspect active resume trust rules:
  ```sh
  rex config check
  ```
- Look at `chosen`, `trusted`, and `untrusted_reason` (`no_rule`, `dir_not_allowed`, `flag_not_listed`, `wrapped`, `config_incomplete`). Never store secrets in `--env` or CLI flags of resumed programs (saved in plaintext in the server snapshot).
