"""Split smoke tests (Rev 3.0 section 5.1).

The flat ``serve.py`` was split into the ``ple`` package. These tests
pin the split's invariants: the entrypoint still imports, the tool
surface is unchanged, the task-book matching still works, and
``taskbridge.py`` is still byte-identical to the official sample.
"""

import hashlib
import unittest
from pathlib import Path

import fake_session

fake_session.ensure_env()

import serve  # noqa: E402  (entrypoint import check)
from ple import prompts, task_books, tools  # noqa: E402
from ple.solve import solve  # noqa: E402

HARNESS_DIR = fake_session.HARNESS_DIR
def _find_official_taskbridge():
    # The official sample lives next to the base harness tree; the merged
    # tree has no ple-official-repo sibling, so fall back to the frozen
    # official-repo copies (same HEAD 5cf736f8).
    candidates = [
        Path(__file__).resolve().parent.parent.parent
        / "ple-official-repo" / "sample_submissions" / "taskbridge.py",
        Path.home() / "workspace/goals/goal-2/files/ple-official-repo"
        / "sample_submissions" / "taskbridge.py",
        Path.home() / "workspace/goals/ple-rev-4-0/hidden_files/ple-official-repo"
        / "sample_submissions" / "taskbridge.py",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


OFFICIAL = _find_official_taskbridge()


class TestSplit(unittest.TestCase):
    def test_entrypoint_imports_and_solve_is_callable(self):
        self.assertTrue(callable(solve))
        self.assertTrue(callable(serve.taskbridge.run))

    def test_tool_surface_unchanged(self):
        names = [t["function"]["name"] for t in tools.TOOLS]
        self.assertEqual(names, [
            "bash", "read_file", "write_file", "calculate",
            "read_drawing", "read_spreadsheet", "lookup_code",
        ])
        read_only = [t["function"]["name"] for t in tools.READ_ONLY]
        self.assertEqual(
            read_only, ["bash", "read_file", "read_drawing", "lookup_code"]
        )

    def test_prompts_present(self):
        for text in (prompts.PLANNER, prompts.WORKER, prompts.VERIFIER):
            self.assertIn("{workdir}", text)
            self.assertGreater(len(text), 200)

    def test_task_books_match_still_works(self):
        task_id, text = task_books.match_book(
            "Roof diaphragm shears and shear-wall loads for wind: "
            "compute the diaphragm shear from the wind loads."
        )
        self.assertEqual(task_id, "wind-diaphragm-shear")
        self.assertIn("diaphragm", text.lower())

    def test_taskbridge_byte_identical_to_official(self):
        ours = (HARNESS_DIR / "taskbridge.py").read_bytes()
        official = OFFICIAL.read_bytes()
        self.assertEqual(
            hashlib.sha256(ours).hexdigest(),
            hashlib.sha256(official).hexdigest(),
            "taskbridge.py must stay byte-identical to the official sample",
        )

    def test_submission_model_unchanged(self):
        text = (HARNESS_DIR / "submission.yaml").read_text()
        self.assertIn("model_api: google-cloud/gemini-4-neon", text)
        self.assertIn("name: ple-neon-plan-verify", text)


if __name__ == "__main__":
    unittest.main()
