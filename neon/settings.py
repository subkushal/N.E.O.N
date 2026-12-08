import json
import threading

from neon.paths import CONFIG_DIR

SETTINGS_PATH = CONFIG_DIR / "settings.json"

PTT_KEY_MAP = {
    "right_ctrl": (0xA3, "Right Ctrl"),
    "left_ctrl": (0xA2, "Left Ctrl"),
    "ctrl": (0x11, "Ctrl"),
    "f8": (0x77, "F8"),
    "f9": (0x78, "F9"),
    "f10": (0x79, "F10"),
}

INPUT_MODES = {
    "both": (True, True, "Wake Word + PTT"),
    "ptt": (False, True, "Push-to-Talk Only"),
    "wake_word": (True, False, "Wake Word Only"),
    "continuous": (False, False, "Continuous Listening"),
}

DEFAULT_SETTINGS = {
    "input_mode": "both",
    "enable_follow_up": True,
    "follow_up_timeout": 4,
    "ptt_key": "right_ctrl",
    "voice": "af_sarah",
    "speech_speed": 1.05,
    "wake_mic_gain": 2.5,
    "ptt_mic_gain": 2.0,
    "speech_language": "en-IN",
    "stt_engine": "google_first",
    "whisper_model": "small",
    "mic_device": None,
}

_settings_lock = threading.Lock()


def load_settings() -> dict:
    """Load config/settings.json merged over DEFAULT_SETTINGS."""
    with _settings_lock:
        settings = dict(DEFAULT_SETTINGS)
        if not SETTINGS_PATH.is_file():
            return settings
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                settings.update(data)
        except (json.JSONDecodeError, OSError) as e:
            print(f"Warning: Could not read settings.json ({e})")
        return settings


def save_settings(updates: dict) -> dict:
    """Merge updates into config/settings.json and persist to disk."""
    with _settings_lock:
        current = dict(DEFAULT_SETTINGS)
        if SETTINGS_PATH.is_file():
            try:
                with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    current.update(data)
            except (json.JSONDecodeError, OSError):
                pass

        current.update(updates)
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2)
            f.write("\n")
        return current


def resolve_input_mode(mode: str):
    """Return (use_wake_word, enable_ptt, label) for an input_mode string."""
    key = (mode or "both").lower().strip()
    return INPUT_MODES.get(key, INPUT_MODES["both"])


def resolve_ptt_key(key_name=None):
    """Return (vk_code, label) for the configured Push-to-Talk key."""
    if key_name is None:
        key_name = load_settings().get("ptt_key", "right_ctrl")

    if isinstance(key_name, int):
        return key_name, f"Key {hex(key_name)}"

    normalized = str(key_name).lower().strip().replace(" ", "_")
    if normalized in PTT_KEY_MAP:
        return PTT_KEY_MAP[normalized]

    return PTT_KEY_MAP["right_ctrl"]


def resolve_input_device(pa, mic_device=None):
    """Resolve a configured microphone name/index to a PyAudio input device index, or None."""
    if mic_device is None:
        return None
    if isinstance(mic_device, int):
        return mic_device

    needle = str(mic_device).lower().strip()
    if not needle:
        return None
    if needle.isdigit():
        return int(needle)

    try:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if info.get("maxInputChannels", 0) > 0 and needle in (info.get("name") or "").lower():
                return i
    except Exception:
        pass
    return None
