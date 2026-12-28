from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "github-issues" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import gh_issue  # noqa: E402


class TestGithubIssuesCli(unittest.TestCase):
    def test_load_repo_policy_config_and_docs_advisory_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github").mkdir()
            (root / ".github" / "issue-policy.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "project": {"owner": "Banksia-Corp", "number": 2},
                        "required_labels": ["triage"],
                        "required_label_prefixes": ["priority:"],
                    }
                ),
                encoding="utf-8",
            )
            (root / "AGENTS.md").write_text(
                "Use `assignee:<role>` labels and `gh issue develop`.",
                encoding="utf-8",
            )

            policy = gh_issue.load_repo_policy(root)
            self.assertEqual(policy.source, "merged")
            self.assertEqual(policy.project, gh_issue.ProjectRef(owner="Banksia-Corp", number=2))
            self.assertEqual(policy.required_labels, ("triage",))
            self.assertEqual(policy.required_label_prefixes, ("priority:",))
            self.assertEqual(policy.advisory_label_prefixes, ("assignee:",))
            self.assertFalse(policy.link_branch)
            self.assertTrue(policy.advisory_link_branch)

    def test_discover_doc_policy_supports_users_board_and_root_governance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "GOVERNANCE.md").write_text(
                "Board: https://github.com/users/luismiddleton/projects/4/views/1\n"
                "Do not skip `priority:<level>` labels.",
                encoding="utf-8",
            )
            policy = gh_issue.load_repo_policy(root)
            self.assertEqual(policy.source, "docs")
            self.assertEqual(policy.project, gh_issue.ProjectRef(owner="luismiddleton", number=4))
            self.assertEqual(policy.required_label_prefixes, ())
            self.assertEqual(policy.advisory_label_prefixes, ("priority:",))

    def test_discover_templates_md_yml_and_empty_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tpl_dir = root / ".github" / "ISSUE_TEMPLATE"
            tpl_dir.mkdir(parents=True)
            (tpl_dir / "feature.md").write_text(
                "---\nname: Feature Request\ntitle: 'ISSUE-XXX: [Title]'\nlabels: enhancement, platform\n---\n\nBody\n",
                encoding="utf-8",
            )
            (tpl_dir / "empty.md").write_text("---\n---\n", encoding="utf-8")
            (tpl_dir / "bug.yml").write_text(
                "name: Bug Report\ntitle: '[Bug]: '\nlabels:\n  - bug\n",
                encoding="utf-8",
            )
            (tpl_dir / "config.yml").write_text("blank_issues_enabled: false\n", encoding="utf-8")

            templates = gh_issue.discover_templates(root)
            self.assertEqual(len(templates), 3)
            self.assertEqual(templates[0].name, "Bug Report")
            self.assertEqual(templates[0].format, "yml")
            self.assertEqual(templates[1].name, "empty")
            self.assertEqual(templates[2].default_labels, ("enhancement", "platform"))

    def test_validate_issue_inputs_zero_labels_and_invalid_regex(self) -> None:
        policy = gh_issue.IssuePolicy(
            source="config",
            title_pattern="[unclosed",
            required_labels=("platform",),
            required_label_prefixes=("priority:",),
        )
        errors = gh_issue.validate_issue_inputs(
            title="Valid title",
            body="Some details",
            labels=["nonexistent"],
            available_labels=set(),
            policy=policy,
        )
        self.assertEqual(len(errors), 4)
        self.assertTrue(any("Invalid policy title_pattern" in e for e in errors))
        self.assertTrue(any("Unknown repository label" in e for e in errors))

    def test_create_issue_dry_run_and_no_branch_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github").mkdir()
            (root / ".github" / "issue-policy.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "project": {"owner": "Banksia-Corp", "number": 1},
                        "link_branch": True,
                        "branch_prefix": "feature/",
                    }
                ),
                encoding="utf-8",
            )
            body_file = root / "body.md"
            body_file.write_text("See [Plan](./docs/plans/test.md)\n", encoding="utf-8")

            with mock.patch.object(gh_issue, "_fetch_label_names", side_effect=gh_issue.GhCliError("no auth", 4)):
                result = gh_issue.create_issue(
                    root,
                    title="Add cache metrics",
                    body_file=body_file,
                    labels=["enhancement"],
                    assignees=[],
                    milestone=None,
                    project=gh_issue.ProjectRef(owner="Banksia-Corp", number=1),
                    branch_name=None,
                    no_branch=True,
                    strict_policy=False,
                    dry_run=True,
                )
            self.assertTrue(result.ok)
            self.assertTrue(result.dry_run)
            self.assertIsNone(result.branch_linked)
            self.assertEqual(len(result.commands), 2)
            self.assertEqual(len(result.warnings), 2)

    def test_update_issue_normalizes_hash_and_checks_empty_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty_file = root / "empty.md"
            empty_file.write_text("   \n", encoding="utf-8")
            with self.assertRaises(ValueError):
                gh_issue.update_issue(root, issue_ref="#142", body_file=empty_file, dry_run=True)

            edit_file = root / "edit.md"
            edit_file.write_text("See [Plan](./docs/plans/test.md)\n", encoding="utf-8")
            result = gh_issue.update_issue(
                root,
                issue_ref="#142",
                body_file=edit_file,
                parent="#100",
                sub_issues=["#143"],
                project=gh_issue.ProjectRef(owner="Banksia-Corp", number=2),
                branch_name="fix/issue-142",
                dry_run=True,
            )
            self.assertEqual(result.number, 142)
            self.assertEqual(len(result.warnings), 1)
            self.assertEqual(result.commands[0][3], "142")
            self.assertIn("100", result.commands[0])
            self.assertIn("143", result.commands[0])
            self.assertEqual(result.commands[2], ["gh", "issue", "develop", "142", "--name", "fix/issue-142"])

    def test_extract_issue_number_supports_ghes(self) -> None:
        num, url = gh_issue._extract_issue_number_and_url("https://github.enterprise.local/org/repo/issues/987\n")
        self.assertEqual(num, 987)
        self.assertEqual(url, "https://github.enterprise.local/org/repo/issues/987")

    def test_invalid_policy_version_exits_3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github").mkdir()
            (root / ".github" / "issue-policy.json").write_text('{"version": 2}', encoding="utf-8")
            body_file = root / "b.md"
            body_file.write_text("Hello\n", encoding="utf-8")
            code = gh_issue.main(
                ["create", "--repo-root", str(root), "--title", "Test", "--body-file", str(body_file), "--dry-run"]
            )
            self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
