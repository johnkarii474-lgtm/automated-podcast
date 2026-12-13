# US Niche News Discovery and Acast Autopilot

## Discovery coverage

The daily discovery workflow searches the US Google Trends feed and recent Google News US coverage across:
- Sports
- Business and economy
- Technology, AI and cybersecurity
- Finance and markets
- Entertainment
- Health and medicine
- Science and space
- Politics and government
- Education
- Climate and energy
- Real estate and housing
- Transportation and automotive
- Food, culture and travel
- US local and regional publishers

The report checks Apple's public podcast catalogue and the publisher homepage for a podcast/feed signal. A publisher is labelled LOW when the Apple search finds no more than two likely publisher-owned shows and no podcast link/feed is found on its homepage. This is a discovery heuristic, not proof that the publisher has no podcast on Spotify, YouTube, Acast, or another platform.

Google News US edition establishes US-market coverage, not publisher headquarters. The report flags that distinction. A publisher record must include us_based_confirmed: true after its US base has been checked. A .com or .org domain alone is not evidence that it is US-based.

## Schedule

- Discovery: daily at 06:00 Africa/Nairobi.
- Publisher Acast autopilot: every 30 minutes.
- Each active publisher gets at most one newest unseen feed item per run.
- Acast audio encoding timeout: 30 minutes.
- Each publisher has its own duplicate history in publisher_data/<publisher-slug>/history.json.

## Acast show creation

For an eligible publisher, the agent:
1. Checks the permission registry.
2. Confirms the publisher appears as a LOW-podcast-presence candidate in the current discovery report.
3. Uses the publisher's official public RSS/Atom feed, either supplied in the registry or discovered from the publisher homepage.
4. Creates a separate Acast show through the signed-in Acast dashboard if no show URL is already recorded.
5. Saves the new show URL and official feed URL in publisher_permissions.json.
6. Publishes one new eligible item at a time to that publisher's show.

Acast's dashboard supports creating a new show from the New show flow with title, summary, categories and copyright information. The Acast Publishing API documented by Acast covers reading shows and creating/updating/deleting episodes, but not creating shows; dashboard automation is therefore used for show creation. A valid ACAST_STORAGE_STATE secret is required. If the session expires or Acast requires an interactive login, the agent stops rather than attempting to bypass a verification or robot challenge.

## Permission gate — required

The agent does not infer permission from discovery, a publisher appearing in Google News, or an Acast account secret. The agent can create a clearly labelled, empty independent Acast show for a low-podcast-presence outlet after its US base is confirmed. Creating an empty show does not authorize copying its work. The show's name and description state that it is independent and not affiliated with the publisher; it does not use the publisher's logo.

The publishing gate remains separate and strict. An outlet can receive episodes only after the user updates its registry record with all of:
- authorized: true
- allow_audio_republication: true
- permission_reference: a non-empty reference to the written permission on file
- permission_scope: explicitly covers downloading, audio conversion, and republication on Acast
- domains: the official publisher domain(s)
- us_based_confirmed: true

Until those fields are set, the newly created Acast show stays empty and the multi-publisher publisher matrix excludes it. If permission is unavailable, request it first; do not publish first and seek permission afterwards.

Example registry entry (replace the example values; do not copy it as an actual approval without written permission):

    {
      "publisher": "Example US Publisher",
      "domains": ["example.com"],
      "us_based_confirmed": true,
      "category": "Technology",
      "authorized": true,
      "allow_audio_republication": true,
      "permission_reference": "Written permission on file, dated YYYY-MM-DD",
      "permission_scope": "Download publisher media, convert to MP3, and republish as podcast episodes on our Acast account",
      "enabled": true,
      "official_feed_url": "",
      "acast_show_url": "",
      "acast_title": "Example US Publisher Audio Briefing",
      "acast_summary": "Audio updates from Example US Publisher, republished with permission."
    }

The official_feed_url can be left blank if the publisher homepage clearly exposes a public RSS/Atom feed. If the site has no accessible official feed, add its official feed URL manually or leave the publisher disabled. The agent does not use YouTube media, paywalled pages, DRM-protected media, login-only sources, or third-party mirrors to work around access restrictions.

## Required GitHub secrets

The existing Acast browser session secret must be present:
- ACAST_STORAGE_STATE

The existing ACAST_EMAIL and ACAST_PASSWORD may remain for the other workflows. New-show onboarding specifically uses the saved browser session, and stops if the session is no longer valid.

## Useful workflows

- US Niche News Discovery Agent — daily discovery report.
- Multi-publisher Acast Autopilot — every 30 minutes, creates empty independent shows for confirmed-US low-presence candidates, and publishes episodes only for outlets whose written permission has been recorded.

Manual dispatch of the autopilot defaults to dry-run. Scheduled runs perform live show onboarding and publishing for registry-approved publishers.
