# Design decisions

Why the stack is the way it is: what was chosen, what was turned down, and what it costs. The
detail behind each one is in [ARCHITECTURE.md](./ARCHITECTURE.md); this page only keeps the reasons.

One file with numbered entries rather than an ADR folder: there are fewer than twenty decisions,
each a few lines long, and they are easier to read side by side. Add a new decision at the end with
the next number. Never renumber, so that links stay stable.

---

## 1. Off by default: an on-demand Spot VM with an ephemeral IP

**Decision.** The server is a GCE Spot VM that is off most of the time. Friends start it from a
link, and it powers itself off about 15 minutes after the last player leaves.

**Rejected.** The previous version ran all the time on a reserved static IP
([UPGRADING.md](./UPGRADING.md#upgrading-from-the-previous-always-on-static-ip-version)).

**Trade-offs.** It costs about $3–4 a month at 40 hours of play
([Cost](./OPERATIONS.md#cost)). In return:
- The IP changes at every start. The optional DuckDNS name covers this.
- A cold start takes 2–5 minutes.
- Spot can be preempted. The world is saved on every power-off, and when Spot capacity runs out
  the page falls back to a standard VM for that session.
- Auto-off has several independent stops so that it never loops and never powers off early
  ([Auto-off in detail](./ARCHITECTURE.md#auto-off-in-detail)).

## 2. A dedicated personal project, and Terraform only through `scripts/tf.sh`

**Decision.** The stack lives in its own project. Terraform gets a short-lived token from a
separate `personal` gcloud configuration and never reads application-default credentials. Three
guards keep it off any other project: the wrapper, the required `google_access_token` variable,
and the `expected_project_number` postcondition.

**Rejected.** ADC with `gcloud auth application-default login`. It would mix the personal account
with any work account on the same machine.

**Trade-offs.** Every command goes through the wrapper. Commands that only touch state still reach
the backend with ambient ADC
([Credentials](./CONFIGURATION.md#1-credentials-a-separate-personal-gcloud-configuration)).

## 3. One link for everybody; Google sign-in decides the role

**Decision.** There is one secret start link. Signing in with an account in `owner_emails` or
`moderator_emails` makes someone the owner or a moderator. Everyone else is a friend.

**Rejected.**
- A separate owner link or owner key. That was the old design, now removed
  ([UPGRADING.md](./UPGRADING.md#upgrading-to-one-link)).
- A break-glass key. It would be a permanent way to become the owner that skips 2-Step
  Verification.

**Trade-offs.**
- No owner secret exists to leak, forward or lose, and taking a role away is one line in tfvars.
- The owner role is exactly as safe as the Google accounts in `owner_emails`, so those accounts
  need 2-Step Verification. Every friend has the link.

## 4. Sign-in is a plain redirect, not a Google script or pop-up

**Decision.** Sign-in uses OpenID Connect with `response_mode=form_post` to `/signin`. Nothing
from Google is ever loaded into the page.

**Rejected.** The pop-up / JavaScript sign-in used earlier. It depends on pop-ups, third-party
cookies and a browser's tracking protection, and it needs Google's sources in the CSP.

**Trade-offs.**
- The CSP stays same-origin only.
- The OAuth client needs a redirect URI for each address the page uses.
- The key has to wait in the tab's `sessionStorage` while the browser is at Google.

## 5. One `__session` cookie instead of two `__Host-` cookies

**Decision.** One cookie named `__session` holds the sign-in attempt and, afterwards, the
ID token.

**Why.** Firebase Hosting passes no other cookie on to Cloud Run.

**Trade-offs.** The cookie loses the `__Host-` prefix guarantee. The same attributes are still
set, and the public suffix list plus HSTS preload on `.app` cover what the prefix guarded against
([Security model](./ARCHITECTURE.md#security-model)).

## 6. Firebase Hosting only as a pass-through for a shorter address

**Decision.** The optional `<name>.web.app` address is a Hosting site that holds no files and
forwards every request to the same Cloud Run service.

**Rejected.** Serving any files from Hosting, or managing the Firebase project in Terraform.

**Trade-offs.**
- Hosting cuts requests off after 60 seconds.
- Sign-in and browser storage are kept separately for each address.
- The page has to check `X-Forwarded-Host` against its own addresses
  ([A shorter address](./CONFIGURATION.md#a-shorter-address-optional-firebase-hosting)).

## 7. The VM has no service account

**Decision.** The game VM has no Google identity. Everything that needs an API call happens
outside it. (One narrow, optional exception was made later: [18](#18-web-chat-the-vm-gets-one-narrow-identity).)

**Consequences.**
- The page reads the VM's guest attributes for progress, stats and the log tail.
- The backup function polls the VM every 5 minutes, because the VM can't call anything itself.
- Session logs are copied to the bucket by the backup function, not written there by the VM.
- The page's own warnings and errors stay in memory. Reading them from Cloud Logging would need a
  project-level role, so that was left out.

**Rejected.** Giving the VM a service account just for logs or backups. That would weaken the one
boundary that a compromised server or mod can't cross
([Backups](./ARCHITECTURE.md#backups), [Security model](./ARCHITECTURE.md#security-model)).

## 8. The page talks to the VM through instance metadata; the settings are recorded in Cloud Storage

**Decision.**
- Metadata is the transport, not the record. The record of the owner's settings is
  `settings.json` in a versioned state bucket, written with a generation check; moderators are in
  `roles.json` there and never reach the VM.
- World and player settings go to the VM as a copy of the record, as JSON in the `mc-config`
  metadata key. The page pushes it after every change, on status checks when it differs, and
  before every start.
- `mc-agent` on the VM validates that JSON again and runs only fixed commands, without a shell.
- The agent reports back through guest attributes.

**Why the record is off the VM.** Replacing the VM wipes its metadata. With metadata as the only
copy, a replacement lost the world list and fell back to the tfvars allowlist, letting removed
players back in. A bucket survives the VM, a zone move and a disk restore, keeps versions for
rollback, and costs nothing at this size. Firestore was rejected: a new dependency and no need for
its transactions with one writer and one small document.

**Trade-offs.** `setMetadata` can change `startup-script`, so the page's service account is in
effect root on the VM. Treat the page's identity, its source and Terraform state as VM admin. The
VM has no service account to escalate further (with web chat, [18](#18-web-chat-the-vm-gets-one-narrow-identity):
one that reaches only the chat database, which the page reaches anyway), and the budget is the
backstop.

## 9. The start page owns the allowlist and operators after the first apply

**Decision.** `whitelist` and `ops` in tfvars only seed the server. After that the page manages
the allowlist and operators (in the settings record, decision 8), and Terraform ignores `mc-config`.
The seeds are read only to make the record when there is none, never again after a VM replacement.

**Why.** Changes apply live, with no apply needed.

**Trade-offs.** Editing `whitelist` later doesn't change a server whose settings were saved on the
page ([UPGRADING.md](./UPGRADING.md#upgrading-to-the-title-screen-start-page)).

## 10. Backups: whole-disk snapshots, taken only when the world changed

**Decision.** The backup function snapshots the whole world disk when the agent's change marker
has moved. The marker records players seen, joins, and world switches, creates or deletes. Old
snapshots are pruned on an hours / days / weeks schedule.

**Rejected.**
- The fixed daily snapshot schedule. It took snapshots whether or not anything changed, and it is
  now off by default.
- Watching `level.dat`. The server rewrites it at every autosave.

**Trade-offs.**
- Snapshots taken while the server runs are crash-consistent, at most one autosave behind.
- A restore replaces every world at once.
- If the VM is preempted within 5 minutes of a session's first change, that session's shutdown
  backup is missed ([Backups](./ARCHITECTURE.md#backups)).

## 11. Permissions live in one table, checked on the server

**Decision.** `caller_role` decides who the caller is, and `PERMS` says what each role may do. A
permission that isn't in the table is refused for everyone. The page only hides what a role can't
do; the server refuses it regardless. A test checks every route against every role.

**Why.** There is one place to review, and the check fails closed.

## 12. Rate limits: one firm limit, one soft limit

**Decision.**
- Friends get one start per 5 minutes, based on the VM's own `lastStartTimestamp`. This holds
  across cold starts.
- There is also a cap of 4 starts an hour, kept in memory.

**Trade-offs.** The hourly cap resets whenever the function scales to zero. Starting a server that
is already running does nothing, so the worst case is someone keeping the server on until the
budget stops it.

## 13. The budget lock closes the page to everyone, owner included

**Decision.** At 100% of `budget_amount` the budget function does three things:
- stops the VM;
- removes the `allUsers` invoker, so the page itself stops costing anything;
- labels the VM.

**Trade-offs.**
- The owner is locked out of the page too. The gcloud `start_cmd` still works.
- The budget is measured after credits, so it does not fire while credits cover the spend.
- Notifications can lag by up to about a day
  ([Budget lock](./OPERATIONS.md#budget-lock), [Cost](./OPERATIONS.md#cost)).

## 14. Supply chain: pin what we ship, let Google patch the runtime

**Decision.**
- The game image is pinned by tag and digest.
- Python dependencies are exact versions with hashes.
- CI actions are pinned by commit.

**Rejected.** Freezing the Google-managed Python runtime base image. It would stop receiving
security fixes.

## 15. Minecraft exposure: status ping on, everything else off

**Decision.**
- The allowlist and online mode are enforced, after `extra_env`, so it can't turn them off.
- `hide-online-players` is on, query is off, and RCON stays inside the container.
- `mc_port` can be moved off 25565.

**Trade-offs.** The status ping stays on, because autostop counts players through it. With
`enable-status=false` the server would never stop by itself.

## 16. The DuckDNS token never passes through Terraform

**Decision.** Terraform creates an empty Secret Manager secret. The owner adds the token by hand
at a silent prompt.

**Why.** The token never ends up in tfvars, state, shell history or the repo. DuckDNS takes it
only in a URL, so the page never logs that URL
([Fixed server name](./CONFIGURATION.md#fixed-server-name-optional-duckdns)).

## 17. No Mojang assets

**Decision.**
- The page's lettering, buttons, scene, dogs and icons are our own, drawn in code or generated
  by scripts in `scripts/`.
- The block textures are Pixel Perfection (CC BY-SA 4.0), served with their licence.
- No Mojang pixels are in the repo. Players' skins are fetched live through the page's skin
  proxy. Mojang's default skins appear only as hashes in `functions/default_skins.sha256`, so
  that the page can recognise them and draw its own character instead.

**Why.** It keeps the repo freely distributable ([Credits](./START-PAGE.md#credits)).

## 18. Web chat: the VM gets one narrow identity

**Decision.** The optional web chat (`web_chat`, off by default) keeps the session's chat in a
small Firestore database. The VM writes to it with its own service account, and the page function
writes the messages going into the game. **Only the signed-in owner and moderators read it: from
the database directly, pushed each line (about 1 s), or through the page function while that
connection is down (1–3 s). Friends on the shared link get no chat at all.**

Sending is limited on the server (one message every 2 seconds and 10 a minute an account, 30 a
minute for the page; the VM caps at 40 a minute as a backstop). The browser queues up to 5
messages and sends them at that rate instead of making the sender wait; the server's limits don't
rely on it. Each message carries an id the page function and the VM both remember, so a retry
after a lost reply isn't said twice.

**What it gives up.** [Decision 7](#7-the-vm-has-no-service-account). With the feature on,
anything running as root on the VM, or able to reach its metadata server, can get a token that
reads and writes that one database: forge lines, read or drop waiting web messages, delete the
chat. It can't touch Compute, storage, secrets or IAM, and can't sign anything.

**What holds it in.**
- The token's scope is Firestore only; the account's one grant is five document permissions with
  an IAM condition naming the database.
- Containers can't reach the metadata server: everything they send to its address is dropped
  except DNS, which lives at the same address. The startup script tests both from a container
  and won't start the server on a VM with a service account if the metadata server answers.
- Every reader of the database treats it as untrusted: plain text in browsers, the name and
  limits checked by the page before a write, and by the agent again before `tellraw`.
- Nothing is kept past the session.

**Also new, and accepted.**
- Identity Platform is on for the project and can't be turned off.
- A public browser API key exists.
- A removed moderator's token works for up to 20 minutes more, and while it works it can be used
  to read Firestore without limit: about $20 an hour at 100 queries a second. The budget lock is
  the backstop, hours late ([WEB-CHAT.md](./WEB-CHAT.md#worst-case-a-token-is-misused)).
- Every token signs in as one shared user, which any holder could change or delete; nothing
  depends on that record.
- The rules accept a token signed by any service account of the project that can sign as itself.
  Only the page's can.
- The page's account may act as the VM's account (required to keep setting metadata).
- The owner can link a moderator to any allowlisted name, not only their own player.
- A mod on the server can fake any line of the feed, as it can fake a waypoint command.
- The feed began as chat, joins, leaves, deaths and advancements only, by the owner's rule. The
  owner later widened it: what the server announces and what commands answer (`/say`, `/me`,
  operator command feedback) is shown too, as "System" and never under a player's name. That
  can include what an operator typed in a command. Still left out: the agent's own rcon
  housekeeping, errors and warnings, addresses. An announcement worded like a join or a death
  of an allowlisted player still reads as that event on Minecraft 26.
- None of it has run in a real project yet: the rules, the IAM condition and the metadata block
  are tested as text ([checks](./WEB-CHAT.md#checks-after-the-first-apply)).

**Rejected.**
- *(a) Metadata and guest attributes only.* No new credentials, but 2–7 s from game to web and
  3–8 s from web to game.
- *(b) Firestore for browsers only, the page relaying to and from the VM.* No VM credentials, but
  only the last hop gets faster: still 3–8 s into the game.
- *(c) Pub/Sub with the VM subscribed.* The VM needs credentials here as well, and browsers can't
  subscribe.
- *Push for friends too, bounded by limits on signing tokens* (per address and page-wide limits,
  shorter tokens, a smaller first query). This was the first build. A limit on signing doesn't
  limit a token already held: with one, anyone who has the link could query Firestore in a loop,
  200 reads a query, with nothing in the way.
- *Friends reading through the page function* (one shared read a second, following
  `show_online_names_to_friends`). Built second, and bounded. Considered and dropped by the
  owner: the chat is for the owner and moderators. That also removes the link's cost exposure
  entirely, since somebody who only has the link can cause no Firestore read.
- *Dropping everything containers send to the metadata address.* It is also the VM's DNS
  resolver, so the game server would have lost DNS.
- *Managing Identity Platform in Terraform.* It can't be deleted, so a flag would pretend to
  remove it; it is one console step instead, like adding Firebase ([6](#6-firebase-hosting-only-as-a-pass-through-for-a-shorter-address)).
- *A website restriction on the API key.* The page sends no `Referer`, and whether the restriction
  then lets the requests through isn't documented. The key is restricted to two APIs only.
- *A gRPC listener on the VM.* The agent asks for waiting web messages once a second instead, to
  stay standard-library Python. Cost: up to a second's delay and 3,600 small reads an hour.

**Trade-offs.** Turning the feature on or off stops and starts a running VM. Friends don't see
the chat. Firestore's free quota may not apply to a named database, so assume a few cents a month
in ordinary use
([WEB-CHAT.md](./WEB-CHAT.md#cost)).

## 19. The agent and the map renderer are metadata values of their own

**Decision.** The startup script no longer carries the agent and the map renderer. Each is a VM
metadata value of its own (`mc-agent-py` and `mc-map-py`), gzipped and base64-encoded. The startup
script fetches them from the metadata server at boot and checks each against a sha256 that it
carries. One metadata value holds at most 256 KiB, and the script had grown to 236 KB. Now the
largest value is about 76 KB, and everything Terraform writes comes to about 130 KB of the 512 KiB
allowed in all.

**Why a check, and what happens when it fails.** The sha256 is the file's own hash, written into
the startup script by the same apply that writes the pieces. So a value that is missing, cut short,
not gzip, or from another apply is refused. If the agent is refused, the boot stops before the
server starts: the old copy is removed and a running server container is stopped, so there is no
stale or partial agent. One clear `ERROR` line goes to `/var/log/mc-startup.log`, and auto-off
powers the VM off within 30 minutes. If the map renderer is refused, the boot goes on without a map,
as before.

**Rejected.**
- *A Cloud Storage object read with the VM's service account.* The VM has a service account only
  when `web_chat` is on ([decision 7](#7-the-vm-has-no-service-account)). This would give it one
  always, or need a second path.
- *Gzipping the whole startup script, or only the agent inside it.* That buys about a factor of 3
  once, and every feature would still compete for one value. Separate keys give each part its own
  256 KiB.
- *Keeping the agent as plain text in its key.* That would be 186 KB of 256 KiB, the same squeeze a
  little later. You can still read it on the VM, at `/usr/local/sbin/mc-agent`.

**Trade-offs.** `mc-agent-py` can be read and changed by the same people who can read and change
`startup-script` (`compute.instances.get` and `setMetadata`), so nobody gains anything new. The page
never writes either key. Terraform stops a plan, not an apply, if a value is over 262,144 bytes or
everything it writes is over 393,216 bytes. The rest is left for the keys the page writes. A test
gives warning sooner, at 200,000 and 300,000.
