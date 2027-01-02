import hashlib
import html
import json
import os
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from yt_dlp import YoutubeDL
from acast_auth import ensure_acast_authenticated

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "acast"
SESSION_STORAGE = ROOT / "output" / "acast" / "storage_state.json"
ROTATED_SESSION_STORAGE = ROOT / "output" / "acast" / "rotated_storage_state.json"
HISTORY = Path(os.getenv("ACAST_HISTORY_PATH", str(ROOT / "acast_video_history.json")))
ABC_NEWS_VIDEOS_PAGE = "https://abcnews.com/Video"
ABC_NEWS_VIDEO_FEED = "https://abcnews.go.com/video/itemfeed?id={video_id}"


def load_history():
    if not HISTORY.exists():
        return {"video_ids": [], "skipped_short_ids": []}
    data = json.loads(HISTORY.read_text(encoding="utf-8"))
    return {
        "video_ids": list(dict.fromkeys(str(value) for value in data.get("video_ids", []))),
        "skipped_short_ids": list(dict.fromkeys(
            str(value) for value in data.get("skipped_short_ids", [])
        )),
    }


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
        match = re.search(r"/video/(?:[^/?#]+-)?(\d+)(?:/|$)", path, re.I)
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


def redact_diagnostic_text(value, limit=6000):
    """Remove common secrets and personal identifiers from diagnostic strings."""
    text = str(value or "")
    text = re.sub(r"(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", "[redacted-email]", text)
    text = re.sub(
        r"(?i)\b(password|passwd|token|secret|cookie|authorization|session)\b\s*[:=]\s*[^\s,;]+",
        r"\1=[redacted]",
        text,
    )
    text = re.sub(
        r"(?i)(https?://[^\s?#]+)\?[^\s#]+",
        r"\1?[query-redacted]",
        text,
    )
    return text[:limit]


def capture_acast_failure_diagnostics(page, stage, error):
    """Write a redacted screenshot and compact page report; never save form values or HTML."""
    diagnostics_dir = OUT / "diagnostics"
    diagnostics_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "stage": redact_diagnostic_text(stage, 200),
        "error_type": type(error).__name__,
        "error": redact_diagnostic_text(error, 2000),
        "page": None,
        "controls": [],
    }

    if page is not None:
        try:
            # Mask text fields and redact visible email addresses before taking the screenshot.
            page.evaluate("""() => {
                for (const el of document.querySelectorAll(
                    'input, textarea, [contenteditable="true"]'
                )) {
                    const hint = [
                        el.getAttribute('type') || '',
                        el.getAttribute('aria-label') || '',
                        el.getAttribute('placeholder') || '',
                        el.getAttribute('name') || ''
                    ].join(' ').toLowerCase();
                    if (/email|password|text|tel|phone|name|user/.test(hint)) {
                        el.style.setProperty('color', 'transparent', 'important');
                        el.style.setProperty('text-shadow', 'none', 'important');
                        el.style.setProperty('caret-color', 'transparent', 'important');
                    }
                }

                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                const email = /[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}/ig;
                let node;
                while ((node = walker.nextNode())) {
                    if (node.parentElement &&
                        !['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(node.parentElement.tagName)) {
                        node.nodeValue = node.nodeValue.replace(email, '[redacted-email]');
                    }
                }
            }""")

            screenshot_path = diagnostics_dir / "acast_failure.png"
            page.screenshot(path=str(screenshot_path), full_page=False, timeout=15000)

            page_info = page.evaluate("""() => {
                const visible = el => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 &&
                        s.visibility !== 'hidden' && s.display !== 'none';
                };
                const clean = s => (s || '').replace(/\\s+/g, ' ').trim().slice(0, 240);
                const visibleText = document.body ? document.body.innerText : '';
                const controls = [...document.querySelectorAll(
                    'button, input, textarea, select, [role="button"]'
                )].filter(visible).slice(0, 60).map(el => ({
                    tag: el.tagName.toLowerCase(),
                    role: clean(el.getAttribute('role')),
                    type: clean(el.getAttribute('type')),
                    label: clean(el.getAttribute('aria-label')),
                    placeholder: clean(el.getAttribute('placeholder')),
                    text: clean(el.innerText || el.textContent)
                }));
                return {
                    title: clean(document.title),
                    page_markers: {
                        login: /log in|sign in|sign up/i.test(visibleText),
                        verification: /verify|two.factor|authentication code|check your email/i.test(visibleText),
                        captcha: /captcha|robot|unusual traffic|not a bot/i.test(visibleText),
                        new_episode: /new episode/i.test(visibleText),
                        upload_audio: /upload audio|upload audio file/i.test(visibleText),
                        save_draft: /save as draft|save draft/i.test(visibleText)
                    },
                    controls
                };
            }""")
            raw_url = page.url or ""
            parsed = urlparse(raw_url)
            report["page"] = {
                "url": f"{parsed.scheme}://{parsed.netloc}{parsed.path}",
                "title": redact_diagnostic_text(page_info.get("title", ""), 300),
                "markers": page_info.get("page_markers", {}),
            }
            report["controls"] = [
                {
                    key: redact_diagnostic_text(value, 300)
                    for key, value in control.items()
                }
                for control in page_info.get("controls", [])
            ]
            report["screenshot"] = screenshot_path.name
        except Exception as diagnostic_error:
            report["diagnostic_capture_error"] = redact_diagnostic_text(diagnostic_error, 1000)

    report_path = diagnostics_dir / "acast_failure.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Acast failure diagnostics saved: {diagnostics_dir}")
    print(f"Acast failure stage: {report['stage']}")
    if report["page"]:
        print(f"Acast page title: {report['page']['title']}")
        print(f"Acast page URL: {report['page']['url']}")



def inspect_existing_draft():
    """Read-only inventory of the show's episode list; never creates or edits an episode."""
    from playwright.sync_api import sync_playwright

    metadata_path = OUT / "episode.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.exists() else {}
    title = os.getenv(
        "ACAST_INSPECT_TITLE",
        metadata.get("title", "Not Guilty, Yet Sentenced to Life: Part 2"),
    )
    show_url = os.getenv("ACAST_SHOW_URL", "")
    state = os.getenv("ACAST_STORAGE_STATE", "")
    if not show_url:
        raise RuntimeError("Missing ACAST_SHOW_URL GitHub secret.")
    if not state:
        raise RuntimeError("Missing ACAST_STORAGE_STATE GitHub secret.")

    inspection_dir = OUT / "inspection"
    inspection_dir.mkdir(parents=True, exist_ok=True)
    state_path = inspection_dir / "storage_state.json"
    state_path.write_text(state, encoding="utf-8")
    browser = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=str(state_path))
            page = context.new_page()
            page.goto(show_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(6000)

            page_data = page.evaluate("""(targetTitle) => {
                const visible = el => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 &&
                        s.visibility !== 'hidden' && s.display !== 'none';
                };
                const clean = value => (value || '').replace(/\\s+/g, ' ').trim().slice(0, 400);
                const norm = value => clean(value).toLowerCase();
                const matches = [...document.querySelectorAll('body *')]
                    .filter(el => visible(el) && el.children.length === 0 &&
                        norm(el.textContent) === norm(targetTitle))
                    .slice(0, 10)
                    .map(el => {
                        const ancestors = [];
                        let node = el;
                        for (let depth = 0; node && depth < 6; depth++, node = node.parentElement) {
                            const r = node.getBoundingClientRect();
                            ancestors.push({
                                tag: node.tagName.toLowerCase(),
                                role: clean(node.getAttribute('role')),
                                className: clean(typeof node.className === 'string' ? node.className : ''),
                                href: node.getAttribute('href') || '',
                                text: clean(node.innerText || node.textContent),
                                clickable: !!node.closest('a,button,[role="button"]'),
                                rect: {width: Math.round(r.width), height: Math.round(r.height)}
                            });
                        }
                        const clickNode = el.closest('a,button,[role="button"]');
                        return {
                            text: clean(el.textContent),
                            clickableTag: clickNode ? clickNode.tagName.toLowerCase() : '',
                            clickableRole: clickNode ? clean(clickNode.getAttribute('role')) : '',
                            clickableHref: clickNode ? (clickNode.getAttribute('href') || '') : '',
                            ancestors
                        };
                    });

                const links = [...document.querySelectorAll('a')]
                    .filter(visible)
                    .map(a => ({
                        text: clean(a.innerText || a.textContent),
                        href: a.getAttribute('href') || ''
                    }))
                    .filter(x => x.text || x.href)
                    .slice(0, 150);

                const rows = [...document.querySelectorAll('tr,[role="row"],article,li')]
                    .filter(visible)
                    .map(el => ({
                        tag: el.tagName.toLowerCase(),
                        role: clean(el.getAttribute('role')),
                        className: clean(typeof el.className === 'string' ? el.className : ''),
                        text: clean(el.innerText || el.textContent),
                        controls: [...el.querySelectorAll('a,button,[role="button"]')]
                            .filter(visible)
                            .map(control => ({
                                tag: control.tagName.toLowerCase(),
                                role: clean(control.getAttribute('role')),
                                text: clean(control.innerText || control.textContent),
                                aria: clean(control.getAttribute('aria-label')),
                                title: clean(control.getAttribute('title')),
                                href: control.getAttribute('href') || '',
                                testId: clean(control.getAttribute('data-testid')),
                                className: clean(typeof control.className === 'string' ? control.className : '')
                            }))
                    }))
                    .filter(x => x.text)
                    .slice(0, 100);

                const visibleText = document.body ? document.body.innerText : '';
                return {
                    title: clean(document.title),
                    url: location.origin + location.pathname,
                    markers: {
                        login: /log in|sign in/i.test(visibleText),
                        draft: /draft/i.test(visibleText),
                        episodes: /episodes/i.test(visibleText)
                    },
                    exactTitleMatches: matches,
                    rows,
                    links,
                    visibleText: clean(visibleText).slice(0, 6000)
                };
            }""", title)

            # Keep only visible episode-list metadata needed to locate the existing draft.
            # Never serialize cookies, local storage, input values, or page HTML.
            report = {
                "expected_title": title,
                "page_title": redact_diagnostic_text(page_data.get("title", ""), 300),
                "page_url": redact_diagnostic_text(page_data.get("url", ""), 1000),
                "markers": page_data.get("markers", {}),
                "exact_title_matches": page_data.get("exactTitleMatches", []),
                "rows": page_data.get("rows", [])[:60],
                "links": page_data.get("links", [])[:100],
                "visible_text": redact_diagnostic_text(page_data.get("visibleText", ""), 6000),
            }
            # Open the exact matching Draft row by visible text; this only navigates to its editor.
            editor_data = {}
            row_found = page.evaluate("""(targetTitle) => {
                const clean = value => (value || '').replace(/\\s+/g, ' ').trim();
                const row = [...document.querySelectorAll('tr.ant-table-row')].find(el => {
                    const text = clean(el.innerText);
                    return text.includes(targetTitle) && /\\bDraft\\b/i.test(text);
                });
                if (!row) return {found: false, rows: [...document.querySelectorAll('tr.ant-table-row')].map(el => clean(el.innerText).slice(0, 300))};
                const cells = [...row.querySelectorAll('td')].map((td, index) => ({
                    index,
                    text: clean(td.innerText),
                    links: [...td.querySelectorAll('a')].map(a => ({text: clean(a.innerText), href: a.getAttribute('href') || ''})),
                    buttons: [...td.querySelectorAll('button,[role="button"]')].map(b => ({
                        text: clean(b.innerText || b.textContent),
                        aria: b.getAttribute('aria-label') || '',
                        title: b.getAttribute('title') || ''
                    }))
                }));
                row.click();
                return {found: true, rowText: clean(row.innerText), cells};
            }""", title)
            if row_found.get("found"):
                page.wait_for_timeout(3500)
                if len(context.pages) > 1:
                    page = context.pages[-1]
                editor_data = page.evaluate("""() => {
                    const visible = el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 &&
                            s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const clean = value => (value || '').replace(/\\s+/g, ' ').trim().slice(0, 500);
                    const controls = [...document.querySelectorAll(
                        'button,[role="button"],input,textarea,select'
                    )].filter(visible).slice(0, 80).map(el => ({
                        tag: el.tagName.toLowerCase(),
                        type: clean(el.getAttribute('type')),
                        role: clean(el.getAttribute('role')),
                        text: clean(el.innerText || el.textContent),
                        aria: clean(el.getAttribute('aria-label')),
                        title: clean(el.getAttribute('title')),
                        placeholder: clean(el.getAttribute('placeholder')),
                        accept: clean(el.getAttribute('accept')),
                        disabled: !!el.disabled
                    }));
                    const audio = [...document.querySelectorAll('audio')].map(el => ({
                        duration: Number.isFinite(el.duration) ? el.duration : 0,
                        readyState: el.readyState,
                        hasSource: !!el.currentSrc
                    }));
                    const bodyText = document.body ? document.body.innerText : '';
                    return {
                        title: clean(document.title),
                        url: location.origin + location.pathname,
                        visibleText: clean(bodyText).slice(0, 6000),
                        controls,
                        audio
                    };
                }""")

            report["draft_editor"] = editor_data
            report_path = inspection_dir / "episode_list_inspection.json"
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print("Acast existing-draft inspection complete.")
            print(f"Page: {report['page_title']} ({report['page_url']})")
            print(f"Exact title matches: {len(report['exact_title_matches'])}")
            context.close()
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        state_path.unlink(missing_ok=True)


def probe_existing_audio_upload():
    """Ensure the recovered MP3 is encoded on the existing episode and inspect Publish Settings."""
    from playwright.sync_api import sync_playwright

    base = OUT / "existing"
    audio_path = base / "episode.mp3"
    metadata_path = base / "episode.json"
    if not audio_path.is_file() or audio_path.stat().st_size < 100_000:
        raise RuntimeError("Recovered episode audio is missing or unexpectedly small.")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    title = metadata.get("title", "Not Guilty, Yet Sentenced to Life: Part 2")
    show_url = os.getenv("ACAST_SHOW_URL", "")
    state = os.getenv("ACAST_STORAGE_STATE", "")
    episode_url = os.getenv(
        "ACAST_EXISTING_EPISODE_URL",
        "https://open.acast.com/networks/68d25b71325b3a0ac83f88c4/shows/6b0a52871318d7444cd66152/episodes/6b1bd6cf418afd86e0471f05",
    )
    if not show_url or not state:
        raise RuntimeError("Acast show URL or saved browser session secret is missing.")

    inspection_dir = OUT / "inspection"
    inspection_dir.mkdir(parents=True, exist_ok=True)
    state_path = inspection_dir / "storage_state.json"
    state_path.write_text(state, encoding="utf-8")
    browser = None
    page = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=str(state_path))
            page = context.new_page()
            page.goto(episode_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

            title_field = page.get_by_placeholder("Episode Title")
            if not title_field.count() or title_field.first.input_value().strip() != title:
                raise RuntimeError("The target Acast episode URL did not open the expected draft title.")

            def read_audio_state():
                return page.evaluate("""() => {
                    const text = (document.body && document.body.innerText || '').replace(/\\s+/g, ' ').trim();
                    const buttons = [...document.querySelectorAll('button,[role="button"]')]
                        .filter(el => {
                            const r = el.getBoundingClientRect();
                            const s = getComputedStyle(el);
                            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                        })
                        .map(el => ({
                            text: (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 200),
                            aria: el.getAttribute('aria-label') || '',
                            disabled: !!el.disabled
                        })).slice(-35);
                    const fileInputs = [...document.querySelectorAll('input[type="file"]')].map(el => ({
                        accept: el.getAttribute('accept') || '',
                        files: [...(el.files || [])].map(file => ({name: file.name, size: file.size, type: file.type}))
                    }));
                    return {
                        text: text.slice(0, 7000),
                        encoding: /\\bencoding\\b/i.test(text),
                        encoded: /\\bencoded\\b/i.test(text),
                        hasChangeAudio: buttons.some(b => /change audio/i.test(b.text)),
                        uploadedToast: /file uploaded successfully/i.test(text),
                        buttons,
                        fileInputs
                    };
                }""")

            initial_state = read_audio_state()
            states = [{"elapsed_seconds": 0, **initial_state}]
            input_info = []
            if not (initial_state["encoded"] and not initial_state["encoding"] and initial_state["hasChangeAudio"]):
                file_inputs = page.locator('input[type="file"]')
                input_info = file_inputs.evaluate_all("""els => els.map((el, index) => {
                    const clean = value => (value || '').replace(/\\s+/g, ' ').trim().slice(0, 500);
                    let node = el.parentElement;
                    let context = '';
                    for (let depth = 0; node && depth < 6; depth++, node = node.parentElement) {
                        const text = clean(node.innerText || node.textContent);
                        if (text) { context = text; if (/audio|cover|episode/i.test(text)) break; }
                    }
                    const labels = [...document.querySelectorAll('label')]
                        .filter(label => label.htmlFor && label.htmlFor === el.id)
                        .map(label => clean(label.innerText || label.textContent)).join(' ');
                    return {
                        index,
                        accept: el.getAttribute('accept') || '',
                        aria: el.getAttribute('aria-label') || '',
                        name: el.getAttribute('name') || '',
                        labels,
                        context,
                        visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
                    };
                })""")

                def is_audio_input(item):
                    evidence = " ".join([
                        item.get("accept", ""), item.get("aria", ""),
                        item.get("name", ""), item.get("labels", ""), item.get("context", ""),
                    ]).lower()
                    return "audio" in evidence or ".mp3" in evidence or "mpeg" in evidence

                audio_inputs = [item for item in input_info if is_audio_input(item)]
                if len(audio_inputs) != 1:
                    raise RuntimeError(
                        "Could not identify exactly one audio input on the existing draft. "
                        f"Detected file inputs: {json.dumps(input_info)}"
                    )

                page.locator('input[type="file"]').nth(audio_inputs[0]["index"]).set_input_files(str(audio_path))
                print(f"Attached recovered MP3 to existing episode: {title} ({audio_path.stat().st_size} bytes)")

                # Acast exposes its actual 'Encoded' state in the Audio panel. The HTML player
                # element can report duration=0 even after this state has been reached.
                for elapsed in range(5, 181, 5):
                    page.wait_for_timeout(5000)
                    state_now = read_audio_state()
                    state_now["elapsed_seconds"] = elapsed
                    states.append(state_now)
                    if state_now["encoded"] and not state_now["encoding"] and state_now["hasChangeAudio"]:
                        break
                final_state = states[-1]
            else:
                final_state = initial_state

            if not (
                final_state.get("encoded")
                and not final_state.get("encoding")
                and final_state.get("hasChangeAudio")
            ):
                raise RuntimeError(
                    "Acast did not report the episode audio as fully Encoded. "
                    f"Last UI state: {json.dumps(final_state)}"
                )

            print("Acast audio status is Encoded. Opening Publish Settings for inspection.")
            next_button = page.locator("button").filter(has_text=re.compile("Next: Publish Settings", re.I))
            if not next_button.count() or next_button.first.is_disabled():
                raise RuntimeError("Acast's Next: Publish Settings control is missing or disabled.")
            next_button.first.click()
            page.wait_for_timeout(3000)

            settings_data = page.evaluate("""() => {
                const clean = value => (value || '').replace(/\\s+/g, ' ').trim().slice(0, 600);
                const visible = el => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                };
                const controls = [...document.querySelectorAll('button,[role="button"],input,textarea,select')]
                    .filter(visible).slice(0, 100).map(el => ({
                        tag: el.tagName.toLowerCase(),
                        type: clean(el.getAttribute('type')),
                        role: clean(el.getAttribute('role')),
                        text: clean(el.innerText || el.textContent),
                        aria: clean(el.getAttribute('aria-label')),
                        title: clean(el.getAttribute('title')),
                        placeholder: clean(el.getAttribute('placeholder')),
                        value: el.value ? clean(el.value) : '',
                        disabled: !!el.disabled
                    }));
                return {
                    title: clean(document.title),
                    url: location.origin + location.pathname,
                    visibleText: clean(document.body ? document.body.innerText : '').slice(0, 8000),
                    controls
                };
            }""")
            (inspection_dir / "publish_settings_inspection.json").write_text(
                json.dumps({
                    "episode_title": title,
                    "episode_url": episode_url,
                    "audio_file": audio_path.name,
                    "audio_bytes": audio_path.stat().st_size,
                    "initial_audio_state": initial_state,
                    "audio_states": states,
                    "file_input_detection": input_info,
                    "final_audio_state": final_state,
                    "publish_settings": settings_data,
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            page.screenshot(path=str(inspection_dir / "publish_settings_inspection.png"), full_page=False, timeout=15000)
            print(f"Publish Settings opened. Page: {settings_data.get('url')}")
            print("Inspection complete; no save or publish button was pressed.")
            context.close()
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        state_path.unlink(missing_ok=True)


def record_published_video(metadata):
    history = load_history()
    video_id = str(metadata.get("id", "")).strip()
    if video_id and video_id not in history["video_ids"]:
        history["video_ids"].append(video_id)
    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def read_acast_audio_state(page):
    return page.evaluate("""() => {
        const text = (document.body && document.body.innerText || '').replace(/\\s+/g, ' ').trim();
        const buttons = [...document.querySelectorAll('button,[role="button"]')];
        return {
            text: text.slice(0, 7000),
            encoding: /\\bencoding\\b/i.test(text),
            encoded: /\\bencoded\\b/i.test(text),
            hasChangeAudio: buttons.some(el =>
                (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase() === 'change audio'
            ),
            uploadError: /upload failed|failed to upload|unsupported audio|upload error/i.test(text)
        };
    }""")


def identify_audio_input(page):
    file_inputs = page.locator('input[type="file"]')
    input_info = file_inputs.evaluate_all("""els => els.map((el, index) => {
        const clean = value => (value || '').replace(/\\s+/g, ' ').trim().slice(0, 500);
        let node = el.parentElement;
        let context = '';
        for (let depth = 0; node && depth < 6; depth++, node = node.parentElement) {
            const text = clean(node.innerText || node.textContent);
            if (text) { context = text; if (/audio|cover|episode/i.test(text)) break; }
        }
        const labels = [...document.querySelectorAll('label')]
            .filter(label => label.htmlFor && label.htmlFor === el.id)
            .map(label => clean(label.innerText || label.textContent)).join(' ');
        return {
            index,
            accept: el.getAttribute('accept') || '',
            aria: el.getAttribute('aria-label') || '',
            name: el.getAttribute('name') || '',
            labels,
            context
        };
    })""")
    matches = []
    for item in input_info:
        evidence = " ".join([
            item.get("accept", ""), item.get("aria", ""),
            item.get("name", ""), item.get("labels", ""), item.get("context", ""),
        ]).lower()
        if "audio" in evidence or ".mp3" in evidence or "mpeg" in evidence:
            matches.append(item)
    if len(matches) != 1:
        raise RuntimeError(
            "Could not identify exactly one Acast audio input. "
            f"Detected file inputs: {json.dumps(input_info)}"
        )
    return file_inputs.nth(matches[0]["index"])


def upload_audio_and_wait_until_encoded(page, audio_path):
    current = read_acast_audio_state(page)
    if current.get("encoded") and not current.get("encoding") and current.get("hasChangeAudio"):
        print("Acast already shows the audio as Encoded; keeping the attached audio.")
        return current

    upload_trigger = page.get_by_text(re.compile(r"upload audio(?: file)?", re.I))
    if upload_trigger.count():
        try:
            upload_trigger.first.click(timeout=5000)
            page.wait_for_timeout(500)
        except Exception:
            pass

    audio_input = identify_audio_input(page)
    audio_input.set_input_files(str(audio_path))
    print(f"Selected MP3 for Acast: {audio_path.name} ({audio_path.stat().st_size} bytes)")

    # Acast exposes the authoritative state as the 'Encoded' badge.
    # Large MP3 uploads can take longer than the default used by the other shows.
    try:
        timeout_seconds = int(os.getenv("ACAST_AUDIO_ENCODING_TIMEOUT_SECONDS", "1800"))
    except (TypeError, ValueError):
        timeout_seconds = 180
    timeout_seconds = min(max(timeout_seconds, 60), 3600)

    for elapsed in range(0, timeout_seconds + 1, 5):
        if elapsed:
            page.wait_for_timeout(5000)
        state = read_acast_audio_state(page)
        if state.get("uploadError"):
            raise RuntimeError("Acast displayed an audio upload error.")
        if state.get("encoded") and not state.get("encoding") and state.get("hasChangeAudio"):
            print(f"Acast audio is Encoded (confirmed after {elapsed} seconds).")
            return state
        if elapsed and elapsed % 30 == 0:
            print(
                "Acast is still processing audio: "
                f"encoding={state.get('encoding')}, encoded={state.get('encoded')}; "
                f"elapsed={elapsed}s/{timeout_seconds}s"
            )

    raise RuntimeError(
        f"Acast did not show the audio as Encoded within {timeout_seconds} seconds. "
        f"Last state: {json.dumps(read_acast_audio_state(page))}"
    )


def persist_audio_changes_on_same_episode(page, title):
    """Save audio, reopen the actual episode record, and verify the encoded file survived."""
    edit_url = page.url
    state = read_acast_audio_state(page)
    if not (
        state.get("encoded")
        and not state.get("encoding")
        and state.get("hasChangeAudio")
    ):
        raise RuntimeError(
            "Acast did not show a fully Encoded audio file before saving. "
            f"Current state: {json.dumps(state)}"
        )

    direct_publish = os.getenv("ACAST_DIRECT_PUBLISH", "false").strip().lower() in ("1", "true", "yes")
    next_button = page.locator("button").filter(
        has_text=re.compile(r"Next:\s*Publish Settings", re.I)
    )
    if direct_publish and next_button.count() and not next_button.first.is_disabled():
        print("Acast episode editor: using Next: Publish Settings for direct publication.")
        next_button.first.click()
        page.wait_for_timeout(3000)
        settings_text = page.locator("body").inner_text()
        if re.search(r"Publish Date\s+Now", settings_text, re.I):
            print("Acast Publish Settings confirms the publish date is Now.")
            return page
        raise RuntimeError(
            "Acast advanced from Episode Details but did not show Publish Date Now. "
            "Refusing to publish with an unverified schedule. "
            f"Page URL: {page.url}; visible text: {settings_text[:1800]}"
        )

    save_button = page.locator("button").filter(has_text=re.compile(r"Save as draft", re.I))
    button_state = page.evaluate("""() => {
        const clean = value => (value || '').replace(/\s+/g, ' ').trim().slice(0, 300);
        const matching = [...document.querySelectorAll('button')].filter(el =>
            clean(el.innerText || el.textContent).toLowerCase() === 'save as draft'
        );
        const fields = [...document.querySelectorAll('input:not([type="hidden"]),textarea,select')].map(el => ({
            tag: el.tagName.toLowerCase(),
            type: el.getAttribute('type') || '',
            placeholder: el.getAttribute('placeholder') || '',
            required: !!el.required,
            disabled: !!el.disabled,
            valueLength: String(el.value || '').length,
            valid: typeof el.checkValidity === 'function' ? el.checkValidity() : true
        }));
        const forms = [...document.querySelectorAll('form')].map(form => ({
            valid: form.checkValidity(),
            noValidate: !!form.noValidate,
            invalidFields: [...form.querySelectorAll('input,textarea,select')]
                .filter(el => typeof el.checkValidity === 'function' && !el.checkValidity())
                .map(el => ({
                    placeholder: el.getAttribute('placeholder') || '',
                    type: el.getAttribute('type') || '',
                    required: !!el.required,
                    message: clean(el.validationMessage)
                }))
        }));
        return {
            saveButtons: matching.map(el => ({
                disabled: !!el.disabled,
                ariaDisabled: el.getAttribute('aria-disabled') || '',
                className: typeof el.className === 'string' ? el.className : ''
            })),
            fields,
            forms,
            shareWarning: /you can share your episode once it has an audio file/i.test(document.body ? document.body.innerText : ''),
            visibleText: clean(document.body ? document.body.innerText : '').slice(0, 2500)
        };
    }""")
    diagnostics_dir = OUT / "diagnostics"
    diagnostics_dir.mkdir(parents=True, exist_ok=True)
    (diagnostics_dir / "save_button_diagnostics.json").write_text(
        json.dumps(button_state, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not save_button.count():
        raise RuntimeError(
            "Acast's visible Save as draft native button was not found. "
            f"Button and form diagnostics: {json.dumps(button_state)}"
        )
    if save_button.last.is_disabled():
        next_button = page.locator("button").filter(
            has_text=re.compile(r"Next:\s*Publish Settings", re.I)
        )
        if direct_publish and next_button.count() and not next_button.first.is_disabled():
            print("Acast disables Save as draft; advancing to Publish Settings for direct publication.")
            next_button.first.click()
            page.wait_for_timeout(3000)
            settings_text = page.locator("body").inner_text()
            if re.search(r"Publish Date\s+Now", settings_text, re.I):
                print("Acast Publish Settings confirms the publish date is Now.")
                return page
            raise RuntimeError(
                "Acast advanced to Publish Settings but did not show Publish Date Now. "
                "Refusing to publish with an unverified schedule. "
                f"Page URL: {page.url}; visible text: {settings_text[:1800]}"
            )
        raise RuntimeError(
            "Acast's Save as draft is disabled and the direct Publish Settings path is unavailable. "
            f"Button and form diagnostics: {json.dumps(button_state)}"
        )

    print("Saving encoded audio in Acast before live publication.")
    save_button.last.click()
    page.wait_for_timeout(3500)

    # /episodes/new is a temporary form route, not the saved episode record.
    # Resolve the new draft from this show's episode list before verifying audio.
    if re.search(r"/episodes/new/?$", urlparse(edit_url).path, re.I):
        show_url = os.getenv("ACAST_SHOW_URL", "")
        if not show_url:
            raise RuntimeError("Missing ACAST_SHOW_URL while locating the newly saved episode.")
        found = False
        list_text = ""
        for attempt in range(12):
            page.goto(show_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2500)
            list_text = page.locator("body").inner_text()
            title_key = title[:45].strip()
            row = page.locator("tr.ant-table-row").filter(
                has_text=re.compile(re.escape(title_key), re.I)
            ).first
            if row.count():
                hrefs = row.locator("a[href*='/episodes/']").evaluate_all(
                    "els => els.map(a => a.href)"
                )
                candidate_url = next(
                    (
                        href for href in hrefs
                        if not re.search(r"/episodes/new/?$", urlparse(href).path, re.I)
                    ),
                    None,
                )
                if candidate_url:
                    page.goto(candidate_url, wait_until="domcontentloaded", timeout=60000)
                else:
                    before_pages = len(page.context.pages)
                    row.click()
                    page.wait_for_timeout(3500)
                    if len(page.context.pages) > before_pages:
                        page = page.context.pages[-1]
                found = True
                break
        if not found:
            raise RuntimeError(
                "Acast saved the New Episode form, but the matching episode row did not appear "
                f"on the show's episode list. Expected title: {title!r}; "
                f"last visible list text: {list_text[:1800]}"
            )
        if re.search(r"/episodes/new/?$", urlparse(page.url).path, re.I):
            raise RuntimeError(
                "Acast's matching saved episode row did not open a permanent episode URL. "
                f"Current URL: {page.url}; list text: {list_text[:1200]}"
            )
        edit_url = page.url
        print(f"Located saved Acast episode record: {edit_url}")
    else:
        page.goto(edit_url, wait_until="domcontentloaded", timeout=60000)

    try:
        page.get_by_text(title, exact=True).wait_for(state="visible", timeout=30000)
    except Exception:
        page.wait_for_timeout(5000)
    body_text = page.locator("body").inner_text()
    if title not in body_text:
        raise RuntimeError(
            "After saving, Acast did not reopen the expected episode title. "
            f"Expected {title!r}; current URL: {page.url}; page text: {body_text[:1200]}"
        )
    reloaded = read_acast_audio_state(page)
    if not (
        reloaded.get("encoded")
        and not reloaded.get("encoding")
        and reloaded.get("hasChangeAudio")
    ):
        raise RuntimeError(
            "Acast did not retain the encoded audio after saving the episode. "
            f"Reloaded state: {json.dumps(reloaded)}"
        )
    if re.search(
        r"you can share your episode once it has an audio file",
        body_text,
        re.I,
    ):
        raise RuntimeError(
            "Acast still reports no audio attached after saving. "
            "Refusing to publish an incomplete episode."
        )
    print("Verified: the saved Acast episode retained its encoded audio after reload.")
    return page



def repair_unavailable_episode_alias(page, metadata, title):
    """Repair only an Acast-generated episode alias that Acast reports as unavailable."""
    body_text = page.locator("body").inner_text()

    publish_button = page.get_by_role("button", name=re.compile("^Publish$", re.I))
    if (
        re.search(r"Publish Date\s+Now", body_text, re.I)
        and publish_button.count()
        and publish_button.first.is_disabled()
    ):
        back_button = page.get_by_role(
            "button", name=re.compile(r"Back:\s*Episode details", re.I)
        )
        if back_button.count() and not back_button.first.is_disabled():
            back_button.first.click()
            page.wait_for_timeout(1500)
            body_text = page.locator("body").inner_text()

    if not re.search(r"This alias is not available", body_text, re.I):
        return page

    alias_field = page.locator('input[placeholder="my-episode-alias"]')
    if not alias_field.count():
        raise RuntimeError(
            "Acast rejected the default episode alias, but its Episode Alias field "
            "was not available for a safe correction."
        )

    source_id = str(metadata.get("id") or metadata.get("video_id") or title)
    suffix = "-" + hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:10]
    title_slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    unique_alias = title_slug[:60 - len(suffix)].rstrip("-") + suffix

    alias_field.first.fill(unique_alias)
    alias_field.first.press("Tab")
    page.wait_for_timeout(1000)
    alias_error = page.get_by_text("This alias is not available", exact=True)
    try:
        alias_error.wait_for(state="hidden", timeout=12000)
    except Exception:
        pass
    body_text = page.locator("body").inner_text()
    if re.search(r"This alias is not available", body_text, re.I):
        raise RuntimeError(
            "Acast still rejects the source-specific episode alias after correction. "
            f"Alias attempted: {unique_alias!r}; visible validation: {body_text[-1200:]}"
        )

    print(
        "Acast rejected its default episode alias; replaced it with a unique "
        f"source-keyed alias: {unique_alias}"
    )
    return page


def fill_episode_metadata(page, metadata, title):
    """Fill the episode summary from the official feed before Acast validates publication."""
    title_field = page.locator('input[placeholder="Episode Title"]')
    if title_field.count() and title_field.first.is_visible():
        current_title = title_field.first.input_value().strip()
        if current_title != title:
            title_field.first.fill(title)
            title_field.first.press("Tab")

    raw_summary = str(metadata.get("description") or metadata.get("summary") or "").strip()
    summary = html.unescape(re.sub(r"<[^>]+>", " ", raw_summary))
    summary = re.sub(r"\s+", " ", summary).strip()
    if not summary:
        publisher = str(metadata.get("publisher") or "the publisher").strip()
        summary = f"Audio episode from {publisher}: {title}."
    summary = summary[:3500]

    fields = page.locator('textarea, [contenteditable="true"], [role="textbox"]')
    for field in fields.all():
        try:
            if not field.is_visible() or not field.is_enabled():
                continue
            attrs = field.evaluate("""el => {
                const clean = value => (value || '').replace(/\s+/g, ' ').trim().slice(0, 300);
                const parent = el.closest('.ant-form-item,.form-group,[data-field],label') || el.parentElement;
                return {
                    placeholder: clean(el.getAttribute('placeholder')),
                    aria: clean(el.getAttribute('aria-label')),
                    name: clean(el.getAttribute('name')),
                    label: clean(parent ? (parent.innerText || parent.textContent) : '')
                };
            }""")
            evidence = " ".join(str(value) for value in attrs.values()).lower()
            if not re.search(r"\b(summary|description)\b", evidence):
                continue
            current = field.input_value() if field.evaluate("el => el.tagName.toLowerCase() === 'textarea'") else field.inner_text()
            if not current.strip():
                field.fill(summary)
                field.press("Tab")
                page.wait_for_timeout(500)
                print("Filled the Acast episode Summary from the official feed metadata.")
            else:
                print("Acast episode Summary is already populated; leaving it unchanged.")
            return True
        except Exception as exc:
            print(f"Could not populate the Acast episode Summary field: {exc}")
    print("Acast episode Summary field was not exposed; continuing with Acast's own validation.")
    return False


def publish_now_and_verify(page, show_url, title, metadata):
    page = repair_unavailable_episode_alias(page, metadata, title)
    settings_text = page.locator("body").inner_text()
    if not re.search(r"Publish Date\s+Now", settings_text, re.I):
        next_button = page.locator("button").filter(
            has_text=re.compile(r"Next:\s*Publish Settings", re.I)
        )
        if not next_button.count() or next_button.first.is_disabled():
            raise RuntimeError("Acast's Next: Publish Settings button is missing or disabled.")
        next_button.first.click()
        page.wait_for_timeout(2500)
        settings_text = page.locator("body").inner_text()

    if not re.search(r"Publish Date\s+Now", settings_text, re.I):
        raise RuntimeError(
            "Acast Publish Settings did not confirm the publish date is Now. "
            "Refusing to schedule the episode instead."
        )

    def visible_publish_buttons():
        return page.evaluate("""() => {
            const visible = el => {
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 &&
                    s.display !== 'none' && s.visibility !== 'hidden';
            };
            return [...document.querySelectorAll('button')].map((el, index) => ({
                index,
                text: (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim(),
                disabled: !!el.disabled,
                ariaDisabled: el.getAttribute('aria-disabled') || '',
                visible: visible(el),
                className: typeof el.className === 'string' ? el.className : ''
            })).filter(item => item.visible && /^Publish$/i.test(item.text));
        }""")

    button_state = visible_publish_buttons()
    enabled_candidates = [
        item for item in button_state
        if not item.get("disabled") and item.get("ariaDisabled", "").lower() != "true"
    ]

    if not enabled_candidates:
        back_button = page.get_by_role(
            "button", name=re.compile(r"Back:\s*Episode details", re.I)
        )
        if not back_button.count() or back_button.first.is_disabled():
            raise RuntimeError(
                "Acast's Publish control is disabled and the Episode details back control is unavailable. "
                f"Visible Publish buttons: {json.dumps(button_state)}"
            )

        back_button.first.click()
        page.wait_for_timeout(1500)
        title_field = page.locator('input[placeholder="Episode Title"]')
        try:
            title_field.wait_for(state="visible", timeout=15000)
        except Exception as exc:
            raise RuntimeError(
                "Acast did not return to Episode details after the disabled Publish control. "
                f"Current page: {page.url}; visible text: {page.locator('body').inner_text()[:1800]}"
            ) from exc

        # Re-apply the real title and official-feed summary, then run Acast's
        # validation again. This also handles aliases repaired on an earlier pass.
        details_text = page.locator("body").inner_text()
        if re.search(r"This alias is not available", details_text, re.I):
            page = repair_unavailable_episode_alias(page, metadata, title)
        fill_episode_metadata(page, metadata, title)
        page.wait_for_timeout(1000)

        details_snapshot = page.evaluate("""() => {
            const visible = el => {
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 &&
                    s.display !== 'none' && s.visibility !== 'hidden';
            };
            const clean = value => (value || '').replace(/\s+/g, ' ').trim().slice(0, 400);
            const fields = [...document.querySelectorAll('input,textarea,select,[contenteditable="true"],[role="textbox"]')]
                .filter(visible).map(el => {
                    const parent = el.closest('.ant-form-item,.form-group,[data-field],label') || el.parentElement;
                    return {
                        tag: el.tagName.toLowerCase(),
                        type: clean(el.getAttribute('type')),
                        placeholder: clean(el.getAttribute('placeholder')),
                        name: clean(el.getAttribute('name')),
                        label: clean(parent ? (parent.innerText || parent.textContent) : ''),
                        valueLength: String(el.value || el.innerText || '').length,
                        disabled: !!el.disabled,
                        ariaInvalid: clean(el.getAttribute('aria-invalid'))
                    };
                });
            const errors = [...document.querySelectorAll(
                '[role="alert"],.ant-form-item-explain-error,.ant-form-item-has-error,.error,.field-error'
            )].filter(visible).map(el => clean(el.innerText || el.textContent)).filter(Boolean);
            return {pageText: clean(document.body ? document.body.innerText : '').slice(0, 5000), fields, errors};
        }""")

        next_button = page.get_by_role(
            "button", name=re.compile(r"Next:\s*Publish Settings", re.I)
        )
        if not next_button.count() or next_button.first.is_disabled():
            raise RuntimeError(
                "Acast still disables Next: Publish Settings after episode metadata was checked. "
                f"Episode details: {json.dumps(details_snapshot)}"
            )
        next_button.first.click()
        page.wait_for_timeout(2500)
        settings_text = page.locator("body").inner_text()
        if not re.search(r"Publish Date\s+Now", settings_text, re.I):
            raise RuntimeError(
                "Acast did not return to Publish Settings with Publish Date Now after metadata validation. "
                f"Page text: {settings_text[:1800]}"
            )

        # Always re-query the live DOM after returning to Publishing Settings.
        # Never reuse the earlier disabled button state or click a disabled control.
        button_state = visible_publish_buttons()
        enabled_candidates = [
            item for item in button_state
            if not item.get("disabled") and item.get("ariaDisabled", "").lower() != "true"
        ]
        if not enabled_candidates:
            validation = {
                "publish_buttons": button_state,
                "episode_details": details_snapshot,
                "publish_settings_text": settings_text[:3000],
            }
            diagnostics_dir = OUT / "diagnostics"
            diagnostics_dir.mkdir(parents=True, exist_ok=True)
            (diagnostics_dir / "publish_validation.json").write_text(
                json.dumps(validation, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            page.screenshot(
                path=str(diagnostics_dir / "publish_validation.png"),
                full_page=True,
            )
            raise RuntimeError(
                "Acast's live Publish button remains disabled after the episode details were revalidated. "
                f"Validation summary: {json.dumps(validation)[:6000]}"
            )
        print("Acast enabled Publish after returning to Episode details and revalidating metadata.")

    # Re-check the actual button immediately before clicking it.
    publish_button = page.locator("button").filter(has_text=re.compile(r"^Publish$", re.I))
    if not publish_button.count() or publish_button.last.is_disabled():
        raise RuntimeError("Acast's Publish button became disabled before the click; refusing to bypass validation.")
    publish_button.last.click()
    page.wait_for_timeout(2500)

    # Some Acast accounts may show a second confirmation dialog.
    dialogs = page.get_by_role("dialog")
    if dialogs.count():
        confirm = dialogs.last.get_by_role(
            "button", name=re.compile(r"^Publish(?: now)?$", re.I)
        )
        if confirm.count() and not confirm.last.is_disabled():
            confirm.last.click()
            page.wait_for_timeout(2500)

    # Confirm the episode's status in the show's episode list before recording history.
    row_text = ""
    for attempt in range(7):
        page.goto(show_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        row_text = page.evaluate("""(targetTitle) => {
            const clean = value => (value || '').replace(/\s+/g, ' ').trim();
            const row = [...document.querySelectorAll('tr.ant-table-row')].find(el =>
                clean(el.innerText).toLowerCase().includes(targetTitle.toLowerCase())
            );
            return row ? clean(row.innerText) : '';
        }""", title[:45].strip())
        if re.search(r"\bPublished\b", row_text, re.I):
            break
        if re.search(r"\bScheduled\b", row_text, re.I):
            raise RuntimeError(
                f"Acast marked the episode as Scheduled, not Published: {row_text}"
            )
        if attempt < 6:
            page.wait_for_timeout(3000)

    if not re.search(r"\bPublished\b", row_text, re.I):
        raise RuntimeError(
            "Acast Publish was clicked, but the episode list did not confirm Published. "
            f"Last matching row: {row_text or '[no matching row found]'}"
        )

    record_published_video(metadata)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "acast_published.json").write_text(
        json.dumps(
            {
                "video_id": str(metadata.get("id", "")),
                "title": title,
                "status": "published",
                "episode_row": row_text,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Acast confirmed live publication: {row_text}")


def _assert_authenticated_acast_dashboard(page, destination_url=None):
    # Acast is a client-rendered SPA. A navigation to open.acast.com can report
    # DOMContentLoaded before its auth bootstrap redirects an expired session
    # to login.acast.com. Settle that redirect before deciding the session is valid.
    try:
        page.wait_for_timeout(3500)
    except Exception:
        pass

    current_host = (urlparse(page.url or "").hostname or "").lower()
    if current_host == "login.acast.com":
        ensure_acast_authenticated(page, destination_url)
        current_host = (urlparse(page.url or "").hostname or "").lower()

    # Recheck after login recovery and after the dashboard has had time to load.
    try:
        page.wait_for_timeout(1500)
    except Exception:
        pass
    current_host = (urlparse(page.url or "").hostname or "").lower()
    if current_host == "login.acast.com":
        ensure_acast_authenticated(page, destination_url)
        current_host = (urlparse(page.url or "").hostname or "").lower()

    if current_host != "open.acast.com":
        raise RuntimeError(
            "ACAST_DASHBOARD_UNAVAILABLE: expected the authenticated Acast dashboard, "
            f"but the browser reached {current_host or 'an unknown host'}. No episode was created."
        )


def _run_live_publish(metadata, audio_path, existing_episode_url=None):
    from playwright.sync_api import sync_playwright

    email = os.getenv("ACAST_EMAIL", "")
    password = os.getenv("ACAST_PASSWORD", "")
    show_url = os.getenv("ACAST_SHOW_URL", "")
    state = os.getenv("ACAST_STORAGE_STATE", "")
    if not show_url:
        raise RuntimeError("Missing ACAST_SHOW_URL GitHub secret.")
    if not state and (not email or not password):
        raise RuntimeError("Set ACAST_STORAGE_STATE, or ACAST_EMAIL and ACAST_PASSWORD, in GitHub Secrets.")
    if not audio_path.is_file() or audio_path.stat().st_size < 100_000:
        raise RuntimeError("The MP3 is missing or unexpectedly small; refusing to publish an incomplete episode.")

    OUT.mkdir(parents=True, exist_ok=True)
    state_path = OUT / "storage_state.json"
    if SESSION_STORAGE.is_file():
        # Use the rolling encrypted session restored by the workflow. It is
        # newer than the original ACAST_STORAGE_STATE bootstrap secret.
        state_path.write_text(SESSION_STORAGE.read_text(encoding="utf-8"), encoding="utf-8")
    elif state:
        # Backward-compatible bootstrap for standalone workflows that have
        # not yet restored the encrypted shared session.
        state_path.write_text(state, encoding="utf-8")
    has_storage_state = state_path.is_file()
    if not has_storage_state and not (email and password):
        raise RuntimeError(
            "No usable Acast session or account credentials were supplied to this publisher."
        )
    browser = None
    context = None
    page = None
    diagnostics_written = False
    authenticated_dashboard_seen = False
    stage = "launch browser"
    title = str(metadata.get("title", "")).strip()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context_args = {"storage_state": str(state_path)} if has_storage_state else {}
            context = browser.new_context(**context_args)
            page = context.new_page()
            try:
                if existing_episode_url:
                    stage = "open existing Acast episode"
                    page.goto(existing_episode_url, wait_until="domcontentloaded", timeout=60000)
                    _assert_authenticated_acast_dashboard(page, existing_episode_url)
                    authenticated_dashboard_seen = True
                    # Acast's CMS is a client-rendered SPA; wait for the episode record,
                    # not merely the outer application shell.
                    try:
                        page.get_by_text(title, exact=True).wait_for(state="visible", timeout=30000)
                    except Exception:
                        page.wait_for_timeout(5000)
                    existing_text = page.locator("body").inner_text()
                    if title in existing_text and re.search(r"\bPublished\b", existing_text, re.I):
                        record_published_video(metadata)
                        (OUT / "acast_published.json").write_text(
                            json.dumps(
                                {
                                    "video_id": str(metadata.get("id", "")),
                                    "title": title,
                                    "status": "published",
                                    "already_published": True,
                                },
                                ensure_ascii=False,
                                indent=2,
                            ),
                            encoding="utf-8",
                        )
                        print(f"Acast already confirms this episode is Published; no re-upload or duplicate publish: {title}")

                        return
                else:
                    stage = "open Acast show page"
                    page.goto(show_url, wait_until="domcontentloaded", timeout=60000)
                    _assert_authenticated_acast_dashboard(page, show_url)
                    authenticated_dashboard_seen = True
                    page.wait_for_timeout(2500)

                    # A previous attempt may have saved the episode but failed during
                    # verification. Reuse that draft rather than creating a duplicate.
                    title_key = title[:45].strip()
                    matching_row = page.locator("tr.ant-table-row").filter(
                        has_text=re.compile(re.escape(title_key), re.I)
                    ).first
                    if matching_row.count():
                        existing_row_text = matching_row.inner_text()
                        if re.search(r"\bPublished\b", existing_row_text, re.I):
                            record_published_video(metadata)
                            (OUT / "acast_published.json").write_text(
                                json.dumps(
                                    {
                                        "video_id": str(metadata.get("id", "")),
                                        "title": title,
                                        "status": "published",
                                        "already_published": True,
                                        "episode_row": existing_row_text,
                                    },
                                    ensure_ascii=False,
                                    indent=2,
                                ),
                                encoding="utf-8",
                            )
                            print(f"Acast already has this episode Published; no duplicate created: {title}")

                            return

                        hrefs = matching_row.locator("a[href*='/episodes/']").evaluate_all(
                            "els => els.map(a => a.href)"
                        )
                        existing_url = next(
                            (
                                href for href in hrefs
                                if not re.search(r"/episodes/new/?$", urlparse(href).path, re.I)
                            ),
                            None,
                        )
                        if existing_url:
                            page.goto(existing_url, wait_until="domcontentloaded", timeout=60000)
                            _assert_authenticated_acast_dashboard(page, existing_url)
                            authenticated_dashboard_seen = True
                        else:
                            before_pages = len(context.pages)
                            matching_row.click()
                            page.wait_for_timeout(3500)
                            if len(context.pages) > before_pages:
                                page = context.pages[-1]
                        existing_episode_url = page.url
                        print(f"Reusing matching saved Acast episode instead of creating a duplicate: {existing_episode_url}")
                    else:
                        stage = "create new Acast episode"
                        # Acast has changed the control markup across dashboard releases.
                        # Try accessible button, link, and visible text variants before failing.
                        new_episode_candidates = [
                            page.get_by_role("button", name=re.compile(r"new\\s+episode", re.I)).first,
                            page.get_by_role("link", name=re.compile(r"new\\s+episode", re.I)).first,
                            page.locator('a[href*="/episodes/new"]').first,
                            page.locator('button:has-text("New episode")').first,
                            page.get_by_text(re.compile(r"^new\\s+episode$", re.I)).first,
                        ]
                        clicked_new_episode = False
                        for candidate_locator in new_episode_candidates:
                            try:
                                if candidate_locator.count() and candidate_locator.is_visible():
                                    candidate_locator.click(timeout=10000)
                                    clicked_new_episode = True
                                    break
                            except Exception:
                                continue
                        if not clicked_new_episode:
                            try:
                                controls = page.locator("button, a").evaluate_all(
                                    "els => els.map(el => ({tag: el.tagName, text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0,120), href: el.href || ''})).slice(0,80)"
                                )
                            except Exception:
                                controls = []
                            raise RuntimeError(
                                "Could not locate Acast's New episode control. "
                                f"URL={page.url}; title={page.title()}; "
                                f"body={page.locator('body').inner_text()[:1800]!r}; "
                                f"controls={controls!r}"
                            )
                        page.wait_for_timeout(1500)
                        if len(context.pages) > 1:
                            page = context.pages[-1]

                stage = "verify existing episode or new episode form"
                _assert_authenticated_acast_dashboard(
                    page, existing_episode_url or show_url
                )
                authenticated_dashboard_seen = True
                page.wait_for_timeout(2500)
                body_text = page.locator("body").inner_text()
                if existing_episode_url and title not in body_text:
                    raise RuntimeError(
                        "The existing Acast episode page did not contain the expected title. "
                        f"Page URL: {page.url}; page title: {page.title()}; "
                        f"visible text: {body_text[:1000]}"
                    )

                # If this exact episode was already published by an earlier successful run,
                # do not re-upload or try to save/publish it again. Just repair history.
                if existing_episode_url and re.search(r"\bPublished\b", body_text, re.I):
                    record_published_video(metadata)
                    (OUT / "acast_published.json").write_text(
                        json.dumps(
                            {
                                "video_id": str(metadata.get("id", "")),
                                "title": title,
                                "status": "published",
                                "already_published": True,
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                    print(f"Acast already shows this episode as Published; leaving it unchanged: {title}")

                    return

                title_field = page.locator('input[placeholder="Episode Title"]')
                already_on_publish_settings = bool(
                    existing_episode_url
                    and re.search(r"Publish Date\s+Now", body_text, re.I)
                    and page.get_by_role("button", name=re.compile("^Publish$", re.I)).count()
                )

                if not already_on_publish_settings:
                    if existing_episode_url:
                        # Acast can briefly render the heading before the title editor mounts.
                        try:
                            title_field.wait_for(state="attached", timeout=10000)
                        except Exception:
                            pass
                        if title_field.count():
                            current_title = title_field.first.input_value().strip()
                            if current_title and current_title != title:
                                raise RuntimeError(
                                    "The existing Acast episode editor opened a different title. "
                                    f"Expected {title!r}, found {current_title!r}."
                                )
                            if not current_title:
                                title_field.first.fill(title)
                        elif title not in body_text:
                            raise RuntimeError(
                                "The existing Acast episode title could not be verified. "
                                f"Page URL: {page.url}; visible text: {body_text[:1200]}"
                            )
                    else:
                        try:
                            title_field.wait_for(state="visible", timeout=10000)
                        except Exception as exc:
                            raise RuntimeError(
                                "Acast's Episode Title field was not found for the new episode. "
                                f"Page URL: {page.url}; visible text: {body_text[:1200]}"
                            ) from exc
                        title_field.first.fill(title)

                    stage = "upload and encode complete MP3"
                    upload_audio_and_wait_until_encoded(page, audio_path)

                    # Match the original successful creation flow: re-apply the same title
                    # after the file upload so Acast marks the existing episode form dirty.
                    title_field = page.locator('input[placeholder="Episode Title"]')
                    if title_field.count():
                        title_field.first.fill(title)
                        page.wait_for_timeout(1000)

                    stage = "save audio to existing episode and verify attachment"
                    page = persist_audio_changes_on_same_episode(page, title)
                else:
                    print("Existing episode is already on Publish Settings; continuing to Publish.")

                stage = "publish episode live now and verify status"
                publish_now_and_verify(page, show_url, title, metadata)

            except Exception as exc:
                capture_acast_failure_diagnostics(page, stage, exc)
                diagnostics_written = True
                raise

    finally:
        # Persist refreshed cookies only after the publishing flow has passed
        # the authenticated-dashboard guard. Use one shared path so CBS/Fox/FRONTLINE
        # cannot hide the rotated state inside their publisher-specific output folders.
        if context is not None and page is not None and authenticated_dashboard_seen:
            try:
                parsed_page = urlparse(page.url or "")
                if parsed_page.hostname == "open.acast.com":
                    ROTATED_SESSION_STORAGE.parent.mkdir(parents=True, exist_ok=True)
                    context.storage_state(path=str(ROTATED_SESSION_STORAGE))
                    print("ACAST_SESSION_ROTATED: authenticated browser state captured for encrypted persistence.")
                else:
                    print("ACAST_SESSION_NOT_ROTATED: browser left the authenticated Acast dashboard.")
            except Exception as session_error:
                print("ACAST_SESSION_NOT_ROTATED: could not safely capture authenticated browser state:", type(session_error).__name__)
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        try:
            state_path.unlink(missing_ok=True)
        except OSError:
            pass

def publish_existing_episode():
    base = OUT / "existing"
    audio_path = base / "episode.mp3"
    metadata_path = base / "episode.json"
    if not metadata_path.is_file():
        raise RuntimeError("The original episode metadata could not be restored.")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    episode_url = os.getenv(
        "ACAST_EXISTING_EPISODE_URL",
        "https://open.acast.com/networks/68d25b71325b3a0ac83f88c4/shows/6b0a52871318d7444cd66152/episodes/6b1bd6cf418afd86e0471f05",
    )
    _run_live_publish(metadata, audio_path, existing_episode_url=episode_url)


def publish():
    metadata = json.loads((OUT / "episode.json").read_text(encoding="utf-8"))
    _run_live_publish(metadata, OUT / "episode.mp3")



if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"prepare", "publish", "inspect", "probe-existing-audio", "publish-existing-episode"}:
        raise SystemExit("Usage: python acast_video_publisher.py prepare|publish|inspect|probe-existing-audio|publish-existing-episode")
    if sys.argv[1] == "prepare":
        prepare()
    elif sys.argv[1] == "inspect":
        inspect_existing_draft()
    elif sys.argv[1] == "probe-existing-audio":
        probe_existing_audio_upload()
    elif sys.argv[1] == "publish-existing-episode":
        publish_existing_episode()
    else:
        publish()
