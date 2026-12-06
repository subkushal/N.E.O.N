import ctypes
import os
import subprocess
import threading
import winsound
from datetime import datetime
from pathlib import Path

# Windows virtual key codes for volume & media
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3

PROCESS_MAP = {
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "vs code": "Code.exe",
    "visual studio code": "Code.exe",
    "code": "Code.exe",
    "notepad": "notepad.exe",
    "calculator": "CalculatorApp.exe",
    "calc": "CalculatorApp.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "spotify": "Spotify.exe",
    "discord": "Discord.exe",
    "word": "WINWORD.EXE",
    "excel": "EXCEL.EXE",
    "powerpoint": "POWERPNT.EXE",
    "paint": "mspaint.exe",
}

BLOCKED_PROCESSES = {
    "explorer.exe",
    "python.exe",
    "svchost.exe",
    "csrss.exe",
    "winlogon.exe",
    "system",
}

COMMON_FOLDERS = {
    "desktop": Path.home() / "Desktop",
    "downloads": Path.home() / "Downloads",
    "download": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "document": Path.home() / "Documents",
    "pictures": Path.home() / "Pictures",
    "music": Path.home() / "Music",
    "videos": Path.home() / "Videos",
}


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def _press_key(vk_code: int, times: int = 1):
    for _ in range(times):
        ctypes.windll.user32.keybd_event(vk_code, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk_code, 0, 2, 0)


def get_time() -> str:
    now = datetime.now().strftime("%I:%M %p").lstrip("0")
    return f"It's {now}."


def get_date() -> str:
    today = datetime.now().strftime("%A, %B %d, %Y")
    return f"Today is {today}."


def get_battery() -> str:
    status = _SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return "I couldn't read the battery status."

    percent = status.BatteryLifePercent
    if percent == 255:
        return "No battery detected."

    plugged = "and plugged in" if status.ACLineStatus == 1 else "and on battery"
    return f"Your battery is at {percent} percent {plugged}."


def control_volume(action: str) -> str:
    """Control system volume: 'up', 'down', or 'mute'."""
    action = action.lower().strip()
    if action in ("up", "increase", "louder"):
        _press_key(VK_VOLUME_UP, times=5)  # ~10% increase
        return "Volume up."
    elif action in ("down", "decrease", "quieter", "lower"):
        _press_key(VK_VOLUME_DOWN, times=5)  # ~10% decrease
        return "Volume down."
    elif action in ("mute", "unmute", "toggle mute"):
        _press_key(VK_VOLUME_MUTE, times=1)
        return "Toggled mute."
    return "Please specify volume up, down, or mute."


def control_media(action: str) -> str:
    """Control media playback: 'play', 'pause', 'next', or 'previous'."""
    action = action.lower().strip()
    if action in ("play", "pause", "play pause", "resume"):
        _press_key(VK_MEDIA_PLAY_PAUSE, times=1)
        return "Toggled media playback."
    elif action in ("next", "skip"):
        _press_key(VK_MEDIA_NEXT_TRACK, times=1)
        return "Skipping to the next track."
    elif action in ("previous", "prev", "back"):
        _press_key(VK_MEDIA_PREV_TRACK, times=1)
        return "Going to the previous track."
    return "Unknown media action."


def open_folder(folder_name: str) -> str:
    key = folder_name.lower().strip()
    folder = COMMON_FOLDERS.get(key)
    if folder and folder.is_dir():
        os.startfile(str(folder))
        return f"Opening your {folder.name} folder."
    return f"Sorry, I couldn't find a folder called {folder_name}."


def close_app(app_name: str) -> str:
    key = app_name.lower().strip()
    for prefix in ("the ", "my ", "app "):
        if key.startswith(prefix):
            key = key[len(prefix):].strip()

    if not key:
        return "Please tell me which app to close."

    # 1. Check known process aliases first (e.g., "vs code" -> "Code.exe")
    candidates = []
    if key in PROCESS_MAP:
        candidates.append(PROCESS_MAP[key])

    # 2. Also scan running processes for a partial match (catches "WhatsApp.Root.exe", etc.)
    compact_key = key.replace(" ", "")
    ps_list = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
    )
    if ps_list.returncode == 0:
        for line in ps_list.stdout.splitlines():
            if not line.strip():
                continue
            exe = line.split(",")[0].strip('"')
            if compact_key in exe.lower().replace(" ", "") and exe not in candidates:
                candidates.append(exe)

    if not candidates:
        candidates.append(f"{key}.exe")

    for exe_name in candidates:
        if exe_name.lower() in BLOCKED_PROCESSES:
            return f"I won't close {app_name} for safety."

        result = subprocess.run(
            ["taskkill", "/F", "/IM", exe_name],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return f"Closed {app_name}."

    return f"{app_name} doesn't appear to be running."


def take_screenshot() -> str:
    try:
        from PIL import ImageGrab
    except ImportError:
        return "Screenshots need Pillow installed. Run pip install pillow in your terminal."

    save_dir = Path.home() / "Pictures" / "Neon_Screenshots"
    save_dir.mkdir(parents=True, exist_ok=True)
    filename = f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    file_path = save_dir / filename

    img = ImageGrab.grab()
    img.save(file_path)
    return "Screenshot saved to your Pictures folder."


def lock_pc() -> str:
    ctypes.windll.user32.LockWorkStation()
    return "Locking your computer."


def set_volume(percent: int) -> str:
    """Set Windows master volume to an exact percentage (0-100)."""
    level = max(0, min(100, int(percent)))
    try:
        from ctypes import POINTER, cast
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        comtypes.CoInitialize()
        try:
            devices = AudioUtilities.GetSpeakers()
            if hasattr(devices, "EndpointVolume"):
                volume = devices.EndpointVolume
            else:
                interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                volume = cast(interface, POINTER(IAudioEndpointVolume))
            volume.SetMasterVolumeLevelScalar(level / 100.0, None)
        finally:
            comtypes.CoUninitialize()

        return f"Volume set to {level} percent."
    except Exception as e:
        print(f"Volume error: {e}")
        return "Sorry, I couldn't set the exact volume."


def set_brightness(percent: int) -> str:
    """Set laptop screen brightness to an exact percentage (0-100)."""
    level = max(0, min(100, int(percent)))
    try:
        import screen_brightness_control as sbc
        sbc.set_brightness(level)
        return f"Brightness set to {level} percent."
    except Exception as e:
        print(f"Brightness error: {e}")
        return "Sorry, I couldn't adjust the screen brightness."


def set_timer(seconds: int, label: str = "") -> str:
    """Start a background timer that chimes and speaks when finished."""
    seconds = int(seconds)
    if seconds <= 0:
        return "Please specify a timer duration greater than zero."

    label = label.strip()

    def _on_timer_done():
        from neon.core.tts import speak
        for _ in range(2):
            winsound.Beep(1000, 180)
        if label:
            speak(f"Reminder: {label}")
        else:
            speak("Time is up! Your timer has finished.")

    timer = threading.Timer(seconds, _on_timer_done)
    timer.daemon = True
    timer.start()

    if seconds >= 3600:
        mins = seconds // 60
        desc = f"{mins // 60} hour and {mins % 60} minute" if mins % 60 else f"{mins // 60} hour"
    elif seconds >= 60:
        mins, secs = divmod(seconds, 60)
        desc = f"{mins} minute and {secs} second" if secs else f"{mins} minute"
    else:
        desc = f"{seconds} second"

    if label:
        return f"Timer set for {desc} to {label}."
    return f"Timer set for {desc}."


def refresh_screen() -> str:
    """Press F5 to refresh the active window, browser, or Windows desktop."""
    import pyautogui
    pyautogui.press("f5")
    return "Refreshed."


def shutdown_pc() -> str:
    """Shut down Windows after a 5-second grace period."""
    subprocess.Popen(["shutdown", "/s", "/t", "5"])
    return "Shutting down your PC in 5 seconds."


def restart_pc() -> str:
    """Restart Windows after a 5-second grace period."""
    subprocess.Popen(["shutdown", "/r", "/t", "5"])
    return "Restarting your PC in 5 seconds."


def sleep_pc() -> str:
    """Put Windows to sleep."""
    subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
    return "Putting your PC to sleep."
