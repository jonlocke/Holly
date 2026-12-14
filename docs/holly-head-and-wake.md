# Holly talking head and "Hey Holly" wake word

Built for holly-test first (14 Dec 2026). Live Holly is unchanged until Jon approves.

## Talking head

- An original photoreal floating head on black (a generated person, not a likeness of any real actor or character). It has a platinum bob with a fringe, blue eyes, red lipstick and a black turtleneck. No reference photos of any real person are used.
- Source portrait: static/holly-head/base-portrait.jpg (1024 px). Frames: static/holly-head/ (a 720 px base plus small feathered WebP patches, about 360 KB in total).
- Frames are built offline by tools/holly-head/build_frames.py (OpenCV warps around hand-placed landmarks). Every patch is identical to the base outside its warp and has a feathered alpha edge, so it blends in without a seam. Nothing above the lip line moves, so the nose and philtrum stay steady.
  - Mouth: 12 shapes (rest, mbp, slight, ah, eh, ee, oh, oo, fv, ss, th, smile) in 3 families: neutral, smile and wry. Openings are lens-shaped and meet at the lip corners (no stray seam lines), with a small jaw and chin drop on open vowels.
  - Eyes: 6 gaze directions (centre, left, right, up, up-left, up-right) x lid states (open, low, half, wide) plus closed. The gaze frames move the iris inside the eye opening of the same face.
  - Brows: raised, frown (concentration) and wry.
- Contact sheets: static/holly-head/contact-sheet.jpg (expressions and eye states) and contact-sheet-mouths.jpg.

### Runtime (templates/index.html, HollyHead)

- Lip sync: the reply audio already runs through the page's Web Audio AnalyserNode. Each frame, RMS (normalised against a decaying peak) sets how open the mouth is, and 150-900 / 900-2400 / 2400-6000 Hz band energies pick the viseme. A 70 ms hold and a 60 ms crossfade are applied. The mouth closes when the audio ends.
- Expressions (soft resting smile by default, gentle smile, raised brows, concentration frown, wry half-smile) are weights that ease towards their targets, so they blend smoothly. Triggers:
  - Smile at a greeting (the user's or Holly's), and at the end of a reply.
  - Brows up when the user asks a question ("?"), and when Holly's reply is a question (at its start and when it ends).
  - Thinking face (frown, lowered lids, glance up and to one side, slight head tilt) while the pose is "thinking", i.e. while the reply is awaited. It settles when she starts speaking.
  - Small random micro-expressions while she speaks, and an occasional one when idle.
- Idle: slow eye saccades (camera, left, right, up, back), occasional head tilts and turns, blinks at random intervals (about 15% double blinks), breathing sway. Listening (after "Hey Holly" or while the mic records): looks at the camera, brows slightly up. prefers-reduced-motion switches off the sway and saccades.
- Framing: the head is drawn about 10% of the viewport height lower than centre, which leaves room for sway and tilts at every edge. The in-page round avatar uses a 1.12 zoom so the whole head is inside the circle.
- Cost: about a dozen drawImage calls per frame, capped at 30 fps, with no ML or WebGL at runtime.
- Controls:
  - **Head** (top bar) or **Actions > Full-screen head** opens the kiosk view, where the head fills the screen (1280x720 on the uConsole).
  - **Actions > Face** switches between the head and the old HAL eye. The choice is remembered.
  - URL **?kiosk=1** opens the kiosk view on load; **?wake=1** turns the wake word on; **?head=1** arms full screen on the first tap in the page.

## Full screen

- **Full screen** button in the top bar (also in Actions), and a **Full screen** button in the kiosk view. The F key toggles it in the kiosk view; Esc or the same button leaves it.
- Uses the Fullscreen API with the webkit- and moz-prefixed fallbacks (iPad and iOS Safari). Opening the kiosk from the Head button goes full screen straight away; when the kiosk is opened by URL (?kiosk=1) or the browser refuses, the first tap in the kiosk enters full screen.
- iPhone Safari has no element fullscreen: the kiosk already fills the page, and the page suggests Add to Home Screen.
- Add to Home Screen: Holly serves /manifest.webmanifest (display "fullscreen", black theme) and an icon at /holly-icon.png, and the page has the apple-mobile-web-app-capable, mobile-web-app-capable and black status-bar meta tags, so the installed app opens full screen on iPad and Android/Chromium.
- The head view disables text selection, the long-press callout, the context menu and tap highlights.

## v3 changes (14 Dec 2026)

- Resting expression is a soft, pleasant smile: the neutral and smile mouth families are blended (weight 0.5), with a slight warmth around the eyes (lower lids lifted a little). Lips stay closed, no teeth. The gentle smile expression goes further (about 0.85) but stays restrained.
- While speaking the mouth shifts further toward the smile family (about 0.68) so she looks friendly while talking. The thinking expression uses the plain neutral mouth plus the frown.
- The dark taper at the lip corners of open shapes is slightly shorter.
- Motion is organic: drift, sway and breathing come from layered sines at unrelated frequencies with slowly wandering amplitude; head pose moves on damped springs (slight overshoot and settle) instead of tweens; glance and tilt timing and amplitude are randomised; the eyes move first and the head follows 140-380 ms later with a smaller move; speech adds small nods and bobs on loudness onsets; about 30% of gaze shifts are followed by a blink. Draw cost stays well under 1 ms per frame.

## v3b changes (14 Dec 2026)

- **Onset smile:** at the start of each reply (or after a pause of more than 2 s) a subtle smile ramps in over about 200 ms, holds through the first word (400-700 ms, or until the first amplitude dip) and eases back over about 400 ms to the friendly speaking blend. It raises the smile-family weight from about 0.68 to about 0.83, with eye warmth, no teeth, and the lip-sync shapes ride on top of it. Coming out of the thinking expression it starts about 140 ms later so the frown releases first. Later sentence chunks of the same reply do not retrigger it.
- **Eyes on camera while speaking:** from speech onset until about 500 ms after the audio ends, the gaze stays centred on camera (a glance or thinking look-away returns to camera in 120-180 ms), with only ~1 px micro-saccades and normal blinks. The eye patches are counter-moved against head sway, nods and turns so the eyes stay locked on the viewer. Idle glancing resumes afterwards.
- **Greeting after a bare "Hey Holly":** Holly says one of 8 short greetings (no repeat of the last one) through the page's existing TTS endpoint, then the listening tone plays and she listens for the question. If the question is in the same clip, no greeting is spoken. Greeting clips are prefetched and cached once per session (on first wake, or on load with ?wake=1). The wake detector stays paused while she speaks.
- **Thinking fillers:** once a question is captured (wake flow or normal mic), if no reply audio has started within about 700 ms, Holly says one short filler from a list of 8 (no repeat of the last), cached per session. At most one per question. Reply audio that arrives while a filler plays is queued right after it. She looks at camera during the filler and goes into the thinking look afterwards. Actions > "Thinking fillers on/off" toggles it (stored in localStorage, default on).

## v3c changes (14 Dec 2026)

- **No caret/cursor on the head:** the in-page avatar sits inside the focusable `<button id="avatar-theme-toggle">`, so a click on the head focused that button (and left the chat box's caret state behind in some cases). The button now has `tabindex="-1"`, and the head button, avatar stage and kiosk get `user-select: none`, `caret-color: transparent` and `outline: none`. On pointerdown/click on the head or kiosk, focus is removed from the head and from the chat box if it was focused, and any page selection is cleared. Clicking the chat box still focuses it as before.
- **Kiosk pointer auto-hide:** in kiosk mode the mouse pointer is hidden (`cursor: none`) after about 2 s without movement and comes back as soon as the mouse moves. Check: `node tools/holly-head/cursor_check.js https://holly.tail967e3e.ts.net/test/`.

## v3d changes (14 Dec 2026)

- **Mic error "Unexpected token '<'":** nginx rejected long mic recordings on /test/ with 413 (its default 1 MB body limit; uploads of 1.5 MB and 3.3 MB at 13:40 and 13:42 GMT) and returned an HTML error page, which the mic code tried to parse as JSON. The /test/ proxy locations now allow bodies up to 25 MB (live locations unchanged). The mic code now reads the response as text and shows a friendly message ("Sorry, that recording was too long to send..." or "Sorry, I couldn't transcribe that just now...") instead of the JSON parse error.
- **Preloaded wake responses:** the 8 greetings, 5 question acknowledgements and 8 thinking fillers (21 clips) are generated one at a time through the normal TTS path (same voice) once the page is idle, on every load, not only with ?wake=1. Clips are kept in memory; a greeting, acknowledgement or filler plays straight from the cache, and falls back to live TTS if its clip is not ready (failed clips are retried on demand). Previously greetings were only preloaded with ?wake=1, and a bare "Hey Holly" otherwise fired all 8 greeting requests in parallel at detection time.
- **Question acknowledgement:** when a real question is submitted by voice (after "Hey Holly", or with the mic button), Holly says one of "Sure.", "Sure, one moment.", "Let me check.", "Processing.", "Good question." straight away (random, not the same as the last). If the reply is still not ready about 900 ms after the acknowledgement ends, one thinking filler may follow. When the reply audio is ready, a playing acknowledgement or filler is stopped cleanly and the reply plays. The Actions "Thinking fillers" toggle controls both. A bare "Hey Holly" gets the greeting only. The older "processing" cue is no longer played for these voice questions.
- **Silence wait:** the mic auto-stop after speech (mic button and the question after "Hey Holly") is now 1000 ms, down from 2000 ms.
- **Transparent head in the dashboard view:** the in-page head uses base.webp, a WebP with alpha (about 58 KB, replacing the 66 KB base.jpg in the page payload) with a matte that removes the baked-in black background and un-premultiplies the hair edges. The black circle, round clip and dark vignette are removed in the dashboard view, so Holly floats over the dashboard and its connector lines. The kiosk view keeps its black background.

## v3e changes (14 Dec 2026)

- **Lips:** Jon reported the lips looked wonky after v3d. v3d drew the alpha-matted base.webp as the face. The head now draws the original base.jpg again (as in v3c) and composites the mouth, eye and brow patches on it. For the transparent dashboard head, the matte from base.webp is applied only at the end as a `destination-in` step, so it cuts the silhouette at the hair and background edges without changing the face pixels. The kiosk view draws base.jpg on black as before. base.jpg is added to frames.json so it is inlined for overlay deployments.
- **Eye whites:** the sclera painted for sideways and upward gazes was sampled from warm, skin-toned pixels, so it looked pink/bloodshot, most of all on up-left and up-right. `build_frames.py` now has a `clean_sclera` step that turns the sclera inside the eye opening (outside the moved iris) into a clean, slightly cool off-white while keeping its luminance shading. The 25 gaze eye patches (l/r/u/ul/ur, each with open/half/low/warm/wide lids) were regenerated; skin, lids, lashes and the centre gaze (drawn from the base) are unchanged.

## v3f changes (14 Dec 2026)

- **Listening beeps:** a short rising start beep (two-note sine chirp, 784 Hz then 1175 Hz, 160 ms) plays once the microphone is open, and audio is only captured after it has finished (about 235 ms including a short tail), so the beep is never recorded and cannot trip the speech detector. When recording stops and the audio is submitted, a softer, lower falling beep plays (587 Hz down to 440 Hz, 150 ms). Both are generated with WebAudio (oscillator plus gain envelope). They play for the Mic button and for the question capture after a bare "Hey Holly"; the wake word with a question in the same utterance does not record, so it keeps its existing "heard" beep. After a bare wake word the greeting plays first, then the mic opens and the start beep plays; the old detection beep that played before the mic opened was removed so there is only one cue. The cue audio context is resumed on the first pointer, touch or key gesture, for iPad Safari and the kiosk. Actions > "Listening beeps" turns them off or on (stored in localStorage, default on).
- **Easier to get Holly to listen:**
  - The question capture had no timeout before the first word, so it waited forever if nothing was heard. It now stops after 6000 ms without speech, without submitting anything. After "Hey Holly" it plays the soft "didn't catch that" beep and listens again (up to the usual 2 retries); from the Mic button it shows "I didn't hear anything". The end-of-speech silence stays 1000 ms, so the initial window is six times longer.
  - A safety cap stops any capture after 60000 ms.
  - The speech threshold for the question capture was a fixed 0.015 RMS. It now adapts to the room noise measured before the first word: 3x the noise floor, clamped between 0.008 and 0.02, so soft speech in a quiet room is detected.
  - The wake-word gate dropped clips with under 420 ms voiced or voiced RMS under 0.009. It now needs 300 ms voiced and voiced RMS 0.006, so short or softly spoken "Hey Holly" is sent to Whisper.

## v3g changes (14 Dec 2026)

- **Posture by state:** while thinking the head leans in toward the viewer: scale +3%, moved down 5 px (720-space), with a 1.2% vertical squash so the chin sits slightly lower. While idle it drifts into a smaller lean now and then (up to 40% of the thinking lean, about +1.2% scale, 2 px down), on a slow cycle of about 22 s that rests at zero for part of each cycle. While speaking, and until 500 ms after speech ends, the head lifts: moved up 6 px, scale -0.6%, with a 0.8% vertical stretch, and the eyes stay locked on the camera as before. The lean eases on a spring (w 2.6, damping 0.9) and the lift on a spring (w 3.4, damping 0.85). The lift starts at speech onset alongside the onset smile. The lean is suppressed while lifted. With prefers-reduced-motion the amplitudes are 40%. The transform applies to the whole head composite, so patches stay aligned and the mask is applied in the same transform. Checked: dashboard top of head stays at y 12 px or lower of 220, chin within the canvas; kiosk background stays black and dashboard stays transparent.

## v3h changes (14 Dec 2026)

- **Stronger posture:** v3g amplitudes increased about 1.6–1.8x. Thinking lean-in: scale +5% (was 3%), 8.5 px down (was 5), 2% vertical squash (was 1.2%). Idle lean: up to 50% of the thinking lean (was 40%). Speaking lift: 10 px up (was 6), 1.3% vertical stretch (was 0.8%), scale -0.8%. Springs unchanged. Checked that the top of the head and chin stay inside the dashboard (220 px) and kiosk canvases.
- **Head turns (yaw):** idle, thinking and listening get occasional slow turns of 3–5°, varied amplitude and direction, held 1.8–4.2 s, then back to centre, with 2.5–7 s before the next spontaneous turn. When the gaze moves left or right, the head often follows to that side after the existing 140–380 ms follow delay, so the gaze leads. While speaking, stressed syllables can start a 1.5–3° emphasis turn, alternating sides, and the head returns to centre after about 280 ms of quiet (phrase ends). Yaw is faked in 2D on the whole composite: a horizontal shift of up to about 9.6 px (720-space) at 5°, horizontal narrowing up to about 0.7%, and a vertical skew of up to about 2.1°. Turn spring: w 2.4 idle, 4.2 speaking, damping 0.95.
- **Speaking motion:** the v3 nods were connected to the audio analyser and did fire during playback, but were tiny: over a 9 s clip of the lip-test audio the nod range was 0.28° and the bob range 0.4 px. v3h raises the nod impulse from 0.05–0.11 to 0.55–0.90 and the bob impulse from 4–9 to 45–75, adds a speech tilt of 1–2.6° that changes on stressed syllables, and adds a slight continuous sway while speaking (about ±3 px sideways and ±1° roll). Measured after: nod range 2.75°, bob range 3.6 px, tilt range 2.7°, turn range 5.7° including returns to centre.
- Eyes stay locked on the camera: the speaking eye counter-move also compensates for the yaw shift, and its limit went from 7 to 12 px. Reduced motion uses 40% of the posture, turn and sway amplitudes.

## Wake word

- Opt-in: the **Hey Holly** button in the top bar, or **Actions > Hey Holly on/off**. When the mic is on, a red pulsing dot shows; in the kiosk view the label turns red.
- The browser mic runs through a ScriptProcessor RMS VAD with an adaptive noise floor and a 350 ms pre-roll. Only voiced clips (0.35-7 s, ending after 650 ms of silence) are sent as 16 kHz WAV to Holly's existing /speech-to-text (whisper.cpp on Holly). Nothing streams while it's idle.
- Matching (same approach as AImaster's "Hey Sam"):
  - Matches "hey/hay/hi/a/ok holly" and near-misses Whisper produces (hollie, hollis, golly with a greeting).
  - A bare "Holly" only counts with a comma after it or on its own.
  - On a match it beeps and strips the wake phrase. If two or more words follow, they're sent as the prompt; otherwise the normal mic flow records the question.
- Holly can't wake herself: listening pauses while TTS plays (plus 0.9 s afterwards), while the mic is recording, and while a reply is streaming.
- The normal Mic button also strips a leading "Hey Holly".
- Non-speech transcripts: Whisper's non-speech tokens ([BLANK_AUDIO], [ Silence ], (silence), [MUSIC], [NOISE], (inaudible), *...*, and any bracketed, parenthesised or starred span) are stripped before matching or submitting. The wake path never acts unless the wake phrase matched in the cleaned transcript. VAD clips are only sent to STT if at least 420 ms were voiced and the voiced RMS is at least 0.009 (gentle, quiet speech still passes). After the wake phrase, if the follow-up question comes back blank or has fewer than 2 real words, a soft "didn't catch that" tone plays and Holly listens again (up to 3 tries) instead of submitting. A blank transcript from the normal mic is not submitted either.

## uConsole (CM4/CM5, 5" 1280x720, Chromium)

    chromium-browser --kiosk --autoplay-policy=no-user-gesture-required \
      "https://holly.tail967e3e.ts.net/test/?kiosk=1&wake=1"

Before this works:
- Install Holly's root certificate.
- Sign in once (the session cookie persists).
- Allow the microphone once for the site.

After that, the head fills the screen and the wake word starts automatically.

## Deploying to an overlay container

The containers mount single files, so use tools/holly-head/inline_frames.py to produce an index.html with the frames inlined (as data: URIs), then write it over the overlay file in place (don't mv). main.py also needs the /manifest.webmanifest and /holly-icon.png routes. Alternatively, recreate the container with an extra mount for static/holly-head.

## Tests

- node tools/holly-head/wake_match_test.js
- node tools/holly-head/headless_check.js https://holly.tail967e3e.ts.net/test/ [wake.wav]: headless Chrome. It plays a Piper WAV through the page's analyser, reports the visemes seen and the mouth state after the audio, measures fps in kiosk mode, and (with a WAV as a fake mic) runs the full wake path through /speech-to-text.
- node tools/holly-head/headless_behaviour.js https://holly.tail967e3e.ts.net/test/ OUTDIR: checks the frames load, the manifest and meta tags, idle gaze and blink variety, thinking and speaking expressions, fullscreen (tap, toggle, Esc), head margins at several viewport sizes, and writes kiosk screenshots.
- python3 tools/holly-head/contact_sheet.py static/holly-head OUTDIR: regenerates the expression and mouth contact sheets from the shipped patches.
