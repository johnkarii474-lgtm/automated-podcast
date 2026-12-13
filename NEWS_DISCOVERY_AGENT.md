# U.S. Publisher Discovery and Acast Show Autopilot

## Supplied publisher roster and permission

The user supplied 112 U.S. publishers and explicitly confirmed that permission is available for all publishers in that list. This confirmation is recorded as a per-publisher boolean only. No permission letters, contracts, confidential references, email threads, or permission terms are stored in GitHub.

The roster has 12 ranked publishers in the active show-creation queue and 100 in `review_later`. The 100 review-later publishers are not yet scheduled for show creation. Their permission confirmation is retained, so if they are later moved into the active queue they do not need a second approval step.

## Show creation cadence

- Maximum **one new Acast show per Africa/Nairobi calendar day**.
- The daily limit is stored in `publisher_permissions.json` and survives workflow runs.
- The active priority roster is processed in rank order.
- Each show is titled `Independent <Publisher> Audio Briefing`, uses generic independent artwork, and must not imply affiliation or endorsement.
- A show is considered created only after Acast returns a verified show URL.

## Publishing schedule

- The Acast workflow checks **every 30 minutes**.
- A publisher from the supplied roster is authorized for posting once its show has been created.
- Its posting job becomes eligible when both the verified Acast show URL and a readable official public RSS/Atom feed are saved.
- The first eligible episode can publish in the same scheduled workflow run that creates and records the show; subsequent checks occur every 30 minutes.
- Each run publishes at most one newest eligible, previously unposted feed item per publisher.
- Duplicate history is stored separately under `publisher_data/<publisher-slug>/history.json`.
- If an official feed cannot be found or read, that show waits; the automation does not scrape inaccessible pages or substitute third-party mirrors.

## Discovery

The daily discovery agent searches U.S. Google Trends and recent U.S. Google News coverage across sports, business, finance, technology, entertainment, health, science, politics, education, climate, real estate, transportation, food, culture, travel and local news. It checks Apple's public podcast catalogue and publisher homepages to estimate podcast presence.

The `LOW` label is a discovery heuristic, not proof that no podcast exists on Spotify, YouTube or another platform. The manually prioritised user-supplied roster takes precedence over the discovery shortlist.

## Safety and access

The workflow uses public publisher feeds and the user's existing Acast session secret. It does not bypass paywalls, DRM, logins, CAPTCHAs or other access controls. If Acast requires an interactive login or verification challenge, the workflow stops rather than attempting to bypass it.

## Schedule reference

- Discovery: daily at 06:00 Africa/Nairobi.
- Acast onboarding and eligible publishing: every 30 minutes.
- Maximum empty-show creation: one per Nairobi calendar day.
- Audio encoding timeout: 30 minutes.
