"""Web chat, the VM's side (scripts/mc-agent.py): which log lines may leave the VM, the session
and its 200-line window in the database, and what a web message has to pass before it is said
in the game.

No network: Firestore is a fake (FakeStore stands in for the agent's REST client; the client
itself is tested against a fake urlopen), and the game console is a list of argument lists.
"""

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import helpers
from helpers import ROOT


def load_agent():
    """The agent, with its ways out to the metadata server closed: nothing here may reach a network."""
    a = helpers.load_agent()
    a.put_guest = lambda *x, **k: True
    return a


_before = {}


def _no_network(*a, **k):
    raise OSError("no network in tests")


def setUpModule():
    _before["threads"] = set(threading.enumerate())
    _before["urlopen"] = urllib.request.urlopen
    urllib.request.urlopen = _no_network      # the tests of the REST client put their own fake over this


def tearDownModule():
    urllib.request.urlopen = _before["urlopen"]
    left = [t for t in threading.enumerate() if t not in _before["threads"]]
    for t in left:
        t.join(2)
    left = sorted(t.name for t in left if t.is_alive())
    assert not left, f"threads left running by test_agent_chat: {left}"

H = "[12:00:00] [Server thread/INFO]: "
FORGE = "[25Dec2026 12:00:00.000] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: "
PLAYERS = [{"name": "TamsinBee", "op": True}, {"name": "Pip_Harlow", "op": False}]
CFG = json.dumps({"v": 1, "project": "example-project", "database": "mc-chat"})
ROOT_DOCS = "projects/example-project/databases/mc-chat/documents"
ADDRESSES = ["203.0.113.9", "/203.0.113.9:51234", "2001:db8::1", "[2001:db8::1]:25565", "::ffff:203.0.113.9",
             "2001:db8:0:0:0:0:0:1", "198.51.100.7:25565"]


class FakeStore:
    """The agent's ChatStore, in memory: documents by full name, and every commit as it came."""

    def __init__(self, agent):
        self.a = agent
        self.root = ROOT_DOCS
        self.docs, self.commits, self.queries = {}, [], []
        self.fail = False
        self.deadline = None

    def doc(self, path):
        return self.root + "/" + path

    def _check(self):
        if self.fail:
            raise self.a.ChatDown("down")

    def commit(self, writes):
        self._check()
        self.commits.append(writes)
        for w in writes:
            if "update" in w:
                self.docs[w["update"]["name"]] = w["update"]["fields"]
            else:
                self.docs.pop(w["delete"], None)

    def run_query(self, parent, collection, order=None, limit=10, names_only=False, desc=False):
        self._check()
        self.queries.append((parent, collection, order, limit, names_only))
        prefix = self.doc(parent + "/" + collection + "/")
        found = [(n, f) for n, f in self.docs.items() if n.startswith(prefix) and "/" not in n[len(prefix):]]
        if order:   # like Firestore: a document without the field isn't in the answer
            found = sorted((x for x in found if order in x[1]),
                           key=lambda x: (int(x[1][order].get("integerValue", 0)), x[0]))
        else:
            found.sort()
        if desc:
            found.reverse()
        return [{"name": n} if names_only else {"name": n, "fields": f} for n, f in found[:limit]]

    def get(self, path):
        self._check()
        f = self.docs.get(self.doc(path))
        return None if f is None else self.a.fs_plain(f)

    # -- for the tests --

    def put(self, path, **fields):
        self.docs[self.doc(path)] = self.a.fs_fields(fields)

    def names(self, sid, coll):
        prefix = self.doc(f"sessions/{sid}/{coll}/")
        return sorted(n[len(prefix):] for n in self.docs if n.startswith(prefix))

    def lines(self, sid):
        return [self.a.fs_plain(self.docs[self.doc(f"sessions/{sid}/lines/{n}")]) for n in self.names(sid, "lines")]

    def current(self):
        return self.a.fs_plain(self.docs.get(self.doc("meta/current")) or {})


class Base(unittest.TestCase):
    def setUp(self):
        self.a = a = load_agent()
        self.cmds, self.logs, self.rc = [], [], 0
        self.run_id = "2026-12-25T12:00:00.000000000Z"

        class R:
            stdout, stderr = "", ""

        def fake_run(args, timeout=120):
            self.cmds.append(args)
            if self.answer is not None:      # a.TIMED_OUT, or "none" for "docker didn't start"
                return None if self.answer == "none" else self.answer
            r = R()
            r.returncode = self.rc
            return r
        self.answer, self.stopping = None, True
        a.run = a.run_maybe = fake_run
        a.system_stopping = lambda: self.stopping
        a.log = self.logs.append
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        a.RUN_DIR = self.tmp = tmp.name      # where the session's note goes (chat.json)
        a.container_run = lambda: self.run_id
        self.store = FakeStore(a)
        self.made = []
        self.relay = self.new_relay()
        self.now = 1_800_000_000.0

    def new_relay(self, **kw):
        return self.a.ChatRelay(make_store=lambda p, d: self.made.append((p, d)) or self.store, threads=False, **kw)

    def note(self):
        with open(os.path.join(self.tmp, "chat.json")) as f:
            return json.load(f)

    def on(self, players=PLAYERS):
        self.relay.sync({"mc-chat": CFG}, players)
        return self.turn()

    def turn(self):
        """One turn of the relay's thread, looking at the container as well."""
        self.relay._checked = None
        return self.relay.step(self.now)

    def feed(self, *lines):
        for line in lines:
            self.relay.handle_line(line, self.now)

    def flush(self):
        while self.relay.queue:
            self.assertTrue(self.relay.write_step())

    def tellraws(self):
        return [c for c in self.cmds if c[:5] == ["docker", "exec", "mc", "rcon-cli", "tellraw"]]

    def out(self, oid="0123456789abcdef", name="TamsinBee", text="hello from the page", age=1, **extra):
        f = {"id": oid, "name": name, "text": text, "t": int((self.now - age) * 1000)}
        f.update(extra)
        self.store.put(f"sessions/{self.relay.sid}/out/{oid}", **{k: v for k, v in f.items() if v is not None})
        return oid


# --------------------------------------------------------------------------------------------
# Which log lines count
# --------------------------------------------------------------------------------------------

class Recognisers(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.p = self.a.chat_parse

    def test_the_five_kinds(self):
        p = self.p
        self.assertEqual(p(H + "<TamsinBee> hello there"), ("chat", "TamsinBee", "hello there"))
        self.assertEqual(p(H + "[Not Secure] <TamsinBee> hello"), ("chat", "TamsinBee", "hello"))
        self.assertEqual(p(FORGE + "<Pip_Harlow> hi"), ("chat", "Pip_Harlow", "hi"))
        self.assertEqual(p(H + "TamsinBee joined the game"), ("join", "TamsinBee", ""))
        self.assertEqual(p(H + "TamsinBee (formerly known as Tamsin_B) joined the game"), ("join", "TamsinBee", ""))
        self.assertEqual(p(H + "TamsinBee left the game"), ("leave", "TamsinBee", ""))
        for said in ("has made the advancement [Acquire Hardware]", "has completed the challenge [Return to Sender]",
                     "has reached the goal [Sky's the Limit]"):
            self.assertEqual(p(H + "TamsinBee " + said), ("adv", "TamsinBee", said))
        self.assertEqual(p(H + "TamsinBee was slain by Zombie"), ("death", "TamsinBee", "was slain by Zombie"))

    def test_lookalikes_are_dropped(self):
        for line in [
            "[12:00:00] [Server thread/INFO] [chatbridge/]: <TamsinBee> hello",          # a mod's own logger
            "[12:00:00] [Server thread/INFO] [net.minecraft.server.MinecraftServer]: <TamsinBee> hi",   # not the game's
            "[12:00:00] [Async Chat Thread - #1/INFO]: <TamsinBee> hello",               # wrong thread
            "[12:00:00] [Server thread/WARN]: <TamsinBee> hello",
            "[12:00:00] [Server thread/ERROR]: TamsinBee joined the game",
            "[12:00:00 INFO]: <TamsinBee> hello",                                        # not the strict head
            "[12:00:00] [Server thread/INFO]: [Not Secure] TamsinBee joined the game",
            "[12:00:00] [Server thread/INFO]: [Not Secure] [Not Secure] <TamsinBee> hi",
            H + "[Tamsin Bee] hello", H + "[TamsinBee]", H + "*TamsinBee waves", H + "* TamsinBee",
            H + "<TamsinBee>",
            H + "<TamsinBee> ",
            H + "<TamsinBee> \u200b\u202e",                                              # nothing left after cleaning
            H + "<Ta> hi", H + "<Tamsin Bee> hi", H + "<" + "x" * 17 + "> hi",
            H + " TamsinBee joined the game", H + "TamsinBee joined the game ", H + "TamsinBee joined the game\n",
            H + "TamsinBee joined the game.", H + "TamsinBee  joined the game", H + "TamsinBee rejoined the game",
            "x" + H + "TamsinBee joined the game", "TamsinBee joined the game", "",
            H + "TamsinBee has made the advancement [a[b]]", H + "TamsinBee has made the advancement []",
            H + "TamsinBee has made the advancement [" + "x" * 81 + "]",
            H + "TamsinBee has made the advancement [ok] and more",
            H + "TamsinBee has made the advancement [a\u202eb]",
            H + "TamsinBee lost connection: Disconnected",
            H + "TamsinBee issued server command: /op TamsinBee",
            H + "TamsinBee moved too quickly! 12.5,0.0,3.1",
            H + "Named entity EntityType['TamsinBee'/12, l='ServerLevel[world]', x=1.0, y=2.0, z=3.0] died: TamsinBee died",
            H + "Villager Villager['Bob'/9, l='ServerLevel[world]', x=1.0, y=2.0, z=3.0] died, message: 'Bob was slain by Zombie'",
        ]:
            self.assertIsNone(self.p(line), line)

    def test_chat_that_quotes_another_kind_is_only_chat(self):
        for text in ("Pip_Harlow joined the game", "Pip_Harlow was slain by Zombie",
                     "Pip_Harlow has made the advancement [Stone Age]", "] [Server thread/INFO]: Pip_Harlow left the game"):
            self.assertEqual(self.p(H + "<TamsinBee> " + text), ("chat", "TamsinBee", text))

    def test_long_lines(self):
        self.assertEqual(self.p(H + "<TamsinBee> " + "x" * 256), ("chat", "TamsinBee", "x" * 256))
        self.assertEqual(self.p(H + "<TamsinBee> " + "x" * 300)[2], "x" * 256)        # capped
        self.assertIsNone(self.p(H + "<TamsinBee> " + "x" * 5000))                     # no chat line is that long
        self.assertIsNone(self.p(H + "TamsinBee was slain by " + "Z" * 41))

    def test_control_colour_and_direction_characters_go(self):
        dirty = "\x1b[31mred\x1b[0m\tand \u202eevil\u202c\u200b \x07bell\x00 \u2066x\u2069\ufeff"
        kind, who, text = self.p(H + "<TamsinBee> " + dirty)
        self.assertEqual((kind, who, text), ("chat", "TamsinBee", "red and evil bell x"))
        self.assertFalse(self.a.CTRL_RE.search(text) or "\x1b" in text)

    def test_an_address_in_chat_is_just_what_the_player_typed(self):
        for addr in ADDRESSES:
            self.assertEqual(self.p(H + "<TamsinBee> join " + addr), ("chat", "TamsinBee", "join " + addr))

    def test_no_other_line_with_an_address_ever_matches(self):
        p = self.p
        for addr in ADDRESSES:
            for line in [
                H + f"TamsinBee[{addr}] logged in with entity id 12 at (1.0, 64.0, 1.0)",
                H + f"TamsinBee[/{addr}] logged in with entity id 12 at (1.0, 64.0, 1.0)",
                H + f"TamsinBee lost connection: {addr}",
                H + f"{addr} joined the game", H + f"TamsinBee joined the game {addr}",
                H + f"TamsinBee ({addr}) joined the game",
                H + f"TamsinBee (formerly known as {addr}) joined the game",
                H + f"Disconnecting TamsinBee ({addr}): Kicked",
                H + f"TamsinBee has made the advancement [{addr}]",
                H + f"TamsinBee has made the advancement [see {addr} now]",
                H + f"TamsinBee was slain by {addr}", H + f"TamsinBee was slain by Zombie using [{addr}]",
                H + f"TamsinBee died because of {addr}", H + f"TamsinBee was shot by Skeleton {addr}",
                H + f"TamsinBee went off with a bang due to a firework fired from [{addr}] by Pip_Harlow",
            ]:
                self.assertIsNone(p(line), line)
            # ... and in every place a death sentence takes a name or an item.
            for d in self.a.CHAT_DEATHS:
                for sentence in (d.replace("{E}", addr), d.replace("{I}", "[" + addr + "]").replace("{E}", "Zombie")):
                    if "{" in sentence or addr not in sentence:
                        continue
                    plain = sentence.replace("(?:", "").replace(")?", "").replace("\\", "")
                    self.assertIsNone(p(H + "TamsinBee " + plain), plain)
        # The only kinds that carry text besides chat can't hold what an address is made of.
        for kind_re in (self.a._CHAT_E, self.a._CHAT_I):
            self.assertNotIn(".", kind_re.replace("\\[", "").replace("\\]", ""))
            self.assertNotIn(":", kind_re)
            self.assertNotIn("/", kind_re)

    def test_deaths_the_game_writes(self):
        for said in [
            "was slain by Zombie", "was slain by Wither Skeleton", "was slain by Pip_Harlow using [Sword of Doom]",
            "was shot by Skeleton", "was shot by Pip_Harlow using [Bob's Bow]", "was shot by a skull from Wither",
            "was blown up by Creeper", "blew up", "was killed by \\[Intentional Game Design\\]".replace("\\", ""),
            "hit the ground too hard", "hit the ground too hard whilst trying to escape Zombie",
            "fell from a high place", "fell off a ladder", "fell off some vines", "fell off some twisting vines",
            "fell off scaffolding", "fell while climbing", "was doomed to fall", "was doomed to fall by Ghast",
            "fell too far and was finished by Zombie using [Stick]", "fell out of the world",
            "didn't want to live in the same world as Pip_Harlow",
            "drowned", "drowned whilst trying to escape Drowned", "burned to death", "went up in flames",
            "walked into fire whilst fighting Blaze", "was burned to a crisp whilst fighting Blaze",
            "tried to swim in lava", "tried to swim in lava to escape Magma Cube", "discovered the floor was lava",
            "starved to death", "suffocated in a wall", "was squished too much", "was squashed by a falling anvil",
            "was squashed by a falling block", "was skewered by a falling stalactite", "was impaled on a stalagmite",
            "withered away", "withered away whilst fighting Wither", "was struck by lightning",
            "was pricked to death", "walked into a cactus whilst trying to escape Husk",
            "was poked to death by a sweet berry bush", "froze to death", "was frozen to death by Stray",
            "was stung to death", "was stung to death by Bee", "was killed by magic", "was killed by Witch using magic",
            "was killed by even more magic", "was killed", "was killed whilst trying to hurt Guardian",
            "went off with a bang", "went off with a bang due to a firework fired from [Crossbow] by Pillager",
            "died", "died because of Pip_Harlow", "experienced kinetic energy", "was fireballed by Blaze",
            "was pummeled by Snow Golem", "was impaled by Drowned", "was impaled by Pip_Harlow with [Trident]",
            "was smashed by Pip_Harlow with [Mace]", "was roasted in dragon's breath",
            "was obliterated by a sonically-charged shriek", "left the confines of this world",
            "died from dehydration",
        ]:
            self.assertEqual(self.p(H + "TamsinBee " + said), ("death", "TamsinBee", said), said)

    def test_sentences_that_are_no_death(self):
        for said in [
            "was slain by", "was slain by ", "was slain", "was slain by Zombie.", "was slain by Zombie!",
            "was slain by <b>Zombie</b>", "was slain by Zombie using (Sword)", "was slain by Zombie using [a[b]]",
            "was slain by Zombie using [Sword] and more [Stuff]", "was slain by Zombie\x1b[31m",
            "was slain by Zombie: see http://example.com", "was slain by \u202eeibmoZ", "was slain by @a",
            "was slain by {\"text\":\"x\"}", "was eaten by Zombie", "is the best", "died laughing", "died.",
            "drowned in tears", "fell", "fell off", "fell from a high place, again", "lost connection: Disconnected",
            "has made the advancement Stone Age", "joined the game late", "was kicked for flying", "blew up the base",
            "was banned by Server", "tried to swim in lava to escape", "went off with a bang due to a firework",
            "WAS SLAIN BY ZOMBIE", " was slain by Zombie",
        ]:
            self.assertIsNone(self.p(H + "TamsinBee " + said), said)
        self.assertIsNone(self.p(H + "TamsinBee  was slain by Zombie"))
        self.assertIsNone(self.p(H + "Tamsin Bee was slain by Zombie"))


# --------------------------------------------------------------------------------------------
# Off unless it is set up
# --------------------------------------------------------------------------------------------

class Setup(Base):
    def test_config_is_strict(self):
        p = self.a.parse_chat
        self.assertEqual(p(CFG), ("example-project", "mc-chat"))
        for bad in [None, "", "{}", "null", "[]", "not json", 7, {"v": 1},
                    json.dumps({"v": 2, "project": "example-project", "database": "mc-chat"}),
                    json.dumps({"v": True, "project": "example-project", "database": "mc-chat"}),
                    json.dumps({"v": "1", "project": "example-project", "database": "mc-chat"}),
                    json.dumps({"v": 1, "project": "Example-Project", "database": "mc-chat"}),
                    json.dumps({"v": 1, "project": "short", "database": "mc-chat"}),
                    json.dumps({"v": 1, "project": "example-project-", "database": "mc-chat"}),
                    json.dumps({"v": 1, "project": "example-project/x", "database": "mc-chat"}),
                    json.dumps({"v": 1, "project": "x" * 31, "database": "mc-chat"}),
                    json.dumps({"v": 1, "project": "example-project", "database": "(default)"}),
                    json.dumps({"v": 1, "project": "example-project", "database": "abc"}),
                    json.dumps({"v": 1, "project": "example-project", "database": "mc-chat/documents"}),
                    json.dumps({"v": 1, "project": "example-project", "database": "x" * 64}),
                    json.dumps({"v": 1, "project": "example-project"}),
                    json.dumps({"v": 1, "project": ["example-project"], "database": "mc-chat"}),
                    CFG + "\n" + " " * 500]:
            self.assertIsNone(p(bad), repr(bad)[:60])

    def test_without_mc_chat_nothing_happens(self):
        looked = []
        self.a.container_run = lambda: looked.append(1) or self.run_id
        threads = threading.active_count()
        for attrs in ({}, {"mc-chat": ""}, {"mc-chat": "{}"}, {"mc-chat": "x" * 5000},
                      {"mc-chat": json.dumps({"v": 1, "project": "p", "database": "mc-chat"})}):
            self.relay.sync(attrs, PLAYERS)
            self.assertFalse(self.relay.enabled)
            self.assertEqual(self.relay.step(self.now), self.a.CHAT_POLL_IDLE)
            self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> hello")
        self.assertEqual((looked, self.cmds, self.made, self.store.commits, self.store.queries), ([], [], [], [], []))
        self.assertEqual((self.relay.queue, self.relay._notices, self.relay.online), ([], [], set()))
        self.assertFalse(self.relay._started)
        self.assertEqual(threading.active_count(), threads)
        self.assertIsNone(self.a.CHAT)   # and render / mark never make one

    def test_real_relay_makes_no_thread_until_it_is_set_up(self):
        relay = self.a.ChatRelay()
        started = []
        relay.start = lambda: started.append(1)
        relay.sync({"mc-config": "{}"}, PLAYERS)
        self.assertEqual(started, [])
        relay.sync({"mc-chat": CFG}, PLAYERS)
        relay.sync({"mc-chat": CFG}, PLAYERS)
        self.assertEqual(started, [1])

    def test_sync_never_raises(self):
        self.relay.sync(None, PLAYERS)
        self.relay.sync({"mc-chat": CFG}, [{"nome": "x"}])
        self.assertTrue(any("chat" in m for m in self.logs))

    def test_switched_on_then_off(self):
        self.on()
        sid = self.relay.sid
        self.assertEqual(self.made, [("example-project", "mc-chat")])
        self.feed(H + "TamsinBee joined the game")
        self.flush()
        self.assertEqual(len(self.store.lines(sid)), 1)
        self.relay.sync({}, PLAYERS)
        self.turn()
        self.assertEqual((self.store.names(sid, "lines"), self.store.current()["sid"], self.relay.sid), ([], "", None))
        before = len(self.store.commits)
        self.feed(H + "<TamsinBee> anyone?")
        self.turn()
        self.assertEqual((len(self.store.commits), self.relay.queue), (before, []))


# --------------------------------------------------------------------------------------------
# The feed
# --------------------------------------------------------------------------------------------

class Feed(Base):
    def test_lines_reach_the_database_in_order(self):
        self.on()
        sid = self.relay.sid
        self.assertRegex(sid, r"^[0-9a-f]{16}\Z")
        self.assertEqual(self.store.current()["sid"], sid)
        self.feed(H + "tamsinbee joined the game",                  # the allowlist's spelling is what is shown
                  H + "<TAMSINBEE> hello",
                  H + "TamsinBee has made the advancement [Stone Age]",
                  H + "TamsinBee was slain by Zombie",
                  H + "TamsinBee left the game")
        self.assertEqual(len(self.store.commits), 1)                # nothing written from the log watch's thread
        self.flush()
        self.assertEqual(len(self.store.commits), 2)                # bunched up: one commit for the five
        lines = self.store.lines(sid)
        self.assertEqual([(ln["n"], ln["k"], ln["who"], ln["text"]) for ln in lines], [
            (1, "join", "TamsinBee", ""), (2, "chat", "TamsinBee", "hello"),
            (3, "adv", "TamsinBee", "has made the advancement [Stone Age]"),
            (4, "death", "TamsinBee", "was slain by Zombie"), (5, "leave", "TamsinBee", "")])
        self.assertEqual(self.store.names(sid, "lines")[0], "0000000001")
        self.assertTrue(all(ln["t"] == int(self.now * 1000) and "id" not in ln for ln in lines))
        raw = self.store.docs[self.store.doc(f"sessions/{sid}/lines/0000000001")]
        self.assertEqual(set(raw), {"n", "t", "k", "who", "text", "expireAt"})
        self.assertEqual((raw["n"], raw["t"], raw["k"]), ({"integerValue": "1"},
                         {"integerValue": str(int(self.now * 1000))}, {"stringValue": "join"}))
        self.assertEqual(raw["expireAt"], {"timestampValue": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                           time.gmtime(self.now + 86400))})

    def test_only_allowlisted_players_and_it_is_said_when_a_line_is_not_shown(self):
        self.on()
        self.logs.clear()
        self.feed(H + "Stranger_1 joined the game", H + "<Stranger_1> hello secret", H + "Stranger_1 left the game")
        self.assertEqual((self.relay.queue, self.relay.online, self.relay._notices), ([], set(), []))
        # One line in the journal for the three (a minute apart at most), without the name or the text.
        self.assertEqual(self.logs, ["chat: a line from a player not on the allowlist was not shown"])
        self.relay._noted.clear()                                 # a minute later
        self.feed(H + "<Stranger_1> hello again")
        self.assertEqual(len(self.logs), 2)
        self.assertFalse(any("Stranger" in m or "secret" in m or "hello" in m for m in self.logs))

    def test_a_missed_join_is_no_silence(self):
        # The agent never saw Pip_Harlow come in (it started late, or the join was worded in a
        # way it doesn't know): what they say is shown all the same, and they are told.
        self.on()
        self.logs.clear()
        self.feed(H + "<Pip_Harlow> I never joined", H + "Pip_Harlow was slain by Zombie",
                  H + "Pip_Harlow has made the advancement [Stone Age]")
        self.assertEqual([(q["k"], q["who"], q["text"]) for q in self.relay.queue], [
            ("chat", "Pip_Harlow", "I never joined"), ("death", "Pip_Harlow", "was slain by Zombie"),
            ("adv", "Pip_Harlow", "has made the advancement [Stone Age]")])
        self.assertEqual(self.relay.online, {"pip_harlow"})
        self.assertEqual(self.logs, ["chat: a line from a player the agent has not seen join: shown"])   # once: now they are in
        self.turn()
        self.assertEqual([c[5] for c in self.tellraws()], ["Pip_Harlow"])        # the notice, once
        self.assertEqual(self.relay._notices, [])
        self.feed(H + "<Pip_Harlow> more")
        self.turn()
        self.assertEqual(len(self.tellraws()), 1)
        # A goodbye nobody saw the hello of is shown too, and counts nobody in.
        self.feed(H + "TamsinBee left the game")
        self.assertEqual((self.relay.queue[-1]["k"], self.relay.queue[-1]["who"]), ("leave", "TamsinBee"))
        self.assertEqual(self.relay.online, {"pip_harlow"})
        self.turn()
        self.assertEqual(len(self.tellraws()), 1)                                # and nobody is told goodbye

    def test_lines_relayed_are_counted_in_the_journal(self):
        self.on()
        self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> hello")
        self.assertFalse(any("relayed" in m for m in self.logs))                 # not before the database has them
        self.flush()
        self.assertEqual(self.logs[-1], "chat: 2 lines relayed")                 # the first ones at once
        self.feed(H + "<TamsinBee> one more")
        self.flush()
        self.turn()
        self.assertEqual(self.logs.count("chat: 3 lines relayed"), 0)            # then at most once a minute
        self.relay._said = (self.relay._said[0], self.relay._said[1] - 60)
        self.turn()
        self.turn()                                                              # ... and only when it has changed
        self.assertEqual([m for m in self.logs if "relayed" in m], ["chat: 2 lines relayed", "chat: 3 lines relayed"])

    def test_taken_off_the_allowlist_while_online(self):
        self.on()
        self.feed(H + "Pip_Harlow joined the game")
        self.relay.sync({"mc-chat": CFG}, PLAYERS[:1])
        self.feed(H + "<Pip_Harlow> still here")
        self.assertEqual([q["k"] for q in self.relay.queue], ["join"])

    def test_players_already_online_when_the_agent_starts(self):
        self.a._stats["led"] = {"run": self.run_id, "open": {"tamsinbee": 1, "not a name": 1}}
        self.on()
        self.logs.clear()
        self.feed(H + "<TamsinBee> I was here before you")
        self.assertEqual(([q["who"] for q in self.relay.queue], self.logs), (["TamsinBee"], []))   # known to be in
        # The ledger of another run says nothing about this one.
        self.assertEqual(self.a.chat_seed("2026-12-25T13:00:00Z"), set())
        self.a._stats["led"] = None
        self.assertEqual(self.a.chat_seed(self.run_id), set())

    def test_at_most_200_lines_stay(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game")
        self.feed(*[H + f"<TamsinBee> line {i}" for i in range(2, 201)])
        self.flush()
        self.assertEqual(len(self.store.names(sid, "lines")), 200)
        self.assertFalse(any("delete" in w for c in self.store.commits for w in c))
        self.feed(H + "<TamsinBee> line 201")
        self.flush()
        last = self.store.commits[-1]
        self.assertEqual([w.get("delete") or w["update"]["name"] for w in last],
                         [self.store.doc(f"sessions/{sid}/lines/0000000201"),
                          self.store.doc(f"sessions/{sid}/lines/0000000001")])
        self.feed(*[H + f"<TamsinBee> line {i}" for i in range(202, 331)])
        self.flush()
        names = self.store.names(sid, "lines")
        self.assertEqual((len(names), names[0], names[-1]), (200, "0000000131", "0000000330"))
        self.assertEqual(self.store.lines(sid)[-1]["text"], "line 330")
        self.assertTrue(all(len(c) <= 2 * self.a.CHAT_BATCH for c in self.store.commits))

    def test_database_away_keeps_200_and_catches_up(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game")
        self.flush()
        self.store.fail = True
        self.feed(*[H + f"<TamsinBee> line {i}" for i in range(1, 301)])     # never blocks, never raises
        self.assertFalse(self.relay.write_step())
        self.assertEqual(len(self.relay.queue), 200)
        self.assertEqual(self.turn(), self.a.CHAT_POLL)                       # polling fails quietly too
        self.store.fail = False
        self.flush()
        lines = self.store.lines(sid)
        self.assertEqual((len(lines), lines[0]["text"], lines[-1]["text"]), (200, "line 101", "line 300"))
        self.assertEqual([ln["n"] for ln in lines], list(range(2, 202)))      # numbered as they were written

    def test_handle_line_never_raises(self):
        self.on()
        self.relay.take = lambda *a: 1 / 0
        self.feed(H + "<TamsinBee> hello secret words")
        self.assertEqual(self.logs[-1], "chat: line: ZeroDivisionError")
        self.assertFalse(any("secret" in m for m in self.logs))

    def test_reads_the_log_itself_and_old_lines_are_never_replayed(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "latest.log")
            with open(path, "w") as f:
                f.write(H + "TamsinBee joined the game\n" + H + "<TamsinBee> said before the agent started\n")
            self.relay = self.new_relay(log_path=path)
            self.relay.read_log(self.now)                     # the chat is off: nothing is even opened
            self.assertIsNone(self.relay._tail)
            self.on()
            self.relay.read_log(self.now)
            self.assertEqual((self.relay.queue, self.relay.online), ([], set()))
            with open(path, "a") as f:
                f.write(H + "Pip_Harlow joined the game\n" + H + "<Pip_Harlow> hello\n" + H + "<TamsinBee> me too\n"
                        + "[12:00:01] [Server thread/INFO] [chatbridge/]: <Pip_Harlow> not me\n" + H + "<Pip_Harlow> half a li")
            self.relay.read_log(self.now)
            self.assertEqual([(q["k"], q["who"], q["text"]) for q in self.relay.queue],
                             [("join", "Pip_Harlow", ""), ("chat", "Pip_Harlow", "hello"),
                              ("chat", "TamsinBee", "me too")])   # in since before the agent looked
            # Switched off and on again: what was said in between is not shown afterwards.
            self.relay.sync({}, PLAYERS)
            self.relay.read_log(self.now)
            with open(path, "a") as f:
                f.write("ne\n" + H + "<Pip_Harlow> while it was off\n")
            self.relay.sync({"mc-chat": CFG}, PLAYERS)
            self.turn()
            self.relay.read_log(self.now)
            with open(path, "a") as f:
                f.write(H + "<Pip_Harlow> back on\n")
            self.relay.read_log(self.now)
            texts = [q["text"] for q in self.relay.queue]
            self.assertEqual((texts[-1], "while it was off" in texts, "half a line" in texts), ("back on", False, False))

    def test_the_backup_watch_is_not_in_the_chats_way(self):
        """Chat lines don't go through the backup watch any more: its console questions and its
        once-a-minute checks (up to 30 s each) can't hold a line up."""
        a = self.a
        self.on()
        a.CHAT = self.relay
        asked = []
        a.container_running = lambda: asked.append("running") or True
        a.online_players = lambda: asked.append("players") or 0
        a.put_guest = lambda *x, **k: True
        naps = []

        class Stop(Exception):
            pass

        def nap(s):
            naps.append(s)
            raise Stop()
        real_sleep = a.time.sleep
        a.time.sleep = nap
        self.addCleanup(setattr, a.time, "sleep", real_sleep)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "latest.log")
            open(path, "w").close()
            watch = a.BackupWatch(log_path=path, chg_file=os.path.join(d, "chg"))
            watch.read_lines()
            with open(path, "a") as f:
                f.write(H + "TamsinBee joined the game\n")
            with self.assertRaises(Stop):
                watch.run()
            self.assertLess(abs(watch.chg - time.time()), 5)     # the watch still does its own work
        self.assertEqual((asked, naps), (["running", "players"], [2]))
        self.assertEqual((self.relay.queue, self.relay.online), ([], set()))   # and hands the chat nothing
        self.assertIsInstance(watch, a.LogTail)                               # one reader, two users
        self.assertLessEqual(a.CHAT_LOOK, 0.5)
        self.assertEqual([t for t in ("run_log", "run_writer", "run_relay") if not hasattr(self.relay, t)], [])

    def test_the_clock_is_read_after_the_slow_parts(self):
        """A message is judged against the time it is fetched, not the time the turn began."""
        self.on()
        self.out(age=5)
        real = self.a.container_run

        def slow():
            self.now += 10                                    # docker took its time
            return real()
        self.a.container_run = slow
        real_time = self.a.time.time
        self.a.time.time = lambda: self.now
        self.addCleanup(setattr, self.a.time, "time", real_time)
        self.relay._checked = None
        self.relay.step()                                     # 15 s old by the time it is fetched
        self.assertEqual((self.cmds, self.store.names(self.relay.sid, "out")), ([], []))


# --------------------------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------------------------

class Sessions(Base):
    def leftover(self, sid="0ld5e55i0n000000", lines=450, outs=3):
        for i in range(1, lines + 1):
            self.store.put(f"sessions/{sid}/lines/{i:010d}", n=i, t=1, k="chat", who="TamsinBee", text="old")
        for i in range(outs):
            self.store.put(f"sessions/{sid}/out/{i:016x}", id=f"{i:016x}", name="TamsinBee", text="old", t=1)
        self.store.put("meta/current", sid=sid, at=1)
        return sid

    def test_a_new_session_wipes_the_one_before(self):
        old = self.leftover()
        self.on()
        sid = self.relay.sid
        self.assertNotEqual(sid, old)
        self.assertEqual((self.store.names(old, "lines"), self.store.names(old, "out")), ([], []))
        self.assertEqual(self.store.current(), {"sid": sid, "at": self.store.current()["at"]})
        self.assertLess(abs(self.store.current()["at"] - time.time()), 5)
        self.assertTrue(all(len(c) <= 200 for c in self.store.commits))
        asked = [q for q in self.store.queries if q[0] == "sessions/" + old]
        self.assertTrue(asked and all(q[4] for q in asked))               # names only: old text is never fetched
        # The wipe comes before the new session is named.
        named = [i for i, c in enumerate(self.store.commits) if "update" in c[0]]
        self.assertEqual(named, [len(self.store.commits) - 1])

    def test_a_name_in_meta_that_is_no_session_id_is_not_followed(self):
        self.store.put("meta/current", sid="../../other/place", at=1)
        self.on()
        self.assertEqual([q for q in self.store.queries if q[4]], [])       # nothing was looked up to delete
        self.assertEqual(self.store.current()["sid"], self.relay.sid)

    def test_a_new_server_run_is_a_new_session(self):
        self.on()
        first = self.relay.sid
        self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> hello")
        self.flush()
        self.out()
        self.run_id = "2026-12-25T13:30:00.000000000Z"      # a world switch: stopped and started between two looks
        self.relay.poll = lambda now: None
        self.turn()
        second = self.relay.sid
        self.assertNotIn(second, (first, None))
        self.assertEqual((self.store.names(first, "lines"), self.store.names(first, "out")), ([], []))
        self.assertEqual(self.store.current()["sid"], second)
        self.assertEqual(self.relay.online, set())           # nobody is in the new run yet
        self.feed(H + "<TamsinBee> am I still here?")           # they are: it is the join that was missed
        self.assertEqual(([q["text"] for q in self.relay.queue], self.relay.online), (["am I still here?"], {"tamsinbee"}))
        self.feed(H + "TamsinBee joined the game")
        self.flush()
        self.assertEqual([ln["n"] for ln in self.store.lines(second)], [1, 2])   # numbering starts again

    def test_the_same_run_keeps_its_session(self):
        self.on()
        sid, commits = self.relay.sid, len(self.store.commits)
        for _ in range(3):
            self.turn()
        self.assertEqual((self.relay.sid, len(self.store.commits)), (sid, commits))

    def test_docker_not_answering_changes_nothing(self):
        self.on()
        sid = self.relay.sid
        self.run_id = None
        self.turn()
        self.assertEqual((self.relay.sid, self.store.current()["sid"]), (sid, sid))

    def test_a_stopped_server_wipes_the_session(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> hello")
        self.flush()
        self.out()
        self.out("00000000000000ff", t=None)                 # one the polling never sees (no time): still wiped
        self.feed(H + "<TamsinBee> never written")
        self.run_id = ""
        self.assertEqual(self.turn(), self.a.CHAT_POLL_IDLE)
        self.assertEqual((self.store.names(sid, "lines"), self.store.names(sid, "out")), ([], []))
        self.assertEqual(self.store.current()["sid"], "")
        self.assertEqual((self.relay.sid, self.relay.queue, self.relay.online), (None, [], set()))
        self.assertEqual(self.tellraws()[1:], [])            # only the join notice; nothing is said after the stop
        # No session: lines are dropped and `out` isn't asked for.
        queries = len(self.store.queries)
        self.feed(H + "TamsinBee joined the game")
        self.turn()
        self.assertEqual((self.relay.queue, len(self.store.queries)), ([], queries))

    def test_a_stop_the_database_missed_is_finished_later(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game")
        self.flush()
        self.store.fail, self.run_id = True, ""
        self.turn()
        self.assertEqual((self.relay.sid, self.store.current()["sid"]), (None, sid))
        self.store.fail = False
        self.turn()
        self.assertEqual((self.store.names(sid, "lines"), self.store.current()["sid"]), ([], ""))
        # ... and it is not done a third time.
        commits = len(self.store.commits)
        self.turn()
        self.assertEqual(len(self.store.commits), commits)

    def test_no_session_until_the_database_takes_it(self):
        self.store.fail = True
        self.on()
        self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> hello")
        self.assertEqual((self.relay.sid, self.relay.queue), (None, []))
        self.store.fail = False
        self.turn()
        self.feed(H + "<TamsinBee> hello again")             # still known to be online from the join seen earlier
        self.flush()
        self.assertEqual([ln["text"] for ln in self.store.lines(self.relay.sid)], ["hello again"])

    def test_sigterm_at_shutdown_wipes_within_its_time(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> hello")
        self.flush()
        self.out()
        before = len(self.store.commits)
        threads = threading.active_count()
        with self.relay.lock:                                 # the main thread was stopped holding the lock
            with self.assertRaises(SystemExit) as stop:
                self.relay.on_signal(15, None)
        self.assertEqual(stop.exception.code, 0)
        self.assertEqual(threading.active_count(), threads)   # done right there, not handed to a thread
        self.assertEqual((self.store.names(sid, "lines"), self.store.names(sid, "out")), ([], []))
        self.assertEqual(self.store.current()["sid"], "")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "chat.json")))
        # The one commit that matters comes first: "no session" together with the lines written.
        first = self.store.commits[before]
        self.assertEqual(first[0]["update"]["name"], self.store.doc("meta/current"))
        self.assertEqual([w["delete"][-10:] for w in first[1:]], ["0000000001", "0000000002"])
        self.assertLessEqual(self.store.deadline - time.monotonic(), self.a.CHAT_STOP_SECONDS)
        self.assertLessEqual(self.a.CHAT_STOP_SECONDS, 8)
        # Nothing starts again while the agent is going down, and a second signal is ignored.
        self.relay.sync({"mc-chat": CFG}, PLAYERS)
        self.turn()
        self.feed(H + "<TamsinBee> hello?")
        self.assertEqual((self.relay.sid, self.relay.queue, self.relay.enabled), (None, [], False))
        self.assertIsNone(self.relay.on_signal(15, None))

    def test_sigterm_of_the_agent_alone_keeps_the_chat(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> hello")
        self.flush()
        self.stopping = False                                 # systemctl restart mc-agent, not a shutdown
        commits = len(self.store.commits)
        with self.assertRaises(SystemExit):
            self.relay.on_signal(15, None)
        self.assertEqual((len(self.store.commits), self.store.current()["sid"]), (commits, sid))
        self.assertEqual(len(self.store.lines(sid)), 2)
        self.assertEqual(self.note(), {"v": 1, "db": ["example-project", "mc-chat"], "run": self.run_id, "sid": sid,
                                       "n": 2, "told": [], "done": []})
        # The relay's own thread, still running for a moment, must not end the session either.
        self.assertEqual(self.turn(), self.a.CHAT_POLL_IDLE)
        self.assertEqual((len(self.store.commits), self.relay.sid), (commits, sid))

    def test_the_system_stopping_question(self):
        fresh, asked = load_agent(), []

        class R:
            returncode, stderr = 1, ""

        def run(args, timeout=120):
            asked.append((args, timeout))
            r = R()
            r.stdout = self.state
            return None if self.state is None else r
        fresh.run = run
        for self.state, want in (("stopping\n", True), ("running\n", False), ("degraded\n", False), ("", False),
                                 (None, False)):
            self.assertIs(fresh.system_stopping(), want, self.state)
        self.assertEqual(asked[0], (["systemctl", "is-system-running"], 2))

    def test_a_restarted_agent_carries_the_session_on(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> one", H + "<TamsinBee> two")
        self.flush()
        self.turn()                                           # the join notice
        self.assertEqual(self.note()["told"], ["tamsinbee"])
        self.cmds.clear()
        # A new agent process: nothing in memory, the note on disk, the same container run.
        self.a._stats["led"] = {"run": self.run_id, "open": {"tamsinbee": 1}}
        commits = len(self.store.commits)
        self.relay = self.new_relay()
        self.on()
        self.assertEqual((self.relay.sid, self.relay.n), (sid, 3))
        self.assertEqual(len(self.store.commits), commits)    # nothing wiped, nothing renamed
        self.assertIn("chat: session resumed", self.logs)
        self.feed(H + "<TamsinBee> three", H + "TamsinBee left the game", H + "TamsinBee joined the game")
        self.flush()
        self.turn()
        self.assertEqual([(ln["n"], ln["text"]) for ln in self.store.lines(sid)],
                         [(1, ""), (2, "one"), (3, "two"), (4, "three"), (5, ""), (6, "")])
        self.assertEqual(self.tellraws(), [])                 # already told in this session: not again

    def test_resuming_trusts_the_database_over_a_note_that_is_behind(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game", H + "<TamsinBee> one")
        self.flush()
        note = self.note()
        self.feed(H + "<TamsinBee> two", H + "<TamsinBee> three")
        self.flush()                                          # written, then the agent dies before noting it
        with open(os.path.join(self.tmp, "chat.json"), "w") as f:
            json.dump(note, f)
        self.relay = self.new_relay()
        self.on()
        self.assertEqual((self.relay.sid, self.relay.n), (sid, 4))
        self.assertIn((f"sessions/{sid}", "lines", "n", 1, True), self.store.queries)

    def test_anything_off_about_the_note_means_a_fresh_session(self):
        self.on()
        self.feed(H + "TamsinBee joined the game")
        self.flush()
        good = self.note()
        path = os.path.join(self.tmp, "chat.json")
        cases = {
            "another server run": dict(good, run="2026-12-25T13:00:00.000000000Z"),
            "another database": dict(good, db=["example-project", "other-db"]),
            "another session than the database names": dict(good, sid="0123456789abcdef"),
            "a bad session id": dict(good, sid="../../meta"),
            "a bad count": dict(good, n=-1),
            "a count as text": dict(good, n="1"),
            "a huge count": dict(good, n=10 ** 12),
            "a bad told list": dict(good, told=["@a"]),
            "told not a list": dict(good, told="tamsinbee"),
            "another version": dict(good, v=2),
            "not an object": [1, 2],
            "not json": "{nope",
            "missing": None,
        }
        for why, note in cases.items():
            before = self.store.current()["sid"]
            if note is None:
                os.remove(path)
            else:
                if isinstance(note, dict) and note.get("sid") == good["sid"]:
                    note = dict(note, sid=before)             # everything right but the one thing
                with open(path, "w") as f:
                    f.write(note if isinstance(note, str) else json.dumps(note))
            self.relay = self.new_relay()
            self.on()
            self.assertNotIn(self.relay.sid, (None, before), why)
            self.assertEqual((self.relay.n, self.store.names(before, "lines")), (0, []), why)
            self.assertEqual(self.store.current()["sid"], self.relay.sid, why)
            self.feed(H + "TamsinBee joined the game")
            self.flush()
        # A stop ends the note with the session.
        self.run_id = ""
        self.turn()
        self.assertFalse(os.path.exists(path))

    def test_resume_waits_for_the_database_rather_than_starting_over(self):
        self.on()
        sid = self.relay.sid
        self.feed(H + "TamsinBee joined the game")
        self.flush()
        self.relay = self.new_relay()
        self.store.fail = True
        self.on()
        self.assertIsNone(self.relay.sid)
        self.store.fail = False
        self.turn()
        self.assertEqual((self.relay.sid, self.relay.n, len(self.store.lines(sid))), (sid, 1, 1))

    def test_a_note_that_cannot_be_written_is_no_obstacle(self):
        def refuse(*x, **k):
            raise OSError("read-only")
        self.a.write_atomic = refuse
        self.on()
        self.feed(H + "TamsinBee joined the game")
        self.flush()
        self.assertEqual(len(self.store.lines(self.relay.sid)), 1)
        self.assertEqual([m for m in self.logs if "not noted" in m], ["chat: session not noted (OSError)"])

    def test_close_never_raises_and_does_not_wait_for_a_stuck_commit(self):
        self.on()
        self.store.fail = True
        self.relay._io.acquire()                             # a commit that never comes back
        started = time.monotonic()
        self.relay.close(limit=0.3)
        self.assertLess(time.monotonic() - started, 2)
        self.assertIsNone(self.relay.sid)

        def broken():
            raise ZeroDivisionError()
        self.a.system_stopping = broken
        self.relay.close()
        self.assertEqual(self.logs[-1], "chat: stop: ZeroDivisionError")

    def test_a_request_never_runs_past_the_stop_deadline(self):
        store = self.a.ChatStore("example-project", "mc-chat")
        store._token, store._token_until = "t" * 30, time.monotonic() + 100
        store.deadline = time.monotonic() - 1
        called = []
        real = self.a.urllib.request.urlopen
        self.a.urllib.request.urlopen = lambda *x, **k: called.append(1)
        self.addCleanup(setattr, self.a.urllib.request, "urlopen", real)
        with self.assertRaises(self.a.ChatDown):
            store.commit([])
        self.assertEqual(called, [])


# --------------------------------------------------------------------------------------------
# The page's messages
# --------------------------------------------------------------------------------------------

class Outgoing(Base):
    def setUp(self):
        super().setUp()
        self.on()
        self.sid = self.relay.sid

    def test_a_good_message_is_said_and_written_in_one_commit(self):
        oid = self.out(name="tamsinbee", text="hello \"friends\" \u00e9")
        before = len(self.store.commits)
        self.turn()
        said = json.dumps([{"text": "[web] TamsinBee: ", "color": "aqua"},
                           {"text": "hello \"friends\" \u00e9", "color": "white"}])
        self.assertEqual(self.cmds, [["docker", "exec", "mc", "rcon-cli", "tellraw", "@a", said]])
        self.assertTrue(said.isascii() and said.startswith("[{"))
        self.assertEqual(len(self.store.commits), before)               # the writer does it, in the lines' order
        self.assertEqual(self.store.names(self.sid, "out"), [oid])
        self.flush()
        self.assertEqual(len(self.store.commits), before + 1)
        commit = self.store.commits[-1]
        self.assertEqual([sorted(w) for w in commit], [["update"], ["delete"]])
        self.assertEqual(commit[1]["delete"], self.store.doc(f"sessions/{self.sid}/out/{oid}"))
        self.assertEqual(self.store.names(self.sid, "out"), [])
        line = self.store.lines(self.sid)[0]
        self.assertEqual((line["n"], line["k"], line["who"], line["text"], line["id"]),
                         (1, "web", "TamsinBee", "hello \"friends\" \u00e9", oid))

    def test_only_plain_text_parts_reach_the_game(self):
        for text in ['{"text":"x","clickEvent":{"action":"run_command","value":"/op x"}}', "@a @e[type=!player]",
                     '"},{"selector":"@a"},{"text":"', "\\u00a7cred \\n", "/op TamsinBee", "x" * 100]:
            self.cmds.clear()
            self.out(os.urandom(8).hex(), text=text)
            self.turn()
            parts = json.loads(self.cmds[0][6])
            self.assertEqual(parts, [{"text": "[web] TamsinBee: ", "color": "aqua"}, {"text": text, "color": "white"}])
            self.assertEqual(len(self.cmds[0]), 7)
            self.flush()

    def test_what_is_refused_is_deleted_and_never_said(self):
        cases = {
            "upper case id": dict(oid="0123456789ABCDEF"),
            "short id": dict(oid="0123"),
            "long id": dict(oid="0123456789abcdef0"),
            "not hex": dict(oid="0123456789abcdeg"),
            "id field differs": dict(id="fedcba9876543210"),
            "no id field": dict(id=None),
            "unknown name": dict(name="Stranger_1"),
            "bad name": dict(name="Tamsin Bee"),
            "selector name": dict(name="@a"),
            "no name": dict(name=None),
            "name not text": dict(name=7),
            "too old": dict(age=13),
            "as old as the page waits": dict(age=30),
            "from the future": dict(age=-121),
            "no time": dict(t=None),
            "time as text": dict(t="1800000000000"),
            "empty": dict(text=""),
            "blank": dict(text="   "),
            "only control characters": dict(text="\u200b\u202e\x07"),
            "too long": dict(text="x" * 101),
            "far too long": dict(text="x" * 5000),
            "line break": dict(text="hello\nthere"),
            "carriage return": dict(text="hello\rthere"),
            "line separator": dict(text="hello\u2028there"),
            "no text": dict(text=None),
            "text not text": dict(text=5),
        }
        for why, kw in cases.items():
            if kw.get("t", 0) is None:
                # Without a time the query (ordered by t) never returns it: hand it over directly.
                oid = "0123456789abcdef"
                name = self.store.doc(f"sessions/{self.sid}/out/{oid}")
                self.store.docs[name] = self.a.fs_fields({"id": oid, "name": "TamsinBee", "text": "hi"})
                self.relay.out_one(self.store, self.sid, {"name": name, "fields": self.store.docs[name]}, self.now)
            else:
                self.out(**kw)
                self.turn()
            self.assertEqual(self.store.names(self.sid, "out"), [], why)
            self.assertEqual((self.cmds, self.relay.queue, self.relay._pending), ([], [], set()), why)
        self.flush()
        self.assertEqual(self.store.lines(self.sid), [])

    def test_just_inside_the_limits(self):
        for i, kw in enumerate((dict(age=11), dict(age=-119), dict(text="x" * 100), dict(text="  padded  "),
                                dict(text="tab\there"), dict(name="PIP_HARLOW"))):
            self.out(f"{i:016x}", **kw)
        self.turn()
        self.assertEqual(len(self.cmds), 6)
        self.flush()
        lines = self.store.lines(self.sid)                    # oldest first; the one from "the future" last
        self.assertEqual([ln["text"] for ln in lines][2:4], ["padded", "tab here"])
        self.assertEqual((lines[4]["who"], lines[5]["id"]), ("Pip_Harlow", f"{1:016x}"))

    def test_oldest_first_ten_at_a_time(self):
        for i in range(12):
            self.out(f"{i:016x}", text=f"m{i}", age=10 - i * 0.5)
        self.turn()
        self.assertEqual([json.loads(c[6])[1]["text"] for c in self.cmds], [f"m{i}" for i in range(10)])
        self.assertEqual(self.store.queries[-1], (f"sessions/{self.sid}", "out", "t", 10, False))

    def test_never_the_same_id_twice(self):
        oid = self.out()
        self.turn()
        self.turn()                                           # looked again before the writer got to it
        self.assertEqual((len(self.cmds), len(self.relay.queue), self.store.names(self.sid, "out")), (1, 1, [oid]))
        self.flush()
        self.out(text="the same id again, other words")       # the page (or anyone with its key) writes it again
        self.turn()
        self.flush()
        self.assertEqual((len(self.cmds), self.store.names(self.sid, "out")), (1, []))
        self.assertEqual(len(self.store.lines(self.sid)), 1)

    def test_forty_a_minute_is_the_backstop(self):
        for i in range(45):
            self.out(f"{i:016x}", text=f"m{i}", age=10 - i * 0.1)
        for _ in range(5):
            self.turn()
            self.flush()
        self.assertEqual(len(self.cmds), 40)
        self.assertEqual(self.store.names(self.sid, "out"), [])                 # the rest: deleted, not kept
        self.assertEqual([ln["text"] for ln in self.store.lines(self.sid)], [f"m{i}" for i in range(40)])
        # The owner can see why five went missing: one line, no text, not five.
        self.assertEqual([m for m in self.logs if "not sent" in m],
                         ["chat: a web message was not sent: over the limit of 40 a minute"])
        self.now += 61
        self.out("00000000000000aa", text="a minute later")
        self.turn()
        self.assertEqual(len(self.cmds), 41)
        # Above the page's own 30 a minute, whose minute starts at another moment: an honest 31st passes.
        self.assertGreater(self.a.CHAT_SENDS, 30)

    def test_not_sent_on_the_page_is_always_true(self):
        """The page says NOT SENT at 30 s. The age is measured right before the console command,
        and that command's own limit is added: together well under 30 s."""
        a = self.a
        self.assertLess(a.CHAT_OUT_OLD + a.CHAT_SAY_TIMEOUT, 25)
        for i in range(3):
            self.out(f"{i:016x}", text=f"m{i}", age=11 - i)                     # all fine when fetched

        def slow(args, timeout=120):
            self.cmds.append((args, timeout))
            self.now += 9                                                       # the console took 9 s over it

            class R:
                returncode, stdout, stderr = 0, "", ""
            return R()
        a.run_maybe = slow
        self.relay.step(lambda: self.now)
        # The first was said; by then the others were 19 and 18 s old: dropped, not said late.
        self.assertEqual([json.loads(c[0][6])[1]["text"] for c in self.cmds], ["m0"])
        self.assertEqual(self.cmds[0][1], a.CHAT_SAY_TIMEOUT)
        self.flush()
        self.assertEqual(([ln["text"] for ln in self.store.lines(self.sid)], self.store.names(self.sid, "out")),
                         (["m0"], []))

    def test_a_handled_id_is_remembered_for_150_seconds(self):
        said = self.out("00000000000000a1")
        dropped = self.out("00000000000000a2", name="Stranger_1")
        self.turn()
        self.flush()
        self.assertEqual((len(self.cmds), self.store.names(self.sid, "out")), (1, []))
        self.assertEqual(self.note()["done"], [[said, int(self.now)], [dropped, int(self.now)]])
        # The page function writes the same ids again (a browser that didn't hear the answer), this
        # time both in order: neither is said, both documents go.
        self.now += 100
        self.out(said, text="again")
        self.out(dropped, text="again")
        self.turn()
        self.flush()
        self.assertEqual((len(self.cmds), self.store.names(self.sid, "out"), len(self.store.lines(self.sid))),
                         (1, [], 1))
        # After 150 s the id is forgotten (the page gave up on it long before).
        self.now += 51
        self.out(said, text="much later")
        self.turn()
        self.assertEqual(len(self.cmds), 2)
        self.assertEqual(self.a.CHAT_DONE_KEEP, 150)

    def test_the_memory_of_handled_ids_is_bounded(self):
        a = self.a
        for i in range(a.CHAT_DONE_MOST + 20):
            name = self.store.doc(f"sessions/{self.sid}/out/{i:016x}")
            self.relay.out_one(self.store, self.sid, {"name": name, "fields": {}}, self.now)
        self.assertEqual(len(self.relay._done), a.CHAT_DONE_MOST)
        self.assertNotIn(f"{0:016x}", self.relay._done)                         # the oldest went
        self.assertIn(f"{a.CHAT_DONE_MOST + 19:016x}", self.relay._done)
        # An id that isn't one is never remembered.
        name = self.store.doc(f"sessions/{self.sid}/out/not-an-id")
        self.relay.out_one(self.store, self.sid, {"name": name, "fields": {}}, self.now)
        self.assertNotIn("not-an-id", self.relay._done)
        self.assertLess(len(json.dumps(self.note())), 100000)                   # and the note stays readable

    def test_a_restarted_agent_does_not_say_one_twice(self):
        oid = self.out()
        self.turn()                                           # said; the agent dies before the line is written
        self.assertEqual((len(self.cmds), self.store.names(self.sid, "out")), (1, [oid]))
        self.relay = self.new_relay()
        self.on()
        self.assertEqual(self.relay.sid, self.sid)
        self.turn()
        self.assertEqual((len(self.cmds), self.store.names(self.sid, "out")), (1, []))
        # A note with a bad list of ids is no note at all.
        path = os.path.join(self.tmp, "chat.json")
        good = self.note()
        for bad in ([["xyz", 1]], [[oid, "1"]], [[oid]], "x", [[oid, 1]] * (self.a.CHAT_DONE_MOST + 1), None):
            with open(path, "w") as f:
                json.dump(dict(good, sid=self.store.current()["sid"], done=bad), f)
            self.relay = self.new_relay()
            self.on()
            self.assertEqual(self.relay.n, 0, repr(bad)[:30])
            self.assertNotEqual(self.relay.sid, good["sid"])

    def test_the_game_refusing_means_no_line(self):
        self.rc = 1                                           # rcon-cli: the server isn't taking commands
        self.out()
        self.turn()
        self.flush()
        self.assertEqual((len(self.cmds), self.store.names(self.sid, "out"), self.store.lines(self.sid)), (1, [], []))
        self.rc, self.answer = 0, "none"                      # docker didn't run at all
        self.out("00000000000000ab")
        self.turn()
        self.assertEqual((self.store.names(self.sid, "out"), self.relay.queue), ([], []))
        self.assertEqual([m for m in self.logs if "web message" in m],
                         ["chat: a web message was not sent: the server did not take it"])   # once a minute
        self.assertFalse(any("hello" in m for m in self.logs))

    def test_a_message_players_may_have_seen_is_shown_as_sent(self):
        self.answer = self.a.TIMED_OUT                        # sent to the console; no answer in time
        oid = self.out()
        self.turn()
        self.turn()
        self.assertEqual(len(self.cmds), 1)                   # and never tried a second time
        self.flush()
        line = self.store.lines(self.sid)[0]
        self.assertEqual((line["k"], line["id"], self.store.names(self.sid, "out")), ("web", oid, []))
        self.assertEqual([m for m in self.logs if "web message" in m],
                         ["chat: the server did not answer a web message in time: it is shown as sent"])

    def test_run_maybe_tells_a_timeout_from_a_command_that_never_started(self):
        a = load_agent()
        a.log = self.logs.append
        self.assertEqual(a.run_maybe([sys.executable, "-c", "print(5)"], 10).stdout, "5\n")
        self.assertIs(a.run_maybe([sys.executable, "-c", "import time; time.sleep(5)"], 0.2), a.TIMED_OUT)
        self.assertIsNone(a.run_maybe(["/no/such/program-here"], 5))
        a.run_maybe = lambda args, timeout: a.TIMED_OUT
        self.assertEqual(a.chat_say("TamsinBee", "hi"), "unknown")
        a.run_maybe = lambda args, timeout: None
        self.assertEqual(a.chat_say("TamsinBee", "hi"), "no")

    def test_a_document_that_cannot_be_named_is_left_alone(self):
        for name in (self.store.doc("sessions/other/out/0123456789abcdef"), self.store.doc("meta/current"),
                     self.store.doc(f"sessions/{self.sid}/out/a/b"), None, 7):
            commits = len(self.store.commits)
            self.relay.out_one(self.store, self.sid, {"name": name, "fields": {}}, self.now)
            self.assertEqual((len(self.store.commits), self.cmds), (commits, []))

    def test_polling_follows_who_is_online(self):
        self.assertEqual(self.turn(), self.a.CHAT_POLL_IDLE)
        self.feed(H + "TamsinBee joined the game")
        self.assertTrue(self.relay._wake.is_set())            # the relay's thread is woken for the notice
        self.assertEqual(self.turn(), self.a.CHAT_POLL)
        self.feed(H + "TamsinBee left the game")
        self.assertEqual(self.turn(), self.a.CHAT_POLL_IDLE)
        self.assertEqual((self.a.CHAT_POLL, self.a.CHAT_POLL_IDLE), (1, 5))

    def test_join_notice(self):
        self.feed(H + "TamsinBee joined the game", H + "Stranger_1 joined the game")
        self.assertEqual(self.cmds, [])                       # not from the log thread
        self.turn()
        self.assertEqual(self.cmds, [["docker", "exec", "mc", "rcon-cli", "tellraw", "TamsinBee", json.dumps(
            {"text": "Chat here also shows on the server's web page, to the owner and moderators who sign in there.",
             "color": "yellow"})]])
        self.turn()
        self.assertEqual(len(self.cmds), 1)

        def broken(args, timeout=120):
            raise ZeroDivisionError()
        self.a.run = broken
        self.assertFalse(self.a.chat_notice("TamsinBee"))     # never raises
        self.assertFalse(self.a.chat_notice("@a"))
        self.assertIn("notice not sent", self.logs[-1])

    def test_join_notice_once_a_session(self):
        for _ in range(3):
            self.feed(H + "TamsinBee joined the game", H + "TamsinBee left the game")
            self.turn()
        self.feed(H + "Pip_Harlow joined the game")
        self.turn()
        self.assertEqual([c[5] for c in self.tellraws()], ["TamsinBee", "Pip_Harlow"])
        self.assertEqual(self.note()["told"], ["pip_harlow", "tamsinbee"])
        # A new server run is a new session: told again.
        self.run_id = "2026-12-25T15:00:00.000000000Z"
        self.turn()
        self.feed(H + "TamsinBee joined the game")
        self.turn()
        self.assertEqual(len(self.tellraws()), 3)

    def test_join_notice_only_while_the_page_really_has_the_chat(self):
        # The database is away: the page shows nothing, so nobody is told it does.
        self.store.fail = True
        self.relay._ok_at -= self.a.CHAT_FRESH + 1            # ... and has been for a while
        self.feed(H + "TamsinBee joined the game")
        self.turn()
        self.assertEqual(self.tellraws(), [])
        # Back again: told at the next join (the missed notice is not sent late).
        self.store.fail = False
        self.turn()
        self.assertEqual(self.tellraws(), [])
        self.feed(H + "TamsinBee left the game", H + "TamsinBee joined the game")
        self.turn()
        self.assertEqual(len(self.tellraws()), 1)
        # The server didn't take the notice: not counted as told.
        self.rc = 1
        self.feed(H + "Pip_Harlow joined the game")
        self.turn()
        self.rc = 0
        self.feed(H + "Pip_Harlow left the game", H + "Pip_Harlow joined the game")
        self.turn()
        self.assertEqual([c[5] for c in self.tellraws()], ["TamsinBee", "Pip_Harlow", "Pip_Harlow"])
        # No session (server stopped, or the session could not be started): no notice.
        self.run_id = ""
        self.turn()
        self.feed(H + "TamsinBee joined the game")
        self.turn()
        self.assertEqual(len(self.tellraws()), 3)


# --------------------------------------------------------------------------------------------
# Minecraft 26: the lines a real vanilla 26.4.1 server wrote (addresses taken out)
# --------------------------------------------------------------------------------------------

M26 = [
    "[02:00:57] [User Authenticator #1/INFO]: UUID of player HallowedYves is 022746fe-fae9-4f4b-a6d2-6d716d3f9f13",
    "[02:01:00] [Server thread/INFO]: HallowedYves[/IP] logged in with entity id 56 at "
    "(54.54641876041028, 100.0, -212.2610283291661)",
    "[02:01:00] [Server thread/INFO]: System chat: HallowedYves joined the game",
    "[02:02:05] [Server thread/INFO]: System chat: kitashi69 joined the game",
    "[02:06:31] [Server thread/INFO]: <HallowedYves> hi bb",
    "[02:07:30] [Server thread/INFO]: <kitashi69> what da",
]
S26 = "[02:10:00] [Server thread/INFO]: "
M26_LATER = [
    S26 + "System chat: kitashi69 was doomed to fall by Creeper",
    S26 + "System chat: kitashi69 has made the advancement [Sweet Dreams]",
    S26 + "HallowedYves lost connection: Disconnected",
    S26 + "System chat: HallowedYves left the game",
    S26 + "System chat: [Rcon: Stopping the server]",
]
PLAYERS26 = [{"name": "HallowedYves", "op": True}, {"name": "kitashi69", "op": False}]


class Minecraft26(Base):
    def shown(self):
        return [(q["k"], q["who"], q["text"]) for q in self.relay.queue]

    def test_the_transcript_in_order(self):
        self.on(PLAYERS26)
        self.logs.clear()
        self.feed(*M26)
        self.assertEqual(self.shown(), [("join", "HallowedYves", ""), ("join", "kitashi69", ""),
                                        ("chat", "HallowedYves", "hi bb"), ("chat", "kitashi69", "what da")])
        self.assertEqual(self.relay.online, {"hallowedyves", "kitashi69"})
        self.feed(*M26_LATER)
        self.assertEqual(self.shown()[4:], [("death", "kitashi69", "was doomed to fall by Creeper"),
                                            ("adv", "kitashi69", "has made the advancement [Sweet Dreams]"),
                                            ("leave", "HallowedYves", "")])
        self.assertEqual(self.relay.online, {"kitashi69"})
        self.assertEqual(self.logs, [])                           # nothing dropped, nothing gone wrong
        sid = self.relay.sid
        self.flush()
        self.assertEqual([ln["k"] for ln in self.store.lines(sid)], ["join", "join", "chat", "chat", "death", "adv", "leave"])
        self.assertEqual(self.logs, ["chat: 7 lines relayed"])
        self.turn()
        self.assertEqual(sorted(c[5] for c in self.tellraws()), ["HallowedYves", "kitashi69"])   # each told once

    def test_what_is_no_chat_line(self):
        p = self.a.chat_parse
        for line in (M26[0], M26[1], M26[1].replace("/IP", "/203.0.113.7:51234"), M26_LATER[2], M26_LATER[4]):
            self.assertIsNone(p(line), line)
        for line in (S26 + "System chat:kitashi69 joined the game", S26 + "system chat: kitashi69 joined the game",
                     S26 + "[Not Secure] System chat: kitashi69 joined the game", S26 + "System chat: ",
                     "[02:10:00] [Async Chat Thread - #1/INFO]: System chat: kitashi69 joined the game",
                     "[02:10:00] [Server thread/WARN]: System chat: [Server] hello",
                     "[02:10:00] [Server thread/ERROR]: System chat: [Server] hello",
                     "[02:10:00] [Server thread/INFO] [chatbridge/]: System chat: [Server] hello",
                     "[02:10:00 INFO]: System chat: kitashi69 joined the game"):
            self.assertIsNone(p(line), line)
        # Anything else after the prefix is the server's, never a player's (see ServerLines).
        for said in ("System chat: kitashi69 joined the game", " kitashi69 joined the game", "<kitashi69> hello",
                     "[kitashi69] joined the game", "* kitashi69 left the game",
                     "kitashi69 lost connection: Disconnected"):
            self.assertEqual(p(S26 + "System chat: " + said), ("sys", "", said.strip()), said)

    def test_what_operators_and_commands_write_is_never_a_players_line(self):
        # Of these wordings only "System chat: [Rcon: Stopping the server]" is from the live 26.4.1
        # log. The rest are the game's known formats for /say (console, a player, rcon) and /me,
        # with the 26 prefix put where that line shows the server puts it, and one 1.20-style
        # line; they are not evidenced on 26. A chat-shaped line WITH the prefix is not a
        # player's chat either: a player's own line never has it.
        self.on(PLAYERS26)
        self.feed(M26[2])                                         # HallowedYves is in
        before = self.shown()
        self.logs.clear()
        for said in ("System chat: [Rcon: Stopping the server]", "System chat: [Server] hello",
                     "System chat: [HallowedYves] hello", "System chat: * HallowedYves waves",
                     "System chat: [Rcon] hi", "[Not Secure] [Server] hi", "[Server] hi", "[HallowedYves] hi",
                     "* HallowedYves waves", "System chat: <HallowedYves> hi",
                     "System chat: [Not Secure] <HallowedYves> hi", "[Not Secure] System chat: <HallowedYves> hi",
                     "System chat: [Server] HallowedYves joined the game",
                     "System chat: [HallowedYves] kitashi69 was slain by Zombie",
                     "System chat: * HallowedYves has made the advancement [Sweet Dreams]"):
            line = S26 + said
            got = self.a.chat_parse(line)                         # nothing, or a System line with no name
            self.assertTrue(got is None or (got[0], got[1]) == ("sys", ""), line)
            self.assertIsNone(self.a.JOIN_RE.fullmatch(line), line)
            self.feed(line)
        after = self.shown()[len(before):]
        self.assertTrue(after)                                    # shown, as System
        self.assertEqual({(k, who) for k, who, _ in after}, {("sys", "")})
        self.assertNotIn("Stopping the server", " ".join(t for _, _, t in after))   # the agent's own housekeeping
        self.assertNotIn("kitashi69", self.relay.online)          # and nobody is counted in because a line named them
        # What can be made to look real (docs/WEB-CHAT.md, "What a line can be trusted for"): an
        # operator's or command block's output that the server logs as a bare announcement.
        # Never a chat line.
        self.assertEqual(self.a.chat_parse(S26 + "System chat: kitashi69 joined the game")[0], "join")

    def test_a_player_typing_the_servers_words_is_only_chat(self):
        self.on(PLAYERS26)
        for text in ("System chat: HallowedYves joined the game", "System chat: HallowedYves left the game",
                     "System chat: HallowedYves was doomed to fall by Creeper",
                     "System chat: HallowedYves has made the advancement [Sweet Dreams]"):
            line = "[02:08:00] [Server thread/INFO]: <kitashi69> " + text
            self.assertEqual(self.a.chat_parse(line), ("chat", "kitashi69", text))
            self.assertIsNone(self.a.JOIN_RE.fullmatch(line))
            self.assertEqual(self.a._events(line.encode()), [])
            self.feed(line)
        self.assertEqual({(k, who) for k, who, _ in self.shown()}, {("chat", "kitashi69")})
        self.assertEqual(self.relay.online, {"kitashi69"})        # HallowedYves is not in because someone said so

    def test_the_join_was_missed(self):
        # What the live server showed: no join recognised, and then nothing at all on the page.
        self.on(PLAYERS26)
        self.feed(M26[4], M26[5])
        self.assertEqual(self.shown(), [("chat", "HallowedYves", "hi bb"), ("chat", "kitashi69", "what da")])
        self.assertTrue(any("has not seen join" in m for m in self.logs))
        self.assertFalse(any("Hallowed" in m or "kitashi" in m or "hi bb" in m for m in self.logs))

    def test_play_time_and_the_change_marker_see_the_joins(self):
        a = self.a
        data = "\n".join(M26 + M26_LATER).encode()
        self.assertEqual(a._events(data), [("HallowedYves", "joined"), ("kitashi69", "joined"), ("HallowedYves", "left")])
        watch = a.BackupWatch(log_path=os.path.join(self.tmp, "latest.log"), chg_file=os.path.join(self.tmp, "chg"))
        for line, moved in ((M26[1], False), (M26[4], False), (M26_LATER[2], False), (M26_LATER[4], False),
                            (M26[2], True), (M26_LATER[3], True)):
            watch.chg = 0
            watch.handle_line(line, 5000)
            self.assertEqual(watch.chg == 5000, moved, line)

    def test_the_older_wording_still_works(self):
        p = self.a.chat_parse
        for head in (H, FORGE):
            self.assertEqual(p(head + "TamsinBee joined the game"), ("join", "TamsinBee", ""))
            self.assertEqual(p(head + "TamsinBee left the game"), ("leave", "TamsinBee", ""))
            self.assertEqual(p(head + "TamsinBee was doomed to fall by Creeper"),
                             ("death", "TamsinBee", "was doomed to fall by Creeper"))
            self.assertEqual(p(head + "TamsinBee has made the advancement [Sweet Dreams]"),
                             ("adv", "TamsinBee", "has made the advancement [Sweet Dreams]"))
            self.assertEqual(p(head + "<TamsinBee> hi"), ("chat", "TamsinBee", "hi"))
            self.assertEqual(self.a._events((head + "TamsinBee joined the game").encode()), [("TamsinBee", "joined")])
        self.assertEqual(self.a._events(b"[12:00:00 INFO]: TamsinBee left the game"), [("TamsinBee", "left")])   # Paper


class ServerLines(Base):
    """Kind "sys": what the server itself announces, shown with no name.

    From the live 26.4.1 log come only "System chat: [Rcon: Stopping the server]" and the join,
    leave, death and advancement lines (M26, M26_LATER). Every other wording here is one of the
    game's known formats (/say from the console, a player or rcon; /me; an operator's command
    feedback), with the 26 prefix where those live lines show the server puts it."""

    def shown(self):
        return [(q["k"], q["who"], q["text"]) for q in self.relay.queue]

    def test_minecraft_26(self):
        p = self.a.chat_parse
        self.assertIsNone(p(S26 + "System chat: [Rcon: Stopping the server]"))        # housekeeping (live line)
        self.assertIsNone(p(S26 + "System chat: [Rcon: Saved the game]"))
        for said in ("[Server] hello", "[HallowedYves] hello", "* HallowedYves waves", "[Rcon] hi",
                     "[HallowedYves: Set the time to 1000]", "<HallowedYves> hi", "[Not Secure] <HallowedYves> hi",
                     "The server will restart soon", "HallowedYves did something no death says"):
            self.assertEqual(p(S26 + "System chat: " + said), ("sys", "", said), said)
        # The player's kinds are what they were.
        self.assertEqual(p(M26[2]), ("join", "HallowedYves", ""))
        self.assertEqual(p(M26[4]), ("chat", "HallowedYves", "hi bb"))
        self.assertEqual(p(M26_LATER[0]), ("death", "kitashi69", "was doomed to fall by Creeper"))
        self.assertEqual(p(M26_LATER[1]), ("adv", "kitashi69", "has made the advancement [Sweet Dreams]"))
        self.assertEqual(p(M26_LATER[3]), ("leave", "HallowedYves", ""))
        # The relay's own words coming back, if the game logs them: not shown twice.
        self.assertIsNone(p(S26 + "System chat: [web] HallowedYves: hello from the page"))
        self.assertIsNone(p(S26 + "System chat: " + self.a.CHAT_NOTICE))

    def test_before_26_only_the_forms_say_and_me_write(self):
        p = self.a.chat_parse
        for head in (H, FORGE):
            for said in ("[Server] hi", "[TamsinBee] hi", "[Rcon] hi", "* TamsinBee waves"):
                self.assertEqual(p(head + said), ("sys", "", said), said)
                self.assertEqual(p(head + "[Not Secure] " + said), ("sys", "", said), said)
            for line in ("Saved the game", "There are 2 of a max of 20 players online: a, b", "[Rcon: Saved the game]",
                         "[TamsinBee: Set the time to 1000]", "TamsinBee lost connection: Disconnected",
                         "Done (3.2s)! For help, type \"help\"", "Preparing spawn area: 80%", "[x] hi", "*TamsinBee waves",
                         "TamsinBee[/203.0.113.7:51234] logged in with entity id 1 at (1.0, 2.0, 3.0)"):
                self.assertIsNone(p(head + line), line)
        for line in ("[12:00:00] [Server thread/WARN]: [Server] hi", "[12:00:00] [Server thread/ERROR]: * TamsinBee waves",
                     "[12:00:00] [Async Chat Thread - #1/INFO]: [Server] hi", "[12:00:00 INFO]: [Server] hi",
                     "[12:00:00] [Server thread/INFO] [chatbridge/]: [Server] hi"):
            self.assertIsNone(p(line), line)

    def test_text_is_cleaned_capped_and_addresses_go(self):
        p = self.a.chat_parse
        self.assertEqual(p(S26 + "System chat: [Server] \x1b[31mred\x1b[0m \u202eevil\u200b"), ("sys", "", "[Server] red evil"))
        self.assertEqual(len(p(S26 + "System chat: " + "x" * 400)[2]), 256)
        self.assertIsNone(p(S26 + "System chat: \u200b\u202e"))
        for addr in ADDRESSES:
            got = p(S26 + "System chat: [Server] join " + addr + " now")
            self.assertEqual(got[:2], ("sys", ""))
            self.assertIn("[ip]", got[2])
            self.assertFalse(self.a.IP4_RE.search(got[2]) or self.a.IP6_RE.search(got[2]), addr)
        self.assertEqual(p(H + "[Server] at 203.0.113.7"), ("sys", "", "[Server] at [ip]"))

    def test_shown_with_no_name_and_nobody_counted_in_or_told(self):
        self.on(PLAYERS26)
        self.logs.clear()
        self.feed(S26 + "System chat: [Server] hello", S26 + "System chat: * HallowedYves waves",
                  S26 + "System chat: <HallowedYves> hi", S26 + "System chat: [HallowedYves: Set the time to 1000]",
                  S26 + "System chat: [Rcon: Stopping the server]", S26 + "System chat: Stranger_1 joined the game")
        self.assertEqual(self.shown(), [("sys", "", "[Server] hello"), ("sys", "", "* HallowedYves waves"),
                                        ("sys", "", "<HallowedYves> hi"), ("sys", "", "[HallowedYves: Set the time to 1000]")])
        self.assertEqual((self.relay.online, self.relay._notices), (set(), []))
        self.assertEqual(self.logs, ["chat: a line from a player not on the allowlist was not shown"])
        sid = self.relay.sid
        self.flush()
        self.turn()
        self.assertEqual(self.tellraws(), [])
        raw = self.store.docs[self.store.doc(f"sessions/{sid}/lines/0000000003")]
        self.assertEqual(set(raw), {"n", "t", "k", "who", "text", "expireAt"})
        self.assertEqual((raw["k"], raw["who"], raw["text"]),
                         ({"stringValue": "sys"}, {"stringValue": ""}, {"stringValue": "<HallowedYves> hi"}))
        # A real chat line from the same player is still theirs.
        self.feed(M26[4])
        self.assertEqual(self.shown()[-1], ("chat", "HallowedYves", "hi bb"))
        self.assertEqual(self.relay.online, {"hallowedyves"})

    def test_at_most_twenty_a_minute(self):
        self.on(PLAYERS26)
        self.logs.clear()
        for i in range(30):
            self.feed(S26 + f"System chat: [Server] secret number {i}")
        self.assertEqual(len(self.shown()), self.a.CHAT_SYS_MOST)
        self.assertEqual(self.a.CHAT_SYS_MOST, 20)
        self.assertEqual(self.logs, ["chat: a server announcement was not shown: over the limit of 20 a minute"])
        self.feed(M26[4])                                         # a player's chat is not held back by it
        self.assertEqual(self.shown()[-1][0], "chat")
        self.now += 61
        self.feed(S26 + "System chat: [Server] a minute later")
        self.assertEqual(self.shown()[-1], ("sys", "", "[Server] a minute later"))
        self.assertFalse(any("secret" in m for m in self.logs))

    def test_no_session_no_line(self):
        self.store.fail = True
        self.on(PLAYERS26)
        self.feed(S26 + "System chat: [Server] hello")
        self.assertEqual(self.relay.queue, [])
        self.assertIn("chat: a line was not shown: no chat session with the database yet", self.logs)


# --------------------------------------------------------------------------------------------
# The REST client and the token
# --------------------------------------------------------------------------------------------

class Http:
    """A fake urlopen: answers by URL, and remembers every request."""

    def __init__(self):
        self.calls, self.token = [], {"access_token": "ya29." + "s3cr3t" * 8, "expires_in": 3600, "token_type": "Bearer"}
        self.answers = {}

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append((req.get_method(), url, dict(req.header_items()), req.data, timeout))
        answer = self.token if url.endswith("/service-accounts/default/token") else self.answers.get(url, {})
        if isinstance(answer, int):
            raise urllib.error.HTTPError(url, answer, "secret detail", {}, None)
        if isinstance(answer, Exception):
            raise answer
        return Body(answer if isinstance(answer, bytes) else json.dumps(answer).encode())


class Body(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Client(Base):
    BASE = "https://firestore.googleapis.com/v1/" + ROOT_DOCS
    TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"

    def setUp(self):
        super().setUp()
        self.http = Http()
        real = self.a.urllib.request.urlopen
        self.a.urllib.request.urlopen = self.http
        self.addCleanup(setattr, self.a.urllib.request, "urlopen", real)
        self.real = self.a.ChatStore("example-project", "mc-chat")

    def test_requests(self):
        s, calls = self.real, self.http.calls
        writes = [{"update": {"name": s.doc("meta/current"), "fields": self.a.fs_fields({"sid": "abc", "at": 5})}},
                  {"delete": s.doc("sessions/abc/lines/0000000001")}]
        s.commit(writes)
        self.assertEqual(calls[0][:2], ("GET", self.TOKEN_URL))
        self.assertEqual(calls[0][2].get("Metadata-flavor"), "Google")
        method, url, headers, data, timeout = calls[1]
        self.assertEqual((method, url), ("POST", self.BASE + ":commit"))
        self.assertEqual(headers["Authorization"], "Bearer " + self.http.token["access_token"])
        self.assertEqual(json.loads(data), {"writes": writes})
        self.assertEqual(writes[0]["update"]["fields"], {"sid": {"stringValue": "abc"}, "at": {"integerValue": "5"}})
        self.http.answers[self.BASE + "/sessions/abc:runQuery"] = [
            {"document": {"name": s.doc("sessions/abc/out/x"), "fields": {}}, "readTime": "t"}, {"readTime": "t"}, 7]
        self.assertEqual(s.run_query("sessions/abc", "out", order="t", limit=10),
                         [{"name": s.doc("sessions/abc/out/x"), "fields": {}}])
        self.assertEqual(json.loads(calls[2][3]), {"structuredQuery": {
            "from": [{"collectionId": "out"}], "limit": 10,
            "orderBy": [{"field": {"fieldPath": "t"}, "direction": "ASCENDING"}]}})
        s.run_query("sessions/abc", "lines", limit=200, names_only=True)
        self.assertEqual(json.loads(calls[3][3]), {"structuredQuery": {
            "from": [{"collectionId": "lines"}], "limit": 200, "select": {"fields": [{"fieldPath": "__name__"}]}}})
        self.http.answers[self.BASE + "/meta/current"] = {"name": "n", "fields": {
            "sid": {"stringValue": "abc"}, "at": {"integerValue": "12"}, "when": {"timestampValue": "2026-12-25T00:00:00Z"},
            "odd": {"integerValue": "1e9"}, "flag": {"booleanValue": True}, "junk": 5}}
        self.assertEqual(s.get("meta/current"), {"sid": "abc", "at": 12})
        self.assertEqual(calls[4][:2], ("GET", self.BASE + "/meta/current"))
        self.http.answers[self.BASE + "/meta/current"] = 404
        self.assertIsNone(s.get("meta/current"))
        self.assertTrue(all(c[4] is not None and c[4] <= 5 for c in calls))            # every request has a short limit
        self.assertEqual(sum(1 for c in calls if c[1] == self.TOKEN_URL), 1)           # the token is kept
        self.assertEqual(self.logs, [])

    def test_token_is_fetched_again_a_minute_before_it_ends(self):
        s = self.real
        s.commit([])
        self.assertAlmostEqual(s._token_until - time.monotonic(), 3540, delta=5)
        s._token_until = time.monotonic() - 1
        s.commit([])
        self.assertEqual(sum(1 for c in self.http.calls if c[1] == self.TOKEN_URL), 2)

    def test_no_token_backs_off_and_never_raises_out_of_the_relay(self):
        for answer in (404, urllib.error.URLError("down"), TimeoutError("slow"), b"not json", {"access_token": 5},
                       {"access_token": "short", "expires_in": 3600}, {"access_token": "x" * 40, "expires_in": "soon"},
                       {"access_token": "x" * 30 + "\nInjected: header", "expires_in": 3600}):
            with self.subTest(answer=repr(answer)[:40]):
                self.http.calls.clear()
                self.logs.clear()
                self.http.token = answer
                relay = self.a.ChatRelay(threads=False)                               # the real client
                relay.sync({"mc-chat": CFG}, PLAYERS)
                self.logs.clear()
                for _ in range(5):
                    relay._checked = None
                    self.assertEqual(relay.step(self.now), self.a.CHAT_POLL_IDLE)     # no session, no exception
                    relay.handle_line(H + "TamsinBee joined the game", self.now)
                    self.assertTrue(relay.write_step())
                self.assertEqual(len(self.http.calls), 1)                             # asked once, then left alone
                self.assertEqual(len(self.logs), 2)                                   # and said once
                self.assertIn("no access token", self.logs[0])
                self.assertEqual(self.logs[1], "chat: a line was not shown: no chat session with the database yet")
                self.assertIsNone(relay.sid)
                relay.store._token_retry = time.monotonic() - 1                       # 30 s later
                relay._checked = None
                relay.step(self.now)
                self.assertEqual(len(self.http.calls), 2)
                self.assertEqual(len(self.logs), 2)                                   # the same trouble: not said again
        self.assertEqual(self.a.CHAT_TOKEN_BACKOFF, 30)

    def test_database_trouble_is_logged_once_a_kind_without_secrets(self):
        s = self.real
        self.http.answers[self.BASE + ":commit"] = 403
        for _ in range(3):
            with self.assertRaises(self.a.ChatDown):
                s.commit([{"delete": s.doc("sessions/abc/out/0123456789abcdef")}])
        self.http.answers[self.BASE + ":commit"] = urllib.error.URLError("no route to secret-host")
        with self.assertRaises(self.a.ChatDown):
            s.commit([])
        self.http.answers[self.BASE + ":commit"] = b"<html>"
        with self.assertRaises(self.a.ChatDown):
            s.commit([])
        self.assertEqual(self.logs, ["chat: the database answered 403", "chat: the database can't be reached (URLError)",
                                     "chat: the database can't be reached (JSONDecodeError)"])
        self.http.answers[self.BASE + ":commit"] = {}
        s.commit([])
        self.http.answers[self.BASE + ":commit"] = 403
        with self.assertRaises(self.a.ChatDown):
            s.commit([])
        self.assertEqual(len(self.logs), 4)                    # said again after it had worked in between
        joined = " ".join(self.logs)
        self.assertFalse("s3cr3t" in joined or "secret" in joined or "ya29" in joined)

    def test_a_refused_token_is_dropped(self):
        s = self.real
        self.http.answers[self.BASE + ":commit"] = 401
        with self.assertRaises(self.a.ChatDown):
            s.commit([])
        self.http.answers[self.BASE + ":commit"] = {}
        s.commit([])
        self.assertEqual(sum(1 for c in self.http.calls if c[1] == self.TOKEN_URL), 2)

    def test_a_whole_round_through_the_real_client(self):
        """Session start, one line, and the stop, as requests: nothing but the token and Firestore."""
        relay = self.a.ChatRelay(threads=False)
        relay.sync({"mc-chat": CFG}, PLAYERS)
        self.http.answers[self.BASE + "/meta/current"] = 404
        relay.step(self.now)
        sid = relay.sid
        self.assertRegex(sid, r"^[0-9a-f]{16}\Z")
        relay.handle_line(H + "TamsinBee joined the game", self.now)
        relay.handle_line(H + "<TamsinBee> hello s3cret words", self.now)
        self.assertTrue(relay.write_step())
        relay.close()
        hosts = {c[1].split("/")[2] for c in self.http.calls}
        self.assertEqual(hosts, {"metadata.google.internal", "firestore.googleapis.com"})
        bodies = [json.loads(c[3]) for c in self.http.calls if c[1] == self.BASE + ":commit"]
        self.assertEqual(bodies[0]["writes"][0]["update"]["fields"]["sid"], {"stringValue": sid})
        self.assertEqual([w["update"]["name"] for w in bodies[1]["writes"]],
                         [f"{ROOT_DOCS}/sessions/{sid}/lines/000000000{i}" for i in (1, 2)])
        self.assertEqual(bodies[2]["writes"][0]["update"]["fields"]["sid"], {"stringValue": ""})
        self.assertFalse(any("s3cret" in m or "hello" in m for m in self.logs))


class Wiring(unittest.TestCase):
    def test_startup_script_blocks_the_metadata_server_but_not_dns_and_proves_both(self):
        with open(os.path.join(ROOT, "scripts", "startup.sh.tftpl")) as f:
            sh = f.read()
        helper = sh[sh.index("<<'MC_BLOCK_SCRIPT'"):sh.index("\nMC_BLOCK_SCRIPT\n")]
        # One chain of our own, replaced whole: DNS (udp and tcp 53) returns, then the drop. In that order.
        fill = helper[helper.index("fill() {"):helper.index("complete() {")]
        rules = ['"-A $CHAIN -p udp -m udp --dport 53 -j RETURN"', '"-A $CHAIN -p tcp -m tcp --dport 53 -j RETURN"',
                 '"-A $CHAIN -j DROP" COMMIT | iptables-restore -w 5 --noflush']
        self.assertEqual(sorted(rules, key=fill.index), rules)
        self.assertIn('":$CHAIN - [0:0]"', fill)
        self.assertIn("IP=169.254.169.254\nCHAIN=MC-METADATA\n", helper)
        # Jumped to for that address only, looked for before it is added; the old plain DROP is taken
        # out, and only after ours is in front of it.
        jump = 'ipt -t "$1" -C "$2" -d "$IP" -j "$CHAIN" 2>/dev/null || ipt -t "$1" -I "$2" 1 -d "$IP" -j "$CHAIN"'
        old = 'ipt -t "$1" -D "$2" -d "$IP" -j DROP'
        self.assertLess(fill.index("iptables-restore"), fill.index(jump))
        self.assertLess(fill.index(jump), fill.index(old))
        self.assertIn("fill raw PREROUTING", helper)          # holds whatever Docker's firewall is
        self.assertIn("fill filter DOCKER-USER", helper)
        # The check covers every rule, their number, the drop being last, and no old DROP left.
        check = helper[helper.index("complete() {"):helper.index('case "$1:$2" in')]
        for part in ('-C "$2" -d "$IP" -j "$CHAIN"', '-C "$CHAIN" -p udp -m udp --dport 53 -j RETURN',
                     '-C "$CHAIN" -p tcp -m tcp --dport 53 -j RETURN', '-C "$CHAIN" -j DROP', "-eq 3", '*"-j DROP") ;;',
                     '! ipt -t "$1" -C "$2" -d "$IP" -j DROP'):
            self.assertIn(part, check)
        # A chain Docker doesn't jump to is not counted.
        self.assertIn("check:docker) ipt -C FORWARD -j DOCKER-USER 2>/dev/null && complete filter DOCKER-USER ;;", helper)
        unit = sh[sh.index("mc-metadata-block.service <<'EOF'"):sh.index("systemctl enable mc-metadata-block")]
        self.assertIn("Before=docker.service", unit)
        self.assertIn("ExecStart=/usr/local/sbin/mc-metadata-block\n", unit)
        # The effect is tested from a container, after the image is there and before the server starts,
        # without downloading anything.
        order = ["systemctl enable --now docker", "/usr/local/sbin/mc-metadata-block ||",
                 "/usr/local/sbin/mc-metadata-block check raw", "/usr/local/sbin/mc-metadata-block check docker",
                 "mc-agent render", 'compose -f "$MNT/compose.yml" pull', "MD_NET=$(docker inspect",
                 'docker network inspect "$MD_NET" >/dev/null 2>&1 || MD_NET=bridge', "MD_CONTROL=$(md_probe host)",
                 'MD_TEST=$(md_probe "$MD_NET")', 'compose -f "$MNT/compose.yml" up -d']
        self.assertEqual(sorted(order, key=sh.index), order)
        self.assertIn('docker run --rm --pull never --network "$1" --entrypoint /bin/bash "$MC_IMAGE" -c', sh)
        self.assertIn("getent hosts sessionserver.mojang.com", sh)
        # On the network the server's container is on (the compose project's), not just Docker's default
        # bridge; a name that isn't a plain network name, or no container yet, means the default bridge.
        self.assertIn("{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' mc", sh)
        self.assertIn('case "$MD_NET" in ""|*[!A-Za-z0-9_.-]*) MD_NET=bridge ;; esac', sh)
        self.assertIn("/dev/tcp/169.254.169.254/80", sh)
        probe = sh[sh.index('case "$MD_CONTROL" in'):sh.index('docker compose -f "$MNT/compose.yml" up -d')]
        port, dns = probe.split('case "$MD_TEST" in\n  *MC_PROBE_DNS_OK*')
        self.assertEqual(port.count("md_unproven"), 3)        # reached it / didn't run / the test itself broke
        self.assertEqual(port.count("proven (a test container could not reach"), 1)
        # A failed lookup is loud and never stops the boot, and is never read as "reachable".
        self.assertEqual((dns.count("WARNING:"), dns.count("md_unproven"), dns.count("exit")), (3, 0, 0))
        self.assertNotIn("DNS", port)
        # Refusing: only the metadata server's own 404 means "no service account"; a container Docker
        # already restarted is stopped before the script gives up.
        refuse = sh[sh.index("md_unproven() {"):sh.index("\n}\n", sh.index("md_unproven() {"))]
        self.assertIn('if [ "$MD_SA" = no ]; then', refuse)
        carry_on, give_up = refuse.split("\n  else\n")
        self.assertLess(give_up.index("docker stop -t 60 mc"), give_up.index("exit 1"))
        self.assertNotIn("exit", carry_on)
        self.assertNotIn("docker stop", carry_on)
        self.assertIn('MD_SA=yes\n', sh)
        self.assertIn('case "$SA_ANSWER" in *" 404"*) MD_SA=no ;; esac', sh)
        self.assertIn("fd20:ce::254", sh)                     # why IPv4 is enough is written down
        # Terraform reads ${...} and %{...}: the new parts add only the image's name.
        new = sh[sh.index("# --- 2b."):sh.index("# --- 3.")] + sh[sh.index("mark pulled"):]
        self.assertEqual(new.count("${"), 1)
        self.assertIn("MC_IMAGE='${mc_image}'\n", new)
        self.assertNotIn("%{", new)

    def test_do_run_makes_the_relay_but_starts_nothing(self):
        a = load_agent()
        with tempfile.TemporaryDirectory() as d:
            a.ARMED = a.RUN_DIR = d
            a.APPLIED = os.path.join(d, "applied.json")
            a.CHG_FILE = os.path.join(d, "chg")
            a.STATS = os.path.join(d, "stats.json")
            a.save_applied({"rev": 3, "world": "world", "players": PLAYERS})
            # do_run starts the backup watch and the positions loop on daemon threads that nothing
            # stops; with sleep stubbed out (helpers does that for the whole process) they would spin
            # for the rest of the test run, reporting into the void. Neither is this test's subject.
            a.BackupWatch.run = lambda watch: None
            a.positions_loop = lambda: None
            a.run = lambda args, timeout=120: None
            for name in ("report", "boot_step", "stats_step", "logs_step"):
                setattr(a, name, lambda *x, **k: None)
            a.WaypointBook.sync = lambda *x, **k: None
            a.parse_export = lambda raw: None

            class Stop(Exception):
                pass
            turns = []

            def attributes(etag=None, wait=55):
                turns.append(1)
                if len(turns) > 2:
                    raise Stop()
                return {"mc-config": json.dumps({"v": 1, "rev": 3})}, "e"
            a.get_attributes = attributes
            a.load_cfg = lambda attrs: {"rev": 3, "world": "world", "worlds": {}, "players": PLAYERS, "delete": []}
            threads = threading.active_count()
            with self.assertRaises(Stop):
                a.do_run()
            self.assertIsInstance(a.CHAT, a.ChatRelay)
            self.assertEqual(a.CHAT.allowed, {"tamsinbee": "TamsinBee", "pip_harlow": "Pip_Harlow"})
            self.assertFalse(a.CHAT.enabled or a.CHAT._started)
            self.assertLessEqual(threading.active_count(), threads + 1)   # at most the (stubbed) backup watch
            self.assertFalse([t.name for t in threading.enumerate() if t.name.startswith("chat-")])


if __name__ == "__main__":
    unittest.main()
