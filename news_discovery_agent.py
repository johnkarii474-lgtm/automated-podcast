#!/usr/bin/env python3
"""Daily US news-publisher discovery and low-podcast-presence scanner.

Uses public Google Trends and Google News RSS feeds plus Apple's public
iTunes Search API. This agent only discovers and reports candidates. It never
downloads, converts, or republishes publisher material.
"""
import difflib
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "news-discovery"
PERMISSIONS = ROOT / "publisher_permissions.json"
TRENDS = "https://trends.google.com/trending/rss?geo=US"
NEWS = "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en"
ITUNES = "https://itunes.apple.com/search"
UA = "Mozilla/5.0 (compatible; USNewsDiscoveryAgent/1.0)"
EXCLUDED = {
    "news.google.com", "google.com", "youtube.com", "youtu.be",
    "facebook.com", "x.com", "twitter.com", "instagram.com",
    "tiktok.com", "reddit.com", "wikipedia.org",
}
KNOWN = {
    "abcnews.com", "cbsnews.com", "foxnews.com", "pbs.org",
    "cnn", "nbc news", "abc news", "cbs news", "fox news",
    "associated press", "ap news", "reuters", "bloomberg",
    "npr", "bbc news", "al jazeera", "newsmax", "one america news", "oann",
    "espn", "yahoo sports", "sports illustrated", "bleacher report",
    "bjpenn.com", "bloodyelbow.com", "mmamania.com", "dunkingwithwolves.com",
    "knup.com", "sportsbook.fanduel.com", "sherdog.com", "talksport.com",
    "mmafighting.com", "ufc.com",
    # Established or non-US publishers are not targets for the low-presence shortlist.
    "bbc.com", "bbc.co.uk", "reuters.com", "theguardian.com", "aljazeera.com",
    "france24.com", "dw.com", "euronews.com", "ua.news", "apnews.com",
    "nytimes.com", "washingtonpost.com", "usatoday.com", "latimes.com",
    "cnbc.com", "yahoo.com", "espn.com", "variety.com", "npr.org",
    "thehill.com", "politico.com", "axios.com", "newsweek.com", "sportsgambler.com",
}
US_MARKET_TLDS = {"com", "org", "net", "us", "gov", "edu", "news", "media", "tv"}
NICHE_SEARCHES = {
    "sports": "US sports news",
    "business": "US business economy companies news",
    "technology": "US technology AI cybersecurity startups news",
    "finance": "US finance markets banking investing news",
    "entertainment": "US entertainment film television celebrity news",
    "health": "US health medicine public health news",
    "science": "US science space research news",
    "politics": "US politics government elections policy news",
    "education": "US education schools universities news",
    "climate": "US climate energy environment news",
    "real_estate": "US real estate housing construction news",
    "transport": "US transportation automotive aviation news",
    "lifestyle": "US food culture travel lifestyle news",
}

LOCAL_NEWS_WATCHLIST = [
    ("TAPinto", "tapinto.net"),
    ("ARLnow", "arlnow.com"),
    ("Oil City News", "oilcity.news"),
    ("Lost Coast Outpost", "lostcoastoutpost.com"),
    ("BoiseDev", "boisedev.com"),
    ("FFXnow", "ffxnow.com"),
    ("The Lawrence Times", "lawrencekstimes.com"),
    ("Universal Hub", "universalhub.com"),
    ("Edhat", "edhat.com"),
    ("Muddy River News", "muddyrivernews.com"),
    ("Richland Source", "richlandsource.com"),
    ("Greater Long Island", "greaterlongisland.com"),
    ("StateCollege.com", "statecollege.com"),
    ("Columbus Underground", "columbusunderground.com"),
    ("Rough Draft Atlanta", "roughdraftatlanta.com"),
]


def lname(tag):
    return tag.rsplit("}", 1)[-1].split(":")[-1].lower()


def text_of(node):
    return re.sub(r"\s+", " ", html.unescape("".join(node.itertext()))).strip()


def children(node, wanted):
    return [x for x in node.iter() if lname(x.tag) == wanted.lower()]


def fetch(url, accept="*/*", timeout=12):
    request = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": accept, "Cache-Control": "no-cache"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def host(url):
    try:
        name = (urlparse(url if "://" in url else "https://" + url).hostname or "").lower()
        if name.startswith("www."):
            name = name[4:]
        return "" if name in EXCLUDED else name
    except Exception:
        return ""


def final_host(url):
    try:
        request = urllib.request.Request(url, headers={"User-Agent": UA}, method="HEAD")
        with urllib.request.urlopen(request, timeout=8) as response:
            return host(response.geturl()) or host(url)
    except Exception:
        return host(url)


def parse_traffic(value):
    m = re.search(r"(\d+(?:\.\d+)?)\s*([kmb])?", str(value or "").lower())
    if not m:
        return 0
    return int(float(m.group(1)) * {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(m.group(2), 1))


def load_permissions():
    if not PERMISSIONS.exists():
        return []
    data = json.loads(PERMISSIONS.read_text(encoding="utf-8"))
    entries = data.get("publishers", [])
    if not isinstance(entries, list):
        raise ValueError("publisher_permissions.json must contain a publishers array")
    return entries


def authorized_entry(name, domain, entries):
    normalized = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    for item in entries:
        if not isinstance(item, dict):
            continue
        if item.get("authorized") is not True or item.get("allow_audio_republication") is not True:
            continue
        domains = [host(v) for v in item.get("domains", []) if isinstance(v, str)]
        if domain in domains or any(domain.endswith("." + d) for d in domains if d):
            return item
        registered = re.sub(r"[^a-z0-9]+", " ", str(item.get("publisher", "")).lower()).strip()
        if registered and registered == normalized:
            return item
    return None


def observations():
    data = defaultdict(lambda: {
        "name": "", "domain": "", "topics": set(), "stories": set(), "urls": set(), "niches": set()
    })
    trends_root = ET.fromstring(fetch(TRENDS, "application/rss+xml,application/xml"))
    trends = []
    for item in children(trends_root, "item")[:10]:
        title = text_of(children(item, "title")[0]) if children(item, "title") else ""
        traffic = text_of(children(item, "approx_traffic")[0]) if children(item, "approx_traffic") else ""
        if not title:
            continue
        trend = {"title": title, "approx_traffic": traffic, "approx_searches": parse_traffic(traffic), "publishers": []}
        for ni in children(item, "news_item"):
            src = text_of(children(ni, "news_item_source")[0]) if children(ni, "news_item_source") else ""
            headline = text_of(children(ni, "news_item_title")[0]) if children(ni, "news_item_title") else ""
            link = text_of(children(ni, "news_item_url")[0]) if children(ni, "news_item_url") else ""
            domain = final_host(link) if link else ""
            if src and domain:
                row = data[domain]
                row["name"], row["domain"] = src, domain
                row["topics"].add(title)
                if headline:
                    row["stories"].add(headline)
                row["urls"].add(link)
                trend["publishers"].append({"name": src, "domain": domain, "headline": headline})
        trends.append(trend)

    news_root = ET.fromstring(fetch(NEWS, "application/rss+xml,application/xml"))
    news_checked = 0
    for item in children(news_root, "item")[:100]:
        src_nodes = children(item, "source")
        if not src_nodes:
            continue
        src = text_of(src_nodes[0])
        link = text_of(children(item, "link")[0]) if children(item, "link") else ""
        headline = text_of(children(item, "title")[0]) if children(item, "title") else ""
        domain = host(src_nodes[0].attrib.get("url", "")) or (final_host(link) if link else "")
        if src and domain:
            row = data[domain]
            row["name"], row["domain"] = src, domain
            if headline:
                row["stories"].add(headline)
            if link:
                row["urls"].add(link)
            news_checked += 1
    # Specialist vertical coverage: recent sources in each US news niche.
    niche_checked = 0
    since = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
    for niche, terms in NICHE_SEARCHES.items():
        params = urllib.parse.urlencode({
            "q": f"{terms} after:{since}",
            "hl": "en-US", "gl": "US", "ceid": "US:en"
        })
        try:
            root = ET.fromstring(fetch("https://news.google.com/rss/search?" + params, "application/rss+xml,application/xml"))
        except Exception as exc:
            print(f"Could not retrieve {niche} results: {type(exc).__name__}")
            continue
        for item in children(root, "item")[:40]:
            source_nodes = children(item, "source")
            if not source_nodes:
                continue
            source_name = text_of(source_nodes[0])
            link = text_of(children(item, "link")[0]) if children(item, "link") else ""
            headline = text_of(children(item, "title")[0]) if children(item, "title") else ""
            domain = host(source_nodes[0].attrib.get("url", "")) or (final_host(link) if link else "")
            if not source_name or not domain:
                continue
            row = data[domain]
            row["name"], row["domain"] = source_name, domain
            row["niches"].add(niche)
            if headline:
                row["stories"].add(headline)
            if link:
                row["urls"].add(link)
            niche_checked += 1
    return trends, data, news_checked + niche_checked


def name_score(brand, result):
    brand = re.sub(r"[^a-z0-9]+", " ", brand.lower()).strip()
    candidate = (str(result.get("artistName", "")) + " " + str(result.get("collectionName", ""))).lower()
    candidate = re.sub(r"[^a-z0-9]+", " ", candidate).strip()
    if brand and (brand == candidate or brand in candidate):
        return 1.0
    a, b = set(brand.split()), set(candidate.split())
    overlap = len(a & b) / max(1, len(a))
    ratio = difflib.SequenceMatcher(None, brand, candidate).ratio()
    return max(overlap * 0.85, ratio * 0.75)


def apple_podcasts(name):
    query = urllib.parse.urlencode({"term": name, "entity": "podcast", "country": "us", "limit": 50})
    data = json.loads(fetch(ITUNES + "?" + query, "application/json").decode("utf-8"))
    found, seen = [], set()
    for result in data.get("results", []):
        score = name_score(name, result)
        if score < 0.62:
            continue
        key = result.get("collectionId") or result.get("collectionName")
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "title": result.get("collectionName", ""),
            "artist": result.get("artistName", ""),
            "url": result.get("collectionViewUrl", ""),
            "feed_url": result.get("feedUrl", ""),
            "match_score": round(score, 2),
        })
    return found


def homepage_has_podcast(domain):
    url = "https://" + domain + "/"
    try:
        body = fetch(url, "text/html,application/xhtml+xml").decode("utf-8", errors="replace")[:1_500_000]
    except Exception as exc:
        return False, False, [], str(exc)[:160]
    links = []
    for tag in re.findall(r"<a\b[^>]*>", body, re.I):
        href = re.search(r'href\s*=\s*["\']([^"\']+)', tag, re.I)
        label = ""
        if href:
            pos = body.lower().find("</a>", body.lower().find(tag.lower()))
            if pos >= 0:
                label = body[body.lower().find(tag.lower()) + len(tag):pos]
        evidence = ((href.group(1) if href else "") + " " + re.sub(r"<[^>]+>", " ", label)).lower()
        if "podcast" in evidence or ("audio" in evidence and "feed" in evidence):
            if href:
                links.append(urllib.parse.urljoin(url, href.group(1)))
    for tag in re.findall(r"<link\b[^>]*>", body, re.I):
        if not re.search(r"application/rss\+xml|application/atom\+xml", tag, re.I):
            continue
        if not re.search(r"podcast|audio", tag, re.I):
            continue
        href = re.search(r'href\s*=\s*["\']([^"\']+)', tag, re.I)
        if href:
            links.append(urllib.parse.urljoin(url, href.group(1)))
    return True, bool(links), list(dict.fromkeys(links))[:10], ""


def is_us_market_domain(domain):
    return domain.rsplit(".", 1)[-1].lower() in US_MARKET_TLDS


def add_local_watchlist_observations(store):
    checked = 0
    since = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
    for publisher, domain in LOCAL_NEWS_WATCHLIST:
        query = "site:" + domain + " after:" + since
        params = urllib.parse.urlencode({
            "q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"
        })
        url = "https://news.google.com/rss/search?" + params
        try:
            root = ET.fromstring(fetch(url, "application/rss+xml,application/xml"))
        except Exception:
            continue
        for item in children(root, "item")[:8]:
            title_nodes = children(item, "title")
            link_nodes = children(item, "link")
            title = text_of(title_nodes[0]) if title_nodes else ""
            link = text_of(link_nodes[0]) if link_nodes else ""
            if not title:
                continue
            row = store[domain]
            row["name"], row["domain"] = publisher, domain
            row["stories"].add(title)
            if link:
                row["urls"].add(link)
            checked += 1
    return checked


def is_known(name, domain):
    n = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    return (
        domain in KNOWN
        or domain.startswith("sports.")
        or any(domain.endswith("." + d) for d in ("abcnews.com", "cbsnews.com", "foxnews.com", "pbs.org"))
        or any(x in n for x in KNOWN if " " in x)
    )


def run():
    permissions = load_permissions()
    trends, data, news_checked = observations()
    local_news_checked = add_local_watchlist_observations(data)
    observed = []
    for row in data.values():
        if not row["name"] or not row["domain"] or is_known(row["name"], row["domain"]):
            continue
        # The US edition can surface foreign publishers; exclude foreign ccTLDs.
        if not is_us_market_domain(row["domain"]):
            continue
        if len(row["stories"]) < 1 and len(row["topics"]) < 2:
            continue
        observed.append({
            "publisher": row["name"], "domain": row["domain"],
            "trend_topics": sorted(row["topics"]),
            "trend_topic_count": len(row["topics"]),
            "article_count": len(row["stories"]),
            "niches": sorted(row["niches"]),
            "us_origin_status": (
                "US_BASED_DOMAIN_SUFFIX_SIGNAL" if row["domain"].rsplit(".", 1)[-1].lower() in {"us", "gov", "edu"}
                else "US_MARKET_COVERAGE_ONLY_HEADQUARTERS_UNVERIFIED"
            ),
            "trend_score": len(row["topics"]) * 10 + len(row["stories"]) + len(row["niches"]) * 3,
            "article_urls": sorted(row["urls"])[:10],
        })
    observed.sort(key=lambda x: (x["trend_score"], x["article_count"]), reverse=True)

    candidates = []
    for row in observed[:30]:
        apple_status = "checked"
        try:
            matches = apple_podcasts(row["publisher"])
        except HTTPError as exc:
            if exc.code == 429:
                apple_status = "rate_limited"
            else:
                apple_status = "unavailable_http_" + str(exc.code)
            matches = []
        except Exception as exc:
            apple_status = "unavailable_" + type(exc).__name__
            matches = []
        time.sleep(1)
        checked, homepage_signal, homepage_links, homepage_error = homepage_has_podcast(row["domain"])
        if apple_status != "checked" or not checked:
            presence = "UNKNOWN"
        elif homepage_signal:
            presence = "PODCAST_SIGNAL_FOUND"
        elif len(matches) <= 2:
            presence = "LOW"
        elif len(matches) <= 5:
            presence = "MODERATE"
        else:
            presence = "ESTABLISHED"

        approval = authorized_entry(row["publisher"], row["domain"], permissions)
        if approval:
            rights = "AUTHORIZED_IN_REGISTRY"
            next_step = (
                "READY_FOR_SOURCE_WORKFLOW_CONFIGURATION"
                if approval.get("acast_show_url") and approval.get("official_feed_url")
                else "ADD_ACAST_SHOW_URL_AND_OFFICIAL_FEED_URL"
            )
        else:
            rights = "PERMISSION_REQUIRED"
            next_step = "GET_WRITTEN_REPUBLICATION_PERMISSION_BEFORE_DOWNLOADING_OR_UPLOADING"

        row.update({
            "apple_podcast_count": len(matches),
            "apple_podcast_status": apple_status,
            "apple_matches": matches[:10],
            "homepage_checked": checked,
            "homepage_podcast_signal": homepage_signal if checked else None,
            "homepage_podcast_links": homepage_links,
            "homepage_error": homepage_error,
            "podcast_presence": presence,
            "rights_status": rights,
            "next_action": next_step,
            "homepage_url": "https://" + row["domain"] + "/",
        })
        row["discovery_type"] = (
            "CURRENT_GOOGLE_TRENDS_COVERAGE" if row["trend_topic_count"] > 0
            else "RECENT_US_NICHE_NEWS_COVERAGE" if row.get("niches")
            else "RECENT_US_LOCAL_NEWS_WATCHLIST_ONLY"
        )
        candidates.append(row)

    candidates.sort(key=lambda x: (
        x["podcast_presence"] == "LOW",
        x["rights_status"] == "AUTHORIZED_IN_REGISTRY",
        x["trend_score"],
    ), reverse=True)

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "market": "US market (Google Trends geo=US and Google News US edition)",
        "trend_source": TRENDS,
        "news_source": NEWS,
        "podcast_catalogue": "Apple Podcasts/iTunes Search API plus publisher homepage",
        "trends": trends,
        "google_news_items_checked": news_checked,
        "candidate_count": len(candidates),
        "trend_linked_candidate_count": sum(1 for x in candidates if x.get("trend_topic_count", 0) > 0),
        "recent_local_watchlist_only_count": sum(1 for x in candidates if x.get("trend_topic_count", 0) == 0),
        "candidates": candidates[:20],
        "publishing_enabled": False,
        "permission_registry": PERMISSIONS.name,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    json_path = OUT / "discovery_report.json"
    md_path = OUT / "discovery_report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# US News Discovery Agent",
        "",
        "Generated: " + report["generated_at"],
        "",
        "Daily US-market trend scan and low-podcast-presence review.",
        "LOW means no more than two likely Apple Podcasts matches and no podcast signal found on the publisher homepage. This is an indicator, not proof of zero presence on Spotify or other platforms.",
        "",
        "Trends checked: " + str(len(trends)) + " | Google News top stories checked: " + str(news_checked),
        "Publishers reviewed: " + str(len(report["candidates"])),
        "Current trend-linked publishers: " + str(report["trend_linked_candidate_count"]),
        "Recent local-news watchlist only: " + str(report["recent_local_watchlist_only_count"]),
        "",
        "Candidates marked RECENT_US_LOCAL_NEWS_WATCHLIST_ONLY were active in the last seven days but were not directly linked to a Google Trends topic. They are not labelled trending.",
        "",
    ]
    for i, row in enumerate(report["candidates"], 1):
        lines += [
            "## " + str(i) + ". " + row["publisher"] + " (" + row["domain"] + ")",
            "- Trend score: " + str(row["trend_score"]) + "; trending topics: " + str(row["trend_topic_count"]) + "; stories: " + str(row["article_count"]),
            "- Topics: " + (", ".join(row["trend_topics"][:6]) or "US top stories"),
            "- Niches: " + (", ".join(row.get("niches", [])) or "general"),
            "- US origin: " + row.get("us_origin_status", "UNVERIFIED"),
            "- Discovery basis: " + row["discovery_type"],
            "- Podcast presence: " + row["podcast_presence"] + "; Apple matches: " + str(row["apple_podcast_count"]),
            "- Publisher homepage podcast signal: " + str(row["homepage_podcast_signal"]),
            "- Permission status: " + row["rights_status"],
            "- Next action: " + row["next_action"],
            "- Website: " + row["homepage_url"],
        ]
        for show in row["apple_matches"][:3]:
            if show.get("url"):
                lines.append("- Existing show: " + show.get("title", "") + " — " + show.get("url", ""))
        lines.append("")
    lines += [
        "## Publishing gate",
        "The discovery agent cannot publish. A publisher must be explicitly approved in publisher_permissions.json with authorized=true and allow_audio_republication=true. A separate source configuration with an Acast show URL and official source/feed URL is also required.",
        "",
    ]
    md_path.write_text("\n".join(lines), encoding="utf-8")
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(md_path.read_text(encoding="utf-8"))
    print("US trends checked:", len(trends))
    print("Google News stories checked:", news_checked)
    print("Recent local-news watchlist stories checked:", local_news_checked)
    print("Publisher candidates:", len(candidates))
    for row in candidates[:20]:
        print(row["publisher"], "|", row["domain"], "|", row["discovery_type"], "|", row["podcast_presence"], "|", row["rights_status"], "| score", row["trend_score"])
    print("Report:", md_path)


if __name__ == "__main__":
    run()
