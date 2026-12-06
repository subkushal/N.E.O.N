import threading
from PIL import Image, ImageDraw
import pystray

from neon.core.runner import start_neon
from neon.core.tts import stop_speaking
from neon.settings import load_settings, resolve_input_mode, save_settings
from neon.ui.overlay import NeonOverlay

stop_event = threading.Event()
pause_event = threading.Event()
mode_event = threading.Event()


def create_icon_image(paused=False):
    img = Image.new("RGBA", (64, 64), (15, 23, 42, 255))
    draw = ImageDraw.Draw(img)

    ring_color = (245, 158, 11, 255) if paused else (56, 189, 248, 255)
    draw.ellipse((4, 4, 60, 60), outline=ring_color, width=5)

    draw.line((20, 44, 20, 20), fill=(255, 255, 255, 255), width=5)
    draw.line((20, 20, 44, 44), fill=(255, 255, 255, 255), width=5)
    draw.line((44, 44, 44, 20), fill=(255, 255, 255, 255), width=5)
    return img


def main():
    overlay = NeonOverlay(on_click=stop_speaking)
    current_mode = [load_settings().get("input_mode", "both")]

    def _tray_title():
        if pause_event.is_set():
            return "Neon (Paused)"
        _, _, label = resolve_input_mode(current_mode[0])
        return f"Neon ({label})"

    def set_mode(mode_key):
        current_mode[0] = mode_key
        save_settings({"input_mode": mode_key})
        mode_event.set()
        icon.title = _tray_title()
        icon.update_menu()

    def _mode_item(mode_key, label):
        return pystray.MenuItem(
            label,
            lambda _icon, _item: set_mode(mode_key),
            checked=lambda _item: current_mode[0] == mode_key,
            radio=True,
        )

    def toggle_pause(icon, item):
        if pause_event.is_set():
            pause_event.clear()
            icon.icon = create_icon_image(paused=False)
            icon.title = _tray_title()
        else:
            pause_event.set()
            stop_speaking()
            overlay.update_status("idle")
            icon.icon = create_icon_image(paused=True)
            icon.title = _tray_title()
        icon.update_menu()

    def shutdown(icon=None, item=None):
        stop_event.set()
        stop_speaking()
        overlay.close()
        if icon is not None:
            icon.stop()

    icon = pystray.Icon(
        "Neon",
        create_icon_image(paused=False),
        _tray_title(),
        menu=pystray.Menu(
            pystray.MenuItem(
                "Input Mode",
                pystray.Menu(
                    _mode_item("both", "Wake Word + Push-to-Talk"),
                    _mode_item("ptt", "Push-to-Talk Only"),
                    _mode_item("wake_word", "Wake Word Only"),
                ),
            ),
            pystray.MenuItem(
                lambda item: "Resume Listening" if pause_event.is_set() else "Pause Listening",
                toggle_pause,
            ),
            pystray.MenuItem("Quit Neon", shutdown),
        ),
    )

    icon.run_detached()

    worker = threading.Thread(
        target=start_neon,
        kwargs={
            "stop_event": stop_event,
            "pause_event": pause_event,
            "mode_event": mode_event,
            "on_exit": lambda: shutdown(icon),
            "on_status": overlay.update_status,
        },
        daemon=True,
    )
    worker.start()

    # Keep tkinter overlay running smoothly on the main thread
    overlay.run()


if __name__ == "__main__":
    main()
