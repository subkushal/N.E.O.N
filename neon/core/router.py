import re
import time

from neon.tools.app_launcher import open_app
from neon.tools.browser_tools import (
    open_chrome,
    open_google,
    open_youtube,
    search_google,
    search_youtube,
)
from neon.tools.system_tools import (
    COMMON_FOLDERS,
    close_app,
    control_media,
    control_volume,
    control_window,
    get_battery,
    get_date,
    get_time,
    lock_pc,
    open_folder,
    refresh_screen,
    restart_pc,
    set_brightness,
    set_timer,
    set_volume,
    shutdown_pc,
    sleep_pc,
    take_screenshot,
)
from neon.tools.whatsapp_tools import (
    call_whatsapp,
    end_whatsapp_call,
    open_whatsapp_chat,
    send_whatsapp_message,
    sync_whatsapp_contacts,
)

WORD_TO_NUMBER = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
}

FILLER_PREFIXES = (
    "hey neon ",
    "neon ",
    "can you please ",
    "could you please ",
    "would you please ",
    "can you ",
    "could you ",
    "would you ",
    "please ",
    "just ",
    "go ahead and ",
    "i want you to ",
    "i want to ",
    "i am saying ",
    "i'm saying ",
    "i said ",
)

_pending_power_action = None
_pending_power_time = 0.0


def clean_command(command):
    """Strip trailing punctuation and polite filler prefixes so natural phrasing matches cleanly."""
    text = command.strip().rstrip(".!?,;:")
    lower = text.lower()

    changed = True
    while changed:
        changed = False
        for prefix in FILLER_PREFIXES:
            if lower.startswith(prefix):
                text = text[len(prefix):].strip()
                lower = text.lower()
                changed = True
                break

    return text


def match_youtube_search(text):
    patterns = [
        r"^(?:open\s+chrome\s*(?:and\s+)?|in\s+chrome\s+)?(?:open\s+youtube\s+and\s+)?search\s+youtube\s+(?:for\s+)?(.+)$",
        r"^(?:open\s+chrome\s*(?:and\s+)?)?open\s+youtube\s+and\s+search\s+(?:for\s+)?(.+)$",
        r"^search\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+youtube$",
        r"^youtube\s+search\s+(?:for\s+)?(.+)$",
    ]
    for pattern in patterns:
        match = re.match(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return None


def match_google_search(text):
    patterns = [
        r"^(?:open\s+chrome\s*(?:and\s+)?)?(?:open\s+google\s+and\s+)?search\s+google\s+(?:for\s+)?(.+)$",
        r"^(?:open\s+chrome\s*(?:and\s+)?)?open\s+google\s+and\s+search\s+(?:for\s+)?(.+)$",
        r"^search\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+google$",
        r"^google\s+(.+)$",
    ]
    for pattern in patterns:
        match = re.match(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return None


_STOP_CONTACT_WORDS = {
    "of",
    "with",
    "for",
    "whatsapp",
    "open",
    "show",
    "the",
    "a",
    "an",
    "my",
    "your",
    "this",
    "that",
    "it",
}


def _clean_whatsapp_contact(name: str) -> str:
    cleaned = re.sub(r"\s+(?:on|in)\s+whatsapp$", "", name.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"^(?:the|my|a|an)\s+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?:'s|’s)$", "", cleaned)
    return cleaned.strip(" ,.")


def match_whatsapp_send(text):
    # Current/open chat without repeating contact name ("send message saying hi", "reply saying ok")
    no_contact_patterns = [
        r"^(?:send\s+(?:a\s+)?(?:whatsapp\s+)?(?:message|text)|reply(?:\s+back)?)\s+(?:saying|that)\s+(.+)$",
        r"^(?:send\s+(?:a\s+)?(?:whatsapp\s+)?message|reply(?:\s+back)?)\s*:\s*(.+)$",
    ]
    for pattern in no_contact_patterns:
        match = re.match(pattern, text, re.IGNORECASE)
        if match:
            message = match.group(1).strip()
            if message:
                return "", message

    patterns = [
        r"^(?:open|show)\s+(.+?)(?:'s)?\s+(?:whatsapp\s+)?chat(?:\s+(?:on|in)\s+whatsapp)?\s+and\s+(?:send\s+(?:a\s+)?(?:whatsapp\s+)?(?:message|text)|message|text|reply)\s+(?:saying|that)\s+(.+)$",
        r"^(?:open\s+whatsapp\s+and\s+)?(?:send\s+(?:(?:a\s+)?(?:whatsapp\s+)?message\s+)?to|message|text|whatsapp)\s+(.+?)\s+(?:saying|that)\s+(.+)$",
        r"^(?:open\s+whatsapp\s+and\s+)?send\s+(.+?)\s+(?:a\s+)?(?:whatsapp\s+)?message\s+(?:saying|that)\s+(.+)$",
        r"^(?:open\s+whatsapp\s+and\s+)?send\s+(?:a\s+)?(?:whatsapp\s+)?message\s+to\s+(.+?)\s*:\s*(.+)$",
    ]
    for pattern in patterns:
        match = re.match(pattern, text, re.IGNORECASE)
        if match:
            contact = _clean_whatsapp_contact(match.group(1))
            message = match.group(2).strip()
            if contact and message:
                return contact, message
    return None


def match_window_command(text):
    """Match window minimize, maximize/fullscreen, F11, restore, and Windows snap commands."""
    clean = text.strip()
    lower = clean.lower()

    # 1. Borderless F11 full screen / exit full screen
    m = re.match(
        r"^(?:toggle|exit|leave|enter|press|do)?\s*(?:f11(?:\s+full\s*screen)?|borderless(?:\s+full\s*screen)?)(?:\s+(?:on|in|for)\s+(.+))?$",
        clean,
        re.IGNORECASE,
    )
    if m:
        return "f11", (m.group(1) or "").strip()

    m = re.match(
        r"^(?:exit|leave|toggle)\s+full\s*screen(?:\s+(?:on|in|for)\s+(.+))?$",
        clean,
        re.IGNORECASE,
    )
    if m:
        return "f11", (m.group(1) or "").strip()

    m = re.match(
        r"^(?:make|put)\s+(.+?)\s+(?:in\s+|into\s+)?(?:f11(?:\s+full\s*screen)?|borderless(?:\s+full\s*screen)?)$",
        clean,
        re.IGNORECASE,
    )
    if m:
        return "f11", m.group(1).strip()

    # 2. Windows Snap split-screen & Snap Layouts (Win+Left / Win+Right / Win+Z)
    for direction in ("left", "right"):
        m = re.match(
            rf"^(?:snap|move|put)\s+(?:the\s+|this\s+)?(?:window\s+|it\s+)?(?:to\s+(?:the\s+)?)?{direction}(?:\s+half|\s+side|\s+slot)?$",
            lower,
        )
        if m:
            return f"snap_{direction}", ""

        m = re.match(
            rf"^(?:snap|move|put)\s+(.+?)\s+(?:to\s+(?:the\s+)?)?{direction}(?:\s+half|\s+side|\s+slot)?$",
            clean,
            re.IGNORECASE,
        )
        if m:
            return f"snap_{direction}", m.group(1).strip()

        if lower in (f"split screen {direction}", f"{direction} half"):
            return f"snap_{direction}", ""

    m = re.match(
        r"^(?:(?:open|show)\s+)?(?:windows\s+)?snap\s*(?:layout|layouts|slot|slots)(?:\s+(?:for|on)\s+(.+))?$",
        clean,
        re.IGNORECASE,
    )
    if m:
        return "snap_layout", (m.group(1) or "").strip()

    m = re.match(r"^snap\s+(?:this\s+|the\s+)?window$", lower)
    if m:
        return "snap_layout", ""

    m = re.match(r"^snap\s+(.+)$", clean, re.IGNORECASE)
    if m:
        return "snap_layout", m.group(1).strip()

    # 3. Maximize / Full Screen (SW_MAXIMIZE)
    if re.match(
        r"^(?:(?:make\s+(?:it|this(?:\s+window)?)|do|go|enter|set)\s+)?(?:maximi[sz]e|full\s*screen)(?:\s+(?:this|the)?\s*window|\s+it)?$",
        lower,
    ):
        return "maximize", ""

    m = re.match(
        r"^(?:make|put|do)\s+(.+?)\s+(?:in\s+|into\s+|as\s+|to\s+)?(?:maximi[sz]ed|full\s*screen)$",
        clean,
        re.IGNORECASE,
    )
    if m:
        return "maximize", m.group(1).strip()

    m = re.match(r"^(?:maximi[sz]e|full\s*screen)\s+(.+)$", clean, re.IGNORECASE)
    if m:
        return "maximize", m.group(1).strip()

    # 4. Minimize to Windows Taskbar (SW_MINIMIZE)
    if re.match(
        r"^(?:minimi[sz]e)(?:\s+(?:this|the)?\s*window|\s+it)?(?:\s+(?:to|into|in)\s+(?:the\s+)?(?:windows\s+)?(?:taskbar|slot))?$",
        lower,
    ):
        return "minimize", ""

    if re.match(
        r"^(?:put|send)\s+(?:this(?:\s+window)?|it)\s+(?:in|into|to)\s+(?:the\s+)?(?:windows\s+)?(?:taskbar|slot)$",
        lower,
    ):
        return "minimize", ""

    m = re.match(
        r"^(?:minimi[sz]e)\s+(.+?)(?:\s+(?:to|into|in)\s+(?:the\s+)?(?:windows\s+)?(?:taskbar|slot))?$",
        clean,
        re.IGNORECASE,
    )
    if m:
        return "minimize", m.group(1).strip()

    m = re.match(
        r"^(?:put|send)\s+(.+?)\s+(?:in|into|to)\s+(?:the\s+)?(?:windows\s+)?(?:taskbar|slot)$",
        clean,
        re.IGNORECASE,
    )
    if m:
        return "minimize", m.group(1).strip()

    # 5. Restore / Unmaximize
    if re.match(r"^(?:restore|unmaximi[sz]e)(?:\s+(?:this|the)?\s*window|\s+it)?$", lower):
        return "restore", ""

    m = re.match(r"^(?:restore|unmaximi[sz]e)\s+(.+)$", clean, re.IGNORECASE)
    if m:
        return "restore", m.group(1).strip()

    return None


def match_whatsapp_open_chat(text):
    patterns = [
        r"^(?:open\s+whatsapp\s+and\s+)?(?:open|show)\s+(?:the\s+)?(?:whatsapp\s+)?chat\s+(?:of|with|for)\s+(.+)$",
        r"^(?:open\s+whatsapp\s+and\s+)?(?:open|show)\s+(?:the\s+)?whatsapp\s+chat\s+(.+)$",
        r"^(?:open\s+whatsapp\s+and\s+)?(?:open|show)\s+(?:the\s+)?chat\s+(.+)$",
        r"^whatsapp\s+chat\s+(?:of|with|for)\s+(.+)$",
        r"^(?:open\s+whatsapp\s+and\s+)?(?:open|show)\s+(.+?)\s+(?:whatsapp\s+)?chat(?:\s+(?:on|in)\s+whatsapp)?$",
        r"^(?!open\b|show\b|the\b)(.+?)\s+(?:whatsapp\s+chat|chat\s+(?:on|in)\s+whatsapp)$",
    ]
    for pattern in patterns:
        match = re.match(pattern, text, re.IGNORECASE)
        if match:
            contact = _clean_whatsapp_contact(match.group(1))
            if contact and contact.lower() not in _STOP_CONTACT_WORDS:
                return contact
    return None


def match_whatsapp_call(text):
    patterns = [
        (r"^(?:open\s+whatsapp\s+and\s+)?(?:make\s+a\s+|start\s+a\s+)?(?:whatsapp\s+)?(video|voice|audio)\s+call\s+(?:to\s+|with\s+|on\s+)?(.+?)$", None),
        (r"^(?:open\s+whatsapp\s+and\s+)?(?:whatsapp\s+)?call\s+(?!back\b|the\b|a\b|an\b|me\b)(.+?)\s+on\s+whatsapp(?:\s+(?:for\s+)?(video|voice|audio))?$", "contact_first"),
        (r"^(?:open\s+whatsapp\s+and\s+)?(?:whatsapp\s+)?call\s+(?!back\b|the\b|a\b|an\b|me\b)(.+?)$", "voice_only"),
    ]
    for pattern, kind in patterns:
        match = re.match(pattern, text, re.IGNORECASE)
        if not match:
            continue
        if kind is None:
            is_video = match.group(1).lower() == "video"
            contact = _clean_whatsapp_contact(match.group(2))
        elif kind == "contact_first":
            contact = _clean_whatsapp_contact(match.group(1))
            is_video = (match.group(2) or "").lower() == "video"
        else:
            contact = _clean_whatsapp_contact(match.group(1))
            is_video = False

        if contact and contact.lower() not in {"call", "the call", "whatsapp"}:
            return contact, is_video
    return None


def _strip_browser_clause(text: str):
    """Extract optional target browser ('brave', 'chrome', 'edge', 'firefox') from a command."""
    browsers = r"(?:google\s+)?(chrome|brave|edge|firefox)"
    m = re.match(rf"^(?:open|in)\s+{browsers}(?:\s+and|\s*,)?\s+(.+)$", text, re.IGNORECASE)
    if m:
        return m.group(2).strip(), m.group(1).lower()

    m = re.match(rf"^(.+?)\s+(?:on|in|using)\s+{browsers}$", text, re.IGNORECASE)
    if m:
        return m.group(1).strip(), m.group(2).lower()

    return text, None


def execute_command(command):
    global _pending_power_action, _pending_power_time

    cleaned = clean_command(command)
    lower = cleaned.lower()

    # Clear expired power confirmations (after 20 seconds)
    if _pending_power_action and (time.time() - _pending_power_time) > 20:
        _pending_power_action = None

    # Handle pending power confirmation ("yes", "yes please", "confirm", etc.)
    if _pending_power_action is not None:
        action = _pending_power_action
        _pending_power_action = None
        confirm_words = ("yes", "yeah", "yep", "confirm", "do it", "sure", "okay", "ok")
        if any(word in lower.split() or lower.startswith(word) for word in confirm_words):
            if action == "shutdown":
                return shutdown_pc()
            if action == "restart":
                return restart_pc()
            if action == "sleep":
                return sleep_pc()
        return f"Cancelled {action}."

    # Exit Neon itself
    if lower in ["exit", "quit", "stop", "stop neon", "close neon", "goodbye", "bye"]:
        return "exit"

    # Reset AI conversation memory
    if lower in [
        "new conversation",
        "new chat",
        "clear memory",
        "clear chat",
        "reset chat",
        "forget everything",
        "start over",
    ]:
        from neon.core.ai_brain import reset_conversation
        return reset_conversation()

    # YouTube / Google search & browser shortcuts (supporting optional target browser like Brave/Edge)
    browser_body, target_browser = _strip_browser_clause(cleaned)

    yt_query = match_youtube_search(browser_body)
    if yt_query is not None:
        return search_youtube(yt_query, browser=target_browser)

    google_query = match_google_search(browser_body)
    if google_query is not None:
        return search_google(google_query, browser=target_browser)

    # Chrome with a specific profile
    if re.match(r"^(?:open|launch|start)\s+(?:google\s+)?chrome\s+default(?:\s+profile)?$", lower):
        return open_chrome(profile="Default")

    profile_match = re.match(
        r"^(?:open|launch|start)\s+(?:google\s+)?chrome\s+profile\s+(\w+)$", lower
    )
    if profile_match:
        raw_num = profile_match.group(1)
        profile_num = WORD_TO_NUMBER.get(raw_num, raw_num)
        return open_chrome(profile=f"Profile {profile_num}")

    # Direct browser/site commands
    if lower in ["open chrome", "open google chrome", "launch chrome", "start chrome"]:
        return open_chrome()

    if browser_body.lower() in ["open youtube", "launch youtube", "youtube"]:
        return open_youtube(browser=target_browser)

    if browser_body.lower() in ["open google", "launch google"]:
        return open_google(browser=target_browser)

    # Sync WhatsApp contacts into local speech/resolution cache
    if re.match(
        r"^(?:sync|refresh|update|scan|load)\s+(?:my\s+)?(?:whatsapp\s+)?contacts$",
        lower,
    ):
        return sync_whatsapp_contacts()

    # End an active WhatsApp call (including common STT mishearing "and call" / "and the call")
    if re.match(
        r"^(?:(?:end|hang\s*up|cut|disconnect|stop|close|drop)(?:\s+(?:the|this|my))?(?:\s+whatsapp)?(?:\s+(?:voice|video))?\s+calls?(?:\s+(?:with|on)\s+.+)?|and(?:\s+(?:the|this|my))?(?:\s+whatsapp)?(?:\s+(?:voice|video))?\s+calls?(?:\s+(?:with|on)\s+.+)?|hang\s*up(?:\s+on\s+whatsapp)?)$",
        lower,
    ):
        return end_whatsapp_call()

    # Guard incomplete chat phrases clipped by STT ("open whatsapp chat of", "open the chat")
    if re.match(r"^(?:open\s+)?(?:the\s+)?(?:whatsapp\s+)?chat(?:\s+(?:of|with|for))?$", lower):
        return "Whose WhatsApp chat would you like to open?"

    # Direct local WhatsApp shortcuts (no Gemini round-trip needed)
    wa_send = match_whatsapp_send(cleaned)
    if wa_send is not None:
        contact, msg = wa_send
        return send_whatsapp_message(contact, msg)

    wa_chat = match_whatsapp_open_chat(cleaned)
    if wa_chat is not None:
        return open_whatsapp_chat(wa_chat)

    wa_call = match_whatsapp_call(cleaned)
    if wa_call is not None:
        contact, is_video = wa_call
        return call_whatsapp(contact, video=is_video)

    # Fast local system controls & app launcher (single-step only; multi-step goes to AI)
    if " and " not in lower and " then " not in lower:
        if lower in ["what time is it", "what's the time", "time", "tell me the time"]:
            return get_time()

        if lower in ["what is the date", "what's the date", "date", "what day is it"]:
            return get_date()

        if lower in ["battery", "battery status", "check battery", "how much battery"]:
            return get_battery()

        # Exact volume ("set volume to 40%", "volume 50")
        vol_match = re.match(
            r"^(?:set\s+|get\s+)?volume\s+(?:to\s+)?(\d+)\s*%?(?:\s+percent)?$", lower
        )
        if vol_match:
            return set_volume(int(vol_match.group(1)))

        # Exact brightness ("set brightness to 70%", "brightness 80")
        bright_match = re.match(
            r"^(?:set\s+)?(?:screen\s+)?brightness\s+(?:to\s+)?(\d+)\s*%?(?:\s+percent)?$", lower
        )
        if bright_match:
            return set_brightness(int(bright_match.group(1)))

        # Spoken timers ("set a timer for 5 minutes", "remind me in 10 seconds to stretch")
        timer_match = re.match(
            r"^(?:set\s+(?:a\s+)?timer\s+for|remind\s+me\s+in)\s+(\d+)\s+(second|seconds|minute|minutes|hour|hours)(?:\s+(?:to|for)\s+(.+))?$",
            cleaned,
            re.IGNORECASE,
        )
        if timer_match:
            amount = int(timer_match.group(1))
            unit = timer_match.group(2).lower()
            label = (timer_match.group(3) or "").strip()
            multiplier = 3600 if "hour" in unit else (60 if "minute" in unit else 1)
            return set_timer(amount * multiplier, label)

        if lower in ["volume up", "increase volume", "turn up volume", "louder"]:
            return control_volume("up")

        if lower in ["volume down", "decrease volume", "turn down volume", "quieter"]:
            return control_volume("down")

        if lower in ["mute", "unmute", "mute volume"]:
            return control_volume("mute")

        if lower in ["pause", "play", "resume", "pause video", "play video"]:
            return control_media("play")

        if lower in ["next track", "next song", "skip"]:
            return control_media("next")

        if lower in ["previous track", "previous song"]:
            return control_media("previous")

        if lower in ["take a screenshot", "take screenshot", "screenshot"]:
            return take_screenshot()

        if re.match(r"^(?:refresh|reload)(?:\s+(?:the|my|this))?(?:\s+(?:screen|desktop|page|window|browser))?$", lower):
            return refresh_screen()

        win_cmd = match_window_command(cleaned)
        if win_cmd is not None:
            action, app_name = win_cmd
            return control_window(action, app_name)

        if re.match(r"^lock(?:\s+(?:the|my))?(?:\s+(?:pc|laptop|computer|screen))?$", lower):
            return lock_pc()

        if re.match(r"^(?:shut\s*down|turn\s+off|power\s+off)(?:\s+(?:the|my))?(?:\s+(?:pc|laptop|computer))?$", lower):
            _pending_power_action = "shutdown"
            _pending_power_time = time.time()
            return "Are you sure you want to shut down your PC? Say yes to confirm."

        if re.match(r"^(?:restart|reboot)(?:\s+(?:the|my))?(?:\s+(?:pc|laptop|computer))?$", lower):
            _pending_power_action = "restart"
            _pending_power_time = time.time()
            return "Are you sure you want to restart your PC? Say yes to confirm."

        if re.match(r"^(?:put(?:\s+(?:the|my))?(?:\s+(?:pc|laptop|computer))?\s+to\s+sleep|(?:go\s+to\s+)?sleep(?:\s+(?:the|my))?(?:\s+(?:pc|laptop|computer))?)$", lower):
            _pending_power_action = "sleep"
            _pending_power_time = time.time()
            return "Are you sure you want to put your PC to sleep? Say yes to confirm."

        # Open common folders ("open downloads", "open desktop", etc.)
        folder_match = re.match(r"^(?:open|show)\s+(?:my\s+)?(\w+)(?:\s+folder)?$", lower)
        if folder_match and folder_match.group(1) in COMMON_FOLDERS:
            return open_folder(folder_match.group(1))

        # Close running apps ("close chrome", "close notepad", etc.)
        close_match = re.match(r"^(?:close|quit|kill)\s+(.+)$", cleaned, re.IGNORECASE)
        if close_match:
            return close_app(close_match.group(1).strip())

        # Dynamic app launcher
        app_match = re.match(r"^(?:open|launch|start|run)\s+(.+)$", cleaned, re.IGNORECASE)
        if app_match:
            result = open_app(app_match.group(1).strip())
            if not result.startswith("Sorry, I couldn't find"):
                return result

    return None
