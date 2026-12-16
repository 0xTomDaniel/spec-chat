import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = ROOT / "skill" / "review-spec" / "scripts" / "preflight.py"
BUNDLED_RUNTIME = ROOT / "skill" / "review-spec" / "assets" / "viz" / "runtime.js"

SKILL = ROOT / "skill" / "review-spec" / "SKILL.md"

RUNTIME_CAPABILITIES = "// spec-chat-capabilities: accept-waits address-browser answer-buttons box-picture changed-root-focus conversation custom-style-focus design-set diff-visibility-control done-threads error-overlay finish-review fit-settles git-focus keys-icons live-text live-text-hold manual-resume-status mobile-handoff mobile-pre-wrap mobile-review mockup-chips mockup-directions mockup-live-text mockup-questions mockup-review mockup-sent-as-written mockup-walkthrough next-screen next-tbd no-agent-notice one-surface prototype-commit prototype-frame-id prototype-mockup prototype-origin prototype-reload prototype-reload-done prototype-unreachable reopen-thread reply-changes reply-lane round-video screen-index semantic-islands sent-as-written served-storage shared-style-ownership shell-held spec-acceptance stage-tag tbd-later typed-kept video-moment wake-reason\n"
# The line a target vendored before the design set (#178) and the mockup set (#189) reached the runtime.
LINE_BEFORE_DESIGN_SET = "// spec-chat-capabilities: answer-buttons changed-root-focus custom-style-focus diff-visibility-control finish-review git-focus manual-resume-status mobile-pre-wrap mobile-review next-tbd reopen-thread semantic-islands shared-style-ownership spec-acceptance tbd-later\n"


class ReviewSurfacePreflightTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name)
        self.spec = self.repo / "docs" / "specs" / "example.spec.html"
        self.runtime = self.repo / "docs" / "specs" / ".viz" / "runtime.js"
        self.runtime.parent.mkdir(parents=True)
        self.spec.write_text(
            '<script defer src="./.viz/runtime.js"></script>'
            '<figure><script type="application/spec+json" data-render="chart">{}</script>'
            '<div data-render-target="chart"></div></figure>\n'
        )

    def tearDown(self):
        self.temp.cleanup()

    def run_preflight(self, spec=None, env=None):
        return subprocess.run(
            (sys.executable, str(PREFLIGHT), str(self.repo), str(spec or self.spec)),
            text=True,
            capture_output=True,
            env=env,
        )

    def test_migrates_a_runtime_lacking_any_one_required_capability(self):
        required = RUNTIME_CAPABILITIES.split(":", 1)[1].split()
        for capability in required:
            with self.subTest(capability=capability):
                lacking = " ".join(name for name in required if name != capability)
                self.runtime.write_text(f"// spec-chat-capabilities: {lacking}\n")

                result = self.run_preflight()

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.runtime.read_bytes(), BUNDLED_RUNTIME.read_bytes())
                self.assertIn("runtime=migrated", result.stdout)

    def test_migrates_a_runtime_vendored_before_the_design_set(self):
        base = self.init_git(LINE_BEFORE_DESIGN_SET + "// runtime before the design set\n")

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.runtime.read_bytes(), BUNDLED_RUNTIME.read_bytes())
        self.assertEqual(self.git("rev-parse", "HEAD~1"), base)
        self.assertIn(f"migration={self.git('rev-parse', 'HEAD')}", result.stdout)

    def test_migrates_a_runtime_that_lacks_required_capabilities(self):
        self.runtime.write_text("// legacy runtime\n")

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.runtime.read_bytes(), BUNDLED_RUNTIME.read_bytes())
        self.assertIn("runtime=migrated", result.stdout)

    def test_migration_delivers_the_vendored_bundles_license_and_notice_set_beside_it(self):
        self.runtime.write_text("// legacy runtime\n")

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        vendor, bundled = self.runtime.parent / "vendor", BUNDLED_RUNTIME.parent / "vendor"
        names = sorted(path.relative_to(vendor).as_posix() for path in vendor.rglob("*") if path.is_file())
        self.assertEqual(names, ["echarts-5.5.1.min.js", "echarts-5.5.1/LICENSE", "echarts-5.5.1/NOTICE",
                                 "echarts-5.5.1/ORIGIN.json", "echarts-5.5.1/licenses/LICENSE-d3",
                                 "echarts-5.5.1/licenses/LICENSE-zrender"])
        for name in names:
            self.assertEqual((vendor / name).read_bytes(), (bundled / name).read_bytes(), name)

    def git(self, *args):
        return subprocess.run(
            ("git", "-C", str(self.repo), *args),
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    def init_git(self, runtime_text):
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.test")
        self.runtime.write_text(runtime_text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        return self.git("rev-parse", "HEAD")

    def test_commits_the_migration_alone_and_names_it(self):
        base = self.init_git("// legacy runtime\n")
        self.spec.write_text(self.spec.read_text() + "<p>feature edit</p>\n")
        self.git("add", str(self.spec))

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, base)
        self.assertEqual(self.git("rev-parse", "HEAD~1"), base)
        self.assertIn(f"migration={head}", result.stdout)
        changed = self.git("diff", "--name-only", base, head).splitlines()
        self.assertTrue(changed)
        self.assertTrue(
            all(path.startswith("docs/specs/.viz/") for path in changed), changed
        )
        self.assertEqual(
            self.git("diff", "--cached", "--name-only"), "docs/specs/example.spec.html"
        )
        self.assertEqual(self.git("status", "--porcelain", "--", "docs/specs/.viz"), "")

    def test_compatible_runtime_makes_no_commit(self):
        base = self.init_git(RUNTIME_CAPABILITIES)

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)
        self.assertNotIn("migration=", result.stdout)

    def test_locked_index_fails_and_leaves_the_target_migratable(self):
        base = self.init_git("// legacy runtime\n")
        lock = self.repo / ".git" / "index.lock"
        lock.write_text("")

        result = self.run_preflight()

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("runtime=", result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)

        lock.unlink()
        rerun = self.run_preflight()

        self.assertEqual(rerun.returncode, 0, rerun.stdout + rerun.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, base)
        self.assertIn(f"migration={head}", rerun.stdout)

    def test_failed_commit_is_finished_by_a_rerun(self):
        base = self.init_git("// legacy runtime\n")
        self.git("config", "--unset", "user.email")
        self.git("config", "--unset", "user.name")
        self.git("config", "user.useConfigOnly", "true")
        no_identity = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL", "EMAIL"):
            no_identity.pop(name, None)

        result = self.run_preflight(env=no_identity)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("runtime=", result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)

        rerun = self.run_preflight(env=no_identity)

        self.assertEqual(rerun.returncode, 2, rerun.stdout + rerun.stderr)
        self.assertNotIn("runtime=compatible", rerun.stdout)

        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.test")
        fixed = self.run_preflight()

        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.git("rev-parse", "HEAD~1"), base)
        self.assertIn(f"migration={head}", fixed.stdout)
        self.assertEqual(self.git("status", "--porcelain", "--", "docs/specs/.viz"), "")

    def test_ignored_runtime_assets_fail_and_leave_the_target_migratable(self):
        base = self.init_git("// legacy runtime\n")
        (self.repo / ".gitignore").write_text("docs/specs/.viz/\n")

        result = self.run_preflight()

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("runtime=", result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)
        rerun = self.run_preflight()
        self.assertEqual(rerun.returncode, 2, rerun.stdout + rerun.stderr)
        self.assertNotIn("runtime=", rerun.stdout)

    def test_target_nested_in_a_parent_repository_commits_nothing(self):
        self.runtime.write_text("// legacy runtime\n")
        parent = self.repo.parent / (self.repo.name + "-parent")
        parent.mkdir()
        self.addCleanup(shutil.rmtree, parent)
        nested = parent / "target"
        shutil.move(str(self.repo), nested)
        self.repo.mkdir()
        self.repo, self.spec, self.runtime = (
            nested,
            nested / self.spec.relative_to(self.repo),
            nested / self.runtime.relative_to(self.repo),
        )
        subprocess.run(("git", "init", "-q", str(parent)), check=True)

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("migration=", result.stdout)
        head = subprocess.run(
            ("git", "-C", str(parent), "rev-parse", "--verify", "-q", "HEAD"),
            capture_output=True,
        )
        self.assertNotEqual(head.returncode, 0)

    def test_migration_commit_leaves_other_work_under_viz_alone(self):
        base = self.init_git("// legacy runtime\n")
        wip = self.runtime.parent / "notes.wip"
        wip.write_text("user work\n")

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        changed = self.git("diff", "--name-only", base, "HEAD").splitlines()
        self.assertNotIn("docs/specs/.viz/notes.wip", changed)
        self.assertEqual(
            self.git("status", "--porcelain", "--", str(wip)), "?? docs/specs/.viz/notes.wip"
        )

    def test_skill_ships_the_migration_commit_inside_the_feature_change(self):
        text = " ".join(SKILL.read_text().split())
        for phrase in (
            "preflight commits it alone, touching only the shared runtime assets",
            "hand-off names that commit",
            "ships inside the same change as the feature",
        ):
            self.assertTrue(phrase in text, phrase)
        self.assertFalse("Commit migrated assets locally" in text)

    def test_never_writes_a_review_server_into_the_target(self):
        self.runtime.write_text("// legacy runtime\n")

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.repo / "tools").exists())
        self.assertNotIn("server=", result.stdout)

    def test_migrates_a_runtime_that_lacks_changed_root_focus(self):
        self.runtime.write_text(
            "// spec-chat-capabilities: finish-review git-focus manual-resume-status mobile-review reopen-thread semantic-islands\n"
        )

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.runtime.read_bytes(), BUNDLED_RUNTIME.read_bytes())
        self.assertIn("runtime=migrated", result.stdout)

    def test_migrates_changed_root_focus_without_custom_style_hardening(self):
        self.runtime.write_text(
            "// spec-chat-capabilities: changed-root-focus finish-review git-focus manual-resume-status mobile-review reopen-thread semantic-islands\n"
        )

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.runtime.read_bytes(), BUNDLED_RUNTIME.read_bytes())
        self.assertIn("runtime=migrated", result.stdout)

    def test_preserves_compatible_custom_assets(self):
        custom_runtime = RUNTIME_CAPABILITIES + "// custom runtime\n"
        self.runtime.write_text(custom_runtime)

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.runtime.read_text(), custom_runtime)
        self.assertIn("runtime=compatible", result.stdout)

    def test_rejects_a_visual_island_without_its_render_target(self):
        self.runtime.write_text(RUNTIME_CAPABILITIES)
        self.spec.write_text(
            '<script defer src="./.viz/runtime.js"></script>'
            '<figure><script type="application/spec+json" data-render="chart">{}</script></figure>\n'
        )

        result = self.run_preflight()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing data-render-target=\"chart\"", result.stderr)

    def test_rejects_a_spec_outside_the_target_repository(self):
        self.runtime.write_text(RUNTIME_CAPABILITIES)
        outside_temp = tempfile.TemporaryDirectory()
        self.addCleanup(outside_temp.cleanup)
        outside = Path(outside_temp.name) / "outside.spec.html"
        outside.write_text("<p>outside</p>\n")

        result = self.run_preflight(outside)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the target repository", result.stderr)

    def test_refuses_to_migrate_through_an_asset_symlink(self):
        outside_temp = tempfile.TemporaryDirectory()
        self.addCleanup(outside_temp.cleanup)
        outside_runtime = Path(outside_temp.name) / "runtime.js"
        outside_runtime.write_text("// outside legacy runtime\n")
        self.runtime.symlink_to(outside_runtime)

        result = self.run_preflight()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("asset path escapes the target repository", result.stderr)
        self.assertEqual(outside_runtime.read_text(), "// outside legacy runtime\n")

    def test_migrates_the_repository_relative_runtime_referenced_by_a_nested_spec(self):
        nested = self.repo / "spec" / "domains" / "nested.spec.html"
        target_runtime = self.repo / "spec" / ".viz" / "runtime.js"
        nested.parent.mkdir(parents=True)
        nested.write_text('<script defer src="../.viz/runtime.js"></script>\n')

        result = self.run_preflight(nested)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(target_runtime.read_bytes(), BUNDLED_RUNTIME.read_bytes())
        self.assertFalse((self.repo / "docs" / "specs" / ".viz" / "vendor").exists())

    def test_migrates_the_runtime_a_percent_encoded_src_names(self):
        """mockups #set-self-contained: preflight migrates the file a browser loads for a percent-encoded src, the one the
        validator takes as the page runtime (tests/shape-style-provenance.py, layout encoded)."""
        decoded = self.repo / "docs" / "specs" / "spec viz" / "runtime.js"
        decoded.parent.mkdir()
        decoded.write_text("// legacy runtime\n")
        self.spec.write_text('<script defer src="./spec%20viz/runtime.js"></script>\n')

        result = self.run_preflight()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(decoded.read_bytes(), BUNDLED_RUNTIME.read_bytes())
        self.assertFalse((self.repo / "docs" / "specs" / "spec%20viz").exists())

    def test_rejects_missing_ambiguous_remote_and_noncanonical_runtime_references(self):
        cases = {
            "missing": "<p>No runtime.</p>\n",
            "ambiguous": (
                '<script defer src="./.viz/runtime.js"></script>'
                '<script defer src="../other/runtime.js"></script>\n'
            ),
            "remote": '<script defer src="https://example.test/runtime.js"></script>\n',
            "noncanonical": '<script defer src="./app-runtime.js"></script>\n',
        }
        for name, html in cases.items():
            with self.subTest(name=name):
                self.spec.write_text(html)
                result = self.run_preflight()
                self.assertEqual(result.returncode, 2)
                self.assertIn("exactly one repository-relative runtime.js", result.stderr)


if __name__ == "__main__":
    unittest.main()
