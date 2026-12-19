""""MusicBrainz, AcoustID, Cover Art Archive, mutagen tagging, file organization & CSV."""

import base64
import csv
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from config import (
    HAS_ACOUSTID,
    HAS_MUTAGEN,
    MB_USER_AGENT,
    RE_ZERO_TRACK_PREFIX,
    format_artist_credit,
    sanitize_filename,
)
from scanner import MetadataCache

if HAS_ACOUSTID:
    import acoustid

if HAS_MUTAGEN:
    import mutagen
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import APIC, ID3, ID3NoHeaderError
    from mutagen.mp4 import MP4, MP4Cover
    from mutagen.oggvorbis import OggVorbis


class MusicBrainzClient:
    """Rate-limited MusicBrainz + Cover Art Archive client with art caching."""

    def __init__(self):
        self._last_request = 0.0
        self._lock = threading.Lock()
        self._art_cache: dict[str, tuple[bytes | None, str | None]] = {}
        self._album_art_cache: dict[tuple[str, str], tuple[bytes | None, str | None]] = {}

    def _get_json(self, url: str) -> dict:
        for attempt in range(3):
            with self._lock:
                elapsed = time.time() - self._last_request
                if elapsed < 1.2:
                    time.sleep(1.2 - elapsed)
                self._last_request = time.time()

            req = urllib.request.Request(
                url, headers={"User-Agent": MB_USER_AGENT, "Accept": "application/json"}
            )
            try:
                with urllib.request.urlopen(req, timeout=12) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code in (503, 429) and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise

    def fetch_recording_details(self, recording_id: str) -> list[dict]:
        if not recording_id:
            return []
        url = (
            f"https://musicbrainz.org/ws/2/recording/{urllib.parse.quote(recording_id)}"
            "?inc=releases+artists&fmt=json"
        )
        data = self._get_json(url)
        title = data.get("title", "")
        artist = format_artist_credit(data.get("artist-credit"))

        releases = data.get("releases", [])
        if not releases:
            return [{
                "source": "AcoustID + MusicBrainz",
                "track": "",
                "title": title,
                "artist": artist,
                "album": "",
                "release_id": "",
                "release_ids": [],
            }]

        release_ids = [r.get("id", "") for r in releases if r.get("id")]
        rows = []
        for rel in releases[:8]:
            album_title = rel.get("title", "")
            release_id = rel.get("id", "")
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
                "album": album_title,
                "release_id": release_id,
                "release_ids": release_ids,
            })
        return rows

    def search_text(self, query_text: str) -> list[dict]:
        encoded = urllib.parse.quote(query_text)
        url = f"https://musicbrainz.org/ws/2/recording/?query={encoded}&fmt=json&limit=5"
        data = self._get_json(url)
        rows = []
        for rec in data.get("recordings", [])[:5]:
            title = rec.get("title", "")
            artist = format_artist_credit(rec.get("artist-credit"))
            releases = rec.get("releases", [])
            release_ids = [r.get("id", "") for r in releases if r.get("id")]
            album = releases[0].get("title", "") if releases else ""
            release_id = releases[0].get("id", "") if releases else ""
            trk_num = ""
            if releases and releases[0].get("media"):
                for trk in releases[0]["media"][0].get("tracks", []):
                    if trk.get("title") == title and trk.get("number"):
                        pos = trk["number"]
                        trk_num = str(pos).zfill(2) if str(pos).isdigit() else str(pos)
                        break
            rows.append({
                "source": "MusicBrainz Text",
                "track": trk_num,
                "title": title,
                "artist": artist,
                "album": album,
                "release_id": release_id,
                "release_ids": release_ids,
            })
        return rows

    def search_release_ids(self, artist: str, album: str, limit: int = 8) -> list[str]:
        """Finds candidate MusicBrainz release IDs for an (artist, album) pair."""
        parts = []
        if artist and artist != "Unknown Artist":
            parts.append(f'artist:"{artist}"')
        if album and album != "Unknown Album":
            parts.append(f'release:"{album}"')
        if not parts:
            return []
        query = urllib.parse.quote(" AND ".join(parts))
        url = f"https://musicbrainz.org/ws/2/release/?query={query}&fmt=json&limit={limit}"
        try:
            data = self._get_json(url)
        except Exception:
            return []
        ids = []
        for rel in data.get("releases", []):
            rid = rel.get("id")
            if rid and rid not in ids:
                ids.append(rid)
        return ids

    def fetch_cover_art(self, release_id: str) -> tuple[bytes | None, str | None]:
        """Fetches front cover art from Cover Art Archive for a MusicBrainz release ID."""
        if not release_id:
            return None, None
        if release_id in self._art_cache:
            return self._art_cache[release_id]

        # First check CAA release JSON index if available, then direct front-500/front endpoints.
        candidate_urls = [
            f"https://coverartarchive.org/release/{urllib.parse.quote(release_id)}/front-500",
            f"https://coverartarchive.org/release/{urllib.parse.quote(release_id)}/front",
        ]
        for url in candidate_urls:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": MB_USER_AGENT, "Accept": "image/*"},
            )
            try:
                with urllib.request.urlopen(req, timeout=12) as resp:
                    img_bytes = resp.read()
                    content_type = (resp.headers.get_content_type() or "").lower()
                    if img_bytes and content_type.startswith("image/"):
                        self._art_cache[release_id] = (img_bytes, content_type)
                        return img_bytes, content_type
            except Exception:
                continue

        self._art_cache[release_id] = (None, None)
        return None, None

    def fetch_cover_art_comprehensive(
        self,
        release_ids: list[str] | None = None,
        artist: str = "",
        album: str = "",
    ) -> tuple[bytes | None, str | None]:
        """Tries all candidate release IDs, album cache, and release search fallback."""
        norm_key = (
            (artist or "").strip().lower(),
            (album or "").strip().lower(),
        )
        has_album_key = bool(norm_key[1] and norm_key[1] != "unknown album")
        if has_album_key and norm_key in self._album_art_cache:
            cached = self._album_art_cache[norm_key]
            if cached[0]:
                return cached

        ordered_ids: list[str] = []
        for rid in (release_ids or []):
            if rid and rid not in ordered_ids:
                ordered_ids.append(rid)

        for rid in ordered_ids:
            img_bytes, mime = self.fetch_cover_art(rid)
            if img_bytes:
                if has_album_key:
                    self._album_art_cache[norm_key] = (img_bytes, mime)
                return img_bytes, mime

        # Fallback: search MusicBrainz releases for this artist + album
        if has_album_key:
            fallback_ids = self.search_release_ids(artist, album)
            for rid in fallback_ids:
                if rid in ordered_ids:
                    continue
                img_bytes, mime = self.fetch_cover_art(rid)
                if img_bytes:
                    self._album_art_cache[norm_key] = (img_bytes, mime)
                    return img_bytes, mime
            self._album_art_cache[norm_key] = (None, None)

        return None, None


def resolve_track_candidates(
    filepath: str,
    meta: dict,
    api_key: str,
    use_fp: bool,
    mb_client: MusicBrainzClient,
) -> tuple[list[dict], str]:
    candidates: list[dict] = []
    status_note = ""
    fp_error = None

    query_parts = []
    if meta.get("artist") and meta["artist"] != "Unknown Artist":
        query_parts.append(meta["artist"])
    if meta.get("title"):
        query_parts.append(meta["title"])
    text_query = " ".join(query_parts).strip()

    if use_fp and HAS_ACOUSTID and api_key:
        try:
            duration, fingerprint = acoustid.fingerprint_file(filepath, force_fpcalc=True)
            raw_lookup = acoustid.lookup(api_key, fingerprint, duration)
            matches = sorted(acoustid.parse_lookup_result(raw_lookup), key=lambda m: m[0], reverse=True)

            seen_keys = set()
            all_release_ids: list[str] = []
            for score, rec_id, mb_title, mb_artist in matches[:4]:
                if score < 0.50:
                    continue
                try:
                    enriched = mb_client.fetch_recording_details(rec_id) or []
                except Exception:
                    enriched = []

                if not enriched:
                    enriched = [{
                        "source": f"AcoustID ({int(score * 100)}%)",
                        "track": "",
                        "title": mb_title or "",
                        "artist": mb_artist or "",
                        "album": "",
                        "release_id": "",
                        "release_ids": [],
                        "score": score,
                    }]
                else:
                    for item in enriched:
                        item["source"] = f"AcoustID {int(score * 100)}% + MB"
                        item["score"] = score
                        for rid in item.get("release_ids") or []:
                            if rid and rid not in all_release_ids:
                                all_release_ids.append(rid)

                for item in enriched:
                    dedup_key = (
                        (item.get("title") or "").lower(),
                        (item.get("artist") or "").lower(),
                        (item.get("album") or "").lower(),
                        (item.get("track") or "").lower(),
                    )
                    if dedup_key not in seen_keys:
                        seen_keys.add(dedup_key)
                        candidates.append(item)

            # Attach pooled release IDs so album art can fall back across releases
            for item in candidates:
                merged = list(dict.fromkeys((item.get("release_ids") or []) + all_release_ids))
                item["release_ids"] = merged
                if not item.get("release_id") and merged:
                    item["release_id"] = merged[0]

            if candidates:
                status_note = f"Found {len(candidates)} acoustic match(es)."
        except Exception as e:
            fp_error = e

    if not candidates and text_query:
        try:
            text_matches = mb_client.search_text(text_query) or []
            for item in text_matches:
                item.setdefault("score", 0.0)
            candidates.extend(text_matches)
            if candidates:
                status_note = (
                    f"Fingerprint fallback ({fp_error}) -> {len(candidates)} text match(es)."
                    if fp_error
                    else f"No acoustic match -> {len(candidates)} text match(es)."
                )
        except Exception as e:
            status_note = f"MusicBrainz error: {e}"
    elif not candidates and fp_error:
        status_note = f"Fingerprint error: {fp_error}"

    return candidates, status_note


def embed_cover_art(filepath: str, img_bytes: bytes, mime_type: str = "image/jpeg") -> bool:
    """Embeds front cover art into MP3, FLAC, M4A/MP4, or OGG Vorbis files."""
    if not HAS_MUTAGEN or not img_bytes:
        return False

    norm_mime = "image/png" if "png" in (mime_type or "").lower() else "image/jpeg"
    ext = os.path.splitext(filepath)[1].lower()
    try:
        if ext == ".mp3":
            try:
                tags = ID3(filepath)
            except ID3NoHeaderError:
                tags = ID3()
            tags.delall("APIC")
            tags.add(APIC(encoding=3, mime=norm_mime, type=3, desc="Cover", data=img_bytes))
            tags.save(filepath, v2_version=3)
            return True

        if ext == ".flac":
            audio = FLAC(filepath)
            audio.clear_pictures()
            pic = Picture()
            pic.type = 3
            pic.mime = norm_mime
            pic.desc = "Cover"
            pic.data = img_bytes
            audio.add_picture(pic)
            audio.save()
            return True

        if ext in (".m4a", ".mp4", ".alac"):
            audio = MP4(filepath)
            fmt = MP4Cover.FORMAT_PNG if norm_mime == "image/png" else MP4Cover.FORMAT_JPEG
            audio["covr"] = [MP4Cover(img_bytes, imageformat=fmt)]
            audio.save()
            return True

        if ext == ".ogg":
            audio = OggVorbis(filepath)
            pic = Picture()
            pic.type = 3
            pic.mime = norm_mime
            pic.desc = "Cover"
            pic.data = img_bytes
            audio["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
            audio.save()
            return True
    except Exception:
        return False

    return False


def cleanup_empty_parents(start_dir: str, stop_root: str) -> None:
    if not start_dir or not stop_root:
        return
    stop_root = os.path.abspath(stop_root)
    curr = os.path.abspath(start_dir)
    while curr != stop_root and curr.startswith(stop_root + os.sep):
        try:
            if os.path.isdir(curr) and not os.listdir(curr):
                os.rmdir(curr)
                curr = os.path.dirname(curr)
            else:
                break
        except OSError:
            break


def compute_target_path(
    old_path: str,
    meta: dict,
    naming_pattern: str,
    main_root: str,
    subfolder_root: str,
    rename_file: bool = True,
    move_to_subfolders: bool = True,
) -> str:
    """Pure path computation used by both Dry-Run Preview and actual move/rename."""
    title_val = str(meta.get("title") or os.path.splitext(os.path.basename(old_path))[0]).strip()
    artist_val = str(meta.get("artist") or "Unknown Artist").strip()
    album_val = str(meta.get("album") or "Unknown Album").strip()
    track_val = str(meta.get("track") or "").strip()

    ext = os.path.splitext(old_path)[1]
    if rename_file:
        pattern = (naming_pattern or "{track} - {title}").strip()
        try:
            formatted = pattern.format(
                track=track_val or "00",
                title=title_val,
                artist=artist_val,
                album=album_val,
            )
        except (KeyError, ValueError):
            formatted = title_val
        formatted = RE_ZERO_TRACK_PREFIX.sub("", formatted).lstrip(" -–—").strip()
        target_filename = sanitize_filename(formatted or title_val) + ext
    else:
        target_filename = os.path.basename(old_path)

    if move_to_subfolders and main_root and os.path.isdir(main_root):
        sub_root = sanitize_filename(subfolder_root.strip()) if subfolder_root and subfolder_root.strip() else ""
        artist_dir = sanitize_filename(artist_val or "Unknown Artist")
        album_dir = sanitize_filename(album_val or "Unknown Album")
        parts = [p for p in (main_root, sub_root, artist_dir, album_dir) if p]
        target_dir = os.path.join(*parts)
    else:
        target_dir = os.path.dirname(old_path)

    return os.path.join(target_dir, target_filename)


def apply_metadata_and_move(
    old_path: str,
    meta: dict,
    naming_pattern: str,
    main_root: str,
    subfolder_root: str,
    rename_file: bool = True,
    move_to_subfolders: bool = True,
    cover_art: tuple[bytes | None, str | None] | None = None,
    cache: MetadataCache | None = None,
) -> str:
    title_val = str(meta.get("title") or os.path.splitext(os.path.basename(old_path))[0]).strip()
    artist_val = str(meta.get("artist") or "Unknown Artist").strip()
    album_val = str(meta.get("album") or "Unknown Album").strip()
    track_val = str(meta.get("track") or "").strip()

    # 1. Write embedded audio tags
    if HAS_MUTAGEN:
        try:
            audio = mutagen.File(old_path, easy=True)
            if audio is not None:
                if audio.tags is None:
                    audio.add_tags()
                audio["title"] = [title_val]
                audio["artist"] = [artist_val]
                audio["album"] = [album_val]
                if track_val:
                    audio["tracknumber"] = [track_val]
                audio.save()
        except Exception:
            pass

        if cover_art and cover_art[0]:
            embed_cover_art(old_path, cover_art[0], cover_art[1] or "image/jpeg")

    # 2. Compute target path & ensure directory exists
    new_path = compute_target_path(
        old_path, meta, naming_pattern, main_root, subfolder_root, rename_file, move_to_subfolders
    )
    target_dir = os.path.dirname(new_path)
    target_filename = os.path.basename(new_path)
    os.makedirs(target_dir, exist_ok=True)

    # 3. Move/rename if path changed
    if os.path.abspath(new_path) != os.path.abspath(old_path):
        if os.path.exists(new_path):
            base, extension = os.path.splitext(target_filename)
            counter = 1
            while os.path.exists(new_path):
                new_path = os.path.join(target_dir, f"{base} ({counter}){extension}")
                counter += 1
        old_dir = os.path.dirname(old_path)
        shutil.move(old_path, new_path)
        if move_to_subfolders and main_root and os.path.isdir(main_root):
            cleanup_empty_parents(old_dir, main_root)

        if cache is not None:
            cache.pop(old_path)
        return new_path

    if cache is not None:
        cache.pop(old_path)
    return old_path


def export_csv(save_path: str, pc_tracks: dict[str, dict]) -> None:
    with open(save_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["filename", "track", "title", "artist", "album"])
        for path, meta in pc_tracks.items():
            writer.writerow([os.path.basename(path), meta["track"], meta["title"], meta["artist"], meta["album"]])


def import_csv(csv_path: str, pc_tracks: dict[str, dict]) -> int:
    filename_map = {os.path.basename(p).lower(): p for p in pc_tracks}
    matched = 0
    with open(csv_path, "r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            fname = (row.get("filename") or "").strip().lower()
            if fname in filename_map:
                meta = pc_tracks[filename_map[fname]]
                for field in ("title", "artist", "album"):
                    if row.get(field):
                        meta[field] = row[field].strip()
                if row.get("track"):
                    meta["track"] = row["track"].strip().zfill(2)
                matched += 1
    return matched