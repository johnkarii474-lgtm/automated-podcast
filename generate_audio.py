import os
import re
import sys
import time
import traceback
from pathlib import Path

import numpy as np
import onnxruntime as ort
import soundfile as sf
from kokoro_onnx import Kokoro

ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output" / "episode"
NARRATION_FILE = OUTPUT_DIR / "narration.txt"
AUDIO_FILE = OUTPUT_DIR / "podcast.wav"

# Preserve the existing female American English voice.
VOICE = os.getenv("KOKORO_VOICE", "af_heart")
LANGUAGE = "en-us"
SAMPLE_RATE = 24000
SILENCE_BETWEEN_SEGMENTS_SECONDS = 0.15
MAX_CHUNK_CHARACTERS = 500

MODEL_PATH = Path(os.getenv(
    "KOKORO_MODEL_PATH",
    str(Path.home() / ".cache" / "kokoro-onnx" / "kokoro-v1.0.int8.onnx"),
))
VOICES_PATH = Path(os.getenv(
    "KOKORO_VOICES_PATH",
    str(Path.home() / ".cache" / "kokoro-onnx" / "voices-v1.0.bin"),
))
CPU_THREADS = max(
    1,
    min(int(os.getenv("KOKORO_ONNX_THREADS", "2")), os.cpu_count() or 1),
)


def split_narration(text, limit=MAX_CHUNK_CHARACTERS):
    """Split at sentence/word boundaries to stay within the model context."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks = []

    for paragraph in paragraphs:
        sentences = re.split(r"(?<=[.!?])\s+", paragraph)
        current = ""

        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue

            if len(sentence) > limit:
                for word in sentence.split():
                    candidate = f"{current} {word}".strip()
                    if len(candidate) > limit and current:
                        chunks.append(current)
                        current = word
                    else:
                        current = candidate
                continue

            candidate = f"{current} {sentence}".strip()
            if len(candidate) > limit and current:
                chunks.append(current)
                current = sentence
            else:
                current = candidate

        if current:
            chunks.append(current)

    return chunks


def main():
    if not NARRATION_FILE.exists():
        raise FileNotFoundError(
            f"Narration file not found: {NARRATION_FILE}. "
            "Generate and validate the script first."
        )

    narration = NARRATION_FILE.read_text(encoding="utf-8").strip()
    if not narration:
        raise ValueError("The narration file is empty.")

    if not MODEL_PATH.is_file():
        raise FileNotFoundError(f"Kokoro ONNX model not found: {MODEL_PATH}")
    if not VOICES_PATH.is_file():
        raise FileNotFoundError(f"Kokoro voice pack not found: {VOICES_PATH}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    chunks = split_narration(narration)
    if not chunks:
        raise ValueError("Narration produced no audio chunks.")

    print("=" * 60, flush=True)
    print("KOKORO ONNX PODCAST AUDIO GENERATOR", flush=True)
    print(f"Voice: {VOICE} ({LANGUAGE})", flush=True)
    print(f"Narration characters: {len(narration)}", flush=True)
    print(f"Text chunks: {len(chunks)}", flush=True)
    print(f"ONNX CPU threads: {CPU_THREADS}", flush=True)
    print(f"Model: {MODEL_PATH.name}", flush=True)
    print("=" * 60, flush=True)

    print("Loading the quantized ONNX model once...", flush=True)
    options = ort.SessionOptions()
    options.intra_op_num_threads = CPU_THREADS
    options.inter_op_num_threads = 1
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    session = ort.InferenceSession(
        str(MODEL_PATH),
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )
    pipeline = Kokoro.from_session(session, str(VOICES_PATH))
    print("Kokoro ONNX is ready. Generating narration...", flush=True)

    temporary_audio = OUTPUT_DIR / "podcast_building.wav"
    temporary_audio.unlink(missing_ok=True)
    segment_count = 0
    total_samples = 0
    started = time.monotonic()

    try:
        with sf.SoundFile(
            str(temporary_audio),
            mode="w",
            samplerate=SAMPLE_RATE,
            channels=1,
            subtype="PCM_16",
        ) as audio_file:
            for index, chunk in enumerate(chunks, start=1):
                samples, sample_rate = pipeline.create(
                    chunk,
                    voice=VOICE,
                    speed=1.0,
                    lang=LANGUAGE,
                )

                if sample_rate != SAMPLE_RATE:
                    raise RuntimeError(
                        f"Unexpected sample rate {sample_rate}; expected {SAMPLE_RATE}."
                    )

                samples = np.asarray(samples, dtype=np.float32).reshape(-1)
                if samples.size == 0:
                    raise RuntimeError(f"Kokoro returned empty audio for chunk {index}.")

                if segment_count:
                    silence_samples = int(
                        SAMPLE_RATE * SILENCE_BETWEEN_SEGMENTS_SECONDS
                    )
                    audio_file.write(np.zeros(silence_samples, dtype=np.float32))
                    total_samples += silence_samples

                audio_file.write(samples)
                segment_count += 1
                total_samples += samples.size

                if index == 1 or index % 10 == 0 or index == len(chunks):
                    elapsed = time.monotonic() - started
                    audio_minutes = total_samples / SAMPLE_RATE / 60
                    print(
                        f"Chunks generated: {index}/{len(chunks)} | "
                        f"Audio created: {audio_minutes:.1f} minutes | "
                        f"Elapsed: {elapsed / 60:.1f} minutes",
                        flush=True,
                    )

            audio_file.flush()

        if segment_count == 0 or not temporary_audio.exists():
            raise RuntimeError("Kokoro did not generate a valid audio recording.")

        with sf.SoundFile(str(temporary_audio), mode="r") as check:
            duration_seconds = len(check) / check.samplerate
            if check.samplerate != SAMPLE_RATE or check.channels != 1:
                raise RuntimeError("Generated WAV failed audio format validation.")

        os.replace(str(temporary_audio), str(AUDIO_FILE))

        print("", flush=True)
        print("=" * 60, flush=True)
        print("PODCAST AUDIO GENERATION COMPLETE", flush=True)
        print(f"Voice: {VOICE}", flush=True)
        print(f"Chunks processed: {segment_count}", flush=True)
        print(f"Audio duration: {duration_seconds / 60:.1f} minutes", flush=True)
        print(
            f"Processing time: {(time.monotonic() - started) / 60:.1f} minutes",
            flush=True,
        )
        print(f"Audio file: {AUDIO_FILE}", flush=True)
        print(
            f"File size: {AUDIO_FILE.stat().st_size / (1024 * 1024):.2f} MB",
            flush=True,
        )
        print("=" * 60, flush=True)

    finally:
        temporary_audio.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        print("Full traceback follows:", file=sys.stderr, flush=True)
        traceback.print_exc(file=sys.stderr)
        sys.exit(1)
