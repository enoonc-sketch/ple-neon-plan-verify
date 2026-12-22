"""Model tool definitions and the local tool dispatcher.

The seven tools are unchanged from the flat ``serve.py`` (Phase 1).
``run_tool`` gains one hook for WP2-2: when a ``mcp`` dispatcher is
passed and it handles the called name, the call is routed to it
(MCP ``tools/call`` over the serve protocol); otherwise the local
tools run exactly as before.
"""

import base64
import json
import shlex
import tempfile
from pathlib import Path

import taskbridge

from .config import RESULT_CHARS

# P3-D6: untrusted tool-output wrapping and image overview helper.
from .quality.context_guard import wrap_tool_output

_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def tool(name, description, **params):
  """Builds an OpenAI function-tool definition dictionary.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    **params: Parameter names mapped to their JSON Schema type strings.

  Returns:
    An OpenAI function-tool specification dictionary.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": {k: {"type": v} for k, v in params.items()},
              "required": list(params),
          },
      },
  }


TOOLS = [
    tool(
        "bash",
        "Run a bash command (120 s limit) and return its exit code and output.",
        command="string",
    ),
    tool("read_file", "Read a text file.", path="string"),
    tool(
        "write_file",
        "Create or overwrite a file; parent folders are created.",
        path="string",
        content="string",
    ),
    tool(
        "calculate",
        "Run Python code in the task container and return its output. "
        "Use for every number: unit conversion, loads, sizing, costs. Give full Python code, not a bare expression.",
        code="string",
    ),
    tool(
        "read_drawing",
        "Extract text and facts from a drawing or PDF file (PDF, DXF, IFC, image). "
        "Returns file type, size, and extracted text.",
        path="string",
    ),
    tool(
        "read_spreadsheet",
        "Dump a spreadsheet (xlsx, csv, ods) as plain text, sheet by sheet.",
        path="string",
    ),
    tool(
        "lookup_code",
        "Search all task files for a code clause, table, or term (for example 'NEC 310.16') "
        "and return matching lines with context.",
        term="string",
    ),
]
READ_ONLY = [TOOLS[0], TOOLS[1], TOOLS[4], TOOLS[6]]


def clip(text: str | list[dict]) -> str | list[dict]:
  """Truncates `text` in the middle if it exceeds `RESULT_CHARS` characters.

  P3-D6: if `text` is a multimodal content list (e.g. text + image parts),
  return it unchanged.

  Args:
    text: Tool output string (or multimodal list) to clip.

  Returns:
    The original value if list or within `RESULT_CHARS`, or a middle-truncated string.
  """
  if isinstance(text, list):
    return text
  if len(text) <= RESULT_CHARS:
    return text
  half = RESULT_CHARS // 2
  return (
      f"{text[:half]}\n[... {len(text) - RESULT_CHARS} characters cut"
      f" ...]\n{text[-half:]}"
  )


async def _try_image_parts(session, path: str, text_out: str | list[dict]) -> str | list[dict]:
  """P3-D6: build [text_part, image_part] for image files; degrade to text_out on failure."""
  suffix = Path(path).suffix.lower()
  if suffix not in _IMAGE_EXTENSIONS:
    return text_out
  try:
    from .quality import vision as _vision

    candidate = Path(path)
    if not candidate.is_absolute() and getattr(session, "workdir", None):
      candidate = Path(session.workdir) / candidate
    if candidate.is_file():
      overview = _vision.make_overview(candidate)
    else:
      raw = await session.read_file(path)
      if not isinstance(raw, (bytes, bytearray)):
        raw = str(raw).encode("utf-8")
      with tempfile.TemporaryDirectory(prefix="ple-img-") as tmpdir:
        tmp_path = Path(tmpdir) / f"image{suffix}"
        tmp_path.write_bytes(raw)
        overview = _vision.make_overview(tmp_path)
    img_part = _vision.image_content_part(overview.image_bytes, mime="image/png")
    return [
        {"type": "text", "text": text_out},
        img_part,
    ]
  except Exception:  # noqa: BLE001 - degrade cleanly when Pillow missing or read fails
    return text_out


async def run_tool(session, fn, mcp=None, guard=None) -> str | list[dict]:
  """Executes a single tool call in the task container and returns its output.

  Rewrites `fn["arguments"]` as canonical JSON (or `"{}"` if invalid) so the
  conversation history remains valid for strict endpoints. Any tool failure is
  returned as an error string for the model.

  Args:
    session: Active `taskbridge.Session` connected to the task container.
    fn: Function-call dictionary containing `name` and `arguments`.
    mcp: Optional MCP dispatcher with `handles(name) -> bool` and
      `async call(name, args) -> str`; when it handles `fn["name"]` the
      call is routed to it instead of the local tools.
    guard: Optional write guard, a callable `guard(path) -> str | None`
      (WP2-3): when it returns an error string for a `write_file` path,
      the write is refused with that error.

  Returns:
    The clipped tool output string (or multimodal list for images) or error
    string to send back to the model.
  """
  name = fn["name"]
  try:
    args = json.loads(fn["arguments"] or "{}")
    if not isinstance(args, dict):
      raise TypeError("not a JSON object")
    fn["arguments"] = json.dumps(args, allow_nan=False)
  except (TypeError, ValueError) as exc:
    fn["arguments"] = "{}"
    return (
        f"error: the arguments are not a JSON object ({exc}); send the call"
        " again. Do not resend the entire payload in one call; split large"
        " writes into chunks of ~8000 characters or less, one chunk per tool"
        " call."
    )
  try:
    if mcp is not None and mcp.handles(name):
      # P3-D6: wrap untrusted text output before clipping.
      return clip(wrap_tool_output(await mcp.call(name, args)))
    if name == "bash":
      result = await session.exec(args["command"])
      return clip(
          wrap_tool_output(f"exit code {result['exit_code']}\n{result['output']}")
      )
    if name == "read_file":
      return clip(
          wrap_tool_output(
              (await session.read_file(args["path"])).decode("utf-8", "replace")
          )
      )
    if name == "write_file":
      if guard is not None:
        refused: str | None = guard(args["path"])
        if refused:
          return refused
      return (
          f"wrote {await session.write_file(args['path'], args['content'])}"
          f" bytes to {args['path']}"
      )
    if name == "calculate":
      blob = base64.b64encode(args["code"].encode()).decode()
      cmd = (
          f"echo {blob} | base64 -d > /tmp/ple_calc.py"
          " && python3 /tmp/ple_calc.py"
      )
      result = await session.exec(cmd)
      return clip(
          wrap_tool_output(f"exit code {result['exit_code']}\n{result['output']}")
      )
    if name == "read_drawing":
      path = args["path"]
      q = shlex.quote(path)
      lines = [
          f"f={q}; file $f; ls -l $f;",
          "case $f in",
          "  *.pdf|*.PDF) command -v pdftotext >/dev/null && pdftotext -layout $f - | head -n 300 "
          "|| strings $f | head -n 200;;",
          "  *.dxf|*.DXF|*.ifc|*.IFC) head -n 120 $f;;",
          "  *) python3 -c 'from PIL import Image; "
          "im=Image.open(__import__(\"sys\").argv[1]); print(im.format, im.size, im.mode)' "
          + q + " 2>/dev/null || head -c 2000 " + q + ";;",
          "esac",
      ]
      result = await session.exec("\n".join(lines))
      text_out = clip(
          wrap_tool_output(f"exit code {result['exit_code']}\n{result['output']}")
      )
      # P3-D6: return [text_part, image_part] for image files, degrading to text on failure.
      return await _try_image_parts(session, path, text_out)
    if name == "read_spreadsheet":
      path = args["path"]
      lines = [
          "python3 - <<'PY'",
          "import csv",
          "p = " + repr(path),
          "try:",
          "    import openpyxl",
          "    wb = openpyxl.load_workbook(p, data_only=True)",
          "    for ws in wb.worksheets:",
          "        print('--- sheet:', ws.title, ws.max_row, 'x', ws.max_column, '---')",
          "        for row in ws.iter_rows(values_only=True):",
          "            print(row)",
          "except Exception as e:",
          "    print('xlsx read failed (%s); trying csv' % e)",
          "    with open(p, newline='', errors='replace') as f:",
          "        for i, row in enumerate(csv.reader(f)):",
          "            print(row)",
          "            if i > 200: break",
          "PY",
      ]
      result = await session.exec("\n".join(lines))
      return clip(
          wrap_tool_output(f"exit code {result['exit_code']}\n{result['output']}")
      )
    if name == "lookup_code":
      term = args["term"]
      result = await session.exec(
          f"grep -rni -- {shlex.quote(term)} {shlex.quote(session.workdir)}"
          " 2>/dev/null | head -n 60"
      )
      return clip(
          wrap_tool_output(f"exit code {result['exit_code']}\n{result['output']}")
      )
    return f"error: there is no tool named {name}"
  except taskbridge.Cancelled:
    raise
  except Exception as exc:  # noqa: BLE001 - tool failure is model feedback,
    # never fatal: read_file on a missing path (agent_view.json, T12
    # 2026-12-17) raised FileNotFoundError past the old narrow except
    # and FAILED the whole task. Missing file -> error string, the
    # model lists the directory and recovers / rebuilds.
    hint = ("; the file does not exist - list the directory (bash ls) "
            "to find the real path, or rebuild it from its sources"
            if isinstance(exc, FileNotFoundError) else "")
    return f"error: {type(exc).__name__}: {exc}{hint}"
