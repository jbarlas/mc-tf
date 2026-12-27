# Privacy

This is a small, private start page for a friends-only Minecraft server ("milkbucket"). It is not a business and has no ads, analytics or trackers.

## Google sign-in

Signing in with Google is optional and only used to check whether you are the server's owner or a moderator. The page asks Google only for your email address. It compares your email with the owner and moderator lists, then keeps a sign-in of its own (your Google account's id and your email address, signed by the server so it can't be altered) in a cookie for 24 hours (one hour if the server's session key isn't set up yet). The server itself stores nothing about your Google account, and nothing is sold or shared with anyone.

## What the page keeps

- **Cookie:** one cookie (`__session`) that lasts 24 hours after you sign in. During a sign-in it briefly holds a random value to protect that step; after sign-in it holds the page's own sign-in (your Google account's id, your email address, when it was made and when it runs out). Signing out removes it.
- **Your browser's local storage:** your scene and character choices, your Minecraft name (if you enter one), the page link (kept automatically once it works; "Forget this link on this device" removes it), and timings used to estimate startup progress. For the owner and moderators it also keeps what they were typing in Server settings until it is saved or discarded (a new world's name and settings, a new name for a world, a Minecraft name being added; never an e-mail address), under an id that doesn't contain their address and for at most 30 days, and the id of a world download they asked for. The world map keeps its own choices there too: which layers are on, "Prominent only", and which waypoint icons you switched off (the icons' names only, never a player's name). Clearing this site's data removes all of it. Your Minecraft name is sent to the server, which looks up your skin with Mojang.
- **Server records:** the Minecraft server keeps its usual game data (your Minecraft name, world data and server logs). A new world or a world download asked for while the server is off waits in the server's settings until it runs, with an id that says which owner or moderator asked (not their address), so only they or the owner can cancel it. The page shows the owner and moderators per-player activity (online now, last seen, play time) and recent server logs, with IP addresses hidden.
- **Waypoints on the world map:** a waypoint is a place a player marks by typing a command in the game's chat, or a pin the owner or a moderator drops on the map. The server keeps its name, its place, when it was made, its icon and how it is displayed. For one saved in the game it also keeps the player's Minecraft name; for a pin, only "owner" or "moderator", never an e-mail address. Everyone with the page link sees a world's waypoints. Who saved one is shown to the owner and moderators, and to everyone else only if the owner has switched on showing player names (`show_online_names_to_friends`). While that is off, people who are not signed in are sent no waypoint with the home icon, whoever made it and whatever it is called (a home says where somebody lives), and a waypoint saved without a name reaches them without the player's name (just "home" or "pin"). If you want a place seen by everyone, pick another icon. A name you type yourself is shown to everyone exactly as typed, so leave your own name out of it if you don't want it shown. The owner and moderators can change a waypoint's icon and display or remove it; you can change or remove your own in the game. The icons, and the words that pick them (a world's presets), hold nothing about anyone.
- **Hosting logs:** Google Cloud and Firebase keep standard request logs (such as IP addresses and times) for security and troubleshooting, under Google's own retention rules.

## The Seed map and predictions on the World map

The Seed map (`/seed`) works out its maps in your browser. A seed you type there is not sent to the server, not stored and not kept in the address. A link made with its "Copy link" button carries the seed after the `#`, a part of the address browsers never send. Only if you type a seed into the path yourself (`/seed/your-seed`) does that one request, and the hosting log of it, contain what you typed. The buttons between the Seed map and the World map carry no seed either way, and the Seed map is told nothing about this server's world.

A world's own seed is not about any person, but it does give away what is in the world. The server reads it only for a world whose owner has switched on "Allow spoilers on the map", and then gives it to everyone with the page link. The World map's Predicted layers are worked out from it in your browser. Your browser asks for the seed when you tick one of those layers or ask for it, holds it only while the page is open, and keeps just the names of the layers you ticked.

## Game chat on the page

If the owner has turned the web chat on, what players say in the game chat, and when they join, leave, die or make an advancement, is also shown on this page, only to the owner and moderators who have signed in. So is what the server announces and what commands answer, which can include what an operator typed in a command. Nobody else with the page link sees it. The game itself does not tell players this. A message the owner or a moderator sends from the page is shown in the game under their Minecraft name.

The chat is held in a Google Firestore database only while the server is running and is deleted when it stops (anything left behind is deleted automatically within about a day). The owner's and moderators' browsers read it directly from Google with a shared sign-in that names no person. No email address reaches the game, other browsers or Firebase. The page's log records that a named moderator sent a message, not what it said.

## Questions or removal

Ask the server owner directly to have your name or any record removed.
