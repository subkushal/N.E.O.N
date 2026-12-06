import json
import os
import subprocess
import threading
from difflib import get_close_matches
from pathlib import Path

from neon.paths import CONFIG_DIR

# Built-in Windows apps
SYSTEM_APPS = {
    "notepad": ("exe", "notepad.exe"),
    "calculator": ("exe", "calc.exe"),
    "file explorer": ("exe", "explorer.exe"),
    "explorer": ("exe", "explorer.exe"),
    "paint": ("exe", "mspaint.exe"),
    "command prompt": ("exe", "cmd.exe"),
    "cmd": ("exe", "cmd.exe"),
    "powershell": ("exe", "powershell.exe"),
    "task manager": ("exe", "taskmgr.exe"),
    "settings": ("uri", "ms-settings:"),
}


def load_aliases():
    """Load custom app nicknames from config/apps.json if it exists."""
    config_path = CONFIG_DIR / "apps.json"
    if not config_path.is_file():
        return {}

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {k.lower().strip(): v.strip() for k, v in data.items()}
    except (json.JSONDecodeError, OSError) as e:
        print(f"Warning: Could not read apps.json ({e})")
        return {}


def scan_start_menu():
    """Scan Windows Start Menu folders for .lnk app shortcuts."""
    apps = {}
    roots = [
        os.environ.get("APPDATA"),
        os.environ.get("PROGRAMDATA"),
    ]

    for root in roots:
        if not root:
            continue
        programs_dir = Path(root) / "Microsoft/Windows/Start Menu/Programs"
        try:
            if not programs_dir.is_dir():
                continue

            for shortcut in programs_dir.rglob("*.lnk"):
                name = shortcut.stem.lower().strip()
                if any(skip in name for skip in ("uninstall", "readme", "help", "manual")):
                    continue
                apps[name] = ("file", str(shortcut))
        except OSError as e:
            print(f"Warning: Could not scan Start Menu ({e})")

    return apps


def scan_store_apps():
    """Discover Microsoft Store / UWP apps (e.g., WhatsApp, Photos, Clock) via Get-StartApps."""
    apps = {}
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return apps

        data = json.loads(result.stdout)
        if isinstance(data, dict):
            data = [data]

        for item in data:
            name = (item.get("Name") or "").lower().strip()
            app_id = (item.get("AppID") or "").strip()
            if not name or not app_id:
                continue
            if any(skip in name for skip in ("uninstall", "readme", "help", "manual")):
                continue
            apps[name] = ("uwp", app_id)

    except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as e:
        print(f"Warning: Could not scan Microsoft Store apps ({e})")

    return apps


# Start with built-in system apps immediately; scan Store & Start Menu in background
_apps_lock = threading.Lock()
_index_ready = threading.Event()
INSTALLED_APPS = dict(SYSTEM_APPS)
ALIASES = load_aliases()


def refresh_apps():
    """Scan Store apps, Start Menu shortcuts, and config/apps.json."""
    global ALIASES
    merged = {}
    merged.update(scan_store_apps())
    merged.update(scan_start_menu())
    merged.update(SYSTEM_APPS)
    aliases = load_aliases()

    with _apps_lock:
        INSTALLED_APPS.clear()
        INSTALLED_APPS.update(merged)
        ALIASES = aliases
    _index_ready.set()


threading.Thread(target=refresh_apps, daemon=True).start()


def _launch_target(kind, target, display_name):
    try:
        if kind == "exe":
            subprocess.Popen([target])
        elif kind == "uwp":
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target}"])
        else:
            os.startfile(target)
        return f"Opening {display_name}."
    except OSError:
        return f"I found {display_name}, but couldn't launch it."


def _find_app_match(query, apps_snapshot):
    """Return (display_name, kind, target) for exact, substring, or fuzzy match."""
    if query in apps_snapshot:
        kind, target = apps_snapshot[query]
        return query.title(), kind, target

    all_names = list(apps_snapshot.keys())
    substring_matches = [name for name in all_names if query in name]
    if substring_matches:
        best = min(substring_matches, key=len)
        kind, target = apps_snapshot[best]
        return best.title(), kind, target

    close = get_close_matches(query, all_names, n=1, cutoff=0.65)
    if close:
        best = close[0]
        kind, target = apps_snapshot[best]
        return best.title(), kind, target

    return None


def open_app(spoken_name):
    """Find and launch any installed Windows or Microsoft Store app by voice name."""
    query = spoken_name.lower().strip()
    for prefix in ("the ", "my ", "app "):
        if query.startswith(prefix):
            query = query[len(prefix):].strip()

    if not query:
        return "Please tell me which app to open."

    with _apps_lock:
        aliases = dict(ALIASES)
        snapshot = dict(INSTALLED_APPS)

    # 1. Resolve custom nickname from apps.json if present
    if query in aliases:
        target = aliases[query]
        if Path(target).exists() or target.endswith(":"):
            return _launch_target("file", target, spoken_name)
        query = target.lower()

    match = _find_app_match(query, snapshot)
    if match is None and not _index_ready.is_set():
        # Background scan is still running—wait briefly for full app list
        _index_ready.wait(timeout=10.0)
        with _apps_lock:
            snapshot = dict(INSTALLED_APPS)
        match = _find_app_match(query, snapshot)

    if match is not None:
        display_name, kind, target = match
        return _launch_target(kind, target, display_name)

    return f"Sorry, I couldn't find an app called {spoken_name}."


if __name__ == "__main__":
    _index_ready.wait(timeout=15.0)
    with _apps_lock:
        names = sorted(INSTALLED_APPS.keys())
    print(f"Found {len(names)} total apps:")
    for name in names:
        print(" -", name)
