"""Backup rules shared by the page and the backup function (functions/main.py).

Pure logic only: no Google modules and no network, so the unit tests cover it
directly. main.py makes the API calls.

A backup is a snapshot of the world disk named
``mc-world-YYYYMMDD-HHMMSS-<reason>`` and labelled ``mc-backup=world``. Its
labels carry everything the rules need:

* ``mc-reason``: why it was taken (REASONS).
* ``mc-chg``: the VM agent's change marker when it was taken (the unix time of
  the last change the agent saw: a player online, a join, a world switch).
* ``mc-live``: "1" if the server was running (crash-consistent, at most one
  autosave behind), "0" if the VM was off (exact).
* ``mc-world``: the current world's name, for the list.
* ``mc-restore`` / ``mc-restore-at``: on the snapshot being restored *from*,
  the state of that restore (pending, done, failed) and when it was asked for.
"""

import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import quote

KIND_LABEL, KIND = "mc-backup", "world"
REASON_LABEL = "mc-reason"
CHG_LABEL = "mc-chg"
LIVE_LABEL = "mc-live"
WORLD_LABEL = "mc-world"
RESTORE_LABEL = "mc-restore"
RESTORE_AT_LABEL = "mc-restore-at"
# On the world disk: the newest change marker the backup function has seen
# (guest attributes vanish when the VM stops, so it is kept here).
SEEN_LABEL = "mc-seen-chg"

REASONS = ("hourly", "shutdown", "manual", "pre-switch", "pre-delete", "pre-restore", "chat")
# Reasons the page may ask for (the others are decided by the backup function).
PAGE_REASONS = ("manual", "pre-switch", "pre-delete")
RESTORE_STATES = ("pending", "done", "failed")
# Used with fullmatch; \Z (not $), since "$" would accept a trailing newline.
SNAP_RE = re.compile(r"^mc-world-[0-9]{8}-[0-9]{6}-(?:" + "|".join(REASONS) + r")\Z")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}\Z")
EXPORT_ID_RE = re.compile(r"^[a-f0-9]{16}\Z")
MAX_BACKUPS = 300  # never create more than this many (a runaway guard)
# Of the backups asked for in chat, only this many newest are kept "because they are recent".
# (One per 10 minutes for 48 hours would be 288 and fill MAX_BACKUPS; older ones can still be
# kept as a day's or a week's backup.)
MAX_CHAT_KEPT = 12
UNFINISHED_KEEP = 86400  # a snapshot that isn't READY is left alone this long, then pruned
MAX_PRUNE = 20     # deletions per run


def _int(v, lo=0, hi=2**53):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def label_int(labels, key):
    v = labels.get(key, "")
    return int(v) if isinstance(v, str) and v.isdigit() and len(v) <= 15 else 0


def snap_name(reason, now):
    assert reason in REASONS
    return "mc-world-" + datetime.fromtimestamp(int(now), timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + reason


def pre_restore_name(restore_at):
    """The backup taken just before a restore; fixed by when the restore was asked for, so a retry reuses it."""
    return snap_name("pre-restore", restore_at)


def _parse_ts(ts):
    try:
        return int(datetime.fromisoformat(ts).timestamp())
    except (TypeError, ValueError):
        return 0


def clean_snapshot(raw, disk_suffix):
    """One snapshot from the API as a backup record; None unless it is one of ours for this disk."""
    if not isinstance(raw, dict):
        return None
    name, labels = raw.get("name"), raw.get("labels")
    if not isinstance(name, str) or not SNAP_RE.fullmatch(name) or not isinstance(labels, dict):
        return None
    if labels.get(KIND_LABEL) != KIND or not str(raw.get("sourceDisk", "")).endswith(disk_suffix):
        return None
    world = labels.get(WORLD_LABEL)
    size = raw.get("storageBytes")
    gb = raw.get("diskSizeGb")
    return {
        "name": name,
        "at": _parse_ts(raw.get("creationTimestamp")),
        "reason": name.split("-", 4)[4],
        "chg": label_int(labels, CHG_LABEL),
        "live": labels.get(LIVE_LABEL) == "1",
        "world": world if isinstance(world, str) and NAME_RE.fullmatch(world) else None,
        "ready": raw.get("status") == "READY",
        "failed": raw.get("status") == "FAILED",
        "mb": int(size) // 1_000_000 if isinstance(size, str) and size.isdigit() and len(size) <= 15 else None,
        "disk_gb": int(gb) if isinstance(gb, str) and gb.isdigit() and len(gb) <= 6 else None,
        "restore": labels.get(RESTORE_LABEL) if labels.get(RESTORE_LABEL) in RESTORE_STATES else None,
        "restore_at": label_int(labels, RESTORE_AT_LABEL),
        "labels": {k: v for k, v in labels.items() if isinstance(k, str) and isinstance(v, str)},
        "fingerprint": raw.get("labelFingerprint"),
        "url": raw.get("selfLink"),
    }


def clean_marker(v):
    """The agent's guest attribute mc/backup: {"at", "chg", "req"}; None if it isn't valid."""
    if not isinstance(v, dict):
        return None
    at, chg, req = _int(v.get("at")), _int(v.get("chg")), _int(v.get("req"))
    if at is None or chg is None:
        return None
    return {"at": at, "chg": chg, "req": req or 0}


def max_chg(snaps, offline_only=False):
    """The newest change marker a backup holds. A FAILED snapshot holds nothing."""
    return max((s["chg"] for s in snaps if not s["failed"] and not (offline_only and s["live"])), default=0)


def due(now, running, marker, seen, snaps, interval, chat_cooldown):
    """Which automatic backup is due now, if any: "chat", "hourly", "shutdown" or None.

    running: the VM is up and `marker` is its agent's fresh report (else None).
    seen: the newest change marker recorded on the disk.
    Nothing is due unless the world changed since the last backup.
    """
    if running:
        if not marker:
            return None
        chats = [s["at"] for s in snaps if s["reason"] == "chat"]
        req = marker["req"]
        # An operator typed !backup: honoured once, while fresh, and at most once per cooldown.
        if req > max(chats, default=0) and now - req < 3600 and now - max(chats, default=0) >= chat_cooldown:
            return "chat"
        last = max((s["at"] for s in snaps if not s["failed"]), default=0)
        if marker["chg"] > max_chg(snaps) and now - last >= interval:
            return "hourly"
        return None
    # Off: one exact backup if anything changed since the last one taken while off.
    return "shutdown" if seen > max_chg(snaps, offline_only=True) else None


def worth_taking(reason, chg, live, snaps):
    """Should a backup the page asked for be taken? Manual: always. Before a switch/delete: only if changed."""
    if reason == "manual" or not [s for s in snaps if not s["failed"]]:
        return True
    return chg > max_chg(snaps, offline_only=not live)


def prune(snaps, now, keep_hours, keep_days, keep_weeks, keep_min=2):
    """Names to delete. Kept: everything younger than keep_hours (of the ones asked for in chat,
    only the MAX_CHAT_KEPT newest); the newest backup of each UTC day for keep_days; the newest
    of each ISO week for keep_weeks; the keep_min newest whatever their age; anything a restore
    is using. Only READY backups count for any of that: one that is still being made is left
    alone for a day, and one that never finished (FAILED) is then deleted like any other."""
    ordered = sorted(snaps, key=lambda s: (s["at"], s["name"]), reverse=True)
    good = [s for s in ordered if s["ready"]]
    keep = {s["name"] for s in good[:max(0, keep_min)]}
    days, weeks, chats = set(), set(), 0
    for s in ordered:
        age = now - s["at"]
        if not s["ready"]:
            if age < UNFINISHED_KEEP or s["restore"] == "pending":
                keep.add(s["name"])
            continue
        d = datetime.fromtimestamp(s["at"], timezone.utc)
        day, week = d.date(), tuple(d.isocalendar()[:2])
        recent = age < keep_hours * 3600
        if recent and s["reason"] == "chat":
            chats += 1
            recent = chats <= MAX_CHAT_KEPT
        if recent or s["restore"] == "pending":
            keep.add(s["name"])
        if day not in days:
            days.add(day)
            if age < keep_days * 86400:
                keep.add(s["name"])
        if week not in weeks:
            weeks.add(week)
            if age < keep_weeks * 7 * 86400:
                keep.add(s["name"])
    pending = [s for s in snaps if s["restore"] == "pending"]
    for p in pending:  # the backup taken before a running restore
        keep.add(pre_restore_name(p["restore_at"]))
    return [s["name"] for s in reversed(ordered) if s["name"] not in keep][:MAX_PRUNE]


def public(s):
    """What the owner's Backups list shows for one backup."""
    return {"name": s["name"], "at": s["at"], "reason": s["reason"], "world": s["world"], "mb": s["mb"],
            "live": s["live"], "ready": s["ready"]}


# ---- signed URLs for the world .zip (V4, signed through IAM signBlob) -------

GCS_HOST = "storage.googleapis.com"
EXPORT_PREFIX = "exports/"
OBJECT_RE = re.compile(r"^exports/[a-z0-9][a-z0-9-]{1,31}-[0-9]{8}-[0-9]{6}-[a-f0-9]{16}\.zip\Z")


def export_object(world, export_id, now):
    assert NAME_RE.fullmatch(world) and EXPORT_ID_RE.fullmatch(export_id)
    stamp = datetime.fromtimestamp(int(now), timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{EXPORT_PREFIX}{world}-{stamp}-{export_id}.zip"


def signed_url(sign, signer_email, bucket, obj, method, expires, now, headers=None, query=None):
    """A V4 signed URL. `sign(bytes) -> signature bytes` (RSA-SHA256 by signer_email's key)."""
    assert OBJECT_RE.fullmatch(obj) and method in ("GET", "PUT") and 0 < expires <= 3600
    t = datetime.fromtimestamp(int(now), timezone.utc)
    stamp, day = t.strftime("%Y%m%dT%H%M%SZ"), t.strftime("%Y%m%d")
    scope = f"{day}/auto/storage/goog4_request"
    hdrs = {"host": GCS_HOST, **{k.lower(): v for k, v in (headers or {}).items()}}
    signed = ";".join(sorted(hdrs))
    q = {"X-Goog-Algorithm": "GOOG4-RSA-SHA256", "X-Goog-Credential": f"{signer_email}/{scope}",
         "X-Goog-Date": stamp, "X-Goog-Expires": str(int(expires)), "X-Goog-SignedHeaders": signed,
         **(query or {})}
    cq = "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in sorted(q.items()))
    uri = "/" + bucket + "/" + quote(obj, safe="/")
    canonical = "\n".join([method, uri, cq, "".join(f"{k}:{hdrs[k]}\n" for k in sorted(hdrs)), signed,
                           "UNSIGNED-PAYLOAD"])
    to_sign = "\n".join(["GOOG4-RSA-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    return f"https://{GCS_HOST}{uri}?{cq}&X-Goog-Signature={sign(to_sign.encode()).hex()}"
