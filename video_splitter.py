from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, VERTICAL, filedialog, messagebox
import tkinter as tk
from tkinter import ttk


APP_NAME = "Lesson Video Splitter"
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
COLON_TIME_PATTERN = r"\d{1,3}:\d{1,2}:\d{1,2}(?:[.,]\d{1,3})?|\d{1,5}:\d{1,2}(?:[.,]\d{1,3})?"
NATURAL_TIME_COMPONENT_PATTERN = (
    r"\d+(?:[.,]\d+)?\s*"
    r"(?:hours?|hrs?|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)(?![A-Za-z])"
)
NATURAL_TIME_PATTERN = (
    rf"{NATURAL_TIME_COMPONENT_PATTERN}"
    rf"(?:\s*(?:and\s+)?{NATURAL_TIME_COMPONENT_PATTERN})*"
)
TIME_MATCH_PATTERN = rf"(?:{COLON_TIME_PATTERN}|{NATURAL_TIME_PATTERN})"
TIME_PATTERN = rf"(?P<time>{TIME_MATCH_PATTERN})"
LINE_TIMESTAMP_RE = re.compile(
    rf"^\s*{TIME_PATTERN}\s*(?:-|\u2013|\u2014|:)\s*(?P<title>.+?)\s*$",
    re.IGNORECASE,
)
GLOBAL_TIMESTAMP_RE = re.compile(
    rf"{TIME_PATTERN}\s*(?:-|\u2013|\u2014|:)\s*(?P<title>.*?)(?=(?:\s+"
    rf"{TIME_MATCH_PATTERN}\s*(?:-|\u2013|\u2014|:))|\Z)",
    re.DOTALL | re.IGNORECASE,
)
NATURAL_TIME_COMPONENT_RE = re.compile(
    r"(?P<value>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>hours?|hrs?|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)(?![A-Za-z])",
    re.IGNORECASE,
)
SRT_TIMING_RE = re.compile(
    r"^\s*(?P<start>\d{1,3}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*"
    r"(?P<end>\d{1,3}:\d{2}:\d{2}[,.]\d{1,3})(?P<settings>.*)$"
)
RESERVED_WINDOWS_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass(frozen=True)
class TimestampEntry:
    start_text: str
    start_seconds: float
    title: str


@dataclass(frozen=True)
class ClipPlan:
    number: int
    start_text: str
    end_text: str
    start_seconds: float
    duration_seconds: float | None
    title: str
    output_path: Path


@dataclass(frozen=True)
class SubtitleCue:
    start_seconds: float
    end_seconds: float
    lines: tuple[str, ...]


class TimestampParseError(ValueError):
    pass


class SubtitleParseError(ValueError):
    pass


def parse_timecode(time_text: str) -> float:
    cleaned = time_text.strip().replace(",", ".")
    if ":" not in cleaned:
        return parse_natural_timecode(cleaned)

    pieces = cleaned.split(":")
    if len(pieces) == 3:
        try:
            hours = int(pieces[0])
            minutes = int(pieces[1])
            seconds = float(pieces[2])
        except ValueError as exc:
            raise TimestampParseError(f"Invalid timestamp: {time_text}") from exc

        if hours < 0 or minutes < 0 or seconds < 0 or minutes >= 60 or seconds >= 60:
            raise TimestampParseError(f"Invalid timestamp: {time_text}")

        return hours * 3600 + minutes * 60 + seconds

    elif len(pieces) == 2:
        try:
            minutes = int(pieces[0])
            seconds = float(pieces[1])
        except ValueError as exc:
            raise TimestampParseError(f"Invalid timestamp: {time_text}") from exc

        if minutes < 0 or seconds < 0 or seconds >= 60:
            raise TimestampParseError(f"Invalid timestamp: {time_text}")

        return minutes * 60 + seconds
    else:
        raise TimestampParseError(f"Invalid timestamp: {time_text}")


def parse_natural_timecode(time_text: str) -> float:
    cleaned = re.sub(r"\band\b", " ", time_text.strip().lower().replace(",", "."), flags=re.I)
    matches = list(NATURAL_TIME_COMPONENT_RE.finditer(cleaned))
    if not matches:
        raise TimestampParseError(f"Invalid timestamp: {time_text}")

    leftover = NATURAL_TIME_COMPONENT_RE.sub(" ", cleaned)
    leftover = re.sub(r"\s+", "", leftover)
    if leftover:
        raise TimestampParseError(f"Invalid timestamp: {time_text}")

    total_seconds = 0.0
    seen_units: set[str] = set()
    for match in matches:
        value = float(match.group("value"))
        unit = match.group("unit").lower()
        if value < 0:
            raise TimestampParseError(f"Invalid timestamp: {time_text}")

        if unit.startswith(("h", "hr")):
            normalized_unit = "hours"
            multiplier = 3600
        elif unit.startswith("m"):
            normalized_unit = "minutes"
            multiplier = 60
        elif unit.startswith("s"):
            normalized_unit = "seconds"
            multiplier = 1
        else:
            raise TimestampParseError(f"Invalid timestamp: {time_text}")

        if normalized_unit in seen_units:
            raise TimestampParseError(f"Invalid timestamp: {time_text}")
        seen_units.add(normalized_unit)
        total_seconds += value * multiplier

    return total_seconds


def format_timecode(seconds: float) -> str:
    total_ms = int(round(seconds * 1000))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    if milliseconds:
        return f"{hours:02}:{minutes:02}:{whole_seconds:02}.{milliseconds:03}"
    return f"{hours:02}:{minutes:02}:{whole_seconds:02}"


def parse_srt_timecode(time_text: str) -> float:
    cleaned = time_text.strip().replace(".", ",")
    pieces = cleaned.split(":")
    if len(pieces) != 3 or "," not in pieces[2]:
        raise SubtitleParseError(f"Invalid subtitle timestamp: {time_text}")

    seconds_text, milliseconds_text = pieces[2].split(",", 1)
    milliseconds_text = (milliseconds_text + "000")[:3]
    try:
        hours = int(pieces[0])
        minutes = int(pieces[1])
        seconds = int(seconds_text)
        milliseconds = int(milliseconds_text)
    except ValueError as exc:
        raise SubtitleParseError(f"Invalid subtitle timestamp: {time_text}") from exc

    if hours < 0 or minutes < 0 or seconds < 0 or minutes >= 60 or seconds >= 60:
        raise SubtitleParseError(f"Invalid subtitle timestamp: {time_text}")

    return hours * 3600 + minutes * 60 + seconds + milliseconds / 1000


def format_srt_timecode(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{whole_seconds:02},{milliseconds:03}"


def normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", title).strip()


def sanitize_filename_part(title: str, max_length: int = 140) -> str:
    cleaned = normalize_title(title)
    cleaned = INVALID_FILENAME_CHARS.sub(" - ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\s+-\s+", " - ", cleaned)
    cleaned = cleaned.strip(" .")

    if not cleaned:
        cleaned = "Untitled clip"

    first_part = cleaned.split(".", 1)[0].upper()
    if first_part in RESERVED_WINDOWS_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")

    return cleaned or "Untitled clip"


def parse_timestamps(raw_text: str) -> list[TimestampEntry]:
    text = raw_text.strip()
    if not text:
        raise TimestampParseError("Paste the timestamp list first.")

    entries: list[TimestampEntry] = []
    for line in text.splitlines():
        match = LINE_TIMESTAMP_RE.match(line)
        if not match:
            continue
        start_text = match.group("time")
        title = normalize_title(match.group("title"))
        entries.append(TimestampEntry(start_text, parse_timecode(start_text), title))

    if not entries:
        for match in GLOBAL_TIMESTAMP_RE.finditer(text):
            start_text = match.group("time")
            title = normalize_title(match.group("title"))
            if title:
                entries.append(TimestampEntry(start_text, parse_timecode(start_text), title))

    if not entries:
        raise TimestampParseError(
            "I could not find timestamp lines like '00:00:00 - Lesson title' "
            "or '119 minutes 56 seconds - Lesson title'."
        )

    for index, entry in enumerate(entries):
        if not entry.title:
            raise TimestampParseError(f"The timestamp at {entry.start_text} needs a title.")
        if index > 0 and entry.start_seconds <= entries[index - 1].start_seconds:
            raise TimestampParseError(
                f"Timestamps must go forward in time. Check {entry.start_text}."
            )

    return entries


def read_text_with_fallback(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def parse_srt_subtitles(path: Path) -> list[SubtitleCue]:
    raw_text = read_text_with_fallback(path)
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise SubtitleParseError("The subtitle file is empty.")

    cues: list[SubtitleCue] = []
    for block in re.split(r"\n{2,}", normalized):
        lines = [line.rstrip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue

        timing_index = 0
        if lines[0].strip().isdigit() and len(lines) > 1:
            timing_index = 1

        timing_match = SRT_TIMING_RE.match(lines[timing_index])
        if not timing_match:
            continue

        start_seconds = parse_srt_timecode(timing_match.group("start"))
        end_seconds = parse_srt_timecode(timing_match.group("end"))
        subtitle_lines = tuple(lines[timing_index + 1 :])

        if end_seconds <= start_seconds:
            raise SubtitleParseError(
                f"Subtitle ending at {timing_match.group('end')} is not after its start time."
            )
        if subtitle_lines:
            cues.append(SubtitleCue(start_seconds, end_seconds, subtitle_lines))

    if not cues:
        raise SubtitleParseError("I could not find valid SRT subtitle cues in that file.")

    cues.sort(key=lambda cue: cue.start_seconds)
    return cues


def render_srt_for_clip(cues: list[SubtitleCue], clip: ClipPlan) -> str:
    clip_start = clip.start_seconds
    clip_end = None
    if clip.duration_seconds is not None:
        clip_end = clip.start_seconds + clip.duration_seconds

    rendered_blocks: list[str] = []
    for cue in cues:
        if cue.end_seconds <= clip_start:
            continue
        if clip_end is not None and cue.start_seconds >= clip_end:
            continue

        shifted_start = max(0, cue.start_seconds - clip_start)
        shifted_end = cue.end_seconds - clip_start
        if clip.duration_seconds is not None:
            shifted_end = min(clip.duration_seconds, shifted_end)

        if shifted_end <= shifted_start:
            continue

        rendered_blocks.append(
            "\n".join(
                [
                    str(len(rendered_blocks) + 1),
                    f"{format_srt_timecode(shifted_start)} --> {format_srt_timecode(shifted_end)}",
                    *cue.lines,
                ]
            )
        )

    if not rendered_blocks:
        return ""
    return "\n\n".join(rendered_blocks) + "\n"


def unique_output_path(folder: Path, filename: str, used_names: set[str], overwrite: bool) -> Path:
    candidate = folder / filename
    if overwrite:
        used_names.add(candidate.name.lower())
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    counter = 2
    while candidate.exists() or candidate.name.lower() in used_names:
        candidate = folder / f"{stem} ({counter}){suffix}"
        counter += 1
    used_names.add(candidate.name.lower())
    return candidate


def build_clip_plan(
    entries: list[TimestampEntry],
    output_folder: Path,
    output_extension: str,
    overwrite: bool,
) -> list[ClipPlan]:
    width = max(2, len(str(len(entries))))
    used_names: set[str] = set()
    clips: list[ClipPlan] = []

    for index, entry in enumerate(entries):
        next_entry = entries[index + 1] if index + 1 < len(entries) else None
        safe_title = sanitize_filename_part(entry.title)
        filename = f"{index + 1:0{width}d} - {safe_title}{output_extension}"
        output_path = unique_output_path(output_folder, filename, used_names, overwrite)

        duration = None
        end_text = "End of video"
        if next_entry:
            duration = next_entry.start_seconds - entry.start_seconds
            end_text = next_entry.start_text
            if duration <= 0:
                raise TimestampParseError(f"Clip after {entry.start_text} has no duration.")

        clips.append(
            ClipPlan(
                number=index + 1,
                start_text=entry.start_text,
                end_text=end_text,
                start_seconds=entry.start_seconds,
                duration_seconds=duration,
                title=entry.title,
                output_path=output_path,
            )
        )

    return clips


def subtitle_codec_for_output(output_path: Path) -> str:
    if output_path.suffix.lower() in {".mp4", ".m4v", ".mov"}:
        return "mov_text"
    return "copy"


def build_ffmpeg_command(
    input_path: Path,
    clip: ClipPlan,
    overwrite: bool,
    subtitle_input_path: Path | None = None,
) -> list[str]:
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-stats",
        "-y" if overwrite else "-n",
        "-ss",
        format_timecode(clip.start_seconds),
        "-i",
        str(input_path),
    ]
    if subtitle_input_path:
        command.extend(["-i", str(subtitle_input_path)])
    if clip.duration_seconds is not None:
        command.extend(["-t", format_timecode(clip.duration_seconds)])
    if subtitle_input_path:
        command.extend(
            [
                "-map",
                "0",
                "-map",
                "-0:s?",
                "-map",
                "1:0",
                "-c",
                "copy",
                "-c:s",
                subtitle_codec_for_output(clip.output_path),
                "-metadata:s:s:0",
                "language=eng",
                "-disposition:s:0",
                "default",
            ]
        )
    else:
        command.extend(["-map", "0", "-c", "copy"])
    command.extend(["-avoid_negative_ts", "make_zero", str(clip.output_path)])
    return command


def command_exists(command_name: str) -> bool:
    return shutil.which(command_name) is not None


class VideoSplitterApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1060x760")
        self.minsize(900, 640)

        self.video_path = tk.StringVar()
        self.output_folder = tk.StringVar()
        self.subtitle_path = tk.StringVar()
        self.overwrite_existing = tk.BooleanVar(value=False)
        self.status_text = tk.StringVar(value="Choose a video and paste timestamps to begin.")
        self.progress_text = tk.StringVar(value="")
        self.event_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.worker_thread: threading.Thread | None = None
        self.cancel_requested = False
        self.current_clips: list[ClipPlan] = []

        self._configure_style()
        self._build_ui()
        self.after(120, self._drain_queue)

        if not command_exists("ffmpeg"):
            messagebox.showwarning(
                APP_NAME,
                "FFmpeg was not found in PATH. Install FFmpeg or add it to PATH before splitting.",
            )

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        self.option_add("*Font", ("Segoe UI", 10))
        style.configure("TFrame", background="#f7f7f5")
        style.configure("Panel.TFrame", background="#ffffff")
        style.configure("TLabel", background="#f7f7f5", foreground="#202020")
        style.configure("Panel.TLabel", background="#ffffff")
        style.configure("Title.TLabel", font=("Segoe UI", 18, "bold"), background="#f7f7f5")
        style.configure("Subtle.TLabel", foreground="#5f6368", background="#f7f7f5")
        style.configure("Panel.Subtle.TLabel", foreground="#5f6368", background="#ffffff")
        style.configure("TButton", padding=(12, 7))
        style.configure("Accent.TButton", padding=(14, 8))
        style.configure("Danger.TButton", padding=(12, 7))
        style.configure("Treeview", rowheight=28, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=18)
        outer.pack(fill=BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)

        ttk.Label(outer, text=APP_NAME, style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            outer,
            text="Paste session timestamps, select your lesson video, and export cleanly named clips.",
            style="Subtle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(2, 14))

        main = ttk.PanedWindow(outer, orient=tk.HORIZONTAL)
        main.grid(row=2, column=0, sticky="nsew")

        left = ttk.Frame(main, style="Panel.TFrame", padding=14)
        right = ttk.Frame(main, style="Panel.TFrame", padding=14)
        main.add(left, weight=2)
        main.add(right, weight=3)

        self._build_left_panel(left)
        self._build_right_panel(right)
        self._build_bottom_bar(outer)

    def _build_left_panel(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(8, weight=1)

        ttk.Label(parent, text="Video", style="Panel.TLabel", font=("Segoe UI", 11, "bold")).grid(
            row=0, column=0, sticky="w"
        )
        video_row = ttk.Frame(parent, style="Panel.TFrame")
        video_row.grid(row=1, column=0, sticky="ew", pady=(8, 14))
        video_row.columnconfigure(0, weight=1)
        ttk.Entry(video_row, textvariable=self.video_path).grid(row=0, column=0, sticky="ew")
        ttk.Button(video_row, text="Choose", command=self.choose_video).grid(
            row=0, column=1, padx=(8, 0)
        )

        ttk.Label(
            parent, text="Output folder", style="Panel.TLabel", font=("Segoe UI", 11, "bold")
        ).grid(row=2, column=0, sticky="w")
        output_row = ttk.Frame(parent, style="Panel.TFrame")
        output_row.grid(row=3, column=0, sticky="ew", pady=(8, 10))
        output_row.columnconfigure(0, weight=1)
        ttk.Entry(output_row, textvariable=self.output_folder).grid(row=0, column=0, sticky="ew")
        ttk.Button(output_row, text="Choose", command=self.choose_output_folder).grid(
            row=0, column=1, padx=(8, 0)
        )

        ttk.Label(
            parent,
            text="Subtitles (optional)",
            style="Panel.TLabel",
            font=("Segoe UI", 11, "bold"),
        ).grid(row=4, column=0, sticky="w")
        subtitle_row = ttk.Frame(parent, style="Panel.TFrame")
        subtitle_row.grid(row=5, column=0, sticky="ew", pady=(8, 10))
        subtitle_row.columnconfigure(0, weight=1)
        ttk.Entry(subtitle_row, textvariable=self.subtitle_path).grid(row=0, column=0, sticky="ew")
        ttk.Button(subtitle_row, text="Choose", command=self.choose_subtitles).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Button(subtitle_row, text="Clear", command=self.clear_subtitles).grid(
            row=0, column=2, padx=(8, 0)
        )

        ttk.Checkbutton(
            parent,
            text="Overwrite clips with the same names",
            variable=self.overwrite_existing,
            command=self.refresh_preview_safely,
        ).grid(row=6, column=0, sticky="w", pady=(0, 16))

        ttk.Label(
            parent, text="Session timestamps", style="Panel.TLabel", font=("Segoe UI", 11, "bold")
        ).grid(row=7, column=0, sticky="w")
        text_frame = ttk.Frame(parent, style="Panel.TFrame")
        text_frame.grid(row=8, column=0, sticky="nsew", pady=(8, 12))
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)

        self.timestamps_text = tk.Text(
            text_frame,
            wrap="word",
            undo=True,
            font=("Consolas", 10),
            relief="solid",
            borderwidth=1,
            padx=10,
            pady=10,
        )
        self.timestamps_text.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(text_frame, orient=VERTICAL, command=self.timestamps_text.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.timestamps_text.configure(yscrollcommand=scrollbar.set)

        sample_button_row = ttk.Frame(parent, style="Panel.TFrame")
        sample_button_row.grid(row=9, column=0, sticky="ew")
        ttk.Button(sample_button_row, text="Preview Clips", command=self.preview_clips).pack(
            side=LEFT
        )
        ttk.Button(sample_button_row, text="Clear", command=self.clear_timestamps).pack(
            side=LEFT, padx=(8, 0)
        )

    def _build_right_panel(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=3)
        parent.rowconfigure(3, weight=2)

        ttk.Label(parent, text="Clip preview", style="Panel.TLabel", font=("Segoe UI", 11, "bold")).grid(
            row=0, column=0, sticky="w"
        )

        columns = ("number", "start", "end", "name")
        self.preview_tree = ttk.Treeview(parent, columns=columns, show="headings", height=12)
        self.preview_tree.heading("number", text="#")
        self.preview_tree.heading("start", text="Start")
        self.preview_tree.heading("end", text="End")
        self.preview_tree.heading("name", text="Saved as")
        self.preview_tree.column("number", width=52, anchor="center", stretch=False)
        self.preview_tree.column("start", width=92, anchor="center", stretch=False)
        self.preview_tree.column("end", width=110, anchor="center", stretch=False)
        self.preview_tree.column("name", width=520, anchor="w")
        self.preview_tree.grid(row=1, column=0, sticky="nsew", pady=(8, 16))

        ttk.Label(parent, text="Progress", style="Panel.TLabel", font=("Segoe UI", 11, "bold")).grid(
            row=2, column=0, sticky="w"
        )
        log_frame = ttk.Frame(parent, style="Panel.TFrame")
        log_frame.grid(row=3, column=0, sticky="nsew", pady=(8, 0))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self.log_text = tk.Text(
            log_frame,
            wrap="word",
            state="disabled",
            font=("Consolas", 9),
            relief="solid",
            borderwidth=1,
            padx=10,
            pady=8,
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(log_frame, orient=VERTICAL, command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scroll.set)

    def _build_bottom_bar(self, parent: ttk.Frame) -> None:
        bottom = ttk.Frame(parent)
        bottom.grid(row=3, column=0, sticky="ew", pady=(14, 0))
        bottom.columnconfigure(0, weight=1)

        status_area = ttk.Frame(bottom)
        status_area.grid(row=0, column=0, sticky="ew")
        status_area.columnconfigure(0, weight=1)
        ttk.Label(status_area, textvariable=self.status_text, style="Subtle.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(status_area, textvariable=self.progress_text, style="Subtle.TLabel").grid(
            row=0, column=1, sticky="e"
        )

        action_area = ttk.Frame(bottom)
        action_area.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        action_area.columnconfigure(0, weight=1)
        self.progress_bar = ttk.Progressbar(action_area, mode="determinate", maximum=1)
        self.progress_bar.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        self.cancel_button = ttk.Button(
            action_area, text="Stop After Current Clip", command=self.request_cancel, state="disabled"
        )
        self.cancel_button.grid(row=0, column=1, padx=(0, 8))
        self.start_button = ttk.Button(
            action_area, text="Start Splitting", style="Accent.TButton", command=self.start_splitting
        )
        self.start_button.grid(row=0, column=2)

    def choose_video(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose lesson video",
            filetypes=[
                ("Video files", "*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts"),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return
        self.video_path.set(path)
        video = Path(path)
        default_output = video.with_name(f"{video.stem} - split clips")
        self.output_folder.set(str(default_output))
        self.refresh_preview_safely()

    def choose_output_folder(self) -> None:
        initial = self.output_folder.get().strip() or str(Path.home())
        path = filedialog.askdirectory(title="Choose output folder", initialdir=initial)
        if not path:
            return
        self.output_folder.set(path)
        self.refresh_preview_safely()

    def choose_subtitles(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose subtitles",
            filetypes=[
                ("SubRip subtitles", "*.srt"),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return
        self.subtitle_path.set(path)
        self.refresh_preview_safely()

    def clear_subtitles(self) -> None:
        self.subtitle_path.set("")
        self.status_text.set("Subtitles cleared. Clips will export without added subtitle tracks.")

    def clear_timestamps(self) -> None:
        self.timestamps_text.delete("1.0", END)
        self.current_clips = []
        self.preview_tree.delete(*self.preview_tree.get_children())
        self.status_text.set("Paste a timestamp list to begin.")

    def get_timestamp_text(self) -> str:
        return self.timestamps_text.get("1.0", END)

    def refresh_preview_safely(self) -> None:
        try:
            self.preview_clips(show_success=False)
        except Exception:
            pass

    def preview_clips(self, show_success: bool = True) -> list[ClipPlan]:
        input_path = self._validated_video_path(require_exists=False)
        output_folder = self._validated_output_folder(require_exists=False)
        entries = parse_timestamps(self.get_timestamp_text())
        extension = input_path.suffix or ".mp4"
        clips = build_clip_plan(
            entries,
            output_folder,
            extension,
            overwrite=self.overwrite_existing.get(),
        )

        self.current_clips = clips
        self.preview_tree.delete(*self.preview_tree.get_children())
        for clip in clips:
            self.preview_tree.insert(
                "",
                END,
                values=(clip.number, clip.start_text, clip.end_text, clip.output_path.name),
            )

        if show_success:
            subtitle_note = " with embedded subtitles" if self.subtitle_path.get().strip() else ""
            self.status_text.set(f"Ready to create {len(clips)} clips{subtitle_note}.")
        return clips

    def start_splitting(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return

        try:
            input_path = self._validated_video_path(require_exists=True)
            output_folder = self._validated_output_folder(require_exists=False)
            subtitle_path = self._validated_subtitle_path(require_exists=True)
            subtitle_cues = parse_srt_subtitles(subtitle_path) if subtitle_path else None
            clips = self.preview_clips(show_success=False)
        except (TimestampParseError, SubtitleParseError, FileNotFoundError, ValueError) as exc:
            messagebox.showerror(APP_NAME, str(exc))
            return

        if not command_exists("ffmpeg"):
            messagebox.showerror(APP_NAME, "FFmpeg was not found in PATH.")
            return

        try:
            output_folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Could not create output folder:\n{exc}")
            return

        self.cancel_requested = False
        self._set_running_state(True)
        self.progress_bar.configure(maximum=len(clips), value=0)
        self.progress_text.set(f"0 / {len(clips)}")
        self.status_text.set("Splitting video...")
        self._clear_log()
        self._append_log(f"Output folder: {output_folder}")
        self._append_log("Quality mode: original streams copied without re-encoding.")
        if subtitle_cues:
            self._append_log(f"Subtitles: embedding {len(subtitle_cues)} cues from {subtitle_path.name}.")
        else:
            self._append_log("Subtitles: none selected.")

        self.worker_thread = threading.Thread(
            target=self._split_worker,
            args=(input_path, clips, self.overwrite_existing.get(), subtitle_cues),
            daemon=True,
        )
        self.worker_thread.start()

    def request_cancel(self) -> None:
        self.cancel_requested = True
        self.status_text.set("Will stop after the current clip finishes.")
        self.cancel_button.configure(state="disabled")

    def _split_worker(
        self,
        input_path: Path,
        clips: list[ClipPlan],
        overwrite: bool,
        subtitle_cues: list[SubtitleCue] | None,
    ) -> None:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        with tempfile.TemporaryDirectory(prefix="lesson_splitter_subtitles_") as temp_folder:
            temp_path = Path(temp_folder)

            for index, clip in enumerate(clips, start=1):
                if self.cancel_requested:
                    self.event_queue.put(("cancelled", index - 1))
                    return

                subtitle_input_path = None
                if subtitle_cues:
                    subtitle_text = render_srt_for_clip(subtitle_cues, clip)
                    if subtitle_text:
                        subtitle_input_path = temp_path / f"clip_{index:04}.srt"
                        subtitle_input_path.write_text(subtitle_text, encoding="utf-8")

                self.event_queue.put(("log", f"Creating {clip.output_path.name}"))
                command = build_ffmpeg_command(input_path, clip, overwrite, subtitle_input_path)
                completed = subprocess.run(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    creationflags=creation_flags,
                )

                if completed.returncode != 0:
                    detail = completed.stderr.strip() or completed.stdout.strip() or "Unknown FFmpeg error."
                    self.event_queue.put(("failed", f"Failed on {clip.output_path.name}\n\n{detail}"))
                    return

                self.event_queue.put(("progress", index))
                self.event_queue.put(("log", f"Done: {clip.output_path.name}"))

        self.event_queue.put(("finished", len(clips)))

    def _drain_queue(self) -> None:
        try:
            while True:
                event, payload = self.event_queue.get_nowait()
                if event == "log":
                    self._append_log(str(payload))
                elif event == "progress":
                    current = int(payload)
                    maximum = int(float(self.progress_bar["maximum"]))
                    self.progress_bar.configure(value=current)
                    self.progress_text.set(f"{current} / {maximum}")
                elif event == "finished":
                    count = int(payload)
                    self._set_running_state(False)
                    self.status_text.set(f"Finished. Created {count} clips.")
                    self.progress_text.set(f"{count} / {count}")
                    self._append_log("All clips are ready.")
                    messagebox.showinfo(APP_NAME, f"Finished creating {count} clips.")
                elif event == "failed":
                    self._set_running_state(False)
                    self.status_text.set("Splitting stopped because FFmpeg reported an error.")
                    self._append_log(str(payload))
                    messagebox.showerror(APP_NAME, str(payload))
                elif event == "cancelled":
                    count = int(payload)
                    self._set_running_state(False)
                    self.status_text.set(f"Stopped. Created {count} clips.")
                    self._append_log(f"Stopped after creating {count} clips.")
        except queue.Empty:
            pass
        self.after(120, self._drain_queue)

    def _set_running_state(self, running: bool) -> None:
        self.start_button.configure(state="disabled" if running else "normal")
        self.cancel_button.configure(state="normal" if running else "disabled")

    def _validated_video_path(self, require_exists: bool) -> Path:
        value = self.video_path.get().strip()
        if not value:
            raise ValueError("Choose the lesson video first.")
        path = Path(value)
        if require_exists and not path.exists():
            raise FileNotFoundError(f"Video file not found:\n{path}")
        if path.suffix == "":
            raise ValueError("The video file needs an extension, such as .mp4 or .mkv.")
        return path

    def _validated_output_folder(self, require_exists: bool) -> Path:
        value = self.output_folder.get().strip()
        if not value:
            raise ValueError("Choose an output folder first.")
        path = Path(value)
        if require_exists and not path.exists():
            raise FileNotFoundError(f"Output folder not found:\n{path}")
        return path

    def _validated_subtitle_path(self, require_exists: bool) -> Path | None:
        value = self.subtitle_path.get().strip()
        if not value:
            return None
        path = Path(value)
        if require_exists and not path.exists():
            raise FileNotFoundError(f"Subtitle file not found:\n{path}")
        if path.suffix.lower() != ".srt":
            raise ValueError("Only .srt subtitle files are supported right now.")
        return path

    def _append_log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert(END, message + "\n")
        self.log_text.see(END)
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", END)
        self.log_text.configure(state="disabled")


def run_self_test() -> None:
    sample = """
    Session Timestamps :
    00:00:00 - Session Overview and Introductions
    00:10:15 - Session Structure and Learning Strategy
    00:16:00 - Automation Fundamentals and API Concepts
    03:45:20 - Session Wrap-up and Next Steps.
    """
    entries = parse_timestamps(sample)
    assert len(entries) == 4
    assert entries[1].start_seconds == 615
    output = Path("C:/Temp/split clips")
    clips = build_clip_plan(entries, output, ".mp4", overwrite=False)
    assert clips[0].duration_seconds == 615
    assert clips[-1].end_text == "End of video"
    assert clips[0].output_path.name == "01 - Session Overview and Introductions.mp4"
    paragraph = "Session Timestamps : 00:00:00 - Welcome 00:07:03 - Importance of Power BI"
    assert len(parse_timestamps(paragraph)) == 2
    assert parse_timecode("119:56") == 7196
    assert parse_timecode("119 minutes 56 seconds") == 7196
    assert parse_timecode("119 min") == 7140
    assert parse_timecode("1h 59m 56s") == 7196
    assert parse_timecode("1 hour and 59 minutes and 56 seconds") == 7196

    mixed_entries = parse_timestamps(
        """
        0 minutes - Welcome
        119 minutes 56 seconds - Deep Topic
        2h 05m - Wrap-up
        """
    )
    assert [entry.start_seconds for entry in mixed_entries] == [0, 7196, 7500]
    mixed_paragraph = (
        "Session Timestamps : 0 min - Welcome "
        "119 minutes 56 seconds - Deep Topic "
        "2h 05m - Wrap-up"
    )
    assert len(parse_timestamps(mixed_paragraph)) == 3

    with tempfile.TemporaryDirectory(prefix="lesson_splitter_test_") as temp_folder:
        subtitle_file = Path(temp_folder) / "lesson.srt"
        subtitle_file.write_text(
            "\n".join(
                [
                    "1",
                    "00:00:01,000 --> 00:00:03,000",
                    "Opening subtitle",
                    "",
                    "2",
                    "00:00:03,500 --> 00:00:05,000",
                    "Middle subtitle",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        subtitle_cues = parse_srt_subtitles(subtitle_file)
        short_clips = build_clip_plan(
            [
                TimestampEntry("00:00:00", 0, "Opening"),
                TimestampEntry("00:00:02", 2, "Middle"),
            ],
            Path(temp_folder),
            ".mp4",
            overwrite=True,
        )
        rendered = render_srt_for_clip(subtitle_cues, short_clips[1])
        assert "00:00:00,000 --> 00:00:01,000" in rendered
        assert "00:00:01,500 --> 00:00:03,000" in rendered
        command = build_ffmpeg_command(
            Path(temp_folder) / "lesson.mp4",
            short_clips[0],
            overwrite=True,
            subtitle_input_path=subtitle_file,
        )
        assert "-c:s" in command
        assert "mov_text" in command
    print("Self-test passed.")


def main() -> None:
    if "--self-test" in sys.argv:
        run_self_test()
        return
    app = VideoSplitterApp()
    app.mainloop()


if __name__ == "__main__":
    main()
