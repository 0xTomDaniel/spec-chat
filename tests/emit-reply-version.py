# Criterion: review-state#acceptance-reply-changes
"""emit-reply.sh, the agent's reply writer, records `version` on each reply in a spec's spool or a drawn mockup's: the
content hash of the page beside the spool as it reads when the reply is written, after the agent's edits, its text kept
in the spool's versions/ (review-state #model-fields-reply, #model-versions). A spool with no page beside it, hosted
threads, records none. Run through the script's own command line, as the review skill calls it."""
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EMIT_REPLY = ROOT / "skill/review-spec/scripts/emit-reply.sh"
PAGE = ('<!doctype html><html><head><title>Weekly report</title></head><body>\n'
        '<section data-anchor="behavior"><h2>Behavior</h2>\n<p data-anchor="schedule">%s</p>\n</section>\n</body></html>\n')


class EmitReplyVersionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="emit-reply-version-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = {"HOME": str(self.root / "home"), "XDG_STATE_HOME": str(self.root / "state"),
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONDONTWRITEBYTECODE": "1"}

    def reply(self, review: Path, status: str = "done") -> dict:
        """Runs emit-reply.sh as the review skill says, then reads the one reply it wrote."""
        subprocess.run(["sh", str(EMIT_REPLY), str(review), "c1", "schedule", "null", status, "Behavior", "Done."],
                       env=self.env, check=True, capture_output=True, timeout=60)
        written = list((review / "agent").glob("*-reply-*.json"))
        self.assertEqual(len(written), 1)
        return json.loads(written[0].read_text(encoding="utf-8"))

    def page(self, name: str, sentence: str) -> Path:
        page = self.root / "docs/specs" / name
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(PAGE % sentence, encoding="utf-8")
        return page

    def test_a_spec_reply_records_the_text_written_after_the_edit(self) -> None:
        page = self.page("report.spec.html", "Exports run in a later slice.")
        page.write_text(PAGE % "Exports run weekly or monthly.", encoding="utf-8")  # the agent's edit, then its reply
        body = self.reply(Path(str(page) + ".review"))
        kept = Path(str(page) + ".review") / "versions" / (body["version"] + ".html")
        self.assertEqual(hashlib.sha256(kept.read_bytes()).hexdigest(), body["version"], "named by its content hash")
        self.assertIn("Exports run weekly or monthly.", kept.read_text(encoding="utf-8"), "the text after the edit")
        self.assertEqual((body["event"], body["actor"], body["status"], body["respondsTo"]), ("reply", "agent", "done", "c1"))

    def test_a_drawn_mockup_reply_records_its_version(self) -> None:
        page = self.page("mockups/report/01-report.mockup.html", "The card shows totals.")
        body = self.reply(Path(str(page) + ".review"), status="acknowledged")
        self.assertTrue((Path(str(page) + ".review") / "versions" / (body["version"] + ".html")).is_file())

    def test_hosted_threads_record_no_version(self) -> None:
        hosted = self.root / "state/spec-chat/hosting/h/comments/scope"
        hosted.mkdir(parents=True)
        body = self.reply(hosted)
        self.assertNotIn("version", body)
        self.assertFalse((hosted / "versions").exists())


if __name__ == "__main__":
    unittest.main()
