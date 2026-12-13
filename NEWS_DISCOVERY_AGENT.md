# U.S. Publisher Discovery and Acast Show Autopilot

## Priority publisher roster

The owner supplied a named roster of 112 U.S. publications across newspapers, general news, politics, business, finance, technology, entertainment, lifestyle, fashion, health, food, travel, science, sports, automotive, consumer affairs, and medical/scientific journals. The roster is stored in `publisher_roster.json`.

The roster requests empty independent Acast shows. It does not store confidential permission records and does not enable uploads.

## Daily discovery

The discovery workflow searches Google Trends US and recent Google News US coverage across sports, business, economy, technology, AI, cybersecurity, finance, entertainment, health, science, politics, education, climate, energy, real estate, transportation, food, culture, travel, and local news.

It checks Apple's public podcast catalogue and publisher homepages. "LOW" is a discovery heuristic: no more than two likely Apple Podcasts matches and no podcast signal found on the publisher homepage. It is not proof that a publisher has no podcast elsewhere.

## Empty Acast show flow

1. The user-named roster is processed first, including publications that already have other podcasts.
2. A separate empty show is created for each queued publisher, using an independent title and generic cover.
3. Show URLs and status are saved in the publisher register.
4. At most three new shows are created per 30-minute run, with at most five attempts. Remaining publishers stay queued for later runs.
5. Low-presence discovery candidates outside the named roster are then eligible once their U.S. origin is confirmed.

A show can be created when no official RSS/Atom feed has yet been identified. Such a show remains empty until a public official feed is available. The agent does not scrape inaccessible pages or use third-party mirrors to bypass access controls.

## Content upload control

**Show creation never uploads publisher content.** Every publisher's `upload_approved_by_user` switch defaults to `false`. The workflow does not store permission letters, contracts, confidential references, email threads, or permission terms.

The owner reviews each show in Acast. Content uploads remain disabled until the owner explicitly asks to enable uploads for a named publisher. Being on the roster, being discovered, or having an empty Acast show does not trigger an upload.

When the owner explicitly authorizes uploads for a named publisher, only that publisher's switch can be enabled. The publisher must also have a public official feed and an Acast show URL. The workflow processes at most one newest unseen feed item per approved publisher per run, keeps separate duplicate history, and records history only after Acast reports the episode as Published.

## Schedule

- Discovery: daily at 06:00 Africa/Nairobi.
- Acast onboarding and approved publishing: every 30 minutes.
- Empty show creation: maximum 3 per run and 5 attempts.
- Audio encoding timeout: 30 minutes.
- Separate history: `publisher_data/<publisher-slug>/history.json`.
- Acast dashboard automation uses the existing `ACAST_STORAGE_STATE` secret. If an interactive login or verification challenge appears, the workflow stops rather than bypassing it.
