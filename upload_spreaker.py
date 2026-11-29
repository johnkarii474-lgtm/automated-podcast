
import json
import os
import sys
import soundfile as sf
from pathlib import Path

import requests

from publication_policy import find_publication_mentions


ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output" / "episode"

AUDIO_FILE = OUTPUT_DIR / "podcast.wav"
METADATA_FILE = OUTPUT_DIR / "youtube_metadata.json"
RESULT_FILE = OUTPUT_DIR / "spreaker_upload.json"

API_BASE = "https://api.spreaker.com/v2"

# Automatic Spreaker advertising markers.
# Timecodes are measured in milliseconds.
# Maximum of 3 advertisements at each position.
AD_CUEPOINTS = [
    {"timecode": 240000, "ads_max_count": 3},   # 4 minutes
    {"timecode": 600000, "ads_max_count": 3},   # 10 minutes
    {"timecode": 1020000, "ads_max_count": 3},  # 17 minutes
]


def find_episode_id(data):
    """Find episode_id in Spreaker's JSON response."""
    if isinstance(data, dict):
        if data.get("episode_id") is not None:
            return data["episode_id"]

        for value in data.values():
            found = find_episode_id(value)
            if found is not None:
                return found

    elif isinstance(data, list):
        for value in data:
            found = find_episode_id(value)
            if found is not None:
                return found

    return None


def save_result(episode_id, show_id, title, status, details=None):
    """Save the upload result and cuepoint information."""
    RESULT_FILE.write_text(
        json.dumps(
            {
                "show_id": show_id,
                "episode_id": str(episode_id),
                "title": title,
                "status": status,
                "details": details or {},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def add_ad_cuepoints(episode_id, headers, duration_ms):
    """
    Add advertising markers at 4, 10 and 17 minutes.

    Each marker allows up to 3 advertisements.
    Markers beyond the actual audio duration are skipped.
    """

    valid_cuepoints = [
        cuepoint
        for cuepoint in AD_CUEPOINTS
        if cuepoint["timecode"] < duration_ms
    ]

    skipped_cuepoints = [
        cuepoint
        for cuepoint in AD_CUEPOINTS
        if cuepoint["timecode"] >= duration_ms
    ]

    print("", flush=True)
    print("=" * 55, flush=True)
    print("ADDING SPREAKER ADVERTISING MARKERS", flush=True)
    print(
        f"Episode duration: {duration_ms / 60000:.2f} minutes",
        flush=True,
    )

    for cuepoint in valid_cuepoints:
        minutes = cuepoint["timecode"] // 60000
        print(
            f"Adding marker at minute {minutes}: "
            f"maximum {cuepoint['ads_max_count']} ads",
            flush=True,
        )

    for cuepoint in skipped_cuepoints:
        minutes = cuepoint["timecode"] // 60000
        print(
            f"Skipping minute {minutes}: "
            "episode is not long enough.",
            flush=True,
        )

    if not valid_cuepoints:
        print(
            "WARNING: No advertising markers could be added "
            "because the episode is too short.",
            flush=True,
        )
        print("=" * 55, flush=True)

        return {
            "success": False,
            "cuepoints": [],
            "skipped": skipped_cuepoints,
            "reason": "Episode too short for configured markers.",
        }

    response = requests.post(
        f"{API_BASE}/episodes/{episode_id}/cuepoints",
        headers=headers,
        data={
            "cuepoints": json.dumps(valid_cuepoints)
        },
        timeout=(30, 120),
    )

    if not response.ok:
        error_details = {
            "success": False,
            "http_status": response.status_code,
            "error": response.text[:2000],
            "attempted_cuepoints": valid_cuepoints,
            "skipped_cuepoints": skipped_cuepoints,
        }

        print(
            "ERROR: Spreaker rejected the advertising markers.",
            flush=True,
        )
        print(response.text[:2000], flush=True)
        print("=" * 55, flush=True)

        return error_details

    try:
        response_data = response.json()
    except ValueError:
        response_data = {
            "raw_response": response.text[:1500]
        }

    print(
        "Advertising markers successfully submitted to Spreaker.",
        flush=True,
    )
    print("=" * 55, flush=True)

    return {
        "success": True,
        "cuepoints": valid_cuepoints,
        "skipped": skipped_cuepoints,
        "response": response_data,
    }


def main():
    token = os.getenv("SPREAKER_ACCESS_TOKEN")
    show_id = os.getenv("SPREAKER_SHOW_ID")

    if not token:
        raise RuntimeError(
            "SPREAKER_ACCESS_TOKEN is missing from GitHub Secrets."
        )

    if not show_id:
        raise RuntimeError(
            "SPREAKER_SHOW_ID is missing from GitHub Secrets."
        )

    if not AUDIO_FILE.exists():
        raise FileNotFoundError(
            f"Audio file not found: {AUDIO_FILE}"
        )

    if AUDIO_FILE.stat().st_size == 0:
        raise RuntimeError("The podcast WAV file is empty.")

    if not METADATA_FILE.exists():
        raise FileNotFoundError(
            f"Metadata file not found: {METADATA_FILE}"
        )

    with METADATA_FILE.open("r", encoding="utf-8") as file:
        metadata = json.load(file)

    title = str(metadata.get("title", "")).strip()
    description = str(metadata.get("description", "")).strip()
    tags = metadata.get("tags", [])

    # Final fail-closed check before any Spreaker request.
    publication_check_parts = [title, description]
    if isinstance(tags, list):
        publication_check_parts.extend(str(tag) for tag in tags)
    else:
        publication_check_parts.append(str(tags))

    story_path = ROOT / "output" / "selected_story.json"
    story = {}
    if story_path.exists():
        with story_path.open("r", encoding="utf-8") as story_file:
            story = json.load(story_file)

    narration_path = OUTPUT_DIR / "narration.txt"
    if narration_path.exists():
        publication_check_parts.append(
            narration_path.read_text(encoding="utf-8")
        )

    publication_issues = find_publication_mentions(
        " ".join(publication_check_parts),
        story,
    )
    if publication_issues:
        raise ValueError(
            "Spreaker upload blocked: publication/source reference found in "
            "episode content: " + ", ".join(publication_issues[:8])
        )


    if not title:
        raise ValueError("Episode title is missing.")

    if not description:
        raise ValueError("Episode description is missing.")

    if not description.startswith("contains AI\n\n") or description.startswith("contains AI\n\n\n"):
        raise ValueError(
            'The episode description must begin exactly with '
            '"contains AI", followed by one blank line.'
        )

    if isinstance(tags, list):
        tags_text = ",".join(
            str(tag).strip()
            for tag in tags
            if str(tag).strip()
        )
    else:
        tags_text = str(tags).strip()

    # Read the actual audio duration.
    audio_info = sf.info(str(AUDIO_FILE))
    duration_ms = int(round(audio_info.duration * 1000))

    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "OXNewsDaily-AutomatedPodcast/1.0",
    }

    print("=" * 55, flush=True)
    print("SPREAKER DRAFT UPLOAD", flush=True)
    print(f"Show ID: {show_id}", flush=True)
    print(f"Episode title: {title}", flush=True)
    print(
        f"Audio size: "
        f"{AUDIO_FILE.stat().st_size / (1024 * 1024):.2f} MB",
        flush=True,
    )
    print(
        f"Audio duration: {audio_info.duration / 60:.2f} minutes",
        flush=True,
    )
    print("Publishing mode: DRAFT, not public", flush=True)
    print("=" * 55, flush=True)

    # STEP 1: Create an unpublished Spreaker draft.
    draft_response = requests.post(
        f"{API_BASE}/episodes/drafts",
        headers=headers,
        data={
            "title": title,
            "show_id": show_id,
            "description": description,
            "tags": tags_text,
            "ai_generated": "1",
        },
        timeout=(30, 120),
    )

    if not draft_response.ok:
        raise RuntimeError(
            "Spreaker draft creation failed. "
            f"HTTP {draft_response.status_code}: "
            f"{draft_response.text[:2000]}"
        )

    try:
        draft_data = draft_response.json()
    except ValueError as exc:
        raise RuntimeError(
            "Spreaker returned invalid JSON when creating the draft."
        ) from exc

    episode_id = find_episode_id(draft_data)

    if episode_id is None:
        raise RuntimeError(
            "Spreaker created a response but no episode ID "
            "could be found. Response: "
            + json.dumps(draft_data)[:2000]
        )

    # Save episode ID immediately in case a later operation fails.
    save_result(
        episode_id,
        show_id,
        title,
        "draft_created",
        {"audio_uploaded": False},
    )

    print(
        f"Draft created. Episode ID: {episode_id}",
        flush=True,
    )

    # STEP 2: Upload WAV audio to the draft.
    print("Uploading podcast.wav to the draft...", flush=True)

    with AUDIO_FILE.open("rb") as audio:
        upload_response = requests.post(
            f"{API_BASE}/episodes/{episode_id}",
            headers=headers,
            files={
                "media_file": (
                    AUDIO_FILE.name,
                    audio,
                    "audio/wav",
                )
            },
            timeout=(30, 900),
        )

    if not upload_response.ok:
        save_result(
            episode_id,
            show_id,
            title,
            "draft_created_audio_upload_failed",
            {
                "audio_uploaded": False,
                "http_status": upload_response.status_code,
                "error": upload_response.text[:1500],
            },
        )

        raise RuntimeError(
            "The draft exists, but its audio upload failed. "
            f"HTTP {upload_response.status_code}: "
            f"{upload_response.text[:2000]}"
        )

    try:
        upload_data = upload_response.json()
    except ValueError:
        upload_data = {}

    print(
        "Podcast audio successfully uploaded.",
        flush=True,
    )

    # STEP 3: Automatically add the advertising cuepoints.
    cuepoint_result = add_ad_cuepoints(
        episode_id,
        headers,
        duration_ms,
    )

    if not cuepoint_result.get("success"):
        save_result(
            episode_id,
            show_id,
            title,
            "draft_audio_uploaded_cuepoints_failed",
            {
                "audio_uploaded": True,
                "upload_response": upload_data,
                "cuepoint_result": cuepoint_result,
            },
        )

        if "http_status" in cuepoint_result:
            raise RuntimeError(
                "Audio uploaded, but Spreaker rejected "
                "the advertising markers. The draft is saved. "
                "Check the API error before retrying the workflow."
            )

    # STEP 4: Save the final upload and cuepoint information.
    save_result(
        episode_id,
        show_id,
        title,
        "draft_audio_uploaded",
        {
            "audio_uploaded": True,
            "audio_duration_minutes": round(
                audio_info.duration / 60, 2
            ),
            "upload_response": upload_data,
            "advertising_markers": cuepoint_result,
        },
    )

    print("", flush=True)
    print("=" * 55, flush=True)
    print("SPREAKER DRAFT UPLOAD COMPLETE", flush=True)
    print(f"Show: {show_id}", flush=True)
    print(f"Episode ID: {episode_id}", flush=True)
    print(f"Title: {title}", flush=True)
    print("Audio uploaded; episode remains unpublished.", flush=True)

    if cuepoint_result.get("success"):
        print(
            "Advertising markers successfully added.",
            flush=True,
        )
        print("4-minute marker: maximum 3 ads", flush=True)
        print("10-minute marker: maximum 3 ads", flush=True)
        print("17-minute marker: maximum 3 ads", flush=True)
        print("Maximum possible ads across all markers: 9", flush=True)
    else:
        print(
            "WARNING: Episode uploaded, but advertising markers "
            "were not added.",
            flush=True,
        )

    print(f"Upload result: {RESULT_FILE}", flush=True)
    print("=" * 55, flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            f"ERROR: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        sys.exit(1)
