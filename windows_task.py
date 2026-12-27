"""Windows counterpart of the cron line: a Task Scheduler task that ticks every 10 minutes.

  python windows_task.py install [--lane N]     create or update the task (no admin rights needed)
  python windows_task.py uninstall [--lane N]
  python windows_task.py tick [--lane N]        what the task runs: one tick, output to logs/tick.log

The task runs only while you are logged on, because `gh` and `claude` need your login session.
"""
import argparse, os, subprocess, sys
from pathlib import Path

import compat

AP = Path(__file__).resolve().parent

INSTALL = """
$ErrorActionPreference = 'Stop'
$action = New-ScheduledTaskAction -Execute $env:AP_EXE -Argument $env:AP_ARGS -WorkingDirectory $env:AP_DIR
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 10)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $env:AP_TASK -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
"""
UNINSTALL = """
$ErrorActionPreference = 'Stop'
Unregister-ScheduledTask -TaskName $env:AP_TASK -Confirm:$false
"""


def powershell(script, **env):
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
                           "-Command", script], env={**os.environ, **env}).returncode


def tick(lane):
    """Run one tick unless the previous one still runs. The task starts this with pythonw (no console);
    the hidden console made here is inherited by git, gh and claude, so no window ever opens."""
    (AP / "logs").mkdir(exist_ok=True)
    with open(AP / ("lock" if lane == 1 else f"lock{lane}"), "w") as held:
        try:
            compat.lock(held, block=False)
        except BlockingIOError:
            return 0
        path = str(Path.home() / ".local" / "bin") + os.pathsep + os.environ.get("PATH", "")
        python = Path(sys.executable).with_name("python.exe")
        with open(AP / "logs" / "tick.log", "a") as out:
            return subprocess.run([str(python), "-X", "utf8", str(AP / "autopilot.py"), "--lane", str(lane)],
                                  cwd=AP, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                  env={**os.environ, "PATH": path},
                                  creationflags=subprocess.CREATE_NO_WINDOW).returncode


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("action", choices=["install", "uninstall", "tick"])
    p.add_argument("--lane", type=int, default=1)
    a = p.parse_args()
    if not compat.WINDOWS:
        raise SystemExit("Windows only: use the cron line in README.md")
    if a.action == "tick":
        return tick(a.lane)
    name = "claude-autopilot" + ("" if a.lane == 1 else f"-lane{a.lane}")
    if a.action == "uninstall":
        rc = powershell(UNINSTALL, AP_TASK=name)
    else:
        rc = powershell(INSTALL, AP_TASK=name, AP_DIR=str(AP),
                        AP_EXE=str(Path(sys.executable).with_name("pythonw.exe")),
                        AP_ARGS=f'"{AP / "windows_task.py"}" tick --lane {a.lane}')
    if rc == 0:
        print(f"task {name}: {a.action}ed")
    return rc


if __name__ == "__main__":
    sys.exit(main())
