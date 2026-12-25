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
outside it.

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
VM has no service account to escalate further, and the budget is the backstop.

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
