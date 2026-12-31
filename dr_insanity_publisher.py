import json
import mimetypes
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from yt_dlp import YoutubeDL

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "acast"
CHANNEL_URL = "https://www.youtube.com/@DrInsanityCrime/videos"
HISTORY = Path(os.getenv("ACAST_HISTORY_PATH", str(ROOT / "dr_insanity_video_history.json")))
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/125 Safari/537.36"
FALLBACK_INSTANCES = [
    "https://inv.nadeko.net",
    "https://yewtu.be",
    "https://invidious.nerdvpn.de",
    "https://invidious.privacyredirect.com",
    "https://iv.datura.network",
]


def load_history():
    if not HISTORY.exists():
        return {"video_ids": []}
    data = json.loads(HISTORY.read_text(encoding="utf-8"))
    return {"video_ids": list(dict.fromkeys(str(v) for v in data.get("video_ids", [])))}


def write_output(value):
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(f"new_video={value}\\n")


def get_invidious_instances():
    instances = []
    api = "https://api.invidious.io/instances.json?sort_by=health"
    try:
        request = urllib.request.Request(api, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.load(response)
        for item in data:
            domain, details = item[0], item[1]
            if details.get("type") == "https" and details.get("api"):
                instances.append("https://" + domain.rstrip("/"))
    except Exception as exc:
        print(f"Invidious instance directory unavailable; using known mirrors: {exc}")
    for instance in FALLBACK_INSTANCES:
        if instance not in instances:
            instances.append(instance)
    return instances[:12]


def download_from_mirror(video_id, audio_path):
    """Fetch the audio stream through public YouTube mirror frontends, without YouTube cookies."""
    errors = []
    for instance in get_invidious_instances():
        endpoint = f"{instance}/api/v1/videos/{urllib.parse.quote(video_id)}"
        try:
            request = urllib.request.Request(endpoint, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=25) as response:
                info = json.load(response)
            formats = info.get("adaptiveFormats") or []
            audio_formats = [
                item for item in formats
                if str(item.get("type", "")).lower().startswith("audio/")
                and item.get("url")
            ]
            audio_formats.sort(key=lambda item: int(item.get("bitrate") or 0), reverse=True)
            if not audio_formats:
                raise RuntimeError("mirror returned no direct audio stream")
            chosen = audio_formats[0]
            media_url = chosen["url"]
            ext = (chosen.get("container") or mimetypes.guess_extension(chosen.get("type", "").split(";")[0]) or "m4a").lstrip(".")
            source_path = OUT / f"dr_insanity_mirror_source.{ext}"
            media_request = urllib.request.Request(
                media_url,
                headers={"User-Agent": USER_AGENT, "Referer": instance + "/"},
            )
            with urllib.request.urlopen(media_request, timeout=60) as response, source_path.open("wb") as output:
                shutil.copyfileobj(response, output, length=1024 * 1024)
            if not source_path.exists() or source_path.stat().st_size < 1024:
                raise RuntimeError("mirror returned an empty or incomplete audio file")
            subprocess.run([
                "ffmpeg", "-y", "-i", str(source_path), "-vn", "-codec:a", "libmp3lame",
                "-b:a", "192k", str(audio_path)
            ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            source_path.unlink(missing_ok=True)
            print(f"Downloaded through alternate YouTube mirror: {instance}")
            return info
        except Exception as exc:
            errors.append(f"{instance}: {exc}")
            print(f"Mirror failed ({instance}): {exc}")
    raise RuntimeError("All alternate YouTube mirrors failed. " + " | ".join(errors[-6:]))


def prepare():
    OUT.mkdir(parents=True, exist_ok=True)
    history = load_history()
    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "ignoreerrors": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(CHANNEL_URL, download=False)
    entries = [entry for entry in (info or {}).get("entries", []) if entry and entry.get("id")]
    if not entries:
        raise RuntimeError("No public videos were found on the Dr Insanity Crime channel.")
    # Channel listings are normally newest-first. Sort the full catalogue oldest-first.
    # Each successful 12-hour run advances chronologically toward the newest upload.
    def upload_order(entry):
        value = entry.get("release_timestamp") or entry.get("timestamp")
        if value:
            try:
                return (0, int(value))
            except (TypeError, ValueError):
                pass
        date = str(entry.get("upload_date") or entry.get("release_date") or "")
        if len(date) == 8 and date.isdigit():
            return (0, int(date))
        return (1, str(entry.get("id", "")))

    entries.sort(key=upload_order)
    unseen = [entry for entry in entries if str(entry["id"]) not in history["video_ids"]]
    candidate = unseen[0] if unseen else None
    if candidate is None:
        print("No unseen Dr Insanity videos found; nothing to publish.")
        write_output("false")
        return

    video_id = str(candidate["id"])
    video_url = candidate.get("url") or f"https://www.youtube.com/watch?v={video_id}"
    if not str(video_url).startswith("http"):
        video_url = f"https://www.youtube.com/watch?v={video_id}"

    audio_path = OUT / "episode.mp3"
    metadata = None
    direct_options = {
        "format": "bestaudio/best",
        "outtmpl": str(OUT / "dr_insanity_source.%(ext)s"),
        "noplaylist": True,
        "quiet": False,
        "no_warnings": False,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }],
    }
    try:
        with YoutubeDL(direct_options) as ydl:
            metadata = ydl.extract_info(video_url, download=True)
        generated = OUT / "dr_insanity_source.mp3"
        if generated.exists():
            generated.replace(audio_path)
        elif not audio_path.exists():
            raise RuntimeError("yt-dlp did not create the expected MP3")
        print("Downloaded directly from YouTube.")
    except Exception as exc:
        print(f"Direct YouTube download unavailable; switching to mirror sources: {exc}")
        for stale in OUT.glob("dr_insanity_source*"):
            stale.unlink(missing_ok=True)
        metadata = download_from_mirror(video_id, audio_path)

    metadata = metadata or {}
    episode = {
        "id": video_id,
        "title": metadata.get("title") or candidate.get("title") or f"Dr Insanity episode {video_id}",
        "url": video_url,
        "published": metadata.get("release_timestamp") or metadata.get("timestamp") or metadata.get("upload_date") or "",
        "description": metadata.get("description") or candidate.get("description") or "",
        "source_channel": "Dr Insanity Crime",
    }
    (OUT / "episode.json").write_text(json.dumps(episode, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared oldest unseen Dr Insanity episode: {episode['title']}")
    print(f"Source video ID: {video_id}")
    write_output("true")


if __name__ == "__main__":
    prepare()
