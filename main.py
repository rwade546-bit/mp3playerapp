"""Fosi Audio DAP Neo — Main Tkinter GUI Application."""

import os
import shutil
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# Ensure local module imports work when launched from any working directory (e.g. macOS Python Launcher)
APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from config import (
    HAS_ACOUSTID,
    HAS_MUTAGEN,
    HAS_SEND2TRASH,
    HAS_YTDLP,
    load_config,
    sanitize_filename,
    save_config,
)
from downloader import YouTubeBatchDownloader
from player import AudioPlayer
from scanner import MetadataCache, detect_external_volumes, extract_metadata, scan_directory
from tagger import (
    MusicBrainzClient,
    apply_metadata_and_move,
    cleanup_empty_parents,
    compute_target_path,
    export_csv,
    import_csv,
    resolve_track_candidates,
)

if HAS_SEND2TRASH:
    from send2trash import send2trash


class FosiDAPManager:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Fosi Audio DAP Neo — Batch Acoustic Tagger & Library Organizer")
        self.root.geometry("1380x810")
        self.root.minsize(1160, 680)

        cfg = load_config()

        # Core library & API state
        self.pc_library_path = tk.StringVar(value=cfg["pc_library_path"])
        self.dap_mount_path = tk.StringVar(value=cfg["dap_mount_path"])
        self.acoustid_api_key = tk.StringVar(value=cfg["acoustid_api_key"])
        self.use_fingerprint = tk.BooleanVar(value=cfg["use_fingerprint"])
        self.embed_cover_art = tk.BooleanVar(value=cfg["embed_cover_art"])

        # Organization settings
        self.pc_subfolder_root = tk.StringVar(value=cfg["pc_subfolder_root"])
        self.organize_pc_folders = tk.BooleanVar(value=cfg["organize_pc_folders"])
        self.rename_on_save = tk.BooleanVar(value=cfg["rename_on_save"])
        self.organize_dap_folders = tk.BooleanVar(value=cfg["organize_dap_folders"])
        self.naming_pattern = tk.StringVar(value=cfg["naming_pattern"])

        # YouTube downloader settings
        self.yt_output_dir = tk.StringVar(value=cfg["yt_output_dir"])
        self.yt_bitrate = tk.StringVar(value=cfg["yt_bitrate"])
        self.yt_allow_playlist = tk.BooleanVar(value=cfg["yt_allow_playlist"])
        self.yt_normalize_loudness = tk.BooleanVar(value=cfg["yt_normalize_loudness"])
        self.yt_auto_refresh = tk.BooleanVar(value=cfg["yt_auto_refresh"])
        self.yt_cookie_browser = tk.StringVar(value=cfg["yt_cookie_browser"])

        # Search, status & editor variables
        self.search_query = tk.StringVar()
        self._filter_after_id = None
        self.status_text = tk.StringVar(value="Ready. Select your PC Music folder and Fosi DAP drive.")
        self.edit_title = tk.StringVar()
        self.edit_artist = tk.StringVar()
        self.edit_album = tk.StringVar()
        self.edit_track_num = tk.StringVar()
        self._editor_release_id = ""

        # External drive auto-detection state
        self.detected_drives_var = tk.StringVar()
        self._drive_map: dict[str, str] = {}

        # Services & stores
        self.cache = MetadataCache()
        self.mb_client = MusicBrainzClient()
        self.pc_tracks: dict[str, dict] = {}
        self.dap_tracks: dict[str, dict] = {}
        self._dap_filenames: set[str] = set()
        self._dap_signatures: set[tuple[str, str]] = set()

        self._batch_running = False
        self._batch_cancel_requested = False
        self._pc_scan_running = False
        self._dap_scan_running = False

        # Audio player
        self.player = AudioPlayer(initial_volume=cfg["player_volume"])
        self.player_status_text = tk.StringVar(value="Player: Stopped")
        self.player_continue_playing = tk.BooleanVar(value=cfg["player_continue_playing"])
        self.player_volume_var = tk.DoubleVar(value=cfg["player_volume"] * 100.0)
        self.player_time_text = tk.StringVar(value="00:00 / 00:00")
        self.player_progress_var = tk.DoubleVar(value=0.0)
        self._player_seeking = False
        self._player_tick_job = None

        # YouTube downloader service
        self.yt_downloader = YouTubeBatchDownloader(
            on_log=lambda m: self.root.after(0, lambda msg=m: self._append_yt_log(msg)),
            on_status=lambda s: self.root.after(0, lambda st=s: self.status_text.set(st)),
            on_complete=lambda: self.root.after(0, self._on_yt_batch_complete),
        )

        self._setup_styles()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build_ui()
        self.refresh_detected_drives()

        if os.path.isdir(self.pc_library_path.get()):
            self.scan_pc_library()
        if os.path.isdir(self.dap_mount_path.get()):
            self.scan_dap_storage()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _save_app_config(self) -> None:
        save_config({
            "pc_library_path": self.pc_library_path.get(),
            "dap_mount_path": self.dap_mount_path.get(),
            "acoustid_api_key": self.acoustid_api_key.get().strip(),
            "use_fingerprint": self.use_fingerprint.get(),
            "embed_cover_art": self.embed_cover_art.get(),
            "pc_subfolder_root": self.pc_subfolder_root.get(),
            "organize_pc_folders": self.organize_pc_folders.get(),
            "rename_on_save": self.rename_on_save.get(),
            "organize_dap_folders": self.organize_dap_folders.get(),
            "naming_pattern": self.naming_pattern.get(),
            "player_continue_playing": self.player_continue_playing.get(),
            "player_volume": round(self.player_volume_var.get() / 100.0, 2),
            "yt_output_dir": self.yt_output_dir.get(),
            "yt_bitrate": self.yt_bitrate.get(),
            "yt_allow_playlist": self.yt_allow_playlist.get(),
            "yt_normalize_loudness": self.yt_normalize_loudness.get(),
            "yt_auto_refresh": self.yt_auto_refresh.get(),
            "yt_cookie_browser": self.yt_cookie_browser.get(),
        })

    def _on_close(self) -> None:
        self.stop_audio()
        self._save_app_config()
        self.cache.save()
        self.root.destroy()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _setup_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview", rowheight=25, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"))

    def _build_ui(self) -> None:
        # --- TOP TOOLBAR ---
        top_bar = ttk.Frame(self.root, padding=(10, 10, 10, 5))
        top_bar.pack(fill=tk.X)

        ttk.Button(top_bar, text="📁 Set PC Folder", command=self.select_pc_folder).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top_bar, text="🔄 Refresh", command=self.refresh_pc_library).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Entry(top_bar, textvariable=self.pc_library_path, width=22, state="readonly").pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top_bar, text="DAP Drive:").pack(side=tk.LEFT, padx=(0, 4))
        self.drive_combo = ttk.Combobox(
            top_bar, textvariable=self.detected_drives_var, width=18, state="readonly"
        )
        self.drive_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.drive_combo.bind("<<ComboboxSelected>>", self._on_detected_drive_selected)
        ttk.Button(top_bar, text="🔍", width=3, command=self.refresh_detected_drives).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top_bar, text="🎵 Browse DAP", command=self.select_dap_folder).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(top_bar, text="📄 Import CSV", command=self.import_csv_metadata).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top_bar, text="⬇️ Export CSV", command=self.export_csv_template).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top_bar, text="Filter:").pack(side=tk.LEFT, padx=(4, 4))
        search_entry = ttk.Entry(top_bar, textvariable=self.search_query, width=16)
        search_entry.pack(side=tk.LEFT)
        search_entry.bind("<KeyRelease>", self._schedule_filter_pc_tree)

        # --- ACOUSTID, COVER ART & FOLDER STRUCTURE CONFIG BAR ---
        cfg_bar = ttk.Frame(self.root, padding=(10, 0, 10, 4))
        cfg_bar.pack(fill=tk.X)

        ttk.Checkbutton(
            cfg_bar, text="Chromaprint / fpcalc + MusicBrainz", variable=self.use_fingerprint
        ).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(cfg_bar, text="AcoustID Key:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(cfg_bar, textvariable=self.acoustid_api_key, width=16, show="*").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(cfg_bar, text="Check fpcalc", command=self.check_fpcalc_status).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Checkbutton(
            cfg_bar, text="Embed Album Art", variable=self.embed_cover_art
        ).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(cfg_bar, text="PC Subfolder Root:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(cfg_bar, textvariable=self.pc_subfolder_root, width=13).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(cfg_bar, text="(Albums → Artist → Album → Track)", foreground="#555555").pack(side=tk.LEFT)

        # --- WORKSPACE NOTEBOOK (TABS) ---
        notebook = ttk.Notebook(self.root)
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        library_tab = ttk.Frame(notebook)
        yt_tab = ttk.Frame(notebook, padding=12)
        notebook.add(library_tab, text=" 🎵 Library & DAP Manager ")
        notebook.add(yt_tab, text=" 📥 YouTube MP3 Batch ")

        self._build_library_tab(library_tab)
        self._build_youtube_tab(yt_tab)

        # --- BOTTOM STATUS BAR ---
        status_bar = ttk.Frame(self.root, padding=(10, 4))
        status_bar.pack(fill=tk.X)

        ttk.Label(status_bar, textvariable=self.status_text).pack(side=tk.LEFT)
        fp_badge = "pyacoustid: Ready" if HAS_ACOUSTID else "pyacoustid: Missing"
        tag_badge = "mutagen: Ready" if HAS_MUTAGEN else "mutagen: Missing"
        audio_badge = f"Audio: {self.player.backend_name}"
        ttk.Label(
            status_bar, text=f"{audio_badge} | {fp_badge} | {tag_badge}", foreground="#555555"
        ).pack(side=tk.RIGHT)

    def _build_library_tab(self, parent) -> None:
        paned = ttk.PanedWindow(parent, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        # LEFT PANE: PC LIBRARY + PLAYER + EDITOR
        left_container = ttk.Frame(paned)
        paned.add(left_container, weight=3)

        lib_frame = ttk.LabelFrame(left_container, text=" Local PC Music Library (Double-click track to play) ", padding=8)
        lib_frame.pack(fill=tk.BOTH, expand=True)

        self.pc_tree = self._create_track_treeview(lib_frame, compact=False)
        self.pc_tree.pack(fill=tk.BOTH, expand=True)
        self.pc_tree.bind("<<TreeviewSelect>>", self.on_pc_track_select)
        self.pc_tree.bind("<Double-1>", self._on_pc_tree_double_click)

        # Playback & action controls
        sync_controls = ttk.Frame(lib_frame, padding=(0, 8, 0, 0))
        sync_controls.pack(fill=tk.X)
        ttk.Button(sync_controls, text="Select All", command=self.select_all_pc_tracks).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(sync_controls, text="⏮", width=3, command=self.play_previous_track).pack(side=tk.LEFT, padx=(0, 2))
        ttk.Button(sync_controls, text="▶ Play", command=self.play_or_resume_audio).pack(side=tk.LEFT, padx=(0, 2))
        ttk.Button(sync_controls, text="⏸", width=3, command=self.pause_audio).pack(side=tk.LEFT, padx=(0, 2))
        ttk.Button(sync_controls, text="⏹", width=3, command=self.stop_audio).pack(side=tk.LEFT, padx=(0, 2))
        ttk.Button(sync_controls, text="⏭", width=3, command=self.play_next_track).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Checkbutton(
            sync_controls, text="Auto-next", variable=self.player_continue_playing
        ).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(sync_controls, text="🔊").pack(side=tk.LEFT)
        vol_scale = ttk.Scale(
            sync_controls,
            from_=0.0,
            to=100.0,
            orient=tk.HORIZONTAL,
            length=75,
            variable=self.player_volume_var,
            command=self._on_volume_change,
        )
        vol_scale.pack(side=tk.LEFT, padx=(2, 8))

        ttk.Button(sync_controls, text="🗑️ Delete", command=self.delete_from_pc_library).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            sync_controls, text="Sync Selected to DAP ➔", style="Accent.TButton", command=self.sync_selected_to_dap
        ).pack(side=tk.RIGHT)

        # Seek bar + status
        seek_bar = ttk.Frame(lib_frame, padding=(0, 6, 0, 0))
        seek_bar.pack(fill=tk.X)

        ttk.Label(
            seek_bar, textvariable=self.player_status_text, foreground="#555555", width=30, anchor=tk.W
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.player_scale = ttk.Scale(
            seek_bar,
            from_=0.0,
            to=100.0,
            orient=tk.HORIZONTAL,
            variable=self.player_progress_var,
            command=self._on_scale_drag,
        )
        self.player_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.player_scale.bind("<ButtonPress-1>", self._on_seek_press, add="+")
        self.player_scale.bind("<ButtonRelease-1>", self._on_seek_release, add="+")

        ttk.Label(
            seek_bar, textvariable=self.player_time_text, font=("Consolas", 9), width=13, anchor=tk.E
        ).pack(side=tk.RIGHT)

        # METADATA, BATCH & FOLDER ORGANIZER PANEL
        editor_frame = ttk.LabelFrame(left_container, text=" Song Naming, Batch Lookup & Folder Organizer ", padding=8)
        editor_frame.pack(fill=tk.X, pady=(8, 0))

        r1 = ttk.Frame(editor_frame)
        r1.pack(fill=tk.X, pady=2)
        ttk.Label(r1, text="Title:", width=8).pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self.edit_title, width=34).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(r1, text="Track #:", width=7).pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self.edit_track_num, width=7).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(r1, text="🎧 Lookup Single (Interactive)", command=self.lookup_single_metadata).pack(side=tk.LEFT)

        r2 = ttk.Frame(editor_frame)
        r2.pack(fill=tk.X, pady=2)
        ttk.Label(r2, text="Artist:", width=8).pack(side=tk.LEFT)
        ttk.Entry(r2, textvariable=self.edit_artist, width=34).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(r2, text="Album:", width=7).pack(side=tk.LEFT)
        ttk.Entry(r2, textvariable=self.edit_album, width=26).pack(side=tk.LEFT, padx=(0, 10))

        self.batch_btn = ttk.Button(
            r2, text="⚡ Batch Lookup & Organize Selected", style="Accent.TButton", command=self.start_batch_processing
        )
        self.batch_btn.pack(side=tk.LEFT, padx=(0, 4))

        self.cancel_batch_btn = ttk.Button(
            r2, text="Stop", command=self.cancel_batch_processing, state=tk.DISABLED
        )
        self.cancel_batch_btn.pack(side=tk.LEFT)

        r3 = ttk.Frame(editor_frame)
        r3.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(r3, text="Filename:", width=8).pack(side=tk.LEFT)
        ttk.Combobox(
            r3,
            textvariable=self.naming_pattern,
            values=["{track} - {title}", "{artist} - {title}", "{track} - {artist} - {title}", "{title}"],
            width=24,
        ).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Checkbutton(r3, text="Rename file", variable=self.rename_on_save).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Checkbutton(
            r3, text="Move into Subfolder/Artist/Album", variable=self.organize_pc_folders
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            r3, text="💾 Save & Organize Selected", style="Accent.TButton", command=self.save_and_organize_selected
        ).pack(side=tk.RIGHT)

        # RIGHT PANE: FOSI DAP STORAGE
        right_frame = ttk.LabelFrame(paned, text=" Fosi Audio DAP Neo Storage ", padding=8)
        paned.add(right_frame, weight=2)

        dap_path_bar = ttk.Frame(right_frame, padding=(0, 0, 0, 6))
        dap_path_bar.pack(fill=tk.X)
        ttk.Label(dap_path_bar, text="Mount:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(dap_path_bar, textvariable=self.dap_mount_path, state="readonly").pack(side=tk.LEFT, fill=tk.X, expand=True)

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

    def _build_youtube_tab(self, parent) -> None:
        yt_top = ttk.LabelFrame(parent, text=" Destination & Audio Quality ", padding=10)
        yt_top.pack(fill=tk.X)

        row_a = ttk.Frame(yt_top)
        row_a.pack(fill=tk.X)
        ttk.Label(row_a, text="Output Folder:").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Entry(row_a, textvariable=self.yt_output_dir, width=42).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(row_a, text="Browse...", command=self.select_yt_output_folder).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            row_a, text="Use PC Library", command=lambda: self.yt_output_dir.set(self.pc_library_path.get())
        ).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(row_a, text="MP3 Bitrate:").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Combobox(
            row_a, textvariable=self.yt_bitrate, values=["128", "192", "256", "320"], width=6, state="readonly"
        ).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(row_a, text="Cookies:").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Combobox(
            row_a,
            textvariable=self.yt_cookie_browser,
            values=["chrome", "safari", "firefox", "edge", "brave", "none"],
            width=8,
            state="readonly",
        ).pack(side=tk.LEFT)

        row_b = ttk.Frame(yt_top, padding=(0, 8, 0, 0))
        row_b.pack(fill=tk.X)
        ttk.Checkbutton(row_b, text="Allow full playlists", variable=self.yt_allow_playlist).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Checkbutton(row_b, text="Normalize loudness (-16 LUFS)", variable=self.yt_normalize_loudness).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Checkbutton(row_b, text="Refresh PC Library on finish", variable=self.yt_auto_refresh).pack(side=tk.LEFT)

        yt_urls_frame = ttk.LabelFrame(parent, text=" Playlist or Video URLs (one URL per line) ", padding=10)
        yt_urls_frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))

        self.yt_url_text = tk.Text(
            yt_urls_frame, height=7, font=("Consolas", 10), bg="white", fg="black", insertbackground="black"
        )
        self.yt_url_text.pack(fill=tk.BOTH, expand=True)
        self.yt_url_text.bind("<Button-1>", lambda e: self.yt_url_text.focus_set())

        yt_actions = ttk.Frame(yt_urls_frame, padding=(0, 8, 0, 0))
        yt_actions.pack(fill=tk.X)

        self.yt_start_btn = ttk.Button(
            yt_actions, text="⬇️ Download Batch as MP3", style="Accent.TButton", command=self.start_yt_batch_download
        )
        self.yt_start_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.yt_stop_btn = ttk.Button(
            yt_actions, text="Stop", command=self.cancel_yt_batch_download, state=tk.DISABLED
        )
        self.yt_stop_btn.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(yt_actions, text="Clear URLs", command=lambda: self.yt_url_text.delete("1.0", tk.END)).pack(side=tk.LEFT)

        yt_log_frame = ttk.LabelFrame(parent, text=" Download & Conversion Log ", padding=10)
        yt_log_frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))

        self.yt_log_text = tk.Text(yt_log_frame, height=8, font=("Consolas", 9), state=tk.DISABLED)
        self.yt_log_text.pack(fill=tk.BOTH, expand=True)

    def _create_track_treeview(self, parent, compact: bool = False) -> ttk.Treeview:
        cols = (
            ("title", "artist", "format", "size")
            if compact
            else ("synced", "track", "title", "artist", "album", "format", "size")
        )
        tree = ttk.Treeview(parent, columns=cols, show="headings", selectmode="extended")

        base_headings = {
            "synced": "DAP",
            "track": "#",
            "title": "Track Title",
            "artist": "Artist",
            "album": "Album",
            "format": "Format",
            "size": "Size (MB)",
        }

        if not compact:
            tree.heading("synced", text="DAP")
            tree.column("synced", width=40, anchor=tk.CENTER)
            tree.heading("track", text="#")
            tree.column("track", width=36, anchor=tk.CENTER)
            tree.heading("album", text="Album")
            tree.column("album", width=130)

        tree.heading("title", text="Track Title")
        tree.heading("artist", text="Artist")
        tree.heading("format", text="Format")
        tree.heading("size", text="Size (MB)")

        tree.column("title", width=180)
        tree.column("artist", width=125)
        tree.column("format", width=52, anchor=tk.CENTER)
        tree.column("size", width=65, anchor=tk.E)

        tree._anchor_id = None
        tree._sort_state = {}

        def _sort_key(col, item_id):
            val = tree.set(item_id, col)
            if col == "size":
                try:
                    return float(val)
                except (ValueError, TypeError):
                    return 0.0
            if col == "track":
                digits = "".join(ch for ch in str(val) if ch.isdigit())
                return (0, int(digits)) if digits else (1, str(val).lower())
            return str(val or "").strip().lower()

        def _on_heading_click(col):
            reverse = not tree._sort_state.get(col, True)
            tree._sort_state[col] = reverse
            arrow = " ▼" if reverse else " ▲"
            for c, label in base_headings.items():
                if c in cols:
                    tree.heading(c, text=f"{label}{arrow}" if c == col else label)

            rows = [(_sort_key(col, iid), iid) for iid in tree.get_children("")]
            rows.sort(key=lambda pair: pair[0], reverse=reverse)
            for index, (_, iid) in enumerate(rows):
                tree.move(iid, "", index)

        for col_name in ("synced", "track", "title", "artist", "album", "size"):
            if col_name in cols:
                tree.heading(col_name, text=base_headings[col_name], command=lambda c=col_name: _on_heading_click(c))

        def on_normal_click(event):
            clicked_id = tree.identify_row(event.y)
            if clicked_id:
                tree._anchor_id = clicked_id

        def on_shift_click(event):
            clicked_id = tree.identify_row(event.y)
            children = list(tree.get_children())
            if not clicked_id or not children:
                return "break"
            anchor_id = tree._anchor_id
            if not anchor_id or anchor_id not in children:
                sel = tree.selection()
                anchor_id = sel[0] if sel else children[0]
                tree._anchor_id = anchor_id
            low, high = sorted((children.index(anchor_id), children.index(clicked_id)))
            tree.selection_set(children[low : high + 1])
            tree.focus(clicked_id)
            return "break"

        def on_shift_arrow(direction):
            children = list(tree.get_children())
            if not children:
                return "break"
            focus_id = tree.focus() or (tree.selection()[-1] if tree.selection() else children[0])
            if focus_id not in children:
                focus_id = children[0]
            anchor_id = tree._anchor_id
            if not anchor_id or anchor_id not in children:
                anchor_id = focus_id
                tree._anchor_id = anchor_id
            next_idx = max(0, min(len(children) - 1, children.index(focus_id) + direction))
            next_id = children[next_idx]
            low, high = sorted((children.index(anchor_id), next_idx))
            tree.selection_set(children[low : high + 1])
            tree.focus(next_id)
            tree.see(next_id)
            return "break"

        tree.bind("<Button-1>", on_normal_click)
        tree.bind("<Shift-Button-1>", on_shift_click)
        tree.bind("<Shift-Down>", lambda e: on_shift_arrow(1))
        tree.bind("<Shift-Up>", lambda e: on_shift_arrow(-1))

        scrollbar = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        return tree

    # ------------------------------------------------------------------
    # External Drive Auto-Detection (macOS / Linux / Windows)
    # ------------------------------------------------------------------
    def refresh_detected_drives(self) -> None:
        volumes = detect_external_volumes()
        self._drive_map = {label: path for label, path in volumes}
        labels = list(self._drive_map.keys())
        self.drive_combo["values"] = labels if labels else ["No external drives"]

        current_dap = self.dap_mount_path.get()
        matched_label = next((lbl for lbl, p in volumes if os.path.abspath(p) == os.path.abspath(current_dap)), None)
        if matched_label:
            self.detected_drives_var.set(matched_label)
        elif labels:
            self.detected_drives_var.set("Select drive...")
        else:
            self.detected_drives_var.set("No external drives")

    def _on_detected_drive_selected(self, event=None) -> None:
        label = self.detected_drives_var.get()
        path = self._drive_map.get(label)
        if path and os.path.isdir(path):
            self.dap_mount_path.set(path)
            self._save_app_config()
            self.scan_dap_storage()

    # ------------------------------------------------------------------
    # Audio Player Controls
    # ------------------------------------------------------------------
    def _get_selected_pc_track_path(self) -> str | None:
        sel = self.pc_tree.selection()
        if sel:
            return sel[0]
        if self.player.playing_path and os.path.exists(self.player.playing_path):
            return self.player.playing_path
        return None

    def _get_adjacent_pc_track_path(self, current_path: str, step: int = 1) -> str | None:
        children = list(self.pc_tree.get_children(""))
        if not children:
            return None

        curr_idx = -1
        if current_path in children:
            curr_idx = children.index(current_path)
        else:
            norm_curr = os.path.abspath(current_path)
            for idx, item_path in enumerate(children):
                if os.path.abspath(item_path) == norm_curr:
                    curr_idx = idx
                    break

        if curr_idx < 0:
            return None

        idx = curr_idx + step
        while 0 <= idx < len(children):
            candidate = children[idx]
            if os.path.isfile(candidate):
                return candidate
            idx += step
        return None

    def _on_pc_tree_double_click(self, event) -> None:
        clicked_id = self.pc_tree.identify_row(event.y)
        if clicked_id and os.path.isfile(clicked_id):
            self._play_track_from_start(clicked_id)

    def _play_track_from_start(self, filepath: str) -> None:
        if not self.player.ready:
            messagebox.showwarning(
                "Player Unavailable",
                "Install pygame (`pip install pygame`) or python-vlc for built-in playback.",
            )
            return
        cached_dur = (self.pc_tracks.get(filepath) or {}).get("duration", 0.0)
        try:
            self.player.play(filepath, start_sec=0.0, cached_duration=cached_dur)
            self.player_scale.configure(to=self.player.duration_sec if self.player.duration_sec > 0 else 100.0)
            self.player_status_text.set(f"Playing: {os.path.basename(filepath)}")
            self._update_player_ui()
            self._schedule_player_tick()
        except Exception as e:
            self.stop_audio()
            messagebox.showerror("Playback Error", f"Could not play file:\n{e}")

    def play_or_resume_audio(self) -> None:
        if not self.player.ready:
            messagebox.showwarning(
                "Player Unavailable",
                "Install pygame (`pip install pygame`) or python-vlc for built-in playback.",
            )
            return

        selected = self._get_selected_pc_track_path()
        if (
            self.player.playing_path
            and self.player.paused
            and (not selected or os.path.abspath(selected) == os.path.abspath(self.player.playing_path))
        ):
            self.player.resume()
            self.player_status_text.set(f"Playing: {os.path.basename(self.player.playing_path)}")
            self._schedule_player_tick()
            return

        if not selected or not os.path.isfile(selected):
            messagebox.showinfo("Audio Player", "Select a track in your PC Library first.")
            return

        self._play_track_from_start(selected)

    def play_next_track(self) -> None:
        anchor = self.player.playing_path or self._get_selected_pc_track_path()
        if not anchor:
            return
        nxt = self._get_adjacent_pc_track_path(anchor, step=1)
        if nxt:
            self.pc_tree.selection_set(nxt)
            self.pc_tree.focus(nxt)
            self.pc_tree.see(nxt)
            self._play_track_from_start(nxt)

    def play_previous_track(self) -> None:
        anchor = self.player.playing_path or self._get_selected_pc_track_path()
        if not anchor:
            return
        # If more than 3 seconds into track, restart it; otherwise go to previous track
        if self.player.playing_path and self.player.get_elapsed() > 3.0:
            self._play_track_from_start(self.player.playing_path)
            return
        prv = self._get_adjacent_pc_track_path(anchor, step=-1)
        if prv:
            self.pc_tree.selection_set(prv)
            self.pc_tree.focus(prv)
            self.pc_tree.see(prv)
            self._play_track_from_start(prv)

    def pause_audio(self) -> None:
        if self.player.playing_path and not self.player.paused:
            self.player.pause()
            self._cancel_player_tick()
            self.player_status_text.set(f"Paused: {os.path.basename(self.player.playing_path)}")
            self._update_player_ui()

    def stop_audio(self) -> None:
        self._cancel_player_tick()
        self.player.stop()
        self.player_progress_var.set(0.0)
        self.player_time_text.set("00:00 / 00:00")
        self.player_status_text.set("Player: Stopped")

    def _on_volume_change(self, value) -> None:
        self.player.set_volume(float(value) / 100.0)

    def _on_player_tick(self) -> None:
        if not self.player.playing_path or not self.player.ready:
            return

        if self.player.has_finished():
            current_path = self.player.playing_path
            should_advance = self.player.auto_advance_armed and self.player_continue_playing.get()
            next_path = self._get_adjacent_pc_track_path(current_path, step=1) if should_advance else None

            while next_path:
                try:
                    self.pc_tree.selection_set(next_path)
                    self.pc_tree.focus(next_path)
                    self.pc_tree.see(next_path)
                    cached_dur = (self.pc_tracks.get(next_path) or {}).get("duration", 0.0)
                    self.player.play(next_path, start_sec=0.0, cached_duration=cached_dur)
                    self.player_scale.configure(to=self.player.duration_sec if self.player.duration_sec > 0 else 100.0)
                    self.player_status_text.set(f"Playing: {os.path.basename(next_path)}")
                    self._update_player_ui()
                    self._schedule_player_tick()
                    return
                except Exception:
                    next_path = self._get_adjacent_pc_track_path(next_path, step=1)

            self.stop_audio()
            return

        self._update_player_ui()
        if not self.player.paused:
            self._schedule_player_tick()

    def _on_seek_press(self, event=None) -> None:
        if self.player.playing_path:
            self._player_seeking = True
            self._cancel_player_tick()

    def _on_scale_drag(self, value) -> None:
        if self._player_seeking and self.player.playing_path:
            pos = float(value)
            total_str = AudioPlayer.format_mm_ss(self.player.duration_sec) if self.player.duration_sec > 0 else "--:--"
            self.player_time_text.set(f"{AudioPlayer.format_mm_ss(pos)} / {total_str}")

    def _on_seek_release(self, event=None) -> None:
        if not self._player_seeking:
            return
        self._player_seeking = False
        if not self.player.playing_path or not self.player.ready:
            return

        if event is not None and self.player_scale.winfo_width() > 0:
            max_val = float(self.player_scale.cget("to") or 100.0)
            ratio = max(0.0, min(1.0, event.x / self.player_scale.winfo_width()))
            target_sec = ratio * max_val
        else:
            target_sec = float(self.player_progress_var.get())

        try:
            self.player.seek(target_sec)
            self._update_player_ui()
            if not self.player.paused:
                self._schedule_player_tick()
        except Exception:
            pass

    def _schedule_player_tick(self) -> None:
        self._cancel_player_tick()
        self._player_tick_job = self.root.after(200, self._on_player_tick)

    def _cancel_player_tick(self) -> None:
        if self._player_tick_job is not None:
            try:
                self.root.after_cancel(self._player_tick_job)
            except Exception:
                pass
            self._player_tick_job = None

    def _update_player_ui(self) -> None:
        if self._player_seeking:
            return
        elapsed = self.player.get_elapsed()
        total = self.player.duration_sec
        if total > 0:
            self.player_scale.configure(to=total)
        self.player_progress_var.set(elapsed)
        total_str = AudioPlayer.format_mm_ss(total) if total > 0 else "--:--"
        self.player_time_text.set(f"{AudioPlayer.format_mm_ss(elapsed)} / {total_str}")

    # ------------------------------------------------------------------
    # YouTube MP3 Batch Downloader
    # ------------------------------------------------------------------
    def select_yt_output_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select MP3 Download Output Folder")
        if folder:
            self.yt_output_dir.set(folder)

    def _append_yt_log(self, message: str) -> None:
        self.yt_log_text.config(state=tk.NORMAL)
        self.yt_log_text.insert(tk.END, message.rstrip() + "\n")
        self.yt_log_text.see(tk.END)
        self.yt_log_text.config(state=tk.DISABLED)

    def start_yt_batch_download(self) -> None:
        if self.yt_downloader.running:
            return
        if not HAS_YTDLP:
            messagebox.showwarning(
                "yt-dlp Not Installed",
                "Install yt-dlp first:\n\npip install -U yt-dlp\n\nAlso make sure ffmpeg is installed for MP3 conversion.",
            )
            return

        raw_lines = self.yt_url_text.get("1.0", tk.END).splitlines()
        urls = [line.strip() for line in raw_lines if line.strip() and not line.strip().startswith("#")]
        if not urls:
            messagebox.showinfo("No URLs", "Paste one or more YouTube playlist or video URLs first.")
            return

        out_dir = self.yt_output_dir.get().strip() or os.path.expanduser("~/Music")
        os.makedirs(out_dir, exist_ok=True)
        cfg = {
            "urls": urls,
            "out_dir": out_dir,
            "bitrate": self.yt_bitrate.get().strip() or "320",
            "allow_playlist": self.yt_allow_playlist.get(),
            "normalize_loudness": self.yt_normalize_loudness.get(),
            "cookie_browser": self.yt_cookie_browser.get().strip().lower(),
        }

        self.yt_start_btn.config(state=tk.DISABLED)
        self.yt_stop_btn.config(state=tk.NORMAL)
        self._append_yt_log(
            f"--- Starting batch ({len(urls)} URL source(s)) -> {out_dir} [{cfg['bitrate']} kbps MP3] ---"
        )
        self.yt_downloader.start(cfg)

    def cancel_yt_batch_download(self) -> None:
        if self.yt_downloader.running:
            self.yt_downloader.cancel()
            self._append_yt_log("Stop requested — finishing current item...")

    def _on_yt_batch_complete(self) -> None:
        self.yt_start_btn.config(state=tk.NORMAL)
        self.yt_stop_btn.config(state=tk.DISABLED)
        self._append_yt_log("--- Batch finished ---")
        self.status_text.set("YouTube MP3 batch finished.")
        if self.yt_auto_refresh.get() and os.path.isdir(self.pc_library_path.get()):
            self.scan_pc_library()

    # ------------------------------------------------------------------
    # fpcalc Check, Selection & Manual Save
    # ------------------------------------------------------------------
    def check_fpcalc_status(self) -> None:
        if not HAS_ACOUSTID:
            messagebox.showwarning(
                "pyacoustid Not Installed",
                "Install pyacoustid with:\n\npip install pyacoustid\n\nAlso install fpcalc and add it to your PATH.",
            )
            return
        fpcalc_bin = shutil.which("fpcalc")
        if fpcalc_bin:
            messagebox.showinfo("fpcalc Found", f"Chromaprint fpcalc binary located at:\n{fpcalc_bin}")
        else:
            messagebox.showwarning(
                "fpcalc Not Found on PATH",
                "Could not find 'fpcalc' on your system PATH.\n\n"
                "Place fpcalc (or fpcalc.exe) in /usr/local/bin or another PATH folder and restart.",
            )

    def select_all_pc_tracks(self) -> None:
        self.pc_tree.selection_set(self.pc_tree.get_children())

    def on_pc_track_select(self, event=None) -> None:
        sel = self.pc_tree.selection()
        if not sel:
            return
        meta = self.pc_tracks.get(sel[0])
        if meta:
            self.edit_title.set(str(meta.get("title") or ""))
            self.edit_artist.set(str(meta.get("artist") or ""))
            self.edit_album.set(str(meta.get("album") or ""))
            self.edit_track_num.set(str(meta.get("track") or ""))
            self._editor_release_id = str(meta.get("release_id") or "")

    def save_and_organize_selected(self) -> None:
        sel = list(self.pc_tree.selection())
        if not sel:
            messagebox.showinfo("No Selection", "Select one or more tracks in the PC Library first.")
            return

        new_title = self.edit_title.get().strip()
        new_artist = self.edit_artist.get().strip() or "Unknown Artist"
        new_album = self.edit_album.get().strip() or "Unknown Album"
        raw_trk = self.edit_track_num.get().strip()
        new_track = raw_trk.zfill(2) if raw_trk.isdigit() else raw_trk

        naming_pattern = self.naming_pattern.get()
        main_root = self.pc_library_path.get()
        subfolder_root = self.pc_subfolder_root.get()
        rename_file = self.rename_on_save.get()
        move_subfolders = self.organize_pc_folders.get()

        cover_art = None
        if self.embed_cover_art.get() and self._editor_release_id:
            cover_art = self.mb_client.fetch_cover_art(self._editor_release_id)

        updated_count = 0
        last_final_path = None

        for old_path in sel:
            meta = self.pc_tracks.get(old_path)
            if not meta or not os.path.isfile(old_path):
                continue

            if self.player.stop_if_playing(old_path):
                self.stop_audio()

            updated_meta = dict(meta)
            if len(sel) == 1 and new_title:
                updated_meta["title"] = new_title
            if len(sel) == 1:
                updated_meta["track"] = new_track
            updated_meta["artist"] = new_artist
            updated_meta["album"] = new_album

            try:
                final_path = apply_metadata_and_move(
                    old_path,
                    updated_meta,
                    naming_pattern,
                    main_root,
                    subfolder_root,
                    rename_file=rename_file,
                    move_to_subfolders=move_subfolders,
                    cover_art=cover_art,
                    cache=self.cache,
                )
                self.pc_tracks.pop(old_path, None)
                updated_meta["path"] = final_path
                self.pc_tracks[final_path] = updated_meta
                last_final_path = final_path
                updated_count += 1
            except Exception as e:
                messagebox.showerror("Save/Organize Error", f"Error processing {os.path.basename(old_path)}:\n{e}")

        self.filter_pc_tree()
        if last_final_path and self.pc_tree.exists(last_final_path):
            self.pc_tree.selection_set(last_final_path)
            self.pc_tree.focus(last_final_path)
            self.pc_tree.see(last_final_path)

        self.status_text.set(f"Saved & organized {updated_count} track(s).")

    # ------------------------------------------------------------------
    # Single Interactive Lookup
    # ------------------------------------------------------------------
    def lookup_single_metadata(self) -> None:
        sel = self.pc_tree.selection()
        if not sel:
            messagebox.showinfo("Online Lookup", "Select a track in your PC Library first.")
            return

        filepath = sel[0]
        temp_meta = {
            "title": self.edit_title.get().strip(),
            "artist": self.edit_artist.get().strip(),
            "album": self.edit_album.get().strip(),
            "track": self.edit_track_num.get().strip(),
        }
        api_key = self.acoustid_api_key.get().strip()
        use_fp = self.use_fingerprint.get()

        self.status_text.set("Fingerprinting / querying MusicBrainz...")
        threading.Thread(
            target=self._single_lookup_worker, args=(filepath, temp_meta, api_key, use_fp), daemon=True
        ).start()

    def _single_lookup_worker(self, filepath, temp_meta, api_key, use_fp) -> None:
        candidates, note = resolve_track_candidates(filepath, temp_meta, api_key, use_fp, self.mb_client)
        label = temp_meta["title"] or os.path.basename(filepath)
        self.root.after(0, lambda: self._show_online_results(candidates, label, note))

    def _show_online_results(self, results, label_text, status_note) -> None:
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
        for col, heading, width, anchor in (
            ("source", "Source", 145, tk.W),
            ("track", "#", 40, tk.CENTER),
            ("title", "Title", 200, tk.W),
            ("artist", "Artist", 175, tk.W),
            ("album", "Release / Album", 200, tk.W),
        ):
            tree.heading(col, text=heading)
            tree.column(col, width=width, anchor=anchor)
        tree.pack(fill=tk.BOTH, expand=True, padx=8)

        for idx, item in enumerate(results):
            tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    item.get("source", ""),
                    item.get("track", ""),
                    item.get("title", ""),
                    item.get("artist", ""),
                    item.get("album", ""),
                ),
            )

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
            self._editor_release_id = item.get("release_id", "")
            self.status_text.set("Applied metadata to editor. Click 'Save & Organize Selected' to write & move.")
            popup.destroy()

        ttk.Button(popup, text="Apply Selected Match", style="Accent.TButton", command=apply_choice).pack(pady=8)

    # ------------------------------------------------------------------
    # Batch Lookup with Dry-Run Preview & Cover Art Embedding
    # ------------------------------------------------------------------
    def _confirm_batch_text_matches(self, unmatched_items) -> bool:
        decision = {"proceed": False}
        done = threading.Event()

        lines = []
        for entry in unmatched_items[:8]:
            fname = entry["filename"]
            matches = entry["text_matches"][:2]
            match_str = "; ".join(
                f"{m.get('artist') or 'Unknown Artist'} — {m.get('title') or 'Unknown Title'} [{m.get('album') or 'No Album'}]"
                for m in matches
            ) or "No text matches found"
            lines.append(f"• {fname}: {match_str}")

        if len(unmatched_items) > 8:
            lines.append(f"...and {len(unmatched_items) - 8} more track(s).")

        message = (
            "No audio matches found for at least one song in this batch.\n\n"
            "Here are the text matches:\n"
            + "\n".join(lines)
            + "\n\nContinue using text matches for these tracks?"
        )

        def _ask():
            try:
                decision["proceed"] = messagebox.askyesno("No Audio Matches Found", message, parent=self.root)
            finally:
                done.set()

        self.root.after(0, _ask)
        done.wait()
        return decision["proceed"]

    def _show_dry_run_preview(self, planned_moves: list[dict]) -> bool:
        """Shows a Dry-Run Preview table (Old Path -> New Path) on the UI thread before modifying files."""
        decision = {"confirm": False}
        done = threading.Event()

        def _open_dialog():
            popup = tk.Toplevel(self.root)
            popup.title(f"Dry-Run Preview — {len(planned_moves)} Track(s)")
            popup.geometry("980x440")
            popup.transient(self.root)
            popup.grab_set()

            ttk.Label(
                popup,
                text="Review proposed tag updates, renames, and folder moves before applying changes:",
                padding=(10, 8),
            ).pack(anchor=tk.W)

            frame = ttk.Frame(popup, padding=(10, 0, 10, 8))
            frame.pack(fill=tk.BOTH, expand=True)

            cols = ("current", "new_path", "artist", "album", "art")
            tree = ttk.Treeview(frame, columns=cols, show="headings")
            for col, label, width, anchor in (
                ("current", "Current File", 220, tk.W),
                ("new_path", "Proposed Path (relative to PC Root)", 350, tk.W),
                ("artist", "Artist", 145, tk.W),
                ("album", "Album", 155, tk.W),
                ("art", "Art", 55, tk.CENTER),
            ):
                tree.heading(col, text=label)
                tree.column(col, width=width, anchor=anchor)

            sb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=tree.yview)
            tree.configure(yscrollcommand=sb.set)
            tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            sb.pack(side=tk.RIGHT, fill=tk.Y)

            for item in planned_moves:
                tree.insert(
                    "",
                    tk.END,
                    values=(
                        item["current_rel"],
                        item["target_rel"],
                        item["meta"].get("artist", ""),
                        item["meta"].get("album", ""),
                        "Yes" if item.get("release_id") else "—",
                    ),
                )

            btns = ttk.Frame(popup, padding=(10, 0, 10, 10))
            btns.pack(fill=tk.X)

            def on_confirm():
                decision["confirm"] = True
                popup.destroy()
                done.set()

            def on_cancel():
                decision["confirm"] = False
                popup.destroy()
                done.set()

            popup.protocol("WM_DELETE_WINDOW", on_cancel)
            ttk.Button(btns, text="Cancel (No Files Changed)", command=on_cancel).pack(side=tk.RIGHT, padx=(6, 0))
            ttk.Button(
                btns, text="✅ Apply Changes", style="Accent.TButton", command=on_confirm
            ).pack(side=tk.RIGHT)

        self.root.after(0, _open_dialog)
        done.wait()
        return decision["confirm"]

    def start_batch_processing(self) -> None:
        if self._batch_running:
            return
        selected = list(self.pc_tree.selection())
        if not selected:
            messagebox.showinfo(
                "Batch Processing", "Select one or more tracks (or click 'Select All') in the PC Library first."
            )
            return

        items = [(p, dict(self.pc_tracks[p])) for p in selected if p in self.pc_tracks]
        if self.player.playing_path and any(
            os.path.abspath(p) == os.path.abspath(self.player.playing_path) for p, _ in items
        ):
            self.stop_audio()

        cfg = {
            "api_key": self.acoustid_api_key.get().strip(),
            "use_fp": self.use_fingerprint.get(),
            "embed_cover_art": self.embed_cover_art.get(),
            "rename_file": self.rename_on_save.get(),
            "move_subfolders": self.organize_pc_folders.get(),
            "naming_pattern": self.naming_pattern.get(),
            "main_root": self.pc_library_path.get(),
            "subfolder_root": self.pc_subfolder_root.get(),
        }

        self._batch_running = True
        self._batch_cancel_requested = False
        self.batch_btn.config(state=tk.DISABLED)
        self.cancel_batch_btn.config(state=tk.NORMAL)

        threading.Thread(target=self._batch_worker, args=(items, cfg), daemon=True).start()

    def cancel_batch_processing(self) -> None:
        if self._batch_running:
            self._batch_cancel_requested = True
            self.status_text.set("Stopping batch after current track...")

    def _apply_batch_track_update(self, old_path: str, final_path: str, updated_meta: dict, refresh: bool) -> None:
        self.pc_tracks.pop(old_path, None)
        self.pc_tracks[final_path] = updated_meta
        if refresh:
            self.filter_pc_tree()

    def _batch_worker(self, items: list[tuple[str, dict]], cfg: dict) -> None:
        total = len(items)
        matched_count = 0
        organized_count = 0
        unmatched_for_text = []
        ready_items = []

        # Pass 1: AcoustID lookup
        for idx, (old_path, meta) in enumerate(items, start=1):
            if self._batch_cancel_requested:
                break

            fname = os.path.basename(old_path)
            self.root.after(
                0,
                lambda i=idx, t=total, fn=fname: self.status_text.set(
                    f"Batch ({i}/{t}): Fingerprinting & matching '{fn}'..."
                ),
            )

            track_meta = dict(meta)
            candidates, _ = resolve_track_candidates(
                old_path, track_meta, cfg["api_key"], cfg["use_fp"], self.mb_client
            )
            candidates = candidates or []

            acoustid_matches = [
                c
                for c in candidates
                if "acoustid" in c.get("source", "").lower() and c.get("score", 1.0) >= 0.80
            ]
            text_matches = [c for c in candidates if "acoustid" not in c.get("source", "").lower()]

            if acoustid_matches:
                best = max(acoustid_matches, key=lambda c: (c.get("score", 0.0), bool(c.get("album"))))
                for field in ("title", "artist", "album", "track", "release_id"):
                    if best.get(field):
                        track_meta[field] = best[field]
                matched_count += 1
                ready_items.append((old_path, track_meta))
            else:
                unmatched_for_text.append({
                    "old_path": old_path,
                    "meta": track_meta,
                    "filename": fname,
                    "text_matches": text_matches,
                })

        # Pass 2: Confirm text matches once if needed
        if unmatched_for_text and not self._batch_cancel_requested:
            use_text = self._confirm_batch_text_matches(unmatched_for_text)
            for entry in unmatched_for_text:
                track_meta = entry["meta"]
                t_matches = entry["text_matches"]
                if use_text and t_matches:
                    best = next((c for c in t_matches if c.get("album")), t_matches[0])
                    for field in ("title", "artist", "album", "track", "release_id"):
                        if best.get(field):
                            track_meta[field] = best[field]
                    matched_count += 1
                ready_items.append((entry["old_path"], track_meta))

        # Pass 3: Dry-Run Preview before touching any files
        if ready_items and not self._batch_cancel_requested:
            main_root = cfg["main_root"]
            planned_moves = []
            for old_path, track_meta in ready_items:
                target_path = compute_target_path(
                    old_path,
                    track_meta,
                    cfg["naming_pattern"],
                    main_root,
                    cfg["subfolder_root"],
                    rename_file=cfg["rename_file"],
                    move_to_subfolders=cfg["move_subfolders"],
                )
                try:
                    cur_rel = os.path.relpath(old_path, main_root) if os.path.isdir(main_root) else os.path.basename(old_path)
                    tgt_rel = os.path.relpath(target_path, main_root) if os.path.isdir(main_root) else target_path
                except ValueError:
                    cur_rel = os.path.basename(old_path)
                    tgt_rel = target_path
                planned_moves.append({
                    "old_path": old_path,
                    "meta": track_meta,
                    "current_rel": cur_rel,
                    "target_rel": tgt_rel,
                    "release_id": track_meta.get("release_id", "") if cfg["embed_cover_art"] else "",
                })

            if not self._show_dry_run_preview(planned_moves):
                self._batch_cancel_requested = True
                self.root.after(0, lambda: self._on_batch_complete(matched_count, 0, total, aborted_preview=True))
                return

        # Pass 4: Write tags, embed album art, rename & move
        for idx, (old_path, track_meta) in enumerate(ready_items, start=1):
            if self._batch_cancel_requested:
                break

            cover_art = None
            rel_id = track_meta.get("release_id", "")
            if cfg["embed_cover_art"] and rel_id:
                self.root.after(
                    0,
                    lambda i=idx, t=total, fn=os.path.basename(old_path): self.status_text.set(
                        f"Organizing ({i}/{t}): Fetching art & tagging '{fn}'..."
                    ),
                )
                cover_art = self.mb_client.fetch_cover_art(rel_id)

            try:
                final_path = apply_metadata_and_move(
                    old_path,
                    track_meta,
                    cfg["naming_pattern"],
                    cfg["main_root"],
                    cfg["subfolder_root"],
                    rename_file=cfg["rename_file"],
                    move_to_subfolders=cfg["move_subfolders"],
                    cover_art=cover_art,
                    cache=self.cache,
                )
                track_meta["path"] = final_path
                organized_count += 1
                self.root.after(
                    0,
                    lambda op=old_path, fp=final_path, m=dict(track_meta), ref=(idx % 3 == 0): self._apply_batch_track_update(
                        op, fp, m, ref
                    ),
                )
            except Exception:
                pass

        self.root.after(0, lambda: self._on_batch_complete(matched_count, organized_count, total))

    def _on_batch_complete(self, matched: int, organized: int, total: int, aborted_preview: bool = False) -> None:
        self._batch_running = False
        self.batch_btn.config(state=tk.NORMAL)
        self.cancel_batch_btn.config(state=tk.DISABLED)
        self.filter_pc_tree()
        if aborted_preview:
            self.status_text.set("Batch cancelled at preview — no files were modified.")
        else:
            cancelled_msg = " (stopped early)" if self._batch_cancel_requested else ""
            self.status_text.set(
                f"Batch complete{cancelled_msg}: Matched {matched}/{total} online, organized {organized} file(s)."
            )

    # ------------------------------------------------------------------
    # CSV Import & Export
    # ------------------------------------------------------------------
    def export_csv_template(self) -> None:
        if not self.pc_tracks:
            messagebox.showinfo("Empty Library", "Load a PC Music folder first to generate a CSV template.")
            return
        save_path = filedialog.asksaveasfilename(
            title="Save CSV Metadata Template",
            defaultextension=".csv",
            initialfile="dap_track_metadata.csv",
            filetypes=[("CSV File", "*.csv")],
        )
        if not save_path:
            return
        try:
            export_csv(save_path, self.pc_tracks)
            self.status_text.set(f"Exported CSV template: {os.path.basename(save_path)}")
        except Exception as e:
            messagebox.showerror("CSV Export Error", str(e))

    def import_csv_metadata(self) -> None:
        csv_path = filedialog.askopenfilename(title="Select CSV Metadata File", filetypes=[("CSV File", "*.csv")])
        if not csv_path:
            return
        try:
            matched = import_csv(csv_path, self.pc_tracks)
            self.filter_pc_tree()
            self.status_text.set(
                f"CSV Imported: Matched {matched} track(s). Select tracks and click 'Save & Organize Selected'."
            )
        except Exception as e:
            messagebox.showerror("CSV Import Error", f"Failed to parse CSV:\n{e}")

    # ------------------------------------------------------------------
    # Library, DAP & Sync Operations
    # ------------------------------------------------------------------
    def select_pc_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select Main PC Music Folder")
        if folder:
            self.pc_library_path.set(folder)
            self._save_app_config()
            self.scan_pc_library()

    def select_dap_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select Fosi Audio DAP Neo Drive / SD Card")
        if folder:
            self.dap_mount_path.set(folder)
            self._save_app_config()
            self.scan_dap_storage()

    def refresh_pc_library(self) -> None:
        path = self.pc_library_path.get()
        if not os.path.isdir(path):
            messagebox.showwarning("Folder Not Found", "Select a valid Main PC Folder first.")
            return
        prev_selected = [iid for iid in self.pc_tree.selection() if os.path.exists(iid)]
        self.scan_pc_library(restore_selection=prev_selected)

    def scan_pc_library(self, restore_selection=None) -> None:
        path = self.pc_library_path.get()
        if not os.path.isdir(path) or self._pc_scan_running:
            return
        self._pc_scan_running = True
        self.status_text.set("Scanning PC library...")

        def worker():
            tracks = scan_directory(path, self.cache)
            self.root.after(0, lambda: self._on_pc_scan_complete(tracks, restore_selection))

        threading.Thread(target=worker, daemon=True).start()

    def _on_pc_scan_complete(self, tracks: dict, restore_selection=None) -> None:
        self._pc_scan_running = False
        self.pc_tracks = tracks
        self.filter_pc_tree()
        if restore_selection:
            valid = [iid for iid in restore_selection if self.pc_tree.exists(iid)]
            if valid:
                self.pc_tree.selection_set(valid)
        self.status_text.set(f"Loaded {len(self.pc_tracks)} track(s) from PC library.")

    def scan_dap_storage(self) -> None:
        path = self.dap_mount_path.get()
        if not os.path.isdir(path) or self._dap_scan_running:
            return
        self._dap_scan_running = True
        self.status_text.set("Scanning Fosi DAP storage...")

        def worker():
            tracks = scan_directory(path, self.cache)
            self.root.after(0, lambda: self._on_dap_scan_complete(path, tracks))

        threading.Thread(target=worker, daemon=True).start()

    def _rebuild_dap_index(self) -> None:
        self._dap_filenames = {os.path.basename(p).lower() for p in self.dap_tracks}
        self._dap_signatures = {
            (
                str(m.get("artist") or "").strip().lower(),
                str(m.get("title") or "").strip().lower(),
            )
            for m in self.dap_tracks.values()
            if m.get("title")
        }

    def _is_on_dap(self, track: dict) -> bool:
        if not self.dap_tracks:
            return False
        if os.path.basename(track["path"]).lower() in self._dap_filenames:
            return True
        sig = (
            str(track.get("artist") or "").strip().lower(),
            str(track.get("title") or "").strip().lower(),
        )
        return sig in self._dap_signatures

    def _on_dap_scan_complete(self, path: str, tracks: dict) -> None:
        self._dap_scan_running = False
        self.dap_tracks = tracks
        self._rebuild_dap_index()
        self._populate_tree(self.dap_tree, list(self.dap_tracks.values()), compact=True)
        self.filter_pc_tree()  # Refresh "DAP" synced checkmarks in PC pane
        self._update_storage_meter(path)
        self.status_text.set(f"Fosi DAP synced: {len(self.dap_tracks)} track(s) on device.")

    def _schedule_filter_pc_tree(self, event=None) -> None:
        if self._filter_after_id:
            self.root.after_cancel(self._filter_after_id)
        self._filter_after_id = self.root.after(150, self.filter_pc_tree)

    def filter_pc_tree(self) -> None:
        self._filter_after_id = None
        query = self.search_query.get().lower().strip()
        tracks = list(self.pc_tracks.values())
        if query:
            tracks = [
                t
                for t in tracks
                if query in t["title"].lower() or query in t["artist"].lower() or query in t["album"].lower()
            ]
        self._populate_tree(self.pc_tree, tracks, compact=False)

    def _populate_tree(self, tree: ttk.Treeview, tracks: list[dict], compact: bool = False) -> None:
        prev_anchor = getattr(tree, "_anchor_id", None)
        tree.delete(*tree.get_children())
        for t in tracks:
            if compact:
                values = (t["title"], t["artist"], t["format"], f"{t['size_mb']:.2f}")
            else:
                synced_mark = "✓" if self._is_on_dap(t) else ""
                values = (synced_mark, t["track"], t["title"], t["artist"], t["album"], t["format"], f"{t['size_mb']:.2f}")
            tree.insert("", tk.END, iid=t["path"], values=values)

        children = list(tree.get_children())
        tree._anchor_id = prev_anchor if prev_anchor in children else (children[0] if children else None)

    def _update_storage_meter(self, path: str) -> None:
        try:
            total, used, free = shutil.disk_usage(path)
            self.storage_bar["value"] = (used / total) * 100
            self.storage_label.config(
                text=(
                    f"Device Storage: {used / (1024**3):.2f} GB used / "
                    f"{total / (1024**3):.2f} GB total ({free / (1024**3):.2f} GB free)"
                )
            )
        except OSError:
            self.storage_label.config(text="Device Storage: Unable to read disk metrics")

    def delete_from_pc_library(self) -> None:
        selected = list(self.pc_tree.selection())
        if not selected:
            messagebox.showinfo("Delete PC Tracks", "Select one or more tracks in your PC Library first.")
            return

        dest_label = "Trash" if HAS_SEND2TRASH else "disk"
        prompt = (
            f"Move the selected track to {dest_label}?\n\n{os.path.basename(selected[0])}"
            if len(selected) == 1
            else f"Move {len(selected)} selected track(s) to {dest_label}?"
        )
        if not messagebox.askyesno("Confirm Delete", prompt, icon="warning"):
            return

        main_root = self.pc_library_path.get()
        deleted_count = 0
        errors = []

        for path in selected:
            if self.player.stop_if_playing(path):
                self.stop_audio()
            try:
                if os.path.exists(path):
                    if HAS_SEND2TRASH:
                        send2trash(path)
                    else:
                        os.remove(path)
                self.pc_tracks.pop(path, None)
                self.cache.pop(path)
                deleted_count += 1
                if os.path.isdir(main_root):
                    cleanup_empty_parents(os.path.dirname(path), main_root)
            except Exception as e:
                errors.append(f"{os.path.basename(path)}: {e}")

        self.filter_pc_tree()
        self.status_text.set(f"Moved {deleted_count} track(s) to {dest_label}.")
        if errors:
            messagebox.showwarning("Some Files Not Deleted", "\n".join(errors[:8]))

    def sync_selected_to_dap(self) -> None:
        dap_root = self.dap_mount_path.get()
        if not os.path.isdir(dap_root):
            messagebox.showwarning("No Device Selected", "Please select your Fosi Audio DAP drive first.")
            return

        selected_paths = list(self.pc_tree.selection())
        if not selected_paths:
            messagebox.showinfo("No Tracks Selected", "Select one or more tracks in your PC Library to sync.")
            return

        items = [(p, dict(self.pc_tracks[p]) if p in self.pc_tracks else None) for p in selected_paths]
        organize = self.organize_dap_folders.get()
        sub_root = sanitize_filename(self.pc_subfolder_root.get()) if self.pc_subfolder_root.get().strip() else "Music"

        threading.Thread(
            target=self._copy_worker, args=(items, dap_root, sub_root, organize), daemon=True
        ).start()

    def _copy_worker(self, items, dap_root: str, sub_root: str, organize: bool) -> None:
        total = len(items)
        copied = 0

        for idx, (src_path, meta) in enumerate(items, start=1):
            filename = os.path.basename(src_path)
            self.root.after(0, lambda i=idx, t=total, fn=filename: self.status_text.set(f"Syncing ({i}/{t}): {fn}..."))
            meta = meta or extract_metadata(src_path, self.cache)

            if organize:
                dest_dir = os.path.join(
                    dap_root, sub_root, sanitize_filename(meta["artist"]), sanitize_filename(meta["album"])
                )
            else:
                dest_dir = os.path.join(dap_root, sub_root)

            os.makedirs(dest_dir, exist_ok=True)
            dest_path = os.path.join(dest_dir, filename)

            if not os.path.exists(dest_path):
                try:
                    shutil.copy2(src_path, dest_path)
                    copied += 1
                except OSError:
                    pass

        self.root.after(0, lambda: self._on_sync_complete(copied, total))

    def _on_sync_complete(self, copied: int, total: int) -> None:
        self.scan_dap_storage()
        self.status_text.set(f"Sync complete: {copied} new file(s) copied ({total - copied} skipped/existing).")

    def delete_from_dap(self) -> None:
        selected_paths = list(self.dap_tree.selection())
        if not selected_paths:
            return
        if not messagebox.askyesno(
            "Confirm Delete", f"Permanently delete {len(selected_paths)} track(s) from your Fosi Audio DAP?"
        ):
            return

        dap_root = self.dap_mount_path.get()
        for path in selected_paths:
            try:
                if os.path.exists(path):
                    os.remove(path)
                    self.cache.pop(path)
                    if os.path.isdir(dap_root):
                        cleanup_empty_parents(os.path.dirname(path), dap_root)
            except Exception as e:
                messagebox.showerror("Delete Error", f"Could not delete {os.path.basename(path)}:\n{e}")

        self.scan_dap_storage()
        self.status_text.set(f"Removed {len(selected_paths)} track(s) from DAP.")

    def create_m3u_playlist(self) -> None:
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
            filetypes=[("M3U Playlist", "*.m3u")],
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
