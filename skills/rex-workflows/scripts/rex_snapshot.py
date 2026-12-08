#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
rex_snapshot.py
Deterministic, read-only Rex workflow inventory CLI for feeding AskQuestion gates.

Aggregates rex whoami, client ls, session inspect, and optional per-block
process, program_status (OSC 7501), modes, and ports into JSON or Markdown.

Exit codes:
  0  Success
  1  Runtime or JSON parse failure
  2  Invalid CLI usage
  3  Requested session target not found or ambiguous
  4  rex CLI missing on PATH or Rex server unreachable
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import subprocess
import sys
from typing import Any


class RexCommandError(RuntimeError):
    """Raised when a rex CLI invocation fails."""

    def __init__(self, message: str, returncode: int) -> None:
        super().__init__(message)
        self.returncode = returncode


def short_id(full_id: str | None) -> str:
    """Return the last 6 hex characters of a Rex resource ID for compact display."""
    if not full_id:
        return ""
    tail = full_id.split(":", 1)[-1]
    return tail[-6:] if len(tail) >= 6 else tail


def run_rex_json(
    args: list[str],
    *,
    server: str | None = None,
    timeout: float = 10.0,
) -> Any:
    """Execute a read-only rex CLI command and parse its JSON stdout."""
    cmd = ["rex", "--autostart=false"]
    if server:
        cmd.extend(["-S", server])
    cmd.extend(["--timeout", f"{int(max(1, round(timeout)))}s"])
    cmd.extend(args)

    try:
        proc = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            timeout=timeout + 2.0,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RexCommandError("rex executable not found on PATH", 4) from exc
    except subprocess.TimeoutExpired as exc:
        raise RexCommandError(
            f"rex command timed out after {timeout:.0f}s: {' '.join(cmd)}", 4
        ) from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        raise RexCommandError(detail, proc.returncode)

    raw = proc.stdout.strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RexCommandError(
            f"failed to parse JSON from `{' '.join(cmd)}`: {exc}", 1
        ) from exc


def extract_blocks(window: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect unique blocks across all layers of an inspected window."""
    seen: set[str] = set()
    blocks: list[dict[str, Any]] = []
    for layer in window.get("layers") or []:
        layer_kind = layer.get("kind", "tiled")
        for blk in layer.get("blocks") or []:
            bid = blk.get("block_id")
            if not bid or bid in seen:
                continue
            seen.add(bid)
            blocks.append(
                {
                    "block_id": bid,
                    "short_id": short_id(bid),
                    "label": blk.get("label") or "",
                    "creator_name": blk.get("creator_name") or "",
                    "flavor": blk.get("flavor") or "",
                    "layer_kind": layer_kind,
                    "focused": bid == window.get("focused_block_id"),
                    "zoomed": bid
                    in (
                        window.get("zoomed_block_id"),
                        window.get("tiled_zoomed_block_id"),
                    ),
                }
            )
    return blocks


def inspect_block_status(
    session_id: str,
    block: dict[str, Any],
    *,
    server: str | None,
    timeout: float,
) -> dict[str, Any]:
    """Query process, program_status, modes, and ports for a terminal block."""
    if block.get("creator_name") != "com.superlogical.terminal":
        return {}

    bid = block["block_id"]
    base = ["block", "call", "-s", session_id, "-b", bid]
    result: dict[str, Any] = {}
    errors: dict[str, str] = {}

    for method in ("process", "program_status", "modes", "ports"):
        try:
            data = run_rex_json([*base, method], server=server, timeout=timeout)
        except RexCommandError as exc:
            errors[method] = str(exc)
            continue

        if method == "process":
            fg = data.get("foreground") or {}
            result["process"] = {
                "foreground": fg.get("name"),
                "cwd": fg.get("cwd"),
                "last_exit": data.get("last_exit"),
            }
        elif method == "program_status":
            records = []
            for rec in data.get("records") or []:
                records.append(
                    {
                        "id": rec.get("id") or "root",
                        "state": rec.get("state"),
                        "kind": rec.get("kind"),
                        "app": rec.get("effective_app") or rec.get("app"),
                        "progress": rec.get("progress"),
                        "msg": rec.get("msg"),
                    }
                )
            result["program_status"] = records
        elif method == "modes":
            result["screen"] = data.get("screen") or "primary"
        elif method == "ports":
            ports = [
                {
                    "port": p.get("port"),
                    "address": p.get("address"),
                    "protocol": p.get("protocol"),
                }
                for p in (data.get("ports") or [])
                if p.get("port") is not None
            ]
            result["ports"] = ports

    if errors:
        result["status_errors"] = errors
    return result


def collect_snapshot(
    *,
    server: str | None,
    session_target: str | None,
    include_status: bool,
    timeout: float,
) -> dict[str, Any]:
    """Gather a complete, read-only Rex workflow snapshot."""
    whoami = run_rex_json(["whoami", "--json"], server=server, timeout=timeout)
    clients_raw = run_rex_json(["client", "ls", "--json"], server=server, timeout=timeout)

    app_clients = []
    for client in clients_raw.get("clients") or []:
        info = client.get("info") or {}
        if info.get("kind") == "app":
            app_clients.append(
                {
                    "client_id": client.get("client_id"),
                    "short_id": short_id(client.get("client_id")),
                    "label": info.get("label") or info.get("name") or "",
                    "platform": info.get("platform") or "",
                    "version": info.get("version") or "",
                    "connection_state": client.get("connection_state") or "",
                    "session_ids": client.get("session_ids") or [],
                }
            )

    inspected_sessions: list[dict[str, Any]] = []
    warnings: list[str] = []
    if session_target:
        inspected_sessions.append(
            run_rex_json(
                ["session", "inspect", session_target, "--json"],
                server=server,
                timeout=timeout,
            )
        )
    else:
        ls_data = run_rex_json(["ls", "--json"], server=server, timeout=timeout)
        session_ids = [
            s["session_id"]
            for s in (ls_data.get("sessions") or [])
            if s.get("session_id")
        ]
        if session_ids:
            with ThreadPoolExecutor(max_workers=min(8, len(session_ids))) as pool:
                futures = [
                    (
                        sid,
                        pool.submit(
                            run_rex_json,
                            ["session", "inspect", sid, "--json"],
                            server=server,
                            timeout=timeout,
                        ),
                    )
                    for sid in session_ids
                ]
                for sid, fut in futures:
                    try:
                        inspected_sessions.append(fut.result())
                    except RexCommandError as exc:
                        if exc.returncode == 3:
                            warnings.append(
                                f"skipped vanished session {sid}: {exc}"
                            )
                            continue
                        raise

    env_rex_block = None if server else (os.environ.get("REX_BLOCK") or None)
    current_block_id = whoami.get("block_id") or ""
    current_session_id = whoami.get("session_id") or ""

    sessions_out: list[dict[str, Any]] = []
    status_jobs: list[tuple[str, dict[str, Any]]] = []

    for sess in inspected_sessions:
        sid = sess.get("session_id") or ""
        active_wid = sess.get("active_window_id")
        windows_out = []
        for idx, win in enumerate(sess.get("windows") or [], start=1):
            wid = win.get("window_id") or ""
            blocks = extract_blocks(win)
            for blk in blocks:
                blk["is_agent_pane"] = bool(
                    current_block_id and blk["block_id"] == current_block_id
                )
                if include_status:
                    status_jobs.append((sid, blk))
            windows_out.append(
                {
                    "index": idx,
                    "window_id": wid,
                    "short_id": short_id(wid),
                    "label": win.get("label") or "",
                    "active": wid == active_wid,
                    "focused_block_id": win.get("focused_block_id"),
                    "zoomed_block_id": win.get("zoomed_block_id"),
                    "blocks": blocks,
                }
            )
        sessions_out.append(
            {
                "session_id": sid,
                "short_id": short_id(sid),
                "label": sess.get("label") or "",
                "is_current": bool(current_session_id and sid == current_session_id),
                "window_count": len(windows_out),
                "block_count": sum(len(w["blocks"]) for w in windows_out),
                "windows": windows_out,
            }
        )

    if include_status and status_jobs:
        with ThreadPoolExecutor(max_workers=min(8, len(status_jobs))) as pool:
            futures = [
                (
                    blk,
                    pool.submit(
                        inspect_block_status,
                        sid,
                        blk,
                        server=server,
                        timeout=timeout,
                    ),
                )
                for sid, blk in status_jobs
            ]
            for blk, fut in futures:
                blk.update(fut.result())

    attention: list[dict[str, Any]] = []
    for sess in sessions_out:
        for win in sess["windows"]:
            for blk in win["blocks"]:
                reasons: list[str] = []
                for rec in blk.get("program_status") or []:
                    state = rec.get("state")
                    if state in {"blocked", "error", "done"}:
                        detail = state
                        if rec.get("kind"):
                            detail += f"({rec['kind']})"
                        if rec.get("msg"):
                            detail += f": {rec['msg']}"
                        reasons.append(detail)
                last_exit = (blk.get("process") or {}).get("last_exit")
                if isinstance(last_exit, int) and last_exit != 0:
                    reasons.append(f"last_exit={last_exit}")
                if reasons:
                    attention.append(
                        {
                            "session_id": sess["session_id"],
                            "session_label": sess["label"],
                            "window_id": win["window_id"],
                            "window_label": win["label"],
                            "block_id": blk["block_id"],
                            "block_label": blk["label"],
                            "short_id": blk["short_id"],
                            "reasons": reasons,
                        }
                    )

    return {
        "server": server or "local",
        "rex_version": whoami.get("rex_version"),
        "api_revision": whoami.get("api_revision"),
        "endpoint": whoami.get("endpoint"),
        "current": {
            "session_id": current_session_id or None,
            "window_id": whoami.get("window_id"),
            "block_id": current_block_id or None,
            "env_rex_block": env_rex_block,
        },
        "app_clients": app_clients,
        "attention": attention,
        "warnings": warnings,
        "sessions": sessions_out,
    }


def render_markdown(snapshot: dict[str, Any]) -> str:
    """Format a snapshot as a compact Markdown summary for agent reasoning."""
    lines: list[str] = []
    ver = snapshot.get("rex_version") or "unknown"
    rev = snapshot.get("api_revision")
    rev_part = f", api rev {rev}" if rev is not None else ""
    lines.append(
        f"# Rex Workflow Snapshot (`{snapshot['server']}`, rex {ver}{rev_part})"
    )

    cur = snapshot.get("current") or {}
    if cur.get("session_id") or cur.get("block_id"):
        lines.append(
            f"- **Agent location:** session `…{short_id(cur.get('session_id'))}`"
            f" / block `…{short_id(cur.get('block_id'))}`"
        )

    clients = snapshot.get("app_clients") or []
    if clients:
        client_desc = ", ".join(
            f"{c['label']} (`…{c['short_id']}`, {c['platform']})" for c in clients
        )
        lines.append(f"- **App clients:** {client_desc}")
    else:
        lines.append("- **App clients:** none connected")

    attention = snapshot.get("attention") or []
    if attention:
        lines.append("")
        lines.append("## Attention Needed")
        for item in attention:
            reasons = "; ".join(item["reasons"])
            lines.append(
                f"- **{item['session_label']} / {item['window_label']} / "
                f"{item['block_label']}** (`…{item['short_id']}`): {reasons}"
            )

    warnings = snapshot.get("warnings") or []
    if warnings:
        lines.append("")
        lines.append("## Warnings")
        for warn in warnings:
            lines.append(f"- {warn}")

    lines.append("")
    lines.append("## Sessions")
    sessions = snapshot.get("sessions") or []
    if not sessions:
        lines.append("_No active sessions._")
        return "\n".join(lines) + "\n"

    for sess in sessions:
        cur_tag = " *(current)*" if sess.get("is_current") else ""
        lines.append(
            f"### {sess['label'] or '(unlabeled)'} (`…{sess['short_id']}`){cur_tag}"
        )
        lines.append(f"- Full ID: `{sess['session_id']}`")
        for win in sess["windows"]:
            act_tag = " *(active)*" if win.get("active") else ""
            lines.append(
                f"- **Window {win['index']}: {win['label'] or '(unlabeled)'}** "
                f"(`…{win['short_id']}`){act_tag}"
            )
            for blk in win["blocks"]:
                flags: list[str] = []
                if blk.get("is_agent_pane"):
                    flags.append("agent-pane")
                if blk.get("focused"):
                    flags.append("focused")
                if blk.get("zoomed"):
                    flags.append("zoomed")
                if blk.get("screen") == "alternate":
                    flags.append("alt-screen")
                if blk.get("status_errors"):
                    flags.append("status-partial")

                meta_parts: list[str] = []
                proc = blk.get("process") or {}
                if proc.get("foreground"):
                    meta_parts.append(f"fg={proc['foreground']}")
                if proc.get("last_exit") is not None:
                    meta_parts.append(f"exit={proc['last_exit']}")
                statuses = blk.get("program_status") or []
                if statuses:
                    st_str = ",".join(
                        f"{r.get('state')}"
                        + (f":{r['kind']}" if r.get("kind") else "")
                        for r in statuses
                    )
                    meta_parts.append(f"status={st_str}")
                ports = blk.get("ports") or []
                if ports:
                    port_nums = ",".join(str(p["port"]) for p in ports[:5])
                    meta_parts.append(f"ports={port_nums}")

                flag_str = f" [{', '.join(flags)}]" if flags else ""
                meta_str = f" — {'; '.join(meta_parts)}" if meta_parts else ""
                lines.append(
                    f"  - Block **{blk['label'] or '(unlabeled)'}** "
                    f"(`{blk['block_id']}`){flag_str}{meta_str}"
                )
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only Rex workflow inventory CLI. Collects hosts/clients, "
            "sessions, windows, blocks, and optional live terminal status "
            "(process, OSC 7501 program_status, screen mode, ports)."
        )
    )
    parser.add_argument(
        "-S",
        "--server",
        help="Target Rex host label or server address (e.g., devbox or ssh://devbox).",
    )
    parser.add_argument(
        "-s",
        "--session",
        help="Restrict snapshot to a single session (full ID, label, or suffix).",
    )
    parser.add_argument(
        "--include-status",
        action="store_true",
        help="Also query per-block process, program_status (OSC 7501), modes, and ports.",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Output format (default: json).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Per-command timeout in seconds, must be > 0 (default: 10).",
    )
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be greater than 0")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)

    if shutil.which("rex") is None:
        print(
            "ERROR: 'rex' CLI not found on PATH. Ensure Rex is installed and REX_BIN_DIR is on PATH.",
            file=sys.stderr,
        )
        return 4

    try:
        snapshot = collect_snapshot(
            server=args.server,
            session_target=args.session,
            include_status=args.include_status,
            timeout=args.timeout,
        )
    except RexCommandError as exc:
        msg = str(exc)
        if msg.startswith("Error: "):
            msg = msg[len("Error: ") :]
        print(f"ERROR: {msg}", file=sys.stderr)
        return exc.returncode if exc.returncode in (1, 2, 3, 4) else 1
    except Exception as exc:  # pragma: no cover
        print(f"ERROR: unexpected failure collecting Rex snapshot: {exc}", file=sys.stderr)
        return 1

    if args.format == "markdown":
        sys.stdout.write(render_markdown(snapshot))
    else:
        json.dump(snapshot, sys.stdout, indent=2)
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
