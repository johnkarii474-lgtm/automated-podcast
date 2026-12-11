import json
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from yt_dlp import YoutubeDL

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "acast"
HISTORY = ROOT / "acast_video_history.json"
ABC_NEWS_VIDEOS_PAGE = "https://abcnews.com/Video"
ABC_NEWS_VIDEO_FEED = "https://abcnews.go.com/video/itemfeed?id={video_id}"


def load_history():
    if not HISTORY.exists():
        return {"video_ids": []}
    data = json.loads(HISTORY.read_text(encoding="utf-8"))
    return {"video_ids": list(dict.fromkeys(data.get("video_ids", [])))}


class ABCVideoPageParser(HTMLParser):
    """Collect public video IDs linked from ABC News' official video catalogue."""

    def __init__(self):
        super().__init__()
        self.video_ids = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href", "")
        if not href:
            return
        path = urlparse(urljoin(ABC_NEWS_VIDEOS_PAGE, href)).path
        match = re.search(r"/video/(?:[^/?#]+-)?(\\d+)(?:/|$)", path, re.I)
        if match:
            video_id = match.group(1)
            if video_id not in self.video_ids:
                self.video_ids.append(video_id)


def get_latest_video():
    """Read the official ABC News video catalogue, then resolve its video feed IDs."""
    req = Request(
        ABC_NEWS_VIDEOS_PAGE,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; ABCNewsAcastAutomation/1.0)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urlopen(req, timeout=30) as response:
            html = response.read().decode("utf-8", errors="replace")
    except Exception as exc:
        raise RuntimeError(f"Could not read the official ABC News video catalogue: {exc}") from exc

    parser = ABCVideoPageParser()
    parser.feed(html)
    if not parser.video_ids:
        raise RuntimeError(
            "The ABC News video catalogue loaded, but no video IDs were found. "
            "The page layout may have changed."
        )

    videos = []
    options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    # The official ABC News item-feed endpoint resolves the media and metadata
    # without relying on the YouTube channel or its browser cookies.
    with YoutubeDL(options) as ydl:
        for video_id in parser.video_ids[:25]:
            feed_url = ABC_NEWS_VIDEO_FEED.format(video_id=video_id)
            try:
                info = ydl.extract_info(feed_url, download=False)
            except Exception as exc:
                print(f"Skipping ABC News video {video_id}: {exc}")
                continue
            if not info or not info.get("title"):
                continue
            videos.append({
                "id": str(info.get("id") or video_id),
                "title": info["title"].strip(),
                "url": feed_url,
                "published": info.get("timestamp") or info.get("upload_date") or "",
            })

    if not videos:
        raise RuntimeError(
            "ABC News video IDs were found, but the official item-feed endpoint "
            "did not return downloadable video metadata."
        )
    return videos


def prepare():
    OUT.mkdir(parents=True, exist_ok=True)
    history = load_history()
    videos = get_latest_video()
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
    try:
        with YoutubeDL(options) as ydl:
            ydl.download([candidate["url"]])
    except Exception as exc:
        raise RuntimeError(
            f"Could not download the selected ABC News video from its official media feed: {exc}"
        ) from exc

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
