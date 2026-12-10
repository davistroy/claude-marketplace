"""TEMPORARY (plan v15 8.2): how taskkill /T meets a git hook's process tree on Windows."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins/personal-plugin/tools/document-repo/src"))
from document_repo import gitrun  # noqa: E402

PS = (
    "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(git|sh|bash|sleep)' } | "
    "Select-Object ProcessId,ParentProcessId,Name,CommandLine | Format-Table -AutoSize -Wrap | "
    "Out-String -Width 300"
)


def ps(label):
    print(f"--- {label}", flush=True)
    out = subprocess.run(["powershell", "-NoProfile", "-Command", PS], capture_output=True, text=True)
    print(out.stdout, out.stderr, flush=True)


tmp = Path(tempfile.mkdtemp())
repo = tmp / "repo"
repo.mkdir()
env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}
subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
hook = repo / ".git" / "hooks" / "pre-commit"
pidfile = tmp / "child.pid"
hook.write_bytes(
    f"#!/bin/sh\nsleep 61 &\necho $! $(cat /proc/$!/winpid) > '{pidfile.as_posix()}'\nsleep 62\n".encode()
)
ps("before")
argv = ["git", "-c", "user.name=t", "-c", "user.email=t@e", "-C", str(repo), "commit", "--allow-empty", "-m", "x"]
proc = gitrun._popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
print("git pid", proc.pid, flush=True)
time.sleep(3)
print("pidfile:", pidfile.read_text() if pidfile.exists() else None, flush=True)
ps("running")
done = subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, text=True)
print("taskkill rc", done.returncode, "\nOUT", done.stdout, "\nERR", done.stderr, flush=True)
time.sleep(1)
ps("after taskkill")
print("git poll", proc.poll(), flush=True)
started = time.monotonic()
try:
    proc.communicate(timeout=5)
except subprocess.TimeoutExpired:
    print("communicate timed out (pipes held)", flush=True)
print("communicate took", round(time.monotonic() - started, 1), flush=True)
