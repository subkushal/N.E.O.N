import os
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
PYTHONW = PROJECT_DIR / "venv" / "Scripts" / "pythonw.exe"
TRAY_SCRIPT = PROJECT_DIR / "tray_app.py"
STARTUP_DIR = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
SHORTCUT_PATH = STARTUP_DIR / "Neon.lnk"


def enable_startup():
    if not PYTHONW.is_file():
        print(f"Error: Could not find {PYTHONW}")
        return

    ps_script = (
        f'$ws = New-Object -ComObject WScript.Shell; '
        f'$s = $ws.CreateShortcut("{SHORTCUT_PATH}"); '
        f'$s.TargetPath = "{PYTHONW}"; '
        f'$s.Arguments = \'"{TRAY_SCRIPT}"\'; '
        f'$s.WorkingDirectory = "{PROJECT_DIR}"; '
        f'$s.Description = "Neon Personal AI Assistant"; '
        f'$s.Save()'
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], check=True)
    print(f"Auto-start enabled! Shortcut created at:\n{SHORTCUT_PATH}")


def disable_startup():
    if SHORTCUT_PATH.exists():
        SHORTCUT_PATH.unlink()
        print("Auto-start disabled (removed Startup shortcut).")
    else:
        print("Neon is not currently in Windows Startup.")


if __name__ == "__main__":
    if "--remove" in sys.argv:
        disable_startup()
    else:
        enable_startup()