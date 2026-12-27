# Web chat

The game chat on the start page, for the signed-in owner and moderators. Optional, **off by
default** (`web_chat = false`). Read
[the trade-off](#the-security-trade-off) before turning it on: it is the first feature that gives
the VM a Google identity.

## What it is

A bar at the bottom of the page, on every screen. For a signed-in owner or moderator it opens
onto the current session's chat: what players say, who joins and leaves, deaths and advancements,
and what the server itself announces. They can also type a message, which shows in the game as `[web] <their Minecraft name>: text`.

**All of it is behind sign-in, reading too.** A friend on the shared link sees no chat line and no
unread count. For them the same window is titled ONLINE and shows who is online, as the page
always has (that part follows `show_online_names_to_friends`), with the line
"Chat is for the owner and moderators. Sign in."

- **Current session only.** The newest 200 lines. When the server stops, everything is deleted.
- **Three sorts of line**, told apart at a glance:
  - **What a player says**, under the player's name. Messages sent from the page look the same,
    with a WEB tag.
  - **Game events** in grey: a join, a leave, a death, an advancement
    ("TamsinBee joined the game"). The name is part of the sentence, not a speaker.
  - **System** in grey, labelled "System" where a name would be: what the server announces and
    what commands answer. That is `/say` ("[Server] Restarting in 5 minutes"), `/me`
    ("* TamsinBee waves") and the feedback of an operator's command
    ("[TamsinBee: Set the time to 1000]"). **A System line is never put under a player's name**,
    even when its text contains one or is written like chat (`<TamsinBee> hello`): it is shown
    as written, as System.
- **What is not shown.** The agent's own housekeeping commands and their answers ("Saved the
  game", "Stopping the server": everything the server logs as coming from rcon); errors and
  warnings; IP addresses (replaced before a line is written); a join, leave, death or advancement
  of a name that isn't on the allowlist; the server's own echo of a web message.
- **System lines are capped at 20 a minute.** The rest are dropped (the agent's journal says how
  many, never their text), so a command block in a loop can't push the chat out of the window.
  System lines count as unread like any other line, and never count anybody as online.
- **Who is online follows the feed.** The count and names come from the page's status, which is
  behind the game: the count by up to about 20 seconds (the page asks every 10 s, the page
  function keeps the server's answer 4 s, the game refreshes its own every 5 s), the names by
  30 to 40 seconds (the agent reads the log every 20 s, the page function reads its report
  every 10 s). For those who read the chat, a join or leave line that arrives in the feed is
  applied at once on top of it. The name stays added or removed until the status says the same,
  90 seconds at most; the count is asked for again 10 seconds after the line and trusted from
  then on. Only names on the allowlist are added. Friends, who get no feed, see the status only.
- **Before Minecraft 26 only `/say` and `/me` are recognised** as System lines. From 26 on the
  server marks its own messages in the log (`System chat: …`), and the agent goes by that mark.
  Older versions write command feedback like any other log line, so it can't be told from the
  rest and isn't shown.
- **Players are not told in the game.** The server sends a joining player no line about the page.
  The [privacy note](../PRIVACY.md#game-chat-on-the-page) says who sees the chat.
- **Closed while the server rests.** When the game server is stopped but the VM stays on to draw
  the map, there is no chat: the box is off, the live connection is closed, and messages still
  waiting in the browser are marked NOT SENT.
- **Restarting the agent keeps the chat.** The session belongs to the server run, not to the
  agent: restart `mc-agent` in the middle of a game and it carries on with the same lines.
- **What a line can be trusted for.** The agent takes a line only if the whole of it is written
  by the server's own thread and logger, in one of the shapes it knows.
  - **A line under a player's name is what the server logged as that player's chat.** On
    Minecraft 26, what operators, command blocks and datapacks make the server announce carries
    the server's system mark, so it shows as System and can't read as somebody's chat.
  - **A game event is weaker.** On 26 the server writes joins, leaves, deaths and advancements
    with the same system mark as everything else it announces. So an announcement worded exactly
    like one, for a name on the allowlist (`System chat: TamsinBee joined the game`), still shows
    as that event, and whoever can make the server announce a line of their choosing (an operator,
    a command block, a datapack) can fake one. Only for allowlisted names; never as chat.
  - **A mod is trusted completely.** A mod running inside the server can log through the same
    logger with no mark at all, so it can make any line look real, chat included. That is the
    same boundary as the [waypoint](./OPERATIONS.md#waypoints) commands: the feed is as honest as
    the mods you install.

## Who can read and send

| | Friend (the link only) | Moderator | Owner |
|---|---|---|---|
| Read the chat | no | yes | yes |
| See who is online, in the same window | as on the rest of the page (`show_online_names_to_friends`) | yes | yes |
| Send a message into the game | | yes, once the owner has linked a Minecraft name | yes, as `owner_minecraft_name` |
| Link a Minecraft name to a moderator | | | yes |
| Turn web sending off for everyone | | | yes |

In the permission table (`PERMS` in `functions/main.py`) these are `chat.read` (owner and
moderators), `chat.send` (owner and moderators) and `chat.off` (owner).

- **Reading needs a sign-in as the owner or a moderator.** Nothing else unlocks it:
  `show_online_names_to_friends` has nothing to do with the chat. Every chat request from anyone
  else is refused by the page function, and they are given no token for the database.
- **Sending needs a linked Minecraft name.** The owner sends as `owner_minecraft_name` (tfvars). For
  each moderator the owner types a name in **Server settings › Roles**. The name must be on the
  allowlist, one name per account and one account per name, and not the owner's own. The sender
  never chooses the name shown in the game. It is checked again at every message: take the player
  off the allowlist and that moderator can only read.
- **Which name you link is your call, and your responsibility.** The page checks that the name is
  on the allowlist, not that it is that moderator's own player. Link a moderator to `Alice` and
  their messages show in the game as `[web] Alice`, whoever they are. Link each moderator to
  their own Minecraft name.
- **The owner's switch** turns web sending off for everyone. Reading stays.
- **Limits.** 100 characters. One message every 2 seconds and 10 a minute for each account; 30 a
  minute for the whole page. A message that is empty or too long is refused, never shortened.
- **Nobody is made to wait before typing.** Type and press Enter as fast as you like: messages
  beyond the limit wait in your browser, show as "sending…" in the order you wrote them, and go
  out at the allowed rate. Up to 5 can wait; with 5 waiting the bar says so and takes no more
  until one has gone. The waiting happens in the browser only: the page function still enforces
  every limit itself, whatever a browser sends. Close the page and what was still waiting is gone.
- **Sent once, or not sent.** The browser gives each message its own id (16 hex characters). If
  a send gets no answer within 15 seconds the browser gives up on that request and sends the
  message again **with the same id**; the page function answers a repeat of an id within 120
  seconds as the success it already was, and writes the waiting message only if no document with
  that id exists. The VM also remembers the ids it has handled for 150 seconds. So a lost reply
  doesn't put a message in the game a second time.
- **NOT SENT means not sent.** The VM takes a web message for 12 seconds after it was sent,
  checks that again right before saying it, and gives the game 10 seconds to answer the command.
  That is under the 30 seconds after which the page marks a message NOT SENT if its line hasn't
  come back in the feed, so a message marked that way will not turn up later. If the game didn't
  answer the command in time, so that nobody knows whether players saw it, the line is shown in
  the feed anyway: they may have.
- **A second cap on the VM.** The agent says at most 40 web messages a minute, whatever the
  database holds. It is a backstop against a page function gone wrong; the limit people meet is
  the page's 30.

## Turning it on

1. **Turn on Identity Platform for the project, once, in the console.**
   <https://console.cloud.google.com/customer-identity> › pick the project › **Enable Identity
   Platform**. The owner's and moderators' browsers sign in to the database with a token from the
   page, and this is the Google service that accepts it. **It can't be turned off again for the project**, and it needs billing
   (already on for this stack). Don't enable any sign-in provider and leave "authorized domains"
   alone: the chat needs neither. If the project already uses Firebase Authentication, there is
   nothing to do.
2. In `terraform.tfvars`: `web_chat = true`.
3. **Stop the server first, or pick a quiet moment**, then `./scripts/tf.sh apply`. The apply
   attaches a service account to the VM, which Google only allows on a stopped VM: a running
   server is stopped (players are dropped, the world is saved as on any stop) and started again.
   A stopped one stays stopped.
4. Start the server from the page. The chat bar appears once the page has reloaded.
5. Owner: **Server settings › Roles**, and give each moderator who should be able to send a
   Minecraft name.

Terraform does not manage step 1, for the same reason it doesn't manage Firebase itself for the
[shorter address](./CONFIGURATION.md#a-shorter-address-optional-firebase-hosting): the switch can't
be undone (Terraform's "destroy" of it only forgets it), and creating it from Terraform fails in a
project where it was already turned on. If you skip the step nothing breaks, but the owner and
moderators stay on the slower fallback, and their bar says it is reconnecting.

If the first apply stops with "API has not been used" or "is disabled", the four new APIs
(Firestore, Firebase Rules, Identity Toolkit, API Keys) were still being switched on: wait a
minute and apply again.

**Then run the [checks after the first apply](#checks-after-the-first-apply).** The rules, the
IAM condition and the VM's firewall rule are tested in this repo only as text; nothing here has
run against a real project.

Variables: `web_chat`, `chat_database_id` (default `mc-chat`) and `chat_location` (default: your
`gcp_region`). See [CONFIGURATION.md](./CONFIGURATION.md#variables).

## How it works

One small Firestore database, named `mc-chat`. Never the project's default database.

```
 the game's log
      │
      ▼
  mc-agent (VM) ──writes lines──▶  Firestore "mc-chat"  ──pushes each new line──▶  owner and moderators
      ▲                              ▲          │                                 (signed in; read only)
      │                              │          │                                        ▲
      └── asks for waiting web       │          └── only while their push is down: ──────┘
          messages, once a second    │              the page function reads new lines,
                                     │              at most once a second for all of them
                                     │
                                     └── page function writes the message ◀── owner or moderator sends

  friends (the link, not signed in): no part of this. The page function refuses them.
```

- **Game to web.** `mc-agent` reads the server log, keeps only whole lines it recognises, and writes
  each as a document. Line 201 is written together with the delete of line 1, so there are never
  more than 200.
- **Reading is a push.** The signed-in owner's or moderator's browser holds a live connection to
  Firestore (the Firebase SDK, vendored into the page) and gets each line as it is written: about
  a second from the game to the page.
- **Why only signed-in accounts.** Two reasons. The owner decided the chat is for the owner and
  moderators. And a token lets its holder ask Firestore directly, as often as they like, at up to
  200 reads a query, with nothing that can slow it down: rules can't count, and the page function
  isn't in the way. Everyone with the link is a friend, so giving friends tokens would have let
  the link alone run up the bill. Now only accounts the owner has named can hold one. The numbers
  are under [Cost](#cost).
- **Web to game.** The page function checks the sender, the linked name and the limits, then writes
  the message to a waiting list in the database. `mc-agent` asks for that list once a second while
  somebody is online (every 5 seconds when the server is empty), checks the message again, runs
  `tellraw`, and in one step adds the line to the feed and removes it from the waiting list.
- **The token.** The page function signs one (with its own service account, as it does for
  download links) only for a signed-in owner or moderator. It names one shared reader,
  `mc-chat-viewer`: no person, no e-mail address. It says until when it is good, **20 minutes** at
  most; the browser asks the page for a new one before then, and the page checks the role again
  each time.
- **What a token holder may do** is in [`firestore.rules`](../firestore.rules): read the pointer
  to the current session and that session's lines. No browser can write, or see the waiting list.
- **Fallback.** If the live connection can't be made or drops (Identity Platform not on, a
  network that blocks Google's addresses), the bar says it is reconnecting and the browser asks
  the page function instead (`GET /api/chat`, every 2 seconds). The function reads only the lines
  that are new, at most once a second, and gives every caller the same answer: one to three
  seconds behind. The same sign-in is needed. The browser keeps trying the live connection and
  goes back to it when it works.
- **Stopping.** When the server stops, the agent deletes the session. If it never gets the chance
  (a Spot preemption), the page function deletes it the next time it sees the VM is off, and
  Firestore itself deletes anything older than a day as a last resort.

**The one place on the VM that is not a push.** The VM asks for waiting web messages once a second
instead of being told. Firestore only pushes over gRPC or the browser SDK's own protocol, and
`mc-agent` is standard-library Python on purpose: nothing to install or update on the VM. The cost
is up to a second's delay for a web message, and 3,600 small reads an hour while people play
([Cost](#cost)). A real listener would mean shipping `grpcio` and Google's client library to the
VM (a pinned virtualenv built at boot, tens of MB, one more thing to patch), for a second nobody
will notice.

## What is stored, and where

| What | Where | For how long |
|---|---|---|
| The session's lines: time, kind, Minecraft name, text | Firestore `mc-chat` | until the server stops; at most 200; automatic delete after 24 h as a backstop |
| Web messages waiting for the game: linked name, text | Firestore `mc-chat` | about a second; automatic delete after 1 h as a backstop |
| Which Minecraft name belongs to which moderator; the off switch | `roles.json` in the state bucket, in the same document as the moderator list. Never on the VM (only an install from before the state bucket has them in the `mc-roles` metadata key, until the page moves them) | until the owner changes it |
| One shared sign-in user, `mc-chat-viewer` | Identity Platform | until deleted by hand |
| "A moderator sent a message" (who, not the text) | the page function's log | Google's log retention |

Not stored anywhere by this feature: e-mail addresses in the database, the game or other browsers;
IP addresses; anything from before the current session. The server's own log on the world disk
holds the chat as it always has.

## The security trade-off

**Until this feature, the VM had no credentials at all** ([decision 7](./DECISIONS.md#7-the-vm-has-no-service-account)).
A hostile mod or a compromised server could wreck the world and nothing else. With `web_chat = true`
the VM runs as a service account, `mc-vm-chat`.

**What that opens.** Anything running as root on the VM, and anything that can reach the VM's
metadata server, can get a token for that account. With it, it can read and write **this one
database**:

- put made-up lines in the feed (any name, any kind of line);
- read web messages waiting for the game, or delete them before they arrive;
- delete the chat.

**What it can't do.** Touch Compute Engine, storage, secrets or IAM, read logs, or sign anything (so
it can't make sign-in tokens). It can't reach any other database.

**What limits it.**

- Containers are kept away from the metadata server by firewall rules on the VM, so a mod has
  to break out of Docker first. One detail matters: on this image the VM's DNS resolver is the
  same address as the metadata server (`169.254.169.254`), and containers ask it directly. So the
  rule **lets DNS through (port 53, UDP and TCP) and drops everything else** a container sends to
  that address; the token is served on port 80, which is dropped. It is set in two places: the
  raw table's `PREROUTING` chain, which doesn't depend on Docker's own chains, and Docker's
  `DOCKER-USER` chain as a second layer.
- The startup script doesn't take the rules on trust. Before the server starts it runs a
  throwaway container and checks both things: a name resolves, and the metadata server does not
  answer. The name test runs on the Minecraft container's own Docker network when that network
  exists, since that is where the server's lookups really go. The rules go in on every boot, also with `web_chat` off (harmless there). If the VM has
  a service account and the metadata server still answers a container, the script does not start
  the Minecraft server.
- That block is IPv4, and IPv4 is the only way to the metadata server here: the VM's subnet
  (`vm.tf`) is IPv4-only, and Google's IPv6 metadata address exists only on subnets with IPv6
  turned on. If you ever give the subnet IPv6, the block needs an IPv6 twin first.
- All of this is written and unit-tested here, but has not yet been watched on a real VM
  ([checks](#checks-after-the-first-apply)).
- The VM's token is scoped to Firestore/Datastore only, whatever roles the account has.
- The account's one grant is five document permissions (`get`, `list`, `create`, `update`,
  `delete`), limited to the chat database by an IAM condition. No logging, no signing, no other role.
- Nobody trusts the database. Browsers show every line as plain text and check its kind and
  length again. The page function checks the linked name and the limits before it writes anything
  for the game, and the agent checks again before `tellraw`.
- Nothing in the database outlives the session.

So the worst a compromised VM gains is lying in, or emptying, a chat window that says "this came
from the server".

**The other new things, said plainly.**

- **Identity Platform is on for the project, for good.** With no sign-in provider enabled, nobody
  can create an account in it. What the rules accept is a token carrying the `mc_chat` claim,
  signed by a service account of this project. **Any service account in the project that is
  allowed to sign as itself could make one**, not just the page's. In this stack only the page's
  account has that permission (`signBlob` on itself); the VM's account doesn't. Don't hand that
  permission, or a key file, to another account in this project without counting it as chat
  access.
- **Everyone with a token is the same Identity Platform user.** All tokens sign in as
  `mc-chat-viewer`, so any holder could change or delete that user record through Google's
  sign-in API. Little comes of it: tokens already issued keep working, the next one the page
  signs makes the record again, and the rules look at the claim in the token, not at the record.
  Only the owner and moderators hold tokens.
- **A browser API key exists.** It is public by design: it is handed out with the token and not treated as a secret. It only
  says which project a request is for, and it is restricted to the two APIs the browser calls. It
  has no website restriction, because the page sends no `Referer` header and Google documents that
  restriction only in terms of that header; a key that silently refused every sign-in would be worse.
- **A removed moderator keeps a working token for up to 20 minutes.** Take a moderator off the
  list (or their sign-in is stolen and you sign them out) and a token already handed out reads
  until the time written in it. In that time it can also be used to run up reads
  ([Cost, worst case](#worst-case-a-token-is-misused)). The page function itself refuses them at
  their next request.
- **The page's service account may now act as `mc-vm-chat`.** Google requires that of anyone who
  sets metadata on a VM with a service account, and the page saves its settings that way. It
  gains nothing: it already has the same access to the database, and was already root on the VM
  ([decision 8](./DECISIONS.md#8-the-page-talks-to-the-vm-through-instance-metadata)).

**Cutting every token off at once.**

- Fastest without touching the VM: in `firestore.rules` change both `if viewer()` to `if false`
  and apply. New rules take a few minutes to arrive. Everybody then reads through the page
  function, which checks who they are on every request.
- Completely: `web_chat = false` and apply. The database, the key and the VM's account are
  deleted (and a running VM is stopped and started again to detach the account).

## Alternatives that were considered

| | New credentials | Game → web | Web → game | Why not |
|---|---|---|---|---|
| **(a) Metadata and guest attributes only**, polled, as the rest of the page works | none | 2–7 s | 3–8 s | No new risk at all, and the simplest. Turned down for the delay: a chat that lags several seconds each way doesn't feel like one |
| **(b) Firestore for browsers only**; the page function copies lines in and still reaches the VM through metadata | none on the VM | under a second once the function has the line, but the function only learns of it by polling guest attributes (2–7 s), and only while someone has the page open | 3–8 s | Keeps the VM without an identity, but only the last hop gets faster |
| **(c) Pub/Sub**, the VM subscribed | the VM needs a service account here too | browsers can't subscribe, so a relay is still needed | about a second | Same new risk as (d) with less gained |
| **(d) Firestore, written by the VM** (this design) | a VM account for one database | about 1 s, pushed (1–3 s on the fallback) | about a second | Chosen: the only one that is quick both ways. Its price is the trade-off above |

**Inside (d): who reads.** Three versions were on the table.

- *Friends read too, pushed like everyone, with limits on handing out tokens.* This is how it was
  first built. Reading followed `show_online_names_to_friends`, and the cost was to be bounded by
  limits on how often the page signs a token (per address and for the whole page), shorter tokens
  and a smaller first query. Turned down after review: none of that limits a token once it is
  held. One token is enough to query Firestore in a loop for as long as it lasts, and a new one
  is a request away for anyone with the link.
- *Friends read through the page function, only staff are pushed to.* One shared read a second
  is all friends could have caused. Built next, then dropped by the owner:
- *Nobody reads without signing in* (this design). The owner's decision: the chat is for the
  owner and moderators. It also takes the link out of the cost question entirely: somebody who
  only has the link can cause no Firestore read at all.

If the trade-off isn't worth it to you, leave `web_chat` off: nothing of (d) is created. (a) is
not built; it would be the one to build if the feature should exist without a VM identity.

## Cost

Small in ordinary use, but **assume it is billed**, and read the worst case. Google's pages
disagree about the free amounts: the Firestore quotas page says the free daily amounts (50,000
reads, 20,000 writes, 20,000 deletes, 1 GiB stored) apply to one database per project, the first
one created, which would be this one if the project has no other. The pricing page says named
databases never get them. Plan for the second.

List prices on the Firestore pricing page when this was written: **$0.03 per 100,000 reads, $0.09
per 100,000 writes, $0.01 per 100,000 deletes**. Locations differ a little; check
[the price list](https://cloud.google.com/firestore/pricing) for yours.

What reads and writes there are:

| | Count |
|---|---|
| The VM asking for waiting web messages | at least 1 read each time it asks, also when nothing is waiting: once a second with players online = about 3,600 an hour; every 5 s when empty = 720 an hour |
| An owner or moderator reading (pushed) | about 200 reads when the page opens (the current lines), then 1 for each new line, each |
| Owners and moderators on the fallback, **all of them together** | at most 1 read a second = 3,600 an hour, plus 1 for each new line, and only while somebody's push is down. It doesn't grow with how many they are or how often they ask: the page function reads once and shares the answer |
| A friend (the link, not signed in) | none. Refused before anything is read |
| A line of chat | 1 write, and 1 delete once there are more than 200 |
| A web message | 2 writes (the waiting message, then the line) and 1 delete |
| Stopping | up to about 200 deletes |
| Automatic (TTL) deletes | billed, never free; rare, because the agent cleans up |

### Ordinary use

**An evening**: 4 hours, 600 lines, the owner and 2 moderators reading, 30 web messages.

- Reads: 4 × 3,600 = 14,400 (the VM) + 3 × 200 = 600 (opening) + 3 × 600 = 1,800 (new lines) =
  **16,800** → 16,800 ÷ 100,000 × $0.03 = **$0.005**
- Writes: 600 + 30 × 2 = **660** → **$0.0006**
- Deletes: 400 (lines past 200) + 30 + 200 (stopping) = **630** → **$0.00006**

About **half a cent**, or nothing if the free amounts apply. Ten such evenings a month: five cents.

**The most that honest use can cost**: the server never stops, somebody is always online, and a
signed-in page is always open with its push down, so the fallback runs all day.

- Reads: 24 × 3,600 = 86,400 (the VM) + 24 × 3,600 = 86,400 (the fallback) = 172,800 a day →
  **$0.05 a day, about $1.60 a month**, plus the lines themselves.
- A flood of chat in the game adds $0.09 + $0.01 per 100,000 lines, plus one read per line for
  each owner or moderator reading. Web messages can't flood: 30 a minute for the whole page.

Somebody with only the link can't add to this: every chat request of theirs is refused before a
read. Hammering the page costs the page function's own time, which is the
[flood case in OPERATIONS.md](./OPERATIONS.md#cost).

### Worst case: a token is misused

**This one has no ceiling while it lasts.** Somebody holding a token (a signed-in moderator, or
whoever stole an owner's or moderator's sign-in) can skip the page and query Firestore directly.
Each query can read up to 200 documents, and nothing in the path can slow them down.

- 100 queries a second × 200 reads = 20,000 reads a second = 72,000,000 an hour →
  72,000,000 ÷ 100,000 × $0.03 = **about $20 an hour**. Faster is possible.
- One token lasts at most 20 minutes: about **$7 per token at that rate**. While the account is
  still a moderator it can keep getting new ones.

What stops it:

- **Remove the moderator** (Server settings › Roles, or `moderator_emails` and apply). No new
  token is signed, and the one they hold dies within 20 minutes. For a stolen sign-in of your own
  account, change `owner_emails` and apply.
- **[Cut every token off](#the-security-trade-off)**: the rules change or `web_chat = false`,
  both within minutes of the apply.
- **The budget lock is the backstop, and a slow one.** At 100% of `budget_amount` the page closes,
  so no more tokens are signed and the last one runs out within 20 minutes. But Google's billing
  figures arrive hours late, up to about a day
  ([Budget lock](./OPERATIONS.md#budget-lock)), so by then the bill can be well past the budget:
  hours at the rate above.

Nothing here watches Firestore's own counters. The console shows them (Firestore › the `mc-chat`
database › Usage) within minutes, long before billing does; look there if you suspect misuse.
A Terraform budget alert for Firestore alone was left out: it would arrive as late as the main
budget does.

Only people you named can do this; somebody with just the link holds no token
([How it works](#how-it-works)). It is the reason to give the moderator role only to people you
trust with your bill, as with everything else a moderator can do.

### The rest

Storage is a few hundred small documents: nothing. Identity Platform bills by monthly active user
and is free up to 50,000; the chat uses **one** shared user. The API key and the service account
cost nothing. All of it counts toward the stack's [budget](./OPERATIONS.md#budget-lock).

## Checks after the first apply

The Terraform here is validated and the rules, the IAM condition and the startup script are
checked as text and by unit tests. **None of it has run in a real project.** After the first apply
with `web_chat = true`, with the server started and somebody in the game:

1. **Players can join, and the chat works.** A line said in the game shows on the owner's page
   within a second or two, and a message sent from the page shows in the game.
2. **Push is really on for the owner.** The bar doesn't say reconnecting. (If it does: Identity
   Platform, or the rules haven't arrived yet; wait five minutes.)
3. **A friend gets no chat.** Open the link in a private window, not signed in. The bottom window
   is titled ONLINE, shows no chat line and no unread count, and says the chat is for the owner
   and moderators. The browser's network tab has **no** request to `firestore.googleapis.com` or
   `identitytoolkit.googleapis.com`. With the friend's key, `GET /api/chat` and
   `GET /api/chat/token` both answer 403.
4. **The rules refuse what they should.** In the signed-in owner's browser console, or with the
   Firestore REST API and the ID token the browser got: reading `sessions/<sid>/out` is refused;
   writing any document is refused; reading `sessions/<sid>/lines` works. Without a token,
   everything is refused.
5. **The token runs out.** A token older than 20 minutes is refused by the rules (take one, wait,
   try the read from check 4 again).
6. **The IAM condition holds.** On the VM (`ssh_cmd`), get the account's token from the metadata
   server and, with `curl`: listing documents in `mc-chat` works; the same call against
   `(default)` or any other database name answers 403; a Compute or Cloud Storage call answers
   403 (wrong scope).
7. **Containers still have DNS.** On the VM:
   `sudo docker exec mc getent hosts sessionserver.mojang.com` prints an address.
8. **Containers can't reach the metadata server.** On the VM:
   `sudo docker exec mc curl -m3 http://169.254.169.254/` fails (a timeout, not a page). Without
   curl in the image: `sudo docker exec mc bash -c 'exec 3<>/dev/tcp/169.254.169.254/80'` fails
   the same way. `sudo cat /var/log/mc-startup.log` says what the startup script's own test found.
9. **The page can still act on the VM.** Save a setting (add and remove a player), stop and start
   from the page, and, when convenient, run a restore. All three act on a VM that now has a
   service account; the page was given what Google documents it needs for setting metadata
   (`chat.tf`), and the others are believed to need nothing more.
10. **Stopping clears it.** Stop the server; the `mc-chat` database in the console has no lines
    left.

If any of 3 to 8 fails, set `web_chat = false` and apply until it is understood. Checks 7 and 8
are worth running once with `web_chat` off too: the block is installed on every boot.

## Troubleshooting

- **The bar says it is reconnecting.** The live connection failed and the page is on its
  fallback, asking the page function every 2 seconds (it still works, a second or two slower). Usual causes: Identity Platform was never turned
  on ([step 1](#turning-it-on)); the rules were deployed in the last few minutes; the reader's
  network or an ad blocker stops `firestore.googleapis.com` or `identitytoolkit.googleapis.com`.
  The browser's console shows which request failed.
- **No chat in the bar.** `./scripts/tf.sh output web_chat` should say `on`, and you have to be
  signed in as the owner or a moderator. Anyone else sees only ONLINE, by design.
- **Lines don't appear, or web messages don't reach the game.** The agent only starts relaying on
  a boot after the apply: stop and start the server. Then `journalctl -u mc-agent` on the VM.
  A working relay logs `chat: N lines relayed`. A line the agent did not show is logged with the
  reason and never its text: the player isn't on the allowlist, there is no chat session yet, or
  more than 20 System lines came in a minute.
  The agent reads the game's own log lines, and their wording changes between Minecraft versions:
  26.x writes join, leave, death and advancement lines as `System chat: <name> joined the game`,
  which the agent accepts; if a later version changes a line again, chat itself still shows (a
  player whose join was missed is counted in at their first line) and the journal says so.
- **Messages sit at "sending…".** They are waiting their turn in the browser: one goes out every
  2 seconds, 10 a minute for an account, 30 a minute for the whole page. With 5 waiting the bar
  takes no more until one has gone.
- **A message says NOT SENT.** It didn't come back in the feed within 30 seconds: the server
  stopped, or the VM didn't pick it up within the 12 seconds it accepts a message for. It won't
  arrive late; send it again.
- **Players can't join, or the server won't start, after an update.** See
  `sudo cat /var/log/mc-startup.log` on the VM: the startup script tests that containers have DNS
  and can't reach the metadata server, and with `web_chat` on it refuses to start the server if
  the metadata server answers a container.
- **"You can't send" for a moderator.** No Minecraft name is linked (owner: Server settings ›
  Roles), the name was taken off the allowlist, or the owner's switch is off. The bar says which.
- **Saving a setting fails right after turning the feature on.** The page's new permission on the
  VM's account can take a minute to arrive. Try again; if it keeps failing, check that the apply
  finished.
- **The apply fails on the database with "already exists" or a name error** just after turning the
  feature off: Firestore keeps a deleted database's name for about five minutes. Apply again.

## Turning it off

`web_chat = false`, then `./scripts/tf.sh apply` (again: a running VM is stopped and started, to
take its service account away). Deleted: the database with everything in it, the rules, the API
key, the VM's service account and the two roles. The VM has no identity again.

What stays:

- **Identity Platform stays on.** It can't be turned off. It holds one user, `mc-chat-viewer`,
  which you can delete in the console (Identity Platform › Users). With no provider enabled and no
  rules or database left, it does nothing.
- The four APIs stay enabled, like every API this stack turns on. They cost nothing unused.
- The two custom role IDs stay reserved by Google for a while (7 to 37 days). Turning the feature
  on again inside that time is fine: Terraform brings them back.
- Linked Minecraft names stay in `roles.json` with the moderator list, unused.
