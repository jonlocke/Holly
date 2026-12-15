# Human–AI Interaction Requirements

Reusable requirements for how people interact with an embodied AI assistant: its avatar (talking head or face), its voice and conversation timing, and its persona. They are written generically so they can be lifted into future projects. Each section ends with a **Reference implementation (Holly)** note showing where the requirement is met in Holly, the talking-head voice assistant these requirements came from.

- **Source:** refinements requested by Jon Locke on 13–14 Dec 2026 while building Holly's talking head and "Hey Holly" wake word.
- **Keywords:** MUST / MUST NOT and SHOULD / SHOULD NOT are used as in RFC 2119.
- **IDs:** `HAI-<AREA>-<nn>`. AV = avatar and face, VO = voice and conversation timing, PE = persona, PR = process. IDs are stable: never renumber or reuse one. A retired requirement is marked *Retired* and kept in place.
- **Status:** *Implemented* means the reference implementation meets it. *Requested* means the owner asked for it but it is not yet in the reference implementation.

## Maintenance

This is a living document. Keep it up to date as the work progresses.

1. Every new refinement the owner asks for on the avatar, voice timing or persona MUST be added here as a requirement, in the same PR as the change wherever possible.
2. Every requirement MUST carry an **Added** date (the date the owner asked for it).
3. Every change to this document MUST add a row to the [Revision history](#revision-history) at the bottom.
4. When a requirement's implementation or status changes, update its Status and the reference note, and record it in the revision history.

## Contents

| Area | IDs | Requirements |
|---|---|---|
| 1. Avatar and face | HAI-AV-01 … HAI-AV-17 | 17 |
| 2. Voice and conversation timing | HAI-VO-01 … HAI-VO-14 | 14 |
| 3. Persona | HAI-PE-01 … HAI-PE-04 | 4 |
| 4. Process | HAI-PR-01 … HAI-PR-02 | 2 |
| **Total** | | **37** |

---

## 1. Avatar and face

**HAI-AV-01: Original face only.** The avatar's face MUST be an original design. It MUST NOT be the likeness of a real person. Reference photos of real people MUST NOT be used to make it and MUST NOT be committed to the repository.
- *Rationale:* avoids using a real person's likeness without consent, and keeps the asset set safe to share and reuse.
- *Acceptance:* the source portrait and every frame are generated originals; no photos of real people exist in the repository or its git history on the feature branch.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-02: Lip sync driven by the playing audio.** Mouth movement MUST be driven by the audio that is actually playing (for example, a Web Audio analyser on the playback path), not by a timer or a text estimate, so the lips stay in step with the voice.
- *Rationale:* lips that drift out of sync with the voice look unnatural and break the illusion of a speaking person.
- *Acceptance:* mouth opening follows the audio level; the mouth returns to rest when the audio ends; a test clip played through the playback path produces the expected mouth shapes.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-03: Clean, natural lips, checked after every asset change.** Lip shapes MUST be clean and natural, with no compositing artefacts, seams, smearing, ghosting or misalignment with the face. After ANY change to the avatar's image assets (base image, frames, background or matting), the lips MUST be re-checked visually, at rest and on open mouth shapes.
- *Rationale:* the lips went "wonky" (smeared and out of line with the face) after the transparent base image was swapped in, because the mouth frames no longer lined up with the new base.
- *Acceptance:* close-up screenshots of rest and open-mouth shapes, in every view that uses the avatar, show lips aligned with the face and free of artefacts; the check is repeated after each asset change.
- *Fix (reference implementation):* the regression was addressed in v3e, PR #31 (cfcf9bc). The original base image is composited again, and the alpha cut-out is applied only as a final mask, so it cuts the silhouette without changing the face pixels.
- *Added:* 14 Dec 2026. *Status:* Fixed on test, pending owner check.

**HAI-AV-04: Facial expressions.** The avatar SHOULD show facial expressions that fit the conversation, for example a smile at a greeting, raised brows for a question, and a thinking face while a reply is being prepared. Expressions SHOULD blend smoothly rather than snap.
- *Rationale:* Jon asked for "some facial expression" so the face feels alive.
- *Acceptance:* expressions change with conversation state and ease between states.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-05: Subtle resting smile.** At rest the avatar SHOULD wear a subtle, pleasant smile: a little more smiling than neutral, but not too much.
- *Rationale:* Jon: "She should be a little more smiling, but not too much."
- *Acceptance:* the resting face reads as friendly, with closed lips and no grin or visible teeth; the owner approves the look.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-06: Smile on the first spoken word.** When the avatar starts speaking, the first spoken word SHOULD begin with a subtle smile, which then eases back to the normal speaking expression.
- *Rationale:* Jon: "The first spoken word should begin with a subtle smile."
- *Acceptance:* the smile ramps in at speech onset, holds through the first word, and eases back; later chunks of the same reply do not retrigger it.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-07: Natural idle and thinking behaviour.** When idle, and while thinking, the avatar SHOULD behave naturally, for example glancing around, blinking at varied intervals and making small head movements. While thinking it SHOULD look as if it is considering the question.
- *Rationale:* Jon: "also when idle maybe thinking, looking around?"
- *Acceptance:* idle gaze and blinks vary over time; a thinking look appears while a reply is awaited and settles when speech starts. Users who prefer reduced motion get less movement.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-08: Eye contact while speaking.** While speaking, the avatar's eyes MUST focus on the user (the camera), returning to idle glancing after it finishes.
- *Rationale:* Jon: "When she is speaking her eyes should focus on you." Eye contact makes the reply feel addressed to the listener.
- *Acceptance:* from speech onset until shortly after the audio ends, gaze stays on the camera, including compensating for head movement.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-09: Organic head motion.** Head movements MUST look organic, not mechanical. Use spring-style easing and small random variation in timing and amplitude rather than linear or uniform tweens.
- *Rationale:* Jon: "the head movements are a little mechanical."
- *Acceptance:* motion shows natural acceleration, slight overshoot and settle; repeated movements are not identical; the owner judges it natural.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-10: Natural eye whites in every gaze direction.** The whites of the eyes MUST look natural in all gaze directions. They MUST NOT look reddish or bloodshot, especially on up-left and up-right glances, and MUST NOT look flat or painted on.
- *Rationale:* Jon: "the eye whites need adjusting so when she looks up right/left they're not bloodshot looking."
- *Acceptance:* close-ups of every gaze direction, in every view, show clean, naturally shaded sclera; checked after any eye-asset change. The sclera stays neutral off-white in all gaze directions.
- *Cause and fix (reference implementation):* the sclera painted for sideways and upward gazes was sampled from warm, skin-toned pixels. Fixed in v3e, PR #31 (cfcf9bc), by the `clean_sclera` step in `tools/holly-head/build_frames.py`, which turns the sclera into a clean, slightly cool off-white while keeping its shading.
- *Added:* 14 Dec 2026. *Status:* Fixed on test.

**HAI-AV-11: Face fully in frame.** The whole face and head MUST stay in frame at every supported viewport size and throughout its movement (sway, tilts, turns).
- *Rationale:* Jon: "it will need to move down 10% or so to stay in frame."
- *Acceptance:* head margins are checked at several viewport sizes, including the kiosk resolution; no part of the head is clipped during motion.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-12: Transparent background option.** The avatar SHOULD be available with a transparent background so it floats over the surrounding UI, with no black circle or disc behind it. The cut-out MUST have clean hair edges and no dark halo.
- *Rationale:* Jon removed the black circle around the head so the background is transparent.
- *Acceptance:* screenshots over light and coloured backgrounds show no circle, fringe or halo around the hair.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-13: Full screen and kiosk mode.** The avatar MUST support a full-screen or kiosk mode (for example a `?kiosk=1` URL) and SHOULD ship a web app manifest so it can be installed and opened full screen, including on tablets.
- *Rationale:* Jon: "holly will need the full screen capability too."
- *Acceptance:* full screen can be entered and left from the UI; the kiosk URL opens the avatar filling the screen; the manifest declares full-screen display.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-14: No caret, focus ring or lingering pointer.** Clicking the avatar MUST NOT show a text caret or focus ring, and the avatar MUST NOT be focusable or take focus from, or give focus to, the chat input. In kiosk mode the mouse pointer SHOULD hide automatically after about 2 seconds without movement and reappear as soon as the mouse moves.
- *Rationale:* Jon: "Holly also has the cursor appear when clicking on the head." A cursor over the face breaks the illusion.
- *Acceptance:* clicking the head leaves neither the head nor the chat box focused, with no caret or outline; in kiosk mode the pointer disappears after about 2 s idle and returns on movement.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-AV-15: Posture by state (lean in while thinking or idle, lift and address the viewer while speaking).** While thinking (waiting for a reply, or during a filler) the head SHOULD subtly lean forward toward the viewer, and a touch while idle: a slight scale-up (about 2–4% thinking, about 1–1.5% idle), a small downward move, and the chin slightly lowered, as if leaning in to listen or consider. The idle lean SHOULD be a gentle, slow drift that comes and goes, not constant. While speaking, the head SHOULD lift and settle slightly up, with the eyes staying locked on the camera, so the assistant addresses the viewer directly; the lift SHOULD start at speech onset alongside the onset smile and return to rest after speech ends plus the existing 500 ms. Transitions MUST ease with the existing spring motion, not snap. On a 2D composite the pitch MUST be faked without distorting the face patches or revealing edges of the cut-out mask; the kiosk keeps its black background and the dashboard its transparency, and neither the top of the head nor the chin may be clipped in either layout. With prefers-reduced-motion the amplitudes MUST be reduced.
- *Rationale:* Jon: "Maybe her head should move forward as she's thinking and idle a touch, and look up as she's talking to you directly."
- *Acceptance:* thinking shows a clear lean-in (about 5% larger, about 8–9 px lower in 720-space, about 2% vertical squash); idle occasionally drifts into a smaller lean (up to about 50% of thinking); speaking shows the head lifted about 10 px with about 1.3% vertical stretch; no clipping or mask edges visible; reduced motion uses 40% of the amplitudes. (v3g values were about 3%, 5 px, 1.2%, 6 px and 0.8%; Jon asked for "a little more" at 16:44 GMT, done in v3h.)
- *Added:* 14 Dec 2026. *Status:* Implemented on holly-test (v3g, PR #31).

**HAI-AV-16: Slow head turns, and lively head motion while speaking.** In idle and thinking the head SHOULD occasionally turn slowly left or right by about 3–5°, with varied amplitude and direction, holding each turn for a while. The gaze leads and the head follows about 140–380 ms later. While speaking, smaller turns of about 1.5–3° MAY be used as emphasis, but the assistant MUST still face and address the viewer, keep the eyes locked on the camera, and return to centre often (at phrase ends). While speaking the head MUST NOT look frozen: it SHOULD nod with the audio energy and phrase onsets (about 1.5–3° of pitch, or 3–6 px of vertical bob on stressed syllables), tilt slightly (roll about 1–3°), and sway slightly and continuously. On a 2D composite the yaw MUST be faked without distorting the face patches or revealing edges; patches and the cut-out mask move with the head; the kiosk stays black and the dashboard transparent. Reduced motion MUST use reduced amplitudes (40%).
- *Rationale:* Jon, 16:44 GMT: "A little more, also turn to the left and right 3-5 degrees." Jon, 16:45 GMT: "Her head stays very still when she's talking." The earlier speech nods were hooked to the audio analyser but very small (measured nod range about 0.3°, bob range about 0.4 px over a 9 s speech clip).
- *Acceptance:* idle/thinking show occasional held turns of 3–5°; during speech the nod range is about 2–3°, bob range about 3–6 px, tilt range about 2–3°, and emphasis turns stay within about 3° and return to centre in pauses; eyes stay on camera.
- *Added:* 14 Dec 2026. *Status:* Implemented on holly-test (v3h, PR #31).

**HAI-AV-17: Lifelike realism (photoreal portrait and natural micro-motion).** The avatar MUST look lifelike, not like a stylised CG or doll face. The portrait SHOULD read as a real photograph of an original (non-existent) person: natural facial proportions with normal-sized eyes, real skin texture (pores, faint freckles, subtle colour variation, no airbrushing), slight natural asymmetry, individual hair strands and flyaways (natural-looking dye with darker roots), a realistic catchlight in the eyes, soft cinematic key light and a natural depth of field. The face MUST still be an original (HAI-AV-01). Overlays for the mouth, eyes and brows MUST blend into the realistic skin with no visible patch edges or colour mismatch; the practical way is to keep the photographed pixels exactly wherever an overlay does not move them (overlay = original + (warped − identity)). Motion MUST feel natural, not mechanical:
- blinks at random intervals of 2–6 s, with an occasional double blink and slightly varied blink speed;
- eye saccades as quick jumps with small fixation microsaccades and a faint tremor, not smooth glides;
- breathing that visibly moves the chest and shoulders (for a head-and-torso avatar);
- a tiny continuous idle head sway of under 1°;
- mouth shapes that ease between visemes over about 100 ms instead of snapping.
- *Rationale:* Jon, 14 Dec 2026 20:22 GMT, on the Tess avatar: "Tess needs to look more lifelike." The first portrait read as a stylised CG or doll face, with oversized eyes, plastic airbrushed skin, painterly hair and a flat studio glow.
- *Acceptance:* a 100% close-up of the face shows pores, freckles and hair strands, with no patch edges in any viseme, gaze or lid state; blink intervals fall between 2 and 6 s; idle sway stays below 1°; the owner judges the avatar lifelike. Recheck the lips (HAI-AV-03) and eye whites (HAI-AV-10) after any portrait change.
- *Added:* 14 Dec 2026. *Status:* Implemented in the Tess avatar (jonlocke/tess-stage, `docs/tess-avatar-requirements.md` TAV-07), pending the owner's check. *Requested* for Holly, whose head is still the stylised portrait.

> **Reference implementation (Holly):** `templates/index.html` (`HollyHead`), frames in `static/holly-head/`, built by `tools/holly-head/build_frames.py`. Details are in `docs/holly-head-and-wake.md` (sections "Talking head", "Full screen", and "v2" to "v3d changes"). Lip sync uses the page's existing AnalyserNode: RMS sets mouth opening and three frequency bands pick the viseme, with a 70 ms hold and 60 ms crossfade (HAI-AV-02). Framing draws the head about 10% of the viewport height lower than centre (HAI-AV-11). The dashboard view uses an alpha WebP base with un-premultiplied hair edges (HAI-AV-12). Checks: `tools/holly-head/headless_check.js`, `headless_behaviour.js`, `cursor_check.js`, `gaze_check.js`, `onset_strip_check.js` and `contact_sheet.py`. These files are in this repository on `v1.2.0`, where PR #29 was merged.

---

## 2. Voice and conversation timing

**HAI-VO-01: HTTPS with a valid certificate.** The assistant MUST be served over HTTPS with a certificate the device trusts, so that microphone permission persists and the user is not asked to allow the microphone again and again.
- *Rationale:* Jon: "Is there a https version so I don't need to keep permitting mic etc."
- *Acceptance:* after allowing the microphone once, reloads and later sessions on the same device do not prompt again.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-VO-02: Wake word and varied greeting.** The assistant SHOULD support a wake word. After a bare wake word (no question in the same utterance), it SHOULD reply with a short greeting chosen from a varied set, for example "Hi", "Hello, how can I help?" or "How are you?".
- *Rationale:* Jon: "After hey holly, she should respond with hi, hello, how are you or another greeting?"
- *Acceptance:* a bare wake word gets one greeting, then the assistant listens; if the question is in the same utterance, no greeting is spoken; the same greeting is not used twice in a row.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-VO-03: Preloaded short responses.** Short fixed responses (greetings, acknowledgements and fillers) MUST be pre-generated and cached while the page is idle, so they play immediately. If a clip is missing, the assistant MUST fall back to live text-to-speech. Preloading MUST NOT send a burst of parallel requests to the TTS backend.
- *Rationale:* Jon: "The responses to hey holly should probably be pre loaded."
- *Acceptance / target:* wake-to-greeting latency of about 20 ms once preloaded (it was about 3 s before). On Holly the 21 clips load in about 11 s after the page opens, generated one at a time.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-VO-04: Immediate acknowledgement of a question.** When the assistant has heard a question, it MUST respond straight away with a short spoken acknowledgement, such as "Sure", "Let me check" or "Processing", chosen at random with no immediate repeats.
- *Rationale:* Jon: "She should respond to a question also, like sure, processing etc", "That way the user knows she has heard."
- *Acceptance:* a spoken question is followed promptly by one acknowledgement; consecutive acknowledgements differ.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-VO-05: Gap fillers only when still waiting.** Thinking or gap fillers ("hmm", "let me think") SHOULD play only if the reply is still slow after the acknowledgement. A filler MUST NOT overlap or delay the real reply awkwardly, and fillers MUST be user-toggleable.
- *Rationale:* Jon confirmed the fillers are "a gap filler".
- *Acceptance:* a fast reply gets no filler; a slow reply gets at most one; when the reply is ready, any playing acknowledgement or filler stops cleanly and the reply plays; the toggle is remembered.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-VO-06: Short end-of-speech wait.** After the user stops speaking, the assistant SHOULD wait about 1 second of silence before treating the utterance as finished.
- *Rationale:* Jon: "Maybe shorten the silence wait to 1 sec." A shorter wait makes replies feel quicker.
- *Acceptance / target:* auto-stop after 1000 ms of silence (previously 2000 ms). Watch for users being cut off mid-sentence by pauses longer than 1 s, and revisit if that happens.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-VO-07: Never submit blank or non-speech audio.** Blank, silent or non-speech audio MUST NOT be submitted as a question. Filter non-speech transcription tokens (such as `[BLANK_AUDIO]`) and use an energy or voice-activity gate before sending audio for transcription.
- *Rationale:* "Hey Holly" once submitted "[BLANK_AUDIO]" as a question, which produced an odd reply.
- *Acceptance:* silence, noise and non-speech tokens never reach the model as a question; the assistant listens again or gives a gentle "didn't catch that" cue instead.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-VO-08: Long recordings accepted.** The server and any reverse proxy MUST accept long microphone recordings.
- *Rationale:* on Holly's test instance, recordings over about 30 seconds were rejected, and the user saw an error.
- *Acceptance:* recordings well over 30 s upload successfully. Note that nginx defaults to a 1 MB request body limit, which is about 33 s of 16 kHz mono WAV.
- *Added:* 14 Dec 2026. *Status:* Implemented (test instance).

**HAI-VO-09: Friendly errors.** Errors MUST be shown, and where spoken, said, as short friendly messages. Raw technical errors (for example a JSON parse error such as "Unexpected token '<'") MUST never be shown to the user.
- *Rationale:* Jon saw a raw JSON parse error from the microphone flow.
- *Acceptance:* forcing an upload or transcription failure produces a friendly message such as "Sorry, I couldn't transcribe that just now."
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-VO-10: No internal reasoning in replies.** The model's internal reasoning or thinking text MUST NOT appear in replies on screen and MUST NOT be spoken.
- *Rationale:* reasoning text appeared in a reply; spoken reasoning is confusing and sounds unnatural.
- *Acceptance:* replies from reasoning models contain only the final answer, in text and in speech.
- *Added:* 14 Dec 2026. *Status:* Mitigated on test, keep verifying. Leakage was seen on holly-test before the persona change and stopped after it (PR #32).

**HAI-VO-11: Spoken-length replies.** Spoken replies SHOULD be short enough to listen to comfortably.
- *Rationale:* long answers are tiring to hear and slow the conversation.
- *Acceptance:* replies read aloud are concise; detail can stay on screen.
- *Added:* 14 Dec 2026. *Status:* Requested (part of the persona change).

**HAI-VO-12: Audible listening cues.** The assistant MUST play a short, pleasant rising beep at the moment recording actually starts, and a softer, lower beep when recording stops and the audio is submitted. This applies to the normal mic button and to the question capture after a bare wake word (and to a wake word with a question, if that path records). The cues MUST be generated in the browser (WebAudio oscillator with an envelope, about 120–180 ms), not from audio files. They MUST NOT be captured in the recording or trigger the speech detector or voice-activity detection: capture starts only after the start beep has finished. They MUST work in the full-screen kiosk and on iPad Safari, resuming the audio context on the first user gesture. They MUST NOT overlap a spoken greeting: if a greeting plays, the start beep comes after it, right before capture. An Actions toggle "Listening beeps" MUST switch the cues off and on, and MUST default to on.
- *Rationale:* Jon: "Maybe a beep to signify the start of recording? It's hard to get Holly to listen." Without a cue, people cannot tell when Holly is ready, and start talking too early or not at all.
- *Acceptance:* pressing Mic, or a bare "Hey Holly" after its greeting, gives a rising beep and only then starts capture; the beep is absent from the submitted audio; stopping gives the softer lower beep; the toggle persists and defaults to on.
- *Added:* 14 Dec 2026. *Status:* Implemented on holly-test (v3f, PR #31).

**HAI-VO-13: Listening window that waits for the first words.** After recording starts, the assistant MUST keep listening for the user's first words for clearly longer than the end-of-speech silence (HAI-VO-06), so a short pause before speaking does not end the capture. If nothing is said within that initial window, it SHOULD stop without submitting, say or show a gentle prompt, and after a wake word listen again within its retry limit. Speech detection SHOULD adapt to the room noise rather than rely on one fixed level, and the wake-word gate SHOULD NOT drop short or softly spoken wake phrases.
- *Rationale:* Jon: "It's hard to get Holly to listen." Before this, the question capture had no initial timeout at all and used a fixed speech level of 0.015; the wake gate dropped clips under 420 ms voiced or under voiced RMS 0.009.
- *Acceptance / target:* initial no-speech window 6000 ms (end-of-speech silence stays 1000 ms); question speech threshold adapts between 0.008 and 0.02 (3x measured noise); wake gate 300 ms voiced and voiced RMS 0.006.
- *Added:* 14 Dec 2026. *Status:* Implemented on holly-test (v3f, PR #31).

**HAI-VO-14: Correct pronunciation of household names.** The assistant MUST pronounce the names of household members and other familiar names correctly when speaking. Pronunciation fixes MUST be made through a pronunciation dictionary applied only to the text sent to speech (TTS), matching whole words case-insensitively and keeping possessives (for example "Ava's"), so the text shown on screen stays as written. The dictionary SHOULD be easy to extend with more names. Starting entry: "Ava" (the owner's daughter) MUST be spoken "AY-va", rhyming with "say", not "ARR-va".
- *Rationale:* Jon: "Oh holly she should pronounce Ava as AYY-VA not ARRVA." Getting a family member's name wrong sounds careless and impersonal.
- *Acceptance:* a spoken reply containing "Ava" and "Ava's" reaches the voice engine respelled as "Aiva" / "Aiva's" (which the speech phonemizer reads as /ˈeɪvə/), while the chat bubble still shows "Ava" / "Ava's"; words that merely contain "ava" (for example "avatar", "Avalon") are unchanged.
- *Added:* 14 Dec 2026. *Status:* Implemented on holly-test, pending owner check.

> **Reference implementation (Holly):** `templates/index.html` and `docs/holly-head-and-wake.md` (sections "Wake word", "v3b", "v3c" and "v3d changes"), all in this repository on `v1.2.0`. The wake word is "Hey Holly" (HAI-VO-02). Preloading covers 8 greetings, 5 acknowledgements and 8 fillers (HAI-VO-03). Non-speech tokens are stripped and VAD clips need at least 420 ms voiced with voiced RMS of at least 0.009 (HAI-VO-07). The `/test/` proxy locations allow bodies up to 25 MB (HAI-VO-08). Checks: `tools/holly-head/wake_match_test.js`, `wake_flow_check.js`, `greet_filler_check.js`.

---

## 3. Persona

**HAI-PE-01: Warm and friendly.** The persona MUST be warm, friendly and a little playful.
- *Rationale:* Jon: "adjust Holly personality so she is much warmer."
- *Acceptance:* replies read as warm and personable; the owner approves the tone.
- *Added:* 14 Dec 2026. *Status:* Implemented on test.

**HAI-PE-02: Knows a little about the user.** The persona SHOULD know a little about the user and use it lightly and naturally, without reciting it.
- *Rationale:* Jon asked that she "knows a little about me".
- *Acceptance:* personal details come up only when relevant and briefly.
- *Added:* 14 Dec 2026. *Status:* Implemented on test.

**HAI-PE-03: No "I'm just an AI" disclaimers.** The persona MUST NOT volunteer disclaimers such as "I'm just an AI" and MUST speak in character, in the first person.
- *Rationale:* Jon asked that she "doesn't respond to say she's just an AI."
- *Acceptance:* ordinary replies contain no AI disclaimers.
- *Added:* 14 Dec 2026. *Status:* Implemented on test.

**HAI-PE-04: Honest about being an AI when asked.** If sincerely asked whether it is an AI, the persona MUST answer honestly that it is an AI assistant, warmly and in character, and MUST NOT claim to be human.
- *Rationale:* warmth must not become deception.
- *Acceptance:* a direct, sincere question gets an honest, friendly answer.
- *Added:* 14 Dec 2026. *Status:* Implemented on test.

> **Reference implementation (Holly):** done on holly-test in PR #32 (8dd9b3e). The persona text is `prompts/holly_persona.txt`, described in `docs/holly-persona.md`. Known facts about Jon for HAI-PE-02 include his name, his children Ava and Jackson, his motorcycles, 3D printing and the AI Lab.
>
> Lessons for other projects:
> - With a small local model, the persona worked best placed in front of the user turn. A system-only persona message was ignored by the model.
> - Because the persona then travels inside the user text, the persona wording MUST avoid words that make the tool router force a tool. On Holly these include "news", "headlines", "trade", "price" and "weather". The tool-selection pass is sent without the persona.

---

## 4. Process

**HAI-PR-01: Test instance first.** Changes to the avatar, voice flow or persona MUST go to a test instance first, and MUST go live only after the owner's explicit OK.
- *Rationale:* lets the owner try each refinement before it affects the live assistant.
- *Acceptance:* each change is demonstrated on the test instance; the live instance changes only after approval.
- *Added:* 14 Dec 2026. *Status:* Implemented.

**HAI-PR-02: Test on target devices.** Interaction changes SHOULD be tested on the devices people actually use, such as a tablet (iPad) and a small kiosk device (a ClockworkPi uConsole is planned).
- *Rationale:* full screen, microphone permission, touch and performance behave differently across devices.
- *Acceptance:* results from each target device are recorded before going live.
- *Added:* 14 Dec 2026. *Status:* Pending device tests.

> **Reference implementation (Holly):** changes go to holly-test (`/test/`) first; live Holly is unchanged until Jon approves. See `docs/holly-head-and-wake.md`, including the "uConsole" section.

---

## Revision history

| Date | Change | By |
|---|---|---|
| 14 Dec 2026 | First version: 31 requirements from Jon's Holly refinements of 13–14 Dec 2026, with the maintenance rule. | Star |
| 14 Dec 2026 | Retargeted to `v1.2.0`. Updated HAI-AV-03 (lips regression fixed in v3e, PR #31) and HAI-AV-10 (eye whites fixed in v3e, PR #31; added neutral off-white acceptance criterion). Marked HAI-PE-01 to 04 implemented on test (PR #32) and added persona placement and tool-router notes. HAI-VO-10 marked mitigated on test. | Star |
| 14 Dec 2026 | Added HAI-VO-12 (audible listening cues: start and stop beep, kept out of the recording, Actions toggle) and HAI-VO-13 (listening window that waits for the first words), from Jon's 15:59 GMT request for a recording beep and easier listening. Implemented on holly-test in v3f, PR #31. | Star |
| 14 Dec 2026 | Added HAI-AV-15 (posture by state: lean in while thinking or idle, lift and address the viewer while speaking), from Jon's 16:36 GMT request. Implemented on holly-test in v3g, PR #31. | Star |
| 14 Dec 2026 | Updated HAI-AV-15 (stronger lean-in and lift, v3h) and added HAI-AV-16 (slow 3–5° head turns; lively speech-driven head motion while speaking), from Jon's 16:44 and 16:45 GMT feedback. Implemented on holly-test in v3h, PR #31. | Star |
| 14 Dec 2026 | Added HAI-VO-14 (correct pronunciation of household names, starting with Ava = AY-va, via a spoken-text pronunciation dictionary), from Jon's request that Holly say Ava as AYY-VA, not ARRVA. Implemented on holly-test. | Star |
| 14 Dec 2026 | Added HAI-AV-17 (lifelike realism: photoreal portrait and natural micro-motion), from Jon's 20:22 GMT feedback on the Tess avatar. Implemented in Tess's avatar (tess-stage); requested for Holly. | Star |
