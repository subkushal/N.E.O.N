import audioop
import ctypes
import time
import winsound

import numpy as np
import pyaudio
import speech_recognition as sr

from neon.core.stt import transcribe_audio
from neon.settings import load_settings, resolve_input_device, resolve_ptt_key

_settings = load_settings()

# Windows virtual-key codes:
#   0xA3 = Right Ctrl (recommended so Left Ctrl+C/V/S never trigger NEON)
#   0xA2 = Left Ctrl
#   0x78 = F9  |  0x79 = F10 (good alternatives on compact laptops without Right Ctrl)
#   0x11 = Either Ctrl
PTT_VK_CODE, PTT_KEY_LABEL = resolve_ptt_key(_settings.get("ptt_key", "right_ctrl"))

SAMPLE_RATE = 16000
CHANNELS = 1
CHUNK_SIZE = 1024
MIC_GAIN = float(_settings.get("ptt_mic_gain", 2.0))
TARGET_PEAK = 18000         # Auto-boost quiet speech up to ~55% of 16-bit full scale
MAX_AUTO_GAIN = 4.5         # Cap amplification so room noise isn't over-amplified
MIN_HOLD_SECONDS = 0.25     # Ignore accidental quick taps
TAIL_RECORD_SECONDS = 0.45  # Keep recording briefly after key release so final words aren't clipped
MAX_HOLD_SECONDS = 45.0     # Safety cap

_user32 = ctypes.windll.user32


def is_ptt_pressed():
    """Return True while the Push-to-Talk key is physically held down."""
    return bool(_user32.GetAsyncKeyState(PTT_VK_CODE) & 0x8000)


def wait_for_ptt_release(stop_event=None, poll_interval=0.05):
    """Block until the Push-to-Talk key is released (prevents double-triggering)."""
    while is_ptt_pressed():
        if stop_event and stop_event.is_set():
            return
        time.sleep(poll_interval)


def wait_for_ptt(stop_event=None, pause_event=None, mode_event=None, poll_interval=0.05):
    """Wait for Push-to-Talk press without loading Vosk (used when wake word is disabled)."""
    print(f"\nNEON: Push-to-Talk ready (hold {PTT_KEY_LABEL})...")
    while True:
        if stop_event and stop_event.is_set():
            return None
        if mode_event and mode_event.is_set():
            return "mode_change"
        if pause_event and pause_event.is_set():
            time.sleep(0.2)
            continue
        if is_ptt_pressed():
            print("\nNEON ACTIVATED! (Push-to-Talk)")
            return "ptt"
        time.sleep(poll_interval)


def _play_beep(freq, duration_ms):
    try:
        winsound.Beep(freq, duration_ms)
    except RuntimeError:
        pass


def _clean_pcm16(raw_audio: bytes) -> bytes:
    """Remove DC offset and sub-80Hz fan/AC rumble from 16kHz 16-bit mono PCM."""
    if not raw_audio:
        return raw_audio

    samples = np.frombuffer(raw_audio, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return raw_audio

    samples -= float(samples.mean())

    # Subtract a ~12.5ms local running mean (~80Hz high-pass) to strip fan/AC rumble
    window = 201
    if samples.size > window:
        half = window // 2
        padded = np.pad(samples, (half, half), mode="edge")
        cumsum = np.concatenate(([0.0], np.cumsum(padded, dtype=np.float64)))
        low_freq = (cumsum[window:] - cumsum[:-window]) / float(window)
        samples = samples - low_freq.astype(np.float32)

    return np.clip(samples, -32768.0, 32767.0).astype(np.int16).tobytes()


def _normalize_pcm16(raw_audio: bytes, min_gain: float = 1.0) -> bytes:
    """Boost quiet 16-bit PCM recordings cleanly without clipping loud speech."""
    if not raw_audio:
        return raw_audio

    peak = audioop.max(raw_audio, 2)
    if peak <= 200:
        gain = min_gain
    elif peak < TARGET_PEAK:
        auto_gain = min(MAX_AUTO_GAIN, TARGET_PEAK / float(peak))
        gain = max(min_gain, auto_gain)
    else:
        gain = 1.0

    # Clamp gain so loud peaks don't clip past 32767
    if peak > 0 and gain > 1.0:
        gain = min(gain, 31000.0 / float(peak))

    if abs(gain - 1.0) > 0.05:
        return audioop.mul(raw_audio, 2, gain)
    return raw_audio


def record_while_held(
    recognizer,
    language="en-IN",
    on_start=None,
    on_stop=None,
    on_error=None,
    stop_event=None,
):
    """
    Pre-open mic stream, play a short start beep, record while PTT is held (plus a
    0.45s tail after release), filter rumble, normalize volume, and transcribe.
    """
    if on_start:
        on_start()

    pa = pyaudio.PyAudio()
    stream = None
    frames = []
    start_time = time.monotonic()

    try:
        device_idx = resolve_input_device(pa, load_settings().get("mic_device"))
        stream = pa.open(
            format=pyaudio.paInt16,
            channels=CHANNELS,
            rate=SAMPLE_RATE,
            input=True,
            input_device_index=device_idx,
            frames_per_buffer=CHUNK_SIZE,
            start=False,
        )

        # Short beep while stream is already initialized, before starting capture
        _play_beep(900, 40)

        if not is_ptt_pressed() or (stop_event and stop_event.is_set()):
            return None

        stream.start_stream()
        start_time = time.monotonic()
        print(f"\nNEON: Push-to-Talk listening (release {PTT_KEY_LABEL} when done)...")
        release_deadline = None

        while True:
            if stop_event and stop_event.is_set():
                return None

            now = time.monotonic()
            if now - start_time >= MAX_HOLD_SECONDS:
                break

            if is_ptt_pressed():
                release_deadline = None
            else:
                hold_elapsed = now - start_time
                if hold_elapsed < MIN_HOLD_SECONDS:
                    break
                if release_deadline is None:
                    release_deadline = now + TAIL_RECORD_SECONDS
                elif now >= release_deadline:
                    break

            data = stream.read(CHUNK_SIZE, exception_on_overflow=False)
            frames.append(data)
    except OSError as e:
        print(f"NEON: Microphone unavailable ({e}).")
        if on_error:
            on_error("Microphone is unavailable.")
        return None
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

    duration = time.monotonic() - start_time

    if duration < MIN_HOLD_SECONDS or not frames:
        return None

    # Soft closing beep and processing callback only for valid recordings
    _play_beep(600, 55)
    if on_stop:
        on_stop()

    cleaned_audio = _clean_pcm16(b"".join(frames))
    raw_audio = _normalize_pcm16(cleaned_audio, min_gain=MIC_GAIN)
    audio_data = sr.AudioData(raw_audio, SAMPLE_RATE, 2)  # 2 bytes = 16-bit PCM

    try:
        text = transcribe_audio(recognizer, audio_data, language=language)
        print(f"You (PTT): {text}")
        return text
    except sr.UnknownValueError:
        print("NEON: Didn't catch that.")
        if on_error:
            on_error("Sorry, I didn't understand.")
        return None
    except sr.RequestError as e:
        print(f"NEON: Speech recognition error: {e}")
        if on_error:
            on_error("Speech recognition service is unavailable.")
        return None
