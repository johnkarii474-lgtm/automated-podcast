#!/usr/bin/env python3
"""Autonomous US niche-news discovery, Acast show creation and audio updates."""
import difflib
import email.utils
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from yt_dlp import YoutubeDL
import acast_video_publisher as acast

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT / "auto_outlet_registry.json"
BLOCKS = ROOT / "auto_outlet_blocks.json"
OUTLETS = ROOT / "auto_outlets"
WORK = ROOT / "output" / "auto-outlet-agent"
UA = "Mozilla/5.0 (compatible; USNewsAcastAutomation/1.0)"
TRENDS = "https://trends.google.com/trending/rss?geo=US"
NEWS_FEED = "https://news.google.com/rss/headlines/section/topic/{topic}?hl=en-US&gl=US&ceid=US:en"
ITUNES = "https://itunes.apple.com/search"
NETWORK_ID = os.getenv("ACAST_NETWORK_ID", "68d25b71325b3a0ac83f88c4")
TOPICS = {
    "NATION": "News", "WORLD": "News", "BUSINESS": "Business News",
    "TECHNOLOGY": "Tech News", "ENTERTAINMENT": "Entertainment News",
    "SPORTS": "Sports News", "SCIENCE": "News", "HEALTH": "News",
}
CATEGORIES = {
    "NATION": ["News", "Daily News"], "WORLD": ["News", "Daily News"],
    "BUSINESS": ["Business News", "News"], "TECHNOLOGY": ["Tech News", "News"],
    "ENTERTAINMENT": ["Entertainment News", "News"],
    "SPORTS": ["Sports News", "News"], "SCIENCE": ["News"],
    "HEALTH": ["News"],
}
US_TLDS = {"com", "org", "net", "us", "gov", "edu", "news", "media", "tv", "co", "io", "ai"}
SKIP_DOMAINS = {"abcnews.com", "cbsnews.com", "foxnews.com", "pbs.org"}
EXCLUDED = {"news.google.com", "google.com", "youtube.com", "youtu.be", "facebook.com", "x.com",
            "twitter.com", "instagram.com", "tiktok.com", "reddit.com", "wikipedia.org"}
LOCAL_OUTLETS = [
    ("The National Desk", "thenationaldesk.com"),
    ("TAPinto", "tapinto.net"), ("ARLnow", "arlnow.com"),
    ("Oil City News", "oilcity.news"), ("Lost Coast Outpost", "lostcoastoutpost.com"),
    ("BoiseDev", "boisedev.com"), ("FFXnow", "ffxnow.com"),
    ("The Lawrence Times", "lawrencekstimes.com"), ("Universal Hub", "universalhub.com"),
    ("Edhat", "edhat.com"), ("Muddy River News", "muddyrivernews.com"),
    ("Richland Source", "richlandsource.com"), ("Greater Long Island", "greaterlongisland.com"),
    ("StateCollege.com", "statecollege.com"), ("Columbus Underground", "columbusunderground.com"),
    ("Rough Draft Atlanta", "roughdraftatlanta.com"),
]


def utcnow():
    return datetime.now(timezone.utc).isoformat()


# Shared timestamp helper used by both discovery and registry writes.
now_iso = utcnow


def lname(tag):
    return tag.rsplit("}", 1)[-1].split(":")[-1].lower()


def clean(value):
    return re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()


def descendants(node, tag):
    return [x for x in node.iter() if lname(x.tag) == tag.lower()]


def txt(node, tag):
    values = descendants(node, tag)
    return clean(values[0].text) if values else ""


def get_bytes(url, accept="*/*", timeout=15, method="GET"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read(), response.geturl(), response.headers.get("Content-Type", "")


def get_xml(url):
    raw, _, _ = get_bytes(url, "application/rss+xml,application/atom+xml,application/xml,text/xml,*/*;q=0.8")
    return ET.fromstring(raw)


def host(url):
    try:
        value = (urlparse(url if "://" in str(url) else "https://" + str(url)).hostname or "").lower()
        if value.startswith("www."):
            value = value[4:]
        return "" if value in EXCLUDED else value
    except Exception:
        return ""


def us_host(domain):
    return bool(domain) and domain.rsplit(".", 1)[-1].lower() in US_TLDS


def slug(value):
    return (re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")[:60] or "us-news-outlet")


def load_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def registry_data():
    data = load_json(REGISTRY, {"publishers": []})
    if not isinstance(data.get("publishers"), list):
        raise RuntimeError("auto_outlet_registry.json must contain a publishers array.")
    return data


def blocked(name, domain):
    data = load_json(BLOCKS, {"domains": [], "publishers": []})
    names = {re.sub(r"[^a-z0-9]+", " ", str(x).lower()).strip() for x in data.get("publishers", [])}
    domains = {host(x) for x in data.get("domains", [])}
    return domain in domains or re.sub(r"[^a-z0-9]+", " ", name.lower()).strip() in names


def collect_observations():
    store = {}
    feed_counts = {}

    def add(name, domain, category, headline, url, trending=False):
        if not name or not domain:
            return
        row = store.setdefault(domain, {"publisher": name, "domain": domain, "categories": set(),
                                        "headlines": set(), "article_urls": set(), "trend_topics": set()})
        if len(name) > len(row["publisher"]):
            row["publisher"] = name
        row["categories"].add(category)
        if headline:
            row["headlines"].add(headline)
        if url:
            row["article_urls"].add(url)
        if trending:
            row["trend_topics"].add(category)

    for topic, label in TOPICS.items():
        try:
            root = get_xml(NEWS_FEED.format(topic=topic))
            count = 0
            for item in descendants(root, "item")[:70]:
                source_nodes = descendants(item, "source")
                if not source_nodes:
                    continue
                name = clean(source_nodes[0].text)
                domain = host(source_nodes[0].attrib.get("url", ""))
                title, link = txt(item, "title"), txt(item, "link")
                if name and us_host(domain):
                    add(name, domain, topic, title, link)
                    count += 1
            feed_counts[topic] = count
        except Exception as exc:
            feed_counts[topic] = 0
            print("News topic feed failed", topic, type(exc).__name__, str(exc)[:120])

    try:
        root = get_xml(TRENDS)
        trend_count = 0
        for item in descendants(root, "item")[:10]:
            trend = txt(item, "title")
            for story in descendants(item, "news_item"):
                name, title, link = txt(story, "news_item_source"), txt(story, "news_item_title"), txt(story, "news_item_url")
                domain = host(link)
                if name and us_host(domain):
                    add(name, domain, "TRENDING:" + trend, title, link, True)
                    trend_count += 1
        feed_counts["TRENDING_NOW"] = trend_count
    except Exception as exc:
        feed_counts["TRENDING_NOW"] = 0
        print("Trends feed failed", type(exc).__name__, str(exc)[:120])

    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    local_count = 0
    for name, domain in LOCAL_OUTLETS:
        query = urllib.parse.urlencode({"q": "site:" + domain + " after:" + since,
                                        "hl": "en-US", "gl": "US", "ceid": "US:en"})
        try:
            root = get_xml("https://news.google.com/rss/search?" + query)
        except Exception:
            continue
        for item in descendants(root, "item")[:5]:
            title, link = txt(item, "title"), txt(item, "link")
            if title:
                add(name, domain, "LOCAL_NEWS", title, link)
                local_count += 1
    feed_counts["LOCAL_NEWS"] = local_count

    output = []
    for row in store.values():
        for key in ("categories", "headlines", "trend_topics"):
            row[key] = sorted(row[key])
        row["article_urls"] = list(dict.fromkeys(row["article_urls"]))[:20]
        row["score"] = len(row["categories"]) * 10 + len(row["headlines"]) + len(row["trend_topics"]) * 12
        output.append(row)
    # Give active local outlets a fair chance in the low-podcast scan;
    # otherwise large national networks dominate the first candidate page.
    local_domains = {domain for _, domain in LOCAL_OUTLETS}
    output.sort(
        key=lambda x: (
            x["domain"] in local_domains,
            x["score"],
            len(x["headlines"]),
        ),
        reverse=True,
    )
    return output, feed_counts


def apple_search(name):
    query = urllib.parse.urlencode({"term": name, "entity": "podcast", "country": "us", "limit": 50})
    raw, _, _ = get_bytes(ITUNES + "?" + query, "application/json")
    data = json.loads(raw.decode("utf-8", errors="replace"))
    target = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    found, seen = [], set()
    for item in data.get("results", []):
        text = re.sub(r"[^a-z0-9]+", " ", (str(item.get("artistName", "")) + " " + str(item.get("collectionName", ""))).lower()).strip()
        ratio = difflib.SequenceMatcher(None, target, text).ratio()
        overlap = len(set(target.split()) & set(text.split())) / max(1, len(set(target.split())))
        score = 1.0 if target and target in text else max(ratio * 0.75, overlap * 0.85)
        if score < 0.66:
            continue
        key = item.get("collectionId") or item.get("collectionName")
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "title": item.get("collectionName", ""),
            "artist": item.get("artistName", ""),
            "url": item.get("collectionViewUrl", ""),
            "feed_url": item.get("feedUrl", ""),
            "release_date": item.get("releaseDate", ""),
            "latest_release_date": item.get("latestReleaseDate", ""),
            "track_count": item.get("trackCount"),
            "score": round(score, 2),
        })
    return found


def apple_podcast_activity(matches, inactive_days=180):
    """Return active and stale Apple matches using latest release date, not show age."""
    now = datetime.now(timezone.utc)
    active, stale, unknown = [], [], []
    for item in matches:
        value = str(item.get("release_date") or item.get("latest_release_date") or "").strip()
        try:
            released = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if released.tzinfo is None:
                released = released.replace(tzinfo=timezone.utc)
            if (now - released.astimezone(timezone.utc)).days <= inactive_days:
                active.append(item)
            else:
                stale.append(item)
        except Exception:
            unknown.append(item)
    return active, stale, unknown


def podcast_feed_is_recent(feed_url, recent_days=180):
    """Check a publisher-linked RSS feed for actual recent audio episodes."""
    try:
        root = get_xml(feed_url)
    except Exception:
        return False
    now = datetime.now(timezone.utc)
    for item in descendants(root, "item")[:100]:
        has_audio = False
        for node in item.iter():
            if lname(node.tag) not in {"enclosure", "content"}:
                continue
            url = node.attrib.get("url") or node.attrib.get("href") or ""
            mime = (node.attrib.get("type") or "").lower()
            if mime.startswith("audio/") or re.search(r"\.(mp3|m4a|aac|wav)(?:$|[?#])", url, re.I):
                has_audio = True
                break
        if not has_audio:
            continue
        date = txt(item, "pubDate") or txt(item, "published") or txt(item, "updated")
        try:
            released = email.utils.parsedate_to_datetime(date)
            if released.tzinfo is None:
                released = released.replace(tzinfo=timezone.utc)
            if (now - released.astimezone(timezone.utc)).days <= recent_days:
                return True
        except Exception:
            continue
    return False


US_STATE_NAMES = (
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado",
    "Connecticut", "Delaware", "Florida", "Georgia", "Hawaii", "Idaho",
    "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana",
    "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota",
    "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada",
    "New Hampshire", "New Jersey", "New Mexico", "New York",
    "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon",
    "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota",
    "Tennessee", "Texas", "Utah", "Vermont", "Virginia", "Washington",
    "West Virginia", "Wisconsin", "Wyoming", "District of Columbia",
)
US_STATE_CODES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|"
    "MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|"
    "TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
KNOWN_US_LOCAL_DOMAINS = {domain for _, domain in LOCAL_OUTLETS}


def structured_us_address(value):
    found = False
    regions = {x.lower() for x in US_STATE_NAMES}
    codes = set(US_STATE_CODES.split("|"))
    def walk(obj):
        nonlocal found
        if isinstance(obj, list):
            for x in obj:
                walk(x)
        elif isinstance(obj, dict):
            for key, val in obj.items():
                key_norm = str(key).lower().replace("_", "")
                if key_norm in {"addresscountry", "country"}:
                    country = clean(val if isinstance(val, str) else json.dumps(val)).lower()
                    if country in {"us", "usa", "united states", "united states of america"}:
                        found = True
                if key_norm in {"addressregion", "region"}:
                    region = clean(val).lower()
                    if region in regions or region.upper() in codes:
                        found = True
                walk(val)
    walk(value)
    return found


def page_has_us_location(body):
    # JSON-LD Organization/NewsMediaOrganization/PostalAddress metadata.
    for raw in re.findall(
        r"<script\b[^>]*type\s*=\s*['\"]application/ld\+json['\"][^>]*>(.*?)</script>",
        body, re.I | re.S
    ):
        try:
            if structured_us_address(json.loads(html.unescape(raw))):
                return True, "schema_org_us_address"
        except Exception:
            continue

    # Explicit geo tags are stronger than the .com TLD or US-edition RSS appearance.
    for match in re.finditer(
        r"<meta\b[^>]*(?:name|property)\s*=\s*['\"]geo\.region['\"][^>]*content\s*=\s*['\"]([^'\"]+)",
        body, re.I
    ):
        if re.match(r"US(?:-|$)", match.group(1).strip(), re.I):
            return True, "geo_region_us"

    text = clean(re.sub(r"<script\b.*?</script>|<style\b.*?</style>", " ", body, flags=re.I | re.S))
    # Address format used in publisher footers and contact/about pages.
    if re.search(r",\s*(?:" + US_STATE_CODES + r")\s+\d{5}(?:-\d{4})?\b", text, re.I):
        return True, "us_postal_address"

    state_pattern = r"\b(?:" + "|".join(re.escape(x) for x in US_STATE_NAMES) + r")\b"
    location_context = r"\b(?:headquartered|headquarters|based|located|office|offices|newsroom|studio|address|contact)\b"
    for match in re.finditer(location_context, text, re.I):
        nearby = text[max(0, match.start() - 120):match.end() + 220]
        if re.search(state_pattern, nearby, re.I):
            return True, "publisher_location_mentions_us_state"

    if re.search(r"\b(?:United States of America|United States|USA)\b", text, re.I):
        # Only accept an explicit US identity if it appears alongside publisher
        # ownership/contact context rather than as a story topic.
        if re.search(r"\b(?:about us|contact us|our newsroom|our offices|headquartered|based in|locations)\b", text, re.I):
            return True, "publisher_about_or_contact_identifies_us"

    return False, "no_verified_us_location"


def inspect_homepage(domain):
    homepage = "https://" + domain + "/"
    try:
        raw, final_url, _ = get_bytes(homepage, "text/html,application/xhtml+xml", 15)
        body = raw[:1_500_000].decode("utf-8", errors="replace")
    except Exception as exc:
        return {
            "checked": False, "us_verified": domain in KNOWN_US_LOCAL_DOMAINS,
            "us_evidence": "known_us_local_outlet" if domain in KNOWN_US_LOCAL_DOMAINS else "",
            "podcast": None, "videos": [], "feeds": [], "error": str(exc)[:160]
        }

    videos, feeds, about_links = [], [], []
    for attrs, inner in re.findall(r"<a\b([^>]*)>(.*?)</a>", body, re.I | re.S):
        href = re.search(r'href\s*=\s*["\']([^"\']+)', attrs, re.I)
        if not href:
            continue
        url = urllib.parse.urljoin(final_url, html.unescape(href.group(1)))
        label = clean(re.sub(r"<[^>]+>", " ", inner))
        evidence = (url + " " + label).lower()
        target_host = host(url)
        # An official publisher-site link to a video platform is sufficient
        # provenance; the normal extractor still has to succeed before use.
        if (
            any(word in evidence for word in ("video", "videos", "watch", "live", "multimedia", "stream"))
            or target_host in {"youtube.com", "youtu.be", "vimeo.com", "player.vimeo.com"}
            or target_host.endswith(".brightcove.net")
        ):
            if target_host == domain or target_host.endswith("." + domain) or target_host in {
                "youtube.com", "youtu.be", "vimeo.com", "player.vimeo.com"
            } or target_host.endswith(".brightcove.net"):
                videos.append(url)
        if "podcast" in evidence:
            feeds.append(url)
        if any(word in evidence for word in ("about", "contact", "newsroom", "who we are", "locations", "our team")):
            if target_host == domain or target_host.endswith("." + domain):
                about_links.append(url)

    for tag in re.findall(r"<link\b[^>]*>", body, re.I):
        if re.search(r"application/rss\+xml|application/atom\+xml", tag, re.I):
            href = re.search(r'href\s*=\s*["\']([^"\']+)', tag, re.I)
            if href:
                feeds.append(urllib.parse.urljoin(final_url, html.unescape(href.group(1))))

    us_verified, us_evidence = page_has_us_location(body)
    if not us_verified and domain in KNOWN_US_LOCAL_DOMAINS:
        us_verified, us_evidence = True, "known_us_local_outlet"
    if not us_verified:
        for about_url in list(dict.fromkeys(about_links))[:3]:
            try:
                about_raw, _, _ = get_bytes(about_url, "text/html,application/xhtml+xml", 8)
                about_body = about_raw[:900_000].decode("utf-8", errors="replace")
                us_verified, us_evidence = page_has_us_location(about_body)
                if us_verified:
                    break
            except Exception:
                continue

    # Only count explicit podcast links/feeds; an incidental word in article
    # text, tags or an old post should not disqualify an otherwise low-presence outlet.
    podcast_links = list(dict.fromkeys(
        url for url in feeds if re.search(r"podcast|audio", url, re.I)
    ))
    for attrs, inner in re.findall(r"<a\b([^>]*)>(.*?)</a>", body, re.I | re.S):
        href = re.search(r'href\s*=\s*["\']([^"\']+)', attrs, re.I)
        label = clean(re.sub(r"<[^>]+>", " ", inner))
        if href and "podcast" in (href.group(1) + " " + label).lower():
            podcast_links.append(urllib.parse.urljoin(final_url, html.unescape(href.group(1))))
    structured_podcast = bool(re.search(
        r'"@type"\s*:\s*"(?:PodcastSeries|PodcastEpisode)"', body, re.I
    ))
    podcast_links = list(dict.fromkeys(podcast_links))[:20]
    active_podcast_feed = any(podcast_feed_is_recent(url) for url in list(dict.fromkeys(podcast_links + feeds))[:8])
    podcast_signal = bool(podcast_links) or structured_podcast
    return {
        "checked": True,
        "us_verified": us_verified,
        "us_evidence": us_evidence,
        "podcast": podcast_signal,
        "podcast_links": podcast_links,
        "active_podcast_feed": active_podcast_feed,
        "videos": list(dict.fromkeys(videos))[:20],
        "feeds": list(dict.fromkeys(feeds))[:20],
        "error": "",
    }


def rss_has_media(feed_url):
    try:
        root = get_xml(feed_url)
    except Exception:
        return 0
    count = 0
    for item in descendants(root, "item")[:80]:
        for node in item.iter():
            if lname(node.tag) not in {"enclosure", "content"}:
                continue
            url = node.attrib.get("url") or node.attrib.get("href") or ""
            mime = (node.attrib.get("type") or "").lower()
            path = urlparse(url).path.lower()
            if mime.startswith(("audio/", "video/")) or re.search(r"\.(mp3|m4a|aac|wav|mp4|m4v|mov|m3u8)$", path):
                count += 1
    return count


def probe_archive(url):
    opts = {"quiet": True, "no_warnings": True, "ignoreerrors": True, "skip_download": True,
            "extract_flat": False, "socket_timeout": 10, "retries": 1, "extractor_retries": 1, "playlistend": 5}
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        print("Skipping inaccessible official media page", url, type(exc).__name__)
        return False
    entries = info.get("entries") if isinstance(info, dict) else None
    return isinstance(entries, list) and len([x for x in entries if isinstance(x, dict)]) >= 2


def extract_embedded_video(page_url, body=None):
    """Find a publicly linked video file embedded by the publisher's own article."""
    if body is None:
        try:
            raw, final_url, _ = get_bytes(page_url, "text/html,application/xhtml+xml", 12)
            body = raw[:3_000_000].decode("utf-8", errors="replace")
        except Exception:
            return None
    else:
        final_url = page_url

    # Publisher-owned video embeds (including Sinclair's data-mediatype/data-url format).
    for tag in re.findall(r"<[^>]+>", body, re.I):
        attrs = {}
        for key, value in re.findall(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*["']([^"']*)["']""", tag):
            attrs[key.lower()] = html.unescape(value)
        url = attrs.get("data-url") or attrs.get("contenturl") or attrs.get("src")
        media_type = (attrs.get("data-mediatype") or attrs.get("type") or "").lower()
        if url and (
            media_type == "video"
            or re.search(r"\.(m3u8|mp4|m4v|mov)(?:$|[?#])", url, re.I)
        ):
            media_url = urllib.parse.urljoin(final_url, url)
            if media_url.startswith(("https://", "http://")):
                return {
                    "media_url": media_url,
                    "title": clean(attrs.get("data-title") or attrs.get("title") or ""),
                    "description": clean(attrs.get("data-caption") or ""),
                }

    patterns = [
        r"""<meta\b[^>]*(?:property|name)\s*=\s*["']og:video(?::url)?["'][^>]*content\s*=\s*["']([^"']+)""",
        r"""<video\b[^>]*src\s*=\s*["']([^"']+)""",
        r"""<source\b[^>]*src\s*=\s*["']([^"']+)""",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, body, re.I):
            url = urllib.parse.urljoin(final_url, html.unescape(match.group(1)))
            if url.startswith(("https://", "http://")) and re.search(r"\.(m3u8|mp4|m4v|mov)(?:$|[?#])", url, re.I):
                return {"media_url": url, "title": "", "description": ""}

    # JSON-LD VideoObject contentUrl can expose a direct public media file.
    for raw in re.findall(
        r"""<script\b[^>]*type\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>""",
        body, re.I | re.S
    ):
        try:
            data = json.loads(html.unescape(raw))
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                kind = item.get("@type", "")
                is_video = (
                    any(str(x).lower() == "videoobject" for x in kind)
                    if isinstance(kind, list)
                    else str(kind).lower() == "videoobject"
                )
                if is_video:
                    for key in ("contentUrl", "embedUrl"):
                        value = item.get(key)
                        if isinstance(value, str):
                            url = urllib.parse.urljoin(final_url, value)
                            if re.search(r"\.(m3u8|mp4|m4v|mov)(?:$|[?#])", url, re.I):
                                return {
                                    "media_url": url,
                                    "title": clean(item.get("name", "")),
                                    "description": clean(item.get("description", "")),
                                }
                stack.extend(v for v in item.values() if isinstance(v, (dict, list)))
    return None


def probe_public_media_url(media_url):
    options = {
        "quiet": True, "no_warnings": True, "ignoreerrors": True,
        "skip_download": True, "socket_timeout": 12,
        "retries": 1, "extractor_retries": 1,
    }
    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(media_url, download=False)
    except Exception as exc:
        print("Public embedded media is not normally extractable:", type(exc).__name__, str(exc)[:160])
        return False
    return isinstance(info, dict) and bool(info.get("formats") or info.get("url") or info.get("entries"))


def site_search_feed(domain):
    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    query = urllib.parse.urlencode({
        "q": "site:" + domain + " after:" + since,
        "hl": "en-US", "gl": "US", "ceid": "US:en",
    })
    return "https://news.google.com/rss/search?" + query


def detect_source(homepage, candidate):
    for feed in homepage.get("feeds", [])[:10]:
        if rss_has_media(feed) >= 2:
            return {"type": "rss_media", "url": feed}

    # Some publishers expose video directly in their own article HTML instead of media RSS.
    for page in candidate.get("article_urls", [])[:8]:
        try:
            raw, final_url, _ = get_bytes(page, "text/html,application/xhtml+xml", 12)
        except Exception:
            continue
        page_domain = host(final_url)
        if page_domain != candidate["domain"] and not page_domain.endswith("." + candidate["domain"]):
            continue
        body = raw[:3_000_000].decode("utf-8", errors="replace")
        media = extract_embedded_video(final_url, body)
        if media and probe_public_media_url(media["media_url"]):
            return {
                "type": "article_video",
                "url": site_search_feed(candidate["domain"]),
                "sample_page": final_url,
                "sample_media": media["media_url"],
            }

    pages = list(homepage.get("videos", []))[:3] + candidate.get("article_urls", [])[:2]
    checked = set()
    for page in pages[:5]:
        if page in checked:
            continue
        checked.add(page)
        page_host = host(page)
        if page_host != candidate["domain"] and not page_host.endswith("." + candidate["domain"]):
            if page not in homepage.get("videos", []):
                continue
        if probe_archive(page):
            return {"type": "video_archive", "url": page}
    return None


def choose_niche(candidate):
    codes = set(candidate.get("categories", []))
    for code in ("SPORTS", "BUSINESS", "TECHNOLOGY", "ENTERTAINMENT", "SCIENCE", "HEALTH", "NATION", "WORLD"):
        if code in codes:
            return code
    return "NATION"


def find_existing_show(page, network_id, title):
    url = f"https://open.acast.com/networks/{network_id}"
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)
    anchors = page.locator('a[href*="/shows/"]')
    for i in range(min(anchors.count(), 300)):
        a = anchors.nth(i)
        try:
            if clean(a.inner_text()).casefold() == title.casefold():
                href = a.get_attribute("href") or ""
                m = re.search(r"/networks/([^/?#]+)/shows/([^/?#]+)", href)
                if m and m.group(2).lower() not in {"new", "create"}:
                    return f"https://open.acast.com/networks/{m.group(1)}/shows/{m.group(2)}"
        except Exception:
            continue
    return ""


def create_show(publisher, domain, niche, slug_value):
    from playwright.sync_api import sync_playwright
    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    if not state:
        raise RuntimeError("ACAST_STORAGE_STATE secret is required for new Acast shows.")
    WORK.mkdir(parents=True, exist_ok=True)
    state_path = WORK / f"state-{slug_value}.json"
    state_path.write_text(state, encoding="utf-8")
    title = f"{publisher} — {TOPICS.get(niche, 'News')} Audio"
    summary = (
        f"An authorized audio edition of selected {TOPICS.get(niche, 'US news')} coverage from {publisher}. "
        "Episodes are sourced from the publisher's official public media updates and distributed under written permission."
    )
    browser = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=str(state_path))
            page = context.new_page()
            page.goto("https://open.acast.com/networks", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2500)
            network_match = re.search(r"/networks/([^/?#]+)", page.url)
            network_id = network_match.group(1) if network_match else NETWORK_ID

            existing = find_existing_show(page, network_id, title)
            if existing:
                context.close()
                print("Reusing existing Acast show:", existing)
                return existing

            new_show = page.get_by_text("New show", exact=True)
            if not new_show.count():
                new_show = page.get_by_role("button", name=re.compile("New show", re.I))
            if not new_show.count():
                raise RuntimeError("Acast New show control was not found.")
            new_show.first.click()
            page.wait_for_timeout(1000)
            create_option = page.get_by_text("I want to create a new show", exact=False)
            if create_option.count():
                create_option.first.click()
            else:
                create_option = page.get_by_role("button", name=re.compile("I want to create a new show", re.I))
                if not create_option.count():
                    raise RuntimeError("Acast create-new-show option was not found.")
                create_option.first.click()
            page.wait_for_timeout(2000)

            page.locator("#title").fill(title)
            page.locator('input[data-testid="alias-input"]').fill(slug_value)
            page.locator('.ql-editor[contenteditable="true"]').fill(summary)

            # Acast uses a tree-select with these confirmed labels.
            categories = {
                "SPORTS": ["Sports News", "News"],
                "BUSINESS": ["Business News", "News"],
                "TECHNOLOGY": ["Tech News", "News"],
                "ENTERTAINMENT": ["Entertainment News", "News"],
                "SCIENCE": ["News"],
                "HEALTH": ["News"],
                "NATION": ["News", "Daily News"],
                "WORLD": ["News", "Daily News"],
            }.get(niche, ["News"])
            category_input = page.locator(".ant-tree-select input[role='combobox']")
            if not category_input.count():
                raise RuntimeError("Acast category selector was not found.")
            for category in categories[:3]:
                category_input.fill(category)
                page.wait_for_timeout(350)
                option = page.get_by_text(category, exact=True)
                if option.count():
                    option.last.click()
                    page.wait_for_timeout(200)
                else:
                    raise RuntimeError(f"Acast category option was not found: {category}")

            lang = page.locator("#lang")
            lang.locator("xpath=../..").click()
            page.wait_for_timeout(350)
            lang.fill("English")
            page.wait_for_timeout(500)
            visible_options = page.locator('[role="option"]:visible')
            english_option = visible_options.filter(has_text=re.compile(r"\bEnglish\b", re.I))
            if english_option.count():
                english_option.first.click()
            else:
                # Some Acast builds render the selected language as a bare code.
                en_option = visible_options.filter(has_text=re.compile(r"^\s*en\s*$", re.I))
                if en_option.count():
                    en_option.first.click()
                else:
                    # Read the current list into the error report without selecting a guess.
                    raise RuntimeError(
                        "Acast English language option was not visible after searching. "
                        f"Visible options: {visible_options.all_inner_texts()}"
                    )
            selected_language = clean(lang.locator("xpath=../..").inner_text())
            if not re.search(r"\bEnglish\b|\ben\b", selected_language, re.I):
                raise RuntimeError(f"Acast language selection did not persist: {selected_language!r}")

            # Keywords are optional. Do not send Enter to this field because
            # Acast may treat it as the form's default submit action.
            page.wait_for_timeout(500)
            create_button = page.locator("button").filter(
                has_text=re.compile("Create my new show", re.I)
            ).last
            if not create_button.count():
                create_button = page.get_by_text("Create my new show", exact=True).last

            form_diag = ROOT / "output" / "auto-outlet-discovery"
            form_diag.mkdir(parents=True, exist_ok=True)
            if not create_button.count() or not create_button.is_visible():
                try:
                    page.screenshot(path=str(form_diag / "acast-create-form-missing-button.png"), full_page=True)
                except Exception:
                    pass
                form_state = {
                    "url": page.url,
                    "title": page.title(),
                    "text": page.locator("body").inner_text()[:5000],
                    "buttons": page.locator("button").all_inner_texts()[:80],
                    "inputs": page.locator("input").evaluate_all(
                        "els => els.map(x => ({id:x.id,placeholder:x.placeholder,disabled:x.disabled}))"
                    ),
                }
                save_json(form_diag / "acast-create-form-state.json", form_state)
                raise RuntimeError("Acast Create my new show control was not visible. See discovery diagnostics.")
            if not create_button.is_enabled():
                try:
                    page.screenshot(path=str(form_diag / "acast-create-form-disabled.png"), full_page=True)
                except Exception:
                    pass
                form_state = {
                    "url": page.url,
                    "title": page.title(),
                    "text": page.locator("body").inner_text()[:5000],
                    "buttons": page.locator("button").all_inner_texts()[:80],
                }
                save_json(form_diag / "acast-create-form-state.json", form_state)
                raise RuntimeError("Acast Create my new show control is disabled. See discovery diagnostics.")
            create_button.scroll_into_view_if_needed()
            create_button.click(timeout=20000)
            page.wait_for_timeout(6000)
            show_url = ""
            match = re.search(r"/networks/([^/?#]+)/shows/([^/?#]+)", page.url)
            if match and match.group(2).lower() not in {"new", "create"}:
                show_url = f"https://open.acast.com/networks/{match.group(1)}/shows/{match.group(2)}"
            if not show_url:
                show_url = find_existing_show(page, network_id, title)
            if not show_url:
                raise RuntimeError(
                    "Acast accepted the create-show request but the new show URL could not be verified. "
                    f"Current page: {page.url}; text: {page.locator('body').inner_text()[:1200]}"
                )
            context.close()
            print("Created Acast show:", title)
            print("Acast URL:", show_url)
            return show_url
    finally:
        state_path.unlink(missing_ok=True)
        if browser:
            try:
                browser.close()
            except Exception:
                pass


def discover():
    registry = load_json(REGISTRY, {"publishers": []})
    if not isinstance(registry.get("publishers"), list):
        raise RuntimeError("auto_outlet_registry.json has an invalid publishers list.")
    known = {x.get("domain") for x in registry["publishers"] if isinstance(x, dict)}
    observed, counts = collect_observations()
    print("US feed coverage:", json.dumps(counts, ensure_ascii=False))
    print("US news publishers observed:", len(observed))

    report_dir = ROOT / "output" / "auto-outlet-discovery"
    report_dir.mkdir(parents=True, exist_ok=True)
    selected = None
    checked = 0
    screening_results = []
    screening_counts = {
        "skipped_existing_or_blocked": 0,
        "insufficient_recent_coverage": 0,
        "apple_lookup_unavailable": 0,
        "homepage_unavailable": 0,
        "not_verified_us_based": 0,
        "podcast_presence_not_low": 0,
        "no_official_recurring_media_source": 0,
        "qualified": 0,
    }

    for candidate in observed[:80]:
        domain, publisher = candidate["domain"], candidate["publisher"]
        result = {"publisher": publisher, "domain": domain, "status": ""}
        if domain in SKIP_DOMAINS or domain in known or blocked(publisher, domain):
            screening_counts["skipped_existing_or_blocked"] += 1
            continue
        if len(candidate["headlines"]) < 2 and not candidate["trend_topics"]:
            screening_counts["insufficient_recent_coverage"] += 1
            result["status"] = "insufficient_recent_coverage"
            screening_results.append(result)
            continue
        try:
            apple = apple_search(publisher)
        except Exception as exc:
            screening_counts["apple_lookup_unavailable"] += 1
            result["status"] = "apple_lookup_unavailable_" + type(exc).__name__
            screening_results.append(result)
            print("Apple Podcasts lookup unavailable for", publisher, type(exc).__name__)
            continue
        checked += 1
        time.sleep(0.4)
        homepage = inspect_homepage(domain)
        if not homepage["checked"]:
            screening_counts["homepage_unavailable"] += 1
            result["status"] = "homepage_unavailable"
            screening_results.append(result)
            continue
        if not homepage.get("us_verified"):
            screening_counts["not_verified_us_based"] += 1
            result["status"] = "not_verified_us_based"
            result["us_evidence"] = homepage.get("us_evidence", "")
            screening_results.append(result)
            print("Skipping publisher without verified US location:", publisher, domain)
            continue
        active_apple, stale_apple, unknown_apple = apple_podcast_activity(apple)
        active_feed = homepage.get("active_podcast_feed", False)
        # One or two stale/rare listings can still be considered very low presence.
        # A recently updated Apple show or a publisher-linked live audio feed disqualifies.
        if len(apple) > 2 or active_apple or active_feed:
            screening_counts["podcast_presence_not_low"] += 1
            result["status"] = "podcast_presence_not_low"
            result["apple_podcast_count"] = len(apple)
            result["active_apple_podcast_count"] = len(active_apple)
            result["stale_apple_podcast_count"] = len(stale_apple)
            result["undated_apple_podcast_count"] = len(unknown_apple)
            result["active_podcast_feed"] = active_feed
            result["homepage_podcast_links"] = homepage.get("podcast_links", [])[:5]
            screening_results.append(result)
            continue
        media = detect_source(homepage, candidate)
        if not media:
            screening_counts["no_official_recurring_media_source"] += 1
            result["status"] = "no_official_recurring_media_source"
            result["homepage_video_links_found"] = len(homepage.get("videos", []))
            result["homepage_feed_links_found"] = len(homepage.get("feeds", []))
            screening_results.append(result)
            continue
        screening_counts["qualified"] += 1
        result["status"] = "qualified"
        result["media_type"] = media["type"]
        result["media_source"] = media["url"]
        screening_results.append(result)
        selected = dict(candidate)
        selected.update({
            "slug": slug(domain.replace(".", "-")),
            "niche": choose_niche(candidate),
            "apple_podcast_count": len(apple),
            "active_apple_podcast_count": len(active_apple),
            "stale_apple_podcast_count": len(stale_apple),
            "apple_matches": apple[:5],
            "source_type": media["type"],
            "source_url": media["url"],
            "us_location_evidence": homepage.get("us_evidence", ""),
        })
        break

    created = None
    create_enabled = os.getenv("AUTO_CREATE_SHOWS", "false").strip().lower() in {"1", "true", "yes"}
    if selected and create_enabled:
        show_title = f"{selected['publisher']} — {TOPICS.get(selected['niche'], 'News')} Audio"
        show_url = create_show(selected["publisher"], selected["domain"], selected["niche"], selected["slug"])
        config = {
            "slug": selected["slug"],
            "publisher": selected["publisher"],
            "domain": selected["domain"],
            "niche": selected["niche"],
            "show_title": show_title,
            "show_url": show_url,
            "source_type": selected["source_type"],
            "source_url": selected["source_url"],
            "article_urls": selected.get("article_urls", [])[:20],
            "created_at": now_iso(),
            "authorization_basis": "User states written permission is in place for US news-publication audio republishing.",
            "status": "active",
        }
        folder = OUTLETS / selected["slug"]
        save_json(folder / "config.json", config)
        if not (folder / "history.json").exists():
            save_json(folder / "history.json", {"video_ids": []})
        registry["publishers"].append({
            "slug": selected["slug"], "publisher": selected["publisher"],
            "domain": selected["domain"], "niche": selected["niche"],
            "show_url": show_url, "status": "active", "created_at": config["created_at"],
        })
        save_json(REGISTRY, registry)
        created = config
        print("Registered new publisher:", selected["publisher"], selected["domain"], selected["niche"], show_url)
    elif selected:
        print("DRY SCAN ONLY. Qualifying publisher:", selected["publisher"], selected["domain"],
              selected["niche"], selected["source_type"], selected["source_url"])

    report = {
        "generated_at": now_iso(),
        "topics_scanned": list(TOPICS.values()),
        "feed_counts": counts,
        "unique_publishers_observed": len(observed),
        "apple_podcast_checks": checked,
        "screening_counts": screening_counts,
        "screening_results": screening_results[:35],
        "selected_candidate": selected,
        "selected_and_created": created,
        "auto_create_enabled": create_enabled,
        "active_auto_shows": len(registry["publishers"]),
    }
    save_json(report_dir / "latest_report.json", report)
    lines = [
        "# Autonomous US Niche News Shows",
        "",
        "Generated: " + report["generated_at"],
        "US publishers observed: " + str(len(observed)),
        "Apple podcast checks: " + str(checked),
        "Screening outcome counts: " + json.dumps(screening_counts, ensure_ascii=False),
        "Active Acast shows: " + str(len(registry["publishers"])),
        "",
    ]
    if created:
        lines += [
            "## New show created: " + created["show_title"],
            "- Publisher: " + created["publisher"] + " (" + created["domain"] + ")",
            "- Niche: " + created["niche"],
            "- Acast: " + created["show_url"],
            "- Source feed/page: " + created["source_url"],
        ]
    else:
        lines.append("No new outlet was created in this run.")
    (report_dir / "latest_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write((report_dir / "latest_report.md").read_text(encoding="utf-8"))


def matrix():
    registry = load_json(REGISTRY, {"publishers": []})
    slugs = [
        {"slug": item["slug"]}
        for item in registry.get("publishers", [])
        if isinstance(item, dict) and item.get("status") == "active" and item.get("slug")
    ]
    if not slugs:
        slugs = [{"slug": "__none__"}]
    value = json.dumps({"include": slugs}, separators=(",", ":"))
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("matrix=" + value + "\n")
    print(value)


def rss_candidates(feed_url):
    root = get_xml(feed_url)
    results = []
    for item in descendants(root, "item")[:150]:
        title = txt(item, "title")
        stable_id = txt(item, "guid") or txt(item, "id")
        date = txt(item, "pubDate") or txt(item, "published") or txt(item, "updated")
        try:
            published = email.utils.parsedate_to_datetime(date)
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            timestamp = published.timestamp()
        except Exception:
            timestamp = 0
        for node in item.iter():
            if lname(node.tag) not in {"enclosure", "content"}:
                continue
            url = node.attrib.get("url") or node.attrib.get("href") or ""
            mime = (node.attrib.get("type") or "").lower()
            medium = (node.attrib.get("medium") or "").lower()
            path = urlparse(url).path.lower()
            if url and (
                mime.startswith(("audio/", "video/")) or medium in {"audio", "video"}
                or re.search(r"\.(mp3|m4a|aac|wav|mp4|m4v|mov|m3u8)$", path)
            ):
                results.append({
                    "id": stable_id or url,
                    "title": title or "Publisher update",
                    "url": url,
                    "published": timestamp,
                    "description": txt(item, "description"),
                })
    results.sort(key=lambda x: x.get("published", 0), reverse=True)
    return results


def article_video_candidates(feed_url, publisher_domain):
    """Resolve current Google News site-search links and extract publisher video embeds."""
    try:
        root = get_xml(feed_url)
    except Exception as exc:
        print("Could not read publisher article search feed:", type(exc).__name__, str(exc)[:160])
        return []
    results, seen = [], set()
    for item in descendants(root, "item")[:100]:
        title = txt(item, "title")
        link = txt(item, "link")
        if not link:
            continue
        try:
            raw, final_url, _ = get_bytes(link, "text/html,application/xhtml+xml", 12)
        except Exception:
            continue
        final_domain = host(final_url)
        if final_domain != publisher_domain and not final_domain.endswith("." + publisher_domain):
            continue
        if final_url in seen:
            continue
        seen.add(final_url)
        body = raw[:3_000_000].decode("utf-8", errors="replace")
        media = extract_embedded_video(final_url, body)
        if not media:
            continue
        results.append({
            "id": final_url,
            "title": media.get("title") or title or "Publisher video update",
            "url": media["media_url"],
            "source_url": final_url,
            "published": 0,
            "description": media.get("description") or "",
        })
    return results


def archive_candidates(source_url):
    opts = {"quiet": True, "no_warnings": True, "ignoreerrors": True, "skip_download": True,
            "extract_flat": False, "socket_timeout": 25, "retries": 2,
            "extractor_retries": 2, "playlistend": 150}
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(source_url, download=False)
    if not isinstance(info, dict):
        return []
    entries = info.get("entries")
    if not isinstance(entries, list):
        entries = [info]
    results = []
    for item in entries:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        url = item.get("webpage_url") or item.get("original_url") or item.get("url")
        stable_id = str(item.get("id") or url or "").strip()
        if not url or not stable_id:
            continue
        results.append({
            "id": stable_id,
            "title": clean(item.get("title")),
            "url": url,
            "published": item.get("timestamp") or 0,
            "description": clean(item.get("description") or ""),
        })
    results.sort(key=lambda x: x.get("published", 0), reverse=True)
    return results


def download_mp3(item, folder):
    folder.mkdir(parents=True, exist_ok=True)
    safe_id = slug(item["id"])
    expected = folder / f"{safe_id}.mp3"
    for old in folder.glob(safe_id + ".*"):
        if old.is_file():
            old.unlink()
    opts = {
        "format": "bestaudio/best",
        "outtmpl": str(folder / (safe_id + ".%(ext)s")),
        "noplaylist": True, "quiet": False, "no_warnings": False,
        "retries": 3, "fragment_retries": 3, "extractor_retries": 2,
        "socket_timeout": 30,
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}],
    }
    with YoutubeDL(opts) as ydl:
        ydl.download([item["url"]])
    if not expected.exists():
        files = sorted(folder.glob("*.mp3"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not files:
            raise RuntimeError("Public source media did not produce an MP3.")
        expected = files[0]
    if expected.stat().st_size < 100_000:
        raise RuntimeError("The MP3 is unexpectedly small.")
    return expected


def publish(slug_value):
    if slug_value == "__none__":
        print("No automatic outlet shows are registered yet.")
        return
    folder = OUTLETS / slug_value
    config = load_json(folder / "config.json", {})
    history_path = folder / "history.json"
    history = load_json(history_path, {"video_ids": []})
    published = {str(x) for x in history.get("video_ids", [])}
    if config["source_type"] == "rss_media":
        candidates = rss_candidates(config["source_url"])
    elif config["source_type"] == "article_video":
        candidates = article_video_candidates(config["source_url"], config["domain"])
    else:
        candidates = archive_candidates(config["source_url"])
    item = next((x for x in candidates if str(x["id"]) not in published), None)
    if not item:
        print("No new eligible source item:", config.get("publisher"))
        return

    out = ROOT / "output" / "auto-outlets" / slug_value
    audio = download_mp3(item, out)
    metadata = {
        "id": str(item["id"]), "title": item["title"],
        "url": item.get("source_url") or item["url"],
        "published": item.get("published") or "", "description": item.get("description") or "",
        "thumbnail": "", "publisher": config["publisher"], "niche": config["niche"],
    }
    acast.OUT = out
    acast.HISTORY = history_path
    os.environ["ACAST_SHOW_URL"] = config["show_url"]
    os.environ.setdefault("ACAST_AUDIO_ENCODING_TIMEOUT_SECONDS", "1800")
    print("Publishing one item for", config["publisher"], "to", config["show_url"], ":", item["title"])
    acast._run_live_publish(metadata, audio)
    final_history = {str(x) for x in load_json(history_path, {"video_ids": []}).get("video_ids", [])}
    if str(item["id"]) not in final_history:
        raise RuntimeError("Acast did not confirm Published; item was not recorded.")
    print("Acast verified Published:", item["title"])


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in {"discover", "matrix", "publish"}:
        raise SystemExit("Usage: python auto_us_news_outlet_agent.py discover|matrix|publish [slug]")
    if sys.argv[1] == "discover":
        discover()
    elif sys.argv[1] == "matrix":
        matrix()
    else:
        if len(sys.argv) != 3:
            raise SystemExit("Use publish with an outlet slug.")
        publish(sys.argv[2])


if __name__ == "__main__":
    main()
