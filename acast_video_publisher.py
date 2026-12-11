import atexit
import json
import os
import re
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from yt_dlp import YoutubeDL

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "acast"
HISTORY = ROOT / "acast_video_history.json"
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id=UCBi2mrWuNuyYy4gbM6fU18Q"
CHANNEL_URL = "https://www.youtube.com/@ABCNews"


def create_youtube_cookie_file():
    """Write the optional GitHub secret to a private temporary Netscape cookie file."""
    cookies = os.getenv("YOUTUBE_COOKIES", "").strip()
    if not cookies:
        print("YOUTUBE_COOKIES secret is not set; YouTube may reject cloud-runner requests.")
        return None

    fd, path = tempfile.mkstemp(prefix="youtube-cookies-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as cookie_file:
            cookie_file.write(cookies + "\n")
        os.chmod(path, 0o600)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.remove(path)
        except OSError:
            pass
        raise

    atexit.register(lambda: os.path.exists(path) and os.remove(path))
    print("YouTube cookie secret detected; authenticated requests are enabled.")
    return path


def load_history():
    if not HISTORY.exists():
        return {"video_ids": []}
    data = json.loads(HISTORY.read_text(encoding="utf-8"))
    return {"video_ids": list(dict.fromkeys(data.get("video_ids", [])))}


def parse_feed(xml_data):
    root = ET.fromstring(xml_data)
    ns = {
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "atom": "http://www.w3.org/2005/Atom",
    }
    videos = []
    for entry in root.findall("atom:entry", ns):
        video_id = entry.findtext("yt:videoId", default="", namespaces=ns)
        title = entry.findtext("atom:title", default="", namespaces=ns)
        link = entry.find("atom:link", ns)
        published = entry.findtext("atom:published", default="", namespaces=ns)
        url = link.attrib.get("href", "") if link is not None else ""
        if video_id and title:
            videos.append({
                "id": video_id,
                "title": title.strip(),
                "url": url or f"https://www.youtube.com/watch?v={video_id}",
                "published": published,
            })
    return videos


def get_latest_video_from_channel(cookie_file=None):
    # Fallback for temporary YouTube RSS outages.
    options = {
        "extract_flat": "in_playlist",
        "playlistend": 15,
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "retries": 5,
        "extractor_retries": 5,
        "socket_timeout": 30,
    }
    if cookie_file:
        options["cookiefile"] = cookie_file
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(f"{CHANNEL_URL}/videos", download=False)

    entries = (info or {}).get("entries") or []
    videos = []
    for item in entries:
        if not item or not item.get("id") or not item.get("title"):
            continue
        video_id = item["id"]
        video_url = item.get("webpage_url") or item.get("url") or ""
        if not video_url.startswith("http"):
            video_url = f"https://www.youtube.com/watch?v={video_id}"
        videos.append({
            "id": video_id,
            "title": item["title"].strip(),
            "url": video_url,
            "published": item.get("release_timestamp") or item.get("upload_date") or "",
        })
    return videos


def get_latest_video(cookie_file=None):
    req = Request(
        FEED,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; ABCNewsAcastAutomation/1.0)",
            "Accept": "application/atom+xml,application/xml,text/xml,*/*",
            "Cache-Control": "no-cache",
        },
    )
    last_error = None

    # YouTube's feed occasionally returns 429/5xx. Retry before using the
    # channel-page fallback so one temporary outage does not fail the run.
    for attempt in range(5):
        try:
            with urlopen(req, timeout=30) as response:
                videos = parse_feed(response.read())
            if videos:
                return videos
            last_error = RuntimeError("YouTube RSS feed returned no video entries.")
            break
        except HTTPError as exc:
            last_error = exc
            if exc.code != 429 and exc.code < 500:
                raise
        except (URLError, TimeoutError, ET.ParseError) as exc:
            last_error = exc

        if attempt < 4:
            delay = min(5 * (2 ** attempt), 40)
            print(f"YouTube RSS request failed ({last_error}); retrying in {delay}s.")
            time.sleep(delay)

    print(f"YouTube RSS unavailable ({last_error}); trying the ABC News channel page.")
    try:
        fallback_videos = get_latest_video_from_channel(cookie_file)
        if fallback_videos:
            print("Latest video retrieved from the ABC News channel page.")
            return fallback_videos
    except Exception as exc:
        raise RuntimeError(
            f"Could not retrieve ABC News videos from RSS or channel fallback. "
            f"RSS error: {last_error}. Channel fallback error: {exc}"
        ) from exc

    raise RuntimeError(
        f"Could not retrieve ABC News videos. RSS error: {last_error}. "
        "The channel-page fallback returned no videos."
    )


def prepare():
    OUT.mkdir(parents=True, exist_ok=True)
    history = load_history()
    cookie_file = create_youtube_cookie_file()
    videos = get_latest_video(cookie_file)
    if not videos:
        print("No videos found in the ABC News feed.")
        print("new_video=false")
        output = os.getenv("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as f:
                f.write("new_video=false\n")
        return

    candidate = next((v for v in videos if v["id"] not in history["video_ids"]), None)
    if candidate is None:
        print("No new ABC News video. Nothing to publish.")
        print("new_video=false")
        output = os.getenv("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as f:
                f.write("new_video=false\n")
        return

    # Only the newest unseen item is handled in each run.
    audio_path = OUT / "episode.mp3"
    metadata_path = OUT / "episode.json"
    options = {
        "format": "bestaudio/best",
        "outtmpl": str(OUT / "source.%(ext)s"),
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
    if cookie_file:
        options["cookiefile"] = cookie_file
    try:
        with YoutubeDL(options) as ydl:
            ydl.download([candidate["url"]])
    except Exception as exc:
        message = str(exc)
        if "Sign in to confirm" in message or "not a bot" in message.lower():
            raise RuntimeError(
                "YouTube blocked this cloud runner. Export YouTube cookies in Netscape format "
                "and save the contents as the YOUTUBE_COOKIES GitHub Actions secret, then retry."
            ) from exc
        raise

    generated = OUT / "source.mp3"
    if generated.exists():
        generated.replace(audio_path)
    elif not audio_path.exists():
        raise RuntimeError("yt-dlp completed but the expected MP3 was not created.")

    metadata_path.write_text(json.dumps(candidate, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared: {candidate['title']}")
    print(f"Video ID: {candidate['id']}")
    print(f"Audio: {audio_path}")
    print("new_video=true")
    output = os.getenv("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as f:
            f.write("new_video=true\n")


def publish():
    from playwright.sync_api import sync_playwright

    metadata = json.loads((OUT / "episode.json").read_text(encoding="utf-8"))
    audio_path = OUT / "episode.mp3"
    email = os.getenv("ACAST_EMAIL", "")
    password = os.getenv("ACAST_PASSWORD", "")
    show_url = os.getenv("ACAST_SHOW_URL", "")
    state = os.getenv("ACAST_STORAGE_STATE", "")

    if not show_url:
        raise RuntimeError("Missing ACAST_SHOW_URL GitHub secret.")
    if not state and (not email or not password):
        raise RuntimeError("Set ACAST_STORAGE_STATE, or ACAST_EMAIL and ACAST_PASSWORD, in GitHub Secrets.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context_args = {}
        if state:
            state_path = OUT / "storage_state.json"
            state_path.write_text(state, encoding="utf-8")
            context_args["storage_state"] = str(state_path)
        context = browser.new_context(**context_args)
        page = context.new_page()
        page.goto(show_url, wait_until="domcontentloaded", timeout=60000)

        # Login is attempted only when Acast presents a recognizable login form.
        if page.get_by_label(re.compile("email", re.I)).count() and email:
            page.get_by_label(re.compile("email", re.I)).first.fill(email)
            if page.get_by_label(re.compile("password", re.I)).count() and password:
                page.get_by_label(re.compile("password", re.I)).first.fill(password)
                page.get_by_role("button", name=re.compile("log in|sign in|continue", re.I)).first.click()
                page.wait_for_load_state("domcontentloaded", timeout=60000)

        if page.get_by_text(re.compile("verify|two.factor|authentication code|check your email", re.I)).count():
            raise RuntimeError("Acast requires an interactive verification step. Use ACAST_STORAGE_STATE after signing in, or complete the login flow before enabling scheduled publishing.")

        page.get_by_role("button", name=re.compile("new episode", re.I)).first.click()
        page.wait_for_load_state("domcontentloaded")

        file_inputs = page.locator('input[type="file"]')
        if file_inputs.count() == 0:
            page.get_by_text(re.compile("upload audio|upload audio file", re.I)).first.click()
            file_inputs = page.locator('input[type="file"]')
        if file_inputs.count() == 0:
            raise RuntimeError("Could not find Acast audio upload control; dashboard UI needs inspection.")
        file_inputs.first.set_input_files(str(audio_path))

        # Fill mandatory episode details by accessible label/placeholder.
        title_control = page.get_by_label(re.compile("title", re.I))
        if title_control.count() == 0:
            title_control = page.get_by_placeholder(re.compile("title", re.I))
        if title_control.count() == 0:
            raise RuntimeError("Could not identify the episode title field.")
        title_control.first.fill(metadata["title"])

        # Save a draft first; never auto-publish on an unverified dashboard layout.
        save_draft = page.get_by_role("button", name=re.compile("save as draft|save draft", re.I))
        if save_draft.count():
            save_draft.first.click()
            page.wait_for_timeout(5000)
            (OUT / "acast_draft_created.json").write_text(
                json.dumps({"video_id": metadata["id"], "title": metadata["title"], "status": "draft"}, indent=2),
                encoding="utf-8",
            )
            browser.close()
            print("Acast draft created. Publish step intentionally awaits UI verification.")
            return

        raise RuntimeError("Audio and title were entered, but Acast's Save as draft control was not found. No publish action was taken.")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"prepare", "publish"}:
        raise SystemExit("Usage: python acast_video_publisher.py prepare|publish")
    if sys.argv[1] == "prepare":
        prepare()
    else:
        publish()
