#!/usr/bin/env python3
"""Tkinter front end for the audio synchronization command-line scripts."""

import math
import os
import queue
import shlex
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


SCRIPT_DIR = Path(__file__).resolve().parent
MEASURE_SCRIPT = SCRIPT_DIR / "measure_audio_drift.py"
RENDER_SCRIPT = SCRIPT_DIR / "render_synced_audio.py"
BLENDER_SCRIPT = SCRIPT_DIR / "apply_blender_sync.py"
EXPORT_SCRIPT = SCRIPT_DIR / "export_synchronized_video.py"


class AudioSyncGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Audio Video Synchronization")
        self.root.geometry("1050x800")
        self.root.minsize(850, 650)

        self.videos = []
        self.selected_video = None
        self.loading_coarse = False
        self.process = None
        self.events = queue.Queue()
        self.run_buttons = []

        base = Path.cwd()
        self.reference_var = tk.StringVar()
        self.alignment_var = tk.StringVar(value=str(base / "alignment.json"))
        self.wav_output_var = tk.StringVar(value=str(base / "synchronized_audio"))
        self.sample_rate_var = tk.StringVar(value="8000")
        self.query_length_var = tk.StringVar(value="20")
        self.search_pad_var = tk.StringVar(value="1.5")
        self.render_rate_var = tk.StringVar(value="44100")
        self.render_channels_var = tk.StringVar(value="2")
        self.render_bits_var = tk.StringVar(value="24")
        self.overwrite_var = tk.BooleanVar(value=False)
        self.blender_var = tk.StringVar(value=shutil.which("blender") or "blender")
        self.blend_input_var = tk.StringVar()
        self.blend_output_var = tk.StringVar()
        self.media_dir_var = tk.StringVar(value=str(base))
        self.scene_var = tk.StringVar()
        self.fps_var = tk.StringVar()
        self.add_missing_var = tk.BooleanVar(value=True)
        self.fit_scene_var = tk.BooleanVar(value=False)
        self.contiguous_var = tk.BooleanVar(value=False)
        self.export_output_var = tk.StringVar(value=str(base / "synchronized_video.mp4"))
        self.export_start_var = tk.StringVar()
        self.export_end_var = tk.StringVar()
        self.export_reencode_var = tk.BooleanVar(value=False)
        self.export_preset_var = tk.StringVar(value="medium")
        self.export_crf_var = tk.StringVar(value="18")
        self.export_rate_var = tk.StringVar(value="48000")
        self.export_channels_var = tk.StringVar(value="2")
        self.export_audio_bitrate_var = tk.StringVar(value="192k")
        self.export_progress_interval_var = tk.StringVar(value="2")
        self.export_ffmpeg_args_var = tk.StringVar()
        self.export_overwrite_var = tk.BooleanVar(value=False)
        self.export_format_var = tk.StringVar()
        self.coarse_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Add a reference recording and video clips to begin.")

        self.coarse_var.trace_add("write", self._coarse_changed)
        self.export_reencode_var.trace_add("write", self._update_export_range_state)
        self.export_format_var.trace_add("write", self._export_format_changed)
        self._build_menu()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(100, self._poll_events)

    def _build_menu(self):
        menu = tk.Menu(self.root)
        help_menu = tk.Menu(menu, tearoff=False)
        help_menu.add_command(label="Quick help", command=self._quick_help)
        help_menu.add_separator()
        help_menu.add_command(label="Exit", command=self._close)
        menu.add_cascade(label="Help", menu=help_menu)
        self.root.config(menu=menu)

    def _build_ui(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=3)
        self.root.rowconfigure(1, weight=1)

        wizard = ttk.Frame(self.root)
        wizard.grid(row=0, column=0, sticky="nsew", padx=10, pady=(10, 5))
        wizard.columnconfigure(0, weight=1)
        wizard.rowconfigure(1, weight=1)
        self.step_var = tk.StringVar()
        ttk.Label(wizard, textvariable=self.step_var, font="TkHeadingFont").grid(
            row=0, column=0, sticky="w", padx=12, pady=(0, 5)
        )
        self.page_host = ttk.Frame(wizard)
        self.page_host.grid(row=1, column=0, sticky="nsew")
        self.page_host.columnconfigure(0, weight=1)
        self.page_host.rowconfigure(0, weight=1)

        self.pages = []
        self.page_titles = ("Media", "Measure drift", "Export")
        self.current_page_index = None
        self.media_page = self._wizard_page()
        self.measure_page = self._wizard_page()
        self.export_page = self._wizard_page()
        self._build_media_page()
        self._build_measure_page()
        self._build_export_page()

        activity = ttk.LabelFrame(self.root, text="Activity", padding=8)
        activity.grid(row=1, column=0, sticky="nsew", padx=10, pady=(5, 3))
        activity.columnconfigure(0, weight=1)
        activity.rowconfigure(0, weight=1)
        self.log = tk.Text(activity, height=8, wrap="word", state="disabled")
        self.log.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(activity, orient="vertical", command=self.log.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scrollbar.set)

        controls = ttk.Frame(self.root, padding=(10, 3, 10, 10))
        controls.grid(row=2, column=0, sticky="ew")
        controls.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(controls, mode="indeterminate", length=180)
        self.progress.grid(row=0, column=1, padx=(8, 8))
        self.cancel_button = ttk.Button(controls, text="Stop task", command=self._cancel,
                                        state="disabled")
        self.cancel_button.grid(row=0, column=2)
        self.previous_button = ttk.Button(
            controls, text="Previous", command=self._previous_page,
        )
        self.previous_button.grid(row=0, column=3, padx=(16, 4))
        self.next_button = ttk.Button(controls, text="Next", command=self._next_page)
        self.next_button.grid(row=0, column=4)
        ttk.Label(controls, textvariable=self.status_var).grid(row=1, column=0,
            columnspan=5, sticky="ew", pady=(6, 0))
        self._show_page(0)
        self._set_initial_window_size()

    def _wizard_page(self):
        frame = ttk.Frame(self.page_host, padding=12)
        frame.columnconfigure(1, weight=1)
        self.pages.append(frame)
        return frame

    def _show_page(self, index):
        if not 0 <= index < len(self.pages):
            return
        if self.current_page_index is not None:
            self.pages[self.current_page_index].grid_remove()
        self.current_page_index = index
        self.pages[index].grid(row=0, column=0, sticky="nsew")
        self.step_var.set(f"Step {index + 1} of {len(self.pages)}: {self.page_titles[index]}")
        self.previous_button.configure(state="disabled" if index == 0 else "normal")
        self.next_button.configure(state="disabled" if index == len(self.pages) - 1 else "normal")

    def _previous_page(self):
        if self.current_page_index is not None:
            self._show_page(self.current_page_index - 1)

    def _next_page(self):
        if self.current_page_index is not None:
            self._show_page(self.current_page_index + 1)

    def _set_initial_window_size(self):
        initial_page = self.current_page_index
        initial_export = self.export_format_var.get()
        width, height = 1050, 800
        for index, page in enumerate(self.pages):
            self._show_page(index)
            if page is self.export_page:
                for export_format in self.export_formats:
                    self.export_format_var.set(export_format)
                    self.root.update_idletasks()
                    width = max(width, self.root.winfo_reqwidth())
                    height = max(height, self.root.winfo_reqheight())
            else:
                self.root.update_idletasks()
                width = max(width, self.root.winfo_reqwidth())
                height = max(height, self.root.winfo_reqheight())
        self.export_format_var.set(initial_export)
        self._show_page(initial_page)
        self.root.geometry(f"{width}x{height}")

    def _path_row(self, parent, row, label, variable, browse_command, button="Browse..."):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=5)
        ttk.Entry(parent, textvariable=variable).grid(row=row, column=1, sticky="ew", pady=5)
        ttk.Button(parent, text=button, command=browse_command).grid(
            row=row, column=2, padx=(8, 0), pady=5
        )

    def _build_media_page(self):
        tab = self.media_page
        tab.rowconfigure(2, weight=1)
        self._path_row(tab, 0, "Reference audio:", self.reference_var, self._browse_reference)
        ttk.Label(
            tab,
            text="Add videos in reference-recording order. An empty first start means 0 seconds; "
                 "leave later values empty to infer them when clips are contiguous.",
            wraplength=850,
        ).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(5, 10))

        list_frame = ttk.Frame(tab)
        list_frame.grid(row=2, column=0, columnspan=3, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.video_tree = ttk.Treeview(
            list_frame, columns=("order", "coarse", "path"), show="headings", height=12,
            selectmode="browse",
        )
        self.video_tree.heading("order", text="#")
        self.video_tree.heading("coarse", text="Reference start (seconds)")
        self.video_tree.heading("path", text="Video file")
        self.video_tree.column("order", width=45, stretch=False, anchor="center")
        self.video_tree.column("coarse", width=210, stretch=False)
        self.video_tree.column("path", width=650)
        self.video_tree.grid(row=0, column=0, rowspan=6, sticky="nsew")
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.video_tree.yview)
        scroll.grid(row=0, column=1, rowspan=6, sticky="ns")
        self.video_tree.configure(yscrollcommand=scroll.set)
        self.video_tree.bind("<<TreeviewSelect>>", self._video_selected)
        for row, (label, command) in enumerate((
            ("Add videos...", self._add_videos),
            ("Remove", self._remove_video),
            ("Move up", lambda: self._move_video(-1)),
            ("Move down", lambda: self._move_video(1)),
            ("Clear list", self._clear_videos),
        )):
            ttk.Button(list_frame, text=label, command=command, width=15).grid(
                row=row, column=2, sticky="ew", padx=(8, 0), pady=2
            )

        coarse_frame = ttk.LabelFrame(tab, text="Selected clip start override", padding=8)
        coarse_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(10, 5))
        coarse_frame.columnconfigure(1, weight=1)
        ttk.Label(coarse_frame, text="Seconds (first empty = 0):").grid(row=0, column=0, padx=(0, 8))
        ttk.Entry(coarse_frame, textvariable=self.coarse_var, width=18).grid(
            row=0, column=1, sticky="w"
        )
        ttk.Label(
            coarse_frame,
            text="For later clips, empty means infer from the previous clip. Set a value after a gap or overlap.",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

    def _build_measure_page(self):
        tab = self.measure_page
        ttk.Label(
            tab, text="Measure precise offsets and clock drift. This also creates a plain-text report.",
            wraplength=800,
        ).grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 12))
        self._path_row(tab, 1, "Alignment JSON:", self.alignment_var,
                       self._browse_alignment_output, "Save as...")
        ttk.Label(tab, text="The .txt report is written beside it with the same base name.").grid(
            row=2, column=1, columnspan=2, sticky="w"
        )
        advanced = ttk.LabelFrame(tab, text="Analysis settings", padding=10)
        advanced.grid(row=3, column=0, columnspan=3, sticky="ew", pady=15)
        for column, (label, variable) in enumerate((
            ("Sample rate (Hz)", self.sample_rate_var),
            ("Query length (s)", self.query_length_var),
            ("Search margin (s)", self.search_pad_var),
        )):
            ttk.Label(advanced, text=label).grid(row=0, column=column * 2,
                sticky="w", padx=(0, 6))
            ttk.Entry(advanced, textvariable=variable, width=12).grid(
                row=0, column=column * 2 + 1, sticky="w", padx=(0, 20)
            )
        self._run_button(tab, 4, "Measure audio drift", self._measure)

    def _build_export_page(self):
        page = self.export_page
        page.rowconfigure(1, weight=1)
        chooser = ttk.LabelFrame(page, text="Choose an export", padding=10)
        chooser.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 12))
        ttk.Label(chooser, text="Export type:").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.export_format_combo = ttk.Combobox(
            chooser, textvariable=self.export_format_var, state="readonly", width=22,
            values=("WAV files", "Blender project", "Video (MP4)"),
        )
        self.export_format_combo.grid(row=0, column=1, sticky="w")
        ttk.Label(
            chooser,
            text="Select the output to create; only its settings are shown below.",
            wraplength=650,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))

        self.export_panel_host = ttk.Frame(page)
        self.export_panel_host.grid(row=1, column=0, columnspan=3, sticky="nsew")
        self.export_panel_host.columnconfigure(0, weight=1)
        self.export_panel_host.rowconfigure(0, weight=1)
        self.render_panel = self._export_panel()
        self.blender_panel = self._export_panel()
        self.video_panel = self._export_panel()
        self._build_render_panel()
        self._build_blender_panel()
        self._build_video_panel()
        self.export_formats = {
            "WAV files": (
                self.render_panel, "Render synchronized WAV files", self._render,
            ),
            "Blender project": (
                self.blender_panel, "Apply synchronization in Blender", self._apply_blender,
            ),
            "Video (MP4)": (
                self.video_panel, "Export synchronized video", self._export_video,
            ),
        }
        self.export_run_button = ttk.Button(
            page, text="", command=self._run_selected_export,
        )
        self.export_run_button.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(15, 5))
        self.run_buttons.append(self.export_run_button)
        self.export_format_var.set("Video (MP4)")

    def _export_panel(self):
        panel = ttk.Frame(self.export_panel_host)
        panel.columnconfigure(1, weight=1)
        return panel

    def _export_format_changed(self, *_args):
        selected = self.export_format_var.get()
        if selected not in self.export_formats:
            return
        for name, (panel, _text, _command) in self.export_formats.items():
            if name == selected:
                panel.grid(row=0, column=0, sticky="nsew")
            else:
                panel.grid_remove()
        _panel, text, _command = self.export_formats[selected]
        self.export_run_button.configure(text=text)

    def _run_selected_export(self):
        _panel, _text, command = self.export_formats[self.export_format_var.get()]
        command()

    def _build_render_panel(self):
        tab = self.render_panel
        ttk.Label(
            tab, text="Render synchronized WAV files without Blender. Uses the Media page's reference "
                      "when supplied, otherwise the path stored in the alignment.",
            wraplength=800,
        ).grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 12))
        self._path_row(tab, 1, "Alignment JSON:", self.alignment_var,
                       self._browse_alignment_input)
        self._path_row(tab, 2, "WAV output directory:", self.wav_output_var,
                       self._browse_wav_output)
        settings = ttk.LabelFrame(tab, text="WAV settings", padding=10)
        settings.grid(row=3, column=0, columnspan=3, sticky="ew", pady=15)
        ttk.Label(settings, text="Sample rate (Hz)").grid(row=0, column=0, sticky="w")
        ttk.Entry(settings, textvariable=self.render_rate_var, width=10).grid(
            row=0, column=1, sticky="w", padx=(5, 20)
        )
        ttk.Label(settings, text="Channels").grid(row=0, column=2, sticky="w")
        ttk.Spinbox(settings, textvariable=self.render_channels_var, from_=1, to=32,
                    width=6).grid(row=0, column=3, sticky="w", padx=(5, 20))
        ttk.Label(settings, text="Bit depth").grid(row=0, column=4, sticky="w")
        ttk.Combobox(settings, textvariable=self.render_bits_var, values=("16", "24", "32"),
                     state="readonly", width=6).grid(row=0, column=5, sticky="w", padx=5)
        ttk.Checkbutton(tab, text="Overwrite existing WAV files", variable=self.overwrite_var).grid(
            row=4, column=0, columnspan=3, sticky="w"
        )

    def _build_blender_panel(self):
        tab = self.blender_panel
        ttk.Label(
            tab, text="Apply an existing alignment to a Blender project. The output defaults to a "
                     "separate .synced.blend file, leaving the input untouched.",
            wraplength=800,
        ).grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 12))
        self._path_row(tab, 1, "Blender executable:", self.blender_var,
                       self._browse_blender)
        self._path_row(tab, 2, "Input .blend:", self.blend_input_var,
                       self._browse_blend_input)
        self._path_row(tab, 3, "Output .blend (optional):", self.blend_output_var,
                       self._browse_blend_output, "Save as...")
        self._path_row(tab, 4, "Alignment JSON:", self.alignment_var,
                       self._browse_alignment_input)
        self._path_row(tab, 5, "Video directory:", self.media_dir_var,
                       self._browse_media_dir)
        options = ttk.LabelFrame(tab, text="Optional scene settings", padding=10)
        options.grid(row=6, column=0, columnspan=3, sticky="ew", pady=12)
        ttk.Label(options, text="Scene (empty = active)").grid(row=0, column=0, sticky="w")
        ttk.Entry(options, textvariable=self.scene_var, width=22).grid(
            row=0, column=1, sticky="w", padx=(5, 25)
        )
        ttk.Label(options, text="FPS (empty = keep)").grid(row=0, column=2, sticky="w")
        ttk.Entry(options, textvariable=self.fps_var, width=8).grid(
            row=0, column=3, sticky="w", padx=5
        )
        for row, (text, variable) in enumerate((
            ("Create and append missing movie strips", self.add_missing_var),
            ("Fit scene frame range to the videos", self.fit_scene_var),
            ("Require filename-sorted movies to be contiguous", self.contiguous_var),
        ), start=1):
            ttk.Checkbutton(options, text=text, variable=variable).grid(
                row=row, column=0, columnspan=4, sticky="w", pady=(5, 0)
            )

    def _build_video_panel(self):
        tab = self.video_panel
        ttk.Label(
            tab, text="Concatenate the aligned videos into one MP4 with synchronized reference "
                      "audio. Uses the Media page's reference when supplied, otherwise the path "
                      "stored in the alignment. Optional start/end positions apply to the "
                      "concatenated output and are enabled for H.264 reencoding.",
            wraplength=800,
        ).grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 12))
        self._path_row(tab, 1, "Alignment JSON:", self.alignment_var,
                       self._browse_alignment_input)
        self._path_row(tab, 2, "Video directory:", self.media_dir_var,
                       self._browse_media_dir)
        self._path_row(tab, 3, "Output MP4:", self.export_output_var,
                       self._browse_export_output, "Save as...")
        ttk.Label(tab, text="Extra FFmpeg arguments:").grid(
            row=4, column=0, sticky="w", padx=(0, 8), pady=5
        )
        ttk.Entry(tab, textvariable=self.export_ffmpeg_args_var).grid(
            row=4, column=1, columnspan=2, sticky="ew", pady=5
        )
        ttk.Label(
            tab, text='Example: -vf "hqdn3d=4:3:6:4.5" (requires H.264 reencoding).',
        ).grid(row=5, column=0, columnspan=3, sticky="w")

        settings = ttk.LabelFrame(tab, text="Export settings", padding=10)
        settings.grid(row=6, column=0, columnspan=3, sticky="ew", pady=12)
        ttk.Checkbutton(
            settings, text="Reencode video as H.264 (otherwise copy the video streams)",
            variable=self.export_reencode_var,
        ).grid(row=0, column=0, columnspan=6, sticky="w", pady=(0, 8))
        ttk.Label(settings, text="x264 preset").grid(row=1, column=0, sticky="w")
        ttk.Combobox(
            settings, textvariable=self.export_preset_var, state="readonly", width=11,
            values=("ultrafast", "superfast", "veryfast", "faster", "fast", "medium",
                    "slow", "slower", "veryslow"),
        ).grid(row=1, column=1, sticky="w", padx=(5, 20))
        ttk.Label(settings, text="CRF").grid(row=1, column=2, sticky="w")
        ttk.Spinbox(settings, textvariable=self.export_crf_var, from_=0, to=51, width=6).grid(
            row=1, column=3, sticky="w", padx=5
        )
        ttk.Label(settings, text="Start (s, optional)").grid(row=1, column=4, sticky="w")
        self.export_start_entry = ttk.Entry(
            settings, textvariable=self.export_start_var, width=10,
        )
        self.export_start_entry.grid(row=1, column=5, sticky="w", padx=5)
        ttk.Label(settings, text="Sample rate (Hz)").grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(settings, textvariable=self.export_rate_var, width=10).grid(
            row=2, column=1, sticky="w", padx=(5, 20), pady=(8, 0)
        )
        ttk.Label(settings, text="Channels").grid(row=2, column=2, sticky="w", pady=(8, 0))
        ttk.Combobox(
            settings, textvariable=self.export_channels_var, values=("1", "2"),
            state="readonly", width=6,
        ).grid(row=2, column=3, sticky="w", padx=(5, 20), pady=(8, 0))
        ttk.Label(settings, text="AAC bitrate").grid(row=2, column=4, sticky="w", pady=(8, 0))
        ttk.Entry(settings, textvariable=self.export_audio_bitrate_var, width=8).grid(
            row=2, column=5, sticky="w", padx=5, pady=(8, 0)
        )
        ttk.Label(settings, text="Progress interval (s)").grid(
            row=3, column=0, sticky="w", pady=(8, 0)
        )
        ttk.Entry(settings, textvariable=self.export_progress_interval_var, width=8).grid(
            row=3, column=1, sticky="w", padx=5, pady=(8, 0)
        )
        ttk.Checkbutton(
            settings, text="Overwrite existing output", variable=self.export_overwrite_var,
        ).grid(row=3, column=2, columnspan=2, sticky="w", padx=(0, 30), pady=(8, 0))
        ttk.Label(settings, text="End (s, optional)").grid(
            row=3, column=4, sticky="w", pady=(8, 0)
        )
        self.export_end_entry = ttk.Entry(
            settings, textvariable=self.export_end_var, width=10,
        )
        self.export_end_entry.grid(row=3, column=5, sticky="w", padx=5, pady=(8, 0))
        self._update_export_range_state()

    def _update_export_range_state(self, *_args):
        state = "normal" if self.export_reencode_var.get() else "disabled"
        self.export_start_entry.configure(state=state)
        self.export_end_entry.configure(state=state)

    def _run_button(self, parent, row, text, command):
        button = ttk.Button(parent, text=text, command=command)
        button.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(15, 5))
        self.run_buttons.append(button)

    def _set_media_defaults(self, directory):
        self.alignment_var.set(str(directory / "alignment.json"))
        self.wav_output_var.set(str(directory / "synchronized_audio"))
        self.media_dir_var.set(str(directory))
        self.export_output_var.set(str(directory / "synchronized_video.mp4"))

    def _browse_reference(self):
        filename = filedialog.askopenfilename(
            title="Choose reference audio",
            filetypes=(("Audio/video files", "*.mp3 *.wav *.flac *.m4a *.aac *.mp4 *.mov *.MP3 *.WAV *.MP4"), ("All files", "*")),
        )
        if filename:
            self.reference_var.set(filename)
            self._set_media_defaults(Path(filename).resolve().parent)

    def _browse_alignment_output(self):
        filename = filedialog.asksaveasfilename(
            title="Save alignment JSON", defaultextension=".json",
            initialfile=Path(self.alignment_var.get()).name,
            filetypes=(("JSON", "*.json"), ("All files", "*")),
        )
        if filename:
            self.alignment_var.set(filename)

    def _browse_alignment_input(self):
        filename = filedialog.askopenfilename(
            title="Choose alignment JSON", filetypes=(("JSON", "*.json"), ("All files", "*")),
        )
        if filename:
            self.alignment_var.set(filename)

    def _browse_wav_output(self):
        directory = filedialog.askdirectory(title="Choose WAV output directory")
        if directory:
            self.wav_output_var.set(directory)

    def _browse_blender(self):
        filename = filedialog.askopenfilename(title="Choose Blender executable")
        if filename:
            self.blender_var.set(filename)

    def _browse_blend_input(self):
        filename = filedialog.askopenfilename(
            title="Choose Blender project", filetypes=(("Blender projects", "*.blend"), ("All files", "*")),
        )
        if filename:
            self.blend_input_var.set(filename)
            if not self.blend_output_var.get().strip():
                path = Path(filename)
                self.blend_output_var.set(str(path.with_name(path.stem + ".synced.blend")))

    def _browse_blend_output(self):
        filename = filedialog.asksaveasfilename(
            title="Save synchronized Blender project", defaultextension=".blend",
            filetypes=(("Blender projects", "*.blend"), ("All files", "*")),
        )
        if filename:
            self.blend_output_var.set(filename)

    def _browse_media_dir(self):
        directory = filedialog.askdirectory(title="Choose directory containing video files")
        if directory:
            self.media_dir_var.set(directory)

    def _browse_export_output(self):
        filename = filedialog.asksaveasfilename(
            title="Save synchronized video", defaultextension=".mp4",
            initialfile=Path(self.export_output_var.get()).name or "synchronized_video.mp4",
            filetypes=(("MP4 videos", "*.mp4"), ("All files", "*")),
        )
        if filename:
            self.export_output_var.set(filename)

    def _add_videos(self):
        filenames = filedialog.askopenfilenames(
            title="Add video clips",
            filetypes=(("Video files", "*.mp4 *.mov *.mkv *.avi *.mxf *.MP4 *.MOV"), ("All files", "*")),
        )
        if not filenames:
            return
        if not self.videos:
            self._set_media_defaults(Path(filenames[0]).resolve().parent)
        names = {item["path"].name for item in self.videos}
        paths = {item["path"] for item in self.videos}
        for filename in filenames:
            path = Path(filename).resolve()
            if path in paths:
                continue
            if path.name in names:
                messagebox.showerror("Duplicate filename", "Video basenames must be unique.")
                continue
            self.videos.append({"path": path, "coarse": ""})
            names.add(path.name)
            paths.add(path)
        self._reload_videos(len(self.videos) - 1 if self.videos else None)

    def _reload_videos(self, selected=None):
        self.video_tree.delete(*self.video_tree.get_children())
        for index, item in enumerate(self.videos):
            start = item["coarse"] or ("0" if index == 0 else "from previous clip")
            self.video_tree.insert("", "end", iid=str(index),
                                   values=(index + 1, start, str(item["path"])))
        self.selected_video = selected
        self.loading_coarse = True
        self.coarse_var.set(self.videos[selected]["coarse"] if selected is not None else "")
        self.loading_coarse = False
        if selected is not None:
            self.video_tree.selection_set(str(selected))
            self.video_tree.focus(str(selected))
            self.video_tree.see(str(selected))

    def _video_selected(self, _event=None):
        selection = self.video_tree.selection()
        if not selection:
            self.selected_video = None
            return
        index = int(selection[0])
        if index == self.selected_video:
            return
        self.selected_video = index
        self.loading_coarse = True
        self.coarse_var.set(self.videos[index]["coarse"])
        self.loading_coarse = False

    def _coarse_changed(self, *_args):
        if self.loading_coarse or self.selected_video is None:
            return
        if self.selected_video >= len(self.videos):
            return
        self.videos[self.selected_video]["coarse"] = self.coarse_var.get().strip()
        display = self.coarse_var.get().strip() or (
            "0" if self.selected_video == 0 else "from previous clip"
        )
        iid = str(self.selected_video)
        if self.video_tree.exists(iid):
            self.video_tree.set(iid, "coarse", display)

    def _remove_video(self):
        if self.selected_video is None:
            return
        index = self.selected_video
        del self.videos[index]
        new_selection = min(index, len(self.videos) - 1) if self.videos else None
        self._reload_videos(new_selection)

    def _move_video(self, direction):
        index = self.selected_video
        if index is None:
            return
        target = index + direction
        if not 0 <= target < len(self.videos):
            return
        self.videos[index], self.videos[target] = self.videos[target], self.videos[index]
        self._reload_videos(target)

    def _clear_videos(self):
        if self.videos and messagebox.askyesno("Clear videos", "Remove all videos from the list?"):
            self.videos.clear()
            self._reload_videos()

    @staticmethod
    def _existing_file(value, label):
        path = Path(value.strip()).expanduser().resolve()
        if not value.strip() or not path.is_file():
            raise ValueError(f"Choose an existing {label}.")
        return path

    @staticmethod
    def _number(value, label, minimum=0, strict=False):
        try:
            number = float(value)
        except ValueError as exc:
            raise ValueError(f"{label} must be a number.") from exc
        if not math.isfinite(number) or number < minimum or (strict and number == minimum):
            comparison = "greater than" if strict else "at least"
            raise ValueError(f"{label} must be {comparison} {minimum}.")
        return number

    @classmethod
    def _integer(cls, value, label):
        number = cls._number(value, label, 0, strict=True)
        if not number.is_integer():
            raise ValueError(f"{label} must be a whole number.")
        return int(number)

    def _measure(self):
        try:
            reference = self._existing_file(self.reference_var.get(), "reference audio file")
            if not self.alignment_var.get().strip():
                raise ValueError("Choose an alignment JSON output path.")
            alignment = Path(self.alignment_var.get().strip()).expanduser().resolve()
            if not self.videos:
                raise ValueError("Add at least one video clip.")
            sample_rate = self._integer(self.sample_rate_var.get(), "Analysis sample rate")
            self._number(self.query_length_var.get(), "Query length", 0, strict=True)
            self._number(self.search_pad_var.get(), "Search margin")
            command = [
                sys.executable, str(MEASURE_SCRIPT),
                "--reference", str(reference),
                "--output", str(alignment),
                "--sample-rate", str(sample_rate),
                "--query-length", self.query_length_var.get().strip(),
                "--search-pad", self.search_pad_var.get().strip(),
            ]
            for index, item in enumerate(self.videos):
                if not item["path"].is_file():
                    raise ValueError(f"Video file not found: {item['path']}")
                value = str(item["path"])
                if item["coarse"]:
                    coarse = self._number(item["coarse"], f"Reference start for clip {index + 1}")
                    value += f"={coarse:.15g}"
                elif index == 0:
                    value += "=0"
                command += ["--video", value]
        except ValueError as exc:
            messagebox.showerror("Cannot measure drift", str(exc))
            return
        self._start_task(command)

    def _render(self):
        try:
            alignment = self._existing_file(self.alignment_var.get(), "alignment JSON file")
            render_rate = self._integer(self.render_rate_var.get(), "WAV sample rate")
            channels = self._integer(self.render_channels_var.get(), "Channel count")
            output = Path(self.wav_output_var.get().strip()).expanduser().resolve()
            if not self.wav_output_var.get().strip():
                raise ValueError("Choose a WAV output directory.")
            command = [
                sys.executable, str(RENDER_SCRIPT), "--analysis", str(alignment),
                "--output-dir", str(output),
                "--sample-rate", str(render_rate),
                "--channels", str(channels),
                "--bits", self.render_bits_var.get(),
            ]
            if self.reference_var.get().strip():
                reference = self._existing_file(self.reference_var.get(), "reference audio file")
                command += ["--reference", str(reference)]
            if self.overwrite_var.get():
                command.append("--overwrite")
        except ValueError as exc:
            messagebox.showerror("Cannot render WAV files", str(exc))
            return
        self._start_task(command)

    def _apply_blender(self):
        try:
            executable = shutil.which(self.blender_var.get().strip())
            if not executable:
                candidate = Path(self.blender_var.get().strip()).expanduser()
                if candidate.is_file():
                    executable = str(candidate.resolve())
            if not executable:
                raise ValueError("Choose a working Blender executable.")
            project = self._existing_file(self.blend_input_var.get(), "input .blend file")
            alignment = self._existing_file(self.alignment_var.get(), "alignment JSON file")
            media_dir = Path(self.media_dir_var.get().strip()).expanduser().resolve()
            if not media_dir.is_dir():
                raise ValueError("Choose an existing video directory.")
            fps = None
            if self.fps_var.get().strip():
                fps = self._integer(self.fps_var.get(), "FPS")
            command = [
                executable, "--background", str(project), "--python-exit-code", "1",
                "--python", str(BLENDER_SCRIPT), "--",
                "--analysis", str(alignment), "--media-dir", str(media_dir),
            ]
            if self.reference_var.get().strip():
                reference = self._existing_file(self.reference_var.get(), "reference audio file")
                command += ["--reference", str(reference)]
            if self.blend_output_var.get().strip():
                output = Path(self.blend_output_var.get().strip()).expanduser().resolve()
                command += ["--output-blend", str(output)]
            if self.scene_var.get().strip():
                command += ["--scene", self.scene_var.get().strip()]
            if fps is not None:
                command += ["--fps", str(fps)]
            if self.add_missing_var.get():
                command.append("--add-missing-videos")
            if self.fit_scene_var.get():
                command.append("--fit-scene-to-videos")
            if self.contiguous_var.get():
                command.append("--require-contiguous")
        except ValueError as exc:
            messagebox.showerror("Cannot apply Blender synchronization", str(exc))
            return
        self._start_task(command)

    def _export_video(self):
        try:
            alignment = self._existing_file(self.alignment_var.get(), "alignment JSON file")
            media_dir = Path(self.media_dir_var.get().strip()).expanduser().resolve()
            if not media_dir.is_dir():
                raise ValueError("Choose an existing video directory.")
            if not self.export_output_var.get().strip():
                raise ValueError("Choose an output MP4 path.")
            output = Path(self.export_output_var.get().strip()).expanduser().resolve()
            sample_rate = self._integer(self.export_rate_var.get(), "Audio sample rate")
            channels = self._integer(self.export_channels_var.get(), "Channel count")
            if channels not in {1, 2}:
                raise ValueError("Channel count must be 1 or 2.")
            bitrate = self.export_audio_bitrate_var.get().strip()
            if not bitrate:
                raise ValueError("Choose an AAC audio bitrate.")
            progress_interval = self._number(
                self.export_progress_interval_var.get(), "Progress interval", 0, strict=True
            )
            start_text = (self.export_start_var.get().strip()
                          if self.export_reencode_var.get() else "")
            end_text = (self.export_end_var.get().strip()
                        if self.export_reencode_var.get() else "")
            range_start = self._number(start_text, "Export start") if start_text else 0.0
            range_end = self._number(end_text, "Export end", 0, strict=True) if end_text else None
            if range_end is not None and range_end <= range_start:
                raise ValueError("Export end must be greater than export start.")
            ffmpeg_args_text = self.export_ffmpeg_args_var.get().strip()
            if ffmpeg_args_text:
                try:
                    shlex.split(ffmpeg_args_text)
                except ValueError as exc:
                    raise ValueError(f"Additional FFmpeg arguments: {exc}") from exc
            command = [
                sys.executable, str(EXPORT_SCRIPT),
                "--analysis", str(alignment), "--media-dir", str(media_dir),
                "--output", str(output),
                "--sample-rate", str(sample_rate), "--channels", str(channels),
                "--audio-bitrate", bitrate,
                "--progress-interval", f"{progress_interval:.15g}",
            ]
            if start_text:
                command += ["--start-seconds", f"{range_start:.15g}"]
            if range_end is not None:
                command += ["--end-seconds", f"{range_end:.15g}"]
            if self.reference_var.get().strip():
                reference = self._existing_file(self.reference_var.get(), "reference audio file")
                command += ["--reference", str(reference)]
            if self.export_reencode_var.get():
                crf = self._integer(self.export_crf_var.get(), "CRF")
                if crf > 51:
                    raise ValueError("CRF must be between 0 and 51.")
                command += [
                    "--reencode-video", "--preset", self.export_preset_var.get(),
                    "--crf", str(crf),
                ]
            if ffmpeg_args_text:
                command += ["--extra-ffmpeg-args", ffmpeg_args_text]
            if self.export_overwrite_var.get():
                command.append("--overwrite")
        except ValueError as exc:
            messagebox.showerror("Cannot export video", str(exc))
            return
        if output.exists() and "--overwrite" not in command:
            overwrite = messagebox.askyesno(
                "Overwrite existing output?",
                f"The output file already exists:\n{output}\n\n"
                "Do you want to replace it? This cannot be undone.",
                icon=messagebox.WARNING,
                default=messagebox.NO,
                parent=self.root,
            )
            if not overwrite:
                self.status_var.set("Export cancelled; existing output preserved.")
                return
            command.append("--overwrite")
        self._start_task(command)

    def _start_task(self, command):
        if self.process is not None:
            messagebox.showinfo("Task running", "Wait for the current task to finish or stop it first.")
            return
        self._append_log("\n$ " + shlex.join(command))
        self.status_var.set("Task running...")
        try:
            options = {}
            if os.name == "posix":
                options["start_new_session"] = True
            elif os.name == "nt":
                options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            self.process = subprocess.Popen(
                command, cwd=str(SCRIPT_DIR), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", bufsize=1, **options,
            )
        except OSError as exc:
            self.process = None
            self.status_var.set("Could not start task.")
            messagebox.showerror("Could not start task", str(exc))
            return
        self._set_running(True)
        worker = threading.Thread(target=self._read_process_output, args=(self.process,), daemon=True)
        worker.start()

    def _read_process_output(self, process):
        assert process.stdout is not None
        for line in process.stdout:
            self.events.put(("log", line.rstrip()))
        return_code = process.wait()
        self.events.put(("done", return_code))

    def _poll_events(self):
        try:
            while True:
                event, value = self.events.get_nowait()
                if event == "log":
                    self._append_log(value)
                else:
                    self.process = None
                    self._set_running(False)
                    if value == 0:
                        self.status_var.set("Task completed successfully.")
                        self._append_log("Task completed successfully.")
                    else:
                        self.status_var.set(f"Task failed or was stopped (exit code {value}).")
                        self._append_log(f"Task finished with exit code {value}.")
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _set_running(self, running):
        for button in self.run_buttons:
            button.configure(state="disabled" if running else "normal")
        self.cancel_button.configure(state="normal" if running else "disabled")
        if running:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _append_log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _cancel(self):
        process = self.process
        if process is None or process.poll() is not None:
            return
        self.status_var.set("Stopping task...")
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            elif os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                process.terminate()
        except OSError as exc:
            self._append_log(f"Could not stop task: {exc}")

    def _quick_help(self):
        messagebox.showinfo(
            "Quick help",
            "1. In Media, choose the reference audio and add videos in recording order.\n\n"
            "2. Optionally enter the first video's approximate reference start in seconds. "
            "Empty means 0. Leave contiguous later clips empty; set a value after a gap.\n\n"
            "3. Select Next to open Measure drift and create alignment.json and alignment.txt.\n\n"
            "4. Select Next to open Export. Choose WAV files to render synchronized audio, "
            "Blender project to synchronize a Blender project, or Video (MP4) to concatenate "
            "the clips with synchronized audio. Complete the settings shown for that export.\n\n"
            "Video export offers stream copy for speed or H.264 reencoding for compatibility. "
            "Optional start/end positions select a range when H.264 reencoding is enabled.\n\n"
            "Use Previous and Next to move between steps without clearing your entries. "
            "The existing Python scripts run as subprocesses; their output appears in Activity.",
        )

    def _close(self):
        if self.process is not None and self.process.poll() is None:
            if not messagebox.askyesno("Task running", "Stop the current task and exit?"):
                return
            self._cancel()
        self.root.destroy()


def main():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise SystemExit(f"Cannot start the graphical interface: {exc}") from exc
    AudioSyncGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
