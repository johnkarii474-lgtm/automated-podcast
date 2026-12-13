# U.S. Publisher Discovery and Acast Show Autopilot

## Curated first wave

The user supplied 112 U.S. publications. They have been reviewed and placed into a ranked 12-publisher first wave in `publisher_roster.json`. The remaining 100 are retained under `review_later` and are **not** in the active show-creation queue.

The first wave prioritises measurable audience reach, podcast-category demand, brand recognition and category variety. It is a prioritisation estimate, not a guarantee of audience growth.

## Show creation cadence

- Maximum **one new empty Acast show per Africa/Nairobi calendar day**.
- The daily limit is stored in `publisher_permissions.json` and survives workflow runs.
- The first wave is processed in priority order; after one show is created that day, the remaining queue waits for the next Nairobi day.
- If the agent detects a show created earlier that day, it will not create another.
- Each show is titled `Independent <Publisher> Audio Briefing`, has generic independent artwork, and must not imply endorsement or affiliation.

## Content uploads

Creating an empty show does not upload or copy publisher content. Every publisher's `upload_approved_by_user` switch defaults to `false`. No permission letters, contracts, confidential references, email threads, or permission terms are stored.

Content uploads remain disabled until the user explicitly tells the assistant to enable uploads for a named publisher. The upload workflow also requires a saved Acast show URL and a public official RSS/Atom feed for that publisher. The owner can review the empty show in Acast each morning before enabling anything.

## Discovery

The daily discovery agent searches U.S. Google Trends and recent U.S. Google News coverage across sports, business, finance, technology, entertainment, health, science, politics, education, climate, real estate, transportation, food, culture, travel and local news. It checks Apple's public podcast catalogue and publisher homepages to estimate podcast presence.

The `LOW` label is a discovery heuristic, not proof that no podcast exists on Spotify, YouTube or another platform. The manually prioritised first wave takes precedence over the low-presence discovery shortlist.

## Schedule

- Discovery: daily at 06:00 Africa/Nairobi.
- Acast workflow checks every 30 minutes, but creates at most one new show per Nairobi calendar day.
- Approved publishing checks remain separate from empty-show onboarding.
- Audio encoding timeout: 30 minutes.
- Each publisher has a separate duplicate-history file under `publisher_data/<publisher-slug>/history.json`.

The signed-in Acast dashboard session is stored in the existing `ACAST_STORAGE_STATE` GitHub secret. If Acast requires an interactive login or verification challenge, the workflow stops rather than attempting to bypass it.
