import ctypes
import io
import queue
import re
import threading
import time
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
ENABLE_FIRST_CLAUSE_SPLIT = True
FIRST_CLAUSE_MIN_WORDS = 8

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


SENTENCE_SPLIT_RE = re.compile(
    r"(?<=[!?])\s+|(?<!\d\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bDr\.)(?<=[.])\s+|\n+"
)
CLAUSE_SPLIT_RE = re.compile(r"[,;:]\s+|—\s*")


def _split_sentences(text: str) -> list[str]:
    """Split text into speakable sentence chunks without breaking decimals or abbreviations."""
    clean = text.strip()
    if not clean:
        return []
    parts = SENTENCE_SPLIT_RE.split(clean)
    chunks = []
    for part in parts:
        piece = part.strip()
        if not piece:
            continue
        if chunks and len(piece) < 12:
            chunks[-1] = f"{chunks[-1]} {piece}"
        else:
            chunks.append(piece)
    return chunks or [clean]


def iter_streaming_sentences(text_stream, on_chunk=None):
    """Yield complete sentences (and optional first long clause) from a live text stream."""
    buf = ""
    is_first_chunk = True
    try:
        for delta in text_stream:
            if not delta:
                continue
            if on_chunk:
                on_chunk(delta)
            buf += delta

            while True:
                match = SENTENCE_SPLIT_RE.search(buf)
                if match:
                    sentence = buf[:match.start()].strip()
                    buf = buf[match.end():]
                    if sentence:
                        is_first_chunk = False
                        yield sentence
                    continue

                if ENABLE_FIRST_CLAUSE_SPLIT and is_first_chunk:
                    clause_sent = None
                    for c_match in CLAUSE_SPLIT_RE.finditer(buf):
                        candidate = buf[:c_match.end()].strip()
                        if len(candidate.split()) >= FIRST_CLAUSE_MIN_WORDS:
                            clause_sent = (candidate, c_match.end())
                            break
                    if clause_sent:
                        text_out, cut_idx = clause_sent
                        buf = buf[cut_idx:]
                        is_first_chunk = False
                        yield text_out
                        continue

                break

        tail = buf.strip()
        if tail:
            yield tail
    finally:
        close_fn = getattr(text_stream, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass


def _play_samples_on_stream(stream, samples, should_interrupt=None, esc_held_at_start: bool = False) -> tuple[bool, bool]:
    """Write float32 samples to an open PyAudio output stream in interruptible chunks."""
    pcm_bytes = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    chunk_bytes = PLAYBACK_FRAMES * 2  # 16-bit mono = 2 bytes per frame

    for offset in range(0, len(pcm_bytes), chunk_bytes):
        esc_now = _is_escape_pressed()
        if not esc_now:
            esc_held_at_start = False
        esc_triggered = esc_now and not esc_held_at_start

        if _stop_event.is_set() or esc_triggered or (should_interrupt and should_interrupt()):
            print("NEON: (Speech interrupted)")
            return False, esc_held_at_start

        stream.write(pcm_bytes[offset:offset + chunk_bytes])

    return True, esc_held_at_start


def _play_pcm_interruptible(samples, sample_rate: int, should_interrupt=None) -> bool:
    """Stream float32 audio samples via PyAudio in small chunks so playback can stop immediately."""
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
        ok, _ = _play_samples_on_stream(
            stream, samples, should_interrupt=should_interrupt, esc_held_at_start=esc_held_at_start
        )
        return ok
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


def _speak_kokoro_single(kokoro, message: str, voice: str, speed: float, lang: str, t0: float, on_start=None, should_interrupt=None) -> bool:
    samples, sample_rate = kokoro.create(message, voice=voice, speed=speed, lang=lang)
    print(f"[Timing] TTS first audio: {time.perf_counter() - t0:.2f}s (1 chunk)")
    if on_start:
        on_start()
    try:
        return _play_pcm_interruptible(samples, sample_rate, should_interrupt=should_interrupt)
    except OSError as audio_err:
        print(f"PyAudio output error ({audio_err}), using synchronous playback.")
        buf = io.BytesIO()
        sf.write(buf, samples, sample_rate, format="WAV", subtype="PCM_16")
        winsound.PlaySound(buf.getvalue(), winsound.SND_MEMORY)
        return True


def _speak_kokoro_pipelined(
    kokoro,
    chunks,
    voice: str,
    speed: float,
    lang: str,
    t0: float,
    on_start=None,
    should_interrupt=None,
    print_timing: bool = True,
) -> tuple[bool, int, float, float, float]:
    """Synthesize sentence N+1 in parallel while sentence N plays over a single PyAudio stream."""
    audio_q = queue.Queue(maxsize=2)
    abort_synth = threading.Event()
    chunk_count = 0
    first_sentence_sec = 0.0
    first_kokoro_sec = 0.0

    def _put_item(item):
        while not (abort_synth.is_set() or _stop_event.is_set()):
            try:
                audio_q.put(item, timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def _producer():
        nonlocal chunk_count, first_sentence_sec, first_kokoro_sec
        try:
            for chunk in chunks:
                if abort_synth.is_set() or _stop_event.is_set():
                    break
                piece = str(chunk).strip()
                if not piece:
                    continue
                chunk_count += 1
                if chunk_count == 1:
                    first_sentence_sec = time.perf_counter() - t0
                t_synth = time.perf_counter()
                samples, sample_rate = kokoro.create(piece, voice=voice, speed=speed, lang=lang)
                if chunk_count == 1:
                    first_kokoro_sec = time.perf_counter() - t_synth
                if not _put_item(("audio", samples, sample_rate)):
                    break
            _put_item(("done", None, None))
        except Exception as err:
            _put_item(("error", err, None))
        finally:
            close_fn = getattr(chunks, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    synth_thread = threading.Thread(target=_producer, daemon=True)
    synth_thread.start()

    pa = None
    stream = None
    use_winsound_fallback = False
    played_any = False
    first_audio_elapsed = 0.0
    esc_held_at_start = _is_escape_pressed()

    try:
        while True:
            kind, payload, sample_rate = audio_q.get()
            if kind == "done":
                return True, chunk_count, first_audio_elapsed, first_sentence_sec, first_kokoro_sec
            if kind == "error":
                if not played_any:
                    raise payload
                print(f"\nKokoro chunk error: {payload}")
                return True, chunk_count, first_audio_elapsed, first_sentence_sec, first_kokoro_sec

            if not played_any:
                played_any = True
                first_audio_elapsed = time.perf_counter() - t0
                if print_timing:
                    print(f"[Timing] TTS first audio: {first_audio_elapsed:.2f}s (streaming)")
                if on_start:
                    on_start()
                try:
                    pa = pyaudio.PyAudio()
                    stream = pa.open(
                        format=pyaudio.paInt16,
                        channels=1,
                        rate=int(sample_rate),
                        output=True,
                        frames_per_buffer=PLAYBACK_FRAMES,
                    )
                except OSError as audio_err:
                    print(f"\nPyAudio output error ({audio_err}), using synchronous playback.")
                    use_winsound_fallback = True
                    if pa is not None:
                        pa.terminate()
                        pa = None

            if use_winsound_fallback:
                if _stop_event.is_set() or (should_interrupt and should_interrupt()):
                    print("\nNEON: (Speech interrupted)")
                    return False, chunk_count, first_audio_elapsed, first_sentence_sec, first_kokoro_sec
                buf = io.BytesIO()
                sf.write(buf, payload, sample_rate, format="WAV", subtype="PCM_16")
                winsound.PlaySound(buf.getvalue(), winsound.SND_MEMORY)
            else:
                ok, esc_held_at_start = _play_samples_on_stream(
                    stream,
                    payload,
                    should_interrupt=should_interrupt,
                    esc_held_at_start=esc_held_at_start,
                )
                if not ok:
                    return False, chunk_count, first_audio_elapsed, first_sentence_sec, first_kokoro_sec
    finally:
        abort_synth.set()
        if stream is not None:
            try:
                stream.stop_stream()
            except OSError:
                pass
            try:
                stream.close()
            except OSError:
                pass
        if pa is not None:
            pa.terminate()
        synth_thread.join(timeout=1.5)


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
            t0 = time.perf_counter()
            current_settings = load_settings()
            voice = current_settings.get("voice", VOICE)
            speed = float(current_settings.get("speech_speed", SPEED))
            lang = "en-gb" if voice.startswith(("bm_", "bf_")) else "en-us"
            chunks = _split_sentences(message)

            print(f"\nNEON: {message}")
            if len(chunks) <= 1:
                return _speak_kokoro_single(
                    kokoro,
                    chunks[0] if chunks else message,
                    voice,
                    speed,
                    lang,
                    t0,
                    on_start=on_start,
                    should_interrupt=should_interrupt,
                )

            ok, _, _, _, _ = _speak_kokoro_pipelined(
                kokoro,
                chunks,
                voice,
                speed,
                lang,
                t0,
                on_start=on_start,
                should_interrupt=should_interrupt,
                print_timing=True,
            )
            return ok

        except Exception as e:
            print(f"Kokoro TTS error ({e}), falling back to pyttsx3.")
            return _speak_pyttsx3(message, on_start=on_start, should_interrupt=should_interrupt)


def speak_stream(text_stream, on_start=None, should_interrupt=None) -> tuple[bool, str]:
    """Stream text chunks straight into Kokoro TTS sentence-by-sentence."""
    with _speak_lock:
        _stop_event.clear()

        collected = []
        kokoro = _load_kokoro()
        if kokoro is None:
            full_text = "".join(part for part in text_stream if part).strip()
            if not full_text:
                return True, ""
            return _speak_pyttsx3(full_text, on_start=on_start, should_interrupt=should_interrupt), full_text

        t0 = time.perf_counter()
        printed_header = False

        def _on_chunk(delta: str):
            nonlocal printed_header
            if not printed_header:
                printed_header = True
                print("\nNEON: ", end="", flush=True)
            collected.append(delta)
            print(delta, end="", flush=True)

        try:
            current_settings = load_settings()
            voice = current_settings.get("voice", VOICE)
            speed = float(current_settings.get("speech_speed", SPEED))
            lang = "en-gb" if voice.startswith(("bm_", "bf_")) else "en-us"

            sentence_iter = iter_streaming_sentences(text_stream, on_chunk=_on_chunk)
            ok, chunk_count, first_audio_elapsed, first_sentence_sec, first_kokoro_sec = _speak_kokoro_pipelined(
                kokoro,
                sentence_iter,
                voice,
                speed,
                lang,
                t0,
                on_start=on_start,
                should_interrupt=should_interrupt,
                print_timing=False,
            )
            if printed_header:
                print()
            if chunk_count > 0:
                print(
                    f"[Timing] Sentence 1 ready: {first_sentence_sec:.2f}s | "
                    f"Kokoro synth: {first_kokoro_sec:.2f}s | "
                    f"First audio: {first_audio_elapsed:.2f}s "
                    f"({chunk_count} chunk{'s' if chunk_count != 1 else ''}, total {time.perf_counter() - t0:.2f}s)"
                )
            return ok, "".join(collected).strip()

        except Exception as e:
            if printed_header:
                print()
            remaining = "".join(part for part in text_stream if part)
            full_text = ("".join(collected) + remaining).strip()
            if not full_text:
                return True, ""
            print(f"Kokoro TTS error ({e}), falling back to pyttsx3.")
            return _speak_pyttsx3(full_text, on_start=on_start, should_interrupt=should_interrupt), full_text
