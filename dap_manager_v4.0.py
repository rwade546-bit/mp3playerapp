import csv
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

# Optional metadata reading/writing (install via: pip install mutagen)
try:
    import mutagen
    HAS_MUTAGEN = True
except ImportError:
    HAS_MUTAGEN = False

try:
    import yt_dlp
    HAS_YTDLP = True
except ImportError:
    HAS_YTDLP = False

# Optional acoustic fingerprinting (install via: pip install pyacoustid + fpcalc binary)
try:
    import acoustid
    HAS_ACOUSTID = True
except ImportError:
    HAS_ACOUSTID = False

try:
    import imageio_ffmpeg
    HAS_IMAGEIO_FFMPEG = True
except ImportError:
    HAS_IMAGEIO_FFMPEG = False

SUPPORTED_EXTS = ('.mp3', '.flac', '.wav', '.aac', '.m4a', '.ogg', '.wma', '.alac', '.ape', '.dsf')
DEFAULT_ACOUSTID_KEY = os.environ.get("ACOUSTID_API_KEY", "")
MB_USER_AGENT = "FosiDAPManager/3.0 (https://github.com/rwade546-bit/mp3playerapp)"


class FosiDAPManager:
    def __init__(self, root):
        self.root = root
        self.root.title("Fosi Audio DAP Neo — Batch Acoustic Tagger & Library Organizer")
        self.root.geometry("1340x790")
        self.root.minsize(1120, 660)

        # In __init__:
        self.yt_cookie_browser = tk.StringVar(value="chrome")
        self.yt_allow_playlist = tk.BooleanVar(value=False)

        # State variables
        self.pc_library_path = tk.StringVar(value=os.path.expanduser("~/Music"))
        self.dap_mount_path = tk.StringVar(value="Not Connected")
        self.acoustid_api_key = tk.StringVar(value=DEFAULT_ACOUSTID_KEY)
        self.use_fingerprint = tk.BooleanVar(value=True)

        # PC & DAP Organization settings
        self.pc_subfolder_root = tk.StringVar(value="Albums")
        self.organize_pc_folders = tk.BooleanVar(value=True)
        self.rename_on_save = tk.BooleanVar(value=True)
        self.organize_dap_folders = tk.BooleanVar(value=True)

        self.search_query = tk.StringVar()
        self.status_text = tk.StringVar(value="Ready. Select your PC Music folder and Fosi DAP drive.")

        # Editor form variables
        self.edit_title = tk.StringVar()
        self.edit_artist = tk.StringVar()
        self.edit_album = tk.StringVar()
        self.edit_track_num = tk.StringVar()
        self.naming_pattern = tk.StringVar(value="{track} - {title}")

        # Batch processing control
        self._batch_running = False
        self._batch_cancel_requested = False

        # Track stores: path -> metadata dict
        self.pc_tracks = {}
        self.dap_tracks = {}
        self._last_mb_request = 0.0

        # YouTube MP3 batch downloader state
        self.yt_output_dir = tk.StringVar(value=os.path.expanduser("~/Music"))
        self.yt_bitrate = tk.StringVar(value="192")
        self.yt_auto_refresh = tk.BooleanVar(value=True)
        self._yt_running = False
        self._yt_cancel_requested = False

        self._setup_styles()
        self._build_ui()

        if os.path.isdir(self.pc_library_path.get()):
            self.scan_pc_library()

    def _setup_styles(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview", rowheight=25, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"))

    def _build_ui(self):
        # --- TOP TOOLBAR ---
        top_bar = ttk.Frame(self.root, padding=(10, 10, 10, 5))
        top_bar.pack(fill=tk.X)

        ttk.Button(top_bar, text="📁 Set Main PC Folder", command=self.select_pc_folder).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(top_bar, text="🔄 Refresh Library", command=self.refresh_pc_library).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Entry(top_bar, textvariable=self.pc_library_path, width=26, state="readonly").pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(top_bar, text="🎵 Select Fosi DAP Drive", command=self.select_dap_folder).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Entry(top_bar, textvariable=self.dap_mount_path, width=22, state="readonly").pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(top_bar, text="📄 Import CSV", command=self.import_csv_metadata).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top_bar, text="⬇️ Export CSV", command=self.export_csv_template).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top_bar, text="Filter:").pack(side=tk.LEFT, padx=(4, 4))
        search_entry = ttk.Entry(top_bar, textvariable=self.search_query, width=18)
        search_entry.pack(side=tk.LEFT)
        search_entry.bind("<KeyRelease>", lambda e: self.filter_pc_tree())

        # --- ACOUSTID & FOLDER STRUCTURE CONFIG BAR ---
        cfg_bar = ttk.Frame(self.root, padding=(10, 0, 10, 4))
        cfg_bar.pack(fill=tk.X)

        ttk.Checkbutton(
            cfg_bar,
            text="Chromaprint / fpcalc + MusicBrainz",
            variable=self.use_fingerprint
        ).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(cfg_bar, text="AcoustID Key:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(cfg_bar, textvariable=self.acoustid_api_key, width=18, show="*").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(cfg_bar, text="Check fpcalc", command=self.check_fpcalc_status).pack(side=tk.LEFT, padx=(0, 16))

        ttk.Label(cfg_bar, text="PC Subfolder Root:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(cfg_bar, textvariable=self.pc_subfolder_root, width=14).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(cfg_bar, text="(e.g. Albums → Artist → Album → Track)", foreground="#555555").pack(side=tk.LEFT)

        # --- WORKSPACE NOTEBOOK (TABS) ---
        notebook = ttk.Notebook(self.root)
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        library_tab = ttk.Frame(notebook)
        yt_tab = ttk.Frame(notebook, padding=12)
        notebook.add(library_tab, text=" 🎵 Library & DAP Manager ")
        notebook.add(yt_tab, text=" 📥 YouTube MP3 Batch ")

        # --- MAIN SPLIT PANE (INSIDE LIBRARY TAB) ---
        paned = ttk.PanedWindow(library_tab, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        # LEFT PANE: PC LIBRARY + TAG/NAMING EDITOR
        left_container = ttk.Frame(paned)
        paned.add(left_container, weight=3)

        lib_frame = ttk.LabelFrame(left_container, text=" Local PC Music Library ", padding=8)
        lib_frame.pack(fill=tk.BOTH, expand=True)

        self.pc_tree = self._create_track_treeview(lib_frame, compact=False)
        self.pc_tree.pack(fill=tk.BOTH, expand=True)
        self.pc_tree.bind("<<TreeviewSelect>>", self.on_pc_track_select)

        sync_controls = ttk.Frame(lib_frame, padding=(0, 8, 0, 0))
        sync_controls.pack(fill=tk.X)
        ttk.Button(sync_controls, text="Select All", command=self.select_all_pc_tracks).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Checkbutton(
            sync_controls,
            text="Mirror Subfolder/Artist/Album on DAP",
            variable=self.organize_dap_folders
        ).pack(side=tk.LEFT)
        ttk.Button(
            sync_controls,
            text="Sync Selected to DAP ➔",
            style="Accent.TButton",
            command=self.sync_selected_to_dap
        ).pack(side=tk.RIGHT)

        # METADATA, BATCH & FOLDER ORGANIZER PANEL
        editor_frame = ttk.LabelFrame(left_container, text=" Song Naming, Batch Lookup & Folder Organizer ", padding=8)
        editor_frame.pack(fill=tk.X, pady=(8, 0))

        # Row 1: Title, Track #, Single Lookup
        r1 = ttk.Frame(editor_frame)
        r1.pack(fill=tk.X, pady=2)
        ttk.Label(r1, text="Title:", width=8).pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self.edit_title, width=34).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(r1, text="Track #:", width=7).pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self.edit_track_num, width=7).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(r1, text="🎧 Lookup Single (Interactive)", command=self.lookup_single_metadata).pack(side=tk.LEFT)

        # Row 2: Artist, Album, Batch Lookup
        r2 = ttk.Frame(editor_frame)
        r2.pack(fill=tk.X, pady=2)
        ttk.Label(r2, text="Artist:", width=8).pack(side=tk.LEFT)
        ttk.Entry(r2, textvariable=self.edit_artist, width=34).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(r2, text="Album:", width=7).pack(side=tk.LEFT)
        ttk.Entry(r2, textvariable=self.edit_album, width=26).pack(side=tk.LEFT, padx=(0, 10))

        self.batch_btn = ttk.Button(
            r2,
            text="⚡ Batch Lookup & Organize Selected",
            style="Accent.TButton",
            command=self.start_batch_processing
        )
        self.batch_btn.pack(side=tk.LEFT, padx=(0, 4))

        self.cancel_batch_btn = ttk.Button(
            r2,
            text="Stop",
            command=self.cancel_batch_processing,
            state=tk.DISABLED
        )
        self.cancel_batch_btn.pack(side=tk.LEFT)

        # Row 3: Naming Pattern, Folder Organization Toggle & Manual Save
        r3 = ttk.Frame(editor_frame)
        r3.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(r3, text="Filename:", width=8).pack(side=tk.LEFT)
        pattern_combo = ttk.Combobox(
            r3,
            textvariable=self.naming_pattern,
            values=["{track} - {title}", "{artist} - {title}", "{track} - {artist} - {title}", "{title}"],
            width=24
        )
        pattern_combo.pack(side=tk.LEFT, padx=(0, 10))
        ttk.Checkbutton(r3, text="Rename file", variable=self.rename_on_save).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Checkbutton(
            r3,
            text="Move into Subfolder/Artist/Album",
            variable=self.organize_pc_folders
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            r3,
            text="💾 Save & Organize Selected",
            style="Accent.TButton",
            command=self.save_and_organize_selected
        ).pack(side=tk.RIGHT)

        # RIGHT PANE: FOSI DAP STORAGE
        right_frame = ttk.LabelFrame(paned, text=" Fosi Audio DAP Neo Storage ", padding=8)
        paned.add(right_frame, weight=2)

        self.dap_tree = self._create_track_treeview(right_frame, compact=True)
        self.dap_tree.pack(fill=tk.BOTH, expand=True)

        self.storage_label = ttk.Label(right_frame, text="Device Storage: Not Connected", font=("Segoe UI", 8))
        self.storage_label.pack(anchor=tk.W, pady=(6, 2))

        self.storage_bar = ttk.Progressbar(right_frame, orient=tk.HORIZONTAL, mode="determinate")
        self.storage_bar.pack(fill=tk.X, pady=(0, 8))

        right_controls = ttk.Frame(right_frame)
        right_controls.pack(fill=tk.X)
        ttk.Button(right_controls, text="📝 Create .M3U Playlist", command=self.create_m3u_playlist).pack(side=tk.LEFT)
        ttk.Button(right_controls, text="🗑️ Delete Selected", command=self.delete_from_dap).pack(side=tk.RIGHT)

        # --- YOUTUBE MP3 BATCH TAB ---
        yt_top = ttk.LabelFrame(yt_tab, text=" Destination & Audio Quality ", padding=10)
        yt_top.pack(fill=tk.X)

        ttk.Label(yt_top, text="Output Folder:").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Entry(yt_top, textvariable=self.yt_output_dir, width=42).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(yt_top, text="Browse...", command=self.select_yt_output_folder).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(yt_top, text="Use PC Library", command=lambda: self.yt_output_dir.set(self.pc_library_path.get())).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(yt_top, text="MP3 Bitrate:").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Combobox(
            yt_top,
            textvariable=self.yt_bitrate,
            values=["128", "192", "256", "320"],
            width=6,
            state="readonly"
        ).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Checkbutton(
            yt_top,
            text="Allow full playlists",
            variable=self.yt_allow_playlist
        ).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Checkbutton(
            yt_top,
            text="Refresh PC Library on finish",
            variable=self.yt_auto_refresh
        ).pack(side=tk.LEFT)

        yt_urls_frame = ttk.LabelFrame(yt_tab, text=" Playlist or Video URLs (one URL per line) ", padding=10)
        yt_urls_frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))

        self.yt_url_text = tk.Text(
            yt_urls_frame,
            height=7,
            font=("Consolas", 10),
            bg="white",
            fg="black",
            insertbackground="black",
            state=tk.NORMAL
        )
        self.yt_url_text.pack(fill=tk.BOTH, expand=True)
        self.yt_url_text.bind("<Button-1>", lambda e: self.yt_url_text.focus_set())

        yt_actions = ttk.Frame(yt_urls_frame, padding=(0, 8, 0, 0))
        yt_actions.pack(fill=tk.X)

        self.yt_start_btn = ttk.Button(
            yt_actions,
            text="⬇️ Download Batch as MP3",
            style="Accent.TButton",
            command=self.start_yt_batch_download
        )
        self.yt_start_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.yt_stop_btn = ttk.Button(
            yt_actions,
            text="Stop",
            command=self.cancel_yt_batch_download,
            state=tk.DISABLED
        )
        self.yt_stop_btn.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(yt_actions, text="Clear URLs", command=lambda: self.yt_url_text.delete("1.0", tk.END)).pack(side=tk.LEFT)

        yt_log_frame = ttk.LabelFrame(yt_tab, text=" Download & Conversion Log ", padding=10)
        yt_log_frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))

        self.yt_log_text = tk.Text(yt_log_frame, height=8, font=("Consolas", 9), state=tk.DISABLED)
        self.yt_log_text.pack(fill=tk.BOTH, expand=True)

        # --- BOTTOM STATUS BAR ---
        status_bar = ttk.Frame(self.root, padding=(10, 4))
        status_bar.pack(fill=tk.X)

        ttk.Label(status_bar, textvariable=self.status_text).pack(side=tk.LEFT)
        fp_badge = "pyacoustid: Ready" if HAS_ACOUSTID else "pyacoustid: Not Installed"
        tag_badge = "mutagen: Ready" if HAS_MUTAGEN else "mutagen: Optional"
        ttk.Label(status_bar, text=f"{fp_badge} | {tag_badge}", foreground="#555555").pack(side=tk.RIGHT)

    def refresh_pc_library(self):
        path = self.pc_library_path.get()
        if not os.path.isdir(path):
            messagebox.showwarning("Folder Not Found", "Select a valid Main PC Folder first.")
            return
        prev_selected = [iid for iid in self.pc_tree.selection() if os.path.exists(iid)]
        self.scan_pc_library()
        valid_sel = [iid for iid in prev_selected if self.pc_tree.exists(iid)]
        if valid_sel:
            self.pc_tree.selection_set(valid_sel)
        self.status_text.set(f"Refreshed PC library: {len(self.pc_tracks)} track(s) found.")

    def select_yt_output_folder(self):
        folder = filedialog.askdirectory(title="Select MP3 Download Output Folder")
        if folder:
            self.yt_output_dir.set(folder)

    def _append_yt_log(self, message):
        self.yt_log_text.config(state=tk.NORMAL)
        self.yt_log_text.insert(tk.END, message.rstrip() + "\n")
        self.yt_log_text.see(tk.END)
        self.yt_log_text.config(state=tk.DISABLED)

    def start_yt_batch_download(self):
        if self._yt_running:
            return
        if not HAS_YTDLP:
            messagebox.showwarning(
                "yt-dlp Not Installed",
                "Install yt-dlp first:\n\npip install -U yt-dlp\n\nAlso make sure ffmpeg is installed for MP3 conversion."
            )
            return

        raw_lines = self.yt_url_text.get("1.0", tk.END).splitlines()
        urls = [line.strip() for line in raw_lines if line.strip() and not line.strip().startswith("#")]
        if not urls:
            messagebox.showinfo("No URLs", "Paste one or more YouTube playlist or video URLs first.")
            return

        out_dir = self.yt_output_dir.get().strip() or os.path.expanduser("~/Music")
        os.makedirs(out_dir, exist_ok=True)
        bitrate = self.yt_bitrate.get().strip() or "192"

        self._yt_running = True
        self._yt_cancel_requested = False
        self.yt_start_btn.config(state=tk.DISABLED)
        self.yt_stop_btn.config(state=tk.NORMAL)
        self._append_yt_log(f"--- Starting batch ({len(urls)} URL source(s)) -> {out_dir} [{bitrate} kbps MP3] ---")

        threading.Thread(
            target=self._yt_batch_worker,
            args=(urls, out_dir, bitrate),
            daemon=True
        ).start()

    def cancel_yt_batch_download(self):
        if self._yt_running:
            self._yt_cancel_requested = True
            self.root.after(0, lambda: self._append_yt_log("Stop requested — finishing current item..."))

    def _yt_batch_worker(self, urls, out_dir, bitrate):
            class UserCancelledBatch(BaseException):
                pass

            manager = self

            class YtLogger:
                def debug(self, msg):
                    if manager._yt_cancel_requested:
                        raise UserCancelledBatch()
                    if msg.startswith("[download]") or msg.startswith("[ExtractAudio]"):
                        manager.root.after(0, lambda m=msg: manager._append_yt_log(m))

                def warning(self, msg):
                    if manager._yt_cancel_requested:
                        raise UserCancelledBatch()
                    manager.root.after(0, lambda m=msg: manager._append_yt_log(f"WARNING: {m}"))

                def error(self, msg):
                    manager.root.after(0, lambda m=msg: manager._append_yt_log(f"ERROR: {m}"))

            def progress_hook(d):
                if self._yt_cancel_requested:
                    raise UserCancelledBatch()
                if d.get("status") == "finished":
                    fname = os.path.basename(d.get("filename", ""))
                    self.root.after(0, lambda fn=fname: self.status_text.set(f"Converting to MP3: {fn}"))

            allow_playlist = self.yt_allow_playlist.get()
            if allow_playlist:
                outtmpl = os.path.join(
                    out_dir,
                    "%(playlist_title,Singles)s",
                    "%(playlist_index&{:02d} - |)s%(title)s.%(ext)s"
                )
            else:
                outtmpl = os.path.join(out_dir, "Singles", "%(title)s.%(ext)s")

            ydl_opts = {
                "format": "bestaudio/best",
                "outtmpl": outtmpl,
                "noplaylist": not allow_playlist,
                "ignoreerrors": True,
                "sleep_interval_requests": 1,
                "sleep_interval": 1,
                "max_sleep_interval": 6,
                "logger": YtLogger(),
                "progress_hooks": [progress_hook],
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": bitrate,
                    },
                    {
                        "key": "FFmpegMetadata",
                    },
                ],
            }

            if HAS_IMAGEIO_FFMPEG:
                try:
                    ydl_opts["ffmpeg_location"] = imageio_ffmpeg.get_ffmpeg_exe()
                    browser = self.yt_cookie_browser.get().strip().lower()
                    if browser and browser != "none":
                        ydl_opts["cookiesfrombrowser"] = (browser,)
                except Exception as e:
                    self.root.after(0, lambda err=e: self._append_yt_log(f"WARNING: imageio_ffmpeg lookup failed: {err}"))

            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.download(urls)
            except UserCancelledBatch:
                self.root.after(0, lambda: self._append_yt_log("Batch cancelled by user."))
            except Exception as e:
                self.root.after(0, lambda err=e: self._append_yt_log(f"Batch stopped: {err}"))

            self.root.after(0, self._on_yt_batch_complete)

    def _on_yt_batch_complete(self):
        self._yt_running = False
        self.yt_start_btn.config(state=tk.NORMAL)
        self.yt_stop_btn.config(state=tk.DISABLED)
        self._append_yt_log("--- Batch finished ---")
        self.status_text.set("YouTube MP3 batch finished.")

        if self.yt_auto_refresh.get() and os.path.isdir(self.pc_library_path.get()):
            self.scan_pc_library()

    def _create_track_treeview(self, parent, compact=False):
        cols = ("title", "artist", "format", "size") if compact else ("track", "title", "artist", "album", "format", "size")
        tree = ttk.Treeview(parent, columns=cols, show="headings", selectmode="extended")

        if not compact:
            tree.heading("track", text="#")
            tree.column("track", width=38, anchor=tk.CENTER)
            tree.heading("album", text="Album")
            tree.column("album", width=135)

        tree.heading("title", text="Track Title")
        tree.heading("artist", text="Artist")
        tree.heading("format", text="Format")
        tree.heading("size", text="Size (MB)")

        tree.column("title", width=185)
        tree.column("artist", width=130)
        tree.column("format", width=55, anchor=tk.CENTER)
        tree.column("size", width=65, anchor=tk.E)

        tree._anchor_id = None

        def on_shift_click(event):
            clicked_id = tree.identify_row(event.y)
            if not clicked_id:
                return "break"
            children = list(tree.get_children())
            if not children:
                return "break"

            anchor_id = getattr(tree, "_anchor_id", None)
            if not anchor_id or anchor_id not in children:
                sel = tree.selection()
                anchor_id = sel[0] if sel else children[0]
                tree._anchor_id = anchor_id

            start_idx = children.index(anchor_id)
            end_idx = children.index(clicked_id)
            low, high = min(start_idx, end_idx), max(start_idx, end_idx)
            tree.selection_set(children[low:high + 1])
            tree.focus(clicked_id)
            return "break"

        def on_normal_click(event):
            clicked_id = tree.identify_row(event.y)
            if clicked_id:
                tree._anchor_id = clicked_id

        tree.bind("<Shift-Button-1>", on_shift_click)
        tree.bind("<Button-1>", on_normal_click)

        def on_shift_arrow(event, direction):
            children = list(tree.get_children())
            if not children:
                return "break"

            focus_id = tree.focus() or (tree.selection()[-1] if tree.selection() else children[0])
            if focus_id not in children:
                focus_id = children[0]

            anchor_id = getattr(tree, "_anchor_id", None)
            if not anchor_id or anchor_id not in children:
                anchor_id = focus_id
                tree._anchor_id = anchor_id

            curr_idx = children.index(focus_id)
            next_idx = max(0, min(len(children) - 1, curr_idx + direction))
            next_id = children[next_idx]

            start_idx = children.index(anchor_id)
            end_idx = children.index(next_id)
            low, high = min(start_idx, end_idx), max(start_idx, end_idx)

            tree.selection_set(children[low:high + 1])
            tree.focus(next_id)
            tree.see(next_id)
            return "break"

        tree.bind("<Shift-Down>", lambda e: on_shift_arrow(e, 1))
        tree.bind("<Shift-Up>", lambda e: on_shift_arrow(e, -1))

        scrollbar = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        return tree

    def select_all_pc_tracks(self):
        items = self.pc_tree.get_children()
        self.pc_tree.selection_set(items)

    # --- FPCALC CHECK ---
    def check_fpcalc_status(self):
        if not HAS_ACOUSTID:
            messagebox.showwarning(
                "pyacoustid Not Installed",
                "Install pyacoustid with:\n\npip install pyacoustid\n\nAlso install fpcalc and add it to your PATH."
            )
            return

        fpcalc_bin = shutil.which("fpcalc")
        if fpcalc_bin:
            messagebox.showinfo("fpcalc Found", f"Chromaprint fpcalc binary located at:\n{fpcalc_bin}")
        else:
            messagebox.showwarning(
                "fpcalc Not Found on PATH",
                "Could not find 'fpcalc' on your system PATH.\n\n"
                "Place fpcalc (or fpcalc.exe) in /usr/local/bin or another PATH folder and restart."
            )

    # --- METADATA PARSING & CLEANUP ---
    def _clean_youtube_or_rip_title(self, raw_name):
        cleaned = re.sub(
            r'[\(\[\{](official\s*(video|audio|music\s*video)|lyrics?|hd|4k|hq)[\)\]\}]',
            '',
            raw_name,
            flags=re.IGNORECASE
        )
        return re.sub(r'\s+', ' ', cleaned).strip()

    def _extract_metadata(self, filepath):
        filename = os.path.basename(filepath)
        name_no_ext, ext = os.path.splitext(filename)
        size_mb = round(os.path.getsize(filepath) / (1024 * 1024), 2)

        title = self._clean_youtube_or_rip_title(name_no_ext)
        artist = "Unknown Artist"
        album = "Unknown Album"
        track_num = ""

        m = re.match(r'^(\d{1,2})\s*[-._]\s*(.+)$', title)
        if m:
            track_num = m.group(1).zfill(2)
            title = m.group(2).strip()

        if HAS_MUTAGEN:
            try:
                audio = mutagen.File(filepath, easy=True)
                if audio:
                    title = audio.get("title", [title])[0]
                    artist = audio.get("artist", [artist])[0]
                    album = audio.get("album", [album])[0]
                    raw_trk = audio.get("tracknumber", [track_num])[0]
                    if raw_trk:
                        track_num = str(raw_trk).split("/")[0].zfill(2)
            except Exception:
                pass
        else:
            if " - " in title:
                parts = title.split(" - ", 1)
                artist, title = parts[0].strip(), parts[1].strip()
            parent_dir = os.path.basename(os.path.dirname(filepath))
            if parent_dir:
                album = parent_dir

        return {
            "track": track_num,
            "title": title,
            "artist": artist,
            "album": album,
            "format": ext.replace(".", "").upper(),
            "size_mb": size_mb,
            "path": filepath
        }

    def _scan_directory(self, root_dir):
        tracks = {}
        for dirpath, _, filenames in os.walk(root_dir):
            if any(part.startswith('.') or part == "System Volume Information" for part in dirpath.split(os.sep)):
                continue
            for f in filenames:
                if f.lower().endswith(SUPPORTED_EXTS):
                    full_path = os.path.join(dirpath, f)
                    tracks[full_path] = self._extract_metadata(full_path)
        return tracks

    # --- SELECTION & FILE/FOLDER ORGANIZATION ---
    def on_pc_track_select(self, event=None):
        sel = self.pc_tree.selection()
        if not sel:
            return
        meta = self.pc_tracks.get(sel[0])
        if meta:
            self.edit_title.set(meta["title"])
            self.edit_artist.set(meta["artist"])
            self.edit_album.set(meta["album"])
            self.edit_track_num.set(meta["track"])

    def _cleanup_empty_parents(self, start_dir, stop_root):
        """Remove empty subdirectories created when tracks move into Artist/Album folders."""
        stop_root = os.path.abspath(stop_root)
        curr = os.path.abspath(start_dir)
        while curr != stop_root and curr.startswith(stop_root + os.sep):
            try:
                if os.path.isdir(curr) and not os.listdir(curr):
                    os.rmdir(curr)
                    curr = os.path.dirname(curr)
                else:
                    break
            except Exception:
                break

    def _apply_metadata_and_move_single(self, old_path, meta, rename_file=True, move_to_subfolders=True):
        """
        1. Writes ID3/FLAC tags via mutagen (if available).
        2. Renames file according to naming pattern.
        3. Moves file into <Main PC Folder>/<Subfolder Root>/<Artist>/<Album>/<Filename>.
        Returns the final file path.
        """
        # 1. Write embedded audio tags
        if HAS_MUTAGEN:
            try:
                audio = mutagen.File(old_path, easy=True)
                if audio is not None:
                    audio["title"] = meta["title"]
                    audio["artist"] = meta["artist"]
                    audio["album"] = meta["album"]
                    if meta["track"]:
                        audio["tracknumber"] = meta["track"]
                    audio.save()
            except Exception as e:
                print(f"Tag write skipped for {old_path}: {e}")

        # 2. Compute target filename
        ext = os.path.splitext(old_path)[1]
        if rename_file:
            pattern = self.naming_pattern.get()
            formatted = pattern.format(
                track=meta["track"] or "00",
                title=meta["title"],
                artist=meta["artist"],
                album=meta["album"]
            )
            formatted = re.sub(r'^00\s*-\s*', '', formatted)
            target_filename = self._sanitize_filename(formatted) + ext
        else:
            target_filename = os.path.basename(old_path)

        # 3. Compute target directory
        main_root = self.pc_library_path.get()
        if move_to_subfolders and os.path.isdir(main_root):
            sub_root = self._sanitize_filename(self.pc_subfolder_root.get()) if self.pc_subfolder_root.get().strip() else ""
            artist_dir = self._sanitize_filename(meta["artist"] or "Unknown Artist")
            album_dir = self._sanitize_filename(meta["album"] or "Unknown Album")
            if sub_root:
                target_dir = os.path.join(main_root, sub_root, artist_dir, album_dir)
            else:
                target_dir = os.path.join(main_root, artist_dir, album_dir)
            os.makedirs(target_dir, exist_ok=True)
        else:
            target_dir = os.path.dirname(old_path)

        new_path = os.path.join(target_dir, target_filename)

        # Move/rename if path changed
        if os.path.abspath(new_path) != os.path.abspath(old_path):
            # Avoid overwriting a different file with the same name
            if os.path.exists(new_path):
                base, extension = os.path.splitext(target_filename)
                counter = 1
                while os.path.exists(new_path):
                    new_path = os.path.join(target_dir, f"{base} ({counter}){extension}")
                    counter += 1
            old_dir = os.path.dirname(old_path)
            shutil.move(old_path, new_path)
            if move_to_subfolders and os.path.isdir(main_root):
                self._cleanup_empty_parents(old_dir, main_root)
            return new_path

        return old_path

    def save_and_organize_selected(self):
        sel = self.pc_tree.selection()
        if not sel:
            messagebox.showinfo("No Selection", "Select one or more tracks in the PC Library first.")
            return

        new_title = self.edit_title.get().strip()
        new_artist = self.edit_artist.get().strip() or "Unknown Artist"
        new_album = self.edit_album.get().strip() or "Unknown Album"
        raw_trk = self.edit_track_num.get().strip()
        new_track = raw_trk.zfill(2) if raw_trk.isdigit() else raw_trk

        updated_count = 0
        for old_path in list(sel):
            meta = self.pc_tracks.get(old_path)
            if not meta:
                continue

            if len(sel) == 1 and new_title:
                meta["title"] = new_title
            if len(sel) == 1:
                meta["track"] = new_track
            meta["artist"] = new_artist
            meta["album"] = new_album

            try:
                final_path = self._apply_metadata_and_move_single(
                    old_path,
                    meta,
                    rename_file=self.rename_on_save.get(),
                    move_to_subfolders=self.organize_pc_folders.get()
                )
                del self.pc_tracks[old_path]
                meta["path"] = final_path
                self.pc_tracks[final_path] = meta
                updated_count += 1
            except Exception as e:
                messagebox.showerror("Save/Organize Error", f"Error processing {os.path.basename(old_path)}:\n{e}")

        self.filter_pc_tree()
        self.status_text.set(f"Saved & organized {updated_count} track(s).")

    # --- MUSICBRAINZ & ACOUSTID LOOKUP HELPERS ---
    def _mb_get_json(self, url):
        for attempt in range(3):
            elapsed = time.time() - self._last_mb_request
            if elapsed < 1.2:
                time.sleep(1.2 - elapsed)
            req = urllib.request.Request(
                url,
                headers={"User-Agent": MB_USER_AGENT, "Accept": "application/json"}
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    self._last_mb_request = time.time()
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                self._last_mb_request = time.time()
                if e.code == 503 and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise

    def _fetch_musicbrainz_recording_details(self, recording_id):
        if not recording_id:
            return []
        url = f"https://musicbrainz.org/ws/2/recording/{urllib.parse.quote(recording_id)}?inc=releases+artists&fmt=json"
        data = self._mb_get_json(url)
        title = data.get("title", "")
        artist_credit = data.get("artist-credit", [])
        artist = "".join(
            (part.get("name", "") if isinstance(part, dict) else str(part))
            for part in artist_credit
        ) or ""

        releases = data.get("releases", [])
        if not releases:
            return [{"source": "AcoustID + MusicBrainz", "track": "", "title": title, "artist": artist, "album": ""}]

        rows = []
        for rel in releases[:5]:
            album_title = rel.get("title", "")
            trk_num = ""
            for media in rel.get("media", []):
                for trk in media.get("tracks", []):
                    if trk.get("recording", {}).get("id") == recording_id or trk.get("title") == title:
                        pos = trk.get("position") or trk.get("number")
                        if pos:
                            trk_num = str(pos).zfill(2) if str(pos).isdigit() else str(pos)
                        break
                if trk_num:
                    break
            rows.append({
                "source": "AcoustID + MusicBrainz",
                "track": trk_num,
                "title": title,
                "artist": artist,
                "album": album_title
            })
        return rows

    def _search_musicbrainz_text(self, query_text):
        encoded = urllib.parse.quote(query_text)
        url = f"https://musicbrainz.org/ws/2/recording/?query={encoded}&fmt=json&limit=5"
        data = self._mb_get_json(url)
        rows = []
        for rec in data.get("recordings", [])[:5]:
            title = rec.get("title", "")
            artist_credit = rec.get("artist-credit", [])
            artist = "".join(
                (part.get("name", "") if isinstance(part, dict) else str(part))
                for part in artist_credit
            )
            releases = rec.get("releases", [])
            album = releases[0].get("title", "") if releases else ""
            trk_num = ""
            if releases and releases[0].get("media"):
                first_media = releases[0]["media"][0]
                for trk in first_media.get("tracks", []):
                    if trk.get("title") == title and trk.get("number"):
                        pos = trk["number"]
                        trk_num = str(pos).zfill(2) if str(pos).isdigit() else str(pos)
                        break
            rows.append({
                "source": "MusicBrainz Text",
                "track": trk_num,
                "title": title,
                "artist": artist,
                "album": album
            })
        return rows

    def _resolve_track_candidates(self, filepath, meta, api_key, use_fp):
        """Returns (candidates_list, status_note) for a single audio file."""
        candidates = []
        status_note = ""

        query_parts = []
        if meta.get("artist") and meta["artist"] != "Unknown Artist":
            query_parts.append(meta["artist"])
        if meta.get("title"):
            query_parts.append(meta["title"])
        text_query = " ".join(query_parts).strip()

        if use_fp and HAS_ACOUSTID and api_key:
            try:
                duration, fingerprint = acoustid.fingerprint_file(filepath, force_fpcalc=True)
                raw_lookup = acoustid.lookup(api_key, fingerprint, duration, meta="recordings+releasegroups+compress")
                matches = list(acoustid.parse_lookup_result(raw_lookup))
                matches.sort(key=lambda m: m[0], reverse=True)

                seen_keys = set()
                for score, rec_id, mb_title, mb_artist in matches[:4]:
                    if score < 0.35:
                        continue
                    enriched = self._fetch_musicbrainz_recording_details(rec_id)
                    if not enriched:
                        enriched = [{
                            "source": f"AcoustID ({int(score*100)}%)",
                            "track": "",
                            "title": mb_title or "",
                            "artist": mb_artist or "",
                            "album": ""
                        }]
                    else:
                        for item in enriched:
                            item["source"] = f"AcoustID {int(score*100)}% + MB"
                    for item in enriched:
                        dedup_key = (item["title"].lower(), item["artist"].lower(), item["album"].lower(), item["track"])
                        if dedup_key not in seen_keys:
                            seen_keys.add(dedup_key)
                            candidates.append(item)
                if candidates:
                    status_note = f"Found {len(candidates)} acoustic match(es)."
            except Exception as e:
                status_note = f"Fingerprint fallback ({e})"

        if not candidates and text_query:
            try:
                candidates = self._search_musicbrainz_text(text_query)
                if candidates and not status_note:
                    status_note = f"Found {len(candidates)} text match(es)."
            except Exception as e:
                status_note = f"MusicBrainz error: {e}"

        return candidates, status_note

    # --- SINGLE INTERACTIVE LOOKUP ---
    def lookup_single_metadata(self):
        sel = self.pc_tree.selection()
        if not sel:
            messagebox.showinfo("Online Lookup", "Select a track in your PC Library first.")
            return

        filepath = sel[0]
        temp_meta = {
            "title": self.edit_title.get().strip(),
            "artist": self.edit_artist.get().strip(),
            "album": self.edit_album.get().strip(),
            "track": self.edit_track_num.get().strip()
        }
        api_key = self.acoustid_api_key.get().strip()
        use_fp = self.use_fingerprint.get()

        self.status_text.set("Fingerprinting / querying MusicBrainz...")
        threading.Thread(
            target=self._single_lookup_worker,
            args=(filepath, temp_meta, api_key, use_fp),
            daemon=True
        ).start()

    def _single_lookup_worker(self, filepath, temp_meta, api_key, use_fp):
        candidates, note = self._resolve_track_candidates(filepath, temp_meta, api_key, use_fp)
        label = temp_meta["title"] or os.path.basename(filepath)
        self.root.after(0, lambda: self._show_online_results(candidates, label, note))

    def _show_online_results(self, results, label_text, status_note):
        if status_note:
            self.status_text.set(status_note)

        if not results:
            messagebox.showinfo("No Matches Found", f"No metadata matches found for '{label_text}'.")
            return

        popup = tk.Toplevel(self.root)
        popup.title("Select MusicBrainz / AcoustID Match")
        popup.geometry("780x320")
        popup.transient(self.root)
        popup.grab_set()

        ttk.Label(popup, text=f"Matches for: {label_text}", padding=8).pack(anchor=tk.W)

        cols = ("source", "track", "title", "artist", "album")
        tree = ttk.Treeview(popup, columns=cols, show="headings", height=8)
        tree.heading("source", text="Source")
        tree.heading("track", text="#")
        tree.heading("title", text="Title")
        tree.heading("artist", text="Artist")
        tree.heading("album", text="Release / Album")

        tree.column("source", width=145)
        tree.column("track", width=40, anchor=tk.CENTER)
        tree.column("title", width=200)
        tree.column("artist", width=175)
        tree.column("album", width=200)
        tree.pack(fill=tk.BOTH, expand=True, padx=8)

        for idx, item in enumerate(results):
            tree.insert("", tk.END, iid=str(idx), values=(
                item.get("source", ""),
                item.get("track", ""),
                item.get("title", ""),
                item.get("artist", ""),
                item.get("album", "")
            ))

        def apply_choice():
            chosen = tree.selection()
            if not chosen:
                return
            item = results[int(chosen[0])]
            if item.get("title"):
                self.edit_title.set(item["title"])
            if item.get("artist"):
                self.edit_artist.set(item["artist"])
            if item.get("album"):
                self.edit_album.set(item["album"])
            if item.get("track"):
                self.edit_track_num.set(item["track"])
            self.status_text.set("Applied metadata to editor. Click 'Save & Organize Selected' to write & move.")
            popup.destroy()

        ttk.Button(popup, text="Apply Selected Match", style="Accent.TButton", command=apply_choice).pack(pady=8)

    # --- BATCH LOOKUP & AUTO-ORGANIZATION ---
    def start_batch_processing(self):
        if self._batch_running:
            return
        selected = list(self.pc_tree.selection())
        if not selected:
            messagebox.showinfo(
                "Batch Processing",
                "Select two or more tracks (or click 'Select All') in the PC Library first."
            )
            return

        if not messagebox.askyesno(
            "Confirm Batch Processing",
            f"Automatically look up metadata, write tags, and organize {len(selected)} selected track(s)\n"
            f"into '{self.pc_subfolder_root.get() or 'Root'}/<Artist>/<Album>/<Track>'?"
        ):
            return

        self._batch_running = True
        self._batch_cancel_requested = False
        self.batch_btn.config(state=tk.DISABLED)
        self.cancel_batch_btn.config(state=tk.NORMAL)

        threading.Thread(
            target=self._batch_worker,
            args=(
                selected,
                self.acoustid_api_key.get().strip(),
                self.use_fingerprint.get(),
                self.rename_on_save.get(),
                self.organize_pc_folders.get()
            ),
            daemon=True
        ).start()

    def cancel_batch_processing(self):
        if self._batch_running:
            self._batch_cancel_requested = True
            self.status_text.set("Stopping batch after current track...")

    def _batch_worker(self, file_paths, api_key, use_fp, rename_file, move_subfolders):
        total = len(file_paths)
        matched_count = 0
        organized_count = 0

        for idx, old_path in enumerate(file_paths, start=1):
            if self._batch_cancel_requested:
                break

            meta = self.pc_tracks.get(old_path)
            if not meta:
                continue

            fname = os.path.basename(old_path)
            self.root.after(0, lambda i=idx, t=total, fn=fname: self.status_text.set(
                f"Batch ({i}/{t}): Fingerprinting & matching '{fn}'..."
            ))

            candidates, _ = self._resolve_track_candidates(old_path, meta, api_key, use_fp)
            if candidates:
                # Prefer a candidate that includes an album title
                best = next((c for c in candidates if c.get("album")), candidates[0])
                if best.get("title"):
                    meta["title"] = best["title"]
                if best.get("artist"):
                    meta["artist"] = best["artist"]
                if best.get("album"):
                    meta["album"] = best["album"]
                if best.get("track"):
                    meta["track"] = best["track"]
                matched_count += 1

            try:
                final_path = self._apply_metadata_and_move_single(
                    old_path,
                    meta,
                    rename_file=rename_file,
                    move_to_subfolders=move_subfolders
                )
                del self.pc_tracks[old_path]
                meta["path"] = final_path
                self.pc_tracks[final_path] = meta
                organized_count += 1
            except Exception as e:
                print(f"Batch move error for {old_path}: {e}")

            # Refresh table progressively every 3 tracks
            if idx % 3 == 0:
                self.root.after(0, self.filter_pc_tree)

        self.root.after(0, lambda: self._on_batch_complete(matched_count, organized_count, total))

    def _on_batch_complete(self, matched, organized, total):
        self._batch_running = False
        self.batch_btn.config(state=tk.NORMAL)
        self.cancel_batch_btn.config(state=tk.DISABLED)
        self.filter_pc_tree()
        cancelled_msg = " (stopped early)" if self._batch_cancel_requested else ""
        self.status_text.set(
            f"Batch complete{cancelled_msg}: Matched {matched}/{total} online, organized {organized} file(s)."
        )

    # --- CSV IMPORT & EXPORT ---
    def export_csv_template(self):
        if not self.pc_tracks:
            messagebox.showinfo("Empty Library", "Load a PC Music folder first to generate a CSV template.")
            return

        save_path = filedialog.asksaveasfilename(
            title="Save CSV Metadata Template",
            defaultextension=".csv",
            initialfile="dap_track_metadata.csv",
            filetypes=[("CSV File", "*.csv")]
        )
        if not save_path:
            return

        try:
            with open(save_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["filename", "track", "title", "artist", "album"])
                for path, meta in self.pc_tracks.items():
                    writer.writerow([os.path.basename(path), meta["track"], meta["title"], meta["artist"], meta["album"]])
            self.status_text.set(f"Exported CSV template: {os.path.basename(save_path)}")
        except Exception as e:
            messagebox.showerror("CSV Export Error", str(e))

    def import_csv_metadata(self):
        csv_path = filedialog.askopenfilename(
            title="Select CSV Metadata File",
            filetypes=[("CSV File", "*.csv")]
        )
        if not csv_path:
            return

        filename_map = {os.path.basename(p).lower(): p for p in self.pc_tracks}
        matched = 0

        try:
            with open(csv_path, "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    fname = (row.get("filename") or "").strip().lower()
                    if fname in filename_map:
                        path = filename_map[fname]
                        meta = self.pc_tracks[path]
                        if row.get("title"):
                            meta["title"] = row["title"].strip()
                        if row.get("artist"):
                            meta["artist"] = row["artist"].strip()
                        if row.get("album"):
                            meta["album"] = row["album"].strip()
                        if row.get("track"):
                            meta["track"] = row["track"].strip().zfill(2)
                        matched += 1

            self.filter_pc_tree()
            self.status_text.set(f"CSV Imported: Matched {matched} track(s). Select tracks and click 'Save & Organize Selected'.")
        except Exception as e:
            messagebox.showerror("CSV Import Error", f"Failed to parse CSV:\n{e}")

    # --- LIBRARY & DAP OPERATIONS ---
    def select_pc_folder(self):
        folder = filedialog.askdirectory(title="Select Main PC Music Folder")
        if folder:
            self.pc_library_path.set(folder)
            self.scan_pc_library()

    def select_dap_folder(self):
        folder = filedialog.askdirectory(title="Select Fosi Audio DAP Neo Drive / SD Card")
        if folder:
            self.dap_mount_path.set(folder)
            self.scan_dap_storage()

    def scan_pc_library(self):
        path = self.pc_library_path.get()
        if not os.path.isdir(path):
            return
        self.status_text.set("Scanning PC library...")
        self.root.update_idletasks()
        self.pc_tracks = self._scan_directory(path)
        self.filter_pc_tree()
        self.status_text.set(f"Loaded {len(self.pc_tracks)} tracks from PC library.")

    def scan_dap_storage(self):
        path = self.dap_mount_path.get()
        if not os.path.isdir(path):
            return
        self.status_text.set("Scanning Fosi DAP storage...")
        self.root.update_idletasks()
        self.dap_tracks = self._scan_directory(path)
        self._populate_tree(self.dap_tree, list(self.dap_tracks.values()), compact=True)
        self._update_storage_meter(path)
        self.status_text.set(f"Fosi DAP synced: {len(self.dap_tracks)} tracks on device.")

    def filter_pc_tree(self):
        query = self.search_query.get().lower().strip()
        tracks = list(self.pc_tracks.values())
        if query:
            tracks = [
                t for t in tracks
                if query in t["title"].lower() or query in t["artist"].lower() or query in t["album"].lower()
            ]
        self._populate_tree(self.pc_tree, tracks, compact=False)

    def _populate_tree(self, tree, tracks, compact=False):
        prev_anchor = getattr(tree, "_anchor_id", None)
        tree.delete(*tree.get_children())
        for t in tracks:
            values = (t["title"], t["artist"], t["format"], f"{t['size_mb']:.2f}") if compact else \
                     (t["track"], t["title"], t["artist"], t["album"], t["format"], f"{t['size_mb']:.2f}")
            tree.insert("", tk.END, iid=t["path"], values=values)

        children = list(tree.get_children())
        if children:
            tree._anchor_id = prev_anchor if prev_anchor in children else children[0]
        else:
            tree._anchor_id = None

    def _update_storage_meter(self, path):
        try:
            total, used, free = shutil.disk_usage(path)
            pct = (used / total) * 100
            self.storage_bar["value"] = pct
            self.storage_label.config(
                text=f"Device Storage: {used / (1024**3):.2f} GB used / {total / (1024**3):.2f} GB total ({free / (1024**3):.2f} GB free)"
            )
        except Exception:
            self.storage_label.config(text="Device Storage: Unable to read disk metrics")

    def _sanitize_filename(self, name):
        for ch in '<>:"/\\|?*':
            name = name.replace(ch, "_")
        return name.strip() or "Unknown"

    def sync_selected_to_dap(self):
        dap_root = self.dap_mount_path.get()
        if not os.path.isdir(dap_root):
            messagebox.showwarning("No Device Selected", "Please select your Fosi Audio DAP drive first.")
            return

        selected_paths = self.pc_tree.selection()
        if not selected_paths:
            messagebox.showinfo("No Tracks Selected", "Select one or more tracks in your PC Library to sync.")
            return

        threading.Thread(
            target=self._copy_worker,
            args=(selected_paths, dap_root, self.organize_dap_folders.get()),
            daemon=True
        ).start()

    def _copy_worker(self, file_paths, dap_root, organize):
        total = len(file_paths)
        copied = 0
        sub_root = self._sanitize_filename(self.pc_subfolder_root.get()) if self.pc_subfolder_root.get().strip() else "Music"

        for idx, src_path in enumerate(file_paths, start=1):
            filename = os.path.basename(src_path)
            self.status_text.set(f"Syncing ({idx}/{total}): {filename}...")
            meta = self.pc_tracks.get(src_path) or self._extract_metadata(src_path)

            if organize:
                artist_dir = self._sanitize_filename(meta["artist"])
                album_dir = self._sanitize_filename(meta["album"])
                dest_dir = os.path.join(dap_root, sub_root, artist_dir, album_dir)
            else:
                dest_dir = os.path.join(dap_root, sub_root)

            os.makedirs(dest_dir, exist_ok=True)
            dest_path = os.path.join(dest_dir, filename)

            if not os.path.exists(dest_path):
                try:
                    shutil.copy2(src_path, dest_path)
                    copied += 1
                except Exception as e:
                    print(f"Error copying {src_path}: {e}")

        self.root.after(0, lambda: self._on_sync_complete(copied, total))

    def _on_sync_complete(self, copied, total):
        self.scan_dap_storage()
        self.status_text.set(f"Sync complete: {copied} new file(s) copied ({total - copied} skipped/existing).")

    def delete_from_dap(self):
        selected_paths = self.dap_tree.selection()
        if not selected_paths:
            return

        if not messagebox.askyesno("Confirm Delete", f"Permanently delete {len(selected_paths)} track(s) from your Fosi Audio DAP?"):
            return

        for path in selected_paths:
            try:
                if os.path.exists(path):
                    os.remove(path)
                    parent = os.path.dirname(path)
                    if os.path.isdir(parent) and not os.listdir(parent):
                        os.rmdir(parent)
            except Exception as e:
                messagebox.showerror("Delete Error", f"Could not delete {os.path.basename(path)}:\n{e}")

        self.scan_dap_storage()
        self.status_text.set(f"Removed {len(selected_paths)} track(s) from DAP.")

    def create_m3u_playlist(self):
        dap_root = self.dap_mount_path.get()
        selected_paths = self.dap_tree.selection()
        if not os.path.isdir(dap_root) or not selected_paths:
            messagebox.showinfo("Playlist Creation", "Select tracks on the Fosi DAP pane to include in the playlist.")
            return

        playlist_dir = os.path.join(dap_root, "Playlists")
        os.makedirs(playlist_dir, exist_ok=True)

        m3u_path = filedialog.asksaveasfilename(
            initialdir=playlist_dir,
            title="Save .M3U Playlist on DAP",
            defaultextension=".m3u",
            filetypes=[("M3U Playlist", "*.m3u")]
        )
        if not m3u_path:
            return

        try:
            with open(m3u_path, "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n")
                for track_path in selected_paths:
                    rel_path = os.path.relpath(track_path, start=os.path.dirname(m3u_path)).replace("\\", "/")
                    f.write(f"{rel_path}\n")
            self.status_text.set(f"Saved playlist: {os.path.basename(m3u_path)}")
        except Exception as e:
            messagebox.showerror("Playlist Error", f"Failed to write playlist:\n{e}")


if __name__ == "__main__":
    root = tk.Tk()
    app = FosiDAPManager(root)
    root.mainloop()