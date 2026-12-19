"""Fast audio library scanning, persistent metadata caching, and drive detection."""

import json
import os
import platform
import threading
from concurrent.futures import ThreadPoolExecutor

from config import (
    CACHE_FILE,
    HAS_MUTAGEN,
    RE_LEADING_TRACK,
    RE_WHITESPACE,
    RE_YT_NOISE,
    SUPPORTED_EXTS,
)

if HAS_MUTAGEN:
    import mutagen


class MetadataCache:
    """Thread-safe persistent cache keyed by filepath with (mtime_ns, size) validation."""

    def __init__(self, cache_path: str = CACHE_FILE):
        self.cache_path = cache_path
        self._lock = threading.Lock()
        self._data: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        try:
            if os.path.isfile(self.cache_path):
                with open(self.cache_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {}

    def save(self) -> None:
        with self._lock:
            snapshot = dict(self._data)
        try:
            tmp_path = self.cache_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(snapshot, f)
            os.replace(tmp_path, self.cache_path)
        except Exception:
            pass

    def get(self, filepath: str, mtime_ns: int, size: int) -> dict | None:
        with self._lock:
            entry = self._data.get(filepath)
            if entry and entry.get("mtime_ns") == mtime_ns and entry.get("size") == size:
                return dict(entry["meta"])
        return None

    def set(self, filepath: str, mtime_ns: int, size: int, meta: dict) -> None:
        with self._lock:
            self._data[filepath] = {"mtime_ns": mtime_ns, "size": size, "meta": dict(meta)}

    def pop(self, filepath: str) -> None:
        with self._lock:
            self._data.pop(filepath, None)


def clean_youtube_or_rip_title(raw_name: str) -> str:
    return RE_WHITESPACE.sub(" ", RE_YT_NOISE.sub("", raw_name)).strip()


def extract_metadata(
    filepath: str,
    cache: MetadataCache | None = None,
    file_size: int | None = None,
    mtime_ns: int | None = None,
) -> dict:
    if file_size is None or mtime_ns is None:
        try:
            st = os.stat(filepath)
            file_size = st.st_size
            mtime_ns = st.st_mtime_ns
        except OSError:
            file_size = 0
            mtime_ns = 0

    if cache is not None:
        cached = cache.get(filepath, mtime_ns, file_size)
        if cached is not None:
            return cached

    filename = os.path.basename(filepath)
    name_no_ext, ext = os.path.splitext(filename)
    size_mb = round(file_size / (1024 * 1024), 2)

    title = clean_youtube_or_rip_title(name_no_ext)
    artist = "Unknown Artist"
    album = "Unknown Album"
    track_num = ""
    duration = 0.0

    match = RE_LEADING_TRACK.match(title)
    if match:
        track_num = match.group(1).zfill(2)
        title = match.group(2).strip()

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
                if getattr(audio, "info", None):
                    duration = float(getattr(audio.info, "length", 0.0) or 0.0)
        except Exception:
            pass
    else:
        if " - " in title:
            artist, title = (p.strip() for p in title.split(" - ", 1))
        parent_dir = os.path.basename(os.path.dirname(filepath))
        if parent_dir:
            album = parent_dir

    meta = {
        "track": track_num,
        "title": title,
        "artist": artist,
        "album": album,
        "format": ext.lstrip(".").upper(),
        "size_mb": size_mb,
        "duration": duration,
        "path": filepath,
    }

    if cache is not None:
        cache.set(filepath, mtime_ns, file_size, meta)
    return meta


def scan_directory(root_dir: str, cache: MetadataCache | None = None) -> dict[str, dict]:
    """Fast iterative os.scandir() walker with mtime/size metadata caching."""
    tracks: dict[str, dict] = {}
    to_parse: list[tuple[str, int, int]] = []

    stack = [root_dir]
    while stack:
        current_dir = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith(".") or name == "System Volume Information":
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            if name.startswith("._") or not name.lower().endswith(SUPPORTED_EXTS):
                                continue
                            st = entry.stat(follow_symlinks=False)
                            cached = cache.get(entry.path, st.st_mtime_ns, st.st_size) if cache else None
                            if cached is not None:
                                tracks[entry.path] = cached
                            else:
                                to_parse.append((entry.path, st.st_size, st.st_mtime_ns))
                    except OSError:
                        continue
        except OSError:
            continue

    if to_parse:
        max_workers = min(8, (os.cpu_count() or 2) * 2)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for meta in pool.map(
                lambda args: extract_metadata(args[0], cache, args[1], args[2]), to_parse
            ):
                tracks[meta["path"]] = meta
        if cache is not None:
            cache.save()

    return tracks


def detect_external_volumes() -> list[tuple[str, str]]:
    """Returns a list of (display_name, mount_path) for external drives / SD cards."""
    system = platform.system()
    volumes: list[tuple[str, str]] = []

    if system == "Darwin":
        vol_root = "/Volumes"
        if os.path.isdir(vol_root):
            try:
                for entry in sorted(os.scandir(vol_root), key=lambda e: e.name.lower()):
                    if entry.name.startswith("."):
                        continue
                    # Skip the root boot volume symlink (e.g., Macintosh HD -> /)
                    if entry.is_symlink() and os.path.realpath(entry.path) == "/":
                        continue
                    if entry.is_dir():
                        volumes.append((entry.name, entry.path))
            except OSError:
                pass
    elif system == "Linux":
        user = os.environ.get("USER", "")
        for base in (f"/media/{user}", f"/run/media/{user}", "/mnt"):
            if os.path.isdir(base):
                try:
                    for entry in sorted(os.scandir(base), key=lambda e: e.name.lower()):
                        if entry.is_dir() and not entry.name.startswith("."):
                            volumes.append((entry.name, entry.path))
                except OSError:
                    pass
    elif system == "Windows":
        import string
        for letter in string.ascii_uppercase:
            if letter in ("A", "B", "C"):
                continue
            drive = f"{letter}:\\"
            if os.path.isdir(drive):
                volumes.append((f"Drive {letter}:", drive))

    return volumes
