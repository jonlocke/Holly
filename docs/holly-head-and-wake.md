# Holly talking head and "Hey Holly" wake word

Built for holly-test first (14 Dec 2026). Live Holly is unchanged until Jon approves.

## Talking head

- An original photoreal floating head on black (a generated person, not a likeness of any real actor or character). It has a platinum bob with a fringe, blue eyes, red lipstick and a black turtleneck.
- Source portrait: static/holly-head/base-portrait.jpg (1024 px). Frames: static/holly-head/ (720 px base plus small mouth and eye patches, about 300 KB in total).
- Frames are built offline by tools/holly-head/build_frames.py (OpenCV mesh warps around hand-placed landmarks). Every warp falls to zero inside its patch box, so patches blend seamlessly onto the base.
  - 12 mouth shapes: rest, mbp, slight, ah, eh, ee, oh, oo, fv, ss, th, smile.
  - 4 eye states: open, half, closed (blink), wide (listening / wake).
- Runtime (templates/index.html, HollyHead): the reply audio already runs through the page's Web Audio AnalyserNode. Each frame, RMS (normalised against a decaying peak) sets how open the mouth is, and 150-900 / 900-2400 / 2400-6000 Hz band energies pick the viseme. A 70 ms hold and a 60 ms crossfade are applied. Random blinks run every 2-6 s, with gentle sway and breathing. Thinking uses a slight tilt and half-lidded eyes; listening uses wide eyes and a blue rim. The mouth closes when the audio ends.
- Cost: a handful of drawImage calls per frame, capped at 30 fps, with no ML or WebGL at runtime.
- Controls:
  - **Head** (top bar) or **Actions > Full-screen head** opens the kiosk view, where the head fills a 1280x720 screen.
  - **Actions > Face** switches between the head and the old HAL eye. The choice is remembered.
  - URL **?kiosk=1** opens the kiosk view on load; **?wake=1** turns the wake word on.

## Wake word

- Opt-in: the **Hey Holly** button in the top bar, or **Actions > Hey Holly on/off**. When the mic is on, a red pulsing dot shows; in the kiosk view the label turns red.
- The browser mic runs through a ScriptProcessor RMS VAD with an adaptive noise floor and a 350 ms pre-roll. Only voiced clips (0.35-7 s, ending after 650 ms of silence) are sent as 16 kHz WAV to Holly's existing /speech-to-text (whisper.cpp on Holly). Nothing streams while it's idle.
- Matching (same approach as AImaster's "Hey Sam"):
  - Matches "hey/hay/hi/a/ok holly" and near-misses Whisper produces (hollie, hollis, golly with a greeting).
  - A bare "Holly" only counts with a comma after it or on its own.
  - On a match it beeps and strips the wake phrase. If two or more words follow, they're sent as the prompt; otherwise the normal mic flow records the question.
- Holly can't wake herself: listening pauses while TTS plays (plus 0.9 s afterwards), while the mic is recording, and while a reply is streaming.
- The normal Mic button also strips a leading "Hey Holly".

## uConsole (CM4/CM5, 5" 1280x720, Chromium)

    chromium-browser --kiosk --autoplay-policy=no-user-gesture-required \
      "https://holly.tail967e3e.ts.net/test/?kiosk=1&wake=1"

Before this works:
- Install Holly's root certificate.
- Sign in once (the session cookie persists).
- Allow the microphone once for the site.

After that, the head fills the screen and the wake word starts automatically.

## Deploying to an overlay container

The containers mount single files, so use tools/holly-head/inline_frames.py to produce an index.html with the frames inlined, then write it over the overlay file in place (don't mv). Alternatively, recreate the container with an extra mount for static/holly-head.

## Tests

- node tools/holly-head/wake_match_test.js
- node tools/holly-head/headless_check.js https://holly.tail967e3e.ts.net/test/ [wake.wav]: headless Chrome. It plays a Piper WAV through the page's analyser, reports the visemes seen and the mouth state after the audio, measures fps in kiosk mode, and (with a WAV as a fake mic) runs the full wake path through /speech-to-text.
