"""Start page and budget kill switch for the on-demand Minecraft VM.

Two Cloud Functions (2nd gen, i.e. Cloud Run services) share this source:

* ``page``: HTTP. Serves a tiny page plus a JSON API. Callers prove who they are
  with the ``X-Key`` header, which the page reads from the URL *fragment*
  (``#k=...``). Fragments are never sent to the server, so the token does not
  appear in request logs. START_TOKEN may view and start; OWNER_TOKEN may also
  stop, and start despite the budget-lock label (once the page is reachable
  again after an apply).
* ``budget_stop``: Pub/Sub (billing budget notifications). Once actual spend
  reaches the budget it stops the VM, closes the page to everyone (owner
  included) and labels the VM budget-locked; under budget it undoes both.
  Each step is attempted even if an earlier one fails.

Both talk to the Compute Engine REST API with their own service accounts, which
hold only instance-level permissions on this one VM (see page.tf / budget.tf).
"""

import base64
import hmac
import json
import os
import threading
import time
from datetime import datetime

import functions_framework
import google.auth
from google.auth.transport.requests import AuthorizedSession

PROJECT = os.environ["PROJECT"]
ZONE = os.environ["ZONE"]
INSTANCE = os.environ["INSTANCE"]
ZONE_URL = f"https://compute.googleapis.com/compute/v1/projects/{PROJECT}/zones/{ZONE}"
INSTANCE_URL = f"{ZONE_URL}/instances/{INSTANCE}"

LOCK_LABEL = "mc-budget-lock"

SPOT_SCHEDULING = {
    "provisioningModel": "SPOT",
    "preemptible": True,
    "automaticRestart": False,
    "onHostMaintenance": "TERMINATE",
    "instanceTerminationAction": "STOP",
}
STANDARD_SCHEDULING = {
    "provisioningModel": "STANDARD",
    "preemptible": False,
    "automaticRestart": True,
    "onHostMaintenance": "MIGRATE",
}

# Error codes Compute Engine uses when a zone has no capacity for the request.
CAPACITY_CODES = (
    "ZONE_RESOURCE_POOL_EXHAUSTED",
    "ZONE_RESOURCE_POOL_EXHAUSTED_WITH_DETAILS",
    "RESOURCE_POOL_EXHAUSTED",
    "STOCKOUT",
)

_session = None
_session_lock = threading.Lock()


class ComputeError(Exception):
    pass


class OpTimeout(ComputeError):
    """An operation was still running when its wait budget ran out."""


def _api(method, url, timeout=15, **kwargs):
    global _session
    with _session_lock:
        if _session is None:
            creds, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            _session = AuthorizedSession(creds)
    resp = _session.request(method, url, timeout=timeout, **kwargs)
    if resp.status_code >= 400:
        raise ComputeError(f"{method} {url.rsplit('/', 1)[-1]}: HTTP {resp.status_code}: {resp.text[:500]}")
    return resp.json()


def get_instance():
    return _api("GET", INSTANCE_URL)


def _op_errors(op):
    return (op.get("error") or {}).get("errors") or []


# Per-operation wait budgets (seconds). The longest start chain is setLabels +
# setScheduling + start + setScheduling + start: 45+45+75+45+75 = 285 s of
# waiting, plus at most 10 s of HTTP overshoot per wait and 15 s per request
# (3 gets + 5 posts) = 285 + 50 + 120 = 455 s, inside the 540 s request
# timeout in page.tf. A wait that runs out raises OpTimeout; nothing carries
# on with a step still pending.
QUICK_OP = 45
START_OP = 75


def wait_op(op, timeout, what):
    """Poll a zonal operation until DONE; raise OpTimeout if it takes too long."""
    deadline = time.time() + timeout
    while op.get("status") != "DONE":
        if time.time() >= deadline:
            raise OpTimeout(f"{what} still {op.get('status')} after {timeout}s")
        time.sleep(2)
        op = _api("GET", f"{ZONE_URL}/operations/{op['name']}", timeout=10)
    return op


def run_op(method, suffix, body=None, timeout=QUICK_OP):
    op = _api(method, f"{INSTANCE_URL}/{suffix}", json=body)
    return wait_op(op, timeout, suffix)


def is_capacity_error(op):
    for err in _op_errors(op):
        code = err.get("code", "")
        msg = err.get("message", "").lower()
        if any(c in code for c in CAPACITY_CODES) or "enough resources" in msg:
            return True
    return False


def raise_on_error(op, what):
    errs = _op_errors(op)
    if errs:
        raise ComputeError(f"{what} failed: " + "; ".join(
            f"{e.get('code')}: {e.get('message')}" for e in errs))


def set_labels(inst, labels):
    op = run_op("POST", "setLabels", {
        "labels": labels,
        "labelFingerprint": inst["labelFingerprint"],
    })
    raise_on_error(op, "setLabels")


# --------------------------------------------------------------------------
# Start page
# --------------------------------------------------------------------------

START_TOKEN = os.environ.get("START_TOKEN", "")
OWNER_TOKEN = os.environ.get("OWNER_TOKEN", "")
WANT_SPOT = os.environ.get("SPOT", "true").lower() == "true"
MC_PORT = int(os.environ.get("MC_PORT", "25565"))
START_COOLDOWN = int(os.environ.get("START_COOLDOWN_SECONDS", "300"))
MAX_STARTS_PER_HOUR = int(os.environ.get("MAX_STARTS_PER_HOUR", "4"))

# In-memory start log. max_instance_count = 1, so this is global while the
# instance is warm, but it resets when the function scales to zero. The
# cooldown below uses the VM's own lastStartTimestamp, which survives that.
_starts = []
_starts_lock = threading.Lock()
# Serialises start/stop so two clicks cannot race each other.
_action_lock = threading.Lock()

RUNNING_STATES = {"PROVISIONING", "STAGING", "RUNNING", "REPAIRING"}
BUSY_STATES = {"STOPPING", "SUSPENDING", "SUSPENDED"}


def role_for(key):
    if not key or len(key) > 256:  # cheap reject before any comparison
        return None
    key = key.encode()
    if OWNER_TOKEN and hmac.compare_digest(key, OWNER_TOKEN.encode()):
        return "owner"
    if START_TOKEN and hmac.compare_digest(key, START_TOKEN.encode()):
        return "friend"
    return None


def _parse_ts(ts):
    try:
        return datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return 0.0


def describe(inst, role):
    status = inst.get("status", "UNKNOWN")
    nat_ip = None
    for nic in inst.get("networkInterfaces", []):
        for ac in nic.get("accessConfigs", []):
            nat_ip = nat_ip or ac.get("natIP")
    address = None
    if status == "RUNNING" and nat_ip:
        address = nat_ip if MC_PORT == 25565 else f"{nat_ip}:{MC_PORT}"
    sched = inst.get("scheduling", {})
    return {
        "status": status,
        "address": address,
        "spot": sched.get("provisioningModel") == "SPOT",
        "budget_locked": (inst.get("labels") or {}).get(LOCK_LABEL) == "true",
        "started": inst.get("lastStartTimestamp") if status in RUNNING_STATES else None,
        "role": role,
    }


def check_rate_limit(inst):
    since_start = time.time() - _parse_ts(inst.get("lastStartTimestamp"))
    if since_start < START_COOLDOWN:
        wait = int(START_COOLDOWN - since_start) + 1
        return f"The server was started moments ago. Try again in {wait}s."
    with _starts_lock:
        now = time.time()
        _starts[:] = [t for t in _starts if now - t < 3600]
        if len(_starts) >= MAX_STARTS_PER_HOUR:
            return "Too many starts this hour. Try again later."
        _starts.append(now)
    return None


def start_vm(role):
    with _action_lock:
        inst = get_instance()
        status = inst.get("status")
        if status in RUNNING_STATES:
            return 200, {"message": "Already running.", **describe(inst, role)}
        if status in BUSY_STATES:
            return 409, {"error": f"Server is {status.lower()}; try again in a minute."}

        locked = (inst.get("labels") or {}).get(LOCK_LABEL) == "true"
        if locked and role != "owner":
            return 403, {"error": "Monthly budget reached; the owner has to start it."}
        if role != "owner":
            limited = check_rate_limit(inst)
            if limited:
                return 429, {"error": limited}
        if locked:
            labels = dict(inst.get("labels") or {})
            labels.pop(LOCK_LABEL, None)
            set_labels(inst, labels)

        note = ""
        current_spot = inst.get("scheduling", {}).get("provisioningModel") == "SPOT"
        if current_spot != WANT_SPOT:
            raise_on_error(
                run_op("POST", "setScheduling", SPOT_SCHEDULING if WANT_SPOT else STANDARD_SCHEDULING),
                "setScheduling")

        op = run_op("POST", "start", timeout=START_OP)
        if WANT_SPOT and is_capacity_error(op):
            # No Spot capacity right now: run this session as a standard VM.
            # The next start switches back to Spot.
            raise_on_error(run_op("POST", "setScheduling", STANDARD_SCHEDULING), "setScheduling")
            op = run_op("POST", "start", timeout=START_OP)
            note = " Spot capacity was unavailable, so this session runs as a standard VM (costs more per hour)."
        raise_on_error(op, "start")
        return 200, {"message": "Starting. Minecraft is usually ready 2-5 minutes after the VM is up." + note,
                     **describe(get_instance(), role)}


def stop_vm(role):
    with _action_lock:
        inst = get_instance()
        if inst.get("status") in ("TERMINATED", "STOPPING"):
            return 200, {"message": "Already stopped.", **describe(inst, role)}
        # Don't wait: a graceful stop (world save) takes up to ~90 s.
        _api("POST", f"{INSTANCE_URL}/stop")
        return 200, {"message": "Stopping (the world is saved first).", **describe(get_instance(), role)}


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Minecraft</title>
<style>
body{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem;color:#222;background:#fafafa}
h1{font-size:1.4rem}#addr{font:1.3rem ui-monospace,monospace;user-select:all}
button{font:inherit;padding:.5rem 1.2rem;margin-right:.5rem;border-radius:6px;border:1px solid #888;background:#fff;cursor:pointer}
button:disabled{opacity:.5;cursor:default}#msg{color:#555}.err{color:#b00020!important}
</style></head><body><main>
<h1>Minecraft server</h1>
<p>Status: <strong id="status">loading...</strong></p>
<p id="addrline" hidden>Address: <span id="addr"></span></p>
<p><button id="start" hidden>Start server</button><button id="stop" hidden>Stop server</button></p>
<p id="msg"></p>
<p><small>It turns itself off after a while with nobody online.</small></p>
</main><script>
const key = new URLSearchParams(location.hash.slice(1)).get("k") || "";
const $ = (id) => document.getElementById(id);
const LABELS = {TERMINATED: "off", STOPPING: "stopping", PROVISIONING: "starting",
  STAGING: "starting", RUNNING: "on", REPAIRING: "repairing", SUSPENDED: "suspended"};
function say(text, isErr) { $("msg").textContent = text || ""; $("msg").className = isErr ? "err" : ""; }
async function call(method, path) {
  const r = await fetch(path, {method, headers: {"X-Key": key}, cache: "no-store"});
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(j.error || (r.status === 404 ? "This link is not valid." : "HTTP " + r.status));
  return j;
}
function render(s) {
  let label = LABELS[s.status] || s.status.toLowerCase();
  if (s.status === "RUNNING" && s.started) {
    const mins = Math.floor((Date.now() - Date.parse(s.started)) / 60000);
    label += mins < 5 ? " (booting, give it a few minutes)" : " (up " + mins + " min)";
  }
  if (s.status === "RUNNING" && !s.spot) label += ", standard VM";
  if (s.budget_locked) label += ", budget reached";
  $("status").textContent = label;
  $("addrline").hidden = !s.address;
  $("addr").textContent = s.address || "";
  $("start").hidden = s.status !== "TERMINATED";
  $("stop").hidden = !(s.role === "owner" && ["RUNNING", "STAGING", "PROVISIONING"].includes(s.status));
}
async function refresh() {
  try { render(await call("GET", "/api/status")); } catch (e) { $("status").textContent = "unknown"; say(e.message, true); }
}
async function act(path, btn) {
  btn.disabled = true; say("Working on it...");
  try { const s = await call("POST", path); render(s); say(s.message); }
  catch (e) { say(e.message, true); }
  finally { btn.disabled = false; }
}
$("start").onclick = () => act("/api/start", $("start"));
$("stop").onclick = () => act("/api/stop", $("stop"));
if (!key) { $("status").textContent = "unknown"; say("Open this page with the full link you were given.", true); }
else { refresh(); setInterval(refresh, 10000); }
</script></body></html>
"""

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


def _json(code, body):
    return json.dumps(body), code, {**SECURITY_HEADERS, "Content-Type": "application/json"}


@functions_framework.http
def page(request):
    path = request.path.rstrip("/") or "/"
    if request.method == "GET" and path == "/":
        return PAGE, 200, {**SECURITY_HEADERS, "Content-Type": "text/html; charset=utf-8"}

    routes = {("GET", "/api/status"), ("POST", "/api/start"), ("POST", "/api/stop")}
    role = role_for(request.headers.get("X-Key"))
    # Unknown route, or no/wrong key: the same 404, so nothing is revealed.
    if (request.method, path) not in routes or role is None:
        return _json(404, {"error": "Not found."})

    try:
        if path == "/api/status":
            return _json(200, describe(get_instance(), role))
        if path == "/api/start":
            return _json(*start_vm(role))
        if role != "owner":
            return _json(403, {"error": "Only the owner can stop the server."})
        return _json(*stop_vm(role))
    except OpTimeout as exc:
        print(f"operation timeout: {exc}")
        return _json(504, {"error": "Google Cloud is still working on it. Refresh in a minute."})
    except ComputeError as exc:
        print(f"compute error: {exc}")
        return _json(502, {"error": "Google Cloud refused the request; check the function logs."})


# --------------------------------------------------------------------------
# Budget kill switch
# --------------------------------------------------------------------------

REGION = os.environ.get("REGION", "")
PAGE_SERVICE = os.environ.get("PAGE_SERVICE", "")
PUBLIC_MEMBER = "allUsers"
INVOKER_ROLE = "roles/run.invoker"


def set_page_public(public):
    """Add or remove the page's public invoker binding. Returns True if changed.

    With it removed, Cloud Run rejects anonymous requests at its front end, so
    they no longer reach (or bill) the container.
    """
    if not (REGION and PAGE_SERVICE):
        return False
    url = f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/services/{PAGE_SERVICE}"
    policy = _api("GET", f"{url}:getIamPolicy")
    bindings = policy.setdefault("bindings", [])
    binding = next((b for b in bindings if b.get("role") == INVOKER_ROLE and not b.get("condition")), None)
    members = set(binding.get("members", [])) if binding else set()
    if (PUBLIC_MEMBER in members) == public:
        return False
    if public:
        members.add(PUBLIC_MEMBER)
    else:
        members.discard(PUBLIC_MEMBER)
    if binding is None:
        binding = {"role": INVOKER_ROLE}
        bindings.append(binding)
    binding["members"] = sorted(members)
    policy["bindings"] = [b for b in bindings if b.get("members")]
    _api("POST", f"{url}:setIamPolicy", json={"policy": policy})
    return True


@functions_framework.cloud_event
def budget_stop(cloud_event):
    """Handle a billing budget notification (sent several times a day)."""
    raw = base64.b64decode(cloud_event.data["message"]["data"])
    note = json.loads(raw)
    cost = float(note.get("costAmount", 0))
    budget = float(note.get("budgetAmount", 0))
    print(f"budget notification: cost {cost} of {budget} {note.get('currencyCode', '')}")
    if budget <= 0:
        return

    failures = []
    try:
        inst = get_instance()
    except Exception as exc:  # noqa: BLE001 - still try the other steps
        failures.append("read VM")
        print(f"budget step 'read VM' failed: {exc}")
        inst = {}  # stop() then requests a stop anyway; label steps will fail and be logged
    labels = dict(inst.get("labels") or {})

    def step(name, fn):
        # One failing step must not skip the rest (there are no retries).
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - log and continue
            failures.append(name)
            print(f"budget step '{name}' failed: {exc}")

    def unlock():
        if labels.get(LOCK_LABEL) == "true":
            set_labels(inst, {k: v for k, v in labels.items() if k != LOCK_LABEL})
            print("under budget: VM lock cleared")

    def reopen():
        if set_page_public(True):
            print("under budget: start page reopened")

    def stop():
        if inst.get("status") not in ("TERMINATED", "STOPPING"):
            _api("POST", f"{INSTANCE_URL}/stop")
            print("budget reached: VM stop requested")

    def close():
        if set_page_public(False):
            print("budget reached: start page closed to everyone")

    def lock():
        if labels.get(LOCK_LABEL) != "true":
            set_labels(inst, {**labels, LOCK_LABEL: "true"})
            print("budget reached: VM locked")

    if cost < budget:
        # Under budget again: a new month started, or the budget was raised.
        step("unlock", unlock)
        step("reopen page", reopen)
    else:
        # Most important first: stop the VM, then close the page (caps what
        # anonymous traffic can cost), then label the lock.
        step("stop VM", stop)
        step("close page", close)
        step("lock VM", lock)

    if failures:
        # Surface it as an error in the logs; the next notification retries.
        raise RuntimeError(f"budget_stop: failed steps: {', '.join(failures)}")
