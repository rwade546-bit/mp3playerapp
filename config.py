"""Configuration, constants, optional dependency flags, and persistence."""

import json
import os
import re

# Optional dependencies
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

try:
    from send2trash import send2trash
    HAS_SEND2TRASH = True
except ImportError:
    HAS_SEND2TRASH = False

SUPPORTED_EXTS = (
    ".mp3", ".flac", ".wav", ".aac", ".m4a",
    ".ogg", ".wma", ".alac", ".ape", ".dsf",
)

MB_USER_AGENT = "FosiDAPManager/5.0 (https://github.com/rwade546-bit/mp3playerapp)"
CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".fosi_dap_config.json")
CACHE_FILE = os.path.join(os.path.expanduser("~"), ".fosi_dap_cache.json")

# Pre-compiled regexes for faster scanning & batch operations
RE_YT_NOISE = re.compile(
    r"[\(\[\{](official\s*(video|audio|music\s*video)|lyrics?|hd|4k|hq)[\)\]\}]",
    re.IGNORECASE,
)
RE_WHITESPACE = re.compile(r"\s+")
RE_LEADING_TRACK = re.compile(r"^(\d{1,2})\s*[-._]\s*(.+)$")
RE_ZERO_TRACK_PREFIX = re.compile(r"^00\s*-\s*")
RE_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*]')

DEFAULT_CONFIG = {
    "pc_library_path": os.path.expanduser("~/Music"),
    "dap_mount_path": "Not Connected",
    "acoustid_api_key": "",
    "use_fingerprint": True,
    "embed_cover_art": True,
    "pc_subfolder_root": "Albums",
    "organize_pc_folders": True,
    "rename_on_save": True,
    "organize_dap_folders": True,
    "naming_pattern": "{track} - {title}",
    "player_continue_playing": True,
    "player_volume": 0.85,
    "yt_output_dir": os.path.expanduser("~/Music"),
    "yt_bitrate": "320",
    "yt_allow_playlist": False,
    "yt_normalize_loudness": False,
    "yt_auto_refresh": True,
    "yt_cookie_browser": "chrome",
}


def sanitize_filename(name: str) -> str:
    return RE_INVALID_FILENAME.sub("_", str(name or "")).strip() or "Unknown"


def format_artist_credit(artist_credit) -> str:
    return "".join(
        part.get("name", "") if isinstance(part, dict) else str(part)
        for part in (artist_credit or [])
    )


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        if os.path.isfile(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                cfg.update(saved)
    except Exception:
        pass

    # Fallback to environment variable if config has no AcoustID key
    if not cfg.get("acoustid_api_key"):
        cfg["acoustid_api_key"] = os.environ.get("ACOUSTID_API_KEY", "")
    return cfg


def save_config(cfg: dict) -> None:
    try:
        tmp_path = CONFIG_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp_path, CONFIG_FILE)
    except Exception:
        pass
