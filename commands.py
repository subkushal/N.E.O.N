
import os
import subprocess
import webbrowser
from pathlib import Path
from urllib.parse import quote_plus


def open_website(url):
    """Open a website directly in Chrome if available."""

    chrome_paths = [
        Path(os.environ.get("PROGRAMFILES", "")) /
        "Google/Chrome/Application/chrome.exe",

        Path(os.environ.get("PROGRAMFILES(X86)", "")) /
        "Google/Chrome/Application/chrome.exe",

        Path(os.environ.get("LOCALAPPDATA", "")) /
        "Google/Chrome/Application/chrome.exe"
    ]

    for chrome in chrome_paths:
        if chrome.is_file():
            subprocess.Popen([str(chrome), url])
            return True

    # Fallback to the default browser
    return webbrowser.open(url)


def open_youtube():
    open_website("https://www.youtube.com")
    return "Opening YouTube."


def search_youtube(query):
    if not query.strip():
        return "Please tell me what to search."

    url = (
        "https://www.youtube.com/results?search_query="
        + quote_plus(query)
    )

    open_website(url)
    return f"Searching YouTube for {query}."


def open_google():
    open_website("https://www.google.com")
    return "Opening Google."


def execute_command(command):
    command = command.strip()
    lower_command = command.lower()

    if lower_command in ["open youtube", "youtube"]:
        return open_youtube()

    elif lower_command.startswith("search youtube for "):
        query = command[len("search youtube for "):].strip()
        return search_youtube(query)

    elif lower_command == "open google":
        return open_google()

    elif lower_command == "open notepad":
        os.system("start notepad")
        return "Opening Notepad."

    elif lower_command == "open calculator":
        os.system("start calc")
        return "Opening Calculator."

    elif lower_command in ["open file explorer", "open explorer"]:
        os.system("start explorer")
        return "Opening File Explorer."

    elif lower_command in ["exit", "quit", "stop"]:
        return "exit"

    else:
        return "Sorry, I don't understand that command yet."