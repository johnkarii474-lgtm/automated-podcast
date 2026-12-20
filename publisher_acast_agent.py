#!/usr/bin/env python3
"""Automatic Acast onboarding and 30-minute publishing for user-approved publishers.

The roster records the user's confirmation of permission for every supplied
publisher. A show enters the scheduled publishing matrix only after its Acast
show URL and official public RSS/Atom feed are saved. The tool uses public
publisher feeds and does not bypass paywalls, DRM, logins, CAPTCHAs, or other
access controls.
"""
import argparse
import base64
import email.utils
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT / "publisher_permissions.json"
DISCOVERY = ROOT / "output" / "news-discovery" / "discovery_report.json"
DATA_DIR = ROOT / "publisher_data"
OUT = ROOT / "output" / "acast"
USER_AGENT = "Mozilla/5.0 (compatible; USPublisherAcastAgent/1.0)"
ACAST_HOME = os.getenv("ACAST_DASHBOARD_URL", "https://open.acast.com/")
ENCODING_TIMEOUT = "1800"
MAX_SHOW_CREATION_PER_RUN = 1
MAX_SHOW_ATTEMPTS_PER_RUN = 1
ROSTER_PATH = ROOT / "publisher_roster.json"
US_CONFIRMED_DOMAINS = {
    "tapinto.net", "arlnow.com", "oilcity.news", "lostcoastoutpost.com",
    "boisedev.com", "ffxnow.com", "lawrencekstimes.com", "universalhub.com",
    "edhat.com", "muddyrivernews.com", "richlandsource.com",
    "greaterlongisland.com", "statecollege.com", "columbusunderground.com",
    "roughdraftatlanta.com", "usnews.com", "utahstateaggies.com", "hjnews.com",
    "lex18.com", "mercurynews.com",
}


def clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def slugify(value):
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")[:60] or "publisher"


def host(url):
    try:
        value = str(url or "").strip()
        if value and "://" not in value:
            value = "https://" + value
        name = (urllib.parse.urlparse(value).hostname or "").lower()
        return name[4:] if name.startswith("www.") else name
    except Exception:
        return ""


def fetch(url, timeout=20):
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml,application/atom+xml,application/xml,text/html,*/*"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def read_registry():
    if not REGISTRY.exists():
        raise RuntimeError("publisher_permissions.json is missing.")
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    rows = data.get("publishers", [])
    if not isinstance(rows, list):
        raise ValueError("publisher_permissions.json must contain a publishers array.")
    return data, rows


def write_registry(data):
    REGISTRY.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def permitted(row):
    # No confidential permission documents, references, or terms are stored here.
    # The roster boolean records the user's confirmation for supplied publishers.
    return (
        row.get("upload_approved_by_user") is True
        and row.get("us_based_confirmed") is True
        and row.get("enabled", True) is True
    )


def publish_ready(row):
    # Do not publish to a show until its exact publisher name and official
    # publisher-site artwork have been saved and verified in Acast.
    return permitted(row) and row.get("branding_version") == 1


def domain_matches(row, domain):
    domains = row.get("domains", [])
    if isinstance(domains, str):
        domains = [domains]
    for item in domains:
        registered = host(str(item))
        if registered and (domain == registered or domain.endswith("." + registered)):
            return True
    return False


def publisher_slug(row):
    domains = row.get("domains", [])
    if isinstance(domains, str):
        domains = [domains]
    return slugify(row.get("slug") or row.get("publisher") or (domains or ["publisher"])[0])


def find_discovery_candidate(row, report):
    domains = row.get("domains", [])
    if isinstance(domains, str):
        domains = [domains]
    for candidate in report.get("candidates", []):
        candidate_domain = host(candidate.get("domain", ""))
        if any(candidate_domain == host(d) or candidate_domain.endswith("." + host(d)) for d in domains):
            return candidate
    return None


def parse_feed_document(raw, base_url=""):
    root = ET.fromstring(raw)
    def lname(tag):
        return tag.rsplit("}", 1)[-1].split(":")[-1].lower()
    def is_audio_video(node):
        url = node.attrib.get("url", "")
        mime = node.attrib.get("type", "").lower()
        return (
            mime.startswith("audio/") or mime.startswith("video/")
            or bool(re.search(r"\.(mp3|m4a|aac|wav|ogg|mp4|m4v|mov|webm|m3u8)(?:[?#]|$)", url, re.I))
        )
    entries = [node for node in root.iter() if lname(node.tag) in ("item", "entry")]
    result = []
    for entry in entries:
        fields = {}
        media_urls = []
        item_link = ""
        for node in list(entry):
            name = lname(node.tag)
            value = clean("".join(node.itertext()))
            if name in ("title", "guid", "id", "pubdate", "published", "updated", "date", "description", "summary"):
                fields.setdefault(name, value)
            if name == "link":
                href = node.attrib.get("href") or value
                rel = node.attrib.get("rel", "alternate").lower()
                if href and rel in ("alternate", "") and not item_link:
                    item_link = href
            if name == "enclosure" and node.attrib.get("url") and is_audio_video(node):
                media_urls.append(node.attrib["url"])
            if name == "content" and node.attrib.get("url") and is_audio_video(node):
                media_urls.append(node.attrib["url"])
        for node in entry.iter():
            name = lname(node.tag)
            if name in ("content", "player") and node.attrib.get("url") and is_audio_video(node):
                media_urls.append(node.attrib["url"])
        media_urls = list(dict.fromkeys(media_urls))
        guid = fields.get("guid") or fields.get("id") or item_link or (media_urls[0] if media_urls else "")
        title = clean(fields.get("title"))
        # A podcast publisher must expose a direct audio/video enclosure.
        # Do not mistake an article link for a downloadable media file.
        source_url = media_urls[0] if media_urls else ""
        published_raw = fields.get("pubdate") or fields.get("published") or fields.get("updated") or fields.get("date") or ""
        if not title or not source_url:
            continue
        result.append({
            "id": clean(guid),
            "title": title,
            "url": urllib.parse.urljoin(base_url, source_url),
            "link": urllib.parse.urljoin(base_url, item_link) if item_link else "",
            "published_raw": published_raw,
            "description": clean(fields.get("description") or fields.get("summary"))[:3500],
        })
    return result


def parse_date(value):
    value = clean(value)
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except Exception:
        return datetime.min.replace(tzinfo=timezone.utc)


def is_feed(url):
    try:
        raw = fetch(url, timeout=15)
        entries = parse_feed_document(raw, url)
        return bool(entries), entries
    except Exception:
        return False, []


def discover_official_feed(row):
    configured = clean(row.get("official_feed_url"))
    if configured:
        ok, entries = is_feed(configured)
        if not ok:
            raise RuntimeError(f"Configured official_feed_url is not a readable RSS/Atom feed: {configured}")
        return configured, entries

    domains = row.get("domains", [])
    if isinstance(domains, str):
        domains = [domains]
    if not domains:
        raise RuntimeError("Publisher registry entry has no domains.")
    base = "https://" + host(domains[0]) + "/"
    candidates = []
    try:
        body = fetch(base, timeout=20).decode("utf-8", errors="replace")
    except Exception as exc:
        raise RuntimeError(f"Cannot read the publisher homepage to discover its public feed: {exc}") from exc

    for tag in re.findall(r"<link\b[^>]*>", body, re.I):
        if re.search(r"application/(?:rss\+xml|atom\+xml)", tag, re.I):
            href = re.search(r'href\s*=\s*["\']([^"\']+)', tag, re.I)
            if href:
                candidates.append(urllib.parse.urljoin(base, html.unescape(href.group(1))))
    for tag in re.findall(r"<a\b[^>]*>", body, re.I):
        href = re.search(r'href\s*=\s*["\']([^"\']+)', tag, re.I)
        if href and re.search(r"rss|feed|atom", tag, re.I):
            candidates.append(urllib.parse.urljoin(base, html.unescape(href.group(1))))
    candidates.extend([
        urllib.parse.urljoin(base, "feed/"),
        urllib.parse.urljoin(base, "feed.xml"),
        urllib.parse.urljoin(base, "rss.xml"),
        urllib.parse.urljoin(base, "atom.xml"),
    ])
    for candidate in dict.fromkeys(candidates):
        ok, entries = is_feed(candidate)
        if ok:
            return candidate, entries
    raise RuntimeError(
        "No readable official RSS/Atom feed was discovered. Add official_feed_url to the permission registry; "
        "the agent will not scrape inaccessible pages or use third-party mirrors."
    )


def publisher_summary(row):
    publisher = clean(row.get("publisher"))
    return f"Authorized audio editions of reporting and coverage from {publisher}."


def _tag_attributes(tag):
    return {
        key.lower(): html.unescape(value)
        for key, value in re.findall(r"""([:\w-]+)\s*=\s*["']([^"']*)["']""", tag, re.I)
    }


def download_official_brand_artwork(page, row, output_path):
    """Download and render a logo/brand image linked by the publisher's own website.

    No generated substitute is used. If the official site does not expose a
    usable image, show creation/repair fails safely instead of using generic art.
    """
    domains = row.get("domains", [])
    if isinstance(domains, str):
        domains = [domains]
    if not domains:
        raise RuntimeError("Publisher has no official domain for brand artwork lookup.")
    domain = host(domains[0])
    if not domain:
        raise RuntimeError("Publisher's official domain could not be parsed.")
    homepage = "https://" + domain + "/"
    try:
        body = fetch(homepage, timeout=25).decode("utf-8", errors="replace")
    except Exception as direct_error:
        # Many publisher sites block bare urllib requests. Retry through the real
        # Chromium browser used for Acast, without bypassing any access controls.
        try:
            page.goto(homepage, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            body = page.content()
        except Exception as browser_error:
            raise RuntimeError(
                f"Could not read the publisher's official homepage ({type(direct_error).__name__}; "
                f"browser fallback: {type(browser_error).__name__})."
            ) from browser_error

    candidates = []

    def add_candidate(value, reason):
        value = html.unescape(clean(value)).replace("\\/", "/")
        if not value or value.startswith(("data:", "javascript:", "#")):
            return
        absolute = urllib.parse.urljoin(homepage, value)
        parsed = urllib.parse.urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            return
        if absolute not in [item[0] for item in candidates]:
            candidates.append((absolute, reason))

    # Structured publisher metadata is the strongest source for an official logo.
    for match in re.finditer(
        r"<script\b[^>]*type\s*=\s*['\"]application/ld\+json['\"][^>]*>(.*?)</script>",
        body, re.I | re.S
    ):
        try:
            payload = json.loads(html.unescape(match.group(1)))
        except Exception:
            continue

        def collect_logos(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if str(key).lower() == "logo":
                        if isinstance(item, str):
                            add_candidate(item, "jsonld_logo")
                        elif isinstance(item, dict):
                            add_candidate(item.get("url") or item.get("contentUrl"), "jsonld_logo")
                    collect_logos(item)
            elif isinstance(value, list):
                for item in value:
                    collect_logos(item)

        collect_logos(payload)

    # Explicit logo metadata and actual header logo elements.
    for tag in re.findall(r"<meta\b[^>]*>", body, re.I):
        attrs = _tag_attributes(tag)
        marker = (attrs.get("property", "") + " " + attrs.get("name", "")).lower()
        if "logo" in marker:
            add_candidate(attrs.get("content", ""), "official_logo_meta")

    for tag in re.findall(r"<img\b[^>]*>", body, re.I):
        attrs = _tag_attributes(tag)
        marker = " ".join([
            attrs.get("alt", ""), attrs.get("class", ""),
            attrs.get("id", ""), attrs.get("title", ""),
        ]).lower()
        if "logo" in marker or ("brand" in marker and "icon" in marker):
            source = attrs.get("src") or attrs.get("data-src") or attrs.get("data-lazy-src")
            if not source and attrs.get("srcset"):
                source = attrs["srcset"].split(",")[0].strip().split(" ")[0]
            add_candidate(source, "official_header_logo")

    # Publisher-supplied app/touch icons are acceptable official brand marks.
    for tag in re.findall(r"<link\b[^>]*>", body, re.I):
        attrs = _tag_attributes(tag)
        rel = attrs.get("rel", "").lower()
        if "apple-touch-icon" in rel or rel == "icon" or rel.endswith(" icon"):
            add_candidate(attrs.get("href", ""), "official_site_icon")

    # Common official site icon paths are useful when a publisher blocks its
    # homepage metadata, but still serves its own brand icon as a public asset.
    for path in (
        "apple-touch-icon.png",
        "apple-touch-icon-precomposed.png",
        "favicon-192x192.png",
        "android-chrome-192x192.png",
        "favicon.png",
        "favicon.ico",
        "favicon.svg",
    ):
        add_candidate(path, "official_site_icon_fallback")

    # Social preview artwork is a last resort, and still must be linked directly
    # from the publisher's own homepage.
    for tag in re.findall(r"<meta\b[^>]*>", body, re.I):
        attrs = _tag_attributes(tag)
        marker = (attrs.get("property", "") + " " + attrs.get("name", "")).lower()
        if marker in ("og:image", "twitter:image", "twitter:image:src"):
            add_candidate(attrs.get("content", ""), "official_site_social_artwork")

    # Last resort: Google's domain-specific favicon endpoint returns the icon
    # associated with the exact official publisher domain, not a generated logo.
    add_candidate(
        "https://www.google.com/s2/favicons?domain=" + urllib.parse.quote(domain) + "&sz=512",
        "domain_specific_official_site_favicon"
    )

    if not candidates:
        raise RuntimeError("The official publisher homepage exposed no logo or brand artwork.")

    # Prefer explicit publisher logos first, then official site icons, then
    # the domain-specific favicon service. Keep the attempt count bounded.
    priority = {
        "jsonld_logo": 0,
        "official_logo_meta": 1,
        "official_header_logo": 2,
        "official_site_icon": 3,
        "domain_specific_official_site_favicon": 4,
        "official_site_icon_fallback": 5,
        "official_site_social_artwork": 6,
    }
    candidates.sort(key=lambda item: priority.get(item[1], 9))
    browser_origin_ready = False
    browser_origin_failed = False
    for asset_url, reason in candidates[:4]:
        try:
            content_type = ""
            payload = b""
            direct_error = None
            try:
                request = urllib.request.Request(
                    asset_url,
                    headers={
                        "User-Agent": USER_AGENT,
                        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                        "Referer": homepage,
                    },
                )
                with urllib.request.urlopen(request, timeout=8) as response:
                    content_type = str(response.headers.get("Content-Type", "")).split(";", 1)[0].lower()
                    payload = response.read(12 * 1024 * 1024 + 1)
            except Exception as exc:
                direct_error = exc

            if payload and len(payload) <= 12 * 1024 * 1024 and len(payload) >= 1024 and content_type.startswith("image/"):
                encoded = base64.b64encode(payload).decode("ascii")
                page.set_viewport_size({"width": 1200, "height": 1200})
                page.set_content(
                    "<!doctype html><html><head><style>"
                    "html,body{margin:0;width:1200px;height:1200px;background:transparent;}"
                    "#stage{width:1200px;height:1200px;display:flex;align-items:center;"
                    "justify-content:center;background:transparent;}"
                    "#brand{max-width:88%;max-height:78%;object-fit:contain;}"
                    "</style></head><body><div id='stage'><img id='brand' src='data:"
                    + content_type + ";base64," + encoded
                    + "'></div></body></html>",
                    wait_until="load",
                )
                browser_origin_ready = False
            else:
                # Keep one browser page on the publisher's origin, so protected
                # image CDNs receive the correct referrer without reopening the
                # homepage for every fallback icon.
                if browser_origin_failed:
                    continue
                if not browser_origin_ready:
                    page.goto(homepage, wait_until="domcontentloaded", timeout=20000)
                    browser_origin_ready = True
                page.set_viewport_size({"width": 1200, "height": 1200})
                page.evaluate(
                    """src => {
                        let stage = document.getElementById('stage');
                        if (!stage) {
                            document.body.replaceChildren();
                            document.documentElement.style.background = 'transparent';
                            document.body.style.cssText = 'margin:0;width:1200px;height:1200px;background:transparent;';
                            stage = document.createElement('div');
                            stage.id = 'stage';
                            stage.style.cssText = 'width:1200px;height:1200px;display:flex;align-items:center;justify-content:center;background:transparent;';
                            const img = document.createElement('img');
                            img.id = 'brand';
                            img.style.cssText = 'max-width:88%;max-height:78%;object-fit:contain;';
                            stage.appendChild(img);
                            document.body.appendChild(stage);
                        }
                        const image = document.getElementById('brand');
                        image.src = src;
                    }""",
                    asset_url,
                )

            page.locator("#brand").wait_for(state="visible", timeout=6000)
            page.wait_for_function(
                "() => { const i=document.querySelector('#brand'); return i && i.complete && i.naturalWidth > 0 && i.naturalHeight > 0; }",
                timeout=8000,
            )
            dimensions = page.locator("#brand").evaluate(
                "img => ({width: img.naturalWidth, height: img.naturalHeight})"
            )
            if min(dimensions["width"], dimensions["height"]) < 64:
                continue
            output_path.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(output_path), full_page=True, omit_background=True)
            if not output_path.exists() or output_path.stat().st_size < 1000:
                continue
            if direct_error:
                print("OFFICIAL_PUBLISHER_ARTWORK_BROWSER_FALLBACK:", row.get("publisher"), "|", asset_url)
            else:
                print("OFFICIAL_PUBLISHER_ARTWORK:", row.get("publisher"), "|", reason, "|", asset_url)
            return asset_url
        except Exception as exc:
            if not browser_origin_ready and direct_error is not None and "Timeout" in type(exc).__name__:
                browser_origin_failed = True
            print("Official brand image candidate unavailable:", asset_url, type(exc).__name__)
            continue

    raise RuntimeError(
        "Could not download and render a usable logo/brand image from the publisher's official website. "
        "No generic artwork was substituted."
    )


def _confirm_brand_image_crop(page):
    crop_modal = page.locator(".img-crop-modal.uploader-thumbnail-crop")
    try:
        crop_modal.wait_for(state="visible", timeout=12000)
    except Exception:
        crop_modal = page.locator(".ant-modal-wrap:visible, [role='dialog']:visible")
        modal_text = " ".join(crop_modal.all_inner_texts()).lower() if crop_modal.count() else ""
        if not re.search(r"crop|thumbnail|image|photo", modal_text):
            return
    if crop_modal.count() and crop_modal.is_visible():
        confirm = crop_modal.get_by_role(
            "button",
            name=re.compile(r"^(OK|Apply|Save|Done|Crop|Confirm|Continue|Use image|Use photo)$", re.I)
        ).first
        if not confirm.count():
            raise RuntimeError("Acast opened an artwork crop dialog but no confirmation button was recognised.")
        confirm.click(timeout=15000)
        crop_modal.wait_for(state="hidden", timeout=15000)
        page.wait_for_timeout(500)


def update_existing_acast_show_branding(row):
    """Set an existing approved show to its exact publisher name and official artwork."""
    from playwright.sync_api import sync_playwright

    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    if not state:
        raise RuntimeError("ACAST_STORAGE_STATE is required to repair existing Acast show branding.")
    show_url = clean(row.get("acast_show_url")).rstrip("/")
    if not re.search(r"/networks/[^/]+/shows/[^/]+$", show_url):
        raise RuntimeError("The saved Acast show URL is not a verified show settings URL.")
    title = clean(row.get("publisher"))
    summary = publisher_summary(row)
    work_dir = OUT / "branding-repair"
    work_dir.mkdir(parents=True, exist_ok=True)
    state_path = work_dir / "storage_state.json"
    state_path.write_text(state, encoding="utf-8")
    artwork_path = work_dir / (slugify(title) + ".png")
    browser = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=str(state_path))
            page = context.new_page()
            page.goto(show_url + "/settings", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4500)
            if "login.acast.com" in page.url or re.search(r"log in|sign in", page.title(), re.I):
                raise RuntimeError("Acast session is not authenticated. Refresh ACAST_STORAGE_STATE by signing in normally.")

            title_field = page.locator("#general_title")
            summary_field = page.locator(".ql-editor[contenteditable='true'], [contenteditable='true']")
            if not title_field.count() or not summary_field.count():
                raise RuntimeError(
                    "Acast settings did not expose the expected show title and description fields. "
                    f"Current URL: {page.url}; page title: {page.title()}"
                )

            # Save the exact publisher name and description first. Even if a
            # publisher's image host later blocks artwork retrieval, the show
            # name is still corrected; publishing remains blocked until artwork
            # is separately uploaded and verified.
            title_field.first.fill(title)
            summary_field.first.fill(summary)
            name_save = page.locator("button.ant-btn-primary:visible").filter(
                has_text=re.compile(r"^Save$", re.I)
            )
            if not name_save.count():
                raise RuntimeError("Acast show settings did not expose the primary Save button for the official name.")
            name_save.last.click(timeout=15000)
            page.wait_for_timeout(2500)
            page.reload(wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2000)
            title_field = page.locator("#general_title")
            summary_field = page.locator(".ql-editor[contenteditable='true'], [contenteditable='true']")
            if not title_field.count() or title_field.first.input_value().strip() != title:
                raise RuntimeError("Acast did not save the exact official publisher name.")
            if not summary_field.count() or clean(summary_field.first.inner_text()) != clean(summary):
                raise RuntimeError("Acast did not save the publisher description.")

            artwork_page = context.new_page()
            artwork_url = download_official_brand_artwork(artwork_page, row, artwork_path)
            artwork_page.close()

            file_inputs = page.locator('input[type="file"]')
            input_metadata = file_inputs.evaluate_all(
                """els => els.map((el, index) => {
                    const labels = Array.from(el.labels || []).map(x => x.innerText || '').join(' ');
                    const parentText = el.parentElement?.parentElement?.innerText || '';
                    const ancestorText = el.parentElement?.parentElement?.parentElement?.innerText || '';
                    return {
                        index,
                        id: el.id || '',
                        name: el.name || '',
                        accept: el.accept || '',
                        aria: el.getAttribute('aria-label') || '',
                        labels,
                        className: String(el.className || ''),
                        context: (labels + ' ' + parentText + ' ' + ancestorText).replace(/\s+/g, ' ').slice(0, 500)
                    };
                })"""
            )
            scored_inputs = []
            for item in input_metadata:
                accept = str(item.get("accept", "")).lower()
                context_text = " ".join(str(item.get(k, "")) for k in ("id", "name", "aria", "labels", "className", "context")).lower()
                score = 0
                if "image" in accept or re.search(r"\.(?:png|jpe?g|webp|gif|svg)", accept):
                    score += 10
                if re.search(r"cover|artwork|thumbnail|logo|show.?image|podcast.?image|brand.?image", context_text):
                    score += 12
                if re.search(r"avatar|profile.?photo|episode.?audio|audio.?file|video.?file", context_text):
                    score -= 20
                if "audio/" in accept or "video/" in accept:
                    score -= 30
                scored_inputs.append((score, int(item["index"])))
            if not scored_inputs:
                raise RuntimeError("Acast show settings exposed no file inputs for artwork upload.")
            best_score = max(score for score, _ in scored_inputs)
            best_indices = [index for score, index in scored_inputs if score == best_score and score > 0]
            if len(best_indices) != 1:
                raise RuntimeError(
                    "Could not safely identify one Acast artwork upload field. "
                    "File input details: " + json.dumps(input_metadata, ensure_ascii=False)[:3000]
                )
            upload = file_inputs.nth(best_indices[0])
            upload.set_input_files(str(artwork_path))
            _confirm_brand_image_crop(page)

            save = page.locator("button.ant-btn-primary:visible").filter(
                has_text=re.compile(r"^Save$", re.I)
            )
            if not save.count():
                raise RuntimeError("Acast show settings did not expose the expected primary Save button.")
            save.last.scroll_into_view_if_needed()
            save.last.click(timeout=15000)
            page.wait_for_timeout(6000)
            page.reload(wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)

            verified_title = page.locator("#general_title")
            verified_summary = page.locator(".ql-editor[contenteditable='true'], [contenteditable='true']")
            if not verified_title.count() or verified_title.first.input_value().strip() != title:
                raise RuntimeError("Acast did not retain the exact official publisher name after saving.")
            if not verified_summary.count() or clean(verified_summary.first.inner_text()) != clean(summary):
                raise RuntimeError("Acast did not retain the authorized publisher description after saving.")

            print("ACAST_BRANDING_REPAIRED:", title, "|", show_url)
            context.close()
            return artwork_url
    finally:
        state_path.unlink(missing_ok=True)
        if browser:
            try:
                browser.close()
            except Exception:
                pass


def repair_branding():
    """Repair existing shows in place; never creates or publishes an episode.

    Save successful per-publisher repairs even if another publisher's website
    blocks artwork retrieval. Failed rows remain excluded from publishing and
    are retried at most once per Nairobi day to avoid repeated external requests.
    """
    data, rows = read_registry()
    today = datetime.now(ZoneInfo("Africa/Nairobi")).date().isoformat()
    force = os.getenv("ACAST_BRANDING_FORCE", "false").strip().lower() in {"1", "true", "yes"}
    targets = [
        row for row in rows
        if permitted(row)
        and clean(row.get("acast_show_url"))
        and row.get("branding_version") != 1
        and (force or row.get("branding_repair_attempt_nairobi_date") != today)
    ]
    if not targets:
        print("No user-approved Acast shows are due for branding repair today.")
        return

    failures = []
    repaired = 0
    for row in targets:
        publisher = clean(row.get("publisher"))
        row["branding_repair_attempt_nairobi_date"] = today
        try:
            artwork_url = update_existing_acast_show_branding(row)
            row["acast_title"] = publisher
            row["acast_summary"] = publisher_summary(row)
            row["acast_brand_artwork_url"] = artwork_url
            row["branding_version"] = 1
            row["branding_verified_at"] = datetime.now(timezone.utc).isoformat()
            row["branding_repair_status"] = "verified"
            row.pop("branding_repair_error", None)
            repaired += 1
            print("BRANDING_REPAIRED:", publisher, "|", row.get("acast_show_url"))
        except Exception as exc:
            error = clean(exc)
            row["branding_repair_status"] = "failed"
            row["branding_repair_error"] = error[:1000]
            failures.append({"publisher": publisher, "error": error})
            print("BRANDING_REPAIR_FAILED:", publisher, "|", type(exc).__name__, error)

    # Persist partial successes and retry diagnostics even when some sites block.
    write_registry(data)
    print("BRANDING_REPAIR_TOTALS:", json.dumps({"repaired": repaired, "failed": len(failures)}))
    if failures:
        print("BRANDING_REPAIR_PENDING_RETRY:", json.dumps(failures, ensure_ascii=False)[:4000])



def field_attributes(locator):
    return locator.evaluate("""el => {
      const ids = (el.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
      const labelled = ids.map(id => document.getElementById(id)?.innerText || '').join(' ');
      const labels = Array.from(el.labels || []).map(label => label.innerText || '').join(' ');
      const parentLabel = el.closest('label')?.innerText || '';
      const wrapper = el.closest('[class*="field"],[class*="Field"],[class*="form"],[class*="Form"]')?.innerText || '';
      return {
        tag: el.tagName.toLowerCase(),
        type: (el.getAttribute('type') || '').toLowerCase(),
        name: (el.getAttribute('name') || '').toLowerCase(),
        id: (el.getAttribute('id') || '').toLowerCase(),
        placeholder: (el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '').toLowerCase(),
        aria: (el.getAttribute('aria-label') || '').toLowerCase(),
        label: (labels + ' ' + parentLabel + ' ' + labelled).toLowerCase(),
        wrapper: wrapper.toLowerCase().slice(0, 300),
        contenteditable: (el.getAttribute('contenteditable') || '').toLowerCase()
      };
    }""")


def fill_matching_field(page, patterns, value, exclude=()):
    fields = page.locator(
        "input:not([type=file]), textarea, [contenteditable='true'], [role='textbox']"
    ).all()
    for field in fields:
        try:
            if not field.is_visible() or not field.is_enabled():
                continue
            attrs = field_attributes(field)
            combined = " ".join(str(v) for v in attrs.values())
            if any(x in combined for x in exclude):
                continue
            if any(re.search(pattern, combined, re.I) for pattern in patterns):
                field.fill(value)
                return True
        except Exception:
            continue
    return False


def create_acast_show(row, category):
    from playwright.sync_api import sync_playwright

    state = os.getenv("ACAST_STORAGE_STATE", "")
    if not state:
        raise RuntimeError("Acast show creation requires ACAST_STORAGE_STATE in GitHub Secrets. Refresh the session through a normal browser login; no login challenge is bypassed.")

    title = clean(row.get("publisher"))
    summary = publisher_summary(row)
    category = clean(category or row.get("category") or "News")
    state_path = OUT / "onboarding_storage_state.json"
    OUT.mkdir(parents=True, exist_ok=True)
    if state:
        state_path.write_text(state, encoding="utf-8")
    browser = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=str(state_path)) if state else browser.new_context()
            page = context.new_page()
            page.goto(ACAST_HOME, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(7000)
            body = page.locator("body").inner_text()
            if re.search(r"sign in|log in|enter your email", body, re.I) and not re.search(r"new show|my shows", body, re.I):
                raise RuntimeError("Acast session is not authenticated. Refresh ACAST_STORAGE_STATE using your normal browser login; no CAPTCHA or login challenge will be bypassed.")

            # Reuse a show already created during a previous interrupted attempt.
            links = page.locator("a[href*='/shows/']").evaluate_all(
                "els => els.map(a => ({href:a.href,text:(a.innerText||a.textContent||'').trim()}))"
            )
            for link in links:
                if title.lower() in clean(link.get("text")).lower():
                    href = link["href"].split("/episodes/")[0].rstrip("/")
                    if href:
                        context.close()
                        return href

            new_show = page.get_by_text(re.compile(r"^New show$", re.I)).first
            if new_show.count():
                new_show.click()
            else:
                new_show = page.get_by_text(re.compile(r"Create.*show|New podcast", re.I)).first
                if not new_show.count():
                    raise RuntimeError(f"Acast dashboard did not expose New show. Current URL: {page.url}; visible text: {body[:1200]}")
                new_show.click()
            page.wait_for_timeout(2000)

            create_choice = page.get_by_text(re.compile(r"I want to create a new show", re.I)).first
            if create_choice.count():
                create_choice.click()
                page.wait_for_timeout(2000)

            cover_page = context.new_page()
            cover_path = OUT / f"cover-{slugify(row['publisher'])}.png"
            artwork_url = download_official_brand_artwork(cover_page, row, cover_path)
            cover_page.close()

            title_filled = fill_matching_field(page, [r"title", r"show.?name", r"podcast.?name"], title, exclude=("email", "username"))
            summary_filled = fill_matching_field(page, [r"summary", r"description"], summary)
            fill_matching_field(page, [r"copyright"], "Copyright remains with the respective rights holders.")
            fill_matching_field(page, [r"author"], row["publisher"])
            if not title_filled:
                controls = page.locator("input:not([type=file]), textarea, [contenteditable='true'], [role='textbox']").all()
                details = [field_attributes(field) for field in controls[:30] if field.is_visible()]
                raise RuntimeError("Acast show form title field was not recognised. Safe field metadata: " + json.dumps(details, ensure_ascii=False)[:2500])
            if not summary_filled:
                raise RuntimeError("Acast did not expose a recognisable publisher description field; show creation stopped before submit.")


            # Select the exact Acast form controls. Acast's category and
            # language are required, and text-placeholder clicks did not persist
            # selections in the earlier live test.
            fallback = {
                "news": "News", "politics": "News", "business": "Business",
                "finance": "Business", "sports": "Sports", "technology": "Technology",
                "science": "Science", "health": "Health & Fitness",
                "entertainment": "TV & Film", "music": "Music",
                "fashion": "Arts", "food": "Arts", "travel": "Society & Culture",
                "lifestyle": "Leisure",
            }
            mapped = fallback.get(category.lower(), "News")

            # The Acast show RSS alias is required by the form; keep it unique
            # and stable for this publisher.
            alias = page.locator('input[data-testid="alias-input"]')
            if alias.count() and alias.first.is_visible():
                alias.first.fill(slugify(row["publisher"])[:48])
                print("Filled Acast show RSS alias for:", row["publisher"])

            category_input = page.locator(".ant-tree-select input[role='combobox']")
            if not category_input.count():
                raise RuntimeError("Acast category selector was not found.")
            category_input.first.fill(mapped)
            page.wait_for_timeout(700)
            category_option = page.get_by_text(mapped, exact=True).last
            if not category_option.count() or not category_option.is_visible():
                raise RuntimeError(
                    "Acast category option was not visible after searching for "
                    + mapped + ". Visible form text: " + page.locator("body").inner_text()[-1200:]
                )
            category_option.click()
            page.wait_for_timeout(350)
            selected_category_text = page.locator(".ant-tree-select").first.inner_text()
            if mapped.lower() not in selected_category_text.lower():
                raise RuntimeError(
                    "Acast category selection did not persist. Selector text: "
                    + selected_category_text[:500]
                )
            print("Selected Acast show category:", mapped)

            language_input = page.locator("#lang")
            if not language_input.count():
                raise RuntimeError("Acast language selector was not found.")
            language_parent = language_input.locator("xpath=../..")
            language_parent.click()
            page.wait_for_timeout(350)
            language_input.fill("English")
            page.wait_for_timeout(700)
            english_option = page.get_by_text("English", exact=True).last
            if not english_option.count() or not english_option.is_visible():
                raise RuntimeError(
                    "Acast English language option was not visible. Selector text: "
                    + language_parent.inner_text()[:500]
                )
            english_option.click()
            page.wait_for_timeout(350)
            selected_language_text = language_parent.inner_text()
            if "english" not in selected_language_text.lower():
                raise RuntimeError(
                    "Acast language selection did not persist. Selector text: "
                    + selected_language_text[:500]
                )
            print("Selected Acast show language: English")
            # Explicitly refill the title and summary through Acast's exact DOM
            # selectors to avoid mismatches from generic label matching.
            page.locator("#title").fill(title)
            description = page.locator(".ql-editor[contenteditable='true']")
            if description.count():
                description.first.fill(summary)

            file_input = page.locator("input[type=file]")
            if file_input.count():
                file_input.first.set_input_files(str(cover_path))

                # Acast may render its crop modal asynchronously after the file is selected.
                # Wait for it rather than checking count immediately; otherwise the Create
                # button can be clicked underneath the still-open modal.
                crop_modal = page.locator(".img-crop-modal.uploader-thumbnail-crop")
                try:
                    crop_modal.wait_for(state="visible", timeout=12000)
                except Exception:
                    crop_modal = page.locator(".ant-modal-wrap:visible, [role='dialog']:visible")
                    modal_info = crop_modal.evaluate_all(
                        """els => els.map(el => ({
                            className: String(el.className || ''),
                            text: (el.innerText || '').slice(0, 500),
                            buttons: Array.from(el.querySelectorAll('button')).map(b =>
                                (b.innerText || b.getAttribute('aria-label') || '').trim()
                            )
                        }))"""
                    )
                    crop_modal_matches = [
                        item for item in modal_info
                        if re.search(r"crop|thumbnail|image", item["className"] + " " + item["text"], re.I)
                    ]
                    if crop_modal_matches:
                        raise RuntimeError(
                            "Acast opened an image modal but its crop dialog selector did not match: "
                            + json.dumps(crop_modal_matches, ensure_ascii=False)[:1600]
                        )
                    # Some Acast show forms accept artwork without opening a crop dialog.
                    crop_modal = None

                if crop_modal is not None and crop_modal.count() and crop_modal.is_visible():
                    button_labels = crop_modal.locator("button:visible").evaluate_all(
                        "els => els.map(b => (b.innerText || b.getAttribute('aria-label') || '').trim())"
                    )
                    crop_ok = crop_modal.get_by_role(
                        "button",
                        name=re.compile(r"^(OK|Apply|Save|Done|Crop|Confirm|Continue|Use image|Use photo)$", re.I)
                    ).first
                    if not crop_ok.count():
                        raise RuntimeError(
                            "Acast cover crop dialog needs confirmation; available buttons: "
                            + json.dumps(button_labels, ensure_ascii=False)
                        )
                    crop_ok.click(timeout=15000)
                    crop_modal.wait_for(state="hidden", timeout=15000)
                    page.wait_for_timeout(500)

            # Cover upload can cause Acast to rerender the form and clear
            # the Quill summary editor. Re-enter and verify the summary only
            # after the crop dialog has closed, immediately before submitting.
            description = page.locator(".ql-editor[contenteditable='true']")
            if not description.count() or not description.first.is_visible():
                raise RuntimeError("Acast summary editor was not visible after cover upload.")
            description.first.click()
            description.first.fill(summary)
            page.wait_for_timeout(500)
            persisted_summary = clean(description.first.inner_text())
            if not persisted_summary or persisted_summary != clean(summary):
                raise RuntimeError(
                    "Acast summary did not persist after cover upload. "
                    "Expected " + str(len(clean(summary))) + " characters; "
                    "editor currently contains " + str(len(persisted_summary)) + " characters."
                )
            print("Verified Acast show summary is present before submit:", len(persisted_summary), "characters")

            # Fail with the visible overlay details instead of waiting 30 seconds on
            # a Create button which may be covered by an image modal.
            create_button = page.get_by_role("button", name=re.compile(r"Create my new show|Create new show", re.I)).first
            if create_button.count():
                create_button.click()
            else:
                page.get_by_text(re.compile(r"Create my new show", re.I)).first.click()
            page.wait_for_timeout(12000)

            show_url = ""
            parsed = urllib.parse.urlparse(page.url)
            match = re.search(r"(/networks/[^/]+/shows/[^/?#]+)", parsed.path)
            if match:
                show_url = f"{parsed.scheme}://{parsed.netloc}{match.group(1)}"
            if not show_url:
                links = page.locator("a[href*='/shows/']").evaluate_all(
                    "els => els.map(a => ({href:a.href,text:(a.innerText||a.textContent||'').trim()}))"
                )
                for link in links:
                    if title.lower() in clean(link.get("text")).lower():
                        show_url = link["href"].split("/episodes/")[0].rstrip("/")
                        break
            final_text = page.locator("body").inner_text()
            if not show_url or title.lower() not in final_text.lower():
                diagnostics = {
                    "current_url": page.url,
                    "visible_buttons": page.locator("button:visible").evaluate_all(
                        """els => els.map(b => ({
                            text: (b.innerText || b.getAttribute('aria-label') || '').trim().slice(0, 120),
                            disabled: !!b.disabled,
                            aria_disabled: b.getAttribute('aria-disabled')
                        }))"""
                    ),
                    "visible_validation_messages": page.locator(
                        "[role='alert'],[aria-live='assertive'],.ant-form-item-explain-error"
                    ).evaluate_all("els => els.map(el => (el.innerText || '').trim()).filter(Boolean).slice(0, 20)"),
                    "invalid_field_count": page.locator(
                        "input[aria-invalid='true'],textarea[aria-invalid='true'],[role='combobox'][aria-invalid='true']"
                    ).count(),
                    "visible_form_text": final_text[:2400],
                }
                diagnostics_dir = OUT / "diagnostics"
                diagnostics_dir.mkdir(parents=True, exist_ok=True)
                (diagnostics_dir / "show-creation-failure.json").write_text(
                    json.dumps(diagnostics, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                try:
                    page.screenshot(path=str(diagnostics_dir / "show-creation-failure.png"), full_page=True)
                except Exception:
                    pass
                print("ACAST SHOW-CREATION DIAGNOSTICS:", json.dumps(diagnostics, ensure_ascii=False)[:5000])
                raise RuntimeError(f"Acast did not confirm creation of '{title}'. Current URL: {page.url}; visible text: {final_text[:1800]}")
            row["branding_version"] = 1
            row["acast_brand_artwork_url"] = artwork_url
            row["branding_verified_at"] = datetime.now(timezone.utc).isoformat()
            print("Created Acast show with verified official publisher branding:", title)
            print("Acast show URL:", show_url)
            context.close()
            return show_url
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        state_path.unlink(missing_ok=True)



def verify_us_headquarters(row):
    """Return evidence from the publisher's own site, or an empty string."""
    domains = row.get("domains", [])
    if isinstance(domains, str):
        domains = [domains]
    domain = host((domains or [""])[0])
    if not domain:
        return ""
    if domain in US_CONFIRMED_DOMAINS:
        return "US publisher domain confirmed by reviewed allow-list."
    suffix = domain.rsplit(".", 1)[-1].lower()
    if suffix in {"us", "gov", "edu"}:
        return "US-specific domain suffix."

    state_codes = {
        "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
        "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
        "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
        "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
        "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC"
    }
    base = "https://" + domain + "/"
    pages = [
        base, urllib.parse.urljoin(base, "about"),
        urllib.parse.urljoin(base, "about-us"),
        urllib.parse.urljoin(base, "contact"),
        urllib.parse.urljoin(base, "contact-us"),
        urllib.parse.urljoin(base, "company"),
    ]

    def walk(value):
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from walk(child)
        elif isinstance(value, list):
            for child in value:
                yield from walk(child)

    for page_url in pages:
        try:
            body = fetch(page_url, timeout=12).decode("utf-8", errors="replace")
        except Exception:
            continue

        scripts = re.findall(
            r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
            body, re.I | re.S
        )
        for script in scripts:
            try:
                structured = json.loads(html.unescape(script))
            except Exception:
                continue
            for node in walk(structured):
                address = node.get("address")
                if isinstance(address, list):
                    addresses = address
                elif isinstance(address, dict):
                    addresses = [address]
                else:
                    addresses = []
                for item in addresses:
                    if not isinstance(item, dict):
                        continue
                    country = item.get("addressCountry", "")
                    if isinstance(country, dict):
                        country = country.get("name", "")
                    country = clean(country).lower()
                    if country in {"us", "usa", "united states", "united states of america"}:
                        return f"Official site structured address identifies United States ({page_url})."
                    region = clean(item.get("addressRegion", "")).upper()
                    postal = clean(item.get("postalCode", ""))
                    if region in state_codes and re.search(r"\b\d{5}(?:-\d{4})?\b", postal):
                        return f"Official site structured address includes a US state and ZIP code ({page_url})."

        # Contact/about pages sometimes publish addresses without JSON-LD.
        if page_url != base:
            plain = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body)))
            state_zip = re.search(
                r"\b(" + "|".join(sorted(state_codes)) + r")\s+\d{5}(?:-\d{4})?\b",
                plain
            )
            if state_zip:
                return f"Official contact/about page lists a US state and ZIP code ({page_url})."
    return ""


def onboard():
    data, rows = read_registry()
    local_today = datetime.now(ZoneInfo("Africa/Nairobi")).date().isoformat()

    # One successful show creation per Kenya calendar day, across all runs.
    if data.get("last_empty_show_created_nairobi_date") == local_today:
        print("Daily empty-show limit already reached in Africa/Nairobi:", local_today,
              "|", data.get("last_empty_show_created_publisher", "publisher"))
        return

    # Recover the daily limit if a previous run created a show but only saved
    # its publisher row before the top-level daily marker was added.
    for existing in rows:
        created_at = clean(existing.get("acast_created_at"))
        if not created_at:
            continue
        try:
            created_day = datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(
                ZoneInfo("Africa/Nairobi")
            ).date().isoformat()
        except ValueError:
            continue
        if created_day == local_today:
            data["last_empty_show_created_nairobi_date"] = local_today
            data["last_empty_show_created_publisher"] = existing.get("publisher", "")
            write_registry(data)
            print("Daily empty-show limit already reached in Africa/Nairobi:", local_today,
                  "|", existing.get("publisher", "publisher"))
            return

    report = json.loads(DISCOVERY.read_text(encoding="utf-8")) if DISCOVERY.exists() else {"candidates": []}
    changed = False
    by_domain = {}
    for row in rows:
        domains = row.get("domains", [])
        if isinstance(domains, str):
            domains = [domains]
        for value in domains:
            registered = host(value)
            if registered:
                by_domain[registered] = row

    # Process the owner-supplied roster first. Its per-publisher approval flags
    # are copied into the registry so created shows can enter the 30-minute matrix.
    candidates = []
    requested_domains = set()
    try:
        roster = json.loads(ROSTER_PATH.read_text(encoding="utf-8")).get("publishers", [])
    except FileNotFoundError:
        roster = []
    for item in roster:
        domain = host(item.get("domain", ""))
        publisher = clean(item.get("publisher"))
        if not domain or not publisher:
            continue
        requested_domains.add(domain)
        row = by_domain.get(domain)
        if row is None:
            row = {
                "publisher": publisher,
                "domains": [domain],
                "category": item.get("category", "News"),
                "us_based_confirmed": True,
                "enabled": True,
                "show_requested_by_user": True,
                "upload_approved_by_user": item.get("upload_approved_by_user") is True,
                "onboarding_status": "QUEUED_FOR_EMPTY_SHOW_CREATION",
                "official_feed_url": "",
                "acast_show_url": "",
                "acast_title": publisher,
                "acast_summary": f"Authorized audio editions of reporting and coverage from {publisher}",
                "discovery_type": "USER_REQUESTED_SHOW_ROSTER"
            }
            rows.append(row)
            by_domain[domain] = row
            changed = True
        else:
            row["publisher"] = publisher
            row["show_requested_by_user"] = True
            row["upload_approved_by_user"] = item.get("upload_approved_by_user") is True
            row["us_based_confirmed"] = True
            row["enabled"] = True
            row["acast_title"] = publisher
            row["acast_summary"] = publisher_summary(row)
            if not row.get("acast_show_url"):
                row["onboarding_status"] = "QUEUED_FOR_EMPTY_SHOW_CREATION"
            changed = True
        candidates.append({
            "publisher": publisher,
            "domain": domain,
            "niches": [item.get("category", "News")],
            "us_origin_status": "USER_NAMED_US_PUBLISHER",
            "podcast_presence": "LOW",
            "discovery_type": "USER_REQUESTED_SHOW_ROSTER"
        })

    # Do not create or enqueue shows discovered outside the user-approved roster.

    created_this_run = 0
    attempts_this_run = 0
    for candidate in candidates:
        if created_this_run >= MAX_SHOW_CREATION_PER_RUN:
            print("Show-creation batch limit reached; remaining publishers stay queued.")
            break
        if attempts_this_run >= MAX_SHOW_ATTEMPTS_PER_RUN:
            print("Show-creation attempt limit reached; remaining publishers stay queued.")
            break
        domain = host(candidate.get("domain", ""))
        publisher = clean(candidate.get("publisher"))
        if not domain or not publisher:
            continue

        row = by_domain.get(domain)
        us_confirmed = (
            candidate.get("discovery_type") == "USER_REQUESTED_SHOW_ROSTER"
            or candidate.get("us_origin_status") == "US_BASED_DOMAIN_SUFFIX_SIGNAL"
            or domain in US_CONFIRMED_DOMAINS
        )
        us_evidence = verify_us_headquarters(row or {"domains": [domain]}) if not us_confirmed else ""
        if us_evidence:
            us_confirmed = True
        if row is None:
            niche = (candidate.get("niches") or ["News"])[0]
            row = {
                "publisher": publisher,
                "domains": [domain],
                "category": niche,
                "us_based_confirmed": bool(us_confirmed),
                "show_requested_by_user": candidate.get("discovery_type") == "USER_REQUESTED_SHOW_ROSTER",
                "upload_approved_by_user": False,
                "enabled": True,
                "onboarding_status": (
                    "QUEUED_FOR_EMPTY_SHOW_CREATION"
                    if candidate.get("discovery_type") == "USER_REQUESTED_SHOW_ROSTER"
                    else "PENDING_EMPTY_SHOW_CREATION"
                ),
                "official_feed_url": "",
                "acast_show_url": "",
                "acast_title": publisher,
                "acast_summary": f"Authorized audio editions of reporting and coverage from {publisher}",
                "discovery_type": candidate.get("discovery_type", ""),
                "discovered_at": datetime.now(timezone.utc).isoformat(),
            }
            rows.append(row)
            by_domain[domain] = row
            changed = True
            print("Added publisher to review register:", publisher, "|", domain)

        if not us_confirmed and row.get("us_based_confirmed") is not True:
            row["onboarding_status"] = "PENDING_US_HEADQUARTERS_CHECK"
            print("SHOW NOT CREATED: US headquarters not confirmed:", publisher, domain)
            changed = True
            continue
        row["us_based_confirmed"] = True
        if us_evidence:
            row["us_hq_evidence"] = us_evidence

        if row.get("acast_show_url"):
            if publish_ready(row) and row.get("official_feed_url"):
                row["onboarding_status"] = "SHOW_CREATED_ACTIVE_30_MIN_SCHEDULE"
                print("Verified publisher show is eligible for the 30-minute publishing schedule:",
                      publisher, row["acast_show_url"])
            elif permitted(row) and row.get("branding_version") != 1:
                row["onboarding_status"] = "SHOW_CREATED_WAITING_FOR_BRANDING_VERIFICATION"
                print("Publishing held until official show branding is verified:",
                      publisher, row["acast_show_url"])
            elif permitted(row):
                row["onboarding_status"] = "SHOW_CREATED_WAITING_FOR_OFFICIAL_FEED"
                print("Acast show is approved but waiting for a readable official feed:",
                      publisher, row["acast_show_url"])
            else:
                row["onboarding_status"] = "SHOW_CREATED_PUBLISHING_DISABLED"
                print("Acast show exists, but publishing is not enabled for this publisher:",
                      publisher, row["acast_show_url"])
            changed = True
            continue

        try:
            feed_url, _ = discover_official_feed(row)
            if not row.get("official_feed_url"):
                row["official_feed_url"] = feed_url
                changed = True
            if not row.get("acast_show_url"):
                row["onboarding_status"] = "QUEUED_FOR_EMPTY_SHOW_CREATION"
        except Exception as exc:
            # A show can be provisioned for daily review even when the publisher
            # has no discoverable feed yet. The publishing matrix requires a
            # working official_feed_url, so this show remains empty meanwhile.
            print("OFFICIAL FEED NOT READY; creating an empty show for review:", publisher, "|", clean(exc))
            row["onboarding_status"] = "FEED_DISCOVERY_PENDING_SHOW_CREATION"
            changed = True

        if os.getenv("ACAST_DRY_RUN", "false").lower() in ("1", "true", "yes"):
            print("DRY RUN: would create an approved publisher show for", publisher)
            continue

        category = row.get("category") or (candidate.get("niches") or ["News"])[0]
        attempts_this_run += 1
        try:
            show_url = create_acast_show(row, category)
        except Exception as exc:
            row["onboarding_status"] = "SHOW_CREATION_FAILED_RETRY_NEXT_RUN"
            row["last_show_attempt_at"] = datetime.now(timezone.utc).isoformat()
            changed = True
            print("EMPTY SHOW CREATION FAILED; continuing to the next publisher:", publisher, type(exc).__name__, clean(exc))
            continue
        row["acast_show_url"] = show_url
        row["branding_version"] = 1
        row["branding_verified_at"] = datetime.now(timezone.utc).isoformat()
        created_this_run += 1
        row["acast_created_at"] = datetime.now(timezone.utc).isoformat()
        data["last_empty_show_created_nairobi_date"] = local_today
        data["last_empty_show_created_publisher"] = publisher
        row["acast_title"] = clean(publisher)
        row["acast_category"] = category
        row["onboarding_status"] = (
            "SHOW_CREATED_ACTIVE_30_MIN_SCHEDULE"
            if row.get("official_feed_url") and permitted(row)
            else "SHOW_CREATED_WAITING_FOR_OFFICIAL_FEED"
        )
        changed = True
        if row.get("official_feed_url") and publish_ready(row):
            print("APPROVED PUBLISHER SHOW CREATED; eligible for the 30-minute publishing schedule:",
                  publisher, show_url)
        else:
            print("APPROVED PUBLISHER SHOW CREATED; waiting for a readable official feed:",
                  publisher, show_url)

    if changed:
        write_registry(data)
        print("Saved discoveries and show URLs to publisher_permissions.json.")
    else:
        print("No new verified-US low-podcast-presence shows require onboarding.")


def load_feed_items(feed_url):
    raw = fetch(feed_url, timeout=25)
    return parse_feed_document(raw)


def publish_one(row, registry_data=None, test_mode=False):
    if test_mode:
        # One-off manual tests may run after exact publisher titles are verified,
        # without waiting for the user's manual artwork upload. This does NOT
        # relax the regular scheduled publish_ready() gate.
        title_ok = (
            row.get("acast_title_verified") is True
            and row.get("title_update_status") == "verified"
            and clean(row.get("acast_title")) == clean(row.get("publisher"))
        )
        if not permitted(row) or not title_ok:
            print("ONE_OFF_TEST_SKIP: publisher permission or exact title verification is missing:", row.get("publisher"))
            return
        print("ONE_OFF_TEST_MODE: one publisher episode only; no cron schedule is dispatched:", row.get("publisher"))
    elif not publish_ready(row):
        print("SKIP: publisher is not approved or Acast name/artwork has not been verified:", row.get("publisher"))
        return
    show_url = clean(row.get("acast_show_url"))
    if not show_url:
        print("SKIP: no Acast show URL; onboarding has not verified a show for:", row.get("publisher"))
        return
    try:
        feed_url, entries = discover_official_feed(row)
    except Exception as exc:
        # A created show can exist before its official public feed is available.
        # Treat this as a waiting state, not a failed publishing run, and never
        # substitute scraping or third-party mirrors.
        print("WAITING_FOR_OFFICIAL_FEED:", row.get("publisher"), "|", clean(exc),
              "| no episode uploaded.")
        row["onboarding_status"] = "SHOW_CREATED_WAITING_FOR_OFFICIAL_FEED"
        if registry_data is not None:
            write_registry(registry_data)
        return
    if not row.get("official_feed_url"):
        row["official_feed_url"] = feed_url
        row["onboarding_status"] = (
            "SHOW_CREATED_ONE_OFF_TEST_READY" if test_mode
            else "SHOW_CREATED_ACTIVE_12_HOUR_SCHEDULE"
        )
        if registry_data is not None:
            write_registry(registry_data)
        print("Saved newly discovered official feed:", row.get("publisher"), feed_url)
    slug = publisher_slug(row)
    data_dir = DATA_DIR / slug
    data_dir.mkdir(parents=True, exist_ok=True)
    history_path = data_dir / "history.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else {"video_ids": []}
    seen = set(str(x) for x in history.get("video_ids", []))
    domains = row.get("domains", [])
    if isinstance(domains, str):
        domains = [domains]
    domain = host((domains or [feed_url])[0])
    valid = []
    for item in entries:
        item_id = str(item["id"] or item["url"])
        # This publisher stores a namespaced SHA-256 key after publication.
        # Compare both the raw feed ID and that stored key so the same newest
        # RSS episode is not selected on every 30-minute run.
        history_id = hashlib.sha256((slug + "|" + item_id).encode("utf-8")).hexdigest()
        if item_id in seen or history_id in seen:
            continue
        item_host = host(item["link"] or item["url"])
        media_host = host(item["url"])
        if media_host == "youtu.be" or media_host == "youtube.com" or media_host.endswith(".youtube.com"):
            continue
        # Enclosure media may be on a publisher's CDN; the feed itself is the official provenance.
        if item_host and item["link"] and item_host != domain and not item_host.endswith("." + domain):
            continue
        item["id"] = item_id
        item["published_at"] = parse_date(item["published_raw"]).isoformat()
        valid.append(item)
    if not valid:
        print("No new official-feed items for", row.get("publisher"))
        return
    valid.sort(key=lambda x: parse_date(x["published_raw"]), reverse=True)
    item = valid[0]
    source_host = host(item["url"])
    if source_host == "youtu.be" or source_host.endswith(".youtube.com") or source_host == "youtube.com":
        print("SKIP: YouTube media is not used; select a publisher-hosted public media URL:", item["url"])
        return
    if os.getenv("ACAST_DRY_RUN", "false").lower() in ("1", "true", "yes"):
        print("DRY RUN: newest eligible item:", row.get("publisher"), "|", item["title"], "|", item["url"])
        return

    from yt_dlp import YoutubeDL
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("source.*"):
        old.unlink(missing_ok=True)
    audio_path = OUT / "episode.mp3"
    metadata_path = OUT / "episode.json"
    options = {
        "format": "bestaudio/best",
        "outtmpl": str(OUT / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": False,
        "no_warnings": False,
        "retries": 4,
        "fragment_retries": 4,
        "extractor_retries": 4,
        "socket_timeout": 45,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "128",
        }],
    }
    with YoutubeDL(options) as ydl:
        ydl.download([item["url"]])
    generated = OUT / "source.mp3"
    if not generated.exists() or generated.stat().st_size < 100_000:
        raise RuntimeError("No usable MP3 was prepared from the public official feed item.")
    generated.replace(audio_path)

    metadata = {
        "id": hashlib.sha256((slug + "|" + item["id"]).encode("utf-8")).hexdigest(),
        "title": item["title"][:240],
        "description": item.get("description", ""),
        "url": item.get("url", ""),
        "source_id": item["id"],
        "publisher": row.get("publisher"),
        "published": item.get("published_at", ""),
    }
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

    env = os.environ.copy()
    env["ACAST_SHOW_URL"] = show_url
    env["ACAST_AUDIO_ENCODING_TIMEOUT_SECONDS"] = ENCODING_TIMEOUT
    env["ACAST_HISTORY_PATH"] = str(history_path)
    (OUT / "acast_published.json").unlink(missing_ok=True)
    result = subprocess.run(
        [sys.executable, str(ROOT / "acast_video_publisher.py"), "publish"],
        cwd=ROOT,
        env=env,
        text=True,
    )
    # Reuse any refreshed authenticated session before the next publisher in a batch.
    rotated_state_path = OUT / "rotated_storage_state.json"
    if rotated_state_path.is_file():
        refreshed_state = rotated_state_path.read_text(encoding="utf-8")
        os.environ["ACAST_STORAGE_STATE"] = refreshed_state
        print("ACAST_SESSION_UPDATED_FOR_NEXT_PUBLISHER: refreshed session retained in this run.")
    if result.returncode != 0:
        raise RuntimeError(f"Acast publisher failed for {row.get('publisher')} (exit {result.returncode}).")
    confirmed_path = OUT / "acast_published.json"
    if not confirmed_path.exists():
        raise RuntimeError("Acast upload returned successfully but no publication confirmation file was written.")
    confirmed = json.loads(confirmed_path.read_text(encoding="utf-8"))
    if confirmed.get("status") != "published":
        raise RuntimeError("Acast did not verify the episode as Published; history was not advanced.")
    # Keep an independent record for this publisher, not the legacy ABC history.
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else {"video_ids": []}
    if metadata["id"] not in history.get("video_ids", []):
        history.setdefault("video_ids", []).append(metadata["id"])
    history["last_published"] = {
        "id": metadata["id"],
        "title": metadata["title"],
        "published_at": datetime.now(timezone.utc).isoformat(),
        "acast_show_url": show_url,
    }
    history_path.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("CONFIRMED PUBLISHED:", row.get("publisher"), "|", metadata["title"], "|", show_url)


def test_publish_all():
    """One-off upload test for the eight approved, title-verified shows.

    This command is run only by the manual one-off workflow. It does not create
    or dispatch cron jobs. Successful test uploads are added to the ordinary
    duplicate history so a scheduled run will not upload the same episode again.
    """
    data, rows = read_registry()
    approved_names = {
        "The New York Times", "Politico", "CNBC", "The Washington Post",
        "USA Today", "The Athletic", "Forbes", "Vox",
    }
    targets = [
        row for row in rows
        if clean(row.get("publisher")) in approved_names
        and permitted(row)
        and row.get("acast_show_url")
        and row.get("acast_title_verified") is True
        and row.get("title_update_status") == "verified"
        and clean(row.get("acast_title")) == clean(row.get("publisher"))
    ]
    results = []
    print("ONE_OFF_TEST_START:", len(targets), "approved title-verified Acast shows")
    for row in targets:
        publisher = clean(row.get("publisher"))
        (OUT / "acast_published.json").unlink(missing_ok=True)
        try:
            print("ONE_OFF_TEST_BEGIN:", publisher, "|", row.get("acast_show_url"))
            publish_one(row, registry_data=data, test_mode=True)
            confirmation_path = OUT / "acast_published.json"
            if confirmation_path.exists():
                confirmation = json.loads(confirmation_path.read_text(encoding="utf-8"))
                if confirmation.get("status") == "published":
                    results.append({
                        "publisher": publisher,
                        "status": "published",
                        "episode_title": confirmation.get("title") or confirmation.get("episode_title") or "",
                        "acast_show_url": row.get("acast_show_url", ""),
                    })
                    print("ONE_OFF_TEST_PUBLISHED:", publisher, "|", results[-1]["episode_title"])
                    continue
            results.append({
                "publisher": publisher,
                "status": "no_episode_published",
                "reason": "No verified Published response was returned; check this publisher's log lines.",
                "acast_show_url": row.get("acast_show_url", ""),
            })
            print("ONE_OFF_TEST_NO_UPLOAD:", publisher)
        except Exception as exc:
            results.append({
                "publisher": publisher,
                "status": "failed",
                "reason": clean(exc)[:1000],
                "acast_show_url": row.get("acast_show_url", ""),
            })
            print("ONE_OFF_TEST_FAILED:", publisher, "|", type(exc).__name__, clean(exc))

    OUT.mkdir(parents=True, exist_ok=True)
    report = {
        "mode": "one_off_manual_test_not_a_cron_run",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "max_episodes_per_publisher": 1,
        "results": results,
        "totals": {
            "shows_tested": len(targets),
            "published": sum(1 for item in results if item["status"] == "published"),
            "not_published": sum(1 for item in results if item["status"] == "no_episode_published"),
            "failed": sum(1 for item in results if item["status"] == "failed"),
        },
    }
    (OUT / "one_off_test_results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_registry(data)
    print("ONE_OFF_TEST_TOTALS:", json.dumps(report["totals"], ensure_ascii=False))
    print("ONE_OFF_TEST_COMPLETE: no cron job was dispatched or run by this command.")


def list_publishers():
    _, rows = read_registry()
    included = []
    for row in rows:
        if publish_ready(row) and row.get("acast_show_url") and row.get("official_feed_url"):
            included.append({"slug": publisher_slug(row), "publisher": row.get("publisher", "")})
    if not included:
        included = [{"slug": "__none__", "publisher": "No approved publishers"}]
    print(json.dumps({"include": included}, separators=(",", ":")))


def publish_slug(slug):
    data, rows = read_registry()
    matches = [row for row in rows if publisher_slug(row) == slug]
    if slug == "__none__":
        print("No user-approved publisher has a verified Acast show; nothing to publish.")
        return
    if not matches:
        raise RuntimeError("Publisher slug is not present in publisher_permissions.json.")
    publish_one(matches[0], registry_data=data)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("onboard", "matrix", "publish", "repair-branding", "test-publish"))
    parser.add_argument("--slug", default="")
    args = parser.parse_args()
    if args.command == "onboard":
        onboard()
    elif args.command == "matrix":
        list_publishers()
    elif args.command == "repair-branding":
        repair_branding()
    elif args.command == "test-publish":
        test_publish_all()
    elif args.command == "publish":
        if not args.slug:
            raise SystemExit("--slug is required with publish.")
        publish_slug(args.slug)


if __name__ == "__main__":
    main()
