---
name: github-issues
description: >-
  Manages GitHub Issues end-to-end with repo policy discovery, template
  mapping, label validation, Projects v2 attachment, and branch or sub-issue
  linking. Use when creating a GitHub issue, filing a bug report, logging a
  ticket, turning an implementation plan into a tracking issue, checking for
  duplicate issues, updating an issue body or `**PR**:` metadata, repairing
  issue links, or linking sub-issues and `gh issue develop` branches. Not for
  prioritizing open backlogs into worktrees or dispatching subagents
  (`triage-issues`), local git branching, worktrees, commits, or PR creation
  (`git-workflow`), GitHub Actions CI debugging, or release creation.
compatibility: >-
  Requires the GitHub CLI (`gh`, authenticated with `repo` and `project` scopes
  for Projects v2) and `uv` or `python3 >=3.11` for `scripts/gh_issue.py`.
metadata:
  author: Luis Middleton
  version: "1.0.0"
---

# GitHub Issues (`github-issues`)

Standardize GitHub Issue creation and metadata hygiene across repositories by separating **universal `gh` execution** from **repository-local policies**.

---

## 1. Core Workflow & Confirmation Gate

Resolve `<skill-dir>` to the directory containing this `SKILL.md` so scripts and templates run reliably from any repository working directory.

### Step 1: Preflight Discovery (Read-Only)
Before drafting or mutating any issue, gather live repository context in one call:

```bash
uv run <skill-dir>/scripts/gh_issue.py preflight --repo-root . --search "<keywords>" --json
```

*(Falls back to `python3 <skill-dir>/scripts/gh_issue.py ...` if `uv` is unavailable.)*

Inspect the returned JSON:
- `policy`: Merged configuration from `.github/issue-policy.json` (or `.agents/issue-policy.json`) and repository docs (`AGENTS.md`, `CONTRIBUTING.md`, `GOVERNANCE.md`, `docs/GOVERNANCE.md`).
- `templates`: Available `.github/ISSUE_TEMPLATE/*.md` and `*.yml` definitions.
- `labels`, `milestones`, `projects`: Valid live repository metadata. Never invent labels or milestones that do not exist.
- `potential_duplicates`: Matching open/recent issues from `--search`.
- `warnings`: Surface any auth/scope errors (e.g., missing `project` scope) or fallback parser notices immediately.

### Step 2: Draft & Validate (`--dry-run`)
1. Select the matching template from `templates` (or `policy.default_template`). If the repository defines no templates, use a built-in archetype from `<skill-dir>/assets/templates/`.
2. Draft the issue body to a unique temporary markdown file (`BODY_FILE=$(mktemp /tmp/gh-issue-XXXXXX.md)`) and pass `--body-file`. Never embed multi-line checklists, code fences, or backticks inline in `--body "..."`.
3. Validate inputs and preview exact `gh` commands before execution:

```bash
uv run <skill-dir>/scripts/gh_issue.py create \
  --repo-root . \
  --title "<title>" \
  --body-file "$BODY_FILE" \
  --label "<label>" \
  --dry-run --json
```

### Step 3: Confirmation Gate (`AskQuestion`)
**Pause and confirm** using the harness's structured question tool (`ask_question`, `AskQuestion`, or `AskUserQuestion`—or a concise numbered summary if no structured tool exists) before running mutating `create` or `update` commands when:
- Creating an issue from an interactive user request.
- `potential_duplicates` surfaced an existing related issue (offer updating/commenting on the existing issue vs. creating a new one).
- Target repository, labels, project board, or branch creation were inferred rather than explicitly specified.

Include in the gate:
- The **recommended** action first, prefixed with `(Recommended)`.
- Proposed title, labels, assignee/milestone, target Project board (`owner#number`), branch link (`gh issue develop`), and a concise summary of the issue body.

*Automated workflow exception:* Proceed directly without interactive prompting only when invoked inside an explicit plan/subagent workflow where title, body, repo policy, and labels are already fully specified.

### Step 4: Execute, Clean Up, & Verify
1. Run `create` or `update` without `--dry-run`.
2. Delete `$BODY_FILE` (`rm -f "$BODY_FILE"`) after completion.
3. Report the created/updated issue **number**, clickable **URL**, **Project board** attachment status, and **linked branch** (if created). If a post-create step fails, inspect the emitted partial result JSON (`number`/`url`) and retry with `update` rather than recreating a duplicate issue.

---

## 2. Repository Policy Resolution

The skill resolves repository rules in strict precedence order (highest to lowest):

1. **Explicit CLI flags** (`--project-owner`, `--project-number`, `--branch`, `--no-project`, `--no-branch`, `--no-strict-policy`).
2. **Machine-readable policy file**: `.github/issue-policy.json` or `.agents/issue-policy.json` (enforced when strict mode is enabled).
3. **Repository documentation hints**: Project URLs (`github.com/(orgs|users)/<owner>/projects/<N>`), label prefix hints (`assignee:`, `priority:`), and template references in `AGENTS.md`, `CONTRIBUTING.md`, `GOVERNANCE.md`, or `docs/GOVERNANCE.md` (treated as advisory hints unless codified in `issue-policy.json`).
4. **Repository templates**: Frontmatter defaults in `.github/ISSUE_TEMPLATE/*.md` or `*.yml`.
5. **Built-in defaults**: Fallback templates in `<skill-dir>/assets/templates/` with no forced project board.

### Optional `.github/issue-policy.json` Schema
Repositories with strict project boards or label taxonomies can declare a `version: 1` policy file:

```json
{
  "version": 1,
  "project": { "owner": "Banksia-Corp", "number": 1 },
  "default_template": ".github/ISSUE_TEMPLATE/feature.md",
  "title_pattern": "^ISSUE-\\d+:\\s+.+$",
  "required_labels": [],
  "required_label_prefixes": ["assignee:", "author:", "priority:"],
  "link_branch": true,
  "branch_prefix": "feature/"
}
```

---

## 3. Common Operations (`create` & `update`)

Load `references/` **only** when their trigger applies:

| Need | Load On Demand |
| :--- | :--- |
| Updating existing issue bodies safely, Projects v2 quirks, `gh issue develop`, sub-issues (`--parent` / `--add-sub-issue`), link integrity, or `gh` auth scope troubleshooting | Read [references/gh-cli-and-projects.md](./references/gh-cli-and-projects.md) |
| Mapping `.github/ISSUE_TEMPLATE/*.yml` forms to Markdown, writing verifiable tasks/acceptance criteria, or choosing built-in archetypes | Read [references/templates-and-writing.md](./references/templates-and-writing.md) |
| No repo `.github/ISSUE_TEMPLATE/` exists | Copy/adapt [assets/templates/feature.md](./assets/templates/feature.md), [bug.md](./assets/templates/bug.md), or [chore.md](./assets/templates/chore.md) |

### Updating Existing Issues (`update`)
Use `update` to keep existing issues accurate instead of filing duplicates:
- **Post-PR metadata sync or link repair**: Always fetch the existing body first (`gh issue view <id> --json body --jq '.body' > "$BODY_FILE"`), modify only the target section (e.g., `**PR**:`), and pass `--body-file "$BODY_FILE"`.
- **Board / hierarchy / branch attachment**: Pass `--project-owner` + `--project-number`, `--parent`, `--add-sub-issue`, or `--branch` without recreating the issue.

---

## 4. Critical Guardrails & Gotchas

- **Always use `--body-file`:** Shell-interpolated `--body "..."` strings corrupt backticks, `$variables`, and multi-line task lists.
- **Attach Projects v2 with `gh project item-add`:** `gh issue create --project` frequently fails on organization Projects v2; `gh_issue.py` uses `gh project item-add <number> --owner <owner> --url <url>` after creation. If `project` token scope is missing, surface `gh auth refresh -s project` rather than silently skipping board attachment.
- **Validate labels before running `gh issue create`:** `gh issue create` fails the entire command if any `--label` does not exist in the repository. Always inspect `preflight` labels first.
- **Watch link resolution in GitHub Issue bodies:** Relative paths like `./docs/plan.md` do not resolve inside GitHub's issue web UI unless a repo's template explicitly expects relative links; prefer full repository blob/tree URLs (`https://github.com/<owner>/<repo>/blob/<branch>/...`) or verify against repo policy.
- **Respect repository role restrictions:** If `AGENTS.md`, `GOVERNANCE.md`, or `HANDOFF_PROTOCOLS.md` restricts who may author issues (e.g., Architect vs. Engineer), surface that constraint before creating an issue.
- **Respect skill boundaries:** Do not create local git worktrees, commits, or PRs inside this skill (`git-workflow`), and do not score/dispatch an entire backlog (`triage-issues`).
