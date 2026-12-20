# Animon Shiny Hunter

Repeats the old man's Goku encounter until Goku is shiny, then locks itself, sends a
screenshot to Discord and keeps Roblox active until you take over.

## Setup

1. Install Python 3.12 from python.org and tick **Add to PATH**.
2. Double-click `run.bat`. The first start installs everything (about 2 minutes) into
   `%USERPROFILE%\.animon-shiny-hunter`.
3. **Discord** tab: paste your webhook URL, press **Save**, then **Send test message**.
   (Discord: channel settings > Integrations > Webhooks > New Webhook > Copy URL.)
   For the ping, also enter your Discord **user ID**. It is a number, because webhooks cannot ping
   an @name. Turn on Discord settings > Advanced > Developer Mode, then right-click your name >
   Copy User ID. The test message should ping you.
4. In Roblox, stand on the spawn point with the normal camera, window maximised.
   Turn **run mode off**: the walk is timed for normal speed and running goes past the old man.
5. **Test** tab: press **Look at Roblox now**. It should say `At spawn: yes`.
6. Close other auto clickers. Their clicks do not know about the shiny lock.
7. Press **START HUNTING**. The macro needs your mouse and keyboard while it hunts.

**F8 stops everything at once**, whichever window is in front.

**Updates:** every start of `run.bat` first downloads the newest version from GitHub. Your
settings (`config.json`), logs and screenshots are never on GitHub, so an update keeps them.
Without internet it starts the version you have.

Watch the first two or three encounters. If the character stops in the wrong place, adjust the
two walking times in the **Detection** tab.

## What it does

| Step | Action |
|---|---|
| Spawn | Holds W 1.2 s, then D 1.05 s, and clicks the old man (as in your recording) |
| Old man's story | Spam-clicks past the seven known lines, and only those |
| Goku stands still | Clicks nothing until 8 frames in a row agree |
| Normal | Posts a screenshot to Discord, continues, NO to "satisfied?", YES to "again?", past "Good luck shiny hunting!" |
| Shiny | Locks all hunting input, screenshot, Discord with ping, keep-alive |
| Not sure | Same lock, screenshot and ping, marked "POSSIBLE SHINY" |

### How shiny is decided

The shiny reference picture is a **black** outfit with red shoulders and belt, and normal Goku
also carries red (pole, wristbands, tail). Looking for red alone would be wrong both ways. So the
macro asks whether the outfit is vivid blue. Only a clear yes in this very encounter allows it to
press NO. Black, red, too dark to tell or anything unexpected keeps Goku on screen for you.

### Game updates

When the developers publish an update, the game moves everyone to a new server a little later. If
that happens between Goku joining you and the NO, the game may keep that Goku. So before every
encounter the macro looks up when the game was last published (public Roblox data, no login). After
a new update it waits at spawn for up to 5 minutes. If the game moves you, it pauses and tells you
on Discord; go back to the spawn point and press RESUME. An update that moves you within the same
encounter, under a minute after it was published, can still keep a Goku.

### Discord messages

Every message shows the statistics of this session: encounters, normal, shiny, W/L (W = shiny,
L = normal) and session time, which starts at START HUNTING and leaves out pauses. Messages about
a Goku add the confidence, the outfit colour and the screenshot.

- **Normal:** posted every encounter, without a sound or ping. Its screenshot goes to Discord only
  and is not saved on this PC. If Discord is down it is retried, but a shiny always goes first.
- **Shiny and possible shiny:** pings you and is retried until delivered.

### Keep-alive

In the recording a click anywhere moves the dialogue on, even in an empty corner. So the macro
tests the safe point during the first normal encounter, left click first, then right click, and
during a shiny uses only a click that left the dialogue alone. If neither does, it only moves
the pointer. Roblox disconnects after 20 idle minutes, and it is not confirmed that pointer
movement alone prevents that, so come back soon if the AFK tab says "pointer movement only".

## Tests

`run.bat test` runs all tests without Roblox. The **Test** tab checks single pictures and can play
a whole hunt from your recording, with or without a shiny.

**Not tested:** a real shiny in the game. The only shiny picture is the close-up, so in-game
shinies were tested by repainting normal Goku in its colours.

## Files

| File | Purpose |
|---|---|
| `main.py`, `gui.py` | Start and window |
| `state_machine.py` | The hunt and its safety rules |
| `detection.py` | Normal or shiny |
| `vision.py` | Capture, text, buttons, landmarks |
| `automation.py` | Mouse and keyboard, with the lock |
| `afk_manager.py` | Keep-alive |
| `discord_webhook.py` | Notifications, retried until delivered |
| `simulator.py`, `tests/` | Fake game and tests |
| `config.py`, `logger.py` | Settings (`config.json`) and `logs/hunter.log` |
| `screenshots/` | Shiny and possible shiny only, plus `shiny_latest.png` |
| `backups/` | The code before each bigger change |

If the old man says a line the macro does not know, it stops and shows the line. Add it to
`safe_lines` in `config.json` if Goku has not appeared yet at that point. The file is created when
you change a setting.

Macros can be against the rules of Roblox or of the game. Using one is at your own risk.

## Snowflake farming (separate mode)

Tab **Snowflake farming**. Stand on the red spawn mat inside the AniCenter, then press
**START FARMING**. The loop:

1. Walks to the nurse (hold W), presses E and clicks her, and clicks through until
   "Take care out there!".
2. Walks back out of the door (hold S), zooms out (O), and walks on into the grass (hold S).
3. Walks a small circle (W, D, S, A) in the grass. If it walks out of the grass (seen by the
   grass's blue blades), it steers back in with W, A, D or S. In a battle it presses FIGHT and picks a SUPER EFFECTIVE move
   with uses left, otherwise any move with uses left. If no move has uses left it runs.
4. After the set number of battles it turns the camera with the arrow keys until the AniCenter is
   straight ahead and walks to it, then heals again.

When your Animon faints, Discord pings you and another Animon is picked from the party screen.
If the macro cannot find the nurse, the AniCenter or the spawn mat, it stops and tells Discord
instead of wandering. F8 stops it too.

The walking times are first guesses. Watch the first loop and change them in the tab if the
character stops short or walks too far.

## Shiny Beam (separate mode)

Tab **Shiny Beam**. Stand in Devil's Sewer where walking forward (W) sets off the shark
cutscene, then press **START SHINY BEAM**. The loop:

1. Holds W until the shark cutscene and the Shark Devil encounter.
2. Looks at the Shark Devil's colour on the battle screen. Orange is normal; red is shiny.
3. Normal: clicks **RESET**, then **YES** (both found by picture), and walks again.
4. Shiny: holds it. Nothing is clicked or pressed any more. It saves a screenshot to
   `screenshots`, pings you in Discord, and moves the pointer now and then so Roblox does not
   disconnect you. Stop it yourself when you are back.

If the colour is neither clearly orange nor clearly red for 20 seconds, it holds the encounter
the same way and Discord says "possible shiny". If no encounter comes in 2 minutes of walking,
it stops and tells Discord. F8 stops it too.
