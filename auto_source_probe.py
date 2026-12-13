import json
from yt_dlp import YoutubeDL

URLS = [
    "https://www.youtube.com/@TAPintoTV/videos",
]
opts = {
    "quiet": True,
    "no_warnings": True,
    "ignoreerrors": True,
    "skip_download": True,
    "extract_flat": False,
    "playlistend": 8,
    "socket_timeout": 20,
    "retries": 1,
    "extractor_retries": 1,
}
for url in URLS:
    print("PROBING:", url)
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not isinstance(info, dict):
            print("NO_METADATA")
            continue
        entries = info.get("entries") or []
        out = {
            "title": info.get("title"),
            "channel": info.get("channel"),
            "channel_url": info.get("channel_url"),
            "extractor": info.get("extractor_key"),
            "entries": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "url": item.get("url") or item.get("webpage_url"),
                    "duration": item.get("duration"),
                    "timestamp": item.get("timestamp"),
                    "upload_date": item.get("upload_date"),
                    "channel": item.get("channel"),
                    "channel_url": item.get("channel_url"),
                }
                for item in entries if isinstance(item, dict)
            ],
        }
        print("RESULT:", json.dumps(out, ensure_ascii=False))
    except Exception as exc:
        print("STANDARD_EXTRACTION_FAILED:", type(exc).__name__, str(exc)[:1500])
