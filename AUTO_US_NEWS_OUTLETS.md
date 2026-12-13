# Autonomous US Niche News Shows

## What the agent does

The autonomous agent searches US-market coverage across national news, world news, business, technology, entertainment, sports, science and health. It also checks a rotating set of active regional US publishers.

It looks for publishers with very little apparent podcast presence (Apple Podcasts search plus an explicit podcast signal check on the publisher homepage). It requires an official, public media source before creating a show.

## Acast show creation

On the daily discovery run, the agent may create one new Acast show. It enters the publisher-specific title, summary, stable RSS alias, relevant Acast categories, English language and keywords. The alias is checked/reused by the agent because Acast says the RSS feed alias is the one show setting that cannot be changed after creation.

## Automatic publishing schedule

- Discovery and new-show creation: daily at 06:00 Africa/Nairobi.
- Registered show updates: every 30 minutes at :15 and :45.
- One new, unpublished media item per show per run.
- Acast audio encoding is allowed up to 30 minutes.
- Source IDs are recorded only after the Acast episode list verifies Published.

## Sources and access

Only publicly accessible publisher-owned RSS/video/archive pages or official channels linked from the publisher's own homepage are used. If no publicly accessible media archive/feed can be extracted normally, that outlet is skipped. The agent does not bypass robot checks, CAPTCHA, DRM, paywalls or access controls.

## Rights and exclusions

The agent operates on the user's stated written permission for US news-publication audio republishing; it does not pause for per-publisher manual approval. If a specific publisher is not covered, add its domain or normalized publisher name to auto_outlet_blocks.json. The agent will skip blocked publishers in future discovery runs.

## Files

- auto_outlet_registry.json: the list of automatically created Acast shows.
- auto_outlets/<slug>/config.json: each show's Acast URL and official source feed/page.
- auto_outlets/<slug>/history.json: duplicate prevention for that publisher.
- auto_outlet_blocks.json: optional publisher/domain exclusion list.
- output/auto-outlet-discovery/: daily discovery reports.

Newly created shows get their first eligible episode during the same workflow run, after the show configuration is committed.