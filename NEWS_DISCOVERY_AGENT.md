# US News Discovery Agent

## What it does

The scheduled GitHub Actions agent looks for US-market news publishers appearing in current trend coverage, then checks whether the outlet appears to have very little podcast distribution.

It uses public sources and requires no additional API keys:
- Google Trends US Trending Now RSS.
- Google News US edition RSS, including recent coverage checks for a watchlist of US local-news publishers.
- Apple's public iTunes Search API for likely official podcast listings.
- Publisher homepages to look for explicit podcast/RSS links.

The agent runs daily at 06:00 Africa/Nairobi and can also be started manually from GitHub Actions.

## How low podcast presence is judged

A publisher is marked LOW only when the Apple catalogue search returns no more than two likely publisher-owned podcast listings and the publisher homepage does not expose a podcast link/feed.

This is a discovery signal, not proof that the publisher has no show on Spotify, YouTube, Acast, or another platform. Check the candidate's official site and major directories before onboarding.

Google Trends and Google News US edition establish US-market relevance. The domain filter excludes obvious non-US country-code domains, but does not certify the publisher's headquarters.

## Permission gate

The agent never downloads source video/audio and never publishes anything. A source-specific publisher workflow is a separate onboarding step.

Edit publisher_permissions.json only after permission for the intended audio-republication use has been confirmed. Example record:

{"publisher":"Example News","domains":["examplenews.com"],"authorized":true,"allow_audio_republication":true,"acast_show_url":"https://open.acast.com/networks/NETWORK_ID/shows/SHOW_ID","official_feed_url":"https://examplenews.com/official-video-or-audio-feed","permission_reference":"Written permission confirmed","notes":"Scope and duration of permission"}

Do not mark a publisher authorized based only on a discovery result. Permission must cover downloading/converting the intended media and publishing the resulting audio to Acast.

## Acast onboarding

Each new publisher needs its own Acast show URL. Acast login secrets allow the existing automation to access the account, but a secret alone does not identify or create a new show.

Once a publisher is approved and its Acast show URL plus official source feed/page are recorded, configure a dedicated source workflow using the existing shared Acast publisher. It must:
- use the publisher's official public source/feed only;
- take one eligible item per run;
- keep independent duplicate history per publisher;
- use the shared 30-minute Acast audio-encoding timeout;
- verify Acast status is Published before recording the item as complete.

Unavailable media, login challenges, DRM, or access controls are not bypassed.