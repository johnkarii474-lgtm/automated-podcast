"""FRONTLINE PBS audio-feed to Acast.

Reads FRONTLINE's official PBS Film Audio Track RSS feed, selects the single
oldest unpublished full-length documentary audio track, downloads its public
enclosure, converts it to MP3, and publishes it to Acast.

This uses PBS's own podcast feed rather than YouTube or the retired PBS
season-list endpoint. It does not use cookies, CAPTCHA workarounds, or DRM
circumvention.
"""
import email.utils
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

import acast_video_publisher as acast

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "frontline-acast"
HISTORY = ROOT / "frontline_video_history.json"
SHOW_URL = "https://open.acast.com/networks/68d25b71325b3a0ac83f88c4/shows/6b0a4f7702fe9422bfcd0bad"
PBS_FEED_URL = "https://feeds.feedburner.com/FrontlineAudiocastPbs"
MAX_DISCOVERY_CANDIDATES = 250
MAX_EPISODES_PER_RUN = 1
MIN_DOCUMENTARY_SECONDS = 30 * 60
MAX_AUDIO_BYTES = 1024 * 1024 * 1024


def setup_acast_paths():
    acast.OUT = OUT
    acast.HISTORY = HISTORY


def write_output(values):
    output = os.getenv("GITHUB_OUTPUT")
    if not output:
        return
    with open(output, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def parse_date(value):
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = email.utils.parsedate_to_datetime(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_duration(value):
    if value is None:
        return 0
    text = str(value).strip()
    if not text:
        return 0
    try:
        if ":" in text:
            parts = [int(part) for part in text.split(":")]
            seconds = 0
            for part in parts:
                seconds = seconds * 60 + part
            return seconds
        return int(float(text))
    except (TypeError, ValueError):
        return 0


def clean_description(value):
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]*>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def child_text(item, local_name):
    for child in item.iter():
        if child.tag.rsplit("}", 1)[-1].lower() == local_name.lower():
            return (child.text or "").strip()
    return ""


def find_enclosure(item):
    for child in item.iter():
        local_name = child.tag.rsplit("}", 1)[-1].lower()
        if local_name in {"enclosure", "content"}:
            media_url = child.attrib.get("url") or child.attrib.get("href")
            media_type = child.attrib.get("type", "").lower()
            medium = child.attrib.get("medium", "").lower()
            if media_url and (not media_type or media_type.startswith("audio/") or medium == "audio"):
                return media_url.strip()
    return ""


def discover_catalogue():
    request = Request(
        PBS_FEED_URL,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; FrontlinePBSAudioAcast/1.0)",
            "Accept": "application/rss+xml,application/xml,text/xml,*/*;q=0.8",
            "Cache-Control": "no-cache",
        },
    )
    last_error = None
    payload = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=60) as response:
                payload = response.read()
            break
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    if payload is None:
        raise RuntimeError(f"Could not read the official PBS FRONTLINE audio feed: {last_error}")

    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise RuntimeError(f"PBS FRONTLINE audio feed was not valid RSS/XML: {exc}") from exc

    entries = root.findall(".//item")
    if not entries:
        entries = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1].lower() == "entry"]
    episodes = []
    seen_ids = set()

    for item in entries:
        title = child_text(item, "title")
        guid = child_text(item, "guid") or child_text(item, "id")
        published = parse_date(child_text(item, "pubDate") or child_text(item, "published") or child_text(item, "updated"))
        audio_url = find_enclosure(item)
        duration = parse_duration(child_text(item, "duration"))
        if not title or not published or not audio_url:
            continue
        if duration and duration < MIN_DOCUMENTARY_SECONDS:
            continue

        link = child_text(item, "link")
        stable_id = guid or audio_url
        if stable_id in seen_ids:
            continue
        seen_ids.add(stable_id)

        description = clean_description(
            child_text(item, "encoded") or child_text(item, "description") or child_text(item, "summary")
        )
        thumbnail = ""
        for node in item.iter():
            local_name = node.tag.rsplit("}", 1)[-1].lower()
            if local_name in {"image", "thumbnail"}:
                thumbnail = node.attrib.get("href") or node.attrib.get("url") or ""
                if thumbnail:
                    break

        episodes.append({
            "id": stable_id,
            "title": title,
            "url": link or audio_url,
            "audio_url": audio_url,
            "published": published.isoformat(),
            "duration": duration,
            "description": description or "Official FRONTLINE documentary audio track from PBS.",
            "thumbnail": thumbnail,
        })

    if not episodes:
        raise RuntimeError(
            "PBS's FRONTLINE audio feed returned no full-length episodes with dates and audio enclosures."
        )

    episodes.sort(key=lambda item: (item["published"], item["title"].casefold()))
    print(f"Official PBS FRONTLINE audio feed: {len(episodes)} full-length episode(s).")
    print("Oldest available candidates:")
    for item in episodes[:10]:
        print(f"  {item['published'][:10]} | {item['title']} | {item['url']}")
    return episodes


def download_episode(candidate):
    if not shutil.which("ffmpeg"):
        raise RuntimeError("FFmpeg is not installed on this runner.")

    OUT.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", candidate["id"])[:80].strip("._")
    if not safe_id:
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", candidate["title"])[:60]
    source_path = OUT / f"{safe_id}.source"
    audio_path = OUT / f"{safe_id}.mp3"
    source_path.unlink(missing_ok=True)
    audio_path.unlink(missing_ok=True)

    request = Request(
        candidate["audio_url"],
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; FrontlinePBSAudioAcast/1.0)",
            "Accept": "audio/*,application/octet-stream,*/*;q=0.8",
        },
    )
    try:
        total = 0
        with urlopen(request, timeout=90) as response, source_path.open("wb") as output:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_AUDIO_BYTES:
                    raise RuntimeError("PBS audio enclosure exceeded the 1 GB safety limit.")
                output.write(chunk)
        if total < 100_000:
            raise RuntimeError(f"PBS audio enclosure was unexpectedly small ({total} bytes).")

        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(source_path), "-vn",
                "-codec:a", "libmp3lame", "-b:a", "192k",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=60 * 60,
        )
        if result.returncode != 0:
            raise RuntimeError(f"FFmpeg could not convert the PBS audio: {result.stderr[-1200:]}")
        if not audio_path.is_file() or audio_path.stat().st_size < 100_000:
            raise RuntimeError("Expected MP3 was not created or was too small.")
        return audio_path
    except Exception:
        source_path.unlink(missing_ok=True)
        audio_path.unlink(missing_ok=True)
        raise
    finally:
        source_path.unlink(missing_ok=True)


def prepare():
    setup_acast_paths()
    OUT.mkdir(parents=True, exist_ok=True)
    for stale in OUT.iterdir():
        if stale.is_file():
            stale.unlink()

    catalogue = discover_catalogue()
    history = acast.load_history()
    already_published = set(str(value) for value in history.get("video_ids", []))

    attempts = 0
    for candidate in catalogue:
        if candidate["id"] in already_published:
            continue
        attempts += 1
        if attempts > MAX_DISCOVERY_CANDIDATES:
            break
        try:
            audio_path = download_episode(candidate)
        except Exception as exc:
            print(f"Skipping unavailable PBS audio item: {candidate['title']}: {exc}")
            continue

        manifest = [{**candidate, "audio_path": str(audio_path.relative_to(ROOT))}]
        (OUT / "episodes.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"Prepared the single oldest unpublished episode: {candidate['title']}")
        print(f"Published date: {candidate['published'][:10]}")
        print(f"Prepared MP3: {audio_path} ({audio_path.stat().st_size} bytes)")
        write_output({"new_videos": "true", "episode_count": "1"})
        return

    print("No unpublished full-length FRONTLINE audio track was successfully available in the PBS feed.")
    write_output({"new_videos": "false", "episode_count": "0"})


def publish():
    setup_acast_paths()
    manifest_path = OUT / "episodes.json"
    if not manifest_path.is_file():
        raise RuntimeError("No prepared FRONTLINE episode manifest was found.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, list) or len(manifest) != MAX_EPISODES_PER_RUN:
        raise RuntimeError(
            "Safety stop: the prepared FRONTLINE manifest must contain exactly "
            f"{MAX_EPISODES_PER_RUN} episode per run."
        )

    os.environ["ACAST_SHOW_URL"] = SHOW_URL
    item = manifest[0]
    saved = set(str(value) for value in acast.load_history().get("video_ids", []))
    if str(item.get("id", "")) in saved:
        print(f"Already recorded as published; refusing to upload again: {item['title']}")
        return

    audio_path = ROOT / item["audio_path"]
    print(f"Publishing the single FRONTLINE episode: {item['title']}")
    acast._run_live_publish(item, audio_path)

    saved = set(str(value) for value in acast.load_history().get("video_ids", []))
    if str(item.get("id", "")) not in saved:
        raise RuntimeError(
            f"Acast did not confirm and record publication of '{item['title']}'. "
            "The episode will not be treated as completed."
        )
    print(f"Confirmed published and recorded: {item['title']}")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"prepare", "publish"}:
        raise SystemExit("Usage: python frontline_pbs_acast.py prepare|publish")
    if sys.argv[1] == "prepare":
        prepare()
    else:
        publish()


if __name__ == "__main__":
    main()
