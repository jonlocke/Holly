# Changelog

All notable changes to Holly are recorded here.

## [Unreleased]

### Fixed
- Holly pronounces "Ava" as "AY-va" (rhyming with "say") instead of "ARR-va". A small pronunciation dictionary, applied only to the text sent to speech, respells whole-word "Ava" and "Ava's" (any case) as "Aiva" / "Aiva's" before TTS, on the server (`/text-to-speech`, covering Piper, Chatterbox and streamed speech) and in the browser (covering the browser-speech fallback). The text shown on screen is unchanged. More names can be added to `_SPEECH_PRONUNCIATIONS` in `main.py` and `SPEECH_PRONUNCIATIONS` in `templates/index.html`. Requested by Jon on 14 Dec 2026. Requirement HAI-VO-14 added to `docs/human-ai-interaction-requirements.md`. On holly-test only until Jon approves going live.
