"""Workspace inspection tests (WP2-3).

Covers the snapshot (listing, hashes, protected set, >5 MB files),
the planner manifest (directory summary, truncation, no contents),
paged inspection, and the write guard. The >5 MB file is sparse
(`truncate`), so it costs no real disk writes.
"""

import hashlib
import re
import tempfile
import unittest
from pathlib import Path

import fake_session

fake_session.ensure_env()

from ple.workspace import WorkspaceInspector, kind_of  # noqa: E402

BIG_BYTES = 5 * 1024 * 1024 + 1


class TestWorkspace(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.root = Path(self._tmp.name)
    (self.root / "README.md").write_text(
        "Task inputs live here. SECRET-NUMBER-12345 must never leak.\n"
    )
    (self.root / "plan.pdf").write_bytes(b"%PDF-1.7 fake pdf\n")
    (self.root / "data").mkdir()
    (self.root / "data" / "costs.xlsx").write_bytes(b"PK fake xlsx")
    (self.root / "data" / "loads.csv").write_text("a,b\n1,2\n")
    (self.root / "drawings").mkdir()
    (self.root / "drawings" / "plan.dxf").write_text("0\nSECTION\n")
    (self.root / "drawings" / "site.png").write_bytes(b"\x89PNG fake")
    (self.root / "big").mkdir()
    with open(self.root / "big" / "large.bin", "wb") as f:
      f.truncate(BIG_BYTES)  # sparse: instant, no 5 MB of writes
    self.session = fake_session.FakeSession(self.root)
    self.inspector = WorkspaceInspector(self.session)

  def tearDown(self):
    self._tmp.cleanup()

  @property
  def expected_paths(self):
    return {
        "README.md", "plan.pdf",
        "data/costs.xlsx", "data/loads.csv",
        "drawings/plan.dxf", "drawings/site.png",
        "big/large.bin",
    }

  async def test_snapshot_lists_all_files_with_hashes(self):
    snap = await self.inspector.snapshot()
    self.assertEqual({f["path"] for f in snap.files}, self.expected_paths)
    self.assertEqual(snap.protected, self.expected_paths)
    self.assertEqual(snap.root, str(self.root))
    by_path = {f["path"]: f for f in snap.files}
    readme = (self.root / "README.md").read_bytes()
    self.assertEqual(
        by_path["README.md"]["sha256"],
        hashlib.sha256(readme).hexdigest(),
    )
    self.assertEqual(by_path["README.md"]["size"], len(readme))
    self.assertEqual(by_path["README.md"]["kind"], "text")
    self.assertEqual(by_path["plan.pdf"]["kind"], "pdf")
    self.assertEqual(by_path["data/costs.xlsx"]["kind"], "table")
    self.assertEqual(by_path["data/loads.csv"]["kind"], "table")
    self.assertEqual(by_path["drawings/plan.dxf"]["kind"], "cad")
    self.assertEqual(by_path["drawings/site.png"]["kind"], "drawing")
    big = by_path["big/large.bin"]
    self.assertEqual(big["size"], BIG_BYTES)
    self.assertEqual(big["sha256"], "too-large")
    self.assertEqual(big["kind"], "other")
    self.assertEqual(snap.total_bytes, sum(f["size"] for f in snap.files))
    # Second call returns the cached snapshot, not a new listing.
    self.assertIs(await self.inspector.snapshot(), snap)

  async def test_snapshot_empty_directory(self):
    empty = tempfile.TemporaryDirectory()
    self.addCleanup(empty.cleanup)
    inspector = WorkspaceInspector(fake_session.FakeSession(empty.name))
    snap = await inspector.snapshot()
    self.assertEqual(snap.files, [])
    self.assertEqual(snap.protected, set())
    self.assertEqual(snap.total_bytes, 0)
    self.assertIn("0 files", await inspector.manifest())

  async def test_manifest_has_directory_summary_and_no_contents(self):
    text = await self.inspector.manifest()
    self.assertIn("data: 2 files", text)
    self.assertIn("drawings: 2 files", text)
    self.assertIn("big: 1 file", text)
    self.assertIn("data/costs.xlsx", text)
    self.assertIn("table", text)
    self.assertNotIn("[... ", text)
    self.assertNotIn("SECRET-NUMBER-12345", text)

  async def test_manifest_truncates(self):
    text = await self.inspector.manifest(max_chars=300)
    self.assertLessEqual(len(text), 300)
    match = re.search(r"\[\.\.\. (\d+) more files\]", text)
    self.assertIsNotNone(match)
    omitted = int(match.group(1))
    self.assertGreater(omitted, 0)
    self.assertTrue(text.endswith(match.group(0)))
    # The omitted count matches the file lines actually left out.
    listed = len(re.findall(r" \(\d+ bytes, \w+\)$", text, re.M))
    self.assertEqual(omitted, len(self.expected_paths) - listed)

  async def test_manifest_and_inspect_snapshot_automatically(self):
    self.assertIsNone(self.inspector._snapshot)
    await self.inspector.manifest()
    self.assertIsNotNone(self.inspector._snapshot)
    other = WorkspaceInspector(fake_session.FakeSession(self.root))
    self.assertIn("README.md", await other.inspect(""))

  async def test_inspect_pagination(self):
    first = await self.inspector.inspect("", page=0, page_size=2)
    self.assertEqual(first.splitlines()[1:], ["big/", "data/"])
    second = await self.inspector.inspect("", page=1, page_size=2)
    self.assertEqual(
        second.splitlines()[1:],
        ["drawings/", "README.md (60 bytes, text)"],
    )
    third = await self.inspector.inspect("", page=2, page_size=2)
    self.assertEqual(third.splitlines()[1:], ["plan.pdf (18 bytes, pdf)"])
    self.assertEqual(
        await self.inspector.inspect("", page=3, page_size=2),
        "no more entries",
    )
    data = await self.inspector.inspect("data")
    self.assertEqual(data.splitlines()[1:], [
        "costs.xlsx (12 bytes, table)",
        "loads.csv (8 bytes, table)",
    ])
    self.assertEqual(
        await self.inspector.inspect("no-such-dir"), "no more entries"
    )

  async def test_guard_write(self):
    # No snapshot yet: fail closed instead of allowing the write.
    err = self.inspector.guard_write("new.md", set())
    self.assertIsNotNone(err)
    self.assertIn("snapshot", err)
    await self.inspector.snapshot()
    # Protected input, not in the plan: refused.
    err = self.inspector.guard_write("data/costs.xlsx", set())
    self.assertIsNotNone(err)
    self.assertIn("original task input", err)
    self.assertIn("plan", err)
    # Protected input the plan names as a deliverable: allowed.
    self.assertIsNone(
        self.inspector.guard_write(
            "data/costs.xlsx", {"data/costs.xlsx"}
        )
    )
    # Plan paths normalize the same way ("./" prefix).
    self.assertIsNone(
        self.inspector.guard_write(
            "./data/costs.xlsx", {"./data/costs.xlsx"}
        )
    )
    # New paths are allowed, with or without a plan.
    self.assertIsNone(
        self.inspector.guard_write("deliverables/report.pdf", set())
    )
    self.assertIsNone(
        self.inspector.guard_write(
            "deliverables/report.pdf", {"deliverables/report.pdf"}
        )
    )
    # Traversal and absolute paths are refused.
    self.assertIsNotNone(self.inspector.guard_write("../escape.txt", set()))
    self.assertIsNotNone(
        self.inspector.guard_write("data/../escape.txt", set())
    )
    self.assertIsNotNone(self.inspector.guard_write("/tmp/abs.txt", set()))
    self.assertIsNotNone(self.inspector.guard_write("", set()))

  def test_kind_of(self):
    cases = {
        "a.pdf": "pdf", "A.PDF": "pdf",
        "a.dxf": "cad", "a.ifc": "cad",
        "a.xlsx": "table", "a.csv": "table", "a.ods": "table",
        "a.docx": "document", "a.doc": "document",
        "a.pptx": "document", "a.ppt": "document",
        "a.png": "drawing", "a.jpg": "drawing", "a.jpeg": "drawing",
        "a.md": "text", "a.txt": "text", "a.json": "text",
        "a.yaml": "text", "a.yml": "text",
        "a.bin": "other", "a.xls": "other", "noext": "other",
    }
    for path, want in cases.items():
      with self.subTest(path=path):
        self.assertEqual(kind_of(path), want)


if __name__ == "__main__":
  unittest.main()
