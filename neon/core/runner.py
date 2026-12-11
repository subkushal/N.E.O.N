import threading
import time
import winsound
import pyaudio
import speech_recognition as sr

from neon.core.ai_brain import ask_ai_stream, preload_ai
from neon.core.push_to_talk import (
    PTT_KEY_LABEL,
    is_ptt_pressed,
    record_while_held,
    wait_for_ptt,
    wait_for_ptt_release,
)
from neon.core.router import execute_command
from neon.core.stt import preload_whisper, transcribe_audio
from neon.core.tts import speak, speak_stream, stop_speaking
from neon.core.wake_word import cleanup_wake_word, wait_for_wake_word
from neon.settings import load_settings, resolve_input_device, resolve_input_mode

_settings = load_settings()
USE_WAKE_WORD, ENABLE_PUSH_TO_TALK, _MODE_LABEL = resolve_input_mode(
    _settings.get("input_mode", "both")
)
ENABLE_FOLLOW_UP = bool(_settings.get("enable_follow_up", True))
FOLLOW_UP_TIMEOUT = int(_settings.get("follow_up_timeout", 4))  # Seconds to wait for a follow-up
SPEECH_LANGUAGE = str(_settings.get("speech_language", "en-IN"))

STOP_FOLLOW_UP_PHRASES = {
    "no", "no thanks", "thanks", "thank you", "that's all", "thats all",
    "nothing", "never mind", "nevermind", "done", "cancel",
}

recognizer = sr.Recognizer()
recognizer.pause_threshold = 1.2
recognizer.non_speaking_duration = 0.4
recognizer.dynamic_energy_threshold = True


def _get_mic_index():
    mic_setting = load_settings().get("mic_device")
    if mic_setting is None:
        return None
    pa = pyaudio.PyAudio()
    try:
        return resolve_input_device(pa, mic_setting)
    finally:
        pa.terminate()


def calibrate_microphone(duration=1.0):
    print("\nNEON: Calibrating microphone for ambient noise...")
    try:
        with sr.Microphone(device_index=_get_mic_index()) as source:
            recognizer.adjust_for_ambient_noise(source, duration=duration)
        print("NEON: Calibration complete.")
        return True
    except OSError as e:
        print(f"NEON: Microphone unavailable during calibration ({e}) — will retry when listening.")
        return False


def listen(notify_on_unknown=False, timeout=5):
    print("\nNEON: Listening for command...")
    try:
        with sr.Microphone(device_index=_get_mic_index()) as source:
            audio = recognizer.listen(source, timeout=timeout, phrase_time_limit=20)
            command = transcribe_audio(recognizer, audio, language=SPEECH_LANGUAGE)
            print("You:", command)
            return command

    except OSError as e:
        print(f"NEON: Microphone unavailable ({e}).")
        if notify_on_unknown:
            speak("Microphone is unavailable.")
        else:
            time.sleep(1.0)
        return ""

    except sr.WaitTimeoutError:
        if notify_on_unknown:
            speak("I didn't hear a command.")
        return ""

    except sr.UnknownValueError:
        if notify_on_unknown:
            speak("Sorry, I didn't understand.")
        else:
            print("NEON: (Didn't catch that)")
        return ""

    except sr.RequestError:
        speak("Speech recognition service is unavailable.")
        return ""


def _make_speech_interrupter(stop_event=None, pause_event=None):
    """Return a callback that interrupts speech on stop/pause or a fresh PTT press."""
    ptt_released_seen = not is_ptt_pressed()

    def _should_interrupt():
        nonlocal ptt_released_seen
        if stop_event and stop_event.is_set():
            return True
        if pause_event and pause_event.is_set():
            return True
        if ENABLE_PUSH_TO_TALK:
            pressed = is_ptt_pressed()
            if not pressed:
                ptt_released_seen = True
            elif ptt_released_seen:
                return True
        return False

    return _should_interrupt


def _sync_mode_from_settings():
    global USE_WAKE_WORD, ENABLE_PUSH_TO_TALK, ENABLE_FOLLOW_UP, FOLLOW_UP_TIMEOUT
    cfg = load_settings()
    USE_WAKE_WORD, ENABLE_PUSH_TO_TALK, label = resolve_input_mode(
        cfg.get("input_mode", "both")
    )
    ENABLE_FOLLOW_UP = bool(cfg.get("enable_follow_up", True))
    FOLLOW_UP_TIMEOUT = int(cfg.get("follow_up_timeout", 4))
    return label


def start_neon(stop_event=None, pause_event=None, mode_event=None, on_exit=None, on_status=None):
    def notify(state, text=""):
        if on_status:
            on_status(state, text)

    calibrate_microphone()
    threading.Thread(target=preload_whisper, daemon=True).start()
    threading.Thread(target=preload_ai, daemon=True).start()

    if USE_WAKE_WORD and ENABLE_PUSH_TO_TALK:
        greeting = f"Neon is ready. Say Hey Neon or hold {PTT_KEY_LABEL} when you need me."
    elif USE_WAKE_WORD:
        greeting = "Neon is ready. Say Hey Neon when you need me."
    elif ENABLE_PUSH_TO_TALK:
        greeting = f"Neon is ready. Hold {PTT_KEY_LABEL} when you need me."
    else:
        greeting = "Hello! I am Neon, your personal assistant. How can I help you?"
 
    speak(greeting, should_interrupt=_make_speech_interrupter(stop_event, pause_event))
    barge_in_ptt = ENABLE_PUSH_TO_TALK and is_ptt_pressed()

    try:
        while not (stop_event and stop_event.is_set()):
            if mode_event and mode_event.is_set():
                mode_event.clear()
                label = _sync_mode_from_settings()
                print(f"\nNEON: Switched input mode to {label}.")

            if barge_in_ptt:
                trigger = "ptt"
                barge_in_ptt = False
            else:
                notify("idle")
                trigger = None

                if USE_WAKE_WORD:
                    trigger = wait_for_wake_word(
                        stop_event=stop_event,
                        pause_event=pause_event,
                        allow_ptt=ENABLE_PUSH_TO_TALK,
                        mode_event=mode_event,
                    )
                    if not trigger:
                        break
                elif ENABLE_PUSH_TO_TALK:
                    trigger = wait_for_ptt(
                        stop_event=stop_event,
                        pause_event=pause_event,
                        mode_event=mode_event,
                    )
                    if not trigger:
                        break

                if trigger == "mode_change":
                    if mode_event:
                        mode_event.clear()
                    label = _sync_mode_from_settings()
                    print(f"\nNEON: Switched input mode to {label}.")
                    continue

            if trigger == "ptt":
                command = (
                    record_while_held(
                        recognizer,
                        language=SPEECH_LANGUAGE,
                        on_start=lambda: notify("listening", "Listening..."),
                        on_stop=lambda: notify("thinking", "Processing..."),
                        on_error=lambda msg: speak(
                            msg,
                            on_start=lambda m=msg: notify("speaking", m),
                            should_interrupt=_make_speech_interrupter(stop_event, pause_event),
                        ),
                        stop_event=stop_event,
                    )
                    or ""
                )
            elif trigger == "wake_word":
                winsound.Beep(880, 120)
                notify("listening", "Listening...")
                command = listen(notify_on_unknown=True, timeout=5)
            else:
                if pause_event and pause_event.is_set():
                    time.sleep(0.2)
                    continue
                notify("listening", "Listening...")
                command = listen(notify_on_unknown=False, timeout=5)

            # Conversation loop (handles initial command + optional follow-ups)
            while command and not (stop_event and stop_event.is_set()):
                if command.lower().strip(" .!?,") in STOP_FOLLOW_UP_PHRASES:
                    break

                notify("thinking", command)
                t_cmd = time.perf_counter()
                response = execute_command(command)

                if response == "exit":
                    speak(
                        "Goodbye! Neon is shutting down.",
                        on_start=lambda: notify("speaking", "Goodbye!"),
                        should_interrupt=_make_speech_interrupter(stop_event, pause_event),
                    )
                    notify("idle")
                    return

                if response is None:
                    completed, response = speak_stream(
                        ask_ai_stream(command),
                        on_start=lambda: notify("speaking", "Speaking..."),
                        should_interrupt=_make_speech_interrupter(stop_event, pause_event),
                    )
                else:
                    print(f"[Timing] Router: {time.perf_counter() - t_cmd:.2f}s")
                    completed = speak(
                        response,
                        on_start=lambda r=response: notify("speaking", r),
                        should_interrupt=_make_speech_interrupter(stop_event, pause_event),
                    )

                if not completed:
                    if ENABLE_PUSH_TO_TALK and is_ptt_pressed():
                        barge_in_ptt = True
                    break

                if "say yes to confirm" in response.lower():
                    notify("followup", "Say yes to confirm...")
                    command = listen(notify_on_unknown=False, timeout=7)
                elif trigger == "ptt" or not (USE_WAKE_WORD and ENABLE_FOLLOW_UP):
                    break
                else:
                    notify("followup", "Anything else?")
                    command = listen(notify_on_unknown=False, timeout=FOLLOW_UP_TIMEOUT)

            if trigger == "ptt" and not barge_in_ptt:
                wait_for_ptt_release(stop_event=stop_event)

            if not barge_in_ptt:
                notify("idle")
    finally:
        stop_speaking()
        notify("idle")
        cleanup_wake_word()
        if on_exit:
            on_exit()
