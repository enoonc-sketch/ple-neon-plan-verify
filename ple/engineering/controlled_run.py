"""受控计算脚本执行模块。

安全边界说明：
- AST 预检只是静态检查，不构成沙盒。
- 本模块采用纵深防御（独立子进程 + 临时目录 + 环境变量白名单 + sitecustomize 网络阻断
  + 硬超时 + stdout/stderr 输出上限 + POSIX 进程数/CPU 限制），可以拦截常规越界与失控脚本，
  但不能阻止蓄意绕过（例如通过未封禁的第三方库读取文件或发起底层系统调用）。
- 真正的安全隔离边界是外层任务容器。
"""

from __future__ import annotations

import ast
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

if sys.platform != "win32":
    import resource

_BANNED_MODULES: frozenset[str] = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "socket",
        "_socket",
        "urllib",
        "http",
        "ctypes",
        "multiprocessing",
        "importlib",
        "shutil",
        "pathlib",
        "glob",
        "io",
        "requests",
        "ftplib",
        "smtplib",
        "webbrowser",
        "pty",
        "runpy",
        "code",
        "codeop",
    }
)

_BANNED_CALLS: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "input",
        "globals",
        "locals",
        "vars",
        "breakpoint",
        "help",
        "exit",
        "quit",
    }
)

_BANNED_DUNDERS: frozenset[str] = frozenset(
    {
        "__class__",
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__loader__",
        "__spec__",
    }
)

_ENV_PASSTHROUGH_KEYS: tuple[str, ...] = (
    "PATH",
    "SystemRoot",
    "WINDIR",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
)

_POLL_INTERVAL_SEC: float = 0.02
_POSIX_NPROC_LIMIT: int = 64

NETWORK_BLOCK_SITECUSTOMIZE: str = '''"""受控运行网络阻断钩子（由 Python sitecustomize 自动加载）。"""

import socket as _socket_mod

_NETWORK_DISABLED_MSG = "受控运行禁用网络访问（controlled_run network disabled）"


class _BlockedSocket(_socket_mod.socket):
    def __init__(self, *args, **kwargs):
        raise OSError(_NETWORK_DISABLED_MSG)


def _blocked_create_connection(*args, **kwargs):
    raise OSError(_NETWORK_DISABLED_MSG)


def _blocked_getaddrinfo(*args, **kwargs):
    raise OSError(_NETWORK_DISABLED_MSG)


_socket_mod.socket = _BlockedSocket
_socket_mod.create_connection = _blocked_create_connection
_socket_mod.getaddrinfo = _blocked_getaddrinfo
'''


def _validate_input_file_path(rel_path: str) -> None:
    if not rel_path or not rel_path.strip() or "\x00" in rel_path:
        raise ValueError(f"input_files 路径不能为空或包含非法字符：{rel_path!r}")
    if rel_path.startswith(("/", "\\")) or rel_path.endswith(("/", "\\")):
        raise ValueError(f"input_files 路径必须是相对文件路径且不得以路径分隔符开头或结尾：{rel_path!r}")
    if ".." in rel_path:
        raise ValueError(f"input_files 路径不得包含 '..'：{rel_path!r}")
    if ":" in rel_path:
        raise ValueError(f"input_files 路径不得包含盘符冒号 ':'：{rel_path!r}")
    if os.path.isabs(rel_path) or PurePosixPath(rel_path).is_absolute() or PureWindowsPath(rel_path).is_absolute():
        raise ValueError(f"input_files 路径必须是相对路径：{rel_path!r}")
    if not PurePosixPath(rel_path).parts:
        raise ValueError(f"input_files 路径无效：{rel_path!r}")
    if rel_path.lower().endswith(".py"):
        raise ValueError(f"input_files 路径不得以 .py 结尾：{rel_path!r}")


@dataclass(frozen=True)
class ControlledRunSpec:
    """受控脚本执行规格。"""

    code: str
    inputs: dict[str, Any] | None = None
    input_files: dict[str, str] | None = None
    timeout_sec: float = 120.0
    max_stdout_bytes: int = 1_000_000
    max_stderr_bytes: int = 100_000
    python_executable: str | None = None
    extra_env: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.timeout_sec) or self.timeout_sec <= 0.0:
            raise ValueError(f"timeout_sec 必须为大于 0 的有限数，实际收到 {self.timeout_sec!r}")
        if self.max_stdout_bytes <= 0:
            raise ValueError(f"max_stdout_bytes 必须大于 0，实际收到 {self.max_stdout_bytes!r}")
        if self.max_stderr_bytes <= 0:
            raise ValueError(f"max_stderr_bytes 必须大于 0，实际收到 {self.max_stderr_bytes!r}")

        if self.input_files is not None:
            for rel_path in self.input_files:
                _validate_input_file_path(rel_path)

        if self.extra_env is not None:
            for key in self.extra_env:
                if not key or not key.strip() or "=" in key or "\x00" in key:
                    raise ValueError(f"extra_env 键名非法（必须非空且不含 '='）：{key!r}")


@dataclass(frozen=True)
class ControlledRunResult:
    """受控脚本执行结果。"""

    status: str
    returncode: int | None
    stdout: str
    stderr: str
    duration_sec: float
    precheck_findings: tuple[str, ...]
    env_keys: tuple[str, ...]
    python_executable: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        """返回普通 dict（tuple 字段转为 list）。"""
        return {
            "status": self.status,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_sec": self.duration_sec,
            "precheck_findings": list(self.precheck_findings),
            "env_keys": list(self.env_keys),
            "python_executable": self.python_executable,
            "detail": self.detail,
        }


class _AstPrecheckVisitor(ast.NodeVisitor):
    """按源码顺序收集 AST 静态预检违规项。"""

    def __init__(self) -> None:
        self.findings: list[str] = []

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root = alias.name.split(".", 1)[0]
            if root in _BANNED_MODULES:
                self.findings.append(f"第 {node.lineno} 行：封禁模块导入：{root}")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module is not None:
            root = node.module.split(".", 1)[0]
            if root in _BANNED_MODULES:
                self.findings.append(f"第 {node.lineno} 行：封禁模块导入：{root}")
        else:
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _BANNED_MODULES:
                    self.findings.append(f"第 {node.lineno} 行：封禁模块导入：{root}")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name):
            if node.func.id in _BANNED_CALLS:
                self.findings.append(f"第 {node.lineno} 行：封禁函数调用：{node.func.id}")
            elif node.func.id == "open":
                self._check_open_call(node)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in _BANNED_DUNDERS:
            self.findings.append(f"第 {node.lineno} 行：封禁属性访问：{node.attr}")
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id in _BANNED_DUNDERS:
            self.findings.append(f"第 {node.lineno} 行：封禁属性访问：{node.id}")
        self.generic_visit(node)

    def _check_open_call(self, node: ast.Call) -> None:
        if not node.args:
            self.findings.append(f"第 {node.lineno} 行：open() 调用缺少首个字符串字面量路径参数")
            return

        first_arg = node.args[0]
        if not (isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str)):
            self.findings.append(f"第 {node.lineno} 行：open() 第一个参数必须是字符串字面量")
            return

        path_str = first_arg.value
        if not path_str:
            self.findings.append(f"第 {node.lineno} 行：open() 路径不能为空字符串")
        elif path_str.startswith(("/", "\\")):
            self.findings.append(f"第 {node.lineno} 行：open() 路径不得以 '/' 或 '\\' 开头：{path_str!r}")
        elif ".." in path_str:
            self.findings.append(f"第 {node.lineno} 行：open() 路径不得包含 '..'：{path_str!r}")
        elif ":" in path_str:
            self.findings.append(f"第 {node.lineno} 行：open() 路径不得包含盘符冒号 ':'：{path_str!r}")
        elif (
            os.path.isabs(path_str)
            or PurePosixPath(path_str).is_absolute()
            or PureWindowsPath(path_str).is_absolute()
        ):
            self.findings.append(f"第 {node.lineno} 行：open() 路径必须为相对路径：{path_str!r}")


def ast_precheck(code: str) -> tuple[str, ...]:
    """对脚本源码执行 AST 静态预检，返回问题清单（空 tuple 表示通过）。"""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        line_info = f"第 {exc.lineno} 行" if exc.lineno is not None else "未知行"
        return (f"语法错误（{line_info}）：{exc.msg}",)
    except ValueError as exc:
        return (f"语法错误（源码无法解析）：{exc}",)

    visitor = _AstPrecheckVisitor()
    visitor.visit(tree)
    return tuple(visitor.findings)


def _build_env(tmp_dir: Path, extra_env: dict[str, str] | None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in _ENV_PASSTHROUGH_KEYS:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(tmp_dir)
    if extra_env is not None:
        env.update(extra_env)
    return env


def _make_preexec_fn(timeout_sec: float) -> Callable[[], None] | None:
    if sys.platform == "win32" or os.name != "posix":
        return None

    cpu_limit = math.ceil(timeout_sec) + 5
    nproc_limit = _POSIX_NPROC_LIMIT

    def _apply_posix_limits() -> None:
        for res_id, target in (
            (resource.RLIMIT_CPU, cpu_limit),
            (resource.RLIMIT_NPROC, nproc_limit),
        ):
            try:
                _, hard = resource.getrlimit(res_id)
                bounded = min(target, hard) if hard != resource.RLIM_INFINITY and hard >= 0 else target
                resource.setrlimit(res_id, (bounded, bounded))
            except (OSError, ValueError):
                pass

    return _apply_posix_limits


def _read_truncated_utf8(path: Path, max_bytes: int) -> str:
    with path.open("rb") as fp:
        raw = fp.read(max_bytes)
    text = raw.decode("utf-8", errors="replace")
    if len(text.encode("utf-8")) <= max_bytes:
        return text

    lo = 0
    hi = len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(text[:mid].encode("utf-8")) <= max_bytes:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def run_controlled(spec: ControlledRunSpec) -> ControlledRunResult:
    """在受控子进程与隔离临时目录中执行计算脚本。"""
    python_exe = spec.python_executable if spec.python_executable is not None else sys.executable

    findings = ast_precheck(spec.code)
    if findings:
        return ControlledRunResult(
            status="rejected",
            returncode=None,
            stdout="",
            stderr="",
            duration_sec=0.0,
            precheck_findings=findings,
            env_keys=(),
            python_executable=python_exe,
            detail=f"AST 预检未通过（共 {len(findings)} 项问题），未执行。",
        )

    tmp_dir = Path(tempfile.mkdtemp(prefix="ple_controlled_run_"))
    try:
        script_path = tmp_dir / "script.py"
        inputs_path = tmp_dir / "inputs.json"
        sitecustomize_path = tmp_dir / "sitecustomize.py"
        stdout_path = tmp_dir / ".controlled_stdout.bin"
        stderr_path = tmp_dir / ".controlled_stderr.bin"

        script_path.write_text(spec.code, encoding="utf-8")
        inputs_payload: dict[str, Any] = spec.inputs if spec.inputs is not None else {}
        inputs_path.write_text(json.dumps(inputs_payload, ensure_ascii=False), encoding="utf-8")
        sitecustomize_path.write_text(NETWORK_BLOCK_SITECUSTOMIZE, encoding="utf-8")

        if spec.input_files is not None:
            resolved_root = tmp_dir.resolve()
            for rel_path, content in spec.input_files.items():
                target = (tmp_dir / rel_path).resolve()
                if resolved_root not in target.parents:
                    raise ValueError(f"input_files 路径越界：{rel_path!r}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")

        env = _build_env(tmp_dir, spec.extra_env)
        env_keys = tuple(sorted(env.keys()))
        preexec_fn = _make_preexec_fn(spec.timeout_sec)

        start = time.monotonic()
        deadline = start + spec.timeout_sec
        timed_out = False
        limit_exceeded: str | None = None

        with stdout_path.open("wb") as stdout_fp, stderr_path.open("wb") as stderr_fp:
            try:
                proc = subprocess.Popen(
                    [python_exe, str(script_path)],
                    cwd=str(tmp_dir),
                    env=env,
                    stdout=stdout_fp,
                    stderr=stderr_fp,
                    shell=False,
                    preexec_fn=preexec_fn,
                )
            except OSError as exc:
                duration_sec = time.monotonic() - start
                return ControlledRunResult(
                    status="error",
                    returncode=None,
                    stdout="",
                    stderr="",
                    duration_sec=duration_sec,
                    precheck_findings=(),
                    env_keys=env_keys,
                    python_executable=python_exe,
                    detail=f"子进程启动失败：{exc}",
                )

            stdout_fd = stdout_fp.fileno()
            stderr_fd = stderr_fp.fileno()

            while True:
                rc = proc.poll()

                if os.fstat(stdout_fd).st_size > spec.max_stdout_bytes:
                    limit_exceeded = "stdout"
                    if rc is None:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    break

                if os.fstat(stderr_fd).st_size > spec.max_stderr_bytes:
                    limit_exceeded = "stderr"
                    if rc is None:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    break

                if rc is not None:
                    break

                now = time.monotonic()
                if now >= deadline:
                    timed_out = True
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    break

                remaining = deadline - now
                time.sleep(min(_POLL_INTERVAL_SEC, remaining))

            returncode = proc.wait()

        duration_sec = time.monotonic() - start
        stdout_text = _read_truncated_utf8(stdout_path, spec.max_stdout_bytes)
        stderr_text = _read_truncated_utf8(stderr_path, spec.max_stderr_bytes)

        if timed_out:
            status = "timeout"
            detail = f"超时被终止（上限 {spec.timeout_sec:g} 秒）。"
        elif limit_exceeded == "stdout":
            status = "output_limit"
            detail = f"stdout 超过上限（{spec.max_stdout_bytes} 字节）被终止。"
        elif limit_exceeded == "stderr":
            status = "output_limit"
            detail = f"stderr 超过上限（{spec.max_stderr_bytes} 字节）被终止。"
        elif returncode == 0:
            status = "ok"
            detail = "正常完成。"
        else:
            status = "error"
            detail = f"退出码 {returncode}。"

        return ControlledRunResult(
            status=status,
            returncode=returncode,
            stdout=stdout_text,
            stderr=stderr_text,
            duration_sec=duration_sec,
            precheck_findings=(),
            env_keys=env_keys,
            python_executable=python_exe,
            detail=detail,
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
