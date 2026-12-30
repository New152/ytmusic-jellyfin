#!/usr/bin/env python3
"""Mirror a YouTube Music account library into the local Jellyfin music library.

Two modes:
  * Authenticated (recommended): set a ytmusicapi headers file (YT_HEADERS_FILE or
    /config/ytmusic_headers.txt or /etc/secrets/ytmusic_headers.txt). The script then
    mirrors the Liked Music playlist, every library playlist and all library songs.
  * Anonymous fallback: public playlists listed in YT_PLAYLISTS are mirrored.
"""

import json
import os
import re
import time
import unicodedata
from pathlib import Path

import requests
from mutagen import File as MutagenFile
from yt_dlp import YoutubeDL
from ytmusicapi import YTMusic

MUSIC_DIR = Path(os.environ.get("MUSIC_DIR", "/music"))
STATE_FILE = Path(os.environ.get("STATE_FILE", "/config/yt-sync-state.json"))
JELLYFIN_URL = os.environ.get("JELLYFIN_URL", "http://127.0.0.1:8096").rstrip("/")
JELLYFIN_USER = os.environ.get("JELLYFIN_USERNAME", "")
JELLYFIN_PASS = os.environ.get("JELLYFIN_PASSWORD", "")
SYNC_INTERVAL = int(os.environ.get("SYNC_INTERVAL", "3600"))
INITIAL_DELAY = int(os.environ.get("INITIAL_DELAY", "120"))
MAX_TRACKS = int(os.environ.get("MAX_TRACKS_PER_PLAYLIST", "200"))
COOKIES = os.environ.get("YTDLP_COOKIES", "")
HEADER_CANDIDATES = [
    os.environ.get("YT_HEADERS_FILE", ""),
    "/etc/secrets/ytmusic_headers.txt",
    "/config/ytmusic_headers.txt",
]
MIRROR_LIKED = os.environ.get("YT_MIRROR_LIKED", "1") == "1"
MIRROR_LIBRARY = os.environ.get("YT_MIRROR_LIBRARY", "1") == "1"
MIRROR_PLAYLISTS = os.environ.get("YT_MIRROR_PLAYLISTS", "1") == "1"


def log(message):
    print(f"[sync] {message}", flush=True)


def find_headers_file():
    for candidate in HEADER_CANDIDATES:
        if candidate and Path(candidate).is_file() and Path(candidate).stat().st_size > 0:
            return candidate
    return None


def parse_playlists(raw):
    ids = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        match = re.search(r"list=([A-Za-z0-9_-]+)", part)
        ids.append(match.group(1) if match else part)
    return ids


def safe_name(name):
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", ascii_name).strip(" .")
    return cleaned[:120] or "unknown"


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return {}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def tag_file(path, title, artists, album, track_no):
    try:
        audio = MutagenFile(path, easy=True)
        if audio is None:
            return
        audio["title"] = [title]
        audio["artist"] = [artists]
        if album:
            audio["album"] = [album]
        if track_no:
            audio["tracknumber"] = [str(track_no)]
        audio.save()
    except Exception as exc:
        log(f"tag failed for {path.name}: {exc}")


def ydl_options():
    opts = {
        "format": "bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "socket_timeout": 20,
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
            {"key": "FFmpegMetadata"},
        ],
    }
    if COOKIES and Path(COOKIES).is_file():
        opts["cookiefile"] = COOKIES
    return opts


def download_track(base_opts, video_id, title, artists, album, track_no, dest_dir):
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = dict(base_opts, outtmpl=str(dest_dir / f"{video_id}.%(ext)s"))
    with YoutubeDL(opts) as ydl:
        ydl.extract_info(f"https://music.youtube.com/watch?v={video_id}", download=True)

    candidates = sorted(dest_dir.glob(f"{video_id}.*"))
    if not candidates:
        raise RuntimeError("yt-dlp produced no file")
    src = candidates[0]
    final = dest_dir / f"{safe_name(f'{artists} - {title}')}{src.suffix}"
    if final.exists() and final != src:
        final.unlink()
    src.replace(final)
    tag_file(final, title, artists, album, track_no)
    return final


def jellyfin_headers(token=None):
    headers = {
        "Authorization": 'MediaBrowser Client="yt-sync", Device="sync", DeviceId="yt-sync", Version="1.0"'
    }
    if token:
        headers["X-Emby-Token"] = token
    return headers


def ensure_library(token):
    try:
        response = requests.get(
            f"{JELLYFIN_URL}/Library/VirtualFolders",
            headers=jellyfin_headers(token),
            timeout=15,
        )
        folders = response.json() if response.ok else []
        if any(folder.get("CollectionType") == "music" for folder in folders):
            return
        requests.post(
            f"{JELLYFIN_URL}/Library/VirtualFolders",
            params=[
                ("name", "Music"),
                ("collectionType", "music"),
                ("paths", MUSIC_DIR.as_posix()),
                ("refreshLibrary", "true"),
            ],
            headers=jellyfin_headers(token),
            timeout=20,
        )
        log(f"created Jellyfin Music library at {MUSIC_DIR.as_posix()}")
    except Exception as exc:
        log(f"Jellyfin library setup failed: {exc}")


def refresh_jellyfin():
    if not JELLYFIN_USER or not JELLYFIN_PASS:
        return
    try:
        auth = requests.post(
            f"{JELLYFIN_URL}/Users/AuthenticateByName",
            json={"Username": JELLYFIN_USER, "Pw": JELLYFIN_PASS},
            headers=jellyfin_headers(),
            timeout=15,
        )
        auth.raise_for_status()
        token = auth.json()["AccessToken"]
        ensure_library(token)
        requests.post(
            f"{JELLYFIN_URL}/Library/Refresh",
            headers=jellyfin_headers(token),
            timeout=15,
        )
        log("requested Jellyfin library refresh")
    except Exception as exc:
        log(f"Jellyfin refresh failed: {exc}")


def mirror_tracks(state, base_opts, playlist_name, tracks):
    playlist_dir = MUSIC_DIR / safe_name(playlist_name)
    downloaded = 0
    for index, track in enumerate(tracks, start=1):
        video_id = track.get("videoId")
        if not video_id:
            continue
        known = state.get(video_id)
        if known and (MUSIC_DIR / known).exists():
            continue

        title = track.get("title") or video_id
        artists = ", ".join(
            artist["name"] for artist in (track.get("artists") or []) if artist.get("name")
        ) or "Unknown Artist"
        album_data = track.get("album")
        album = album_data.get("name") if isinstance(album_data, dict) else None
        track_no = track.get("trackNumber") or index

        try:
            path = download_track(base_opts, video_id, title, artists, album, track_no, playlist_dir)
        except Exception as exc:
            log(f"skip {video_id} ({title}): {exc}")
            continue

        state[video_id] = str(path.relative_to(MUSIC_DIR))
        save_state(state)
        downloaded += 1
        log(f"downloaded {artists} - {title}")

    return downloaded


def sync_account(yt, state, base_opts):
    """Authenticated mode: Liked Music + library playlists + library songs."""
    total = 0

    if MIRROR_LIKED:
        try:
            liked = yt.get_liked_songs(limit=MAX_TRACKS)
            tracks = liked.get("tracks", []) if isinstance(liked, dict) else []
            log(f"liked music: {len(tracks)} track(s)")
            total += mirror_tracks(state, base_opts, "Liked Music", tracks)
        except Exception as exc:
            log(f"liked music failed: {exc}")

    if MIRROR_PLAYLISTS:
        try:
            playlists = yt.get_library_playlists(limit=50)
        except Exception as exc:
            log(f"library playlists failed: {exc}")
            playlists = []
        for entry in playlists:
            playlist_id = entry.get("playlistId")
            if not playlist_id:
                continue
            title = entry.get("title") or playlist_id
            try:
                playlist = yt.get_playlist(playlist_id, limit=MAX_TRACKS)
            except Exception as exc:
                log(f"playlist '{title}': {exc}")
                continue
            tracks = playlist.get("tracks") or []
            log(f"playlist '{title}': {len(tracks)} track(s)")
            total += mirror_tracks(state, base_opts, title, tracks)

    if MIRROR_LIBRARY:
        try:
            songs = yt.get_library_songs(limit=MAX_TRACKS)
            log(f"library songs: {len(songs)} track(s)")
            total += mirror_tracks(state, base_opts, "Library Songs", songs)
        except Exception as exc:
            log(f"library songs failed: {exc}")

    return total


def sync_public_playlists(yt, state, base_opts):
    playlist_ids = parse_playlists(os.environ.get("YT_PLAYLISTS", ""))
    if not playlist_ids:
        return 0

    total = 0
    for playlist_id in playlist_ids:
        try:
            playlist = yt.get_playlist(playlist_id, limit=MAX_TRACKS)
        except Exception as exc:
            log(f"playlist {playlist_id}: {exc}")
            continue
        playlist_name = playlist.get("title") or playlist_id
        tracks = playlist.get("tracks") or []
        log(f"playlist '{playlist_name}': {len(tracks)} track(s)")
        total += mirror_tracks(state, base_opts, playlist_name, tracks)
    return total


def main():
    MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    if INITIAL_DELAY > 0:
        time.sleep(INITIAL_DELAY)

    headers_file = find_headers_file()
    if headers_file:
        log(f"authenticated mode with headers file: {headers_file}")
        yt = YTMusic(headers_file)
    else:
        log("no headers file found — anonymous mode (public YT_PLAYLISTS only)")
        yt = YTMusic()

    headers_broken = False
    while True:
        try:
            state = load_state()
            base_opts = ydl_options()
            count = 0

            if headers_file and not headers_broken:
                try:
                    count += sync_account(yt, state, base_opts)
                except Exception as exc:
                    message = str(exc)
                    log(f"account sync failed: {message}")
                    if "401" in message or "403" in message or "auth" in message.lower():
                        headers_broken = True
                        log("headers look expired — falling back to public playlists; update the headers file and restart")

            if not headers_file or headers_broken:
                if not parse_playlists(os.environ.get("YT_PLAYLISTS", "")):
                    log("YT_PLAYLISTS is empty — nothing to mirror")
                else:
                    count += sync_public_playlists(yt, state, base_opts)

            if count:
                log(f"{count} new track(s) added")
            refresh_jellyfin()
        except Exception as exc:
            log(f"sync crashed: {exc}")
        time.sleep(SYNC_INTERVAL)


if __name__ == "__main__":
    main()
