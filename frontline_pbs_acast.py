"""FRONTLINE PBS to Acast.

Reads PBS's public FRONTLINE season/episode catalogue, chooses the single oldest
available full-length episode not already published, and uses yt-dlp's normal
PBS extractor. It does not use YouTube, cookies, CAPTCHA workarounds, or DRM
circumvention. Episodes that PBS does not expose for ordinary playback are
skipped.
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlparse, urlunparse, parse_qs
from urllib.request import Request, urlopen

from yt_dlp import YoutubeDL
import acast_video_publisher as acast

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "frontline-acast"
HISTORY = ROOT / "frontline_video_history.json"
SHOW_URL = "https://open.acast.com/networks/68d25b71325b3a0ac83f88c4/shows/6b0a4f7702fe9422bfcd0bad"
SEASONS_URL = "https://www.pbs.org/show/frontline/seasons-list/"
EPISODES_URL = "https://www.pbs.org/show/frontline/seasons/{season_id}/episodes/"
MAX_DISCOVERY_CANDIDATES = 120
MAX_EPISODES_PER_RUN = 1
MIN_DOCUMENTARY_SECONDS = 30 * 60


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


def get_json(url):
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; FrontlinePBSAcastAutomation/1.0)",
            "Accept": "application/json,text/plain;q=0.9,*/*;q=0.8",
            "Cache-Control": "no-cache",
        },
    )
    last_error = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=45) as response:
                payload = response.read()
            return json.loads(payload.decode("utf-8", errors="replace"))
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"PBS catalogue request failed for {url}: {last_error}")


def next_url(payload, current_url):
    if not isinstance(payload, dict):
        return None
    candidates = [
        payload.get("next"), payload.get("next_url"), payload.get("next_batch"),
        payload.get("next-batch"),
    ]
    links = payload.get("_links") or payload.get("links") or {}
    if isinstance(links, dict):
        nxt = links.get("next")
        if isinstance(nxt, dict):
            candidates.append(nxt.get("href") or nxt.get("url"))
        elif isinstance(nxt, str):
            candidates.append(nxt)
    for value in candidates:
        if isinstance(value, str) and value.strip():
            if value.startswith("/"):
                return "https://www.pbs.org" + value
            return value

    meta = payload.get("meta") or payload.get("pagination") or {}
    if isinstance(meta, dict):
        total = meta.get("totalPages") or meta.get("total_pages")
        current = meta.get("pageNumber")
        if current is None:
            current = meta.get("page")
        try:
            if total is not None and current is not None and int(current) + 1 < int(total):
                parsed = urlparse(current_url)
                query = parse_qs(parsed.query)
                query["page"] = [str(int(current) + 1)]
                return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))
        except (TypeError, ValueError):
            pass
    return None


def fetch_collection(start_url):
    items = []
    url = start_url
    seen = set()
    while url and url not in seen:
        seen.add(url)
        payload = get_json(url)
        if isinstance(payload, list):
            items.extend(item for item in payload if isinstance(item, dict))
            break
        if not isinstance(payload, dict):
            break
        content = payload.get("content") or payload.get("results") or payload.get("items") or []
        if isinstance(content, list):
            items.extend(item for item in content if isinstance(item, dict))
        url = next_url(payload, url)
        if url:
            time.sleep(0.15)
    return items


def parse_date(value):
    if not value:
        return None
    text = str(value).strip()
    try:
        normalized = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y%m%d", "%m/%d/%Y"):
            try:
                return datetime.strptime(text[:10], fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def normalise_episode(item):
    if not isinstance(item, dict):
        return None
    if item.get("item_type") not in (None, "video"):
        return None
    if item.get("availability") not in (None, "available", "active"):
        return None

    video_type = str(item.get("video_type") or "").strip().lower()
    if video_type and video_type not in {"episode", "full_length", "full-length", "documentary"}:
        return None

    try:
        duration = int(item.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    if duration < MIN_DOCUMENTARY_SECONDS:
        return None

    premiere = (
        item.get("premiere_date") or item.get("original_air_date")
        or item.get("air_date") or item.get("publish_date")
        or item.get("encore_date")
    )
    published_at = parse_date(premiere)
    if not published_at:
        return None

    slug = str(item.get("slug") or "").strip().strip("/")
    raw_url = str(item.get("url") or "").strip()
    if raw_url.startswith("https://www.pbs.org/video/"):
        video_url = raw_url
    elif slug:
        video_url = f"https://www.pbs.org/video/{slug}/"
    else:
        return None

    stable_id = str(item.get("cid") or item.get("legacy_tp_media_id") or slug).strip()
    title = str(item.get("title") or "").strip()
    if not stable_id or not title or not slug:
        return None

    return {
        "id": stable_id,
        "title": title,
        "url": video_url,
        "published": published_at.isoformat(),
        "duration": duration,
        "description": str(item.get("description_long") or item.get("description_short") or "").strip(),
        "thumbnail": str(item.get("image") or "").strip(),
    }


def discover_catalogue():
    seasons = fetch_collection(SEASONS_URL)
    if not seasons:
        raise RuntimeError("PBS returned no FRONTLINE seasons from its public catalogue.")

    episodes = []
    seen_ids = set()
    season_count = 0
    for season in seasons:
        season_id = str(season.get("cid") or "").strip()
        flags = season.get("flags") or {}
        if not season_id or flags.get("has_episodes") is False:
            continue
        season_count += 1
        season_items = fetch_collection(EPISODES_URL.format(season_id=season_id))
        for raw in season_items:
            episode = normalise_episode(raw)
            if not episode or episode["id"] in seen_ids:
                continue
            seen_ids.add(episode["id"])
            episodes.append(episode)
        time.sleep(0.2)

    if not episodes:
        raise RuntimeError(
            f"PBS returned {season_count} FRONTLINE season(s), but no available "
            "full-length episodes with premiere dates were found."
        )
    episodes.sort(key=lambda item: (item["published"], item["title"].casefold()))
    print(f"PBS catalogue: {season_count} season(s), {len(episodes)} full-length episode(s).")
    print("Oldest candidates:")
    for item in episodes[:10]:
        print(f"  {item['published'][:10]} | {item['title']} | {item['url']}")
    return episodes


def verify_standard_pbs_playback(candidates):
    history = acast.load_history()
    already_published = set(str(value) for value in history.get("video_ids", []))
    options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "socket_timeout": 40,
        "retries": 2,
    }
    selected = []
    attempts = 0
    with YoutubeDL(options) as ydl:
        for candidate in candidates:
            if candidate["id"] in already_published:
                continue
            attempts += 1
            if attempts > MAX_DISCOVERY_CANDIDATES:
                break
            try:
                info = ydl.extract_info(candidate["url"], download=False)
            except Exception as exc:
                print(f"Skipping PBS item not available through standard extraction: {candidate['title']}: {exc}")
                continue
            if not info or not info.get("title"):
                print(f"Skipping PBS item: no playback metadata for {candidate['title']}.")
                continue
            if info.get("is_live") or info.get("live_status") in {"is_live", "is_upcoming"}:
                continue
            duration = info.get("duration")
            if duration is not None and int(duration) < MIN_DOCUMENTARY_SECONDS:
                continue
            candidate["title"] = str(info.get("title") or candidate["title"]).strip()
            candidate["description"] = str(info.get("description") or candidate.get("description") or "").strip()
            candidate["thumbnail"] = str(info.get("thumbnail") or candidate.get("thumbnail") or "").strip()
            selected.append(candidate)
            print(f"Standard PBS playback verified: {candidate['title']} ({candidate['published'][:10]}).")
            if len(selected) >= MAX_EPISODES_PER_RUN:
                break
    return selected


def download_episode(candidate):
    OUT.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", candidate["id"])[:80]
    audio_path = OUT / f"{safe_id}.mp3"
    for stale in OUT.glob(f"{safe_id}.*"):
        if stale.is_file():
            stale.unlink()

    options = {
        "format": "bestaudio/best",
        "outtmpl": str(OUT / f"{safe_id}.%(ext)s"),
        "noplaylist": True,
        "quiet": False,
        "no_warnings": False,
        "retries": 4,
        "fragment_retries": 4,
        "extractor_retries": 3,
        "socket_timeout": 40,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }],
    }
    try:
        with YoutubeDL(options) as ydl:
            ydl.download([candidate["url"]])
    except Exception as exc:
        raise RuntimeError(
            f"PBS did not provide a downloadable media stream through standard extraction "
            f"for '{candidate['title']}': {exc}"
        ) from exc

    if not audio_path.is_file() or audio_path.stat().st_size < 100_000:
        raise RuntimeError(f"Expected MP3 was not created or was too small: {audio_path}")
    return audio_path


def prepare():
    setup_acast_paths()
    OUT.mkdir(parents=True, exist_ok=True)
    for stale in OUT.glob("*.mp3"):
        stale.unlink()

    catalogue = discover_catalogue()
    selected = verify_standard_pbs_playback(catalogue)[:MAX_EPISODES_PER_RUN]
    if not selected:
        print("No unpublished FRONTLINE documentary is currently available through standard PBS playback.")
        write_output({"new_videos": "false", "episode_count": "0"})
        return

    manifest = []
    candidate = selected[0]
    audio_path = download_episode(candidate)
    manifest.append({**candidate, "audio_path": str(audio_path.relative_to(ROOT))})
    print(f"Prepared MP3: {candidate['title']} ({audio_path.stat().st_size} bytes)")

    (OUT / "episodes.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_output({"new_videos": "true", "episode_count": str(len(manifest))})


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

    # Acast's publisher records the source ID only after it verifies Published,
    # or when it finds the same title already Published. Re-check before exit.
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
