# Browser tests

These drive a real browser over the DevTools protocol with `cdp.mjs` (no dependencies, no downloads).

## Headless only: nothing ever opens on screen

`cdp.mjs` is the one place a browser is started, and it holds to four rules:

1. **Always `--headless=new`.** The flag is passed to whatever binary is used: the cached Chromium
   headless shell by default, or the one `CHROME_BIN` points at, which may be a full Chrome.
2. **It refuses to run otherwise.** `assertHeadless` throws before the browser starts if the flag is
   missing or a window-showing flag is present. After the browser starts, `launch()` asks it for its
   version and stops it at once unless it reports itself as headless.
3. **Its own throwaway profile.** Each browser gets a new folder, `<tmp>/mcv2-<test pid>-XXXXXX`.
   It never touches a real Chrome profile.
4. **Clean-up by process id.** A browser is stopped by its own pid, on `close()`, when the test
   exits, and on Ctrl-C; its profile folder goes with it. Folders left by a run that died are swept
   by the next run, again by the pid written in the folder. Nothing here stops browsers by name,
   so other sessions' browsers are left alone. Please don't use `pkill`/`killall` on Chrome either.

If you write a new browser test, import `launch` from `cdp.mjs`. Don't start a browser any other way.

`CHROME_BIN=/path/to/chrome node tests/check.mjs` uses another browser binary, still headless.

## The tests

| Command (from `design/v2-character/`) | Needs | Checks |
|---|---|---|
| `node tests/headless.mjs` | nothing | the four rules above |
| `node tests/check.mjs` | `dev_server.py` on 8765 | the scene, character, dog, controls |
| `node tests/skin.mjs` | `dev_server.py` on 8765 | your own skin, end to end |
| `node tests/pack.mjs` | `dev_server.py` on 8765 | "use my Minecraft textures" |
| `node tests/live.mjs` | `live_server.py` on 8813 | the live page with the character |
| `node tests/hosting.mjs` | `hosting_server.py` on 8814 and 8815 | Google sign-in behind a stand-in for Firebase Hosting and on the page's own address: the one `__session` cookie, the way back, cache headers. Google is played by the test; no request leaves the machine |
| `node tests/tooltip.mjs` | `LIVE_FIXED_NAME=1 live_server.py` on 8813 | the backup-address tooltip: first hover and focus, Escape, (i) |
| `node tests/tips.mjs` | `live_server.py` on 8813 | the themed tooltip (`data-tip`): hover, keyboard focus, Escape, a press, the screen edges, a phone-width window, a touch screen; no `title` attribute anywhere. `TIPS_SHOTS=<folder>` saves screenshots |
| `node tests/waypoints.mjs` | nothing (it starts its own `scripts/preview.py` on 8816) | the waypoints layer of the world map: a friend reads (and with names hidden), the owner and a moderator drop and remove pins, a phone-size screen. `WP_SHOTS=<folder>` saves screenshots |
| `node tests/dropdowns.mjs` | `live_server.py` on 8813 | the themed dropdown on the start page and the seed viewer: no browser menu left, keys, mouse, a finger, names for screen readers, the list stays on the screen (upwards near the bottom, whole inside a scrolling panel), 44 px on a phone (1280 and 390 px) |
| `node tests/focusring.mjs` | `live_server.py` on 8813 | focus rings are for the keyboard: none after a click or a tap (the scene, the seed map, a button, a text box), back with Tab (1280 and 390 px) |
| `node tests/title.mjs` | `live_server.py` on 8813 | the title screen: START SERVER on the sign, tap-to-copy, HOW TO JOIN, the corner sun and account buttons (1280 and 390 px) |
| `node tests/soak.mjs <name> <keys\|touch\|ambient> <query> [seconds]` | `dev_server.py` on 8765 | long runs |

Build first with `python3 build.py`. Both servers are local only and make no outside calls.
