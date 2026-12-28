# Issue Templates & Authoring Guide

Reference for mapping repository templates, GitHub `.yml` Issue Forms, and writing clear, actionable issues.

---

## 1. Template Precedence

1. **Repo `.github/ISSUE_TEMPLATE/`**:
   - **Markdown templates (`*.md`)**: Strip the YAML frontmatter (`name`, `about`, `title`, `labels`, `assignees`) before passing the Markdown body to `--body-file`. Apply `title` prefix and `labels` from the frontmatter unless overridden by repo policy.
   - **YAML Issue Forms (`*.yml` / `*.yaml`)**: Convert each `body:` form field (`input`, `textarea`, `dropdown`, `checkboxes`) into explicit `### <label>` Markdown headings in the exact order defined in the form so automated parsers and humans see consistent sections.
2. **Built-in Fallback Archetypes (`assets/templates/`)**:
   - `feature.md`: New capability, plan tracking, or multi-step implementation.
   - `bug.md`: Defect with reproduction steps, expected vs. actual behavior, and environment.
   - `chore.md`: Maintenance, dependency upgrade, refactor, or documentation task.

---

## 2. Writing High-Signal Issues

- **Title**: Specific, scannable, and imperative (e.g., `Add rate limiting to webhook ingress` or `ISSUE-042: Add rate limiting...` when `title_pattern` requires an ID prefix).
- **Context / Motivation**: 1–3 sentences explaining *why* the work exists and linking the governing plan, PRD, or failing check.
- **Concrete Scope & Tasks**: Use `- [ ]` checkboxes with verifiable deliverables rather than vague goals ("improve performance").
- **Acceptance Criteria**: Observable outcomes (test command, HTTP status/schema, UI behavior) so an engineer or reviewer knows when the issue is done.
- **Dependencies**: List `Blocks:` / `Blocked By:` explicitly when ordering matters.

---

## 3. Mapping Fields Without Guessing

- **Labels**: Only apply labels confirmed in `preflight.labels`. If a required label category (`priority:*`, `assignee:*`, `product:*`) has multiple candidates and no clear default, ask at the confirmation gate.
- **Milestones & Assignees**: Leave blank unless specified by the user, repository policy, or explicit workflow handoff.
