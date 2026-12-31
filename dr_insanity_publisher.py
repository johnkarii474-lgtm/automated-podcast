import json
import os
from pathlib import Path

from yt_dlp import YoutubeDL

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "acast"
CHANNEL_URL = "https://www.youtube.com/@DrInsanityCrime/videos"
HISTORY = Path(os.getenv("ACAST_HISTORY_PATH", str(ROOT / "dr_insanity_video_history.json")))


def load_history():
    if not HISTORY.exists():
        return {"video_ids": []}
    data = json.loads(HISTORY.read_text(encoding="utf-8"))
    return {"video_ids": list(dict.fromkeys(str(v) for v in data.get("video_ids", [])))}


def write_output(value):
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(f"new_video={value}\n")


def prepare():
    OUT.mkdir(parents=True, exist_ok=True)
    history = load_history()
    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "playlistend": 30,
        "ignoreerrors": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(CHANNEL_URL, download=False)
    entries = [entry for entry in (info or {}).get("entries", []) if entry and entry.get("id")]
    if not entries:
        raise RuntimeError("No public videos were found on the Dr Insanity Crime channel.")
    candidate = next((entry for entry in entries if str(entry["id"]) not in history["video_ids"]), None)
    if candidate is None:
        print("No unseen Dr Insanity videos found; nothing to publish.")
        write_output("false")
        return

    video_id = str(candidate["id"])
    video_url = candidate.get("url") or f"https://www.youtube.com/watch?v={video_id}"
    if not str(video_url).startswith("http"):
        video_url = f"https://www.youtube.com/watch?v={video_id}"

    audio_path = OUT / "episode.mp3"
    options = {
        "format": "bestaudio/best",
        "outtmpl": str(OUT / "dr_insanity_source.%(ext)s"),
        "noplaylist": True,
        "quiet": False,
        "no_warnings": False,
        "retries": 5,
        "fragment_retries": 5,
        "extractor_retries": 5,
        "socket_timeout": 30,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }],
    }
    with YoutubeDL(options) as ydl:
        full_info = ydl.extract_info(video_url, download=True)
    generated = OUT / "dr_insanity_source.mp3"
    if generated.exists():
        generated.replace(audio_path)
    elif not audio_path.exists():
        raise RuntimeError("yt-dlp completed but the expected MP3 was not created.")

    metadata = {
        "id": video_id,
        "title": (full_info or {}).get("title") or candidate.get("title") or f"Dr Insanity episode {video_id}",
        "url": video_url,
        "published": (full_info or {}).get("release_timestamp") or (full_info or {}).get("timestamp") or (full_info or {}).get("upload_date") or "",
        "description": (full_info or {}).get("description") or "",
        "source_channel": "Dr Insanity Crime",
    }
    (OUT / "episode.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared Dr Insanity episode: {metadata['title']}")
    print(f"Source video ID: {video_id}")
    write_output("true")


if __name__ == "__main__":
    prepare()
