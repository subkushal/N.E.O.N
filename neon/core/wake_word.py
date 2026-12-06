import audioop
import json
import time

import pyaudio
from vosk import KaldiRecognizer, Model, SetLogLevel

from neon.core.push_to_talk import (
    PTT_KEY_LABEL,
    is_ptt_pressed,
    wait_for_ptt_release,
)
from neon.settings import load_settings, resolve_input_device

# Silence verbose Vosk C++ logs
SetLogLevel(-1)

SAMPLE_RATE = 16000
CHUNK_SIZE = 1600  # 0.10s chunks for snappy wake-word & push-to-talk reaction
MIC_GAIN = float(load_settings().get("wake_mic_gain", 2.5))  # Boosts quiet voices

WAKE_PHRASES = [
    "hey neon",
    "hi neon",
    "okay neon",
    "hey leon",
    "hi leon",
    "neon",
]
GRAMMAR = json.dumps(WAKE_PHRASES + ["[unk]"])

_model = None


def _get_model():
    global _model
    if _model is None:
        print("NEON: Loading offline wake-word model...")
        _model = Model(lang="en-in")
    return _model


def _contains_wake_phrase(text: str) -> bool:
    text = text.lower().strip()
    return any(phrase in text for phrase in WAKE_PHRASES)


def wait_for_wake_word(stop_event=None, pause_event=None, allow_ptt=True, mode_event=None):
    """
    Listen 100% offline using Vosk grammar mode until 'Hey Neon' is heard
    or the Push-to-Talk key is held down.

    Returns:
        "wake_word"   when triggered by voice
        "ptt"         when triggered by holding the Push-to-Talk key
        "mode_change" when mode_event is set
        None          when stop_event is set
    """
    model = _get_model()

    while True:
        if stop_event and stop_event.is_set():
            return None
        if mode_event and mode_event.is_set():
            return "mode_change"

        if pause_event and pause_event.is_set():
            time.sleep(0.2)
            continue

        if allow_ptt and is_ptt_pressed():
            print("\nNEON ACTIVATED! (Push-to-Talk)")
            return "ptt"

        rec = KaldiRecognizer(model, SAMPLE_RATE, GRAMMAR)
        pa = pyaudio.PyAudio()
        stream = None
        mic_error = False

        try:
            device_idx = resolve_input_device(pa, load_settings().get("mic_device"))
            stream = pa.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=SAMPLE_RATE,
                input=True,
                input_device_index=device_idx,
                frames_per_buffer=CHUNK_SIZE,
            )
            stream.start_stream()
            hint = f" (or hold {PTT_KEY_LABEL})" if allow_ptt else ""
            print(f"\nNEON: Listening offline for 'Hey Neon'{hint}...")

            while True:
                if stop_event and stop_event.is_set():
                    return None
                if mode_event and mode_event.is_set():
                    return "mode_change"
                if pause_event and pause_event.is_set():
                    break  # Release mic while paused
                if allow_ptt and is_ptt_pressed():
                    print("\nNEON ACTIVATED! (Push-to-Talk)")
                    return "ptt"

                data = stream.read(CHUNK_SIZE, exception_on_overflow=False)

                # Boost quiet mic audio so normal speaking volume triggers cleanly
                if MIC_GAIN != 1.0:
                    data = audioop.mul(data, 2, MIC_GAIN)

                if rec.AcceptWaveform(data):
                    text = json.loads(rec.Result()).get("text", "")
                else:
                    text = json.loads(rec.PartialResult()).get("partial", "")

                if text and text != "[unk]":
                    print(f"Heard (offline): {text}")

                if _contains_wake_phrase(text):
                    print(f"\nNEON ACTIVATED! (heard: {text})")
                    return "wake_word"
        except OSError as e:
            mic_error = True
            print(f"\nNEON: Microphone unavailable ({e}) — retrying in 2s...")
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                except OSError:
                    pass
                try:
                    stream.close()
                except OSError:
                    pass
            pa.terminate()

        if mic_error:
            for _ in range(10):
                if stop_event and stop_event.is_set():
                    return None
                if mode_event and mode_event.is_set():
                    return "mode_change"
                if pause_event and pause_event.is_set():
                    break
                if allow_ptt and is_ptt_pressed():
                    print("\nNEON ACTIVATED! (Push-to-Talk)")
                    return "ptt"
                time.sleep(0.2)


def cleanup_wake_word():
    """Kept for compatibility with runner.py."""
    pass


if __name__ == "__main__":
    try:
        while True:
            trigger = wait_for_wake_word()
            if trigger:
                print(f"Detected ({trigger})! Try again or press Ctrl+C to stop.")
                if trigger == "ptt":
                    wait_for_ptt_release()
    except KeyboardInterrupt:
        print("\nStopped.")
