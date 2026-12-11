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
            next_button = page.get_by_role("button", name=re.compile("Next: Publish Settings", re.I))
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

    OUT.mkdir(parents=True, exist_ok=True)
    state_path = OUT / "storage_state.json"
    browser = None
    page = None
    stage = "launch browser"
    diagnostics_written = False

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
                context_args = {}
                if state:
                    state_path.write_text(state, encoding="utf-8")
                    context_args["storage_state"] = str(state_path)
                context = browser.new_context(**context_args)
                page = context.new_page()

                stage = "open Acast show page"
                page.goto(show_url, wait_until="domcontentloaded", timeout=60000)

                # Login is attempted only when Acast presents a recognizable login form.
                stage = "inspect or complete Acast login"
                if page.get_by_label(re.compile("email", re.I)).count() and email:
                    page.get_by_label(re.compile("email", re.I)).first.fill(email)
                    if page.get_by_label(re.compile("password", re.I)).count() and password:
                        page.get_by_label(re.compile("password", re.I)).first.fill(password)
                        page.get_by_role(
                            "button",
                            name=re.compile("log in|sign in|continue", re.I),
                        ).first.click()
                        page.wait_for_load_state("domcontentloaded", timeout=60000)

                stage = "check for Acast verification challenge"
                if page.get_by_text(
                    re.compile("verify|two.factor|authentication code|check your email", re.I)
                ).count():
                    raise RuntimeError(
                        "Acast requires an interactive verification step. "
                        "A saved ACAST_STORAGE_STATE session may be needed."
                    )

                stage = "locate and open New Episode"
                page.get_by_role("button", name=re.compile("new episode", re.I)).first.click()
                page.wait_for_load_state("domcontentloaded")

                stage = "locate audio upload control"
                if not audio_path.is_file() or audio_path.stat().st_size < 100_000:
                    raise RuntimeError(
                        "The prepared MP3 is missing or unexpectedly small; refusing to create an empty draft."
                    )

                # Trigger the audio-specific chooser where available. Acast can render
                # other file inputs (for example cover art), so never blindly use input[0].
                upload_trigger = page.get_by_text(
                    re.compile(r"upload audio(?: file)?", re.I)
                )
                upload_trigger_clicked = False
                if upload_trigger.count():
                    try:
                        upload_trigger.first.click(timeout=5000)
                        upload_trigger_clicked = True
                        page.wait_for_timeout(1000)
                    except Exception:
                        pass

                file_inputs = page.locator('input[type="file"]')
                input_info = file_inputs.evaluate_all("""els => els.map((el, index) => {
                    const labels = [...document.querySelectorAll('label')]
                        .filter(label => label.htmlFor && label.htmlFor === el.id)
                        .map(label => (label.innerText || label.textContent || '').trim())
                        .join(' ');
                    let node = el.parentElement;
                    let context = '';
                    for (let depth = 0; node && depth < 4; depth++, node = node.parentElement) {
                        const text = (node.innerText || '').trim();
                        if (text) { context = text.slice(0, 500); break; }
                    }
                    return {
                        index,
                        accept: el.getAttribute('accept') || '',
                        aria: el.getAttribute('aria-label') || '',
                        label: labels,
                        context,
                        visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
                    };
                })""") if file_inputs.count() else []

                def indicates_audio(item):
                    evidence = " ".join([
                        item.get("accept", ""),
                        item.get("aria", ""),
                        item.get("label", ""),
                        item.get("context", ""),
                    ]).lower()
                    return (
                        "audio" in evidence
                        or ".mp3" in evidence
                        or "mpeg" in evidence
                        or "audio/mpeg" in evidence
                    )

                audio_inputs = [item for item in input_info if indicates_audio(item)]
                if not audio_inputs and len(input_info) == 1 and upload_trigger_clicked:
                    # Acast may use a single unlabelled, hidden input behind the
                    # explicitly clicked "Upload audio" control.
                    audio_inputs = input_info

                if len(audio_inputs) != 1:
                    summary = [
                        {
                            "index": item["index"],
                            "accept": item["accept"],
                            "label": item["label"],
                            "aria": item["aria"],
                            "visible": item["visible"],
                        }
                        for item in input_info
                    ]
                    raise RuntimeError(
                        "Could not identify exactly one audio upload input. "
                        f"Detected file inputs: {json.dumps(summary)}. "
                        "Refusing to save a draft without confirmed audio."
                    )

                selected_input = file_inputs.nth(audio_inputs[0]["index"])
                selected_input.set_input_files(str(audio_path))

                # Acast shows "Change Audio" as soon as the file has been selected,
                # even while server-side encoding is still running. Do not treat that
                # button as proof that the episode audio is ready.
                stage = "wait for Acast audio upload and encoding to finish"
                print(
                    f"Uploading MP3 ({audio_path.stat().st_size} bytes): "
                    f"{audio_path.name}"
                )
                deadline = time.monotonic() + 900
                audio_confirmed = False
                last_progress = 0
                last_audio_state = {}

                while time.monotonic() < deadline:
                    last_audio_state = page.evaluate("""() => {
                        const text = (document.body && document.body.innerText || '').toLowerCase();
                        const players = [...document.querySelectorAll('audio')].map(el => ({
                            duration: Number.isFinite(el.duration) ? el.duration : 0,
                            readyState: el.readyState,
                            hasSource: !!el.currentSrc,
                            networkState: el.networkState
                        }));
                        const hasChangeAudio = [...document.querySelectorAll('button,[role="button"]')]
                            .some(el => (el.innerText || el.textContent || '').toLowerCase().includes('change audio'));
                        const hasUploadError = [
                            'upload failed',
                            'failed to upload',
                            'unsupported audio',
                            'upload error'
                        ].some(marker => text.includes(marker));
                        return {
                            encoding: text.includes('encoding'),
                            hasChangeAudio,
                            hasUploadError,
                            players
                        };
                    }""")

                    if last_audio_state.get("hasUploadError"):
                        raise RuntimeError(
                            "Acast displayed an audio upload error; refusing to save a draft."
                        )

                    duration_ready = any(
                        player.get("duration", 0) > 1 and player.get("readyState", 0) >= 1
                        for player in last_audio_state.get("players", [])
                    )
                    if (
                        last_audio_state.get("hasChangeAudio")
                        and not last_audio_state.get("encoding")
                        and duration_ready
                    ):
                        audio_confirmed = True
                        break

                    elapsed = int(900 - (deadline - time.monotonic()))
                    if elapsed - last_progress >= 30:
                        last_progress = elapsed
                        print(
                            "Acast audio is still processing: "
                            f"encoding={last_audio_state.get('encoding')}, "
                            f"player={last_audio_state.get('players', [])}"
                        )
                    page.wait_for_timeout(3000)

                if not audio_confirmed:
                    raise RuntimeError(
                        "Acast did not finish encoding the MP3 within 15 minutes. "
                        f"Last audio state: {json.dumps(last_audio_state)}. "
                        "The draft was not saved."
                    )
                print(
                    "Acast audio encoding completed; duration verified: "
                    f"{last_audio_state.get('players', [])}"
                )

                stage = "locate and fill episode title"
                title_control = page.get_by_label(re.compile("title", re.I))
                if title_control.count() == 0:
                    title_control = page.get_by_placeholder(re.compile("title", re.I))
                if title_control.count() == 0:
                    raise RuntimeError("Could not identify the episode title field.")
                title_control.first.fill(metadata["title"])

                stage = "verify audio before saving draft"
                final_audio_state = page.evaluate("""() => {
                    const text = (document.body && document.body.innerText || '').toLowerCase();
                    const players = [...document.querySelectorAll('audio')].map(el => ({
                        duration: Number.isFinite(el.duration) ? el.duration : 0,
                        readyState: el.readyState,
                        hasSource: !!el.currentSrc
                    }));
                    const hasChangeAudio = [...document.querySelectorAll('button,[role="button"]')]
                        .some(el => (el.innerText || el.textContent || '').toLowerCase().includes('change audio'));
                    return {encoding: text.includes('encoding'), hasChangeAudio, players};
                }""")
                if (
                    final_audio_state.get("encoding")
                    or not final_audio_state.get("hasChangeAudio")
                    or not any(
                        player.get("duration", 0) > 1 and player.get("readyState", 0) >= 1
                        for player in final_audio_state.get("players", [])
                    )
                ):
                    raise RuntimeError(
                        "Audio was not fully encoded immediately before saving; refusing to save "
                        f"the draft. Last audio state: {json.dumps(final_audio_state)}"
                    )

                stage = "save Acast episode as draft"
                save_draft = page.get_by_role(
                    "button",
                    name=re.compile("save as draft|save draft", re.I),
                )
                if save_draft.count():
                    save_draft.first.click()
                    page.wait_for_timeout(5000)
                    (OUT / "acast_draft_created.json").write_text(
                        json.dumps(
                            {
                                "video_id": metadata["id"],
                                "title": metadata["title"],
                                "status": "draft",
                            },
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                    print("Acast draft created. Publish step intentionally awaits UI verification.")
                    return

                raise RuntimeError(
                    "Audio and title were entered, but Acast's Save as draft control was not found. "
                    "No publish action was taken."
                )

            except Exception as exc:
                # Capture while Playwright's event loop and browser are still alive.
                capture_acast_failure_diagnostics(page, stage, exc)
                diagnostics_written = True
                raise
            finally:
                if browser is not None:
                    try:
                        browser.close()
                    except Exception:
                        pass

    except Exception as exc:
        # Also write a report for failures occurring before the browser context opens.
        if not diagnostics_written:
            capture_acast_failure_diagnostics(None, stage, exc)
        raise
    finally:
        # Session state comes from a secret and must never remain in the artifact folder.
        try:
            state_path.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"prepare", "publish", "inspect", "probe-existing-audio"}:
        raise SystemExit("Usage: python acast_video_publisher.py prepare|publish|inspect|probe-existing-audio")
    if sys.argv[1] == "prepare":
        prepare()
    elif sys.argv[1] == "inspect":
        inspect_existing_draft()
    elif sys.argv[1] == "probe-existing-audio":
        probe_existing_audio_upload()
    else:
        publish()
