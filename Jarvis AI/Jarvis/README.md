# Jarvis

A Windows assistant that sees your screen, listens or reads what you type, and works your PC for you.
It works like ChatGPT Skydive, with the manner of the Jarvis from the Iron Man films, and runs on your own
Claude plan or API key.

## Start

1. Double-click **Jarvis** in this folder. You can copy that shortcut to your desktop or pin it.
2. Say "Jarvis" and what you want, in one breath if you like: "Jarvis, open Spotify and play some jazz." Or type it.

It keeps running when you hide it, so you can call it at any time. **Start with Windows** in Settings makes that so after
a restart too.

## What it runs on

Pick one under **Runs on** in Settings. You can switch at any time.

| Choice | You need | What it costs |
|---|---|---|
| Claude, on my Claude plan | To be signed in. Settings shows this and has a **Sign in** button | Nothing extra. It uses your plan's limits, which your Claude chats share |
| Claude, with an API key | [A Claude key](https://platform.claude.com/settings/keys) and API credit | Billed per use by Anthropic, separately from a plan |
| Gemini, with an API key | [A Gemini key](https://aistudio.google.com/apikey) | Free within Google's free tier limits for some models, otherwise billed per use by Google |

- **Your Claude plan** works through Claude Code, Anthropic's own program, which Jarvis runs in the background with
  its own tools turned off. This is for your personal use: don't share a copy of Jarvis that runs on your plan.
  Jarvis stops Claude Code from updating itself while it runs it, so update it now and then:
  `& "$env:USERPROFILE\.local\bin\claude.exe" update`
- **Privacy on your Claude plan** follows your [Claude privacy setting](https://claude.ai/settings/data-privacy-controls).
  If it allows model training, that covers what Jarvis sends, including screenshots, and Anthropic keeps it for up to
  5 years. If not, it is kept for 30 days.
- **On Gemini's free tier**, Google can use what you send, including screenshots, to improve its products.
  The paid tier doesn't.
- The panel shows how much of your plan's limit is used, or an estimate of the API cost. On an API key, Jarvis also
  pauses to check with you every $1.

## Using it

| Do this | To |
|---|---|
| Say "Jarvis" | Call it, also when it's hidden or another app is in front |
| Just keep talking | Go on with the conversation. You need its name again after 10 seconds of quiet |
| "That will be all" | End everything: it stops what it's saying and doing, and leaves without a reply. It also leaves by itself after a conversation you started by calling it |
| "Hide yourself" | Send it out of sight. It keeps working on what it's doing |
| Talk while it speaks | Interrupt it. "Stop" ends what it's doing. After a "right" or "mhm" it carries on. Anything else is your next request |
| "Turn off TTS" or "Mute yourself" | Turn its voice off. It still answers on screen. "Turn your voice back on" undoes it |
| "Turn off", "Quit" or "Shut down" | Close Jarvis completely, microphone included. Open it again with its shortcut. **Quit Jarvis** in the menu does the same |
| "Change my mouse to Flow", "Make my mouse green" | Change the light around the mouse. Settings has the same choice |
| Ctrl+Space | Open or hide Jarvis. While it's open and working, stop it |
| Ctrl+D | Talk without saying its name, or stop listening |
| Esc twice, or the round button with the square | Stop |
| Move the mouse | Take over. Jarvis waits until you let go |
| Drag the panel | Move it to the left, middle or right of the screen |

Say these in your own way: "All right, that'll be all for today, thank you" works too. It acts on them at once if there is
nothing else in the sentence. Otherwise the AI works out what you mean.

Things to try:

- "What does this error mean?"
- "Open Notepad and write a packing list for a weekend trip."
- "Show me where to change my wallpaper." It circles the place instead of clicking.
- "Remember that my music app is Spotify." It asks you first. You can edit what it remembers in Settings.
- While it's working: "Actually, use Edge instead."

## What to know

- **What it sees.** Jarvis sends a screenshot when you make a request and after each step, not a constant video.
  Nothing is sent while it's idle. Anthropic keeps what is sent to Opus 5.6 through the API for 30 days, and Jarvis asks
  Google not to store Gemini conversations. Close anything private first.
- **The microphone is always on** while Jarvis runs, and Windows shows its microphone icon for that. Until it hears its
  name, Jarvis only checks each phrase for "Jarvis" and forgets it. This happens on this PC: no sound is uploaded or
  kept. After its name, your words are sent to the AI as text, like something you typed. It can mistake something else
  for its name now and then; if so, it goes back to waiting by itself. To turn this off, clear **Always listen for
  "Jarvis"** in Settings, in the panel's menu or on the icon near the clock. The microphone is then on only after you
  click it. Turning speech into text needs a voice model of about 480 MB, which is downloaded once.
- **Wireless headsets.** Many Bluetooth headsets sound worse while their microphone is on. If yours does, choose another
  microphone in Windows' sound settings, or turn off always listening.
- **Spoken replies.** Off until you say "turn on your voice", or turn on "Read replies out loud" in Settings or the panel's menu. The voice is
  [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), a free AI voice that runs on this PC, so nothing is uploaded and
  there is no limit. It is a 354 MB download, once, and uses about 0.5 GB of memory while it's on. Settings has eight
  voices to choose from. You can talk over it because Windows takes the PC's own sound out of what the microphone hears.
  Where Windows can't do that, Jarvis doesn't listen while it speaks: press Esc twice, Ctrl+Space or the stop button.
- **The light around your mouse** shows while Jarvis works. Its styles are Halo (the normal one), Aura, Comet, Flow, Pulse,
  Moon, Prism, Fire and Storm, each in its own colors or in one you pick. Point at a style in Settings to see it on your mouse.
- **Approvals.** It asks before sending, buying, deleting or installing. The AI decides when to ask, so keep an eye on
  it. Typing into a command window always asks, whatever the AI decides.
- **Screenshots.** The panel doesn't appear in screenshots or screen sharing. That is how Jarvis sees what's behind it.
- **Limits.** It can't control windows that run as administrator, or sign-in and permission prompts.

## Files

| Path | What it is |
|---|---|
| `jarvis/brain.py` | What every AI shares: instructions, tools, approvals, stopping |
| `jarvis/claude_plan.py`, `tool_server.py` | Claude on your plan, through Claude Code |
| `jarvis/claude_api.py`, `gemini.py` | Claude and Gemini with an API key |
| `jarvis/desktop.py`, `win.py` | Screenshots, mouse and keyboard |
| `jarvis/voice.py`, `microphone.py` | Hearing its name and turning speech into text |
| `jarvis/speech.py` | Reading replies out loud |
| `jarvis/wording.py` | The commands it understands without the AI, such as "stop" and "that will be all" |
| `jarvis/panel.py`, `overlay.py`, `settings_ui.py` | The panel, the marks on the screen and Settings |
| `jarvis/mouse.py` | The styles for the light around the mouse |
| `jarvis/look.py`, `glass.py`, `light.py`, `reply.py`, `controls.py`, `sheet.py` | What those are drawn with |
| `jarvis/startup.py` | Starting with Windows |
| `data/` | Your settings, the voice and an error log. API keys are in Windows Credential Manager, not here |
| `tests/` | `test_*.py` run anywhere; `live_*.py` briefly take over the screen or mouse |

To set it up again: `python -m venv .venv`, then `.venv\Scripts\pip install -r requirements.txt`.
For the Claude plan, also install [Claude Code](https://claude.com/code).
