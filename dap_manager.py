import csv
import json
import os
import re
import shutil
import threading
import time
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

# Optional acoustic fingerprinting (install via: pip install pyacoustid + fpcalc binary)
try:
    import acoustid
    HAS_ACOUSTID = True
except ImportError:
    HAS_ACOUSTID = False

SUPPORTED_EXTS = ('.mp3', '.flac', '.wav', '.aac', '.m4a', '.ogg', '.wma', '.alac', '.ape', '.dsf')
DEFAULT_ACOUSTID_KEY = os.environ.get("ACOUSTID_API_KEY", "")
MB_USER_AGENT = "FosiDAPManager/3.0 (https://github.com/local/fosi-dap-manager)"


class FosiDAPManager:
    def __init__(self, root):
        self.root = root
        self.root.title("Fosi Audio DAP Neo — Acoustic Tagger & Sync Manager")
        self.root.geometry("1300x760")
        self.root.minsize(1080, 640)

        # State variables
        self.pc_library_path = tk.StringVar(value=os.path.expanduser("~/Music"))
        self.dap_mount_path = tk.StringVar(value="Not Connected")
        self.acoustid_api_key = tk.StringVar(value=DEFAULT_ACOUSTID_KEY)
        self.use_fingerprint = tk.BooleanVar(value=True)
        self.organize_by_tags = tk.BooleanVar(value=True)
        self.rename_on_save = tk.BooleanVar(value=True)
        self.search_query = tk.StringVar()
        self.status_text = tk.StringVar(value="Ready. Select your PC Music folder and Fosi DAP drive.")

        # Editor form variables
        self.edit_title = tk.StringVar()
        self.edit_artist = tk.StringVar()
        self.edit_album = tk.StringVar()
        self.edit_track_num = tk.StringVar()
        self.naming_pattern = tk.StringVar(value="{track} - {title}")

        # Track stores: path -> metadata dict
        self.pc_tracks = {}
        self.dap_tracks = {}
        self._last_mb_request = 0.0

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

        ttk.Button(top_bar, text="📁 Set PC Music Folder", command=self.select_pc_folder).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Entry(top_bar, textvariable=self.pc_library_path, width=26, state="readonly").pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(top_bar, text="🎵 Select Fosi DAP Drive", command=self.select_dap_folder).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Entry(top_bar, textvariable=self.dap_mount_path, width=22, state="readonly").pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(top_bar, text="📄 Import CSV", command=self.import_csv_metadata).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top_bar, text="⬇️ Export CSV", command=self.export_csv_template).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top_bar, text="Filter:").pack(side=tk.LEFT, padx=(4, 4))
        search_entry = ttk.Entry(top_bar, textvariable=self.search_query, width=18)
        search_entry.pack(side=tk.LEFT)
        search_entry.bind("<KeyRelease>", lambda e: self.filter_pc_tree())

        # --- ACOUSTID / FINGERPRINT CONFIG BAR ---
        fp_bar = ttk.Frame(self.root, padding=(10, 0, 10, 4))
        fp_bar.pack(fill=tk.X)

        ttk.Checkbutton(
            fp_bar,
            text="Use Chromaprint / fpcalc Acoustic Fingerprinting + MusicBrainz",
            variable=self.use_fingerprint
        ).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(fp_bar, text="AcoustID API Key:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(fp_bar, textvariable=self.acoustid_api_key, width=24, show="*").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(fp_bar, text="Check fpcalc", command=self.check_fpcalc_status).pack(side=tk.LEFT)

        # --- MAIN SPLIT PANE ---
        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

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
        ttk.Checkbutton(
            sync_controls,
            text="Organize on DAP as Artist/Album/Track",
            variable=self.organize_by_tags
        ).pack(side=tk.LEFT)
        ttk.Button(
            sync_controls,
            text="Sync Selected to DAP ➔",
            style="Accent.TButton",
            command=self.sync_selected_to_dap
        ).pack(side=tk.RIGHT)

        # METADATA & NAMING EDITOR PANEL
        editor_frame = ttk.LabelFrame(left_container, text=" Song Naming & Metadata Editor (Selected PC Track) ", padding=8)
        editor_frame.pack(fill=tk.X, pady=(8, 0))

        r1 = ttk.Frame(editor_frame)
        r1.pack(fill=tk.X, pady=2)
        ttk.Label(r1, text="Title:", width=8).pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self.edit_title, width=36).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(r1, text="Track #:", width=8).pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self.edit_track_num, width=8).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Button(r1, text="🎧 Lookup Online", command=self.lookup_online_metadata).pack(side=tk.LEFT)

        r2 = ttk.Frame(editor_frame)
        r2.pack(fill=tk.X, pady=2)
        ttk.Label(r2, text="Artist:", width=8).pack(side=tk.LEFT)
        ttk.Entry(r2, textvariable=self.edit_artist, width=36).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(r2, text="Album:", width=8).pack(side=tk.LEFT)
        ttk.Entry(r2, textvariable=self.edit_album, width=28).pack(side=tk.LEFT)

        r3 = ttk.Frame(editor_frame)
        r3.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(r3, text="Filename Format:", width=14).pack(side=tk.LEFT)
        pattern_combo = ttk.Combobox(
            r3,
            textvariable=self.naming_pattern,
            values=["{track} - {title}", "{artist} - {title}", "{track} - {artist} - {title}", "{title}"],
            width=26
        )
        pattern_combo.pack(side=tk.LEFT, padx=(0, 10))
        ttk.Checkbutton(r3, text="Rename file on disk", variable=self.rename_on_save).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(r3, text="💾 Save Metadata & Rename", style="Accent.TButton", command=self.save_track_metadata).pack(side=tk.RIGHT)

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

        # --- BOTTOM STATUS BAR ---
        status_bar = ttk.Frame(self.root, padding=(10, 4))
        status_bar.pack(fill=tk.X)

        ttk.Label(status_bar, textvariable=self.status_text).pack(side=tk.LEFT)
        fp_badge = "pyacoustid: Ready" if HAS_ACOUSTID else "pyacoustid: Not Installed"
        tag_badge = "mutagen: Ready" if HAS_MUTAGEN else "mutagen: Optional"
        ttk.Label(status_bar, text=f"{fp_badge} | {tag_badge}", foreground="#555555").pack(side=tk.RIGHT)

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

        scrollbar = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        return tree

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
                "Download Chromaprint / fpcalc, place fpcalc (or fpcalc.exe) in a folder on your PATH, "
                "and restart the app."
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

    # --- SELECTION & MANUAL EDITOR ---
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

    def save_track_metadata(self):
        sel = self.pc_tree.selection()
        if not sel:
            messagebox.showinfo("No Selection", "Select one or more tracks in the PC Library first.")
            return

        new_title = self.edit_title.get().strip()
        new_artist = self.edit_artist.get().strip() or "Unknown Artist"
        new_album = self.edit_album.get().strip() or "Unknown Album"
        new_track = (
            self.edit_track_num.get().strip().zfill(2)
            if self.edit_track_num.get().strip().isdigit()
            else self.edit_track_num.get().strip()
        )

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

            final_path = old_path
            if self.rename_on_save.get():
                ext = os.path.splitext(old_path)[1]
                pattern = self.naming_pattern.get()
                formatted = pattern.format(
                    track=meta["track"] or "00",
                    title=meta["title"],
                    artist=meta["artist"],
                    album=meta["album"]
                )
                formatted = re.sub(r'^00\s*-\s*', '', formatted)
                safe_name = self._sanitize_filename(formatted) + ext
                new_path = os.path.join(os.path.dirname(old_path), safe_name)

                if new_path != old_path and not os.path.exists(new_path):
                    try:
                        os.rename(old_path, new_path)
                        final_path = new_path
                    except Exception as e:
                        messagebox.showerror("Rename Error", f"Could not rename file:\n{e}")

            del self.pc_tracks[old_path]
            meta["path"] = final_path
            self.pc_tracks[final_path] = meta
            updated_count += 1

        self.filter_pc_tree()
        self.status_text.set(f"Updated metadata/filenames for {updated_count} track(s).")

    # --- ACOUSTIC FINGERPRINT + MUSICBRAINZ LOOKUP ---
    def lookup_online_metadata(self):
        sel = self.pc_tree.selection()
        if not sel:
            messagebox.showinfo("Online Lookup", "Select a track in your PC Library first.")
            return

        filepath = sel[0]
        api_key = self.acoustid_api_key.get().strip()
        use_fp = self.use_fingerprint.get()

        query_parts = []
        if self.edit_artist.get() and self.edit_artist.get() != "Unknown Artist":
            query_parts.append(self.edit_artist.get().strip())
        if self.edit_title.get().strip():
            query_parts.append(self.edit_title.get().strip())
        text_query = " ".join(query_parts).strip()

        self.status_text.set("Generating fingerprint / querying MusicBrainz...")
        threading.Thread(
            target=self._acoustid_musicbrainz_worker,
            args=(filepath, api_key, use_fp, text_query),
            daemon=True
        ).start()

    def _mb_get_json(self, url):
        # MusicBrainz public API asks clients to stay around ~1 request/sec
        elapsed = time.time() - self._last_mb_request
        if elapsed < 1.05:
            time.sleep(1.05 - elapsed)
        req = urllib.request.Request(url, headers={"User-Agent": MB_USER_AGENT, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            self._last_mb_request = time.time()
            return json.loads(resp.read().decode("utf-8"))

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
        for rel in releases[:4]:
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
                if first_media.get("track-offset") is not None:
                    pass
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

    def _acoustid_musicbrainz_worker(self, filepath, api_key, use_fp, text_query):
        candidates = []
        status_note = ""

        if use_fp and HAS_ACOUSTID and api_key:
            try:
                duration, fingerprint = acoustid.fingerprint_file(filepath, force_fpcalc=True)
                raw_lookup = acoustid.lookup(api_key, fingerprint, duration, meta="recordings+releasegroups+compress")
                matches = list(acoustid.parse_lookup_result(raw_lookup))
                # Sort highest match score first
                matches.sort(key=lambda m: m[0], reverse=True)

                seen_keys = set()
                for score, rec_id, mb_title, mb_artist in matches[:5]:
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
                    status_note = f"Found {len(candidates)} acoustic fingerprint match(es) via AcoustID + MusicBrainz."
            except acoustid.NoBackendError:
                status_note = "fpcalc not found on PATH; falling back to MusicBrainz text search."
            except acoustid.FingerprintGenerationError as e:
                status_note = f"Fingerprint error ({e}); falling back to text search."
            except acoustid.WebServiceError as e:
                status_note = f"AcoustID API issue ({e}); falling back to text search."
            except Exception as e:
                status_note = f"Lookup note ({e}); trying text search."
        elif use_fp and not api_key:
            status_note = "No AcoustID API key set; using MusicBrainz text search."

        if not candidates and text_query:
            try:
                candidates = self._search_musicbrainz_text(text_query)
                if candidates and not status_note:
                    status_note = f"Found {len(candidates)} MusicBrainz match(es) for '{text_query}'."
            except Exception as e:
                self.root.after(0, lambda err=e: self.status_text.set(f"MusicBrainz lookup failed: {err}"))
                return

        self.root.after(0, lambda: self._show_online_results(candidates, text_query or os.path.basename(filepath), status_note))

    def _show_online_results(self, results, label_text, status_note):
        if status_note:
            self.status_text.set(status_note)

        if not results:
            messagebox.showinfo(
                "No Matches Found",
                f"No metadata matches found for '{label_text}'.\n\n"
                "Tip: Ensure 'fpcalc' is on your PATH and an AcoustID API key is entered for untagged files."
            )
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

        tree.column("source", width=135)
        tree.column("track", width=40, anchor=tk.CENTER)
        tree.column("title", width=200)
        tree.column("artist", width=175)
        tree.column("album", width=210)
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
            self.status_text.set("Applied MusicBrainz metadata to editor. Click 'Save Metadata & Rename' to write.")
            popup.destroy()

        ttk.Button(popup, text="Apply Selected Match", style="Accent.TButton", command=apply_choice).pack(pady=8)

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
            self.status_text.set(f"CSV Imported: Matched {matched} track(s). Click 'Save Metadata & Rename' to write to disk.")
        except Exception as e:
            messagebox.showerror("CSV Import Error", f"Failed to parse CSV:\n{e}")

    # --- LIBRARY & DAP OPERATIONS ---
    def select_pc_folder(self):
        folder = filedialog.askdirectory(title="Select Local PC Music Folder")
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
        tree.delete(*tree.get_children())
        for t in tracks:
            values = (t["title"], t["artist"], t["format"], f"{t['size_mb']:.2f}") if compact else \
                     (t["track"], t["title"], t["artist"], t["album"], t["format"], f"{t['size_mb']:.2f}")
            tree.insert("", tk.END, iid=t["path"], values=values)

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
            args=(selected_paths, dap_root, self.organize_by_tags.get()),
            daemon=True
        ).start()

    def _copy_worker(self, file_paths, dap_root, organize):
        total = len(file_paths)
        copied = 0

        for idx, src_path in enumerate(file_paths, start=1):
            filename = os.path.basename(src_path)
            self.status_text.set(f"Syncing ({idx}/{total}): {filename}...")
            meta = self.pc_tracks.get(src_path) or self._extract_metadata(src_path)

            if organize:
                artist_dir = self._sanitize_filename(meta["artist"])
                album_dir = self._sanitize_filename(meta["album"])
                dest_dir = os.path.join(dap_root, "Music", artist_dir, album_dir)
            else:
                dest_dir = os.path.join(dap_root, "Music")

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