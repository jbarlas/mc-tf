# Privacy

This is a small, private start page for a friends-only Minecraft server ("milkbucket"). It is not a business and has no ads, analytics or trackers.

## Google sign-in

Signing in with Google is optional and only used to check whether you are the server's owner or a moderator. The page asks Google only for your email address. It compares your email with the owner and moderator lists, then keeps a sign-in of its own (your Google account's id and your email address, signed by the server so it can't be altered) in a cookie for 24 hours (one hour if the server's session key isn't set up yet). The server itself stores nothing about your Google account, and nothing is sold or shared with anyone.

## What the page keeps

- **Cookie:** one cookie (`__session`) that lasts 24 hours after you sign in. During a sign-in it briefly holds a random value to protect that step; after sign-in it holds the page's own sign-in (your Google account's id, your email address, when it was made and when it runs out). Signing out removes it.
- **Your browser's local storage:** your scene and character choices, your Minecraft name (if you enter one), the page link (kept automatically once it works; "Forget this link on this device" removes it), and timings used to estimate startup progress. For the owner and moderators it also keeps what they were typing in Server settings until it is saved or discarded (a new world's name and settings, a new name for a world, a Minecraft name being added; never an e-mail address), under an id that doesn't contain their address and for at most 30 days, and the id of a world download they asked for. Clearing this site's data removes all of it. Your Minecraft name is sent to the server, which looks up your skin with Mojang.
- **Server records:** the Minecraft server keeps its usual game data (your Minecraft name, world data and server logs). A new world or a world download asked for while the server is off waits in the server's settings until it runs, with an id that says which owner or moderator asked (not their address), so only they or the owner can cancel it. The page shows the owner and moderators per-player activity (online now, last seen, play time) and recent server logs, with IP addresses hidden.
- **Hosting logs:** Google Cloud and Firebase keep standard request logs (such as IP addresses and times) for security and troubleshooting, under Google's own retention rules.

## The seed viewer

The seed viewer (`/seed`) works out its maps in your browser. A seed you type there is not sent to the server, not stored and not kept in the address. A link made with its "Copy link" button carries the seed after the `#`, a part of the address browsers never send. Only if you type a seed into the path yourself (`/seed/your-seed`) does that one request, and the hosting log of it, contain what you typed.

## Questions or removal

Ask the server owner directly to have your name or any record removed.
