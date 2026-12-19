"""Built-in audio player engine with optional python-vlc backend and pygame fallback."""

import os
import time

from config import HAS_MUTAGEN

if HAS_MUTAGEN:
    import mutagen


class AudioPlayer:
    """Unified audio playback engine supporting volume, seek, pause/resume, and auto-advance."""

    def __init__(self, initial_volume: float = 0.85):
        self.backend_name = "None"
        self.ready = False
        self._vlc = None
        self._vlc_instance = None
        self._vlc_player = None
        self._pygame = None

        self.playing_path: str | None = None
        self.paused = False
        self.duration_sec = 0.0
        self.auto_advance_armed = False
        self._volume = max(0.0, min(1.0, float(initial_volume)))

        # pygame time tracking
        self._offset_sec = 0.0
        self._play_anchor: float | None = None
        self._paused_elapsed = 0.0

        self._init_backend()

    def _init_backend(self) -> None:
        # Prefer python-vlc if both module and libVLC are available
        try:
            import vlc
            inst = vlc.Instance("--no-video", "--quiet")
            if inst is not None:
                player = inst.media_player_new()
                if player is not None:
                    self._vlc = vlc
                    self._vlc_instance = inst
                    self._vlc_player = player
                    self._vlc_player.audio_set_volume(int(self._volume * 100))
                    self.backend_name = "VLC"
                    self.ready = True
                    return
        except Exception:
            pass

        # Fallback to pygame.mixer
        try:
            import pygame
            pygame.mixer.init()
            pygame.mixer.music.set_volume(self._volume)
            self._pygame = pygame
            self.backend_name = "pygame"
            self.ready = True
        except Exception:
            self.backend_name = "None"
            self.ready = False

    def get_audio_duration(self, filepath: str, cached_duration: float = 0.0) -> float:
        if cached_duration and cached_duration > 0:
            return float(cached_duration)
        if HAS_MUTAGEN:
            try:
                audio = mutagen.File(filepath)
                if audio is not None and getattr(audio, "info", None):
                    length = getattr(audio.info, "length", 0.0)
                    if length and length > 0:
                        return float(length)
            except Exception:
                pass
        if self._pygame is not None:
            try:
                snd = self._pygame.mixer.Sound(filepath)
                length = snd.get_length()
                if length and length > 0:
                    return float(length)
            except Exception:
                pass
        return 0.0

    def play(self, filepath: str, start_sec: float = 0.0, cached_duration: float = 0.0) -> None:
        if not self.ready:
            raise RuntimeError("No audio backend available (install pygame or python-vlc).")

        duration = self.get_audio_duration(filepath, cached_duration)
        clamped_start = (
            max(0.0, min(start_sec, max(0.0, duration - 0.25)))
            if duration > 0
            else max(0.0, start_sec)
        )

        if self.backend_name == "VLC":
            media = self._vlc_instance.media_new(filepath)
            self._vlc_player.set_media(media)
            self._vlc_player.play()
            self._vlc_player.audio_set_volume(int(self._volume * 100))
            if clamped_start > 0:
                self._vlc_player.set_time(int(clamped_start * 1000))
        else:
            self._pygame.mixer.music.load(filepath)
            self._pygame.mixer.music.set_volume(self._volume)
            try:
                self._pygame.mixer.music.play(start=clamped_start)
            except TypeError:
                self._pygame.mixer.music.play()
                if clamped_start > 0:
                    try:
                        self._pygame.mixer.music.set_pos(clamped_start)
                    except Exception:
                        pass

        self.playing_path = filepath
        self.duration_sec = duration
        self._offset_sec = clamped_start
        self._play_anchor = time.monotonic()
        self.paused = False
        self._paused_elapsed = 0.0
        self.auto_advance_armed = True

    def pause(self) -> None:
        if not self.ready or not self.playing_path or self.paused:
            return
        self._paused_elapsed = self.get_elapsed()
        if self.backend_name == "VLC":
            self._vlc_player.set_pause(1)
        else:
            self._pygame.mixer.music.pause()
        self.paused = True
        self.auto_advance_armed = False
        self._play_anchor = None

    def resume(self) -> None:
        if not self.ready or not self.playing_path or not self.paused:
            return
        if self.backend_name == "VLC":
            self._vlc_player.set_pause(0)
        else:
            self._pygame.mixer.music.unpause()
        self._offset_sec = self._paused_elapsed
        self._play_anchor = time.monotonic()
        self.paused = False
        self.auto_advance_armed = True

    def stop(self) -> None:
        self.auto_advance_armed = False
        if self.ready:
            try:
                if self.backend_name == "VLC":
                    self._vlc_player.stop()
                else:
                    self._pygame.mixer.music.stop()
            except Exception:
                pass
        self.paused = False
        self.playing_path = None
        self.duration_sec = 0.0
        self._offset_sec = 0.0
        self._play_anchor = None
        self._paused_elapsed = 0.0

    def stop_if_playing(self, filepath: str) -> bool:
        if self.playing_path and os.path.abspath(self.playing_path) == os.path.abspath(filepath):
            self.stop()
            return True
        return False

    def seek(self, target_sec: float) -> None:
        if not self.ready or not self.playing_path:
            return
        was_paused = self.paused
        if self.backend_name == "VLC":
            clamped = max(0.0, min(target_sec, self.duration_sec or target_sec))
            self._vlc_player.set_time(int(clamped * 1000))
            self._offset_sec = clamped
            self._paused_elapsed = clamped
            self._play_anchor = None if was_paused else time.monotonic()
        else:
            self.play(self.playing_path, start_sec=target_sec, cached_duration=self.duration_sec)
            if was_paused:
                self.pause()

    def set_volume(self, level: float) -> None:
        self._volume = max(0.0, min(1.0, float(level)))
        if not self.ready:
            return
        try:
            if self.backend_name == "VLC":
                self._vlc_player.audio_set_volume(int(self._volume * 100))
            else:
                self._pygame.mixer.music.set_volume(self._volume)
        except Exception:
            pass

    def get_elapsed(self) -> float:
        if not self.playing_path:
            return 0.0
        if self.backend_name == "VLC":
            ms = self._vlc_player.get_time()
            if ms >= 0:
                if self.duration_sec <= 0:
                    length_ms = self._vlc_player.get_length()
                    if length_ms > 0:
                        self.duration_sec = length_ms / 1000.0
                return min(ms / 1000.0, self.duration_sec) if self.duration_sec > 0 else ms / 1000.0

        if self.paused:
            elapsed = self._paused_elapsed
        elif self._play_anchor is not None:
            elapsed = self._offset_sec + max(0.0, time.monotonic() - self._play_anchor)
        else:
            elapsed = self._offset_sec

        if self.duration_sec > 0:
            return min(elapsed, self.duration_sec)
        return max(0.0, elapsed)

    def has_finished(self) -> bool:
        """Returns True when an active, unpaused track has reached the end."""
        if not self.ready or not self.playing_path or self.paused:
            return False
        if self.backend_name == "VLC":
            state = self._vlc_player.get_state()
            return state in (self._vlc.State.Ended, self._vlc.State.Error)
        return not self._pygame.mixer.music.get_busy()

    @staticmethod
    def format_mm_ss(seconds: float) -> str:
        sec = max(0, int(seconds or 0))
        mins, rem = divmod(sec, 60)
        return f"{mins:02d}:{rem:02d}"
