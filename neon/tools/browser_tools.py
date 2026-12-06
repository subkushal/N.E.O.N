import os
import shutil
import subprocess
import webbrowser
from pathlib import Path
from urllib.parse import quote_plus

# Optional default Chrome profile (e.g. "Default" or "Profile 1")
CHROME_PROFILE = None

BROWSER_CANDIDATES = {
    "chrome": ("Google/Chrome/Application/chrome.exe", "chrome"),
    "brave": ("BraveSoftware/Brave-Browser/Application/brave.exe", "brave"),
    "edge": ("Microsoft/Edge/Application/msedge.exe", "msedge"),
    "firefox": ("Mozilla Firefox/firefox.exe", "firefox"),
}

BROWSER_LABELS = {
    "chrome": "Chrome",
    "brave": "Brave",
    "edge": "Edge",
    "firefox": "Firefox",
}


def get_browser_path(browser="chrome"):
    """Return executable path for the requested browser ('chrome', 'brave', 'edge', 'firefox')."""
    key = (browser or "chrome").lower().strip()
    rel_path, exe_name = BROWSER_CANDIDATES.get(key, BROWSER_CANDIDATES["chrome"])

    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if not base:
            continue
        candidate = Path(base) / rel_path
        if candidate.is_file():
            return str(candidate)

    return shutil.which(exe_name)


def get_chrome_path():
    """Return the Chrome executable path if installed, else None."""
    return get_browser_path("chrome")


def open_website(url, profile=None, browser=None):
    """Open a website directly in the requested browser (defaults to Chrome)."""
    key = (browser or "chrome").lower().strip()
    exe = get_browser_path(key)
    selected_profile = profile or (CHROME_PROFILE if key == "chrome" else None)

    if exe:
        args = [exe]
        if selected_profile and key in ("chrome", "brave", "edge"):
            args.append(f"--profile-directory={selected_profile}")
        args.append(url)
        subprocess.Popen(args)
        return True

    if browser and key != "chrome":
        return False
    return webbrowser.open(url)


def open_chrome(profile=None, browser="chrome"):
    key = (browser or "chrome").lower().strip()
    label = BROWSER_LABELS.get(key, key.title())
    exe = get_browser_path(key)
    selected_profile = profile or (CHROME_PROFILE if key == "chrome" else None)

    if exe:
        args = [exe]
        if selected_profile and key in ("chrome", "brave", "edge"):
            args.append(f"--profile-directory={selected_profile}")
        subprocess.Popen(args)
        if selected_profile:
            return f"Opening {label} with {selected_profile}."
        return f"Opening {label}."

    return f"I couldn't find {label} on your laptop."


def open_youtube(browser=None):
    key = (browser or "chrome").lower().strip()
    label = BROWSER_LABELS.get(key, key.title())
    if not open_website("https://www.youtube.com", browser=key):
        return f"I couldn't find {label} on your laptop."
    if browser:
        return f"Opening YouTube in {label}."
    return "Opening YouTube."


def search_youtube(query, browser=None):
    query = query.strip()
    if not query:
        return "Please tell me what to search on YouTube."

    key = (browser or "chrome").lower().strip()
    label = BROWSER_LABELS.get(key, key.title())
    url = "https://www.youtube.com/results?search_query=" + quote_plus(query)
    if not open_website(url, browser=key):
        return f"I couldn't find {label} on your laptop."
    if browser:
        return f"Searching YouTube for {query} in {label}."
    return f"Searching YouTube for {query}."


def open_google(browser=None):
    key = (browser or "chrome").lower().strip()
    label = BROWSER_LABELS.get(key, key.title())
    if not open_website("https://www.google.com", browser=key):
        return f"I couldn't find {label} on your laptop."
    if browser:
        return f"Opening Google in {label}."
    return "Opening Google."


def search_google(query, browser=None):
    query = query.strip()
    if not query:
        return "Please tell me what to search on Google."

    key = (browser or "chrome").lower().strip()
    label = BROWSER_LABELS.get(key, key.title())
    url = "https://www.google.com/search?q=" + quote_plus(query)
    if not open_website(url, browser=key):
        return f"I couldn't find {label} on your laptop."
    if browser:
        return f"Searching Google for {query} in {label}."
    return f"Searching Google for {query}."
