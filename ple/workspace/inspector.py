"""Structured workspace inspection (WP2-3).

The planner sees a compact manifest of the task workspace (directory
summary plus file list, never file contents); the worker's writes are
guarded so original task inputs are only touched when the plan says so.

Everything in the canonical :class:`WorkspaceInspector` goes through
``taskbridge.Session`` (``exec`` / ``log`` and ``workdir``); the only
system calls are the shell commands run inside the task container.
Standard library only, no API keys anywhere.

P2-D4 split (Rev 4.0 §21.4 WP-03):
- The canonical session-based :class:`WorkspaceInspector` (snapshot /
  manifest / inspect / guard_write) is unchanged in behaviour and
  stays the class exported as ``WorkspaceInspector``; the live harness
  (``ple.solve``) and the baseline tests depend on it.
- The new pathlib-based inspector from D4 lives alongside it as
  :class:`LocalWorkspaceInspector` (with :class:`LocalWorkspaceSnapshot`
  / :class:`WorkspaceEntry`), for host-side inspection, pagination,
  symlink/special-file handling, and backup-coordinated writes through
  :mod:`ple.workspace.path_policy`. Its ``guard_write`` raises
  ``ProtectedFileError`` instead of returning an error string.
- ``kind_of`` keeps the canonical extension map, and additionally
  reports ``"special"`` / ``"symlink"`` / ``"directory"`` for paths
  that exist on the local filesystem with those types.
- ``_normalize_rel`` additionally folds backslashes to slashes (the
  D4 form); ``guard_write`` now also rejects ``..`` segments in the
  normalized path so a backslash traversal cannot slip past the raw
  check.
- ``_truncate`` keeps the canonical 3-arg (header, file lines,
  max chars) form and additionally accepts the D4 2-arg text form.
"""

import os
import posixpath
import shlex
import stat
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ple.workspace.path_policy import (
    BACKUP_REL_DIR,
    BackupManager,
    BackupRecord,
    PathPolicy,
    ProtectedFileError,
    is_special_mode,
    normalize_rel,
    sha256_file,
)

# Files at or below this size get a sha256 in the snapshot; larger files
# are recorded by size only (hashing a multi-hundred-MB drawing would
# burn time the task does not have).
MAX_HASH_BYTES = 5 * 1024 * 1024
TOO_LARGE = "too-large"
_UNREADABLE = "unreadable"

_KIND_BY_EXT = {
    ".pdf": "pdf",
    ".dxf": "cad",
    ".ifc": "cad",
    ".xlsx": "table",
    ".csv": "table",
    ".ods": "table",
    ".docx": "document",
    ".doc": "document",
    ".pptx": "document",
    ".ppt": "document",
    ".png": "drawing",
    ".jpg": "drawing",
    ".jpeg": "drawing",
    ".md": "text",
    ".txt": "text",
    ".json": "text",
    ".yaml": "text",
    ".yml": "text",
}

# How many paths go into one sha256sum call.
_HASH_CHUNK = 100


def kind_of(path):
  """Classifies `path` by extension for the manifest.

  Args:
    path: File path (relative or absolute); only the suffix matters,
      unless the path exists locally as a special file, symlink, or
      directory, in which case that type is reported.

  Returns:
    One of ``pdf`` / ``cad`` / ``table`` / ``document`` / ``drawing`` /
    ``text`` / ``other``, or ``special`` / ``symlink`` / ``directory``
    for existing paths of those types.
  """
  try:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
      return "symlink"
    if is_special_mode(st.st_mode):
      return "special"
    if stat.S_ISDIR(st.st_mode):
      return "directory"
  except OSError:
    pass
  ext = posixpath.splitext(str(path))[1].lower()
  return _KIND_BY_EXT.get(ext, "other")


@dataclass
class WorkspaceSnapshot:
  """One frozen view of the task workspace at snapshot time.

  Attributes:
    root: The session workdir the snapshot was taken in.
    files: One dict per file: ``path`` (relative to `root`), ``size``
      (bytes), ``sha256`` (hex digest, or ``"too-large"`` above
      `MAX_HASH_BYTES`, ``"unreadable"`` when hashing failed), and
      ``kind`` (see `kind_of`). Sorted by path.
    protected: The relative paths present at snapshot time: original
      task inputs. Writes to these need the plan to name them.
    total_bytes: Sum of all file sizes.
  """

  root: str
  files: list[dict] = field(default_factory=list)
  protected: set[str] = field(default_factory=set)
  total_bytes: int = 0


def _normalize_rel(path):
  """Normalizes a workspace-relative path (drops ``.`` / empty segments).

  ``..`` segments are kept so callers that reject them can see them.
  Backslashes are folded to slashes first (D4 form).
  """
  return "/".join(
      part for part in (path or "").replace("\\", "/").split("/")
      if part not in ("", ".")
  )


def _truncate(header_lines, file_lines, max_chars=None):
  """Canonical 3-arg form joins header + file lines, cutting file lines
  to fit `max_chars`. The truncation line reports how many files were
  left out. The header (workspace line + directory summary) is always
  kept; if even it does not fit, it is cut to make room for the
  truncation line.

  D4 2-arg form ``_truncate(text, max_len)`` truncates a plain string
  with an ellipsis.
  """
  if max_chars is None:
    text, max_len = header_lines, file_lines
    if max_len <= 0:
      return ""
    if len(text) <= max_len:
      return text
    if max_len <= 3:
      return text[:max_len]
    return text[: max_len - 3] + "..."

  def trunc_line(n):
    return f"[... {n} more files]"

  kept = list(file_lines)
  omitted = 0
  while True:
    text = "\n".join(header_lines + kept)
    if omitted == 0 and len(text) <= max_chars:
      return text
    if omitted > 0 and len(text) + 1 + len(trunc_line(omitted)) <= max_chars:
      return text + "\n" + trunc_line(omitted)
    if not kept:
      trunc = trunc_line(omitted)
      base = "\n".join(header_lines)
      room = max_chars - len(trunc) - 1
      if room < 0:
        return trunc[:max_chars]
      return base[:room] + "\n" + trunc
    kept.pop()
    omitted += 1


class WorkspaceInspector:
  """Inspects one task workspace through a `taskbridge.Session`.

  Args:
    session: Active `taskbridge.Session` for the task.
  """

  def __init__(self, session):
    self.session = session
    self._snapshot = None

  async def _ensure_snapshot(self):
    """Returns the cached snapshot, taking one first if needed."""
    if self._snapshot is None:
      return await self.snapshot()
    return self._snapshot

  async def snapshot(self):
    """Takes (once) and returns the workspace snapshot.

    Lists files with ``find . -type f`` (relative paths, sorted),
    sizes with ``find -printf``, and sha256 digests for files at or
    below `MAX_HASH_BYTES`. A second call returns the cached snapshot.

    Raises:
      RuntimeError: If the listing command fails in the container.
    """
    if self._snapshot is not None:
      return self._snapshot
    listing = await self.session.exec("find . -type f | sort")
    if listing["exit_code"] != 0:
      raise RuntimeError(
          "workspace listing failed: "
          f"exit {listing['exit_code']}: {listing['output'][:500]}"
      )
    paths = []
    for line in listing["output"].splitlines():
      line = line.strip()
      if line.startswith("./"):
        line = line[2:]
      if line:
        paths.append(line)
    paths.sort()
    sizes = {}
    if paths:
      sized = await self.session.exec(
          "find . -type f -printf '%s\\t%P\\n'"
      )
      if sized["exit_code"] != 0:
        raise RuntimeError(
            "workspace size listing failed: "
            f"exit {sized['exit_code']}: {sized['output'][:500]}"
        )
      for line in sized["output"].splitlines():
        size_text, sep, path = line.partition("\t")
        if not sep:
          continue
        try:
          sizes[path] = int(size_text)
        except ValueError:
          continue
    hashes = {}
    small = [p for p in paths if sizes.get(p, 0) <= MAX_HASH_BYTES]
    for i in range(0, len(small), _HASH_CHUNK):
      chunk = small[i:i + _HASH_CHUNK]
      cmd = "sha256sum " + " ".join(shlex.quote("./" + p) for p in chunk)
      hashed = await self.session.exec(cmd)
      # Parse whatever came back even on a nonzero exit: one unreadable
      # file must not lose the other digests.
      for line in hashed["output"].splitlines():
        digest, _, rest = line.partition(" ")
        rest = rest.strip()
        if rest.startswith("*"):
          rest = rest[1:]
        if rest.startswith("./"):
          rest = rest[2:]
        if digest and rest:
          hashes[rest] = digest
    files = []
    total = 0
    for path in paths:
      size = sizes.get(path, 0)
      total += size
      if size > MAX_HASH_BYTES:
        digest = TOO_LARGE
      else:
        digest = hashes.get(path, _UNREADABLE)
      files.append({
          "path": path,
          "size": size,
          "sha256": digest,
          "kind": kind_of(path),
      })
    self._snapshot = WorkspaceSnapshot(
        root=self.session.workdir,
        files=files,
        protected=set(paths),
        total_bytes=total,
    )
    await self.session.log(
        f"workspace: {len(files)} files, {total} bytes"
    )
    return self._snapshot

  async def manifest(self, max_chars=4000):
    """Returns a compact planner-facing summary of the workspace.

    Directory summary first (one line per directory: file count and
    total bytes), then one line per file (relative path, size, kind).
    File contents are never included. Past `max_chars` the file list
    is cut and a ``[... N more files]`` line is appended.
    """
    snap = await self._ensure_snapshot()
    lines = [
        f"Workspace: {snap.root} ({len(snap.files)} files,"
        f" {snap.total_bytes} bytes)"
    ]
    dirs = {}
    for entry in snap.files:
      parent = posixpath.dirname(entry["path"]) or "."
      count, total = dirs.get(parent, (0, 0))
      dirs[parent] = (count + 1, total + entry["size"])
    for parent in sorted(dirs):
      count, total = dirs[parent]
      lines.append(
          f"{parent}: {count} file{'s' if count != 1 else ''},"
          f" {total} bytes"
      )
    file_lines = [
        f"{entry['path']} ({entry['size']} bytes, {entry['kind']})"
        for entry in snap.files
    ]
    return _truncate(lines, file_lines, max_chars)

  async def inspect(self, path="", page=0, page_size=50):
    """Lists one page of direct children of `path` in the workspace.

    Directories first, then files (with size and kind). `page` past
    the end returns ``"no more entries"``.
    """
    snap = await self._ensure_snapshot()
    rel = _normalize_rel(path)
    prefix = "" if rel in ("", ".") else rel + "/"
    dirs = set()
    files = []
    for entry in snap.files:
      p = entry["path"]
      if prefix and not p.startswith(prefix):
        continue
      rest = p[len(prefix):]
      if "/" in rest:
        dirs.add(rest.split("/", 1)[0])
      else:
        files.append(entry)
    entries = [d + "/" for d in sorted(dirs)]
    entries += [
        f"{posixpath.basename(entry['path'])}"
        f" ({entry['size']} bytes, {entry['kind']})"
        for entry in sorted(
            files, key=lambda e: posixpath.basename(e["path"])
        )
    ]
    if page < 0 or page * page_size >= len(entries):
      return "no more entries"
    label = rel if rel not in ("", ".") else "."
    page_entries = entries[page * page_size:(page + 1) * page_size]
    header = f"{label}: {len(entries)} entries (page {page})"
    return "\n".join([header] + page_entries)

  def guard_write(self, path, plan_paths):
    """Checks whether writing `path` is allowed.

    Returns an error string when the write must be refused, else
    ``None``. Refused: absolute paths, paths with ``..`` segments,
    and original task inputs (present at snapshot time) that the plan
    does not list as deliverables to modify. An empty `plan_paths`
    never clears a protected path.

    This is synchronous (it only reads the cached snapshot), so it
    cannot take a snapshot itself: until `snapshot()` (or
    `manifest()` / `inspect()`) has run once, every write is refused.
    """
    if posixpath.isabs(path or ""):
      return (
          f"refusing to write {path!r}: absolute paths are not allowed;"
          " use a path relative to the workspace"
      )
    if ".." in (path or "").split("/"):
      return (
          f"refusing to write {path!r}: '..' segments are not allowed"
      )
    rel = _normalize_rel(path)
    if ".." in rel.split("/"):
      return (
          f"refusing to write {path!r}: '..' segments are not allowed"
      )
    if not rel:
      return "refusing to write: empty path"
    if self._snapshot is None:
      return (
          "refusing to write: the workspace snapshot has not been"
          " taken yet; call snapshot() (or manifest()/inspect())"
          " first so original inputs can be protected"
      )
    allowed = {_normalize_rel(p) for p in (plan_paths or set())}
    if rel in self._snapshot.protected and rel not in allowed:
      return (
          f"refusing to write {rel!r}: this is an original task"
          " input present in the workspace at snapshot time, and"
          " the plan does not list it as a deliverable to modify;"
          " write a new file instead, or update the plan"
      )
    return None


# ---------------------------------------------------------------------------
# P2-D4 host-side inspector (pathlib-based, renamed so the canonical
# session-based WorkspaceInspector above keeps its name and behaviour).
# ---------------------------------------------------------------------------


@dataclass
class WorkspaceEntry:
    """Single item recorded in a ``LocalWorkspaceSnapshot``."""

    rel_path: str
    kind: str
    size_bytes: int | None
    sha256: str | None
    protected: bool
    is_symlink: bool = False
    symlink_target: str | None = None
    symlink_escapes_root: bool = False
    is_special: bool = False
    permission_denied: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rel_path": self.rel_path,
            "kind": self.kind,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "protected": self.protected,
            "is_symlink": self.is_symlink,
            "symlink_target": self.symlink_target,
            "symlink_escapes_root": self.symlink_escapes_root,
            "is_special": self.is_special,
            "permission_denied": self.permission_denied,
            "error": self.error,
        }


@dataclass
class LocalWorkspaceSnapshot:
    """Immutable-style snapshot of workspace files, hashes, and edge-case notes."""

    root: Path
    entries: list[WorkspaceEntry] = field(default_factory=list)
    protected_paths: set[str] = field(default_factory=set)
    skipped_special_files: list[str] = field(default_factory=list)
    permission_errors: list[str] = field(default_factory=list)
    symlinks: list[str] = field(default_factory=list)

    @property
    def total_files(self) -> int:
        return len(self.entries)

    def page(self, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        """Return a paginated slice of snapshot entries."""
        if page < 1:
            raise ValueError("page must be >= 1")
        if page_size < 1:
            raise ValueError("page_size must be >= 1")
        start = (page - 1) * page_size
        end = start + page_size
        items = [e.to_dict() for e in self.entries[start:end]]
        return {
            "page": page,
            "page_size": page_size,
            "total_entries": len(self.entries),
            "total_pages": (len(self.entries) + page_size - 1) // page_size if self.entries else 0,
            "has_more": end < len(self.entries),
            "items": items,
        }

    def manifest(self) -> dict[str, Any]:
        """Return full manifest dictionary."""
        return {
            "root": str(self.root),
            "total_entries": len(self.entries),
            "protected_count": len(self.protected_paths),
            "skipped_special_files": list(self.skipped_special_files),
            "permission_errors": list(self.permission_errors),
            "symlinks": list(self.symlinks),
            "entries": [e.to_dict() for e in self.entries],
        }


class LocalWorkspaceInspector:
    """Inspects a workspace directory, guards originals, and coordinates backups.

    Host-side (pathlib) inspector: walks the real directory tree instead
    of going through ``taskbridge.Session``. Handles large directories
    with pagination, ``PermissionError`` gracefully, symlinks safely
    (no infinite loop, flags escaping/broken links), and special files
    (FIFO/device/socket) excluded from normal document processing by
    default.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        planned_modifications: Iterable[str] = (),
        output_dir: str = "output",
        hash_max_bytes: int = 50 * 1024 * 1024,
        include_special_files_as_documents: bool = False,
    ) -> None:
        self.root = Path(root).resolve()
        self.hash_max_bytes = hash_max_bytes
        self.include_special_files_as_documents = include_special_files_as_documents
        self._planned_modifications = {normalize_rel(p) for p in planned_modifications if p}
        self._output_dir = output_dir
        self._snapshot: LocalWorkspaceSnapshot | None = None
        self.policy = PathPolicy(
            self.root,
            protected_originals=(),
            planned_modifications=self._planned_modifications,
            output_dir=self._output_dir,
        )
        self.backups = BackupManager(self.policy)

    def snapshot(self, *, refresh: bool = False) -> LocalWorkspaceSnapshot:
        """Scan workspace, record hashes/kinds/protection, and cache snapshot."""
        if self._snapshot is not None and not refresh:
            return self._snapshot

        entries: list[WorkspaceEntry] = []
        protected: set[str] = set()
        skipped_special: list[str] = []
        perm_errors: list[str] = []
        symlinks: list[str] = []

        def _walk_dir(current: Path) -> None:
            try:
                children = sorted(os.scandir(current), key=lambda d: d.name)
            except PermissionError as exc:
                rel_dir = str(current.relative_to(self.root)).replace("\\", "/") if current != self.root else "."
                perm_errors.append(rel_dir)
                entries.append(
                    WorkspaceEntry(
                        rel_path=rel_dir,
                        kind="directory",
                        size_bytes=None,
                        sha256=None,
                        protected=False,
                        permission_denied=True,
                        error=str(exc),
                    )
                )
                return

            for child in children:
                child_path = Path(child.path)
                rel = str(child_path.relative_to(self.root)).replace("\\", "/")
                if rel == BACKUP_REL_DIR or rel.startswith(f"{BACKUP_REL_DIR}/"):
                    continue

                try:
                    st = os.lstat(child_path)
                except PermissionError as exc:
                    perm_errors.append(rel)
                    entries.append(
                        WorkspaceEntry(
                            rel_path=rel,
                            kind="unknown",
                            size_bytes=None,
                            sha256=None,
                            protected=False,
                            permission_denied=True,
                            error=str(exc),
                        )
                    )
                    continue
                except OSError as exc:
                    entries.append(
                        WorkspaceEntry(
                            rel_path=rel,
                            kind="unknown",
                            size_bytes=None,
                            sha256=None,
                            protected=False,
                            error=str(exc),
                        )
                    )
                    continue

                if stat.S_ISLNK(st.st_mode):
                    symlinks.append(rel)
                    try:
                        target_raw = os.readlink(child_path)
                    except OSError:
                        target_raw = None
                    escapes = False
                    try:
                        resolved = child_path.resolve(strict=False)
                        resolved.relative_to(self.root)
                    except ValueError:
                        escapes = True
                    entries.append(
                        WorkspaceEntry(
                            rel_path=rel,
                            kind="symlink",
                            size_bytes=None,
                            sha256=None,
                            protected=False,
                            is_symlink=True,
                            symlink_target=target_raw,
                            symlink_escapes_root=escapes,
                        )
                    )
                    continue

                if is_special_mode(st.st_mode):
                    skipped_special.append(rel)
                    if self.include_special_files_as_documents:
                        entries.append(
                            WorkspaceEntry(
                                rel_path=rel,
                                kind="special",
                                size_bytes=None,
                                sha256=None,
                                protected=False,
                                is_special=True,
                            )
                        )
                    continue

                if stat.S_ISDIR(st.st_mode):
                    _walk_dir(child_path)
                    continue

                if stat.S_ISREG(st.st_mode):
                    size_bytes = st.st_size
                    digest: str | None = None
                    err: str | None = None
                    perm_denied = False
                    if size_bytes <= self.hash_max_bytes:
                        try:
                            digest, _ = sha256_file(child_path)
                        except PermissionError as exc:
                            perm_denied = True
                            err = str(exc)
                            perm_errors.append(rel)
                        except OSError as exc:
                            err = str(exc)
                    protected.add(rel)
                    entries.append(
                        WorkspaceEntry(
                            rel_path=rel,
                            kind=kind_of(child_path),
                            size_bytes=size_bytes,
                            sha256=digest,
                            protected=True,
                            permission_denied=perm_denied,
                            error=err,
                        )
                    )

        _walk_dir(self.root)
        snap = LocalWorkspaceSnapshot(
            root=self.root,
            entries=entries,
            protected_paths=protected,
            skipped_special_files=skipped_special,
            permission_errors=perm_errors,
            symlinks=symlinks,
        )
        self._snapshot = snap
        self.policy.protected_originals = set(protected)
        return snap

    def manifest(self) -> dict[str, Any]:
        return self.snapshot().manifest()

    def inspect(self, *, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        """Return paginated inspection view of the workspace."""
        snap = self.snapshot()
        result = snap.page(page=page, page_size=page_size)
        result["skipped_special_files"] = list(snap.skipped_special_files)
        result["permission_errors"] = list(snap.permission_errors)
        result["symlinks"] = list(snap.symlinks)
        return result

    def prepare_modification(
        self,
        rel_path: str | Path,
        *,
        ledger: dict[str, Any] | None = None,
    ) -> BackupRecord:
        """Back up a planned-modification original file before writing."""
        self.snapshot()
        norm = normalize_rel(rel_path)
        if not self.policy.is_planned_modification(norm):
            raise ProtectedFileError(
                f"Cannot prepare modification for {norm!r}: not in planned_modifications"
            )
        return self.backups.backup_original(norm, ledger=ledger)

    def guard_write(
        self,
        rel_path: str | Path,
        *,
        create_parents: bool | None = None,
    ) -> Path:
        """Refuse overwriting original files unless planned and backed up."""
        self.snapshot()
        norm = normalize_rel(rel_path)
        return self.policy.assert_write_allowed(
            norm,
            has_backup=self.backups.has_backup(norm),
            create_parents=create_parents,
        )
