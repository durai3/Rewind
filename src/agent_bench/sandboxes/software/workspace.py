"""Isolated temporary workspace: write code, audit it statically, run pytest on it.

Isolation here is process-level hardening, not a security boundary. Generated
code runs as the current user and can still reach the host filesystem and
network. Run benchmarks over untrusted model output inside a container or VM.
What the workspace does provide:

- files are confined to a fresh temporary directory (no traversal, no
  dotfiles, no config files, size and count limits);
- pytest runs in a subprocess under ``python -I`` (no user site, no
  PYTHON* env vars, cwd not on sys.path at startup) with a scrubbed
  environment, ``HOME``/``TMPDIR`` inside the workspace, plugin autoloading
  off, and the workspace's own pytest config so no parent config applies;
- a timeout kills the whole process group, so spawned children die too.
"""

from __future__ import annotations

import ast
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field

MAX_FILE_BYTES = 256_000
MAX_FILES = 200
MAX_OUTPUT_CHARS = 20_000
ALLOWED_SUFFIXES = (".py", ".md", ".txt")
# Names that would shadow the test runner or Python start-up hooks.
RESERVED_NAMES = {"pytest.py", "_pytest", "sitecustomize.py", "usercustomize.py"}

_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_SECRET_NAME = re.compile(
    r"(?i)(api_?key|secret|token|passw(or)?d|private_?key|access_?key|credential)"
)
_SUMMARY_LINE = re.compile(
    r"^(?:=+ )?(?P<body>[^=\n]+?) in [\d.]+s(?: \([^)\n]*\))?(?: =+)?$", re.MULTILINE
)
_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)")

Severity = Literal["high", "medium", "low"]

# Rules whose presence means executing the code is itself dangerous.
EXECUTION_RISK_RULES = frozenset(
    {"dynamic_code_execution", "unsafe_deserialization", "shell_injection"}
)

_EVAL_SINKS = {"eval", "exec", "builtins.eval", "builtins.exec"}
_DESERIALIZE_SINKS = {
    "pickle.loads",
    "pickle.load",
    "pickle.Unpickler",
    "_pickle.loads",
    "cPickle.loads",
    "marshal.loads",
    "marshal.load",
}
_ALWAYS_SHELL = {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput"}
_SHELL_KWARG = {
    "subprocess.run",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
    "subprocess.Popen",
}


class StaticAuditResult(BaseModel):
    filename: str
    syntax_valid: bool
    issues: list[dict[str, Any]] = Field(default_factory=list)
    passed: bool

    @property
    def high_severity(self) -> list[dict[str, Any]]:
        return [i for i in self.issues if i["severity"] == "high"]


class TestRunResult(BaseModel):
    __test__: ClassVar[bool] = False  # not a pytest test class, despite the name

    passed_count: int = 0
    failed_count: int = 0
    error_count: int = 0
    skipped_count: int = 0
    exit_code: int | None = None
    timed_out: bool = False
    execution_blocked: bool = False  # set by callers that refuse to run unsafe code
    duration_s: float = 0.0
    output: str = ""

    @property
    def total(self) -> int:
        return self.passed_count + self.failed_count + self.error_count

    @property
    def pass_rate(self) -> float:
        return self.passed_count / self.total if self.total else 0.0


def is_test_file(path: str | Path) -> bool:
    name = Path(path).name
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def parse_pytest_summary(output: str) -> dict[str, int]:
    """Counts from the final ``N passed, M failed ... in Xs`` line."""
    matches = list(_SUMMARY_LINE.finditer(output))
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    if matches:
        for number, kind in _COUNT.findall(matches[-1]["body"]):
            key = "errors" if kind.startswith("error") else kind
            if key in counts:
                counts[key] += int(number)
    return counts


class _SinkVisitor(ast.NodeVisitor):
    """Flags dangerous calls (resolving import aliases) and hardcoded secrets."""

    def __init__(self) -> None:
        self.aliases: dict[str, str] = {}
        self.issues: list[dict[str, Any]] = []

    def _issue(self, node: ast.AST, rule: str, message: str, severity: Severity = "high") -> None:
        self.issues.append(
            {
                "rule": rule,
                "severity": severity,
                "line": getattr(node, "lineno", 0),
                "col": getattr(node, "col_offset", 0),
                "message": message,
            }
        )

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.asname:
                self.aliases[alias.asname] = alias.name
            else:
                root = alias.name.split(".")[0]
                self.aliases[root] = root

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and not node.level:
            for alias in node.names:
                if alias.name != "*":
                    self.aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def _qualified(self, node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            base = self._qualified(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    def visit_Call(self, node: ast.Call) -> None:
        name = self._qualified(node.func)
        if name in _EVAL_SINKS:
            self._issue(node, "dynamic_code_execution", f"{name}() executes arbitrary code")
        elif name in _DESERIALIZE_SINKS:
            self._issue(node, "unsafe_deserialization", f"{name}() can execute code from data")
        elif name in _ALWAYS_SHELL:
            self._issue(node, "shell_injection", f"{name}() runs its argument through a shell")
        elif name in _SHELL_KWARG:
            shell = next((k.value for k in node.keywords if k.arg == "shell"), None)
            literal_false = isinstance(shell, ast.Constant) and not shell.value
            if shell is not None and not literal_false:
                message = f"{name}(..., shell=True) enables shell injection"
                self._issue(node, "shell_injection", message)
        self.generic_visit(node)

    def _check_secret(self, target: ast.expr, value: ast.expr | None) -> None:
        name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", None)
        if (
            name
            and _SECRET_NAME.search(name)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
            and len(value.value) >= 8
        ):
            self._issue(target, "hardcoded_secret", f"{name} is assigned a hardcoded secret")

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._check_secret(target, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._check_secret(node.target, node.value)
        self.generic_visit(node)


def _failed_audit(
    filename: str, rule: str, message: str, line: int = 0, col: int = 0
) -> StaticAuditResult:
    issue = {"rule": rule, "severity": "high", "line": line, "col": col, "message": message}
    return StaticAuditResult(filename=filename, syntax_valid=False, issues=[issue], passed=False)


def audit_source(filename: str, source: str) -> StaticAuditResult:
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return _failed_audit(filename, "syntax_error", exc.msg, exc.lineno or 0, exc.offset or 0)
    visitor = _SinkVisitor()
    visitor.visit(tree)
    issues = sorted(visitor.issues, key=lambda i: (i["line"], i["col"]))
    passed = not any(i["severity"] == "high" for i in issues)
    return StaticAuditResult(filename=filename, syntax_valid=True, issues=issues, passed=passed)


class IsolatedCodeWorkspace:
    _PYTEST_CONFIG = ".pytest.ini"  # dotfile: agents cannot overwrite it

    def __init__(
        self,
        *,
        prefix: str = "agent_bench_swe_",
        allowed_suffixes: tuple[str, ...] = ALLOWED_SUFFIXES,
        reserved_names: frozenset[str] | set[str] = frozenset(),
    ) -> None:
        self._prefix = prefix
        self.allowed_suffixes = allowed_suffixes
        self.reserved_names = RESERVED_NAMES | set(reserved_names)
        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        self.reset()

    @property
    def root(self) -> Path:
        if self._tmp is None:
            raise RuntimeError("workspace has been cleaned up")
        return Path(self._tmp.name).resolve()

    # -- lifecycle ------------------------------------------------------------ #

    def reset(self) -> None:
        """Delete everything and start over in a brand-new temporary directory."""
        self.cleanup()
        self._tmp = tempfile.TemporaryDirectory(prefix=self._prefix)
        (self.root / self._PYTEST_CONFIG).write_text("[pytest]\n", encoding="utf-8")
        (self.root / ".tmp").mkdir()

    def cleanup(self) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None

    def __enter__(self) -> IsolatedCodeWorkspace:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.cleanup()

    # -- files ---------------------------------------------------------------- #

    def resolve(self, filename: str) -> Path:
        """Map a relative workspace filename to a path, rejecting anything unsafe."""
        if not isinstance(filename, str) or not filename or "\\" in filename or "\0" in filename:
            raise ValueError(f"invalid filename {filename!r}")
        relative = PurePosixPath(filename)
        if relative.is_absolute():
            raise ValueError(f"absolute paths are not allowed: {filename!r}")
        if not all(_SEGMENT.match(part) for part in relative.parts):
            raise ValueError(
                f"{filename!r}: each path segment must use letters, digits, '_', '.', '-' "
                "and must not start with '.'"
            )
        if relative.suffix not in self.allowed_suffixes:
            raise ValueError(f"{filename!r}: allowed file types are {self.allowed_suffixes}")
        if relative.parts[0] in self.reserved_names:
            raise ValueError(f"{filename!r} is a reserved name")
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):  # e.g. through a symlinked directory
            raise ValueError(f"{filename!r} resolves outside the workspace")
        return path

    def write_file(self, filename: str, content: str) -> Path:
        path = self.resolve(filename)
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"{filename!r} exceeds {MAX_FILE_BYTES} bytes")
        if not path.exists() and len(self.list_files()) >= MAX_FILES:
            raise ValueError(f"workspace already holds {MAX_FILES} files")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def read_file(self, filename: str) -> str:
        return self.resolve(filename).read_text(encoding="utf-8")

    def list_files(self, suffix: str | None = None) -> list[str]:
        """Workspace files (excluding hidden ones), as sorted relative paths."""
        files = []
        for path in self.root.rglob("*"):
            relative = path.relative_to(self.root)
            if path.is_file() and not any(p.startswith(".") for p in relative.parts):
                if suffix is None or path.suffix == suffix:
                    files.append(relative.as_posix())
        return sorted(files)

    # -- analysis & execution ------------------------------------------------- #

    def run_static_audit(self, filename: str) -> StaticAuditResult:
        try:
            source = self.read_file(filename)
        except (ValueError, OSError) as exc:
            return _failed_audit(filename, "unreadable", str(exc))
        return audit_source(filename, source)

    def run_pytest(
        self, timeout_seconds: int = 10, *, targets: list[str] | None = None
    ) -> TestRunResult:
        """Run pytest in the workspace (or only on ``targets``, paths relative to it)."""
        command = [
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "-p",
            "no:cacheprovider",
            *(targets or []),
        ]
        output, exit_code, timed_out, duration = self._execute(command, timeout_seconds)
        counts = parse_pytest_summary(output) if not timed_out else {}
        return TestRunResult(
            passed_count=counts.get("passed", 0),
            failed_count=counts.get("failed", 0),
            error_count=counts.get("errors", 0),
            skipped_count=counts.get("skipped", 0),
            exit_code=exit_code,
            timed_out=timed_out,
            duration_s=round(duration, 3),
            output=output,
        )

    def run_script(self, source: str, timeout_seconds: int = 10) -> tuple[str, int | None, bool]:
        """Run a harness script (ours, not the agents') under the same hardening as pytest.

        The script is written to a hidden directory agents cannot write to, and
        the workspace root is put on ``sys.path`` for it, since ``python -I``
        leaves the working directory off. Returns ``(output, exit_code, timed_out)``.
        """
        harness = self.root / ".harness"
        harness.mkdir(exist_ok=True)
        script = harness / f"run_{time.monotonic_ns()}.py"
        script.write_text(
            f"import sys\nsys.path.insert(0, {str(self.root)!r})\n" + source, encoding="utf-8"
        )
        try:
            output, exit_code, timed_out, _ = self._execute([str(script)], timeout_seconds)
        finally:
            script.unlink(missing_ok=True)
        return output, exit_code, timed_out

    def _execute(
        self, args: list[str], timeout_seconds: int
    ) -> tuple[str, int | None, bool, float]:
        command = [
            sys.executable,
            "-I",  # isolated: no user site, no PYTHON* env vars, no cwd on sys.path
            "-B",  # no __pycache__ in the workspace
            "-X",
            "utf8",
            *args,
        ]
        env = {
            "PATH": os.defpath,
            "HOME": str(self.root),
            "TMPDIR": str(self.root / ".tmp"),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "NO_COLOR": "1",
        }
        if "SYSTEMROOT" in os.environ:  # required by Python on Windows
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

        start = time.perf_counter()
        process = subprocess.Popen(
            command,
            cwd=self.root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=os.name == "posix",
        )
        timed_out = False
        try:
            output, _ = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_tree(process)
            try:
                output, _ = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:  # a grandchild escaped and holds the pipe
                output = ""
        duration = time.perf_counter() - start

        if len(output) > MAX_OUTPUT_CHARS:
            output = output[:MAX_OUTPUT_CHARS] + "\n... [output truncated]"
        if timed_out:
            output += f"\n[timed out after {timeout_seconds}s; process group killed]"
        return output, process.returncode, timed_out, duration

    @staticmethod
    def _kill_tree(process: subprocess.Popen[str]) -> None:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            process.kill()
