import ctypes
import io
import json
import os
import re
import time
from difflib import SequenceMatcher, get_close_matches

import pyautogui
from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import ImageGrab

from neon.paths import CONFIG_DIR, ENV_PATH
from neon.tools.app_launcher import open_app

load_dotenv(ENV_PATH, override=True)

pyautogui.FAILSAFE = False

AUTO_SEND = True
COLD_START_TIMEOUT = 90.0  # Max seconds to wait for a slow WhatsApp cold start (>1 min)
COLD_START_WAIT = 5.0      # Fallback wait if UI Automation isn't installed
VISION_MODELS = ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
_last_chat_contact = None
_last_chat_time = 0.0
_last_passive_cache_time = 0.0
_WHATSAPP_CACHE_PATH = CONFIG_DIR / "whatsapp_cache.json"
_MAX_CACHED_CONTACTS = 300

_SIDEBAR_NOISE_EXACT = {
    "chats",
    "chat filters",
    "all",
    "unread",
    "favourites",
    "favorites",
    "groups",
    "archived",
    "pinned",
    "muted",
    "draft",
    "typing...",
    "recording audio...",
    "voice call",
    "video call",
    "missed voice call",
    "missed video call",
    "photo",
    "video",
    "sticker",
    "gif",
    "audio",
    "document",
    "contact card",
    "yesterday",
    "today",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
    "ok",
    "okay",
    "reacted",
}


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def _phonetic_word(word: str) -> str:
    """Convert a single word to an Indian-English-friendly phonetic skeleton."""
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return ""

    # Preserve 'ch' before c->k mapping
    w = w.replace("ch", "@")
    for src, dst in (
        ("ph", "f"),
        ("bh", "b"),
        ("dh", "d"),
        ("gh", "g"),
        ("kh", "k"),
        ("th", "t"),
        ("sh", "s"),
        ("zh", "j"),
        ("ck", "k"),
        ("qu", "kw"),
    ):
        w = w.replace(src, dst)

    w = re.sub(r"c([eiy])", r"s\1", w)
    w = re.sub(r"g([eiy])", r"j\1", w)
    w = w.replace("c", "k").replace("q", "k").replace("w", "v").replace("z", "s")
    w = w.replace("@", "c")

    for src, dst in (
        ("au", "o"),
        ("ou", "o"),
        ("ow", "o"),
        ("oo", "o"),
        ("ee", "i"),
        ("ea", "i"),
        ("ei", "i"),
        ("ai", "i"),
        ("ay", "i"),
    ):
        w = w.replace(src, dst)

    w = re.sub(r"(.)\1+", r"\1", w)
    if len(w) > 1:
        w = w[0] + re.sub(r"[aeiou]", "", w[1:])
        w = re.sub(r"(.)\1+", r"\1", w)
    return w


def _phonetic_key(name: str) -> str:
    """Return space-joined phonetic skeleton for a contact name."""
    parts = [_phonetic_word(p) for p in re.split(r"\s+", name.strip()) if p]
    return " ".join(p for p in parts if p)


def _load_cached_contacts() -> list[str]:
    """Load auto-synced WhatsApp chat names from config/whatsapp_cache.json."""
    if not _WHATSAPP_CACHE_PATH.is_file():
        return []
    try:
        with open(_WHATSAPP_CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [str(item).strip() for item in data if str(item).strip()]
    except (json.JSONDecodeError, OSError):
        pass
    return []


def _save_cached_contacts(names: list[str]) -> list[str]:
    """Merge new contact names into config/whatsapp_cache.json cleanly."""
    existing = _load_cached_contacts()
    merged = []
    seen = set()

    for raw in existing + list(names):
        clean = str(raw).strip()
        key = clean.lower()
        if clean and key not in seen:
            seen.add(key)
            merged.append(clean)
            if len(merged) >= _MAX_CACHED_CONTACTS:
                break

    try:
        _WHATSAPP_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_WHATSAPP_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(merged, f, indent=2)
            f.write("\n")
    except OSError:
        pass
    return merged


def _resolve_contact(name: str) -> str:
    """Resolve spoken contact names using aliases, cached WhatsApp chats, fuzzy & phonetic match."""
    cleaned = name.strip()
    if not cleaned:
        return cleaned

    lookup = {}
    config_path = CONFIG_DIR / "contacts.json"
    if config_path.is_file():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                aliases = json.load(f)
            lookup = {k.lower().strip(): v.strip() for k, v in aliases.items()}
        except (json.JSONDecodeError, OSError):
            lookup = {}

    cached = _load_cached_contacts()
    cached_lookup = {}
    for c in cached:
        c_low = c.lower()
        cached_lookup[c_low] = c
        if c_low.startswith("the "):
            cached_lookup.setdefault(c_low[4:].strip(), c)

    lower = cleaned.lower()
    if lower in lookup:
        return lookup[lower]
    if lower in cached_lookup:
        return cached_lookup[lower]

    base = re.sub(r"(?:'s|’s)$", "", lower).strip()
    if base in lookup:
        return lookup[base]
    if base in cached_lookup:
        return cached_lookup[base]

    # Spelling similarity against aliases, then synced WhatsApp chat names
    if lookup:
        close = get_close_matches(base, list(lookup.keys()), n=1, cutoff=0.78)
        if close:
            return lookup[close[0]]

    if cached_lookup:
        close_cached = get_close_matches(base, list(cached_lookup.keys()), n=1, cutoff=0.78)
        if close_cached:
            return cached_lookup[close_cached[0]]

    # Phonetic ("sounds-like") fallback against saved contacts + synced WhatsApp names
    pk_query = _phonetic_key(base)
    if not pk_query:
        return cleaned

    candidates = []
    seen_targets = set()
    for val in list(lookup.values()) + cached:
        v_lower = val.lower()
        if v_lower not in seen_targets:
            seen_targets.add(v_lower)
            candidates.append(val)

    # 1. Exact phonetic match on full name
    for cand in candidates:
        if _phonetic_key(cand) == pk_query:
            return cand

    # 2. High phonetic similarity (same starting sound)
    if len(pk_query.replace(" ", "")) >= 3:
        best_cand = None
        best_score = 0.0
        for cand in candidates:
            pk_cand = _phonetic_key(cand)
            if not pk_cand or pk_cand[0] != pk_query[0]:
                continue
            score = SequenceMatcher(None, pk_query, pk_cand).ratio()
            if score >= 0.84 and score > best_score:
                best_score = score
                best_cand = cand
        if best_cand:
            return best_cand

    # 3. Single-word spoken name matching any significant word of a cached contact
    if " " not in base:
        ignore_words = {
            "the", "and", "of", "in", "on", "for", "with", "group", "batch",
            "club", "iit", "jammu", "cse", "civil", "chemical", "mnc",
            "electrical", "mechanical", "india", "students", "team",
        }
        exact_word_matches = []
        fuzzy_word_matches = []
        for cand in cached:
            words = [
                re.sub(r"[^a-zA-Z]", "", w)
                for w in cand.split()
            ]
            sig_words = [w for w in words if len(w) >= 3 and w.lower() not in ignore_words]
            for w in sig_words:
                pw = _phonetic_word(w)
                if not pw:
                    continue
                if pw == pk_query:
                    exact_word_matches.append((cand, w))
                    break
                if len(pk_query) >= 4 and len(pw) >= 4 and pw[0] == pk_query[0]:
                    score = SequenceMatcher(None, pk_query, pw).ratio()
                    if score >= 0.75:
                        fuzzy_word_matches.append((score, cand, w))

        if len(exact_word_matches) == 1:
            return exact_word_matches[0][0]
        if len(exact_word_matches) > 1:
            return exact_word_matches[0][1]

        if fuzzy_word_matches:
            fuzzy_word_matches.sort(key=lambda item: item[0], reverse=True)
            best_score = fuzzy_word_matches[0][0]
            top = [(c, w) for s, c, w in fuzzy_word_matches if abs(s - best_score) < 0.01]
            if len(top) == 1:
                return top[0][0]
            return top[0][1]

    return cleaned


def _find_whatsapp_hwnd():
    """Return (hwnd, title) of the real WhatsApp Desktop window, ignoring VS Code/browsers."""
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()
                if re.match(r"^(?:\(\d+\)\s*)?whatsapp$", title.lower()):
                    found.append((hwnd, title))
                    return False
        return True

    user32.EnumWindows(enum_cb, 0)
    return found[0] if found else (None, "")


def _focus_whatsapp():
    """Bring WhatsApp to the front and guarantee real keyboard focus. Returns hwnd or None."""
    user32 = ctypes.windll.user32
    hwnd, title = _find_whatsapp_hwnd()
    if not hwnd:
        return None

    print(f"[WhatsApp] Found window: {title}")
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.3)

    pyautogui.press("alt")
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.25)

    rect = _RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        width = rect.right - rect.left
        if width > 200:
            pyautogui.click(rect.left + width // 2, rect.top + 16)
            time.sleep(0.2)

    return hwnd


def _find_search_box_rect(hwnd):
    """Return (cx, cy) center of WhatsApp's sidebar Search box via UI Automation, or None."""
    try:
        import uiautomation as auto
    except ImportError:
        return None

    win_rect = _RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(win_rect))
    win_w = max(1, win_rect.right - win_rect.left)
    win_h = max(1, win_rect.bottom - win_rect.top)

    try:
        with auto.UIAutomationInitializerInThread():
            win = auto.ControlFromHandle(hwnd)
            if win is None:
                return None

            fallback_center = None
            for ctrl, _ in auto.WalkControl(win, maxDepth=25):
                if ctrl.ControlTypeName != "EditControl":
                    continue
                rect = ctrl.BoundingRectangle
                if rect.right - rect.left < 40 or rect.bottom - rect.top < 15:
                    continue

                name = (ctrl.Name or "").lower()
                auto_id = (ctrl.AutomationId or "").lower()
                cx = (rect.left + rect.right) // 2
                cy = (rect.top + rect.bottom) // 2

                if "search" in name or "search" in auto_id:
                    return (cx, cy)

                # Top-left edit box is the chat search bar (not the bottom message input)
                if (
                    fallback_center is None
                    and rect.left < win_rect.left + int(win_w * 0.45)
                    and rect.top < win_rect.top + int(win_h * 0.35)
                ):
                    fallback_center = (cx, cy)

            return fallback_center
    except Exception:
        return None


def _has_uiautomation() -> bool:
    try:
        import uiautomation  # noqa: F401
        return True
    except ImportError:
        return False


def _ensure_whatsapp_open(wait_seconds: float = COLD_START_TIMEOUT):
    """Focus WhatsApp if open, or launch it and wait until its chat UI is ready.

    Returns:
        (hwnd, cold_started) tuple.
    """
    hwnd = _focus_whatsapp()
    if hwnd:
        return hwnd, False

    print("[WhatsApp] Launching WhatsApp (this may take up to 90s on a cold start)...")
    launch_msg = open_app("whatsapp")
    if launch_msg.startswith(("Sorry,", "I found ")):
        print(f"[WhatsApp] Launch failed: {launch_msg}")
        return None, False

    has_uia = _has_uiautomation()
    deadline = time.time() + wait_seconds

    while time.time() < deadline:
        time.sleep(0.5)
        hwnd, _ = _find_whatsapp_hwnd()
        if not hwnd:
            continue

        print("[WhatsApp] Window appeared, waiting for chat list to finish loading...")
        if not has_uia:
            time.sleep(COLD_START_WAIT)
            return _focus_whatsapp(), True

        ui_ready = False
        while time.time() < deadline:
            # Refresh hwnd each tick in case a splash window is replaced by the main window
            live_hwnd, _ = _find_whatsapp_hwnd()
            if live_hwnd:
                hwnd = live_hwnd
            if _find_search_box_rect(hwnd) is not None:
                ui_ready = True
                break
            time.sleep(0.5)

        if not ui_ready:
            print("[WhatsApp] Timed out waiting for chat list to load.")
            return None, False

        # Give chats/contacts a short moment to finish rendering after Search appears
        time.sleep(1.5)
        return _focus_whatsapp(), True

    return None, False


def _verify_chat_opened(hwnd, resolved: str) -> bool:
    """Verify via UI Automation that searching actually opened a chat (and didn't fail with 'No results')."""
    try:
        import uiautomation as auto
    except ImportError:
        return True

    win_rect = _RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(win_rect))
    win_w = max(1, win_rect.right - win_rect.left)
    win_h = max(1, win_rect.bottom - win_rect.top)
    target_lower = resolved.lower().strip()
    target_tokens = [tok for tok in re.split(r"\s+", target_lower) if len(tok) >= 2]

    try:
        with auto.UIAutomationInitializerInThread():
            win = auto.ControlFromHandle(hwnd)
            if win is None:
                return True

            has_message_box = False
            search_still_focused_with_query = False
            header_matches = False

            for ctrl, _ in auto.WalkControl(win, maxDepth=30):
                ctype = ctrl.ControlTypeName
                rect = ctrl.BoundingRectangle
                name = (ctrl.Name or "").strip()
                lower = name.lower()

                if ctype == "TextControl":
                    if any(
                        phrase in lower
                        for phrase in (
                            "no chats, contacts or messages found",
                            "no chats or contacts found",
                            "no results found",
                            "couldn't find",
                        )
                    ):
                        return False

                    if (
                        rect.right > rect.left
                        and rect.left >= win_rect.left + int(win_w * 0.25)
                        and rect.top <= win_rect.top + 160
                    ):
                        if target_lower in lower or (target_tokens and any(t in lower for t in target_tokens)):
                            header_matches = True

                elif ctype in ("EditControl", "DocumentControl"):
                    if rect.right - rect.left < 40 or rect.bottom - rect.top < 15:
                        continue
                    if "search" in lower:
                        try:
                            val = (ctrl.GetValuePattern().Value or "").strip().lower()
                        except Exception:
                            val = ""
                        if val == target_lower and getattr(ctrl, "HasKeyboardFocus", False):
                            search_still_focused_with_query = True
                    elif (
                        "type a message" in lower
                        or ("message" in lower and rect.top > win_rect.top + int(win_h * 0.5))
                        or (
                            rect.left >= win_rect.left + int(win_w * 0.25)
                            and rect.top >= win_rect.top + int(win_h * 0.65)
                        )
                    ):
                        has_message_box = True

            if header_matches and has_message_box:
                return True
            if search_still_focused_with_query:
                return False
            return has_message_box
    except Exception:
        return True


def _clear_search_box(hwnd):
    """Clear leftover failed query from WhatsApp's search bar cleanly."""
    search_center = _find_search_box_rect(hwnd)
    if search_center is not None:
        pyautogui.click(search_center[0], search_center[1])
        time.sleep(0.1)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.press("backspace")
    pyautogui.press("esc")


def _clean_sidebar_chat_name(raw_name: str) -> str:
    """Extract clean ASCII contact/group name from a WhatsApp sidebar row text."""
    text = (raw_name or "").strip()
    if not text:
        return ""

    # Take first line / segment before timestamps or message preview
    first_line = re.split(r"[\r\n]+", text)[0].strip()
    if "," in first_line:
        first_seg = first_line.split(",", 1)[0].strip()
        if len(first_seg) >= 2:
            first_line = first_seg

    # Skip quoted-sender lines, URLs, and raw phone numbers
    if first_line.startswith(("~", "+")) or first_line.endswith(":"):
        return ""
    if re.match(r"^(?:https?://|www\.)", first_line, re.IGNORECASE):
        return ""

    # Keep ASCII characters so pyautogui.write and Whisper prompts handle it cleanly
    ascii_name = first_line.encode("ascii", "ignore").decode("ascii").strip(" ,.-•|")
    if len(ascii_name) < 2 or not any(ch.isalpha() for ch in ascii_name):
        return ""

    lower = ascii_name.lower()
    if lower in _SIDEBAR_NOISE_EXACT:
        return ""
    if re.match(r"^\d+\s+unread\s+messages?$", lower):
        return ""
    if re.match(r"^\d{1,2}:\d{2}(?:\s*[ap]m)?$", lower):
        return ""
    if re.match(r"^\d{1,2}/\d{1,2}/\d{2,4}$", lower):
        return ""
    if "(you)" in lower:
        ascii_name = re.sub(r"\s*\(you\)\s*", "", ascii_name, flags=re.IGNORECASE).strip()
        if len(ascii_name) < 2 or not any(ch.isalpha() for ch in ascii_name):
            return ""

    return ascii_name


def _scrape_visible_chat_names(hwnd, debug: bool = False) -> list[str]:
    """Read visible chat names strictly from WhatsApp's left sidebar using UI Automation."""
    try:
        import uiautomation as auto
    except ImportError:
        return []

    win_rect = _RECT()
    if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(win_rect)):
        return []
    win_w = max(1, win_rect.right - win_rect.left)

    # Use the Search bar's horizontal bounds so we NEVER read into the right-side chat pane
    sidebar_min_left = win_rect.left + 35
    sidebar_max_right = win_rect.left + min(460, int(win_w * 0.34))
    sidebar_top = win_rect.top + 150

    search_center = _find_search_box_rect(hwnd)
    try:
        with auto.UIAutomationInitializerInThread():
            win = auto.ControlFromHandle(hwnd)
            if win is None:
                return []

            if search_center is not None:
                for ctrl, _ in auto.WalkControl(win, maxDepth=25):
                    if ctrl.ControlTypeName == "EditControl" and "search" in (ctrl.Name or "").lower():
                        s_rect = ctrl.BoundingRectangle
                        if s_rect.right - s_rect.left >= 80:
                            sidebar_min_left = max(win_rect.left + 35, s_rect.left - 35)
                            sidebar_max_right = s_rect.right + 30
                            sidebar_top = max(sidebar_top, s_rect.bottom + 10)
                            break

            names = []
            seen = set()
            sidebar_texts = []
            debug_samples = []

            for ctrl, _ in auto.WalkControl(win, maxDepth=50):
                ctype = ctrl.ControlTypeName
                rect = ctrl.BoundingRectangle
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                if w < 60 or h < 12:
                    continue
                # Strictly enforce BOTH left and right edges inside the sidebar column
                if rect.left < sidebar_min_left or rect.right > sidebar_max_right or rect.top < sidebar_top:
                    continue

                if len(debug_samples) < 20:
                    debug_samples.append((ctype, (ctrl.Name or "")[:40], (w, h)))

                is_row = ctype in ("ListItemControl", "DataItemControl") or (
                    ctype in ("ButtonControl", "GroupControl")
                    and w >= 140
                    and 42 <= h <= 115
                )

                if is_row:
                    candidate = ""
                    for child, _ in auto.WalkControl(ctrl, maxDepth=8):
                        c_rect = child.BoundingRectangle
                        if c_rect.right > sidebar_max_right:
                            continue
                        if child.ControlTypeName == "TextControl" and (child.Name or "").strip():
                            cleaned = _clean_sidebar_chat_name(child.Name)
                            if cleaned:
                                candidate = cleaned
                                break

                    if not candidate and (ctrl.Name or "").strip():
                        candidate = _clean_sidebar_chat_name(ctrl.Name)

                    if candidate and candidate.lower() not in seen:
                        seen.add(candidate.lower())
                        names.append(candidate)

                elif ctype == "TextControl" and rect.left >= sidebar_min_left + 15:
                    cleaned = _clean_sidebar_chat_name(ctrl.Name or "")
                    if cleaned:
                        sidebar_texts.append((rect.top, rect.left, cleaned))

            # Fallback for WebView2 trees that expose TextControls without ListItem/row wrappers
            if not names and sidebar_texts:
                sidebar_texts.sort(key=lambda item: (item[0], item[1]))
                last_row_top = -999
                for top, _left, text in sidebar_texts:
                    if top - last_row_top >= 45:
                        last_row_top = top
                        if text.lower() not in seen:
                            seen.add(text.lower())
                            names.append(text)
    except Exception:
        return []

    if debug and not names:
        print(f"[WhatsApp Sync] Sidebar debug samples: {debug_samples}")
    return names


def _passive_cache_chats(hwnd):
    """Quietly cache visible sidebar chat names at most once every 60 seconds."""
    global _last_passive_cache_time
    now = time.time()
    if now - _last_passive_cache_time < 60:
        return
    _last_passive_cache_time = now

    names = _scrape_visible_chat_names(hwnd)
    if names:
        _save_cached_contacts(names)


def sync_whatsapp_contacts(scroll_steps: int = 18, max_contacts: int = 100) -> str:
    """Open WhatsApp, scroll through the chat list via UIA, and cache up to ~100 contacts locally."""
    hwnd, cold_started = _ensure_whatsapp_open()
    if not hwnd:
        return "I couldn't open WhatsApp Desktop to sync contacts."

    if not _has_uiautomation():
        return "Syncing WhatsApp contacts needs uiautomation installed."

    if cold_started:
        time.sleep(1.5)

    # Clear any active search filter so the full chat list is visible
    _clear_search_box(hwnd)
    time.sleep(0.2)

    all_found = []
    seen = set()

    def _collect(debug_first: bool = False) -> int:
        added = 0
        for name in _scrape_visible_chat_names(hwnd, debug=debug_first):
            if len(all_found) >= max_contacts:
                break
            if name.lower() not in seen:
                seen.add(name.lower())
                all_found.append(name)
                added += 1
        return added

    _collect(debug_first=True)

    rect = _RECT()
    if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right > rect.left:
        sidebar_x = rect.left + min(180, max(90, (rect.right - rect.left) // 5))
        sidebar_y = rect.top + min(260, max(160, (rect.bottom - rect.top) // 3))
        pyautogui.moveTo(sidebar_x, sidebar_y)

        steps_taken = 0
        stale_steps = 0
        for _ in range(max(1, scroll_steps)):
            if len(all_found) >= max_contacts:
                break
            pyautogui.scroll(-600)
            steps_taken += 1
            time.sleep(0.25)
            if _collect() == 0:
                stale_steps += 1
                if stale_steps >= 2:
                    break
            else:
                stale_steps = 0

        # Scroll back to the top of the chat list
        if steps_taken > 0:
            pyautogui.scroll(600 * steps_taken)

    if not all_found:
        return "I couldn't read any contacts from the WhatsApp sidebar."

    total = _save_cached_contacts(all_found)
    print(f"[WhatsApp] Synced {len(all_found)} chats ({len(total)} total cached).")
    return f"Synced {len(all_found)} WhatsApp contacts. {len(total)} contacts are now cached."


def _open_chat_window(contact: str, force_search: bool = False):
    """Open WhatsApp and navigate to a contact's chat.

    Returns:
        (hwnd, resolved, error_message) tuple.
    """
    global _last_chat_contact, _last_chat_time

    resolved = _resolve_contact(contact.strip())
    hwnd, cold_started = _ensure_whatsapp_open()
    if not hwnd:
        return None, resolved, "I couldn't open WhatsApp Desktop."

    # Passively remember visible sidebar chats and re-resolve if we learned a new match
    _passive_cache_chats(hwnd)
    resolved = _resolve_contact(contact.strip())

    # Skip re-searching only if WhatsApp was already open, not forced, and recently opened
    if (
        not force_search
        and not cold_started
        and _last_chat_contact == resolved.lower()
        and (time.time() - _last_chat_time) < 60
    ):
        print(f"[WhatsApp] '{resolved}' chat is already open—skipping search.")
        _last_chat_time = time.time()
        return hwnd, resolved, ""

    print(f"[WhatsApp] Opening chat with '{resolved}'...")
    search_center = _find_search_box_rect(hwnd)

    if search_center is not None:
        pyautogui.click(search_center[0], search_center[1])
        time.sleep(0.2)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.press("backspace")
    else:
        # Fallback without Ctrl+A so an unfocused window doesn't select the whole page
        rect = _RECT()
        if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right > rect.left:
            pyautogui.click(rect.left + 120, rect.top + 100)
            time.sleep(0.15)
        pyautogui.press("esc")
        time.sleep(0.15)
        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.35)

    pyautogui.write(resolved, interval=0.04)
    time.sleep(1.6 if cold_started else 1.3)

    pyautogui.press("down")
    time.sleep(0.25)
    pyautogui.press("enter")
    time.sleep(0.7)

    if not _verify_chat_opened(hwnd, resolved):
        print(f"[WhatsApp] Could not find a chat matching '{resolved}'.")
        _clear_search_box(hwnd)
        return None, resolved, f"I couldn't find a WhatsApp chat for {resolved}."

    _last_chat_contact = resolved.lower()
    _last_chat_time = time.time()
    return hwnd, resolved, ""


def open_whatsapp_chat(contact: str) -> str:
    """Open a contact's chat in WhatsApp Desktop without sending a message."""
    if not contact.strip():
        return "Please tell me whose chat to open."

    hwnd, resolved, err = _open_chat_window(contact, force_search=True)
    if not hwnd:
        return err
    return f"Opened {resolved}'s chat on WhatsApp."


_CURRENT_CHAT_TOKENS = {
    "",
    "him",
    "her",
    "them",
    "current",
    "current chat",
    "this chat",
    "that chat",
    "this person",
    "that person",
    "same person",
}


def _find_message_box_rect(hwnd):
    """Return (cx, cy) center of the open chat's 'Type a message' box via UI Automation, or None."""
    try:
        import uiautomation as auto
    except ImportError:
        return None

    win_rect = _RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(win_rect))
    win_w = max(1, win_rect.right - win_rect.left)
    win_h = max(1, win_rect.bottom - win_rect.top)

    try:
        with auto.UIAutomationInitializerInThread():
            win = auto.ControlFromHandle(hwnd)
            if win is None:
                return None

            fallback_center = None
            for ctrl, _ in auto.WalkControl(win, maxDepth=30):
                if ctrl.ControlTypeName not in ("EditControl", "DocumentControl"):
                    continue
                rect = ctrl.BoundingRectangle
                if rect.right - rect.left < 80 or rect.bottom - rect.top < 18:
                    continue

                name = (ctrl.Name or "").lower()
                if "search" in name:
                    continue

                cx = (rect.left + rect.right) // 2
                cy = (rect.top + rect.bottom) // 2

                if "type a message" in name or ("message" in name and rect.top > win_rect.top + int(win_h * 0.5)):
                    return (cx, cy)

                if (
                    fallback_center is None
                    and rect.left >= win_rect.left + int(win_w * 0.25)
                    and rect.top >= win_rect.top + int(win_h * 0.65)
                ):
                    fallback_center = (cx, cy)

            return fallback_center
    except Exception:
        return None


def send_whatsapp_message(contact: str, message: str) -> str:
    """Open WhatsApp Desktop, search for a contact (or use current chat), type a message, and send it."""
    contact = contact.strip()
    message = message.strip()

    if not message:
        return "Please tell me what message to send."

    use_current_chat = contact.lower() in _CURRENT_CHAT_TOKENS

    if use_current_chat:
        hwnd = _focus_whatsapp()
        if not hwnd:
            return "WhatsApp isn't open. Please open a chat or tell me who to message."

        msg_box = _find_message_box_rect(hwnd)
        if msg_box is not None:
            pyautogui.click(msg_box[0], msg_box[1])
            time.sleep(0.15)
            resolved = (
                _last_chat_contact.title()
                if _last_chat_contact and (time.time() - _last_chat_time) < 300
                else "the current chat"
            )
        elif _last_chat_contact and (time.time() - _last_chat_time) < 120:
            hwnd, resolved, err = _open_chat_window(_last_chat_contact)
            if not hwnd:
                return err
        else:
            return "No WhatsApp chat is currently open. Please tell me who to message."
    else:
        hwnd, resolved, err = _open_chat_window(contact)
        if not hwnd:
            return err

        # Always click the chat's 'Type a message' box so we never type into the Search bar
        msg_box = _find_message_box_rect(hwnd)
        if msg_box is not None:
            pyautogui.click(msg_box[0], msg_box[1])
            time.sleep(0.15)
        elif _has_uiautomation():
            return f"I couldn't find the message box for {resolved}."

    print("[WhatsApp] Typing and sending message...")
    pyautogui.write(message, interval=0.03)
    time.sleep(0.25)

    if AUTO_SEND:
        pyautogui.press("enter")
        return f"Sent WhatsApp message to {resolved}."

    return f"Typed your message to {resolved}. Press Enter when ready to send."


def read_whatsapp_messages(contact: str = "") -> str:
    """Open a WhatsApp chat (or use the current one) and read the latest messages via Gemini Vision."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return "Reading messages requires GEMINI_API_KEY in your .env file."

    if contact.strip():
        hwnd, resolved, err = _open_chat_window(contact)
        if not hwnd:
            return err
    else:
        hwnd, _ = _ensure_whatsapp_open()
        resolved = "the current chat"
        if not hwnd:
            return "I couldn't open WhatsApp Desktop."

    time.sleep(0.5)  # Let messages finish rendering

    # Capture only the WhatsApp window (in memory, never saved to disk)
    rect = _RECT()
    user32 = ctypes.windll.user32
    if user32.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right > rect.left:
        img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom))
    else:
        img = ImageGrab.grab()

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    img_bytes = buf.getvalue()

    prompt = (
        f"Look at this WhatsApp Desktop chat with {resolved}. "
        f"IMPORTANT: Messages aligned on the LEFT (dark/grey bubbles with no checkmarks) are FROM {resolved}. "
        "Messages aligned on the RIGHT (green bubbles with checkmarks) were sent BY THE USER (me). "
        f"Tell me what {resolved} last sent me (LEFT bubbles only), and optionally mention my latest "
        "reply (RIGHT bubbles) only if helpful for context. "
        "Keep it to 1 to 2 short, natural spoken sentences in plain text—no markdown or bullet points."
        "Quote short text messages verbatim—never guess or invent words that aren't clearly visible. "
    )

    client = genai.Client(api_key=api_key)
    for model_id in VISION_MODELS:
        try:
            response = client.models.generate_content(
                model=model_id,
                contents=[
                    types.Part.from_bytes(data=img_bytes, mime_type="image/png"),
                    prompt,
                ],
            )
            text = (response.text or "").strip()
            if text:
                return text
        except Exception as e:
            print(f"[WhatsApp Vision] {model_id} error: {e}")

    return "Sorry, I couldn't read the messages on screen right now."


def _find_button_by_keywords(root_ctrl, keywords, max_depth=12):
    """Breadth-first search for a ButtonControl whose Name matches any keyword."""
    queue = [(root_ctrl, 0)]
    while queue:
        ctrl, depth = queue.pop(0)
        if depth > max_depth:
            continue
        try:
            name = (ctrl.Name or "").lower().strip()
            if ctrl.ControlTypeName == "ButtonControl" and any(k in name for k in keywords):
                return ctrl
            for child in ctrl.GetChildren():
                queue.append((child, depth + 1))
        except Exception:
            continue
    return None


def call_whatsapp(contact: str, video: bool = False) -> str:
    """Start a WhatsApp voice or video call with a contact using Windows UI Automation."""
    if not contact.strip():
        return "Please tell me who you want to call on WhatsApp."

    hwnd, resolved, err = _open_chat_window(contact)
    if not hwnd:
        return err

    try:
        import uiautomation as auto
    except ImportError:
        return "WhatsApp calling needs uiautomation. Run pip install uiautomation."

    target_name = "video call" if video else "voice call"
    call_type = "video" if video else "voice"

    print(f"[WhatsApp] Looking for '{target_name}' button...")
    try:
        with auto.UIAutomationInitializerInThread():
            win = auto.ControlFromHandle(hwnd) or auto.WindowControl(SubName="WhatsApp")
            btn = None
            for ctrl, _ in auto.WalkControl(win, maxDepth=25):
                if (
                    ctrl.ControlTypeName == "ButtonControl"
                    and (ctrl.Name or "").lower().strip() == target_name
                ):
                    btn = ctrl
                    break

            if btn is None:
                return f"I opened {resolved}'s chat, but couldn't find the {call_type} call button."

            rect = btn.BoundingRectangle
            cx = (rect.left + rect.right) // 2
            cy = (rect.top + rect.bottom) // 2
            pyautogui.click(cx, cy)
            return f"Starting a WhatsApp {call_type} call with {resolved}."
    except Exception as e:
        print(f"[WhatsApp Call] Error: {e}")
        return f"I opened {resolved}'s chat, but couldn't click the {call_type} call button."


def _get_process_name(pid: int) -> str:
    """Return lowercase executable basename for a PID, or empty string."""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = ctypes.c_ulong(512)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _find_whatsapp_call_windows():
    """Return all visible hwnds likely belonging to WhatsApp (main + popped-out call windows)."""
    user32 = ctypes.windll.user32
    whatsapp_pids = set()
    all_visible = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            title = ""
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()

            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc_name = _get_process_name(pid.value)
            all_visible.append((hwnd, title, pid.value, proc_name))

            if "whatsapp" in proc_name or re.match(r"^(?:\(\d+\)\s*)?whatsapp$", title.lower()):
                whatsapp_pids.add(pid.value)
        return True

    user32.EnumWindows(enum_cb, 0)

    candidates = []
    seen = set()
    ignored_apps = ("visual studio", "chrome", "edge", "firefox", "brave")

    for hwnd, title, pid, proc_name in all_visible:
        lower = title.lower()
        is_wa_proc = "whatsapp" in proc_name
        is_exact_wa = bool(re.match(r"^(?:\(\d+\)\s*)?whatsapp$", lower))
        is_wa_call_title = (
            ("whatsapp" in lower or "voice call" in lower or "video call" in lower or "calling" in lower)
            and not any(bad in lower for bad in ignored_apps)
        )
        if is_wa_proc or pid in whatsapp_pids or is_exact_wa or is_wa_call_title:
            if hwnd not in seen:
                seen.add(hwnd)
                # Prefer non-main popped-out call windows first, then main WhatsApp window
                priority = 0 if not is_exact_wa else 1
                candidates.append((priority, hwnd, title))

    candidates.sort(key=lambda item: item[0])
    return [(hwnd, title) for _, hwnd, title in candidates]


def _find_end_call_button(auto, candidates):
    """Search candidate WhatsApp windows for a genuine hang-up button.

    Returns (hwnd, title, btn, debug_windows).
    """
    exact_names = {
        "end call",
        "end voice call",
        "end video call",
        "hang up",
        "leave call",
        "disconnect",
        "decline",
    }
    keyword_phrases = (
        "end call",
        "end voice call",
        "end video call",
        "hang up",
        "leave call",
    )
    auto_id_keywords = ("endcall", "end_call", "hangup", "hang_up", "leavecall")
    call_context_hints = ("mute", "unmute", "microphone", "camera", "speaker", "participants")

    debug_windows = []
    for hwnd, title in candidates:
        win = auto.ControlFromHandle(hwnd)
        if win is None:
            continue

        buttons_seen = []
        exact_btn = None
        keyword_btn = None
        short_end_btn = None
        has_call_context = False

        for ctrl, _ in auto.WalkControl(win, maxDepth=50):
            if ctrl.ControlTypeName != "ButtonControl":
                continue
            rect = ctrl.BoundingRectangle
            if rect.right <= rect.left or rect.bottom <= rect.top:
                continue

            name = (ctrl.Name or "").lower().strip()
            auto_id = (ctrl.AutomationId or "").lower().strip()
            if name or auto_id:
                buttons_seen.append(name or f"id:{auto_id}")

            if any(h in name or h in auto_id for h in call_context_hints):
                has_call_context = True

            if name in exact_names or any(k in auto_id for k in auto_id_keywords):
                exact_btn = ctrl
                break
            if keyword_btn is None and any(k in name for k in keyword_phrases):
                keyword_btn = ctrl
            if short_end_btn is None and name in ("end", "leave"):
                short_end_btn = ctrl

        btn = exact_btn or keyword_btn or (short_end_btn if has_call_context else None)
        if btn is not None:
            return hwnd, title, btn, debug_windows
        debug_windows.append((title or f"hwnd:{hwnd}", buttons_seen[:12]))

    return None, "", None, debug_windows


def _expand_pip_call_window(candidates) -> bool:
    """If the call is shrunk into a mini PiP window ('Voice call'/'Video call'), expand it."""
    user32 = ctypes.windll.user32
    for hwnd, title in candidates:
        lower = title.lower()
        rect = _RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            continue
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        is_pip = (
            "voice call" in lower
            or "video call" in lower
            or (0 < w < 480 and 0 < h < 360)
        )
        if not is_pip:
            continue

        print(f"[WhatsApp] Expanding mini call window '{title}' ({w}x{h})...")
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
            time.sleep(0.2)

        pyautogui.press("alt")
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)

        # Click PiP center so WhatsApp expands the full call controls
        pyautogui.click(rect.left + w // 2, rect.top + h // 2)
        time.sleep(0.45)
        return True

    return False


def end_whatsapp_call() -> str:
    """End an active WhatsApp voice or video call without closing WhatsApp."""
    candidates = _find_whatsapp_call_windows()
    if not candidates:
        return "WhatsApp doesn't appear to be open."

    try:
        import uiautomation as auto
    except ImportError:
        return "Ending WhatsApp calls needs uiautomation. Run pip install uiautomation."

    try:
        with auto.UIAutomationInitializerInThread():
            hwnd, title, btn, debug_windows = _find_end_call_button(auto, candidates)

            # If call is collapsed in top-right PiP mode, expand it and re-scan
            if btn is None and _expand_pip_call_window(candidates):
                candidates = _find_whatsapp_call_windows()
                hwnd, title, btn, debug_windows = _find_end_call_button(auto, candidates)

            if btn is None:
                print(f"[WhatsApp End Call] No hang-up button found. Scanned: {debug_windows}")
                return "I couldn't find an active WhatsApp call to end."

            print(f"[WhatsApp] Ending call in window '{title}' (button: '{btn.Name or btn.AutomationId}')...")
            user32 = ctypes.windll.user32
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                time.sleep(0.25)

            pyautogui.press("alt")
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.2)

            rect = btn.BoundingRectangle
            if rect.right > rect.left and rect.bottom > rect.top:
                cx = (rect.left + rect.right) // 2
                cy = (rect.top + rect.bottom) // 2
                pyautogui.click(cx, cy)
                return "Ended the WhatsApp call."

            try:
                btn.GetInvokePattern().Invoke()
                return "Ended the WhatsApp call."
            except Exception:
                return "I couldn't end the WhatsApp call."
    except Exception as e:
        print(f"[WhatsApp End Call] Error: {e}")
        return "I couldn't end the WhatsApp call."
