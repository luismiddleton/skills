#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0"]
# ///
"""
gh_issue.py
Deterministic GitHub Issue preflight, validation, creation, and update CLI.

Exit codes:
  0  Success
  1  Runtime or `gh` CLI execution failure
  2  Invalid CLI arguments or missing input file
  3  Validation or repository policy failure
  4  `gh` CLI missing on PATH or missing auth/scope
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Literal

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - fallback when run outside uv
    yaml = None  # type: ignore


POLICY_PATHS = (
    Path(".github/issue-policy.json"),
    Path(".agents/issue-policy.json"),
)
DOC_POLICY_PATHS = (
    Path("AGENTS.md"),
    Path("CONTRIBUTING.md"),
    Path("GOVERNANCE.md"),
    Path("docs/GOVERNANCE.md"),
    Path(".agents/docs/HANDOFF_PROTOCOLS.md"),
)
PROJECT_URL_RE = re.compile(r"github\.com/(?:orgs|users)/([A-Za-z0-9_.-]+)/projects/(\d+)")
BACKTICK_LABEL_PREFIX_RE = re.compile(r"`([a-z0-9_-]+:)<[^>]+>`")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n?---(?:\r?\n|\Z)", re.DOTALL)
ISSUE_URL_RE = re.compile(r"https?://[^/\s]+/[^\s]+/issues/(\d+)")


class GhCliError(RuntimeError):
    """Raised when a `gh` CLI invocation fails."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class ProjectRef:
    """GitHub organization/user Project v2 target."""

    owner: str
    number: int
    title: str | None = None


@dataclass(frozen=True)
class IssuePolicy:
    """Resolved repository issue policy."""

    source: Literal["config", "docs", "merged", "none"]
    project: ProjectRef | None = None
    default_template: str | None = None
    title_pattern: str | None = None
    required_labels: tuple[str, ...] = ()
    required_label_prefixes: tuple[str, ...] = ()
    advisory_label_prefixes: tuple[str, ...] = ()
    link_branch: bool = False
    advisory_link_branch: bool = False
    branch_prefix: str = "feature/"


@dataclass(frozen=True)
class TemplateInfo:
    """Discovered repository issue template metadata."""

    path: str
    name: str
    format: Literal["md", "yml"]
    title_prefix: str | None = None
    default_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class PreflightResult:
    """Read-only repository context gathered prior to drafting an issue."""

    repo: str
    default_branch: str
    has_issues_enabled: bool
    policy: IssuePolicy
    templates: list[TemplateInfo]
    labels: list[dict[str, str]]
    milestones: list[dict[str, Any]]
    projects: list[dict[str, Any]]
    potential_duplicates: list[dict[str, Any]]
    warnings: list[str]


@dataclass(frozen=True)
class IssueActionResult:
    """Structured result for create/update issue operations."""

    ok: bool
    dry_run: bool
    number: int | None
    url: str | None
    project_added: bool
    branch_linked: str | None
    warnings: list[str]
    commands: list[list[str]]


def _parse_yaml_mapping(raw_yaml: str) -> tuple[dict[str, Any], bool]:
    """Parse top-level YAML mapping; returns (mapping, used_fallback_parser)."""
    if yaml is not None:
        loaded = yaml.safe_load(raw_yaml)
        return (loaded if isinstance(loaded, dict) else {}), False

    result: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in raw_yaml.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent > 0:
            if current_list_key and stripped.startswith("- "):
                item = stripped[2:].strip().strip("'\"")
                result.setdefault(current_list_key, [])
                if isinstance(result[current_list_key], list):
                    result[current_list_key].append(item)
            continue
        current_list_key = None
        if ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        key = key.strip()
        val_clean = val.strip()
        if not val_clean:
            current_list_key = key
            result[key] = []
        else:
            result[key] = val_clean.strip("'\"")
    return result, True


def _normalize_labels(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",")]
        return tuple(item for item in items if item)
    if isinstance(raw, list):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    return ()


def _load_json_policy(repo_root: Path) -> IssuePolicy | None:
    for rel_path in POLICY_PATHS:
        candidate = repo_root / rel_path
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in policy file {rel_path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"Policy file {rel_path} must be a JSON object")
        version = data.get("version")
        if version != 1:
            raise ValueError(f"Unsupported policy version in {rel_path}: {version!r} (expected 1)")

        proj_raw = data.get("project")
        project: ProjectRef | None = None
        if isinstance(proj_raw, dict) and proj_raw.get("owner") and proj_raw.get("number") is not None:
            project = ProjectRef(
                owner=str(proj_raw["owner"]),
                number=int(proj_raw["number"]),
                title=str(proj_raw["title"]) if proj_raw.get("title") else None,
            )

        return IssuePolicy(
            source="config",
            project=project,
            default_template=str(data["default_template"]) if data.get("default_template") else None,
            title_pattern=str(data["title_pattern"]) if data.get("title_pattern") else None,
            required_labels=tuple(str(x) for x in data.get("required_labels", []) if str(x).strip()),
            required_label_prefixes=tuple(
                str(x) for x in data.get("required_label_prefixes", []) if str(x).strip()
            ),
            link_branch=bool(data.get("link_branch", False)),
            branch_prefix=str(data.get("branch_prefix") or "feature/"),
        )
    return None


def _discover_doc_policy(repo_root: Path) -> IssuePolicy | None:
    project: ProjectRef | None = None
    default_template: str | None = None
    prefixes: list[str] = []
    advisory_link_branch = False

    for rel_path in DOC_POLICY_PATHS:
        path = repo_root / rel_path
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if project is None:
            match = PROJECT_URL_RE.search(text)
            if match:
                project = ProjectRef(owner=match.group(1), number=int(match.group(2)))
        if default_template is None and ".github/ISSUE_TEMPLATE/feature.md" in text:
            if (repo_root / ".github/ISSUE_TEMPLATE/feature.md").is_file():
                default_template = ".github/ISSUE_TEMPLATE/feature.md"
        if "gh issue develop" in text:
            advisory_link_branch = True
        for prefix_match in BACKTICK_LABEL_PREFIX_RE.findall(text):
            if prefix_match not in prefixes:
                prefixes.append(prefix_match)

    if project is None and default_template is None and not prefixes and not advisory_link_branch:
        return None

    return IssuePolicy(
        source="docs",
        project=project,
        default_template=default_template,
        advisory_label_prefixes=tuple(prefixes),
        advisory_link_branch=advisory_link_branch,
    )


def load_repo_policy(repo_root: Path) -> IssuePolicy:
    """Load and merge machine-readable issue policy with doc-discovered hints."""
    cfg = _load_json_policy(repo_root)
    docs = _discover_doc_policy(repo_root)

    if cfg is not None and docs is None:
        return cfg
    if cfg is None and docs is not None:
        return docs
    if cfg is None and docs is None:
        return IssuePolicy(source="none")

    assert cfg is not None and docs is not None
    advisory_prefixes = tuple(
        p for p in docs.advisory_label_prefixes if p not in cfg.required_label_prefixes
    )
    return IssuePolicy(
        source="merged",
        project=cfg.project or docs.project,
        default_template=cfg.default_template or docs.default_template,
        title_pattern=cfg.title_pattern,
        required_labels=cfg.required_labels,
        required_label_prefixes=cfg.required_label_prefixes,
        advisory_label_prefixes=advisory_prefixes,
        link_branch=cfg.link_branch,
        advisory_link_branch=docs.advisory_link_branch and not cfg.link_branch,
        branch_prefix=cfg.branch_prefix,
    )


def discover_templates(repo_root: Path) -> list[TemplateInfo]:
    """Discover `.github/ISSUE_TEMPLATE/*.md` and `*.yml` templates in a repo."""
    template_dir = repo_root / ".github" / "ISSUE_TEMPLATE"
    if not template_dir.is_dir():
        return []

    templates: list[TemplateInfo] = []
    for path in sorted(template_dir.iterdir()):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        rel = path.relative_to(repo_root).as_posix()
        if suffix == ".md":
            content = path.read_text(encoding="utf-8", errors="replace")
            fm_match = FRONTMATTER_RE.match(content)
            meta, _ = _parse_yaml_mapping(fm_match.group(1)) if fm_match else ({}, False)
            templates.append(
                TemplateInfo(
                    path=rel,
                    name=str(meta.get("name") or path.stem),
                    format="md",
                    title_prefix=str(meta["title"]) if meta.get("title") else None,
                    default_labels=_normalize_labels(meta.get("labels")),
                )
            )
        elif suffix in (".yml", ".yaml") and path.name != "config.yml":
            content = path.read_text(encoding="utf-8", errors="replace")
            meta, _ = _parse_yaml_mapping(content)
            templates.append(
                TemplateInfo(
                    path=rel,
                    name=str(meta.get("name") or path.stem),
                    format="yml",
                    title_prefix=str(meta["title"]) if meta.get("title") else None,
                    default_labels=_normalize_labels(meta.get("labels")),
                )
            )
    return templates


def _run_gh(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    if shutil.which("gh") is None:
        raise GhCliError("`gh` CLI not found on PATH", exit_code=4)

    proc = subprocess.run(
        ["gh", *args],
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or f"gh exited with {proc.returncode}"
        lowered = detail.lower()
        auth_markers = ("not logged into", "authenticat", "auth refresh", "missing required scope")
        exit_code = 4 if any(marker in lowered for marker in auth_markers) else 1
        raise GhCliError(detail, exit_code=exit_code)
    return proc


def run_gh_json(args: list[str], cwd: Path | None = None) -> Any:
    """Execute a read-only `gh` command and parse JSON stdout."""
    proc = _run_gh(args, cwd=cwd)
    raw = proc.stdout.strip()
    if not raw:
        return {}
    return json.loads(raw)


def _fetch_labels(repo_name_with_owner: str | None, cwd: Path) -> list[dict[str, str]]:
    if repo_name_with_owner:
        try:
            raw = run_gh_json(
                ["api", f"repos/{repo_name_with_owner}/labels?per_page=100", "--paginate"],
                cwd=cwd,
            )
            if isinstance(raw, list):
                return [
                    {"name": str(item.get("name", "")), "description": str(item.get("description") or "")}
                    for item in raw
                    if isinstance(item, dict) and item.get("name")
                ]
        except GhCliError:
            pass

    labels_raw = run_gh_json(
        ["label", "list", "--limit", "500", "--json", "name,description"],
        cwd=cwd,
    )
    return [
        {"name": str(item.get("name", "")), "description": str(item.get("description") or "")}
        for item in (labels_raw if isinstance(labels_raw, list) else [])
        if isinstance(item, dict) and item.get("name")
    ]


def _fetch_milestones(repo_name_with_owner: str, cwd: Path) -> tuple[list[dict[str, Any]], str | None]:
    try:
        data = run_gh_json(
            ["api", f"repos/{repo_name_with_owner}/milestones?state=open&per_page=100", "--paginate"],
            cwd=cwd,
        )
    except GhCliError as exc:
        return [], f"Milestone lookup failed: {exc}"
    if not isinstance(data, list):
        return [], None
    return [
        {"number": m.get("number"), "title": m.get("title"), "open_issues": m.get("open_issues")}
        for m in data
        if isinstance(m, dict)
    ], None


def _fetch_projects(owner: str, cwd: Path) -> tuple[list[dict[str, Any]], str | None]:
    try:
        data = run_gh_json(
            ["project", "list", "--owner", owner, "--limit", "50", "--format", "json"],
            cwd=cwd,
        )
    except GhCliError as exc:
        msg = str(exc)
        if "scope" in msg.lower() or exc.exit_code == 4:
            return [], f"Project lookup failed (run `gh auth refresh -s project`): {msg}"
        return [], f"Project lookup failed: {msg}"
    items = data.get("projects") if isinstance(data, dict) else []
    if not isinstance(items, list):
        return [], None
    return [
        {"number": p.get("number"), "title": p.get("title"), "url": p.get("url")}
        for p in items
        if isinstance(p, dict)
    ], None


def preflight(repo_root: Path, search_query: str | None = None) -> PreflightResult:
    """Gather repo metadata, templates, labels, milestones, projects, and duplicates."""
    warnings: list[str] = []
    if yaml is None:
        warnings.append("PyYAML not installed; using fallback template parser (run via `uv run` for full YAML support).")

    policy = load_repo_policy(repo_root)
    templates = discover_templates(repo_root)

    repo_meta = run_gh_json(
        ["repo", "view", "--json", "nameWithOwner,defaultBranchRef,hasIssuesEnabled"],
        cwd=repo_root,
    )
    repo_name = str(repo_meta.get("nameWithOwner") or "")
    owner = repo_name.split("/", 1)[0] if "/" in repo_name else ""
    default_branch = str((repo_meta.get("defaultBranchRef") or {}).get("name") or "main")
    has_issues_enabled = bool(repo_meta.get("hasIssuesEnabled", True))

    labels = _fetch_labels(repo_name or None, repo_root)
    milestones, ms_warn = _fetch_milestones(repo_name, repo_root) if repo_name else ([], None)
    if ms_warn:
        warnings.append(ms_warn)

    proj_owner = policy.project.owner if policy.project else owner
    projects, proj_warn = _fetch_projects(proj_owner, repo_root) if proj_owner else ([], None)
    if proj_warn:
        warnings.append(proj_warn)

    duplicates: list[dict[str, Any]] = []
    if search_query and search_query.strip():
        dup_raw = run_gh_json(
            [
                "issue",
                "list",
                "--state",
                "all",
                "--limit",
                "10",
                "--search",
                search_query.strip(),
                "--json",
                "number,title,state,url",
            ],
            cwd=repo_root,
        )
        if isinstance(dup_raw, list):
            duplicates = [d for d in dup_raw if isinstance(d, dict)]

    return PreflightResult(
        repo=repo_name,
        default_branch=default_branch,
        has_issues_enabled=has_issues_enabled,
        policy=policy,
        templates=templates,
        labels=labels,
        milestones=milestones,
        projects=projects,
        potential_duplicates=duplicates,
        warnings=warnings,
    )


def validate_issue_inputs(
    title: str,
    body: str,
    labels: list[str],
    available_labels: set[str] | None,
    policy: IssuePolicy,
    *,
    strict_policy: bool = True,
) -> list[str]:
    """Validate issue title, body, labels, and policy constraints. Returns error messages."""
    errors: list[str] = []

    if not title.strip():
        errors.append("Issue title must be non-empty.")
    elif strict_policy and policy.title_pattern:
        try:
            pattern = re.compile(policy.title_pattern)
        except re.error as exc:
            errors.append(f"Invalid policy title_pattern {policy.title_pattern!r}: {exc}")
        else:
            if not pattern.match(title.strip()):
                errors.append(
                    f"Title {title!r} does not match policy title_pattern {policy.title_pattern!r}."
                )

    if not body.strip():
        errors.append("Issue body must be non-empty.")

    if available_labels is not None:
        unknown = [label for label in labels if label not in available_labels]
        if unknown:
            errors.append(f"Unknown repository label(s): {', '.join(unknown)}")

    if strict_policy:
        missing_exact = [req for req in policy.required_labels if req not in labels]
        if missing_exact:
            errors.append(f"Missing policy-required label(s): {', '.join(missing_exact)}")

        for prefix in policy.required_label_prefixes:
            if not any(label.startswith(prefix) for label in labels):
                errors.append(f"Missing label matching required prefix '{prefix}<value>'")

    return errors


def _extract_issue_number_and_url(stdout: str) -> tuple[int | None, str | None]:
    url_match = ISSUE_URL_RE.search(stdout)
    if not url_match:
        return None, stdout.strip() or None
    return int(url_match.group(1)), url_match.group(0)


def _slugify(text: str, max_len: int = 40) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (cleaned[:max_len].strip("-")) or "task"


def _normalize_issue_ref(ref: str) -> str:
    stripped = ref.strip()
    if stripped.startswith("#") and stripped[1:].isdigit():
        return stripped[1:]
    return stripped


def _resolve_project_target(
    policy: IssuePolicy,
    project_owner: str | None,
    project_number: int | None,
    no_project: bool,
) -> ProjectRef | None:
    if no_project:
        return None
    if project_owner and project_number is None:
        raise ValueError("--project-number is required when --project-owner is specified.")
    if project_number is not None:
        owner = project_owner or (policy.project.owner if policy.project else "")
        if not owner:
            raise ValueError("--project-owner is required when --project-number is given without a policy owner.")
        return ProjectRef(owner=owner, number=project_number)
    return policy.project


def _fetch_label_names(repo_root: Path) -> set[str]:
    repo_name: str | None = None
    try:
        meta = run_gh_json(["repo", "view", "--json", "nameWithOwner"], cwd=repo_root)
        repo_name = str(meta.get("nameWithOwner") or "") or None
    except GhCliError:
        pass
    return {item["name"] for item in _fetch_labels(repo_name, repo_root)}


def _body_warnings(body_text: str) -> list[str]:
    warnings: list[str] = []
    if re.search(r"\]\(\./docs/", body_text):
        warnings.append(
            "Body contains relative './docs/' link(s); verify whether full GitHub blob URLs are expected."
        )
    return warnings


def create_issue(
    repo_root: Path,
    *,
    title: str,
    body_file: Path,
    labels: list[str],
    assignees: list[str],
    milestone: str | None,
    project: ProjectRef | None,
    branch_name: str | None,
    no_branch: bool = False,
    strict_policy: bool = True,
    dry_run: bool = False,
) -> IssueActionResult:
    """Validate and create a GitHub issue, optionally adding to Project v2 and linking a branch."""
    if not body_file.is_file():
        raise FileNotFoundError(f"Body file not found: {body_file}")

    body_text = body_file.read_text(encoding="utf-8")
    policy = load_repo_policy(repo_root)
    warnings = _body_warnings(body_text)

    available_labels: set[str] | None = None
    if labels or strict_policy:
        try:
            available_labels = _fetch_label_names(repo_root)
        except GhCliError as exc:
            if not dry_run:
                raise
            warnings.append(f"Skipped live label validation in dry-run: {exc}")

    errors = validate_issue_inputs(
        title,
        body_text,
        labels,
        available_labels,
        policy,
        strict_policy=strict_policy,
    )
    if errors:
        raise ValueError(" | ".join(errors))

    if policy.advisory_label_prefixes:
        missing_adv = [
            p for p in policy.advisory_label_prefixes if not any(lbl.startswith(p) for lbl in labels)
        ]
        if missing_adv:
            warnings.append(f"Doc hints mention label prefixes {', '.join(missing_adv)}; confirm if required.")

    create_cmd = ["gh", "issue", "create", "--title", title, "--body-file", str(body_file)]
    for label in labels:
        create_cmd.extend(["--label", label])
    for assignee in assignees:
        create_cmd.extend(["--assignee", assignee])
    if milestone:
        create_cmd.extend(["--milestone", milestone])

    commands: list[list[str]] = [create_cmd]
    effective_branch = None if no_branch else branch_name
    if effective_branch is None and not no_branch and policy.link_branch:
        effective_branch = f"{policy.branch_prefix.rstrip('/')}/issue-<number>-{_slugify(title)}"
    elif effective_branch is None and not no_branch and policy.advisory_link_branch:
        warnings.append("Repository docs mention `gh issue develop`; pass `--branch` if branch linking is desired.")

    if project is not None:
        commands.append(
            ["gh", "project", "item-add", str(project.number), "--owner", project.owner, "--url", "<issue-url>"]
        )
    if effective_branch:
        commands.append(["gh", "issue", "develop", "<issue-number>", "--name", effective_branch])

    if dry_run:
        return IssueActionResult(
            ok=True,
            dry_run=True,
            number=None,
            url=None,
            project_added=project is not None,
            branch_linked=effective_branch,
            warnings=warnings,
            commands=commands,
        )

    proc = _run_gh(create_cmd[1:], cwd=repo_root)
    issue_num, issue_url = _extract_issue_number_and_url(proc.stdout)
    executed_commands: list[list[str]] = [create_cmd]

    project_added = False
    linked_branch: str | None = None
    try:
        if project is not None:
            if not issue_url:
                raise GhCliError("Issue created, but could not parse issue URL for `gh project item-add`.")
            add_cmd = ["gh", "project", "item-add", str(project.number), "--owner", project.owner, "--url", issue_url]
            _run_gh(add_cmd[1:], cwd=repo_root)
            executed_commands.append(add_cmd)
            project_added = True

        if effective_branch:
            if issue_num is None:
                raise GhCliError("Issue created, but could not parse issue number for `gh issue develop`.")
            resolved_branch = effective_branch.replace("<number>", str(issue_num))
            dev_cmd = ["gh", "issue", "develop", str(issue_num), "--name", resolved_branch]
            _run_gh(dev_cmd[1:], cwd=repo_root)
            executed_commands.append(dev_cmd)
            linked_branch = resolved_branch
    except GhCliError as exc:
        partial = IssueActionResult(
            ok=False,
            dry_run=False,
            number=issue_num,
            url=issue_url,
            project_added=project_added,
            branch_linked=linked_branch,
            warnings=[*warnings, f"Post-create step failed (do not re-run create): {exc}"],
            commands=executed_commands,
        )
        print(_json_dump(asdict(partial)))
        raise

    return IssueActionResult(
        ok=True,
        dry_run=False,
        number=issue_num,
        url=issue_url,
        project_added=project_added,
        branch_linked=linked_branch,
        warnings=warnings,
        commands=executed_commands,
    )


def update_issue(
    repo_root: Path,
    *,
    issue_ref: str,
    title: str | None = None,
    body_file: Path | None = None,
    add_labels: list[str] | None = None,
    remove_labels: list[str] | None = None,
    add_assignees: list[str] | None = None,
    milestone: str | None = None,
    parent: str | None = None,
    sub_issues: list[str] | None = None,
    project: ProjectRef | None = None,
    branch_name: str | None = None,
    dry_run: bool = False,
) -> IssueActionResult:
    """Update an existing GitHub issue's body, labels, hierarchy, project item, or branch."""
    norm_ref = _normalize_issue_ref(issue_ref)
    warnings: list[str] = []

    if body_file is not None:
        if not body_file.is_file():
            raise FileNotFoundError(f"Body file not found: {body_file}")
        body_text = body_file.read_text(encoding="utf-8")
        if not body_text.strip():
            raise ValueError("Updated body file must be non-empty.")
        warnings.extend(_body_warnings(body_text))

    if add_labels:
        try:
            available = _fetch_label_names(repo_root)
        except GhCliError as exc:
            if not dry_run:
                raise
            warnings.append(f"Skipped live label validation in dry-run: {exc}")
        else:
            unknown = [lbl for lbl in add_labels if lbl not in available]
            if unknown:
                raise ValueError(f"Unknown repository label(s): {', '.join(unknown)}")

    commands: list[list[str]] = []
    edit_cmd = ["gh", "issue", "edit", norm_ref]
    has_edit_flags = False

    if title:
        edit_cmd.extend(["--title", title])
        has_edit_flags = True
    if body_file is not None:
        edit_cmd.extend(["--body-file", str(body_file)])
        has_edit_flags = True
    for label in add_labels or []:
        edit_cmd.extend(["--add-label", label])
        has_edit_flags = True
    for label in remove_labels or []:
        edit_cmd.extend(["--remove-label", label])
        has_edit_flags = True
    for assignee in add_assignees or []:
        edit_cmd.extend(["--add-assignee", assignee])
        has_edit_flags = True
    if milestone:
        edit_cmd.extend(["--milestone", milestone])
        has_edit_flags = True
    if parent:
        edit_cmd.extend(["--parent", _normalize_issue_ref(parent)])
        has_edit_flags = True
    for sub in sub_issues or []:
        edit_cmd.extend(["--add-sub-issue", _normalize_issue_ref(sub)])
        has_edit_flags = True

    if has_edit_flags:
        commands.append(edit_cmd)

    issue_url: str | None = norm_ref if norm_ref.startswith(("https://", "http://")) else None
    if project is not None:
        if not issue_url and not dry_run:
            meta = run_gh_json(["issue", "view", norm_ref, "--json", "url"], cwd=repo_root)
            issue_url = str(meta.get("url") or "")
        commands.append(
            ["gh", "project", "item-add", str(project.number), "--owner", project.owner, "--url", issue_url or f"<url:{norm_ref}>"]
        )

    if branch_name:
        commands.append(["gh", "issue", "develop", norm_ref, "--name", branch_name])

    if not commands:
        raise ValueError("No update flags specified.")

    num_match = ISSUE_URL_RE.search(norm_ref)
    parsed_num = int(norm_ref) if norm_ref.isdigit() else (int(num_match.group(1)) if num_match else None)

    if dry_run:
        return IssueActionResult(
            ok=True,
            dry_run=True,
            number=parsed_num,
            url=issue_url,
            project_added=project is not None,
            branch_linked=branch_name,
            warnings=warnings,
            commands=commands,
        )

    for cmd in commands:
        _run_gh(cmd[1:], cwd=repo_root)

    return IssueActionResult(
        ok=True,
        dry_run=False,
        number=parsed_num,
        url=issue_url,
        project_added=project is not None,
        branch_linked=branch_name,
        warnings=warnings,
        commands=commands,
    )


def _json_dump(payload: Any) -> str:
    return json.dumps(payload, indent=2, default=lambda obj: asdict(obj))


def _format_human(payload: PreflightResult | IssueActionResult) -> str:
    if isinstance(payload, PreflightResult):
        lines = [
            f"Repo: {payload.repo} (default_branch={payload.default_branch}, issues_enabled={payload.has_issues_enabled})",
            f"Policy source: {payload.policy.source}",
            f"Templates: {len(payload.templates)} | Labels: {len(payload.labels)} | Projects: {len(payload.projects)}",
        ]
        if payload.potential_duplicates:
            lines.append(f"Potential duplicates: {len(payload.potential_duplicates)}")
        for warn in payload.warnings:
            lines.append(f"Warning: {warn}")
        return "\n".join(lines)

    status = "DRY-RUN" if payload.dry_run else ("OK" if payload.ok else "PARTIAL")
    lines = [f"[{status}] number={payload.number} url={payload.url} project_added={payload.project_added} branch={payload.branch_linked}"]
    for warn in payload.warnings:
        lines.append(f"Warning: {warn}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="GitHub Issues preflight, create, and update CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight", help="Inspect repo policy, templates, labels, and duplicates.")
    p_pre.add_argument("--repo-root", type=Path, default=Path("."), help="Target repository root")
    p_pre.add_argument("--search", default=None, help="Optional keywords to search potential duplicate issues")
    p_pre.add_argument("--json", action="store_true", help="Emit JSON output")

    p_create = sub.add_parser("create", help="Validate and create a GitHub issue.")
    p_create.add_argument("--repo-root", type=Path, default=Path("."), help="Target repository root")
    p_create.add_argument("--title", required=True, help="Issue title")
    p_create.add_argument("--body-file", type=Path, required=True, help="Path to Markdown issue body")
    p_create.add_argument("--label", action="append", default=[], help="Label to apply (repeatable)")
    p_create.add_argument("--assignee", action="append", default=[], help="GitHub login (repeatable)")
    p_create.add_argument("--milestone", default=None, help="Milestone name")
    p_create.add_argument("--project-owner", default=None, help="Project v2 owner override")
    p_create.add_argument("--project-number", type=int, default=None, help="Project v2 number override")
    p_create.add_argument("--no-project", action="store_true", help="Skip adding issue to policy project board")
    p_create.add_argument("--branch", default=None, help="Link/create branch via `gh issue develop`")
    p_create.add_argument("--no-branch", action="store_true", help="Skip automatic branch linking from policy")
    p_create.add_argument("--no-strict-policy", action="store_true", help="Skip strict policy pattern/prefix enforcement")
    p_create.add_argument("--dry-run", action="store_true", help="Validate and print commands without mutating GitHub")
    p_create.add_argument("--json", action="store_true", help="Emit JSON output")

    p_upd = sub.add_parser("update", help="Update an existing GitHub issue.")
    p_upd.add_argument("--repo-root", type=Path, default=Path("."), help="Target repository root")
    p_upd.add_argument("--issue", required=True, help="Issue number or URL")
    p_upd.add_argument("--title", default=None, help="Updated title")
    p_upd.add_argument("--body-file", type=Path, default=None, help="Updated body markdown file")
    p_upd.add_argument("--add-label", action="append", default=[], help="Add label (repeatable)")
    p_upd.add_argument("--remove-label", action="append", default=[], help="Remove label (repeatable)")
    p_upd.add_argument("--add-assignee", action="append", default=[], help="Add assignee (repeatable)")
    p_upd.add_argument("--milestone", default=None, help="Set milestone")
    p_upd.add_argument("--parent", default=None, help="Set parent issue number")
    p_upd.add_argument("--add-sub-issue", action="append", default=[], help="Attach sub-issue number (repeatable)")
    p_upd.add_argument("--project-owner", default=None, help="Project v2 owner")
    p_upd.add_argument("--project-number", type=int, default=None, help="Project v2 number")
    p_upd.add_argument("--branch", default=None, help="Link branch via `gh issue develop`")
    p_upd.add_argument("--dry-run", action="store_true", help="Preview commands without mutating GitHub")
    p_upd.add_argument("--json", action="store_true", help="Emit JSON output")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()

    try:
        if args.command == "preflight":
            result = preflight(repo_root, search_query=args.search)
            print(_json_dump(asdict(result)) if args.json else _format_human(result))
            return 0

        if args.command == "create":
            policy = load_repo_policy(repo_root)
            project = _resolve_project_target(policy, args.project_owner, args.project_number, args.no_project)
            result = create_issue(
                repo_root,
                title=args.title,
                body_file=args.body_file,
                labels=args.label,
                assignees=args.assignee,
                milestone=args.milestone,
                project=project,
                branch_name=args.branch,
                no_branch=args.no_branch,
                strict_policy=not args.no_strict_policy,
                dry_run=args.dry_run,
            )
            print(_json_dump(asdict(result)) if args.json else _format_human(result))
            return 0

        if args.command == "update":
            project: ProjectRef | None = None
            if args.project_owner and args.project_number is None:
                raise ValueError("--project-number is required when --project-owner is specified.")
            if args.project_number is not None:
                policy = load_repo_policy(repo_root)
                owner = args.project_owner or (policy.project.owner if policy.project else "")
                if not owner:
                    raise ValueError("--project-owner is required with --project-number")
                project = ProjectRef(owner=owner, number=args.project_number)
            result = update_issue(
                repo_root,
                issue_ref=args.issue,
                title=args.title,
                body_file=args.body_file,
                add_labels=args.add_label,
                remove_labels=args.remove_label,
                add_assignees=args.add_assignee,
                milestone=args.milestone,
                parent=args.parent,
                sub_issues=args.add_sub_issue,
                project=project,
                branch_name=args.branch,
                dry_run=args.dry_run,
            )
            print(_json_dump(asdict(result)) if args.json else _format_human(result))
            return 0
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"VALIDATION ERROR: {exc}", file=sys.stderr)
        return 3
    except GhCliError as exc:
        print(f"GH ERROR: {exc}", file=sys.stderr)
        return exc.exit_code

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
