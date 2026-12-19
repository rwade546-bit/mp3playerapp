# Fosi Audio DAP Neo — Library Manager v5.0

## Folder Structure
- `main.py` — Application entry point and Tkinter GUI
- `config.py` — Settings persistence (`~/.fosi_dap_config.json`), constants, and helpers
- `scanner.py` — Fast `os.scandir()` library scanner, persistent metadata cache (`~/.fosi_dap_cache.json`), and external drive auto-detection
- `tagger.py` — AcoustID + MusicBrainz lookup, Cover Art Archive embedding, file organizer, dry-run path calculation, and CSV import/export
- `player.py` — Audio playback engine (`python-vlc` if available, with automatic `pygame` fallback)
- `downloader.py` — YouTube MP3 batch downloader (`yt-dlp` + `ffmpeg`)

## Running the App
Open `main.py` with Python Launcher, or run from Terminal:

```bash
cd fosi_dap_manager
python3 main.py
```

## Optional Packages
```bash
pip install mutagen pyacoustid yt-dlp pygame send2trash imageio-ffmpeg
# Optional for broader lossless seeking support:
pip install python-vlc
```
