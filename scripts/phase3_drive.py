"""Phase 3 live-drive helper: auth, chat submission, run polling.

Uses only urllib so it runs on the host against http://localhost:8000.
Every journey in Phase 3 goes through these normal entry points.
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://localhost:8000/api/v1"


def _req(method, path, token=None, body=None, timeout=60):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:2000]


def login(email, password):
    st, out = _req("POST", "/auth/login", body={"email": email, "password": password})
    if st != 200:
        st, out = _req("POST", "/auth/signup",
                       body={"email": email, "password": password, "name": "Phase3 Driver"})
    if st not in (200, 201):
        raise SystemExit(f"auth failed {st}: {out}")
    tok = out["access_token"] if isinstance(out, dict) else out["access_token"]
    print(f"# auth ok ({st})")
    return tok


def submit(token, goal, thread_id=None):
    body = {"goal": goal}
    if thread_id:
        body["thread_id"] = thread_id
    st, out = _req("POST", "/workflows", token, body, timeout=120)
    print(f"# submit {st}: {json.dumps(out)[:300]}")
    if st != 201 or not isinstance(out, dict):
        raise SystemExit(f"submit failed ({st}): {out}")
    return out


def poll(token, run_id, deadline=900, quiet=False):
    t0 = time.time()
    last_line = ""
    terminal = {"completed", "failed", "cancelled", "partial", "awaiting_approval",
                "partially_complete", "verified_complete"}
    while time.time() - t0 < deadline:
        st, run = _req("GET", f"/workflows/{run_id}", token)
        if st != 200:
            print(f"# poll {st}: {run}")
            time.sleep(3)
            continue
        state = str(run.get("state") or run.get("status") or "").lower()
        tasks = run.get("tasks") or []
        line = f"[{int(time.time()-t0):4d}s] state={state} tasks=" + ",".join(
            f"{t.get('task_id')}:{t.get('status')}" for t in tasks)
        if line != last_line and not quiet:
            print(line, flush=True)
            last_line = line
        if state in terminal:
            return run
        time.sleep(3)
    print("# poll deadline exceeded")
    return None


def events(token, run_id):
    st, out = _req("GET", f"/workflows/{run_id}/events", token)
    if st != 200:
        st, out = _req("GET", f"/workflows/{run_id}", token)
        ev = (out.get("events") or []) if isinstance(out, dict) else []
    else:
        ev = out if isinstance(out, list) else (out.get("events") or out.get("items") or [])
    for e in ev:
        print(f"  EVENT {e.get('type', e.get('event_type'))} {str(e.get('message') or e.get('payload'))[:220]}")
    return ev


def reply_of(run):
    for t in (run.get("tasks") or []):
        tid = str(t.get("agent") or t.get("task_type") or "")
        if "chat" in tid or "reply" in json.dumps(t.get("output_data") or {})[:200].lower():
            od = t.get("output_data") or {}
            if od.get("reply"):
                return od["reply"]
    return (run.get("result") or {}).get("reply") or run.get("reply")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "run":
        tok = login(sys.argv[2], sys.argv[3])
        sub = submit(tok, sys.argv[4])
        rid = sub.get("run_id") or (sub.get("run") or {}).get("run_id") or sub.get("id")
        run = poll(tok, rid)
        if run:
            print(json.dumps({k: run.get(k) for k in ("state", "status", "reply", "failure_reason")}, indent=2))
            print("REPLY:", (reply_of(run) or "")[:1500])
            print("TASKS:")
            for t in run.get("tasks") or []:
                od = t.get("output_data") or {}
                print(f"  {t.get('task_id')} agent={t.get('agent')} status={t.get('status')}")
                print(f"    output: {json.dumps(od)[:800]}")
