# automated-podcast

ABC News video-to-Acast draft automation.

- Checks the ABC News video catalogue.
- Extracts audio and prepares an MP3.
- Uses the Acast authenticated browser session from the GitHub Actions secret `ACAST_STORAGE_STATE`.
- Creates Acast drafts only; it does not publish episodes live.
- Scheduled execution remains gated until the draft flow is verified.

The local Acast session helper is in `save_acast_session.py`. Never commit session JSON or credentials.
