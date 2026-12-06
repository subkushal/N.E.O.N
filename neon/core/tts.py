import ctypes
import io
import threading
import winsound

import numpy as np
import pyaudio
import pyttsx3
import soundfile as sf
from kokoro_onnx import Kokoro

from neon.paths import MODELS_DIR
from neon.settings import load_settings

_initial_settings = load_settings()

# Popular Kokoro voices:
# Male:   "am_michael", "am_adam", "bm_george" (British), "bm_lewis"
# Female: "af_heart", "af_bella", "af_sarah", "bf_emma" (British)
VOICE = _initial_settings.get("voice", "af_sarah")
SPEED = float(_initial_settings.get("speech_speed", 1.05))

VK_ESCAPE = 0x1B
PLAYBACK_FRAMES = 1024  # ~42ms per chunk at 24kHz for snappy speech interruption

_user32 = ctypes.windll.user32
_speak_lock = threading.Lock()
_stop_event = threading.Event()
_kokoro = None
_kokoro_checked = False
_offline_engine = None


def _is_escape_pressed() -> bool:
    return bool(_user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)


def stop_speaking():
    """Immediately stop any ongoing NEON speech playback."""
    _stop_event.set()
    try:
        winsound.PlaySound(None, winsound.SND_PURGE)
    except RuntimeError:
        pass


def _load_kokoro():
    global _kokoro, _kokoro_checked
    if _kokoro_checked:
        return _kokoro

    _kokoro_checked = True
    model_path = MODELS_DIR / "kokoro-v1.0.onnx"
    voices_path = MODELS_DIR / "voices-v1.0.bin"

    if not (model_path.is_file() and voices_path.is_file()):
        print("NEON: Kokoro model files not found—using pyttsx3 fallback.")
        return None

    print(f"NEON: Loading Kokoro neural voice ({VOICE})...")
    _kokoro = Kokoro(str(model_path), str(voices_path))
    return _kokoro


def _play_pcm_interruptible(samples, sample_rate: int, should_interrupt=None) -> bool:
    """Stream float32 audio samples via PyAudio in small chunks so playback can stop immediately."""
    pcm_bytes = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    chunk_bytes = PLAYBACK_FRAMES * 2  # 16-bit mono = 2 bytes per frame
    esc_held_at_start = _is_escape_pressed()

    pa = pyaudio.PyAudio()
    stream = None
    try:
        stream = pa.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=int(sample_rate),
            output=True,
            frames_per_buffer=PLAYBACK_FRAMES,
        )

        for offset in range(0, len(pcm_bytes), chunk_bytes):
            esc_now = _is_escape_pressed()
            if not esc_now:
                esc_held_at_start = False
            esc_triggered = esc_now and not esc_held_at_start

            if _stop_event.is_set() or esc_triggered or (should_interrupt and should_interrupt()):
                print("NEON: (Speech interrupted)")
                return False

            stream.write(pcm_bytes[offset:offset + chunk_bytes])

        return True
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


def _speak_pyttsx3(message: str, on_start=None, should_interrupt=None) -> bool:
    global _offline_engine
    com_initialized = False
    try:
        import comtypes
        comtypes.CoInitialize()
        com_initialized = True
    except Exception:
        pass

    try:
        if _offline_engine is None:
            _offline_engine = pyttsx3.init()
            _offline_engine.setProperty("rate", 180)
            _offline_engine.setProperty("volume", 1.0)

        interrupted = False
        esc_held_at_start = _is_escape_pressed()

        def _on_word(name, location, length):
            nonlocal interrupted, esc_held_at_start
            esc_now = _is_escape_pressed()
            if not esc_now:
                esc_held_at_start = False
            esc_triggered = esc_now and not esc_held_at_start

            if _stop_event.is_set() or esc_triggered or (should_interrupt and should_interrupt()):
                interrupted = True
                _offline_engine.stop()

        print(f"\nNEON: {message}")
        if on_start:
            on_start()

        token = _offline_engine.connect("started-word", _on_word)
        try:
            _offline_engine.say(message)
            _offline_engine.runAndWait()
        finally:
            _offline_engine.disconnect(token)

        if interrupted:
            print("NEON: (Speech interrupted)")
        return not interrupted
    finally:
        if com_initialized:
            try:
                import comtypes
                comtypes.CoUninitialize()
            except Exception:
                pass


def speak(message: str, on_start=None, should_interrupt=None) -> bool:
    """Speak a message aloud. Returns True if finished, False if interrupted."""
    if not message:
        return True

    with _speak_lock:
        _stop_event.clear()

        kokoro = _load_kokoro()
        if kokoro is None:
            return _speak_pyttsx3(message, on_start=on_start, should_interrupt=should_interrupt)

        try:
            current_settings = load_settings()
            voice = current_settings.get("voice", VOICE)
            speed = float(current_settings.get("speech_speed", SPEED))
            lang = "en-gb" if voice.startswith(("bm_", "bf_")) else "en-us"
            samples, sample_rate = kokoro.create(
                message, voice=voice, speed=speed, lang=lang
            )

            print(f"\nNEON: {message}")
            if on_start:
                on_start()

            try:
                return _play_pcm_interruptible(
                    samples, sample_rate, should_interrupt=should_interrupt
                )
            except OSError as audio_err:
                # Fallback to synchronous WAV playback if PyAudio output device fails
                print(f"PyAudio output error ({audio_err}), using synchronous playback.")
                buf = io.BytesIO()
                sf.write(buf, samples, sample_rate, format="WAV", subtype="PCM_16")
                winsound.PlaySound(buf.getvalue(), winsound.SND_MEMORY)
                return True

        except Exception as e:
            print(f"Kokoro TTS error ({e}), falling back to pyttsx3.")
            return _speak_pyttsx3(message, on_start=on_start, should_interrupt=should_interrupt)
