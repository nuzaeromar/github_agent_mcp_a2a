"""
tools/git_tools.py
Git command wrappers — invoked by the MCP server, not the LLM.
The LLM receives structured results; it never constructs shell commands.
"""
import re
import subprocess
from pathlib import Path
from typing import List, Tuple


def _run(cmd: List[str], cwd: str) -> Tuple[str, str, int]:
    result = subprocess.run(
        cmd, cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
    )
    return result.stdout, result.stderr, result.returncode


def is_git_repo(repo_path: str) -> bool:
    _, _, rc = _run(["git", "rev-parse", "--git-dir"], repo_path)
    return rc == 0


def get_current_branch(repo_path: str) -> str:
    stdout, _, rc = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo_path)
    return stdout.strip() if rc == 0 else "unknown"


def get_diff(repo_path: str, base: str = "main") -> str:
    stdout, _, rc = _run(["git", "diff", f"{base}...HEAD"], repo_path)
    if rc == 0 and stdout.strip():
        return stdout
    stdout, _, rc = _run(["git", "diff", "HEAD"], repo_path)
    if rc == 0 and stdout.strip():
        return stdout
    stdout, _, _ = _run(["git", "diff", "--cached"], repo_path)
    return stdout


def get_diff_range(repo_path: str, commit_range: str) -> str:
    stdout, stderr, rc = _run(["git", "diff", commit_range], repo_path)
    return stdout if rc == 0 else f"[Error: {stderr.strip()}]"


def get_changed_files(repo_path: str, base: str = "main") -> List[str]:
    stdout, _, rc = _run(["git", "diff", "--name-only", f"{base}...HEAD"], repo_path)
    if rc != 0 or not stdout.strip():
        stdout, _, _ = _run(["git", "diff", "--name-only", "HEAD"], repo_path)
    return [f.strip() for f in stdout.splitlines() if f.strip()]


def get_diff_stat(repo_path: str, base: str = "main") -> Tuple[int, int]:
    stdout, _, rc = _run(["git", "diff", "--shortstat", f"{base}...HEAD"], repo_path)
    if rc != 0 or not stdout.strip():
        stdout, _, _ = _run(["git", "diff", "--shortstat", "HEAD"], repo_path)
    insertions = deletions = 0
    m = re.search(r"(\d+) insertion", stdout)
    if m:
        insertions = int(m.group(1))
    m = re.search(r"(\d+) deletion", stdout)
    if m:
        deletions = int(m.group(1))
    return insertions, deletions


def get_recent_commits(repo_path: str, n: int = 5) -> str:
    stdout, _, rc = _run(["git", "log", f"-{n}", "--oneline"], repo_path)
    return stdout.strip() if rc == 0 else ""


def get_commit_range_files(repo_path: str, commit_range: str) -> List[str]:
    stdout, _, _ = _run(["git", "diff", "--name-only", commit_range], repo_path)
    return [f.strip() for f in stdout.splitlines() if f.strip()]


def read_file(repo_path: str, file_path: str, max_chars: int = 4000) -> str:
    full = Path(repo_path) / file_path
    try:
        text = full.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n... [truncated at {max_chars} chars]"
        return text
    except FileNotFoundError:
        return f"[File not found: {file_path}]"
    except Exception as e:
        return f"[Error reading {file_path}: {e}]"
