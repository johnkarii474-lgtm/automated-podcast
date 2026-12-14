"""CBS News and Fox News video-to-Acast publisher.

Uses the existing, verified Acast publishing implementation while keeping each
publisher's source discovery, output files, and history isolated.
"""
import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse
from urllib.request import Request, urlopen

from yt_dlp import YoutubeDL
import acast_video_publisher as acast

ROOT = Path(__file__).resolve().parent
PUBLISHER = os.getenv("PUBLISHER", "").strip().lower()
SOURCE_URL = os.getenv("SOURCE_URL", "").strip()
HISTORY_FILE = os.getenv("HISTORY_FILE", "").strip()
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "").strip()

CONFIG = {
    "cbs": {
        "label": "CBS News",
        "domains": ("cbsnews.com",),
        "youtube_url": "https://www.youtube.com/@CBSNews/videos",
        "youtube_channel_id": "UC8p1vwvWtl6T73JiExfWs1g",
        "rss_urls": [
            "https://www.cbsnews.com/latest/rss/evening-news",
            "https://www.cbsnews.com/latest/rss/cbs-mornings-clips",
            "https://www.cbsnews.com/latest/rss/cbs-news-mornings-clips",
            "https://www.cbsnews.com/latest/rss/cbs-mornings-saturday-clips",
            "https://www.cbsnews.com/latest/rss/daily-report-clips",
            "https://www.cbsnews.com/latest/rss/48-hours",
            "https://www.cbsnews.com/latest/rss/60-minutes",
            "https://www.cbsnews.com/latest/rss/sunday-morning",
        ],
    },
    "fox": {
        "label": "Fox News",
        "domains": ("foxnews.com",),
        "youtube_url": "https://www.youtube.com/@FoxNews/videos",
        "youtube_channel_id": "UCXIJgqnII2ZOINSWNOGFThA",
    },
}

if PUBLISHER not in CONFIG:
    raise SystemExit("PUBLISHER must be set to 'cbs' or 'fox'.")
if not SOURCE_URL or not HISTORY_FILE or not OUTPUT_DIR:
    raise SystemExit("SOURCE_URL, HISTORY_FILE, and OUTPUT_DIR must be set.")

# Redirect the proven Acast publisher to this source's isolated files.
acast.OUT = ROOT / OUTPUT_DIR
acast.HISTORY = ROOT / HISTORY_FILE
LABEL = CONFIG[PUBLISHER]["label"]
DOMAINS = CONFIG[PUBLISHER]["domains"]
FALLBACK_USED = False
EXPECTED_CHANNEL_ID = CONFIG[PUBLISHER]["youtube_channel_id"]


class VideoLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        for key in ("href", "data-href", "data-url"):
            value = values.get(key, "")
            if value:
                self.urls.append(value)


def is_official_video_url(url):
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path.lower().rstrip("/")
    except Exception:
        return False

    if parsed.scheme not in ("http", "https"):
        return False

    if FALLBACK_USED:
        if host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
            if path == "/watch":
                return bool(parse_qs(parsed.query).get("v"))
            return path.startswith("/shorts/") or path.startswith("/live/")
        return False

    domain_ok = any(host == domain or host.endswith("." + domain) for domain in DOMAINS)
    if PUBLISHER == "fox":
        domain_ok = domain_ok or host == "video.foxnews.com"
        return domain_ok and (
            (host == "video.foxnews.com" and re.search(r"/v/\d+", path))
            or ("/video/" in path and path.split("/video/", 1)[1])
        )

    return domain_ok and "/video/" in path and bool(path.split("/video/", 1)[1])


def fetch_source_html():
    request = Request(
        SOURCE_URL,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; NewsVideoAcastAutomation/1.0)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Cache-Control": "no-cache",
        },
    )
    with urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


def normalize_video_info(info, fallback_url=""):
    if not isinstance(info, dict) or not info.get("title"):
        return None

    webpage = (
        info.get("webpage_url")
        or info.get("original_url")
        or info.get("original_link")
        or ""
    )
    if not is_official_video_url(webpage):
        possible = info.get("url") or fallback_url
        if is_official_video_url(possible):
            webpage = possible

    extractor = str(info.get("extractor_key") or info.get("extractor") or "").lower()
    video_id = str(info.get("id") or "").strip()
    if not webpage and PUBLISHER == "fox" and video_id and "fox" in extractor:
        webpage = f"https://video.foxnews.com/v/{video_id}/"
    if not webpage or not is_official_video_url(webpage):
        return None

    if FALLBACK_USED:
        channel_id = str(info.get("channel_id") or "").strip()
        channel_url = str(info.get("channel_url") or "").lower()
        uploader_id = str(info.get("uploader_id") or "").lower()
        expected_handle = "@cbsnews" if PUBLISHER == "cbs" else "@foxnews"
        if channel_id != EXPECTED_CHANNEL_ID and expected_handle not in channel_url and uploader_id != expected_handle:
            return None

    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        return None

    duration = info.get("duration")
    if duration is not None:
        minimum_duration = 60 if PUBLISHER == "fox" else 30
        try:
            duration_seconds = float(duration)
        except (TypeError, ValueError):
            duration_seconds = None
        if duration_seconds is not None and duration_seconds < minimum_duration:
            print(
                f"Skipping {LABEL} video shorter than {minimum_duration} seconds: "
                f"{info.get('title', 'Untitled')} ({duration_seconds:.1f}s)."
            )
            return None

    return {
        "id": video_id or webpage,
        "title": str(info["title"]).strip(),
        "url": webpage,
        "published": info.get("timestamp") or info.get("upload_date") or "",
    }



def extract_from_cbs_rss(ydl):
    """Read official CBS News video-clips RSS feeds and resolve their video pages."""
    videos = []
    seen = set()
    feeds = CONFIG["cbs"].get("rss_urls", [])
    for feed_url in feeds:
        request = Request(
            feed_url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; CBSNewsRSSVideoAutomation/1.0)",
                "Accept": "application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
                "Cache-Control": "no-cache",
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                payload = response.read()
            root = ET.fromstring(payload)
        except Exception as exc:
            print(f"CBS video RSS feed unavailable ({feed_url}): {exc}")
            continue

        items = root.findall(".//item")
        for item in items[:25]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            guid = (item.findtext("guid") or link).strip()
            published = (item.findtext("pubDate") or "").strip()
            if not title or not link or not is_official_video_url(link) or link in seen:
                continue
            seen.add(link)

            try:
                info = ydl.extract_info(link, download=False)
                video = normalize_video_info(info, link)
            except Exception as exc:
                print(f"Could not resolve CBS RSS video '{title}': {exc}")
                video = None

            if video:
                if published and not video.get("published"):
                    video["published"] = published
                videos.append(video)
                continue

            # Some feed versions include a direct video enclosure. Accept it only
            # when it is explicitly attached to an item in CBS's official RSS feed.
            media_urls = []
            for element in item.iter():
                tag = element.tag.rsplit("}", 1)[-1].lower()
                media_type = (element.attrib.get("type") or "").lower()
                candidate = element.attrib.get("url") or ""
                if candidate and (
                    tag == "enclosure"
                    or (tag == "content" and media_type.startswith("video/"))
                ):
                    media_urls.append(candidate)
            if media_urls:
                media_url = media_urls[0]
                media_id = re.search(r"(\d{6,})", guid or link)
                videos.append({
                    "id": media_id.group(1) if media_id else guid or link,
                    "title": title,
                    "url": media_url,
                    "published": published,
                    "official_rss_media": True,
                })

    if videos:
        unique = []
        ids = set()
        for video in videos:
            if video["id"] not in ids:
                ids.add(video["id"])
                unique.append(video)
        print(f"Resolved {len(unique)} CBS official video item(s) from CBS RSS feeds.")
        return unique
    return []


def extract_from_listing(ydl):
    global SOURCE_URL, DOMAINS, FALLBACK_USED
    videos = []
    seen_urls = set()

    def add_info(info, fallback_url=""):
        video = normalize_video_info(info, fallback_url)
        if video and video["url"] not in seen_urls:
            seen_urls.add(video["url"])
            videos.append(video)

    # First try the site's own yt-dlp extractor on the official video catalogue.
    try:
        listing = ydl.extract_info(SOURCE_URL, download=False)
    except Exception as exc:
        print(f"Direct {LABEL} catalogue extraction did not resolve: {exc}")
        listing = None

    if isinstance(listing, dict):
        entries = listing.get("entries")
        if entries is not None:
            for entry in entries:
                if isinstance(entry, dict):
                    add_info(entry)
                if len(videos) >= 30:
                    break
        else:
            add_info(listing, SOURCE_URL)

    # If the catalogue extractor exposes only a page, read official video links
    # from its HTML and resolve each page with yt-dlp's site extractor.
    if len(videos) < 2:
        try:
            html = fetch_source_html()
            parser = VideoLinkParser()
            parser.feed(html)
            links = []
            for href in parser.urls:
                absolute = urljoin(SOURCE_URL, href.split("#", 1)[0])
                if is_official_video_url(absolute) and absolute not in links:
                    links.append(absolute)

            # Some pages serialize card URLs in script JSON rather than anchors.
            for match in re.findall(r"""https?://[^"'\\\s<>]+""", html):
                candidate = match.replace("\\/", "/").rstrip("),;")
                if is_official_video_url(candidate) and candidate not in links:
                    links.append(candidate)

            for video_url in links[:30]:
                try:
                    item = ydl.extract_info(video_url, download=False)
                    add_info(item, video_url)
                except Exception as exc:
                    print(f"Skipping an unresolved official {LABEL} video page: {exc}")
        except Exception as exc:
            print(f"Could not parse the {LABEL} catalogue HTML: {exc}")

    if not videos and PUBLISHER == "cbs" and not FALLBACK_USED:
        rss_videos = extract_from_cbs_rss(ydl)
        if rss_videos:
            videos.extend(rss_videos)

    if not videos and not FALLBACK_USED:
        fallback_url = CONFIG[PUBLISHER].get("youtube_url")
        if fallback_url:
            print(
                f"The {LABEL} site catalogue could not be read by the runner. "
                f"Trying the verified official YouTube channel: {fallback_url}"
            )
            SOURCE_URL = fallback_url
            DOMAINS = ("youtube.com",)
            FALLBACK_USED = True
            return extract_from_listing(ydl)

    if not videos:
        raise RuntimeError(
            f"No downloadable video metadata was found on the official {LABEL} source "
            "or its verified official YouTube channel. The workflow will stop "
            "without creating an Acast episode."
        )

    # The publisher's page order is newest-first; do not sort away that ordering.
    print(f"Discovered {len(videos)} official {LABEL} video(s).")
    for video in videos[:5]:
        print(f"Candidate: {video['title']} [{video['id']}]")
    return videos


def prepare():
    acast.OUT.mkdir(parents=True, exist_ok=True)
    history = acast.load_history()
    published_ids = set(str(value) for value in history.get("video_ids", []))
    skipped_short_ids = set(str(value) for value in history.get("skipped_short_ids", []))
    options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "socket_timeout": 30,
        "retries": 3,
        "playlistend": 30,
    }
    with YoutubeDL(options) as ydl:
        videos = extract_from_listing(ydl)

    candidates = [
        item for item in videos
        if str(item["id"]) not in published_ids
        and str(item["id"]) not in skipped_short_ids
    ]
    output = os.getenv("GITHUB_OUTPUT")
    if not candidates:
        print(f"No unseen eligible {LABEL} video was found. Nothing to publish.")
        if output:
            with open(output, "a", encoding="utf-8") as handle:
                handle.write("new_video=false\n")
        return

    audio_path = acast.OUT / "episode.mp3"
    metadata_path = acast.OUT / "episode.json"
    download_options = {
        "format": "bestaudio/best",
        "outtmpl": str(acast.OUT / "source.%(ext)s"),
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

    minimum_duration = 60 if PUBLISHER == "fox" else 30
    selected = None
    download_errors = []
    # Flat playlist results often omit duration. Measure the actual prepared MP3
    # before Acast upload, and try the next unseen official clip when it is short.
    for candidate in candidates[:12]:
        for old in acast.OUT.glob("source.*"):
            old.unlink(missing_ok=True)
        audio_path.unlink(missing_ok=True)

        try:
            with YoutubeDL(download_options) as ydl:
                ydl.download([candidate["url"]])
        except Exception as exc:
            message = f"{candidate.get('title', 'Untitled')}: {exc}"
            download_errors.append(message)
            print(f"Could not download this official {LABEL} candidate; trying the next: {message}")
            continue

        generated = acast.OUT / "source.mp3"
        if generated.exists():
            generated.replace(audio_path)
        if not audio_path.is_file() or audio_path.stat().st_size < 100_000:
            message = f"{candidate.get('title', 'Untitled')}: missing or undersized MP3"
            download_errors.append(message)
            print(f"Skipping {message}.")
            continue

        try:
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(audio_path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            duration_seconds = float(probe.stdout.strip())
        except Exception as exc:
            raise RuntimeError(
                f"Could not verify the prepared {LABEL} MP3 duration with ffprobe: {exc}"
            ) from exc

        if duration_seconds < minimum_duration:
            video_id = str(candidate["id"])
            skipped_short_ids.add(video_id)
            history["skipped_short_ids"] = sorted(skipped_short_ids)
            acast.HISTORY.write_text(
                json.dumps(history, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            audio_path.unlink(missing_ok=True)
            print(
                f"Skipping {LABEL} clip after media inspection: "
                f"{candidate['title']} ({duration_seconds:.1f}s; minimum {minimum_duration}s)."
            )
            continue

        selected = candidate
        print(f"Verified {LABEL} audio duration: {duration_seconds:.1f}s.")
        break

    if selected is None:
        if download_errors and len(skipped_short_ids) == len(candidates):
            print(f"No unseen {LABEL} candidate met the {minimum_duration}-second minimum.")
        elif download_errors:
            raise RuntimeError(
                f"Could not prepare an eligible {LABEL} video. "
                + " | ".join(download_errors[:5])
            )
        else:
            print(f"No unseen {LABEL} candidate met the {minimum_duration}-second minimum.")
        if output:
            with open(output, "a", encoding="utf-8") as handle:
                handle.write("new_video=false\n")
        return

    metadata_path.write_text(
        json.dumps(selected, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Prepared {LABEL}: {selected['title']}")
    print(f"Video ID: {selected['id']}")
    print(f"MP3 size: {audio_path.stat().st_size} bytes")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("new_video=true\n")


def publish():
    metadata_path = acast.OUT / "episode.json"
    audio_path = acast.OUT / "episode.mp3"
    if not metadata_path.is_file():
        raise RuntimeError("Prepared episode metadata is missing; refusing Acast publication.")
    if not audio_path.is_file() or audio_path.stat().st_size < 100_000:
        raise RuntimeError("Prepared MP3 is missing or too small; refusing Acast publication.")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    # The shared publisher verifies Acast encoding, saves and reloads the same
    # episode, then checks that the episode list says Published before history is updated.
    acast._run_live_publish(metadata, audio_path)


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2 or sys.argv[1] not in ("prepare", "publish"):
        raise SystemExit("Usage: python multi_source_acast_publisher.py prepare|publish")
    if sys.argv[1] == "prepare":
        prepare()
    else:
        publish()
