# Meeting Transcriber

Meeting Transcriber is a local Windows desktop tool for recording computer audio and turning meetings, videos, or calls into text. It records system playback through Windows WASAPI loopback, transcribes locally with faster-whisper, and can optionally translate completed sentences with Argos Translate.

The app is designed for quick personal use: launch it, click Start, play or join the meeting on the same computer, then click Stop when finished. Audio and transcript files are saved locally under `outputs/`.

## Features

- Record Windows system audio with WASAPI loopback.
- Transcribe audio locally with faster-whisper.
- Cache Whisper models inside the project `models/` folder.
- Show source-language transcript in the UI while recording.
- Translate completed sentences into a selected target language.
- Save `.wav` audio and Markdown transcript files.
- Transparent floating UI with Start/Stop, model selection, translation target, mini mode, and resizable transcript panels.
- CLI commands for listing devices, recording, transcribing existing files, and recording plus transcription.

## Requirements

- Windows
- `uv`
- Python managed by `uv` according to `.python-version`
- Computer audio must play through the Windows output device you want to record

Install `uv` first if it is not already available:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then restart PowerShell so `uv` is available in `PATH`.

## Install

```powershell
cd D:\projects\meeting-transcriber
uv sync
```

The first run may download Python, package dependencies, Whisper models, and translation packages. Models and translation packages are cached locally after the first download.

## Start The App

For normal use, double-click:

```text
start.bat
```

This opens a small command window, runs `uv sync`, and starts the UI. If something fails, the command window stays open so the error can be read.

If you want a cleaner launch without the black command window, double-click:

```text
start-hidden.vbs
```

For development or troubleshooting, run:

```powershell
uv run python main.py gui
```

## UI Usage

1. Choose a Whisper model. `base` is the default and is good for testing.
2. Choose the translation target. Select `Off` if you only want the source transcript.
3. Click `Start` to begin recording computer audio.
4. Play a meeting, call, video, or any audio on this computer.
5. The upper panel shows the source transcript.
6. The lower panel shows translated completed sentences.
7. Drag the divider between the two panels to resize transcript and translation areas.
8. Drag the top area of the window to move the UI.
9. Drag the left, right, bottom, or bottom corners to resize the UI.
10. Click `Mini` to shrink the app to Start/Stop plus Full.
11. Click `Full` to restore the complete UI.
12. Click `Stop` to finish the current recording.
13. Click `Exit` to close the app.

UI output files are saved to:

```text
outputs/gui-audio_YYYY-MM-DD_HH-MM-SS.wav
outputs/gui-transcript_YYYY-MM-DD_HH-MM-SS.md
```

Temporary chunk audio files are created in the system temp folder and deleted after transcription. They are not saved under `outputs/`.

## CLI Usage

List audio devices:

```powershell
uv run python main.py devices
```

Record 15 seconds of computer audio:

```powershell
uv run python main.py record --seconds 15
```

Record from a specific output or loopback device:

```powershell
uv run python main.py record --seconds 15 --device 20
```

Transcribe an existing audio file:

```powershell
uv run python main.py transcribe --audio outputs\system-audio_YYYY-MM-DD_HH-MM-SS.wav --model base
```

Record and transcribe in one command:

```powershell
uv run python main.py listen --seconds 30 --model base
```

Record and transcribe from a specific device:

```powershell
uv run python main.py listen --seconds 30 --model base --device 20
```

## Models

Whisper models are stored inside:

```text
models/
```

Translation packages are stored inside:

```text
models/argos-translate/
```

These folders are ignored by Git because they can be large and are machine-local caches.

Recommended Whisper model choices:

- `tiny`: fastest, lowest accuracy
- `base`: fast and useful for testing
- `small`: better accuracy while still reasonable on many computers
- `medium`: more accurate, heavier
- `large-v3`: most accurate, slowest and most resource-heavy

## Project Structure

```text
meeting-transcriber/
  main.py             CLI commands, recording, and batch transcription
  gui.py              Transparent floating UI and real-time workflow
  translator.py       Local Argos Translate integration
  start.bat           Double-click launcher with visible console
  start-hidden.vbs    Double-click launcher without console window
  pyproject.toml      Project dependencies
  uv.lock             Locked dependency versions
  models/             Local model cache, ignored by Git
  outputs/            Local recordings and transcripts, ignored by Git
```

## Packaging As Exe

For a simple local setup, `start.bat` and `start-hidden.vbs` are enough.

To package this project as a Windows app, use PyInstaller and prefer folder mode:

```powershell
uv add --dev pyinstaller
uv run pyinstaller --name MeetingTranscriber --windowed --onedir main.py
```

The result will be under:

```text
dist/MeetingTranscriber/
```

Share the whole `dist/MeetingTranscriber/` folder, not only the `.exe`. This project depends on faster-whisper, Argos Translate, audio libraries, and local model files, so folder mode is more reliable than single-file mode.

For a polished release, adjust the code so `models/` and `outputs/` resolve relative to the executable folder when running from a packaged app.

## Notes

WASAPI loopback records whatever is playing through the selected computer output device. If a meeting and music are both playing, both will be recorded.

Some output devices may wait or appear quiet if no sound is playing. Start audio playback before recording when testing.

All transcription and translation work is local after the required models/packages are downloaded. No paid speech-to-text API is used by this project.
