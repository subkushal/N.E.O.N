import json
import os
import threading
import time

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import numpy as np
import speech_recognition as sr

from neon.paths import CONFIG_DIR, MODELS_DIR
from neon.settings import load_settings

_model_lock = threading.Lock()
_whisper_model = None
_whisper_model_name = None
_cuda_broken = False


def _load_contact_names(max_names: int = 50):
    """Return unique real contact names from contacts.json + whatsapp_cache.json for Whisper biasing."""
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

    return seen[:max_names]


def _build_initial_prompt() -> str:
    contacts = _load_contact_names()
    contact_hint = ", ".join(contacts) if contacts else "Mom, Dad"
    return (
        f"Neon desktop assistant commands. Contacts: {contact_hint}. "
        "Common commands: open WhatsApp chat of Mom, voice call, video call, end call, "
        "send WhatsApp message saying, open Chrome, open Brave, open YouTube in Brave, "
        "Google, volume, brightness, take a screenshot, lock PC, new conversation."
    )


def _create_whisper_model(WhisperModel, model_name: str, download_dir: str, device: str, compute_type: str):
    try:
        return WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            download_root=download_dir,
            local_files_only=True,
        )
    except Exception:
        return WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            download_root=download_dir,
            local_files_only=False,
        )


def _get_whisper_model(model_name: str, force_cpu: bool = False):
    """Load and cache faster-whisper model cleanly on CPU (or CUDA if available)."""
    global _whisper_model, _whisper_model_name, _cuda_broken

    with _model_lock:
        if force_cpu:
            _cuda_broken = True
            _whisper_model = None

        if _whisper_model is not None and _whisper_model_name == model_name:
            return _whisper_model

        from faster_whisper import WhisperModel

        download_dir = MODELS_DIR / "whisper"
        download_dir.mkdir(parents=True, exist_ok=True)

        print(f"NEON: Loading offline Whisper speech model ({model_name})...")
        use_cuda = False
        if not _cuda_broken and not force_cpu:
            try:
                import ctranslate2
                use_cuda = ctranslate2.get_cuda_device_count() > 0
            except Exception:
                use_cuda = False

        if use_cuda:
            try:
                _whisper_model = _create_whisper_model(
                    WhisperModel, model_name, str(download_dir), "cuda", "float16"
                )
                _whisper_model_name = model_name
                print(f"NEON: Whisper ({model_name}, CUDA) ready.")
                return _whisper_model
            except Exception as cuda_err:
                _cuda_broken = True
                print(f"NEON: CUDA Whisper unavailable ({cuda_err}), using CPU int8.")

        _whisper_model = _create_whisper_model(
            WhisperModel, model_name, str(download_dir), "cpu", "int8"
        )
        _whisper_model_name = model_name
        print(f"NEON: Whisper ({model_name}, CPU int8) ready.")
        return _whisper_model


def preload_whisper():
    """Preload the configured Whisper model in the background at startup."""
    cfg = load_settings()
    engine = str(cfg.get("stt_engine", "google_first")).lower().strip()
    if engine == "google":
        return
    model_name = str(cfg.get("whisper_model", "small")).strip() or "small"
    try:
        model = _get_whisper_model(model_name)
        if not _cuda_broken:
            # Verify CUDA runtime DLLs (e.g., cublas64_12.dll) actually work; fallback to CPU if not
            try:
                list(model.transcribe(np.zeros(1600, dtype=np.float32), language="en")[0])
            except Exception as cuda_rt_err:
                print(f"NEON: CUDA runtime unavailable ({cuda_rt_err}), switching to CPU int8.")
                _get_whisper_model(model_name, force_cpu=True)
    except Exception as e:
        print(f"NEON: Could not preload Whisper ({e})—will use Google STT fallback.")


def _transcribe_with_whisper(audio_data: sr.AudioData, model_name: str) -> str:
    raw_16k = audio_data.get_raw_data(convert_rate=16000, convert_width=2)
    samples = np.frombuffer(raw_16k, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return ""

    model = _get_whisper_model(model_name)
    try:
        segments, _ = model.transcribe(
            samples,
            language="en",
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=_build_initial_prompt(),
        )
        return " ".join(seg.text.strip() for seg in segments if seg.text).strip()
    except Exception as err:
        if not _cuda_broken:
            print(f"NEON: Whisper CUDA error ({err}), switching to CPU int8...")
            model = _get_whisper_model(model_name, force_cpu=True)
            segments, _ = model.transcribe(
                samples,
                language="en",
                beam_size=1,
                vad_filter=True,
                condition_on_previous_text=False,
                initial_prompt=_build_initial_prompt(),
            )
            return " ".join(seg.text.strip() for seg in segments if seg.text).strip()
        raise


GOOGLE_STT_TIMEOUT = 6


def _transcribe_with_google(recognizer: sr.Recognizer, audio_data: sr.AudioData, language: str) -> str:
    prev_timeout = getattr(recognizer, "operation_timeout", None)
    if prev_timeout is None:
        recognizer.operation_timeout = GOOGLE_STT_TIMEOUT
    try:
        text = (recognizer.recognize_google(audio_data, language=language) or "").strip()
        if not text:
            raise sr.UnknownValueError()
        return text
    finally:
        if prev_timeout is None:
            recognizer.operation_timeout = None


def _run_whisper(audio_data: sr.AudioData, model_name: str) -> str:
    text = _transcribe_with_whisper(audio_data, model_name)
    if not text:
        raise sr.UnknownValueError()
    return text


def transcribe_audio(recognizer: sr.Recognizer, audio_data: sr.AudioData, language: str = "en-IN") -> str:
    """Transcribe AudioData using Google STT (en-IN) first or offline Whisper, with fallback."""
    t0 = time.perf_counter()
    cfg = load_settings()
    engine = str(cfg.get("stt_engine", "google_first")).lower().strip()
    model_name = str(cfg.get("whisper_model", "small")).strip() or "small"

    if engine == "google_first":
        try:
            text = _transcribe_with_google(recognizer, audio_data, language)
            print(f"[Timing] STT (google {language}): {time.perf_counter() - t0:.2f}s")
            return text
        except sr.UnknownValueError:
            raise
        except Exception as e:
            print(f"NEON: Google STT unavailable ({e}), falling back to offline Whisper.")
            try:
                t_wh = time.perf_counter()
                text = _run_whisper(audio_data, model_name)
                print(f"[Timing] STT (whisper fallback {model_name}): {time.perf_counter() - t_wh:.2f}s")
                return text
            except sr.UnknownValueError:
                raise
            except Exception as whisper_err:
                raise sr.RequestError(f"Offline Whisper STT failed: {whisper_err}") from whisper_err

    if engine in ("whisper", "auto"):
        try:
            text = _run_whisper(audio_data, model_name)
            print(f"[Timing] STT (whisper {model_name}): {time.perf_counter() - t0:.2f}s")
            return text
        except sr.UnknownValueError:
            raise
        except Exception as e:
            print(f"NEON: Whisper STT error ({e}), falling back to Google STT.")

    text = _transcribe_with_google(recognizer, audio_data, language)
    print(f"[Timing] STT (google {language}): {time.perf_counter() - t0:.2f}s")
    return text
