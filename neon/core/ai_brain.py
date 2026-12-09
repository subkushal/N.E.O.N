import inspect
import json
import os
import re
import threading
import time

import requests
from dotenv import load_dotenv
from google import genai
from google.genai import types

from neon.paths import CONFIG_DIR, ENV_PATH
from neon.tools.app_launcher import open_app
from neon.tools.browser_tools import (
    open_chrome,
    open_website,
    search_google,  
    search_youtube,
)
from neon.tools.system_tools import (
    close_app,
    control_media,
    control_volume,
    control_window,
    get_battery,
    get_date,
    get_time,
    lock_pc,
    open_folder,
    set_brightness,
    set_timer,
    set_volume,
    take_screenshot,
)
from neon.tools.whatsapp_tools import (
    call_whatsapp,
    end_whatsapp_call,
    open_whatsapp_chat,
    read_whatsapp_messages,
    send_whatsapp_message,
    sync_whatsapp_contacts,
)

try:
    from neon.tools.chrome_controls import chrome_action
except ImportError:
    chrome_action = None

load_dotenv(ENV_PATH, override=True)

MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
]
MODEL_COOLDOWN_SECONDS = 300
_model_cooldowns: dict[str, float] = {}

OLLAMA_URL = "http://localhost:11434"
PREFERRED_OLLAMA_MODELS = ["qwen2.5:3b", "llama3.2", "llama3.2:3b", "qwen3"]


def _load_known_contacts(max_names: int = 80) -> str:
    """Return unique saved + synced contact names from config/contacts.json and whatsapp_cache.json."""
    seen = []
    seen_lower = set()

    config_path = CONFIG_DIR / "contacts.json"
    if config_path.is_file():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for val in data.values():
                clean = str(val).strip()
                if clean and clean.lower() not in seen_lower:
                    seen_lower.add(clean.lower())
                    seen.append(clean)
        except (json.JSONDecodeError, OSError):
            pass

    cache_path = CONFIG_DIR / "whatsapp_cache.json"
    if cache_path.is_file():
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if isinstance(cached, list):
                for item in cached:
                    clean = str(item).strip()
                    if clean and clean.lower() not in seen_lower:
                        seen_lower.add(clean.lower())
                        seen.append(clean)
                        if len(seen) >= max_names:
                            break
        except (json.JSONDecodeError, OSError):
            pass

    return ", ".join(seen[:max_names])


def _build_system_instruction() -> str:
    contacts = _load_known_contacts()
    contact_line = (
        f"Known saved WhatsApp contacts include: {contacts}. "
        "If speech-to-text slightly misspells one of these known names, use the matching saved contact. "
        if contacts
        else ""
    )
    return (
        "You are Neon, a helpful, concise personal desktop voice assistant on Windows. "
        "Use the provided tools whenever the user asks to open or close apps, open folders "
        "or websites, search YouTube or Google, control Chrome, or use WhatsApp "
        "(open a chat, send a message, read latest messages, or start a voice/video call), "
        "control volume, brightness, or media, check time/date/battery, set timers or reminders, "
        "take screenshots, control windows (maximize, minimize, restore, snap, or F11 full screen), "
        "or lock the PC—you can call multiple tools in one turn if asked. "
        "Only use tool_search_google or tool_search_youtube when the user explicitly asks to "
        "search Google or YouTube (for general questions, stories, jokes, or explanations, "
        "answer directly in words without opening Chrome). "
        f"{contact_line}"
        "If a voice command or contact name sounds garbled or unclear, ask a brief 1-sentence "
        "clarification instead of guessing wildly. "
        "For WhatsApp: only use tool_send_whatsapp when the user actually wants to send a text; "
        "use tool_open_whatsapp_chat to just open a chat, tool_read_whatsapp_messages to read messages, "
        "tool_call_whatsapp for voice or video calls, and tool_end_whatsapp_call to end or hang up "
        "an active call (note: speech recognition sometimes hears 'end call' as 'and call'—never "
        "use tool_close_app to end a call). "
        "Because your reply will be read aloud by text-to-speech, keep responses short "
        "(1 to 2 sentences) and use plain text only with no markdown, bullet points, or asterisks."
    )


_STOP_CONTACT_TOKENS = {
    "the", "and", "for", "with", "all", "new", "old", "group", "chat",
    "batch", "uno", "club", "year", "first", "second", "class", "india",
    "amazon", "pizza", "dominos", "electrical", "chemical", "coding",
    "placement", "launchpad", "jammu", "iit", "official", "news", "store",
    "bank", "care", "help", "support", "assist", "prime", "campus", "hostel",
}

_TOOL_KEYWORDS = {
    # App / window / browser controls
    "open", "launch", "start", "close", "quit", "exit", "kill", "minimize",
    "maximize", "switch", "tab", "tabs", "refresh", "reload", "scroll",
    "back", "forward", "incognito", "bookmark", "bookmarks", "history",
    "download", "downloads", "setting", "settings", "app", "apps", "program",
    "folder", "folders", "documents", "desktop", "pictures", "explorer",
    # Search / web / media
    "search", "google", "youtube", "chrome", "brave", "edge", "firefox",
    "website", "browser", "url", "http", "https", "play", "pause", "resume",
    "mute", "unmute", "volume", "brightness", "dim", "bright", "louder",
    "quieter", "music", "song", "songs", "video", "videos",
    # WhatsApp / messaging / calls
    "whatsapp", "message", "messages", "msg", "text", "send", "reply",
    "read", "chat", "chats", "call", "calling", "ring", "dial", "hang",
    "cut", "end", "disconnect", "sync", "contact", "contacts",
    # System / utility tools
    "time", "date", "today", "battery", "charge", "charging", "screenshot",
    "screen", "capture", "lock", "sleep", "shutdown", "restart", "timer",
    "remind", "reminder", "reminders", "alarm",
    # Window controls
    "maximize", "maximise", "minimize", "minimise", "unmaximize", "unmaximise",
    "fullscreen", "borderless", "restore", "snap", "window", "windows", "taskbar", "f11",
}

_DIRECT_PREFIX_RE = re.compile(
    r"^(?:"
    r"what(?:'s|s|\s+is|\s+are|\s+was|\s+were|\s+does|\s+do|\s+did)?|"
    r"who(?:'s|s|\s+is|\s+are|\s+was|\s+were)?|"
    r"where(?:'s|s|\s+is|\s+are|\s+was|\s+were)?|"
    r"when(?:'s|s|\s+is|\s+are|\s+was|\s+were|\s+did)?|"
    r"why(?:\s+is|\s+are|\s+do|\s+does|\s+did|\s+would|\s+not)?|"
    r"how(?:\s+is|\s+are|\s+do|\s+does|\s+did|\s+can|\s+could|\s+to|\s+many|\s+much|\s+long|\s+far|\s+old)?|"
    r"which|explain|define|describe|summarize|compare|difference\s+between|"
    r"meaning\s+of|tell\s+me|teach\s+me|give\s+me\s+a\s+joke|tell\s+a\s+joke|"
    r"say\s+a\s+joke|can\s+you\s+explain|could\s+you\s+explain|can\s+you\s+tell|"
    r"could\s+you\s+tell|translate|spell|calculate|convert|write\s+a|draft\s+a|"
    r"is\s|are\s|was\s|were\s|do\s|does\s|did\s"
    r")\b",
    re.IGNORECASE,
)

_SMALLTALK_RE = re.compile(
    r"^(?:hi|hello|hey|hey\s+neon|neon|good\s+(?:morning|afternoon|evening|night)|"
    r"how\s+are\s+you|thanks|thank\s+you|okay|ok|cool|nice|great)\b",
    re.IGNORECASE,
)


def _load_contact_keywords() -> tuple[set[str], list[str]]:
    """Return distinctive single-word tokens and full contact names so contact queries keep tools."""
    tokens = set()
    full_names = []
    raw_names = [n.strip() for n in _load_known_contacts(max_names=120).split(",") if n.strip()]

    config_path = CONFIG_DIR / "contacts.json"
    if config_path.is_file():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                raw_names.extend(str(k).strip() for k in data.keys())
        except (json.JSONDecodeError, OSError):
            pass

    for name in raw_names:
        norm_name = " ".join(re.findall(r"[a-z0-9]+", name.lower()))
        if len(norm_name) >= 3:
            full_names.append(norm_name)
        for word in norm_name.split():
            if (
                len(word) >= 3
                and not word.isdigit()
                and not re.match(r"^\d+(?:st|nd|rd|th)$", word)
                and word not in _STOP_CONTACT_TOKENS
            ):
                tokens.add(word)
    return tokens, full_names


def _should_use_tools(prompt: str) -> bool:
    """HeuristicRouter: default to True (tools) unless unmistakably pure chat/Q&A."""
    clean = (prompt or "").strip()
    if len(clean) < 2:
        return True

    lower = clean.lower()
    if " then " in lower:
        return True

    norm_words = re.findall(r"[a-z0-9]+", lower)
    words = set(norm_words)
    if words & _TOOL_KEYWORDS:
        return True

    contact_tokens, full_names = _load_contact_keywords()
    if words & contact_tokens:
        return True

    norm_prompt = " ".join(norm_words)
    if "full screen" in norm_prompt:
        return True
    if any(re.search(rf"\b{re.escape(name)}\b", norm_prompt) for name in full_names):
        return True

    if clean.endswith("?") or _DIRECT_PREFIX_RE.match(clean) or _SMALLTALK_RE.match(clean):
        return False

    return True


def classify_route(prompt: str) -> str:
    """Return 'tools' or 'direct' using conservative heuristic routing."""
    return "tools" if _should_use_tools(prompt) else "direct"


DIRECT_SYSTEM_INSTRUCTION = (
    "You are Neon, a helpful, concise personal voice assistant. "
    "Answer directly in 1 to 2 clear sentences using plain text only "
    "(no markdown, bullet points, or asterisks) because replies are spoken aloud."
)

SYSTEM_INSTRUCTION = _build_system_instruction()

_turn_results = []


def _record(result: str) -> str:
    _turn_results.append(result)
    return result


def tool_open_app(app_name: str) -> str:
    """Open an installed Windows application by name (e.g., 'Visual Studio Code', 'Calculator', 'Spotify')."""
    return _record(open_app(app_name))


def tool_close_app(app_name: str) -> str:
    """Close a running Windows application by name (e.g., 'Chrome', 'VS Code', 'Notepad')."""
    return _record(close_app(app_name))


def tool_open_chrome(profile: str = "") -> str:
    """Open Google Chrome, optionally with a profile directory like 'Default' or 'Profile 1'."""
    return _record(open_chrome(profile=profile or None))


def tool_open_website(url: str, browser: str = "chrome") -> str:
    """Open a full website URL (starting with https://) in a browser ('chrome', 'brave', 'edge', or 'firefox')."""
    if not open_website(url, browser=browser):
        return _record(f"I couldn't find {browser} on your laptop.")
    return _record(f"Opened {url} in {browser}.")


def tool_search_youtube(query: str, browser: str = "chrome") -> str:
    """Search YouTube in a browser ('chrome', 'brave', 'edge', or 'firefox') for the given query."""
    print(f"[AI Tool] search_youtube({query!r}, browser={browser!r})")
    return _record(search_youtube(query, browser=browser))


def tool_search_google(query: str, browser: str = "chrome") -> str:
    """Search Google in a browser ('chrome', 'brave', 'edge', or 'firefox') for the given query."""
    print(f"[AI Tool] search_google({query!r}, browser={browser!r})")
    return _record(search_google(query, browser=browser))


def tool_open_whatsapp_chat(contact: str) -> str:
    """Open a specific contact's chat in WhatsApp Desktop without sending a message."""
    return _record(open_whatsapp_chat(contact))


def tool_send_whatsapp(contact: str, message: str) -> str:
    """Open WhatsApp Desktop, search for the contact by name (or pass '' / 'current' for the currently open chat), and send them the given text message."""
    return _record(send_whatsapp_message(contact, message))


def tool_read_whatsapp_messages(contact: str = "") -> str:
    """Read and summarize the latest messages in a WhatsApp chat. Pass contact name, or leave empty for the currently open chat."""
    return _record(read_whatsapp_messages(contact))


def tool_call_whatsapp(contact: str, call_type: str = "voice") -> str:
    """Start a WhatsApp voice or video call with a contact. call_type must be 'voice' or 'video'."""
    is_video = call_type.lower().strip() == "video"
    return _record(call_whatsapp(contact, video=is_video))


def tool_end_whatsapp_call() -> str:
    """End or hang up the currently active WhatsApp voice or video call without closing WhatsApp."""
    return _record(end_whatsapp_call())


def tool_sync_whatsapp_contacts() -> str:
    """Sync visible WhatsApp Desktop contact names into local cache so speech recognition learns them."""
    return _record(sync_whatsapp_contacts())


def tool_control_volume(action: str) -> str:
    """Control Windows system volume. action must be 'up', 'down', or 'mute'."""
    return _record(control_volume(action))


def tool_set_volume(percent: int) -> str:
    """Set Windows master volume to an exact percentage from 0 to 100."""
    return _record(set_volume(int(percent)))


def tool_set_brightness(percent: int) -> str:
    """Set laptop screen brightness to an exact percentage from 0 to 100."""
    return _record(set_brightness(int(percent)))


def tool_set_timer(seconds: int, label: str = "") -> str:
    """Set a countdown timer or reminder for the given number of seconds with an optional label."""
    return _record(set_timer(int(seconds), label))


def tool_control_media(action: str) -> str:
    """Control media playback. action must be 'play', 'pause', 'next', or 'previous'."""
    return _record(control_media(action))


def tool_open_folder(folder_name: str) -> str:
    """Open a common user folder: 'desktop', 'downloads', 'documents', 'pictures', 'music', or 'videos'."""
    return _record(open_folder(folder_name))


def tool_get_system_info(info_type: str) -> str:
    """Get current system info. info_type must be 'time', 'date', or 'battery'."""
    info_type = info_type.lower().strip()
    if info_type == "time":
        return _record(get_time())
    if info_type == "date":
        return _record(get_date())
    return _record(get_battery())


def tool_take_screenshot() -> str:
    """Take a screenshot of the screen and save it to Pictures/Neon_Screenshots."""
    return _record(take_screenshot())


def tool_lock_pc() -> str:
    """Lock the Windows computer screen."""
    return _record(lock_pc())


def tool_control_window(action: str, app_name: str = "") -> str:
    """Control an app or active window on Windows. action must be one of:
    'maximize' (fills screen keeping taskbar), 'minimize' (to taskbar),
    'restore' (normal size), 'snap_left', 'snap_right', 'snap_layout' (Win+Z slots),
    or 'f11' (borderless F11 full screen). app_name is optional (empty = active window)."""
    return _record(control_window(action, app_name))


TOOLS = [
    tool_open_app,
    tool_close_app,
    tool_open_chrome,
    tool_open_website,
    tool_search_youtube,
    tool_search_google,
    tool_open_whatsapp_chat,
    tool_send_whatsapp,
    tool_read_whatsapp_messages,
    tool_call_whatsapp,
    tool_end_whatsapp_call,
    tool_sync_whatsapp_contacts,
    tool_control_volume,
    tool_set_volume,
    tool_set_brightness,
    tool_set_timer,
    tool_control_media,
    tool_open_folder,
    tool_get_system_info,
    tool_take_screenshot,
    tool_lock_pc,
    tool_control_window,
]

if chrome_action is not None:
    def tool_chrome_action(action: str) -> str:
        """Control an open Google Chrome browser. action must be one of:
        'new_tab', 'close_tab', 'reopen_tab', 'next_tab', 'previous_tab',
        'scroll_down', 'scroll_up', 'scroll_top', 'scroll_bottom',
        'settings', 'bookmarks', 'history', 'downloads', 'refresh',
        'back', 'forward', or 'incognito'."""
        return _record(chrome_action(action))

    TOOLS.append(tool_chrome_action)

_TOOL_MAP = {fn.__name__: fn for fn in TOOLS}


def _build_ollama_tools():
    schemas = []
    for fn in TOOLS:
        sig = inspect.signature(fn)
        properties = {}
        required = []
        for name, param in sig.parameters.items():
            properties[name] = {"type": "string"}
            if param.default is inspect.Parameter.empty:
                required.append(name)

        schemas.append({
            "type": "function",
            "function": {
                "name": fn.__name__,
                "description": (fn.__doc__ or "").strip(),
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                },
            },
        })
    return schemas


_OLLAMA_TOOLS = _build_ollama_tools()
_ollama_history = [{"role": "system", "content": SYSTEM_INSTRUCTION}]
_gemini_history: list[types.Content] = []

_client = None
_client_lock = threading.Lock()
MAX_HISTORY = 24
MAX_OLLAMA_HISTORY = MAX_HISTORY


def reset_conversation() -> str:
    """Clear Gemini and Ollama chat history to start a fresh topic."""
    global _ollama_history
    _gemini_history.clear()
    system_prompt = _build_system_instruction()
    _ollama_history = [{"role": "system", "content": system_prompt}]
    return "Started a new conversation."


def _trim_ollama_history():
    if len(_ollama_history) > MAX_OLLAMA_HISTORY + 1:
        _ollama_history[:] = [_ollama_history[0]] + _ollama_history[-MAX_OLLAMA_HISTORY:]


def _record_gemini_turn(prompt: str, reply: str):
    """Append a user/model text turn to shared Gemini history and trim to MAX_HISTORY."""
    clean_prompt = (prompt or "").strip()
    clean_reply = (reply or "").strip()
    if not (clean_prompt and clean_reply):
        return
    _gemini_history.append(types.Content(role="user", parts=[types.Part.from_text(text=clean_prompt)]))
    _gemini_history.append(types.Content(role="model", parts=[types.Part.from_text(text=clean_reply)]))
    if len(_gemini_history) > MAX_HISTORY:
        _gemini_history[:] = _gemini_history[-MAX_HISTORY:]


def _record_shared_turn(prompt: str, reply: str):
    """Keep Gemini and Ollama histories synced across models, fallbacks, and routing paths."""
    _record_gemini_turn(prompt, reply)
    clean_prompt = (prompt or "").strip()
    clean_reply = (reply or "").strip()
    if clean_prompt and clean_reply:
        _ollama_history.append({"role": "user", "content": clean_prompt})
        _ollama_history.append({"role": "assistant", "content": clean_reply})
        _trim_ollama_history()


def _get_client():
    global _client
    with _client_lock:
        if _client is None:
            api_key = os.environ.get("GEMINI_API_KEY", "").strip()
            if not api_key:
                return None
            _client = genai.Client(api_key=api_key)
        return _client


def preload_ai():
    """Initialize Gemini client in the background at startup to avoid first-turn cold setup."""
    try:
        _get_client()
    except Exception:
        pass


def _get_chat(model_id: str, use_tools: bool = True):
    client = _get_client()
    if client is None:
        return None
    if use_tools:
        config = types.GenerateContentConfig(
            system_instruction=_build_system_instruction(),
            tools=TOOLS,
        )
    else:
        config = types.GenerateContentConfig(
            system_instruction=DIRECT_SYSTEM_INSTRUCTION,
        )
    return client.chats.create(
        model=model_id,
        history=list(_gemini_history),
        config=config,
    )


def _pick_ollama_model():
    """Return an installed Ollama model name if Ollama is running, else None."""
    try:
        resp = requests.get(f"{OLLAMA_URL}/api/tags", timeout=1.5)
        if resp.status_code != 200:
            return None
        installed = [m["name"] for m in resp.json().get("models", [])]
        if not installed:
            return None

        env_model = os.environ.get("OLLAMA_MODEL", "").strip()
        if env_model and env_model in installed:
            return env_model

        for preferred in PREFERRED_OLLAMA_MODELS:
            for name in installed:
                if name == preferred or name.startswith(preferred + ":"):
                    return name

        return installed[0]
    except requests.RequestException:
        return None


def _ask_ollama(prompt: str, use_tools: bool = True):
    """Fallback to local Ollama (lightweight direct chat or full tool calling)."""
    model = _pick_ollama_model()
    if not model:
        return None

    print(f"NEON: Falling back to offline AI ({model})...")
    _ollama_history.append({"role": "user", "content": prompt})
    _trim_ollama_history()

    try:
        if use_tools:
            messages = _ollama_history
            payload = {
                "model": model,
                "messages": messages,
                "tools": _OLLAMA_TOOLS,
                "keep_alive": "15m",
                "stream": False,
            }
        else:
            messages = [{"role": "system", "content": DIRECT_SYSTEM_INSTRUCTION}] + _ollama_history[1:]
            payload = {
                "model": model,
                "messages": messages,
                "keep_alive": "15m",
                "stream": False,
            }
        resp = requests.post(f"{OLLAMA_URL}/api/chat", json=payload, timeout=90)

        if resp.status_code == 400:
            payload.pop("tools", None)
            resp = requests.post(f"{OLLAMA_URL}/api/chat", json=payload, timeout=90)

        resp.raise_for_status()
        message = resp.json().get("message", {})
        _ollama_history.append(message)

        tool_calls = message.get("tool_calls") or []
        if tool_calls:
            for call in tool_calls:
                fn_info = call.get("function", {})
                fn_name = fn_info.get("name", "")
                args = fn_info.get("arguments") or {}
                fn = _TOOL_MAP.get(fn_name)
                result = fn(**args) if fn else f"Unknown tool: {fn_name}"
                _ollama_history.append({
                    "role": "tool",
                    "tool_name": fn_name,
                    "content": str(result),
                })

            final_resp = requests.post(
                f"{OLLAMA_URL}/api/chat",
                json={"model": model, "messages": _ollama_history, "keep_alive": "15m", "stream": False},
                timeout=90,
            )
            final_resp.raise_for_status()
            final_msg = final_resp.json().get("message", {})
            _ollama_history.append(final_msg)
            text = (final_msg.get("content") or "").strip()
            reply = text if text else " ".join(_turn_results) or "Done."
            _record_gemini_turn(prompt, reply)
            return reply

        text = (message.get("content") or "").strip()
        reply = text if text else "Done."
        _record_gemini_turn(prompt, reply)
        return reply

    except Exception as e:
        print(f"Ollama error: {e}")
        return None


def _extract_chunk_text(chunk) -> str:
    """Extract spoken text parts from a Gemini stream chunk without touching function-call/thought parts."""
    candidates = getattr(chunk, "candidates", None) or []
    if not candidates:
        return getattr(chunk, "text", "") or ""
    content = getattr(candidates[0], "content", None)
    parts = getattr(content, "parts", None) or []
    texts = []
    for part in parts:
        if getattr(part, "thought", False):
            continue
        text = getattr(part, "text", None)
        if text:
            texts.append(text)
    return "".join(texts)


def _is_model_busy_error(err: Exception) -> bool:
    """Return True for transient overload/rate-limit errors (503 / 429) worth cooling down."""
    code = getattr(err, "code", None) or getattr(err, "status_code", None)
    if code in (429, 503):
        return True
    msg = str(err).lower()
    return any(
        token in msg
        for token in ("503", "429", "unavailable", "resource_exhausted", "overloaded", "high demand")
    )


def _get_candidate_models() -> list[str]:
    """Return models not on cooldown, or the soonest-expiring model if all are cooled down."""
    now = time.monotonic()
    ready = [m for m in MODELS if _model_cooldowns.get(m, 0.0) <= now]
    if ready:
        return ready
    return [min(MODELS, key=lambda m: _model_cooldowns.get(m, 0.0))]


def ask_ai_stream(prompt: str):
    """Stream response chunks from Gemini first, falling back to next model or local Ollama if needed."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    use_tools = _should_use_tools(prompt)
    print(f"[AI Route] {'tools' if use_tools else 'direct (no tools)'}")

    if api_key:
        print("NEON: Thinking with Gemini...")
        for model_id in _get_candidate_models():
            _turn_results.clear()
            emitted_any = False
            reply_parts = []
            should_record = False
            try:
                t_req = time.perf_counter()
                chat = _get_chat(model_id) if use_tools else _get_chat(model_id, use_tools=False)
                for chunk in chat.send_message_stream(prompt):
                    delta = _extract_chunk_text(chunk)
                    if delta:
                        if not emitted_any:
                            print(
                                f"[Timing] Gemini first token ({model_id}): "
                                f"{time.perf_counter() - t_req:.2f}s"
                            )
                        emitted_any = True
                        reply_parts.append(delta)
                        yield delta
                _model_cooldowns.pop(model_id, None)
                if not emitted_any:
                    fallback_text = " ".join(_turn_results) if _turn_results else "Done."
                    reply_parts.append(fallback_text)
                    should_record = True
                    yield fallback_text
                else:
                    should_record = True
                return
            except GeneratorExit:
                if reply_parts:
                    should_record = True
                raise
            except Exception as e:
                if emitted_any:
                    print(f"Stream interrupted on {model_id} ({e}).")
                    should_record = True
                    return
                if _turn_results:
                    tool_text = " ".join(_turn_results)
                    reply_parts.append(tool_text)
                    should_record = True
                    yield tool_text
                    return
                if _is_model_busy_error(e):
                    _model_cooldowns[model_id] = time.monotonic() + MODEL_COOLDOWN_SECONDS
                    print(
                        f"Model {model_id} busy/unavailable ({e}), cooling down for "
                        f"{MODEL_COOLDOWN_SECONDS // 60}m and trying fallback..."
                    )
                else:
                    print(f"Model {model_id} unavailable ({e}), trying fallback...")
            finally:
                if should_record and reply_parts:
                    _record_shared_turn(prompt, "".join(reply_parts))

    # Layer 3: Local Ollama fallback
    _turn_results.clear()
    ollama_reply = _ask_ollama(prompt) if use_tools else _ask_ollama(prompt, use_tools=False)
    if ollama_reply:
        yield ollama_reply
        return

    yield "Sorry, I couldn't reach Gemini or local Ollama right now."


def ask_ai(prompt: str) -> str:
    """Try Gemini first, then automatically fall back to local Ollama if offline/unavailable."""
    text = "".join(ask_ai_stream(prompt)).strip()
    return text if text else "Done."
