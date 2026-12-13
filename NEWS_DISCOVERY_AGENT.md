# US Niche News Discovery and Acast Autopilot

## What the agents do

The discovery agent searches U.S. news and publisher coverage across sports, business, economy, technology, AI, cybersecurity, finance, markets, entertainment, health, science, politics, education, climate, energy, real estate, transport, food, culture, travel, and local news.

It checks Google Trends US, Google News US, Apple's public podcast catalogue, and publisher homepages. "LOW" is a discovery heuristic: no more than two likely Apple Podcasts matches and no podcast signal found on the publisher homepage. It is not proof that a publisher has no podcast anywhere else.

## Daily review flow

1. Discovery runs daily at 06:00 Africa/Nairobi.
2. The Acast agent checks every 30 minutes for newly discovered, low-podcast-presence U.S. publishers.
3. U.S. headquarters are accepted only from the reviewed domain list, a U.S.-specific suffix, or U.S. address evidence on the publisher's own official site. Google News US coverage alone does not prove that a publisher is U.S.-based.
4. For each eligible publisher, the agent creates a separate, clearly labelled **empty independent Acast show**. The title and cover identify it as independent; the publisher's logo is not used. The show description, when the form exposes it, says the show is not affiliated with or endorsed by the publisher.
5. The agent records the show URL and publisher name so the owner can review the new show in Acast each morning.

A show can be created even when no public official RSS/Atom feed has been discovered. In that case, it stays empty until a usable official feed is available. The agent never scrapes inaccessible pages or uses third-party mirrors to work around access controls.

## Upload control — no confidential permission information stored

**Creating an empty show does not upload or copy any publisher content.** All publisher upload switches default to false.

The only approval state stored in the repository is the Boolean field:

    "upload_approved_by_user": false

No permission letter, contract, confidential terms, email, reference number, or scope details are requested or saved. After the owner independently checks a publisher and tells the assistant that permission has been obtained for that named publisher, the assistant can turn that publisher's Boolean switch on. Until then, it remains false.

Content publishing also requires:
- The publisher's U.S. origin to be confirmed.
- A working official public RSS/Atom feed URL.
- A show URL recorded for that same publisher.
- The user approval switch to be true.

If any of these conditions is missing, the publishing matrix excludes that publisher. There is no automatic upload simply because the discovery agent found a publisher or created a show.

## Publishing behaviour after user approval

Once the user explicitly confirms permission for a named publisher, the agent may publish from that publisher's official public feed only. It processes at most one newest unseen item per publisher per run, avoids YouTube media, keeps an independent duplicate history for each publisher, and records history only after Acast confirms the episode is Published.

## Acast onboarding

Show creation uses the signed-in Acast dashboard because the documented Acast Publishing API supports episode operations but does not expose show creation. The workflow requires the existing `ACAST_STORAGE_STATE` GitHub secret. If the session expires or Acast presents an interactive login or verification challenge, the agent stops normally and does not bypass it.

The show setup follows Acast's New show flow. Acast may show an image-crop confirmation after the cover is uploaded; the automation confirms that dialog before submitting the show.

## Schedules and workflow

- Discovery: daily at 06:00 Africa/Nairobi.
- Acast empty-show onboarding and approved publishing: every 30 minutes.
- Acast audio encoding timeout: 30 minutes.
- Separate duplicate history: `publisher_data/<publisher-slug>/history.json`.
- Manual workflow dispatch defaults to dry-run. Scheduled and repository push runs perform live onboarding; publisher uploads still require the explicit user approval switch.
