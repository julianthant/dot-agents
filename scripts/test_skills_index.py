import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import skills_index


def skill(root: Path, bucket: str, name: str, header: str | None = None) -> Path:
    folder = root / "skills" / bucket / name
    folder.mkdir(parents=True)
    text = header if header is not None else f"---\nname: {name}\ndescription: Does {name}. More.\n---\n"
    (folder / "SKILL.md").write_text(text)
    return folder


def repo() -> Path:
    root = Path(tempfile.mkdtemp())
    skill(root, "fleet", "worker")
    skill(root, "ui", "ui")
    (root / ".claude-plugin").mkdir()
    (root / "VERSION").write_text("1.2.3\n")
    manifest = {"name": "x", "version": "1.2.3", "skills": [f"./skills/{b}/" for b in skills_index.PLUGIN_BUCKETS]}
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest))
    (root / "README.md").write_text(skills_index.readme(root))
    return root


def check(root: Path) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = skills_index.main(["--root", str(root), "--check"])
    return code, out.getvalue()


class SkillsIndexTest(unittest.TestCase):
    def test_clean_repo_passes_and_lists_each_skill_once(self) -> None:
        root = repo()
        self.assertEqual(check(root), (0, ""))
        text = (root / "README.md").read_text()
        self.assertEqual(text.count("[worker](skills/fleet/worker/SKILL.md) — Does worker."), 1)
        self.assertEqual(text.count("[ui](skills/ui/ui/SKILL.md)"), 1)

    def test_stale_readme_fails(self) -> None:
        root = repo()
        skill(root, "writing", "write")
        code, out = check(root)
        self.assertEqual(code, 1)
        self.assertIn("README.md is stale", out)

    def test_flat_or_missing_skill_reference_fails(self) -> None:
        root = repo()
        (root / "skills" / "ui" / "ui" / "notes.md").write_text(
            "See ~/.agents/skills/fleet/worker/SKILL.md and ~/.agents/skills/<bucket>/<name>/.\n"
        )
        self.assertEqual(check(root), (0, ""))
        (root / "skills" / "fleet" / "worker" / "SKILL.md").write_text(
            "---\nname: worker\ndescription: Does worker. More.\n---\nRead ~/.agents/skills/worker/SKILL.md.\n"
        )
        code, out = check(root)
        self.assertEqual(code, 1)
        self.assertIn("skills/fleet/worker/SKILL.md: ~/.agents/skills/worker/SKILL.md does not exist", out)

    def test_bad_header_fails(self) -> None:
        root = repo()
        skill(root, "fleet", "broken", "no frontmatter\n")
        code, out = check(root)
        self.assertEqual(code, 1)
        self.assertIn("skills/fleet/broken/SKILL.md: no frontmatter", out)

    def test_name_mismatch_size_cap_and_unknown_bucket_fail(self) -> None:
        root = repo()
        skill(root, "fleet", "alpha", "---\nname: beta\ndescription: x\n---\n")
        big = skill(root, "fleet", "big")
        with (big / "SKILL.md").open("a") as handle:
            handle.write("x" * skills_index.SIZE_CAP)
        skill(root, "misc", "stray")
        (root / "README.md").write_text(skills_index.readme(root))
        code, out = check(root)
        self.assertEqual(code, 1)
        self.assertIn("skills/fleet/alpha/SKILL.md: name 'beta' does not match folder", out)
        self.assertIn("skills/fleet/big/SKILL.md: over", out)
        self.assertIn("skills/misc/stray: not in a known bucket", out)

    def test_flat_skill_and_manifest_drift_fail(self) -> None:
        root = repo()
        flat = root / "skills" / "flat"
        flat.mkdir()
        (flat / "SKILL.md").write_text("---\nname: flat\ndescription: x\n---\n")
        (root / "VERSION").write_text("9.9.9\n")
        code, out = check(root)
        self.assertEqual(code, 1)
        self.assertIn("skills/flat: not in a known bucket", out)
        self.assertIn("plugin.json version", out)


if __name__ == "__main__":
    unittest.main()
