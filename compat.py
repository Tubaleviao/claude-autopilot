"""The few places where Windows and Linux/macOS differ: file locks, UTF-8, process trees, program lookup."""
import os, shutil, subprocess, sys, time

WINDOWS = os.name == "nt"

if WINDOWS:
    import msvcrt
else:
    import fcntl


def lock(f, block=True):
    """Exclusive lock on the open file f, held until it is closed. BlockingIOError if taken and not block."""
    if not WINDOWS:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        return
    while True:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except PermissionError as e:  # held by another handle
            if not block:
                raise BlockingIOError(e.errno, "locked") from e
        time.sleep(0.2)


def replace(src, dst):
    """os.replace; on Windows it fails while another process has dst open for reading, so retry for a while."""
    for left in range(50 if WINDOWS else 0, -1, -1):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not left:
                raise
            time.sleep(0.1)


def exe(name):
    """Program to start for name. Windows starts only .exe by bare name, not npm.cmd and the like."""
    return (shutil.which(name) or name) if WINDOWS else name


def run(cmd, timeout, **kw):
    """subprocess.run, but on Windows a timeout ends the whole process tree: children left alive would
    keep files in the worktree open, and open files cannot be deleted there."""
    if not WINDOWS:
        return subprocess.run(cmd, timeout=timeout, **kw)
    data = kw.pop("input", None)
    if data is not None:
        kw["stdin"] = subprocess.PIPE
    if kw.pop("capture_output", False):
        kw["stdout"] = kw["stderr"] = subprocess.PIPE
    with subprocess.Popen([exe(cmd[0]), *cmd[1:]], **kw) as p:
        try:
            out, err = p.communicate(data, timeout=timeout)
        except BaseException:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
            p.kill()
            raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def ensure_utf8():
    """Restart a script in UTF-8 mode on Windows (the default only from Python 3.15). Call it first."""
    if WINDOWS and not sys.flags.utf8_mode:
        raise SystemExit(subprocess.call([sys.executable, "-X", "utf8", *sys.argv]))
