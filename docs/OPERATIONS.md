# Operations (runbook)

Running the server day to day. Setup is in [the README](../README.md) and [CONFIGURATION.md](./CONFIGURATION.md); how the pieces work is in [ARCHITECTURE.md](./ARCHITECTURE.md).

## Day-to-day

| Task | How |
|---|---|
| **Start** | the start link |
| **Stop now** | signed in as owner or moderator › Stop. Otherwise just leave it: it powers off by itself |
| Current address | the start page, or `$(./scripts/tf.sh output -raw address_cmd)` |
| **Add a friend** | Server settings › Players › add their username, then send them the start link. Applies immediately if the server is running, and at every start |
| **Make someone an operator** | Server settings › Players › **OP** |
| **New world / switch / delete** | Server settings › Worlds or New world. Deleting needs the name typed again; the disk is backed up first, so a restore can bring a world back |
| **Mark a place for the map** | in game: `!save [name] [+option…]`, `!home [name]`, `!wp <name> +option…`, `!unsave <name>`, `!waypoints` (see [Waypoints](#waypoints)) |
| **Chat from the page** | signed in as owner or moderator: the bar at the bottom, if `web_chat` is on ([WEB-CHAT.md](./WEB-CHAT.md)). A moderator can send once the owner has given them a Minecraft name in Server settings › Roles |
| **Back up now / restore / download the world** | Server settings › Backups. In game, an operator can type `!backup` in chat |
| **Add a mod** | start the server. `gcloud compute scp --tunnel-through-iap --zone us-west1-a --configuration personal mod.jar minecraft-server-instance:/tmp`, then on the VM: `sudo mv /tmp/*.jar /mnt/world/mods/ && sudo docker restart mc`. Friends need the same mods (and Forge version) in their client |
| Shell on the VM | `$(./scripts/tf.sh output -raw ssh_cmd)` |
| Server console (`/say`, `/time`, …) | on the VM: `sudo docker exec -it mc rcon-cli`. Use the start page for the allowlist and ops: it is what the server reloads at each start |
| Settings agent log | on the VM: `journalctl -u mc-agent` (world switches, player changes, deletions) |
| Change version, memory or settings | edit `terraform.tfvars`, run `./scripts/tf.sh apply`, then start the VM again (the startup script reruns on boot) |
| Upgrade the server image | pick a newer dated tag (e.g. `2027.1.0-java17`) and its digest from Docker Hub, set `mc_image = "itzg/minecraft-server:TAG@sha256:DIGEST"`, then apply and start. Snapshot first |
| Snapshot from the CLI | `gcloud compute disks snapshot minecraft-world --zone us-west1-a --configuration personal` (not listed on the page and never pruned: only `mc-world-*` snapshots labelled `mc-backup=world` are) |
| Rotate the start link | `./scripts/tf.sh apply -replace=random_password.start_token`, then share the new link. The page rolls out a new revision with the new secret version, and the old link stops working |
| Always use standard VMs | `spot = false` in tfvars, then apply. The page applies it on the next start |
| Remove the VM, keep the world | `./scripts/tf.sh destroy -target=google_compute_instance.minecraft_server_instance` |
| Sign everybody out of the page | `$(./scripts/tf.sh output -raw session_key_cmd)`: a new session key ([Signing in and out](#signing-in-and-out)) |
| Delete everything | snapshot first, remove `prevent_destroy` from `google_compute_disk.world`, then `./scripts/tf.sh destroy`. Custom IAM role IDs stay reserved for about 7–37 days after deletion |

## Map settings

Every setting of the world map is in **Server settings › Map**, which only the owner sees. The map
itself shows no setting.

- **This world.** Pick a world in the dropdown (it starts on the current one).
  - **Allow spoilers on the map**, off for every new world. Turning it on asks first ("Give
    everyone this world's seed?"), because a seed that has been given out cannot be taken back.
    Each world has its own switch. While it is on, the server reads that world's seed at the
    next map update and anyone with the link can ask the page for it; the line under the switch
    says "Predictions appear after the next map update." until the seed has arrived. From then
    on everyone's World map has a **Predicted** group for that world (biomes, structures,
    strongholds, slime chunks; nothing ticked until they tick it), and **Show this world's
    seed** in it. Predictions follow vanilla rules: a mod that changes world generation makes
    them wrong. While the setting is off the seed is not read at all and the group does not
    exist. Switching it off deletes the stored seed at once, stops it being given out and takes
    the group away (within a minute for a map that is open); it cannot take back a seed someone
    already has.
  - **WAYPOINT PRESETS...** opens that world's presets (see [Waypoints](#waypoints)).
- **All worlds.** **Show player positions to friends**: whether friends see where online players
  are. The owner and moderators always do. It also needs `show_online_names_to_friends`; with that
  off, the line under the switch says friends see no players either way. `show_positions_to_friends`
  in `terraform.tfvars` only decides this until you first press the switch; after that the page's
  setting is the one used.

A change is saved at once and needs no restart. If the settings were changed somewhere else at the
same moment, the page says so and changes nothing: look and press again.

## Waypoints

A waypoint is a named place somebody chose to mark for the world map. Each world has its own: a new
world starts with none, and switching worlds switches the list. Every waypoint has an **icon** (one
of 14) and a **display** (normal or prominent); the two are independent.

**In the game**, a player on the page's allowlist types one of these in chat:

| Chat | What happens |
|---|---|
| `!save [name] [+option…]` | marks where you stand, in the dimension you are in (Overworld, Nether or End). Without a name it is called after you ("mossy_fox's pin"), or what the preset says |
| `!home [name] [+option…]` | the same as `!save` with `+home` put first |
| `!wp <name> +option…` | changes the icon or the display of one of your own |
| `!wp <name> = <new name> [+option…]` | renames one of your own (options may come too); it keeps its icon and display unless an option changes them |
| `!wp <name>` | says which icon it has and how it is shown |
| `!wp` | lists the options this world has |
| `!unsave <name>` | removes one of your own |
| `!waypoints` | lists yours, each with its icon in brackets, and how many the world has |

**Options.** An option is `+` and a word, anywhere in the line. A word can be:

- a **preset** of this world (`+home`, `+base`, …; see below): it sets the icon and the display,
  and names the waypoint if you typed no name;
- an **icon's name**: `pin`, `home`, `base`, `portal`, `farm`, `mine`, `village`, `loot`, `star`,
  `heart`, `skull`, `tree`, `fish`, `gem`. It sets the icon only. If a preset has the same word,
  the preset is used. With no name typed the waypoint is called after you and the icon ("mossy_fox's fish");
- `+big` (prominent) or `+normal`: the display.

Later options win over earlier ones. Capitals in an option don't count. With an option the world
doesn't have, nothing is saved or changed, and the answer lists the valid ones.

| mossy_fox types | What it makes |
|---|---|
| `!save` | "mossy_fox's pin": pin icon, normal |
| `!save Nether hub` | "Nether hub": pin icon, normal |
| `!save +home` | "mossy_fox's home": home icon, prominent |
| `!save +home Cozy cabin` | "Cozy cabin": home icon, prominent (the preset gives the look, what you typed the name; the same for every preset) |
| `!home` | the same; with one saved that way already, "mossy_fox's home 2" |
| `!save Beach house +home` | "Beach house": home icon, prominent |
| `!save Nether hub +portal +big` | "Nether hub": portal icon, prominent |
| `!save Guest hut +home +normal` | "Guest hut": home icon, normal |
| `!save Pond +fish` | "Pond": fish icon, normal |
| `!wp Beach house +normal` | "Beach house" keeps its icon and is shown normal |
| `!wp Wheat +mine +big` | "Wheat" gets the mine icon and is shown prominent |
| `!wp mossy_fox's home = Cozy cabin` | the home is now called "Cozy cabin", still home icon, prominent |
| `!save Dock +boat` | nothing saved: "Not saved. There is no +boat." and the list of options |

- Everyone sees the line you typed (it is ordinary chat); the yellow `[Map]` answer goes to you alone.
- A name is 1 to 24 letters, numbers, spaces, `-`, `_` or `'`. Anything else is refused, not
  repaired. A name can't contain `+`, so nothing needs quotes.
- You can't have two with the same name (capitals don't count). A waypoint saved without a name
  gets a number instead when the name is taken: "home 2", "home 3". Several homes are fine.
- In `!wp` and `!unsave`, capitals in the name don't count, and a waypoint saved without a name
  answers to its plain name or the one shown: `!unsave home` and `!unsave mossy_fox's home` are the same.
- In `!wp`, a preset sets both the icon and the display, as it does in `!save`; it never renames.
  Only `= <new name>` renames, to a name you don't already use. A name can't contain `=`, so the
  first `=` splits the old name from the new.
- One command every 5 seconds a player; faster ones are dropped without an answer.
- The commands work on vanilla and Forge servers only (`mc_type`). On Paper and Fabric the server
  writes chat to its log in another shape, which is deliberately not accepted: the commands
  quietly do nothing there.
- Only players added on the page (Server settings › Players) are heard. Someone allowed only with
  `/whitelist add` in the console gets no answer until they are added on the page.

**Presets.** A preset is a word of the world. It fills in the icon and the display when a waypoint
is made, and the name if none was typed. A waypoint does not remember its preset. Every world
starts with these seven:

| Word | Icon | Display | Name when none is typed |
|---|---|---|---|
| `+home` | home | prominent | the player's name and "home": mossy_fox's home |
| `+base` | base | normal | base |
| `+portal` | portal | normal | portal |
| `+farm` | farm | normal | farm |
| `+mine` | mine | normal | mine |
| `+village` | village | normal | village |
| `+loot` | loot | normal | loot |

The owner changes them for each world in Server settings › Map: pick the world under This world,
then **WAYPOINT PRESETS...**. A word is 1 to 12 small letters or numbers, not `big` or `normal`, and no
word twice. A name is 1 to 20 of the characters a waypoint's name may have, and may start with
`{player}'s`, which stands for whoever saves it. A world has at most 12 presets and may have none
(players can still use any icon's name). **THE STARTING SEVEN** puts the list above back. Saving
needs no restart, and editing or removing a preset changes no waypoint that exists.

**On the page**, everyone with the link sees the waypoints of the current world, with one
exception: while `show_online_names_to_friends` is off, a friend is sent no waypoint with the home
icon, whoever made it and whatever it is called (a home says where somebody lives). A player who
wants a place seen by everyone picks another icon. Who saved a waypoint in the game is shown to
friends only if `show_online_names_to_friends` is on (the same setting as the list of who is
online); the owner and moderators always see it. While it is off, a waypoint saved without a name
reaches a friend as its plain name ("pin", "fish") without the player's name. A name a player
typed is always shown as typed, so someone who types their own name into it shows it. Friends only
read.

The signed-in owner and moderators can also drop a pin, rename any waypoint or change its icon
and display from its card on the map, and remove any waypoint (a rude name is the obvious case), up to 10 tries a minute per account. A
pin is shown with its maker's Minecraft name: the owner's is `owner_minecraft_name` (so every pin
of theirs, older ones too, follows that setting), and a moderator's is the name linked to their
account in Server settings › Roles *now*: the pin keeps which moderator dropped it (a hash of the
account, never the address) and the name is looked up each time the list is shown, so a new link
renames their old pins and a moderator who is removed or unlinked goes back to "a moderator". With
no name linked (or for a pin dropped before makers were kept) it says "the owner" or "a moderator",
and friends who may not see player names (`show_online_names_to_friends = false`) always get those
words.

Rolling the page back past this: the pin rows in `maps/<world>/waypoints-page.json` keep the 10
fields every earlier version reads; who dropped a moderator's pin is in a separate `makers` entry
that earlier versions ignore (their pins show "a moderator" again, and the next change they save
drops `makers`). One exception: for a few hours (PR #67) a moderator's pin was written with an 11th
field (their name), which versions before #67 skip, and their next save would delete that pin.
This version reads those rows and rewrites them as 10 fields with the next pin change in that world,
so before rolling back further than #67, make any pin change (add or remove one) in each world first. There is no linking of a browser to a player: a friend on the page is not signed in, so
the page cannot know which waypoints are theirs. That is why the maker changes their own in the
game with `!wp`. Nobody can rename or move a waypoint: remove it and save it again.

On the **world map** (WORLD MAP on the title screen) the Waypoints layer is on to begin with. How
a waypoint is drawn depends on its display and on the zoom:

| Zoom | Normal | Prominent |
|---|---|---|
| Far out (more than 1 block a pixel) | a dot | a large icon and its name |
| 1 block a pixel | an icon | a large icon and its name |
| Closer | an icon and its name | a large icon and its name |

An icon is its picture in a dark box with a one-pixel frame in its maker's colour and a dark
edge around that, so it reads on any land; the Layers lists, the card and the preset editor draw
it the same way. A normal one you point at or
pick shows its icon and name at any zoom. On a phone a prominent icon is the size of a normal
one; it still keeps its name.

Nothing on the map is drawn over anything else. This counts every marker: waypoints, players,
portals and the world spawn.

- A normal waypoint whose icon would lie over another marker's stays a dot until there is room.
- A name goes under its icon, or else over it or beside it, wherever it covers no icon and no
  other name. If there is no such place it is left out.
- Who goes first: the one you point at or picked (always drawn in full), then the prominent
  waypoints, then the other waypoints. Players' names are placed last, so a player's name never
  covers a waypoint's.

Every waypoint is still there as an icon or a dot: point at one, or zoom in, for its name.

Click a waypoint for its card: the name, the icon and the display, who made it, and X, Y and Z (a
pin with no height says "Y not recorded"). **Measure from here** on the card starts measuring
from that waypoint.

Measuring is something you switch on: press **Measure** in the bar at the top (it stays pressed
in while it is on). Until then a click only picks a marker or opens a waypoint's card, so moving
about never starts a measurement. While it is on, a click on a marker or anywhere measures to it
from whatever **Measure from** says (a player, world spawn). To measure between two places of your
own, pick "A point I click" under Measure from: the first click sets the start, the next ones
measure to wherever you click; click the start again to take that measurement away. To finish,
press Measure again, the X on the distance sign, or Escape; changing dimension ends it too. On a
phone, tap instead of click. The Seed map (`/seed`, a button at the foot of the Layers menu) works the same way.

The **Tools** group at the foot of the Layers menu has the chunk grid, **Go to** (type X and Z;
it stops at the edge of the map) and **Find nearest**. Find nearest looks only through real
things you are already shown, in the dimension you are looking at: waypoints, portals built,
world spawn, players (only if you are shown where players are), and players' beds and other beds (the owner
and moderators only). It measures from Measure from, or from the middle of the map, moves the map to what
it found, switches that layer on if it was off, and says how far and which way. Nothing in it is
worked out from the world's seed.
The owner and moderators also get:

- **Icon** and **Display** on every card. A change is saved when it is picked (looking down the
  list with the arrow keys saves nothing; Enter or a click picks). On a waypoint from
  the game it shows on the map at once and reaches the game within about 20 seconds while the
  server runs (otherwise at its next start).
- **Drop pin** (bottom right of the map: press it, click the map, or move it with the arrow keys
  and press Enter for its middle, type a name, pick an icon and a display, save; it works while the
  server is off). The pin takes its height from the drawn map: the form says "Y 74 (surface)", and
  "(surface)" always means the Y of the top block there (the grass, the water, the leaves), one
  below where a player standing on it would be. In
  the Nether, and where nothing is drawn yet, it says "no Y here" and the pin has no height. The
  heights come with the map's tiles: a map drawn before this feature gets them the next time it is
  drawn (each tile is redrawn once), so until then pins have no height.
- **Remove** on every card, which asks once more before it removes the waypoint for everyone.

Friends are shown none of these.

**Whose they are.** Each player's waypoints have one colour, worked out from the name, so it is the
same for everyone and on every visit; pins from the page keep the layer's pink. Point at one (or
tap it on a phone) and its label also says who made it. When `show_online_names_to_friends` is
off, a friend gets none of this: every waypoint is the one pink, and no label or card names a
player.

**Which ones show.** Under Waypoints in the Layers panel:

| Switch | What it does | Kept |
|---|---|---|
| Prominent only | hides the normal ones | on the device |
| By icon | the icons in use in this dimension, a switch each; it is also the key to the icons | on the device (icon names only) |
| By player | the makers with their colour, a switch each, all on to begin with. Not there for a friend while names are hidden | for the visit only: player names are not stored in the browser |

A waypoint shows when it passes all three. One you just dropped or changed is never hidden: the
switch that would hide it is turned back.

**Waypoints saved before icons** need nothing done: each is a pin icon shown normal, and its maker,
the owner or a moderator can change that like any other.

**Limits** are `waypoints_per_player` (100) and `waypoints_per_world` (1000) in
[`terraform.tfvars`](./CONFIGURATION.md#variables). Pins made on the page count toward the world
limit only. After changing one, apply: the page uses it at once, the game from the VM's next start.

The most `waypoints_per_world` can be is 1500 (it was 2000 before waypoints had icons). A world
that already holds more than 1500 is read up to the first 1500 from then on, and the game's next
save writes only those. If you had raised the limit above 1500, remove the extra waypoints before
upgrading. If you didn't, nothing is lost for good: the VM agent keeps the whole list as it was
beside the world's list (`<world>.json.over-limit`, written once) and says so in its log
(`journalctl -u mc-agent`, a line with "more than the most a world can have").

**Good to know**

- A waypoint removed on the page disappears from the map at once, and from the game within about
  20 seconds while the server runs (otherwise at its next start). An icon or display changed on the
  page travels the same way. If that update fails it is tried again by itself, at most once a
  minute, whenever someone has the map's list open.
- A change made on the page is applied in the game once. What the maker does afterwards with `!wp`
  stands.
- While the server is off the page shows the list as it was last copied, at most a minute before
  the stop. A waypoint saved in that last minute shows up, and can be removed on the page, once the
  server has started again.
- The list lives on the world disk. A disk backup holds it and a restore brings back the list of
  that moment, including a waypoint removed on the page after that backup (remove it again) and
  the icons and displays of that moment. It is not inside a world's .zip download.
- Deleting a world leaves two small files of it in the exports bucket
  (`maps/<world>/waypoints-game.json` and `waypoints-page.json`, a few kB). They are never shown
  again, also not for a new world of the same name. To remove them:
  `gcloud storage rm "gs://<exports bucket>/maps/<world>/waypoints-*.json" --configuration personal`.
- **Mods that change how chat is written.** The commands trust the name the server writes between
  `<` and `>` on its own chat line, which is the account's name on this server (online mode, enforced
  allowlist). A mod or a team prefix that makes the server write a display name or nickname there
  usually just stops the commands working for that player. But a nickname mod that lets someone
  *choose* another allowed player's exact name would let them remove or change that player's
  waypoints (`!unsave` and `!wp` also need that player to be online). Don't install one, or expect that.
- **Chat bridges (Discord and the like).** A bridge that relays outside messages into the game as
  a server message written `<name> text` produces the same log line as real chat. Someone outside
  whose name there equals an allowed player's, while that player is online, could then `!unsave`
  or `!wp` that player's waypoints, or `!save` under their name where they stand. If you install a bridge,
  set its relay format to anything other than `<name> message` (for example
  `[Discord] name: message`), or don't install one.

How it is stored and why: [ARCHITECTURE.md](./ARCHITECTURE.md#waypoints).

## Budget lock

**Budget lock:** when spend reaches `budget_amount`, the budget function:
1. stops the VM;
2. **closes the start page to everyone, owner included** (it removes the `allUsers` invoker, so
   the link gets Google's 403 and anonymous traffic stops costing anything);
3. labels the VM `mc-budget-lock=true`.

Each step is attempted even if an earlier one fails, and failures are logged. Budget notifications
arrive several times a day, so a failed step is retried by the next one.

**Getting back in:**
- **Wait for the new month.** The first notification under budget reopens the page and lifts the
  lock by itself.
- **Raise the budget:** set a higher `budget_amount` and run `./scripts/tf.sh apply`. The apply
  restores the page's public access and the budget goes up, so the next notification (now under
  budget) clears the label too. In the meantime, the label makes the start link refuse to start the
  VM, but the signed-in owner can start it (and that clears the label).
- An apply **without** raising the budget also reopens the page, but the next notification (within
  hours) closes it again.
- From the CLI, `$(./scripts/tf.sh output -raw start_cmd)` always works for you.

## Moderators

A moderator is a helper who signs in with their own Google account, on the same link as everyone.

| | Friend | Moderator | Owner |
|---|---|---|---|
| See status and address, start the server | yes (rate limited) | yes | yes |
| Stop the server | | yes | yes |
| Players: add someone to the allowlist, remove an ordinary player | | yes | yes |
| Operators: make or unmake one; remove an operator or the owner's own player | | | yes |
| Switch worlds (with the 30-second chat countdown) | only if `friends_can_switch_worlds` | yes | yes |
| Logs and Activity | | yes | yes |
| Backups: see the list, **Back up now** | | yes | yes |
| Create a world (name, seed, mode, type), rename a world | | yes | yes |
| Cancel a queued new world or download | | their own | anyone's |
| Backups: download the current world (.zip), 3 an hour per account | | yes | yes |
| Delete a world, adopt a folder found on disk; world sizes, seeds and disk use | | | yes |
| Backups: restore one | | | yes |
| Budget: see spend, start past the budget lock | | | yes |
| See who the moderators are, add or remove one | | | yes |
| [Waypoints](#waypoints): see the waypoints of the current world | yes (who saved it, and any with the home icon: only if `show_online_names_to_friends`) | yes | yes (any world) |
| Waypoints: drop a pin on the page, rename anyone's waypoint or change its icon and display there, remove anyone's waypoint there | | yes | yes |
| Waypoints: change a world's presets (the `+` words) | | | yes |
| The map's settings (Server settings › Map): allow spoilers for a world, show player positions to friends | | | yes |
| [Web chat](./WEB-CHAT.md) (`web_chat`): read the game chat on the page (`chat.read`) | | yes | yes |
| Web chat: send a message into the game (`chat.send`) | | yes, with a linked Minecraft name | yes, as `owner_minecraft_name` |
| Web chat: link a Minecraft name to a moderator; turn web sending off for everyone (`chat.off`) | | | yes |

The name the owner links to a moderator is the name their web messages carry in the game. The
page only checks that it is on the allowlist, not that it is that moderator's own player: link
each moderator to their own name. A moderator also holds a chat token that could be misused to
run up Firestore reads ([worst case](./WEB-CHAT.md#worst-case-a-token-is-misused)), one more
reason the role is for people you trust.

A moderator creates worlds only while the server is running: a folder copied onto the disk by hand
shows only in the server's report from its current boot, and making a world with that folder's name
would take it over, which is the owner's call (the owner can create, or switch to a found folder,
at any time).

Owners are set only in `terraform.tfvars`. Moderators are added and removed by the owner in
Server settings › **Roles** (no apply needed), or listed in `terraform.tfvars` as a starting point.

**Operators are yours to hand out.** In Minecraft an operator has full control in the game: they
can make other operators, turn the allowlist off, stop the server and wreck a world. So only the
owner can make or unmake operators on the page, and a moderator can't remove an operator, or your
own player, from the allowlist. Set `owner_minecraft_name = "YourName"` in tfvars so your own
entry is protected even when you are not an operator. A moderator who *is* an operator in the game
(because you made them one) has those in-game powers whatever the page allows.

**Add a moderator** (you need [Owner sign-in](./CONFIGURATION.md#4-owner-sign-in-google) working first):

1. Ask for the e-mail address of their Google account.
2. While the sign-in app is still in **Testing** (it is, unless you published it): in the console
   go to **Google Auth Platform › Audience › Test users › Add users**, add that address and save.
   Without this, Google refuses their sign-in with "access blocked".
3. Signed in as the owner, open **Server settings › Roles**, type the address under the list and
   press **ADD**. It works at once: no `terraform.tfvars` change and no apply.
4. They open the start link, press **Sign in** (the G in the top-right corner) and pick that account.
   **Server settings** appears in the same corner.

Addresses are compared the way Gmail delivers mail: capitals never matter, and for a Gmail address
the dots and any `+tag` don't either (`Some.Body+mc@gmail.com` is `somebody@gmail.com`). There can
be 20 moderators at most. Owner addresses can't be added or removed there. Every add and remove is
listed for the owner under **Activity › Moderator changes**.

You can also list moderators in `terraform.tfvars` (never committed), as a starting point merged
with the ones added on the page:

```hcl
moderator_emails = ["their-address@gmail.com"]
```

then `./scripts/tf.sh apply`. Those show as **TFVARS** in Roles and can only be removed there.

**Remove a moderator:**

1. Server settings › **Roles**: press **X** next to them, then **REMOVE**. Their next request is
   already refused (the role is checked on every request against a list at most a few seconds
   old), so there is no session to revoke. For one marked **TFVARS**: take the address out of
   `moderator_emails` and apply instead (it takes effect with the new revision, within a minute).
2. Open Server settings › **Players** and look through the list: remove anyone they added that you
   don't want, and if you had made them an operator, press **OP** to take that away (and remove
   them from the allowlist if they shouldn't play at all). Operator rights are separate from the
   moderator role and stay until you remove them.
3. Optional: remove them from the test users in the console.

The moderators added on the page are kept in `roles.json` in the state bucket, which only the
page's account can read; the VM never gets them. (Before the state bucket they were in the VM's
`mc-roles` metadata key, where a process on the VM could read them: the page moves them on its
first read and removes the key.)

If an address is in both lists it counts as an owner address. Friends can tell that the server has
Google sign-in (the start page shows the button), but not who the owner or the moderators are.

### Signing in and out

A sign-in lasts 24 hours; after that the page
says so and you sign in again (an open tools screen stays open behind a "sign in again" box, and
you come back to the same tab). It is kept in a cookie for this site that scripts can't read, so it
is shared by the tabs of one browser (and belongs to one address: `run.app` and `web.app` each have their own). When you press the button, the page takes the key out of the
address bar and keeps it for that tab, because the way back from Google lands on the bare page
address; once you are back, the page puts the key into the address bar again. **Sign out** is at the bottom of Server settings. To give someone else the full owner role, add their
address to `owner_emails` (and to the test users) and apply; they sign in on the same link. To let
someone help without that much power, make them a [moderator](#moderators) instead.

Removing someone from `owner_emails`, `moderator_emails` or the Roles list takes effect on their
next request, even though their sign-in lasts 24 hours: the page checks the address against the
current lists every time.

**Sign everybody out** (a lost phone, a shared computer, or just to be sure):

```bash
$(./scripts/tf.sh output -raw session_key_cmd)
```

It stores a new random session key (it asks first, and never shows the key). Every sign-in made
with the old one stops working within about 5 minutes, yours included; sign in again afterwards.
Nobody's role, world or setting changes. Until the key has been stored once (step 6 of
[Owner sign-in](./CONFIGURATION.md#4-owner-sign-in-google)), sign-ins last an hour, as they did
before.

## Settings: where they live, recovery and rollback

The worlds, players and operators set on the page are recorded in `settings.json`, and the
moderators in `roles.json`, in the state bucket (`./scripts/tf.sh output -raw state_bucket`). The
VM's `mc-config` metadata is only a copy the page pushes for the agent
([ARCHITECTURE.md](./ARCHITECTURE.md#where-the-settings-live)).

- **The VM was replaced or its metadata reset:** nothing to do. Opening the page (any status
  check) or pressing Start puts the settings back on the VM from the record. Players and
  moderators you removed stay removed; the tfvars `whitelist`, `ops` and `mc_difficulty` are not
  used again. If Terraform boots the new VM itself, the server doesn't start on the seeds: the
  agent waits for the page's settings (`mc-settings-record = "required"` in `vm.tf`), so open the
  page within 20 minutes or the VM switches itself off again (press Start later). The same holds
  for a start from the console or `start_cmd` on a VM that has lost its settings; a VM that still
  has them starts straight away.
- **"The settings changed somewhere else at the same moment":** two changes raced (for example
  during a deploy, when two copies of the page run for a moment). Nothing was saved; look again
  and repeat the change.
- **"The saved settings can't be read right now":** Cloud Storage didn't answer. The page shows
  the VM's copy and refuses changes until it can read them again. Start still works, on the copy
  the VM already holds (the page's last push); only a VM with no copy at all can't be started
  then. The function logs say why (`settings:`).

**Rolling settings back** (a wrong removal, a delete queued for the wrong world). Every save is a
version; the last 50 are kept (the last 5 always, the others up to 90 days):

```bash
B=$(./scripts/tf.sh output -raw state_bucket)
gcloud storage ls --all-versions --long gs://$B/settings.json    # time and #generation of each
gcloud storage cat gs://$B/settings.json#GENERATION              # look before you copy
gcloud storage cp gs://$B/settings.json#GENERATION gs://$B/settings.json
```

A rolled-back version's pending world deletions are dropped (as a disk restore drops them), so
copying back an old version never deletes a world; delete again on the page if you meant to. The
page picks it up the next time it is opened (a status check, at most 10 seconds after the
copy) or at the next Start: it gives it a new `rev` and pushes it to the VM, running or not. If
nobody opens the page, the VM keeps the old copy until then. Do the same with `roles.json` for the
moderators; the two are separate on purpose, so a
settings rollback never brings back a moderator you removed. Don't hand-edit the live object
without increasing `rev`, and keep it valid JSON with `"v": 1`: the page refuses to use (or
replace) an object it can't validate.

**After a disk restore**, the settings stay as they are now (a world created after the backup is
still listed until you delete it; one deleted since shows up under Worlds once the VM reports it).
To put the settings back to the moment of the backup as well, pick the `settings.json` version
whose time is just before the backup's and copy it back as above.

A deleted version (pruned by the lifecycle rules, or deleted by hand or by a compromised page)
stays restorable for 30 days through soft delete: `gcloud storage ls --soft-deleted gs://$B/**`,
then `gcloud storage restore`.

**Downgrading** the page and upgrading again: world and player changes the older page made
(straight in the VM's `mc-config`) are kept, because a copy the page didn't stamp with a higher
`rev` than the record counts as newer. A copy with a lower `rev` (an older VM's defaults, say) never
wins. Moderator changes made on the older page are not kept: it reads the `mc-roles` key, which is
gone, so while downgraded nobody added on the page is a moderator (fails closed), and after the
upgrade `roles.json` is the list again. Redo any moderator removal you made while downgraded.

The bucket has `prevent_destroy`: `terraform destroy` stops at it. Remove that line from
`state.tf` first if you really mean to delete the settings.

## Restore and download

How backups are taken, kept and what each identity is granted: [ARCHITECTURE.md › Backups](./ARCHITECTURE.md#backups).

**Restore** (Server settings › Backups › pick one › Restore…, then type the current world's name).
It replaces the **whole disk**, so every world goes back to that moment:

1. The request is recorded on the chosen snapshot and the VM is asked to stop (the world is saved).
2. Once the VM is off, the current disk is snapshotted (`pre-restore`).
3. Only when that snapshot is READY: the disk is detached, deleted, recreated under the same name
   from the chosen snapshot, and attached again.

Each step checks what is really there, so a timeout or crash resumes at the next check; a restore
that hasn't started within 2 hours is dropped with the disk untouched. **Nobody can start the
server while a restore runs** (not friends, not the owner; world switches and creates are refused
too): the page labels the VM `mc-restore` before it asks for the restore, every start attempt
while that label is there checks with the backup function, and the label comes off once the
restore is over. If the backup function can't be reached, starts stay refused. A detached world
disk refuses starts as well. It takes a few minutes; then press Start. To undo a
restore, restore the `pre-restore` backup. Pending world deletions are cancelled by a restore (or
they'd delete the restored world again); a world that's back on disk but no longer in the list
shows up under Worlds and can be switched to. A restore doesn't change the settings; see
[Rolling settings back](#settings-where-they-live-recovery-and-rollback) to match them to the backup.
Don't run `terraform apply` while a restore is running.

**Download world (.zip).** Works while the server is running: the page signs a 30-minute upload URL
for one object in the private exports bucket and puts it in the VM's `mc-export` metadata. The
agent turns autosave off, flushes, zips the current world (and its `_nether`/`_the_end` folders)
onto the world disk, turns autosave back on, and uploads to that URL. The page then gives the owner
a download link that works for 10 minutes. Links are given for 24 hours after the request; the
bucket's lifecycle rule then deletes the .zip, which Cloud Storage does within about a day more
(so the file exists for 24 to 48 hours). It needs free disk space about the size of the world, and
is capped at `export_max_gb` (20). Zipping runs beside the agent's other work, so settings changes
and world switches don't wait for it.

The upload URL is readable by anything that can read the VM's metadata: the server process and
its mods (through the metadata server) and anyone with `compute.instances.get` on the VM. It is
kept narrow for that reason: one object name, create only (a second upload to the same name is
refused), a signed size limit, 30 minutes, and the page removes it from the metadata when the
.zip is fetched. The worst it allows is one upload of up to `export_max_gb` in place of the real
.zip, by something that could already change the world itself.

**After the first apply, check once:** press **Back up now** and see the backup appear; then look
at the `mc-backup` function's logs after a day for a failed prune. The two name-scoped grants are
IAM conditions that these tests can't exercise; if Google rejects one, the log says which call got
a 403.

## Cost

Rough us-west1 list prices; Spot prices move. Check the [pricing calculator](https://cloud.google.com/products/calculator).

| | ~40 h of play / month | Stopped all month |
|---|---|---|
| e2-standard-2 **Spot** (~$0.02–0.03/h) | ~$1.00 | $0 |
| Ephemeral IP while running (Spot: $0.0025/h) | ~$0.10 | $0 |
| 10 GB pd-standard boot disk | ~$0.40 | ~$0.40 |
| 20 GB pd-balanced world disk | ~$2.00 | ~$2.00 |
| Backups (incremental snapshots: 48 h + 14 daily + 8 weekly) | ~$0.15–0.40 | ~$0.10–0.30 |
| Egress (a few players) | ~$0.10–0.50 | $0 |
| Start page, budget and backup functions, Cloud Scheduler (2 jobs: the backup check and the once-a-minute log save; 3 per billing account are free, then $0.10 each), Secret Manager, Pub/Sub | $0 (free tier) | $0 |
| [Web chat](./WEB-CHAT.md#cost), if on (Firestore; assume it is billed; ordinary use, see its worst case) | ~$0.05 | $0 |
| World .zip downloads (stored ≤ 1 day; egress ~$0.12/GB) | ~$0.25 per 2 GB download | $0 |
| **Total** | **~$3–4** | **~$2.50** |

**Worst case for the public page.** Only people with the link know its URL. Still, someone who has it
could flood it. The page runs at most 1 instance (1 vCPU, 512 MB), and bad requests get a cheap 404 before
any Google API call. The costs beyond the free tier (2M requests, 180k vCPU-s and 360k GiB-s a month) are:
- **Instance time:** about $0.08 an hour, or $2.20 a day, while kept 100% busy.
- **Requests:** $0.40 per million. At a few hundred 404s a second, that's about $10–17 a day.

So a sustained flood costs roughly **$15–20 a day**. The budget (alerts at 50% and 90%) catches it, and at
100% the page is closed to the public. Budget notifications can lag by up to about a day, so the worst
month is about `budget_amount` plus one day of flood. The budget counts the whole project, not just the VM.

The budget is measured after credits (free-trial credits included), so while credits cover the
spend, the kill switch doesn't fire.

A session that falls back to a standard VM costs about $0.07/h instead of ~$0.025/h. Forgetting
the server is impossible: it powers off by itself, and the budget kill switch backs that up.
The function images go to the stack's own Artifact Registry repository. A cleanup policy keeps
the 2 newest builds, so storage stays within or near its free 0.5 GB.

## Troubleshooting

- **Page says "NO KEY" or "LINK NOT VALID":** the link is missing its `#k=…` part (and this device hasn't opened the full link before), or the token was rotated.
- **Page returns 403 / "Forbidden" from Google:** the monthly budget was reached and the page closed
  itself (see [Budget lock](#budget-lock)).
- **Can't connect:**
  - Check the page says *on* and that a few minutes have passed since it started.
  - Use the address the page shows **now**, because the IP changes every start. With a fixed name,
    try the IP shown under it (after "or"): a DNS cache may still hold the old address.
  - Make sure your username is on the whitelist.
- **It shut down while we were playing:**
  - It may have been Spot preemption. The world is saved; press Start again.
  - The budget may have been reached. The page says so.
- **Container keeps restarting:** check `sudo docker logs mc`.
  - A Forge or Java mismatch means `mc_version`, `forge_version` and `mc_image` (the Java tag) need to agree.
  - OOM means you should lower `mc_memory` or raise `machine_type`.
  - After 3 failed restarts, the safety net powers the VM off after 30 minutes. Hold it with `.skip-stop` to debug.
- **The map does not update while we play** (it does when the server stops):
  - On the VM, `sudo journalctl -u mc-agent | grep "live map"` says why a pass was skipped.
  - `no pass (memory: … MB available, 512 MB needed)`: the game leaves the VM too little memory
    for the map to be drawn beside it (a pass uses 70 to 150 MB, and never starts with less
    than 512 MB to spare, so that the game is never short). Forge uses a good deal more than
    its heap. What to expect, by size (estimates; the log line gives the real figure):
    - `e2-medium` (4 GB) with `mc_memory = "3G"`: little is left beside the game, so most live
      passes are skipped. The map is still drawn every time the server stops.
    - `e2-standard-2` (8 GB) with `mc_memory = "6G"`: tight; passes run when the game is not
      using its whole heap. With `mc_memory = "5G"` there is room and the map follows along.
    - A larger `machine_type` with the same heap always has room.
  - `no pass (lag)` or `(players)`: the server could not keep up in the last 10 minutes, or more
    than `map_live_max_players` are online. The map catches up afterwards. The one
    "Can't keep up!" every start logs as the world loads (before "Done", or within a minute of
    it) is not counted; the log says so once: `... from the server's start not counted`.
  - `map_live_minutes = 0` turns live updates off.
- **First boot check (once):** on the VM, while the server is up, run
  `sudo timeout 30 docker exec mc mc-monitor status --host localhost --port 25565 --timeout 10s`.
  It should print the server status. That is the hung-server rule's ping. If it fails on a healthy
  server, the VM would power off 60 minutes after each start, so check `journalctl -u mc-autooff`.
- **Startup or auto-off problems:** check `sudo cat /var/log/mc-startup.log` and `journalctl -u mc-autooff` on the VM.
- **`ERROR: the settings agent (metadata key mc-agent-py) is missing or damaged`** in the startup
  log: the server was not started, and the VM powers itself off within 30 minutes. Something
  changed or removed the VM's `mc-agent-py` or `startup-script` metadata outside Terraform, or an
  apply stopped part way. Run `./scripts/tf.sh apply`, which writes both again from the same files,
  then start the server from the page. The line above it says which check failed: the fetch, the
  unpacking, or the sha256. `ERROR: the map renderer could not be unpacked` is the same for
  `mc-map-py`, but the server still starts; only the map is not drawn.
- **Plan fails with `A VM metadata value is over GCE's 262,144-byte limit`** (or the total): a
  script grew past what one metadata value holds. Make it smaller, or ship it as a key of its own
  (see [ARCHITECTURE.md](./ARCHITECTURE.md#components), on how the startup script gets the agent). Don't raise the limit.
- **The chat bar says it is reconnecting, or web messages don't arrive:** see
  [WEB-CHAT.md](./WEB-CHAT.md#troubleshooting).
- **Disk full:** raise `world_disk_gb`, run `./scripts/tf.sh apply`, then restart the VM. The startup script runs `resize2fs`.
