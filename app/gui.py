"""Simple tkinter window for the compressor."""

import os
import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import compressor

CONFIRM_TEXT = (
    "This will REPLACE your original photos and videos with compressed versions. "
    "It cannot be undone.\n\n"
    "Tip: run 'Preview samples' first and check the results.\n\n"
    "Continue?"
)


class App:
    def __init__(self, root):
        self.root = root
        root.title("Media Compressor")
        root.geometry("760x600")

        cfg = compressor.load_config()
        self.folder = tk.StringVar(value=cfg["folder"])
        preset = cfg["preset"] if cfg["preset"] in compressor.PRESETS else compressor.DEFAULT_PRESET
        self.preset = tk.StringVar(value=preset)
        self.sample_photos = tk.IntVar(value=cfg["sample_photos"])
        self.sample_videos = tk.IntVar(value=cfg["sample_videos"])
        self.skip_cloud = tk.BooleanVar(value=cfg["skip_cloud_only"])

        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None

        top = ttk.Frame(root, padding=10)
        top.pack(fill="x")
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="Folder:").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.folder).grid(row=1, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(top, text="Browse...", command=self.browse).grid(row=1, column=1)
        ttk.Checkbutton(
            top, text="Skip files not yet downloaded from OneDrive", variable=self.skip_cloud
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))

        ffmpeg_row = ttk.Frame(top)
        ffmpeg_row.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.ffmpeg_status = ttk.Label(ffmpeg_row)
        self.ffmpeg_status.pack(side="left")
        ttk.Button(ffmpeg_row, text="Select ffmpeg folder...", command=self.pick_ffmpeg).pack(side="left", padx=6)
        ttk.Button(
            ffmpeg_row, text="Download ffmpeg", command=lambda: webbrowser.open(compressor.FFMPEG_DOWNLOAD_URL)
        ).pack(side="left")
        self.refresh_ffmpeg_status()

        step1 = ttk.LabelFrame(root, text="Step 1: Preview (originals are never touched)", padding=8)
        step1.pack(fill="x", padx=10, pady=(4, 0))
        ttk.Label(step1, text="Sample:").pack(side="left")
        ttk.Spinbox(step1, from_=0, to=100, width=4, textvariable=self.sample_photos).pack(side="left", padx=(6, 2))
        ttk.Label(step1, text="photos").pack(side="left")
        ttk.Spinbox(step1, from_=0, to=20, width=4, textvariable=self.sample_videos).pack(side="left", padx=(8, 2))
        ttk.Label(step1, text="videos").pack(side="left")
        self.preview_btn = ttk.Button(step1, text="Preview samples (all presets)", command=self.start_preview)
        self.preview_btn.pack(side="left", padx=10)
        ttk.Button(step1, text="Open preview folder", command=self.open_preview).pack(side="left")

        step2 = ttk.LabelFrame(root, text="Step 2: Compress the whole folder (replaces originals)", padding=8)
        step2.pack(fill="x", padx=10, pady=(6, 0))
        ttk.Label(step2, text="Quality:").pack(side="left")
        ttk.Combobox(
            step2, textvariable=self.preset, values=list(compressor.PRESETS), state="readonly"
        ).pack(side="left", padx=6)
        self.compress_btn = ttk.Button(step2, text="Compress", command=self.start_compress)
        self.compress_btn.pack(side="left", padx=6)
        self.stop_btn = ttk.Button(step2, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left")

        self.bar = ttk.Progressbar(root, mode="determinate")
        self.bar.pack(fill="x", padx=10, pady=10)
        self.output = ScrolledText(root, state="disabled", height=15)
        self.output.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        root.after(100, self.poll)

    def browse(self):
        chosen = filedialog.askdirectory(initialdir=self.folder.get() or None)
        if chosen:
            self.folder.set(chosen.replace("/", "\\"))

    def refresh_ffmpeg_status(self):
        exe = compressor.find_tool("ffmpeg")
        self.ffmpeg_status.configure(
            text=f"ffmpeg: {exe}" if exe else "ffmpeg: not found (videos will be skipped)"
        )

    def pick_ffmpeg(self):
        chosen = filedialog.askdirectory(title="Select the folder containing ffmpeg.exe")
        if not chosen:
            return
        chosen = os.path.normpath(chosen)
        if not compressor.find_tool("ffmpeg", chosen):
            messagebox.showerror(
                "Media Compressor", "ffmpeg.exe was not found in that folder (or its 'bin' subfolder)."
            )
            return
        compressor.save_config({**compressor.load_config(), "ffmpeg_dir": chosen})
        self.refresh_ffmpeg_status()

    def open_preview(self):
        if compressor.PREVIEW_DIR.is_dir():
            os.startfile(compressor.PREVIEW_DIR)
        else:
            messagebox.showinfo("Media Compressor", "No preview yet. Run 'Preview samples' first.")

    def write(self, text):
        self.output.configure(state="normal")
        self.output.insert("end", text + "\n")
        self.output.see("end")
        self.output.configure(state="disabled")

    def count(self, var):
        try:
            return max(0, var.get())
        except tk.TclError:
            return 0

    def valid_folder(self):
        folder = self.folder.get().strip()
        if not folder or not os.path.isdir(folder):
            messagebox.showerror("Media Compressor", "Please choose a valid folder.")
            return None
        if not compressor.ffmpeg_available():
            messagebox.showwarning("Media Compressor", compressor.FFMPEG_HELP)
        return folder

    def start_preview(self):
        folder = self.valid_folder()
        if folder:
            self.launch(
                folder,
                lambda: compressor.preview(
                    folder,
                    photos=self.count(self.sample_photos),
                    videos=self.count(self.sample_videos),
                    skip_cloud_only=self.skip_cloud.get(),
                    **self.hooks(),
                ),
            )

    def start_compress(self):
        folder = self.valid_folder()
        if folder and messagebox.askokcancel("Media Compressor", CONFIRM_TEXT):
            preset = self.preset.get()
            self.launch(
                folder,
                lambda: compressor.run(
                    folder, preset_name=preset, skip_cloud_only=self.skip_cloud.get(), **self.hooks()
                ),
            )

    def hooks(self):
        return {
            "log": lambda m: self.events.put(("log", m)),
            "progress": lambda d, t: self.events.put(("progress", (d, t))),
            "should_stop": self.stop_event.is_set,
        }

    def launch(self, folder, job):
        compressor.save_config(
            {
                **compressor.load_config(),
                "folder": folder,
                "preset": self.preset.get(),
                "sample_photos": self.count(self.sample_photos),
                "sample_videos": self.count(self.sample_videos),
                "skip_cloud_only": self.skip_cloud.get(),
            }
        )
        self.stop_event.clear()
        self.bar["value"] = 0
        self.preview_btn.configure(state="disabled")
        self.compress_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.worker = threading.Thread(target=self.work, args=(job,), daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.stop_btn.configure(state="disabled")
        self.write("Stopping after the current file...")

    def work(self, job):
        try:
            job()
        except Exception as e:
            compressor.logger.exception("Run failed")
            self.events.put(("log", f"Something went wrong: {e}"))
        self.events.put(("done", None))

    def poll(self):
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.write(data)
            elif kind == "progress":
                done, total = data
                self.bar["maximum"] = max(total, 1)
                self.bar["value"] = done
            else:
                self.preview_btn.configure(state="normal")
                self.compress_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
        self.root.after(100, self.poll)


def launch():
    root = tk.Tk()
    App(root)
    root.mainloop()
