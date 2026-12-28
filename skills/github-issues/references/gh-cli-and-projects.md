# GitHub CLI (`gh`) & Projects v2 Patterns

Reference for reliable `gh` issue operations, Projects v2 attachment, sub-issues, and branch linking.

---

## 1. Auth Scopes & Prerequisites

GitHub Projects v2 commands (`gh project item-add`, `gh project list`) require the `project` token scope in addition to `repo`:

```bash
gh auth status
# If missing `project` scope:
gh auth refresh -s project
```

Never fabricate or bypass authentication errors; surface the exact `gh auth` diagnostic to the user.

---

## 2. Attaching Issues to Projects v2

Prefer `gh project item-add` over `gh issue create --project`:
- `gh issue create --project` looks up project titles and frequently fails on organization-owned Projects v2 or across repositories.
- `gh project item-add` takes the explicit owner and numeric project ID reliably:

```bash
BODY_FILE=$(mktemp /tmp/gh-issue-XXXXXX.md)
# ... write rendered body to "$BODY_FILE" ...
ISSUE_URL=$(gh issue create --title "..." --body-file "$BODY_FILE" --label "...")
gh project item-add <project-number> --owner <org-or-user> --url "$ISSUE_URL"
rm -f "$BODY_FILE"
```

---

## 3. Linking Development Branches (`gh issue develop`)

Repositories that track 1-to-1 branches on GitHub issues use `gh issue develop`:

```bash
# Inspect already linked branches
gh issue develop --list <issue-number>

# Create and link a branch on GitHub
gh issue develop <issue-number> --name feature/issue-<number>-short-slug
```

Run `gh issue develop` after creation—do **not** create local git worktrees inside this skill (defer worktree setup to `git-workflow`).

---

## 4. Hierarchy, Dependencies & Body Edits

### Parent / Sub-Issues
Modern `gh` supports native issue hierarchy via `gh issue edit`:

```bash
gh issue edit <child-id> --parent <parent-id>
gh issue edit <parent-id> --add-sub-issue <child-id>
```

### Dependencies (`Blocks:` / `Blocked By:`)
When a repository uses `Blocks:` / `Blocked By:` sections in the issue body (e.g., for `triage-issues`), reference issues as `#<number>` or full GitHub URLs inside the `Metadata` block.

### Updating Bodies Safely
Always read the existing body, edit locally, pass `--body-file`, and remove the temporary file:

```bash
BODY_FILE=$(mktemp /tmp/gh-issue-edit-XXXXXX.md)
gh issue view <id> --json body --jq '.body' > "$BODY_FILE"
# ... edit "$BODY_FILE" ...
gh issue edit <id> --body-file "$BODY_FILE"
rm -f "$BODY_FILE"
```

---

## 5. Hyperlink Integrity

- Links inside GitHub Issue bodies are rendered on `github.com`, **not** relative to a local git checkout.
- Prefer repository blob/tree URLs (`https://github.com/<owner>/<repo>/blob/<branch>/<path>`) over relative `./docs/...` links unless a repository's template explicitly instructs relative paths.
- Never link uncommitted local paths that do not exist on the remote branch yet (unless the issue is created alongside a PR branch and updated once pushed).
