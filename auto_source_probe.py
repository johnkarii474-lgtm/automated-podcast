import html
import json
import re
import urllib.request
from yt_dlp import YoutubeDL

UA = "Mozilla/5.0 (compatible; USNewsAcastAutomation/1.0)"
CASES = [
    {
        "name": "TAPintoTV YouTube channel (metadata only)",
        "url": "https://www.youtube.com/@TAPintoTV/videos",
        "kind": "youtube",
    },
    {
        "name": "The National Desk official article with embedded video",
        "url": "https://thenationaldesk.com/news/americas-news-now/experts-urge-measured-reaction-to-russian-nuclear-threats-bombs-explosive-drones-from-russia-wreckage-hits-5-buildings-kyiv-kremlin-moscow-vladimir-putin-volodymyr-zelenskyy-russian-infrastructure-attack-ryazan-patriot-missile-war-invasion-military",
        "kind": "publisher_article",
    },
]

def fetch_page(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    with urllib.request.urlopen(req, timeout=20) as response:
        return response.read(), response.geturl()

def extract_video(html_body, final_url):
    text = html_body.decode("utf-8", errors="replace")
    for tag in re.findall(r"<[^>]+>", text, re.I):
        attrs = {}
        for key, value in re.findall(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*["']([^"']*)["']""", tag):
            attrs[key.lower()] = html.unescape(value)
        media_url = attrs.get("data-url") or attrs.get("contenturl") or attrs.get("src")
        media_type = (attrs.get("data-mediatype") or attrs.get("type") or "").lower()
        if media_url and (media_type == "video" or re.search(r"\.(m3u8|mp4|m4v|mov)(?:$|[?#])", media_url, re.I)):
            return {
                "url": media_url,
                "title": attrs.get("data-title") or attrs.get("title") or "",
                "type": media_type,
            }
    return None


def extract_rendered_video(page_url):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(page_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(7000)
            data = page.evaluate("""() => {
              const nodes = [...document.querySelectorAll('*')].filter(el =>
                el.hasAttribute('data-url') || el.hasAttribute('data-mediatype') ||
                el.tagName.toLowerCase() === 'video' || el.tagName.toLowerCase() === 'source'
              ).map(el => ({
                tag: el.tagName.toLowerCase(),
                dataUrl: el.getAttribute('data-url'),
                dataType: el.getAttribute('data-mediatype'),
                src: el.getAttribute('src'),
                title: el.getAttribute('data-title'),
                text: (el.innerText || '').slice(0, 120)
              })).filter(x => x.dataUrl || x.src || x.dataType);
              const resources = performance.getEntriesByType('resource').map(x => x.name)
                .filter(x => /\\.(m3u8|mp4|m4v|mov)(?:$|[?#])/i.test(x));
              return {
                title: document.title,
                url: location.href,
                nodes,
                resources,
                bodyText: (document.body.innerText || '').slice(0, 800)
              };
            }""")
            print("RENDERED_PAGE_MEDIA:", json.dumps(data, ensure_ascii=False))
            for item in data.get("nodes", []):
                url = item.get("dataUrl") or item.get("src")
                if url and (item.get("dataType") == "video" or re.search(r"\\.(m3u8|mp4|m4v|mov)(?:$|[?#])", url, re.I)):
                    return {"url": url, "title": item.get("title") or "", "type": item.get("dataType") or ""}
            for url in data.get("resources", []):
                return {"url": url, "title": "", "type": "network_resource"}
            return None
        finally:
            browser.close()


for case in CASES:
    print("\nCASE:", case["name"])
    try:
        if case["kind"] == "youtube":
            page_url = case["url"]
        else:
            raw, final_url = fetch_page(case["url"])
            video = extract_video(raw, final_url)
            print("ARTICLE_FINAL_URL:", final_url)
            print("RAW_HTML_VIDEO:", json.dumps(video, ensure_ascii=False))
            if not video:
                print("Trying standard browser-rendered article page")
                video = extract_rendered_video(final_url)
            print("EMBEDDED_VIDEO:", json.dumps(video, ensure_ascii=False))
            if not video:
                print("NO_DIRECT_VIDEO_EMBED")
                continue
            page_url = urllib.parse.urljoin(final_url, video["url"])

        opts = {
            "quiet": True,
            "no_warnings": True,
            "ignoreerrors": True,
            "skip_download": True,
            "extract_flat": case["kind"] == "youtube",
            "playlistend": 3,
            "socket_timeout": 18,
            "retries": 1,
            "extractor_retries": 1,
        }
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(page_url, download=False)
        if not isinstance(info, dict):
            print("NO_PUBLIC_METADATA")
            continue
        entries = info.get("entries") or []
        print("EXTRACT_OK:", json.dumps({
            "title": info.get("title"),
            "extractor": info.get("extractor_key"),
            "formats": len(info.get("formats") or []),
            "entries": len(entries),
            "duration": info.get("duration"),
            "webpage_url": info.get("webpage_url"),
        }, ensure_ascii=False))
    except Exception as exc:
        print("STANDARD_PUBLIC_EXTRACTION_FAILED:", type(exc).__name__, str(exc)[:1200])
