from __future__ import annotations

import queue
import re
import shutil
import tempfile
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
from tkinter import (
    BOTH,
    DISABLED,
    END,
    LEFT,
    NORMAL,
    RIGHT,
    VERTICAL,
    Y,
    Button,
    Frame,
    Label,
    OptionMenu,
    PanedWindow,
    Scrollbar,
    StringVar,
    Text,
    Tk,
)
from typing import Any

import pyaudiowpatch as pyaudio

from main import (
    CHUNK_SIZE,
    MODEL_DIR,
    OUTPUT_DIR,
    SAMPLE_FORMAT,
    ensure_output_dir,
    format_time,
    get_recording_device,
    timestamp_slug,
)
from translator import LocalTranslator, TARGET_LANGUAGES, language_name

TRANSPARENT = "#010101"
PANEL = "#1f1f1f"
PANEL_DARK = "#181818"
TEXT = "#f3f3f3"
MUTED = "#a7a7a7"
ACCENT = "#ffffff"
STOP = "#ff5f57"
GREEN = "#63d471"
BORDER = "#343434"
RESIZE_MARGIN = 12
SENTENCE_RE = re.compile(r"(.+?[.!?])(?:\s+|$)")

MODEL_REPOS = {
    "tiny": "models--Systran--faster-whisper-tiny",
    "base": "models--Systran--faster-whisper-base",
    "small": "models--Systran--faster-whisper-small",
    "medium": "models--Systran--faster-whisper-medium",
    "large-v3": "models--Systran--faster-whisper-large-v3",
}


def split_complete_sentences(buffer: str) -> tuple[list[str], str]:
    sentences: list[str] = []
    consumed = 0
    for match in SENTENCE_RE.finditer(buffer):
        sentences.append(match.group(1).strip())
        consumed = match.end()
    return sentences, buffer[consumed:].strip()


class RealtimeSession:
    def __init__(
        self,
        model_size: str,
        target_language: str,
        device_index: int | None,
        chunk_seconds: float,
        overlap_seconds: float,
        ui_events: queue.Queue[tuple[str, Any]],
    ) -> None:
        self.model_size = model_size
        self.target_language = target_language
        self.target_code = TARGET_LANGUAGES[target_language]
        self.device_index = device_index
        self.chunk_seconds = chunk_seconds
        self.overlap_seconds = overlap_seconds
        self.ui_events = ui_events
        self.stop_event = threading.Event()
        self.model_ready = threading.Event()
        self.audio_queue: queue.Queue[tuple[Path, float, float] | None] = queue.Queue(maxsize=3)
        self.threads: list[threading.Thread] = []
        self.slug = timestamp_slug()
        self.audio_path = OUTPUT_DIR / f"gui-audio_{self.slug}.wav"
        self.text_path = OUTPUT_DIR / f"gui-transcript_{self.slug}.md"
        self.chunk_dir = Path(tempfile.mkdtemp(prefix=f"meeting-transcriber-{self.slug}-"))

    def start(self) -> None:
        ensure_output_dir()
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        self.text_path.write_text(
            "# Meeting Transcript\n\n"
            f"Created: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Audio: `{self.audio_path}`\n"
            f"Translation target: {self.target_language}\n\n",
            encoding="utf-8",
        )
        self.threads = [
            threading.Thread(target=self._transcribe_loop, name="audio-transcriber", daemon=True),
            threading.Thread(target=self._record_loop, name="audio-recorder", daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _emit(self, event_type: str, payload: Any) -> None:
        self.ui_events.put((event_type, payload))

    def _model_is_cached(self) -> bool:
        repo_dir = MODEL_REPOS.get(self.model_size)
        return repo_dir is not None and (MODEL_DIR / repo_dir).exists()

    def _record_loop(self) -> None:
        while not self.model_ready.is_set() and not self.stop_event.is_set():
            time.sleep(0.05)
        if self.stop_event.is_set():
            self.audio_queue.put(None)
            return

        audio = pyaudio.PyAudio()
        stream = None
        wav_file = None
        try:
            device = get_recording_device(audio, self.device_index)
            rate = int(device["defaultSampleRate"])
            channels = max(1, min(int(device.get("maxInputChannels") or 2), 2))
            sample_width = audio.get_sample_size(SAMPLE_FORMAT)
            frames_per_chunk = max(1, int(rate / CHUNK_SIZE * self.chunk_seconds))
            overlap_frames = max(0, int(rate / CHUNK_SIZE * self.overlap_seconds))

            self._emit("meta", f"Device: {device['name']}")

            stream = audio.open(
                format=SAMPLE_FORMAT,
                channels=channels,
                rate=rate,
                frames_per_buffer=CHUNK_SIZE,
                input=True,
                input_device_index=int(device["index"]),
            )
            wav_file = wave.open(str(self.audio_path), "wb")
            wav_file.setnchannels(channels)
            wav_file.setsampwidth(sample_width)
            wav_file.setframerate(rate)

            self._emit("status", "Recording")
            self._emit("meta", f"10s chunks, 1s overlap | Saving to {OUTPUT_DIR.resolve()}")

            chunk_index = 0
            overlap_buffer: list[bytes] = []
            started = time.monotonic()
            while not self.stop_event.is_set():
                frames: list[bytes] = []
                chunk_started = time.monotonic()
                for _ in range(frames_per_chunk):
                    if self.stop_event.is_set():
                        break
                    data = stream.read(CHUNK_SIZE, exception_on_overflow=False)
                    frames.append(data)
                    wav_file.writeframes(data)

                if not frames:
                    continue

                chunk_frames = overlap_buffer + frames
                offset = max(0.0, chunk_started - started - (len(overlap_buffer) * CHUNK_SIZE / rate))
                skip_until = max(0.0, len(overlap_buffer) * CHUNK_SIZE / rate)
                chunk_path = self.chunk_dir / f"chunk_{chunk_index:05d}.wav"
                self._write_chunk(chunk_path, chunk_frames, channels, sample_width, rate)
                self.audio_queue.put((chunk_path, offset, skip_until))
                overlap_buffer = chunk_frames[-overlap_frames:] if overlap_frames else []
                chunk_index += 1

            self._emit("status", "Finishing")
        except Exception as exc:
            self._emit("error", str(exc))
        finally:
            if stream is not None:
                stream.stop_stream()
                stream.close()
            if wav_file is not None:
                wav_file.close()
            audio.terminate()
            self.audio_queue.put(None)

    def _transcribe_loop(self) -> None:
        try:
            from faster_whisper import WhisperModel

            if self._model_is_cached():
                self._emit("status", f"Loading {self.model_size}")
            else:
                self._emit("status", f"Downloading {self.model_size}")
                self._emit("meta", f"Model will be saved to {MODEL_DIR.resolve()}")

            model = WhisperModel(
                self.model_size,
                device="cpu",
                compute_type="int8",
                download_root=str(MODEL_DIR),
            )
            translator = LocalTranslator(status_callback=lambda message: self._emit("meta", message))
            self.model_ready.set()
            self._emit("status", "Recording")
            sentence_buffer = ""
            latest_source_code: str | None = None
            while True:
                item = self.audio_queue.get()
                if item is None:
                    break
                chunk_path, offset, skip_until = item
                try:
                    segments, info = model.transcribe(
                        str(chunk_path),
                        beam_size=3,
                        vad_filter=True,
                        vad_parameters={"min_silence_duration_ms": 500},
                    )
                    source_code = info.language
                    source_name = language_name(source_code)
                    target_name = self.target_language
                    for segment in segments:
                        if float(segment.end) <= skip_until:
                            continue
                        text = segment.text.strip()
                        if not text:
                            continue
                        start = offset + float(segment.start)
                        end = offset + float(segment.end)
                        stamp = f"[{format_time(start)} -> {format_time(end)}]"
                        source_line = f"{stamp} {source_name}: {text}"
                        latest_source_code = source_code
                        with self.text_path.open("a", encoding="utf-8") as transcript:
                            transcript.write(source_line + "\n")
                        self._emit("source", source_line)

                        sentence_buffer = f"{sentence_buffer} {text}".strip()
                        complete_sentences, sentence_buffer = split_complete_sentences(sentence_buffer)
                        for sentence in complete_sentences:
                            translated = self._translate_sentence(
                                translator,
                                sentence,
                                latest_source_code,
                                target_name,
                            )
                            if translated:
                                with self.text_path.open("a", encoding="utf-8") as transcript:
                                    transcript.write(f"{target_name}: {translated}\n")
                                self._emit("translation", f"{target_name}: {translated}")
                finally:
                    chunk_path.unlink(missing_ok=True)
            if sentence_buffer.strip() and latest_source_code:
                target_name = self.target_language
                translated = self._translate_sentence(
                    translator,
                    sentence_buffer.strip(),
                    latest_source_code,
                    target_name,
                )
                if translated:
                    with self.text_path.open("a", encoding="utf-8") as transcript:
                        transcript.write(f"{target_name}: {translated}\n")
                    self._emit("translation", f"{target_name}: {translated}")
            self._cleanup_chunk_dir()
            self._emit("done", f"Saved: {self.text_path}")
        except Exception as exc:
            self.stop_event.set()
            self.model_ready.set()
            self._emit("error", str(exc))

    def _translate_sentence(
        self,
        translator: LocalTranslator,
        sentence: str,
        source_code: str | None,
        target_name: str,
    ) -> str | None:
        try:
            return translator.translate(sentence, source_code, self.target_code)
        except Exception as exc:
            self._emit("meta", f"Translation skipped: {exc}")
            return None

    def _cleanup_chunk_dir(self) -> None:
        shutil.rmtree(self.chunk_dir, ignore_errors=True)

    @staticmethod
    def _write_chunk(
        path: Path,
        frames: list[bytes],
        channels: int,
        sample_width: int,
        rate: int,
    ) -> None:
        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(channels)
            wav_file.setsampwidth(sample_width)
            wav_file.setframerate(rate)
            wav_file.writeframes(b"".join(frames))


class TranscriberApp:
    def __init__(self) -> None:
        self.root = Tk()
        self.root.title("Meeting Transcriber")
        self.root.geometry("820x460+160+120")
        self.root.configure(bg=TRANSPARENT)
        self.root.minsize(680, 340)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.97)
        try:
            self.root.wm_attributes("-transparentcolor", TRANSPARENT)
        except Exception:
            pass

        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.session: RealtimeSession | None = None
        self.model_var = StringVar(value="base")
        self.target_var = StringVar(value="Chinese")
        self.status_var = StringVar(value="Ready")
        self.meta_var = StringVar(value=f"Saved to {OUTPUT_DIR.resolve()}")
        self._drag_start: tuple[int, int] | None = None
        self._resize_start: tuple[str, int, int, int, int, int, int] | None = None
        self._normal_geometry = "820x460+160+120"
        self._is_mini = False
        self._build_ui()
        self._bind_window_resize()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._poll_events)

    def run(self) -> None:
        self.root.mainloop()

    def _build_ui(self) -> None:
        self.shell = Frame(self.root, bg=PANEL, padx=14, pady=12, highlightthickness=1, highlightbackground=BORDER)
        self.shell.pack(fill=BOTH, expand=True)
        self.shell.bind("<ButtonPress-1>", self._start_drag)
        self.shell.bind("<B1-Motion>", self._drag)

        controls = Frame(self.shell, bg=PANEL)
        controls.pack(fill="x")

        self.toggle_button = Button(
            controls,
            text="Start",
            command=self._toggle_recording,
            fg=PANEL,
            bg=ACCENT,
            activebackground="#e8e8e8",
            activeforeground=PANEL,
            relief="flat",
            padx=20,
            pady=7,
            font=("Segoe UI", 11, "bold"),
        )
        self.toggle_button.pack(side=LEFT)

        self._menu(controls, self.model_var, ["tiny", "base", "small", "medium", "large-v3"]).pack(side=LEFT, padx=10)
        Label(controls, text="To", fg=MUTED, bg=PANEL, font=("Segoe UI", 10)).pack(side=LEFT)
        self._menu(controls, self.target_var, list(TARGET_LANGUAGES.keys())).pack(side=LEFT, padx=8)

        mini_button = Button(
            controls,
            text="Mini",
            command=self._enter_mini_mode,
            fg=TEXT,
            bg=PANEL_DARK,
            activebackground="#303030",
            activeforeground=TEXT,
            relief="flat",
            padx=12,
            pady=7,
            font=("Segoe UI", 10),
        )
        mini_button.pack(side=RIGHT, padx=(8, 0))

        exit_button = Button(
            controls,
            text="Exit",
            command=self._on_close,
            fg=TEXT,
            bg=PANEL_DARK,
            activebackground="#303030",
            activeforeground=TEXT,
            relief="flat",
            padx=14,
            pady=7,
            font=("Segoe UI", 10),
        )
        exit_button.pack(side=RIGHT)

        status = Frame(self.shell, bg=PANEL, pady=10)
        status.pack(fill="x")
        Label(status, textvariable=self.status_var, fg=GREEN, bg=PANEL, font=("Segoe UI", 11, "bold")).pack(side=LEFT)
        Label(status, textvariable=self.meta_var, fg=MUTED, bg=PANEL, font=("Segoe UI", 9)).pack(side=RIGHT)

        panes = PanedWindow(
            self.shell,
            orient=VERTICAL,
            bg=PANEL,
            bd=0,
            sashwidth=6,
            sashrelief="flat",
            opaqueresize=True,
        )
        panes.pack(fill=BOTH, expand=True)

        source_pane = Frame(panes, bg=PANEL)
        Label(source_pane, text="Source transcript", fg=MUTED, bg=PANEL, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.source_text = self._make_log_area(source_pane, height=9)
        panes.add(source_pane, minsize=120)

        translation_pane = Frame(panes, bg=PANEL)
        Label(translation_pane, text="Translation", fg=MUTED, bg=PANEL, font=("Segoe UI", 9, "bold")).pack(
            anchor="w",
            pady=(10, 0),
        )
        self.translation_text = self._make_log_area(translation_pane, height=7)
        panes.add(translation_pane, minsize=100)

        self._set_text(self.source_text, "Start recording to see source text here.\n")
        self._set_text(self.translation_text, "Complete sentences will be translated here.\n")
        self._build_mini_ui()

    def _build_mini_ui(self) -> None:
        self.mini_shell = Frame(self.root, bg=PANEL, padx=8, pady=8, highlightthickness=1, highlightbackground=BORDER)
        self.mini_shell.bind("<ButtonPress-1>", self._start_drag)
        self.mini_shell.bind("<B1-Motion>", self._drag)

        self.mini_toggle_button = Button(
            self.mini_shell,
            text="Start",
            command=self._toggle_recording,
            fg=PANEL,
            bg=ACCENT,
            activebackground="#e8e8e8",
            activeforeground=PANEL,
            relief="flat",
            padx=18,
            pady=7,
            font=("Segoe UI", 11, "bold"),
        )
        self.mini_toggle_button.pack(side=LEFT)

        restore_button = Button(
            self.mini_shell,
            text="Full",
            command=self._exit_mini_mode,
            fg=TEXT,
            bg=PANEL_DARK,
            activebackground="#303030",
            activeforeground=TEXT,
            relief="flat",
            padx=10,
            pady=7,
            font=("Segoe UI", 10),
        )
        restore_button.pack(side=LEFT, padx=(8, 0))

    def _make_log_area(self, parent: Frame, height: int) -> Text:
        frame = Frame(parent, bg=PANEL_DARK, padx=10, pady=8, highlightthickness=1, highlightbackground="#2b2b2b")
        frame.pack(fill=BOTH, expand=True)
        scrollbar = Scrollbar(frame, orient=VERTICAL)
        scrollbar.pack(side=RIGHT, fill=Y)
        text = Text(
            frame,
            bg=PANEL_DARK,
            fg=TEXT,
            insertbackground=TEXT,
            selectbackground="#3d5afe",
            relief="flat",
            wrap="word",
            height=height,
            font=("Consolas", 10),
            yscrollcommand=scrollbar.set,
            padx=4,
            pady=4,
        )
        text.pack(side=LEFT, fill=BOTH, expand=True)
        scrollbar.config(command=text.yview)
        return text

    def _menu(self, parent: Frame, variable: StringVar, values: list[str]) -> OptionMenu:
        menu = OptionMenu(parent, variable, *values)
        menu.config(
            fg=TEXT,
            bg=PANEL_DARK,
            activebackground=PANEL_DARK,
            activeforeground=TEXT,
            relief="flat",
            padx=10,
            pady=5,
            highlightthickness=0,
            font=("Segoe UI", 10),
        )
        menu["menu"].config(bg=PANEL_DARK, fg=TEXT, activebackground="#303030", activeforeground=TEXT)
        return menu

    def _configure_toggle_buttons(self, **options: Any) -> None:
        self.toggle_button.config(**options)
        self.mini_toggle_button.config(**options)

    def _enter_mini_mode(self) -> None:
        if self._is_mini:
            return
        self._normal_geometry = self.root.geometry()
        self._is_mini = True
        self.shell.pack_forget()
        self.mini_shell.pack(fill=BOTH, expand=True)
        self.root.minsize(150, 54)
        self.root.geometry(f"190x58+{self.root.winfo_x()}+{self.root.winfo_y()}")

    def _exit_mini_mode(self) -> None:
        if not self._is_mini:
            return
        self._is_mini = False
        self.mini_shell.pack_forget()
        self.shell.pack(fill=BOTH, expand=True)
        self.root.minsize(680, 340)
        self.root.geometry(self._normal_geometry)

    def _start_drag(self, event: Any) -> None:
        if self._resize_edges(event):
            self._drag_start = None
            return
        self._drag_start = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag(self, event: Any) -> None:
        if self._drag_start is None:
            return
        offset_x, offset_y = self._drag_start
        self.root.geometry(f"+{event.x_root - offset_x}+{event.y_root - offset_y}")

    def _bind_window_resize(self) -> None:
        self.root.bind_all("<Motion>", self._update_resize_cursor, add="+")
        self.root.bind_all("<ButtonPress-1>", self._start_resize, add="+")
        self.root.bind_all("<B1-Motion>", self._resize, add="+")
        self.root.bind_all("<ButtonRelease-1>", self._stop_resize, add="+")

    def _resize_edges(self, event: Any) -> str:
        width = self.root.winfo_width()
        height = self.root.winfo_height()
        pointer_x = event.x_root - self.root.winfo_rootx()
        pointer_y = event.y_root - self.root.winfo_rooty()
        edges = ""
        if pointer_x <= RESIZE_MARGIN:
            edges += "w"
        elif pointer_x >= width - RESIZE_MARGIN:
            edges += "e"
        if pointer_y >= height - RESIZE_MARGIN:
            edges += "s"
        return edges

    def _update_resize_cursor(self, event: Any) -> None:
        if self._resize_start is not None:
            return
        cursor = {
            "e": "size_we",
            "w": "size_we",
            "s": "size_ns",
            "ws": "size_ne_sw",
            "sw": "size_ne_sw",
            "es": "size_nw_se",
            "se": "size_nw_se",
        }.get(self._resize_edges(event), "")
        self.root.config(cursor=cursor)
        try:
            event.widget.config(cursor=cursor)
        except Exception:
            pass

    def _start_resize(self, event: Any) -> None:
        edges = self._resize_edges(event)
        if not edges:
            self._resize_start = None
            return
        self._drag_start = None
        self._resize_start = (
            edges,
            event.x_root,
            event.y_root,
            self.root.winfo_width(),
            self.root.winfo_height(),
            self.root.winfo_x(),
            self.root.winfo_y(),
        )

    def _resize(self, event: Any) -> None:
        if self._resize_start is None:
            return

        edges, start_x, start_y, start_width, start_height, start_root_x, start_root_y = self._resize_start
        min_width = self.root.minsize()[0]
        min_height = self.root.minsize()[1]
        delta_x = event.x_root - start_x
        delta_y = event.y_root - start_y
        width = start_width
        height = start_height
        root_x = start_root_x
        root_y = start_root_y

        if "e" in edges:
            width = max(min_width, start_width + delta_x)
        if "s" in edges:
            height = max(min_height, start_height + delta_y)
        if "w" in edges:
            width = max(min_width, start_width - delta_x)
            root_x = start_root_x + start_width - width
        self.root.geometry(f"{width}x{height}+{root_x}+{root_y}")

    def _stop_resize(self, _event: Any) -> None:
        self._resize_start = None

    def _toggle_recording(self) -> None:
        if self.session is None:
            self._start_recording()
        else:
            self._stop_recording()

    def _start_recording(self) -> None:
        self._set_text(self.source_text, "")
        self._set_text(self.translation_text, "")
        self.status_var.set("Starting")
        self.meta_var.set(f"Saved to {OUTPUT_DIR.resolve()}")
        self._configure_toggle_buttons(text="Stop", bg=STOP, fg=TEXT, activebackground="#e5534d")
        self.session = RealtimeSession(
            model_size=self.model_var.get(),
            target_language=self.target_var.get(),
            device_index=None,
            chunk_seconds=10.0,
            overlap_seconds=1.0,
            ui_events=self.events,
        )
        self.session.start()

    def _stop_recording(self) -> None:
        if self.session is not None:
            self.session.stop()
        self.status_var.set("Stopping")
        self._configure_toggle_buttons(state=DISABLED, text="Finishing")

    def _poll_events(self) -> None:
        while True:
            try:
                event_type, payload = self.events.get_nowait()
            except queue.Empty:
                break

            if event_type == "status":
                self.status_var.set(str(payload))
            elif event_type == "meta":
                self.meta_var.set(str(payload))
            elif event_type == "source":
                self._append_text(self.source_text, str(payload) + "\n")
            elif event_type == "translation":
                self._append_text(self.translation_text, str(payload) + "\n\n")
            elif event_type == "done":
                self.status_var.set("Ready")
                self.meta_var.set(str(payload))
                self._configure_toggle_buttons(
                    state=NORMAL,
                    text="Start",
                    bg=ACCENT,
                    fg=PANEL,
                    activebackground="#e8e8e8",
                    activeforeground=PANEL,
                )
                self.session = None
            elif event_type == "error":
                self.status_var.set("Error")
                self.meta_var.set(str(payload))
                self._configure_toggle_buttons(
                    state=NORMAL,
                    text="Start",
                    bg=ACCENT,
                    fg=PANEL,
                    activebackground="#e8e8e8",
                    activeforeground=PANEL,
                )
                self.session = None

        self.root.after(100, self._poll_events)

    def _set_text(self, widget: Text, text: str) -> None:
        widget.config(state=NORMAL)
        widget.delete("1.0", END)
        widget.insert(END, text)
        widget.config(state=DISABLED)

    def _append_text(self, widget: Text, text: str) -> None:
        widget.config(state=NORMAL)
        widget.insert(END, text)
        widget.see(END)
        widget.config(state=DISABLED)

    def _on_close(self) -> None:
        if self.session is not None:
            self.session.stop()
        self.root.destroy()


def run_gui() -> None:
    TranscriberApp().run()


if __name__ == "__main__":
    run_gui()



