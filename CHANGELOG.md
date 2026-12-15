# Changelog

All notable changes to Holly are recorded here.

## [Unreleased]

### Changed
- Repo sync (14 Dec 2026): `main.py`, `static/style.css`, `static/trade-chart.js` and `static/vendor/lightweight-charts/` now match the code deployed on holly-test and holly5005, which had drifted well ahead of the repo (weather alerts, Chatterbox routing, speech normalisation, trade chart and more). `templates/index.html` already matched (the head frames are inlined at deploy by `tools/holly-head/inline_frames.py`). Jon approved putting the latest test code live on 14 Dec 2026. Test-only changes that went live with it: spoken temperature units (`°C`/`°F` said as "degrees Celsius/Fahrenheit"), a `weather_alerts.enabled` flag file in the data folder as a fallback for `HOLLY_WEATHER_ALERTS_ENABLED`, and the Ava pronunciation fix below. The live-only `/weather-alerts/dry-run` endpoint is kept in this code.

### Fixed
- Holly pronounces "Ava" as "AY-va" (rhyming with "say") instead of "ARR-va". A small pronunciation dictionary, applied only to the text sent to speech, respells whole-word "Ava" and "Ava's" (any case) as "Aiva" / "Aiva's" before TTS, on the server (`/text-to-speech`, covering Piper, Chatterbox and streamed speech) and in the browser (covering the browser-speech fallback). The text shown on screen is unchanged. More names can be added to `_SPEECH_PRONUNCIATIONS` in `main.py` and `SPEECH_PRONUNCIATIONS` in `templates/index.html`. Requested by Jon on 14 Dec 2026. Requirement HAI-VO-14 added to `docs/human-ai-interaction-requirements.md`. Live on holly5005 since 14 Dec 2026 with Jon's OK.
