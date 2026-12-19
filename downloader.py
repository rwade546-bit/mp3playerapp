"""Background YouTube MP3 batch downloader powered by yt-dlp."""

import os
import threading

from config import HAS_IMAGEIO_FFMPEG, HAS_YTDLP

if HAS_YTDLP:
    import yt_dlp

if HAS_IMAGEIO_FFMPEG:
    import imageio_ffmpeg


class YouTubeBatchDownloader:
    """Runs yt-dlp audio extraction in a daemon thread with cancellation support."""

    def __init__(self, on_log, on_status, on_complete):
        self.on_log = on_log
        self.on_status = on_status
        self.on_complete = on_complete
        self.running = False
        self._cancel_requested = False

    def start(self, cfg: dict) -> bool:
        if self.running or not HAS_YTDLP:
            return False
        self.running = True
        self._cancel_requested = False
        threading.Thread(target=self._worker, args=(cfg,), daemon=True).start()
        return True

    def cancel(self) -> None:
        if self.running:
            self._cancel_requested = True

    def _worker(self, cfg: dict) -> None:
        class UserCancelledBatch(BaseException):
            pass

        downloader = self

        class YtLogger:
            def debug(self, msg):
                if downloader._cancel_requested:
                    raise UserCancelledBatch()
                if msg.startswith(("[download]", "[ExtractAudio]")):
                    downloader.on_log(msg)

            def warning(self, msg):
                if downloader._cancel_requested:
                    raise UserCancelledBatch()
                downloader.on_log(f"WARNING: {msg}")

            def error(self, msg):
                downloader.on_log(f"ERROR: {msg}")

        def progress_hook(d):
            if self._cancel_requested:
                raise UserCancelledBatch()
            if d.get("status") == "finished":
                fname = os.path.basename(d.get("filename", ""))
                self.on_status(f"Converting to MP3: {fname}")

        if cfg["allow_playlist"]:
            outtmpl = os.path.join(
                cfg["out_dir"],
                "%(playlist_title,Singles)s",
                "%(playlist_index&{:02d} - |)s%(title)s.%(ext)s",
            )
        else:
            outtmpl = os.path.join(cfg["out_dir"], "Singles", "%(title)s.%(ext)s")

        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": outtmpl,
            "noplaylist": not cfg["allow_playlist"],
            "ignoreerrors": True,
            "sleep_interval_requests": 1,
            "sleep_interval": 1,
            "max_sleep_interval": 6,
            "logger": YtLogger(),
            "progress_hooks": [progress_hook],
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": cfg["bitrate"]},
                {"key": "FFmpegMetadata"},
            ],
        }

        if cfg.get("normalize_loudness"):
            ydl_opts["postprocessor_args"] = {"ExtractAudio": ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"]}

        browser = (cfg.get("cookie_browser") or "").strip().lower()
        if browser and browser != "none":
            ydl_opts["cookiesfrombrowser"] = (browser,)

        if HAS_IMAGEIO_FFMPEG:
            try:
                ydl_opts["ffmpeg_location"] = imageio_ffmpeg.get_ffmpeg_exe()
            except Exception as e:
                self.on_log(f"WARNING: imageio_ffmpeg lookup failed: {e}")

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download(cfg["urls"])
        except UserCancelledBatch:
            self.on_log("Batch cancelled by user.")
        except Exception as e:
            self.on_log(f"Batch stopped: {e}")
        finally:
            self.running = False
            self.on_complete()
