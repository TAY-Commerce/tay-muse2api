"""Child processes that can never outlive the hub, and can be stopped with everything they started."""
from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

NO_WINDOW = subprocess.CREATE_NO_WINDOW
BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
_job = None
_SYSTEM_ENV = {"SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE",
               "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
               "USERNAME", "USERDOMAIN", "COMPUTERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS"}


def bind_children_to_this_process() -> None:
    """Put the hub in a Windows job object: when it dies, for any reason, so do gflow and voice workers."""
    global _job
    import win32api
    import win32job
    _job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(_job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] |= (win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                                                   | win32job.JOB_OBJECT_LIMIT_BREAKAWAY_OK)
    win32job.SetInformationJobObject(_job, win32job.JobObjectExtendedLimitInformation, info)
    win32job.AssignProcessToJobObject(_job, win32api.GetCurrentProcess())


def small_env(**extra) -> dict:
    """Only what Windows programs need, so project .env values loaded elsewhere never leak into a tool."""
    return {k: v for k, v in os.environ.items() if k.upper() in _SYSTEM_ENV} | {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"} | extra


class Stopped(Exception):
    pass


class Running:
    """Registry of live children by job id, so cancel can stop the whole tree."""

    def __init__(self):
        self.lock, self.procs, self.stopped = threading.Lock(), {}, set()

    def run(self, job_id: str, cmd: list, cwd: Path, env: dict, timeout: float, log: Path) -> tuple[int, str]:
        with log.open("ab") as err:
            p = subprocess.Popen([str(c) for c in cmd], cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=err, creationflags=NO_WINDOW)
            with self.lock:
                self.procs[job_id] = p
            try:
                out, _ = p.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                kill_tree(p.pid)
                p.communicate()
                raise
            finally:
                with self.lock:
                    self.procs.pop(job_id, None)
                    stopped = job_id in self.stopped
                    self.stopped.discard(job_id)
        text = out.decode("utf-8", "replace")
        if stopped:
            raise Stopped()
        return p.returncode, text

    def stop(self, job_id: str) -> bool:
        with self.lock:
            p = self.procs.get(job_id)
            if p is None:
                return False
            self.stopped.add(job_id)
        kill_tree(p.pid)
        return True


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)


running = Running()
