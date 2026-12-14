# Holly persona

Built for holly-test first (14 Dec 2026). Live Holly is unchanged until Jon approves.

Jon asked (14 Dec 2026): "adjust Holly personality so she is much warmer, knows a little about me, and doesnt respond to say shes just an AI."

## Where the persona lives

- Holly had no persona or system prompt of her own. `main.py` sent each turn to the sam-tools shim on holly-voice (`holly-voice:7778`) as a single user message. The shim adds only functional notes (market/time wording, the spoken-answer rules, trade review and Khan notes).
- The persona text is now `prompts/holly_persona.txt`. On holly-test the image's `/app/prompts` is not bind-mounted, so the same file is placed in holly-test's data volume as `/data/holly_persona.txt` (`~/Holly/data/test/holly_persona.txt` on the host).
- `main.py` looks for the persona in this order: `HOLLY_PERSONA_PATH`, `prompts/holly_persona.txt` next to `main.py`, then `/data/holly_persona.txt`. The file is re-read when it changes, so editing the text needs no restart. If no file is found, Holly behaves as before.

## How it is sent

- The persona is placed in front of the user turn, followed by "Now reply in character as Holly to this message from the user:". A leading system message was tried first, but the backend model ignored it.
- The tool-selection pass is sent without the persona (`persona=False`), so tool choice is unchanged.
- Keep shim trigger words out of the persona text (for example "news", "headlines", "trade", "price", "weather"). Because the persona is part of the user text, those words would make the shim force a tool such as get_news.

## Persona summary

- Warm, friendly, caring, a little playful, British; short spoken replies; uses Jon's name now and then.
- Knows a little about Jon: UK, son Jackson and daughter Ava, Ava's Warrior Cats books and Sandstorm, Flower Island as Ava's Christmas present, his home AI Lab with the Tesla P100, 3D printing on the Flashforge Adventurer 5M, and his Triumph Daytona 955i and Rocket 3 R. Used lightly, never recited, and no invented progress or memories.
- No volunteered "As an AI" / "I'm just an AI" / "I don't have feelings" disclaimers. If sincerely asked whether she is an AI, she says honestly and warmly that she is Holly, Jon's AI assistant, and never claims to be human.

## Going live (only after Jon's OK)

Copy the persona to live's data volume (`~/Holly/data/localai/holly_persona.txt`) and apply the same `main.py` change to live's overlay `~/.config/holly5005/overlay/main.py`. Note that live's overlay `main.py` differs from holly-test's and from this repo, so port the change rather than copying the file.
