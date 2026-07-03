from __future__ import annotations

import argparse
import sys
import time
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

import pyaudiowpatch as pyaudio

OUTPUT_DIR = Path("outputs")
MODEL_DIR = Path("models")
CHUNK_SIZE = 1024
SAMPLE_FORMAT = pyaudio.paInt16


def timestamp_slug() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


def format_time(seconds: float) -> str:
    seconds = max(0, seconds)
    whole_seconds = int(seconds)
    millis = int((seconds - whole_seconds) * 1000)
    minutes, sec = divmod(whole_seconds, 60)
    hours, minute = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}:{minute:02d}:{sec:02d}.{millis:03d}"
    return f"{minute:02d}:{sec:02d}.{millis:03d}"


def ensure_output_dir() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def list_devices() -> None:
    audio = pyaudio.PyAudio()
    try:
        print("Audio devices:\n")
        for index in range(audio.get_device_count()):
            info = audio.get_device_info_by_index(index)
            host_api = audio.get_host_api_info_by_index(info["hostApi"])
            loopback = " loopback" if info.get("isLoopbackDevice") else ""
            print(
                f"[{index}] {info['name']}"
                f" | host={host_api['name']}"
                f" | in={info['maxInputChannels']}"
                f" | out={info['maxOutputChannels']}"
                f" | rate={int(info['defaultSampleRate'])}"
                f"{loopback}"
            )
    finally:
        audio.terminate()


def find_default_loopback_device(audio: pyaudio.PyAudio) -> dict[str, Any]:
    try:
        return audio.get_default_wasapi_loopback()
    except Exception as exc:
        raise RuntimeError(
            "No default WASAPI loopback device found. Try running `python main.py devices`."
        ) from exc


def get_recording_device(audio: pyaudio.PyAudio, device_index: int | None) -> dict[str, Any]:
    if device_index is None:
        return find_default_loopback_device(audio)

    device = audio.get_device_info_by_index(device_index)
    if device.get("isLoopbackDevice"):
        return device

    if int(device.get("maxOutputChannels") or 0) > 0:
        try:
            return audio.get_wasapi_loopback_analogue_by_index(device_index)
        except Exception as exc:
            raise RuntimeError(
                f"Device {device_index} is an output device, but no matching loopback device was found."
            ) from exc

    return device


def record_system_audio(seconds: float, output: Path | None, device_index: int | None) -> Path:
    ensure_output_dir()
    output_path = output or OUTPUT_DIR / f"system-audio_{timestamp_slug()}.wav"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    audio = pyaudio.PyAudio()
    stream = None
    try:
        device = get_recording_device(audio, device_index)
        rate = int(device["defaultSampleRate"])
        channels = int(device.get("maxInputChannels") or 2)
        channels = max(1, min(channels, 2))
        sample_width = audio.get_sample_size(SAMPLE_FORMAT)
        total_chunks = int(rate / CHUNK_SIZE * seconds)

        print(f"Recording from: {device['name']}")
        print(f"Duration: {seconds:.1f}s | rate={rate} | channels={channels}")
        print("Tip: play meeting/audio on this computer while recording.\n")

        stream = audio.open(
            format=SAMPLE_FORMAT,
            channels=channels,
            rate=rate,
            frames_per_buffer=CHUNK_SIZE,
            input=True,
            input_device_index=int(device["index"]),
        )

        started = time.monotonic()
        with wave.open(str(output_path), "wb") as wav_file:
            wav_file.setnchannels(channels)
            wav_file.setsampwidth(sample_width)
            wav_file.setframerate(rate)
            for chunk_index in range(total_chunks):
                data = stream.read(CHUNK_SIZE, exception_on_overflow=False)
                wav_file.writeframes(data)
                elapsed = time.monotonic() - started
                if chunk_index % max(1, total_chunks // 10) == 0:
                    print(f"Recording... {elapsed:.1f}s/{seconds:.1f}s", end="\r")

        print(f"Recording... {seconds:.1f}s/{seconds:.1f}s")

        print(f"Saved audio: {output_path.resolve()}")
        return output_path
    finally:
        if stream is not None:
            stream.stop_stream()
            stream.close()
        audio.terminate()


def transcribe_audio(audio_path: Path, model_size: str, output: Path | None) -> Path:
    ensure_output_dir()
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    if not audio_path.exists():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")

    output_path = output or OUTPUT_DIR / f"transcript_{audio_path.stem}.md"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    from faster_whisper import WhisperModel

    print(f"Loading faster-whisper model: {model_size}")
    print(f"Model cache: {MODEL_DIR.resolve()}")
    print("First run may download the model once, then it is cached locally in this project.")
    model = WhisperModel(
        model_size,
        device="cpu",
        compute_type="int8",
        download_root=str(MODEL_DIR),
    )

    print(f"Transcribing: {audio_path}")
    segments, info = model.transcribe(
        str(audio_path),
        beam_size=1,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
    )

    lines = [
        "# Meeting Transcript",
        "",
        f"Audio: `{audio_path}`",
        f"Created: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Detected language: {info.language} ({info.language_probability:.2f})",
        "",
    ]

    segment_count = 0
    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        segment_count += 1
        line = f"[{format_time(segment.start)} -> {format_time(segment.end)}] {text}"
        lines.append(line)
        print(line)

    if segment_count == 0:
        lines.append("_No speech detected._")

    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Saved transcript: {output_path.resolve()}")
    return output_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meeting-transcriber",
        description="Record Windows system audio with WASAPI loopback and transcribe it locally.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("devices", help="List available audio devices.")
    subparsers.add_parser("gui", help="Open the desktop recording UI.")

    record = subparsers.add_parser("record", help="Record computer playback/system audio to a wav file.")
    record.add_argument("--seconds", type=float, default=15, help="Recording duration in seconds.")
    record.add_argument("--output", type=Path, help="Output wav path.")
    record.add_argument("--device", type=int, help="Audio output or loopback device index from `devices`.")

    transcribe = subparsers.add_parser("transcribe", help="Transcribe an existing wav/mp3/m4a file.")
    transcribe.add_argument("--audio", type=Path, required=True, help="Audio file to transcribe.")
    transcribe.add_argument("--model", default="base", help="Whisper model size: tiny/base/small/medium/large-v3.")
    transcribe.add_argument("--output", type=Path, help="Output markdown transcript path.")

    listen = subparsers.add_parser("listen", help="Record system audio, then transcribe it.")
    listen.add_argument("--seconds", type=float, default=30, help="Recording duration in seconds.")
    listen.add_argument("--model", default="base", help="Whisper model size: tiny/base/small/medium/large-v3.")
    listen.add_argument("--device", type=int, help="Audio output or loopback device index from `devices`.")
    listen.add_argument("--audio-output", type=Path, help="Output wav path.")
    listen.add_argument("--text-output", type=Path, help="Output markdown transcript path.")

    return parser


def configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    configure_console_encoding()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "devices":
            list_devices()
        elif args.command == "gui":
            from gui import run_gui

            run_gui()
        elif args.command == "record":
            record_system_audio(args.seconds, args.output, args.device)
        elif args.command == "transcribe":
            transcribe_audio(args.audio, args.model, args.output)
        elif args.command == "listen":
            audio_path = record_system_audio(args.seconds, args.audio_output, args.device)
            transcribe_audio(audio_path, args.model, args.text_output)
        else:
            parser.error(f"Unknown command: {args.command}")
        return 0
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


