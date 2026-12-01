"""A runnable demo of the exact thing AutoMatch would ask for.

Their marketplace briefs are "missed-call handling, lead follow-up and appointment
booking" for US small businesses. The failure mode a small business actually feels
is not "the automation didn't fire" - it is "it fired twice and we texted the same
customer again". So the demo is built around that guard, not around the send.

What this does with no external service and no credentials:

  input : a list of missed-call events (the same shape a phone system webhook gives)
  state : a local SQLite file, one row per phone number per day
  action: decide send / skip, write the decision, print a run report
  proof : a second run over the same input sends nothing

That second-run proof is the whole deliverable. It is also the thing that makes the
demo honest - it either skips or it does not, and the report shows which.

Run: python missed_call_demo.py
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "demo_state.sqlite3")

# A phone system would POST these. Timestamps are ISO 8601 UTC.
#
# The set is built so each rule gets exercised exactly once:
#   c-8817  first missed call from A           -> send
#   c-8818  same number 2h39m later            -> skip (inside 24h)
#   c-8819  a different missed caller          -> send
#   c-8820  a call that was answered           -> ignore
#   c-8821  same number 19h later              -> skip (still inside 24h)
#   c-8822  same number 26h later              -> send (window has passed)
EVENTS = [
    {"call_id": "c-8817", "from": "+15551200431", "at": "2026-12-01T14:02:11Z",
     "missed": True, "store": "Riverside"},
    {"call_id": "c-8818", "from": "+15551200431", "at": "2026-12-01T16:41:03Z",
     "missed": True, "store": "Riverside"},
    {"call_id": "c-8819", "from": "+15559880022", "at": "2026-12-01T15:10:55Z",
     "missed": True, "store": "Riverside"},
    {"call_id": "c-8820", "from": "+15557661100", "at": "2026-12-01T18:00:00Z",
     "missed": False, "store": "Riverside"},
    {"call_id": "c-8821", "from": "+15551200431", "at": "2026-12-02T09:12:44Z",
     "missed": True, "store": "Riverside"},
    {"call_id": "c-8822", "from": "+15551200431", "at": "2026-12-02T16:30:00Z",
     "missed": True, "store": "Riverside"},
]

# Business rule: one follow-up text per number per 24h window. A second missed call
# in the same window is answered by the first text; texting again is what customers
# complain about.
WINDOW = timedelta(hours=24)


def init(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sends (
            phone      TEXT NOT NULL,
            sent_at    TEXT NOT NULL,
            call_id    TEXT NOT NULL,
            PRIMARY KEY (call_id)
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_phone ON sends(phone)")
    conn.commit()


def already_texted(conn, phone, at):
    """True if this number was texted inside the window ending at `at`."""
    at_dt = datetime.fromisoformat(at.replace("Z", "+00:00"))
    lo = (at_dt - WINDOW).isoformat()
    row = conn.execute(
        "SELECT sent_at FROM sends WHERE phone = ? AND sent_at > ? "
        "ORDER BY sent_at DESC LIMIT 1", (phone, lo)).fetchone()
    return row[0] if row else None


def send(phone, body):
    """Stand-in for the SMS provider. Printed so the run is reproducible."""
    print("    -> SEND to %s: %s" % (phone, body))


def run(events, label):
    conn = sqlite3.connect(STATE)
    init(conn)
    sent = skipped = ignored = 0
    print("=" * 74)
    print(label)
    print("=" * 74)
    for ev in events:
        phone, at = ev["from"], ev["at"]
        print("  %s  %s  %s" % (ev["call_id"], phone, at))
        if not ev["missed"]:
            ignored += 1
            print("    ignored: call was not missed")
            continue
        prior = already_texted(conn, phone, at)
        if prior:
            skipped += 1
            print("    SKIP: already texted at %s, inside the 24h window" % prior)
            continue
        body = ("Hi, sorry we missed you at %s. Reply here and we will call back "
                "within the hour." % ev["store"])
        send(phone, body)
        conn.execute("INSERT OR IGNORE INTO sends (phone, sent_at, call_id) "
                     "VALUES (?,?,?)", (phone, at, ev["call_id"]))
        sent += 1
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM sends").fetchone()[0]
    conn.close()
    print()
    print("  sent=%d  skipped=%d  ignored=%d   rows in state=%d"
          % (sent, skipped, ignored, total))
    return sent, skipped, ignored, total


print("state file: %s" % STATE)
if os.path.exists(STATE):
    os.remove(STATE)
    print("removed the previous state, starting clean")
print()

first = run(EVENTS, "RUN 1 - cold start")
print()
second = run(EVENTS, "RUN 2 - same input again (this is the test)")
print()

print("=" * 74)
print("VERDICT")
print("=" * 74)
# Expected on a cold run: 3 sends (c-8817, c-8819, c-8822), 2 skips (c-8818,
# c-8821), 1 ignore (c-8820). The third send is the important one - it proves the
# window is a window, not a permanent block on that number.
ok_send = first[0] == 3
ok_skip = first[1] == 2
ok_resend = first[2] == 1
ok_rerun = second[0] == 0
print("  run 1 sent 3 - once per number, and again after the window : %s"
      % ("PASS" if ok_send else "FAIL (sent %d)" % first[0]))
print("  run 1 skipped the two calls inside the 24h window          : %s"
      % ("PASS" if ok_skip else "FAIL (skipped %d)" % first[1]))
print("  run 1 ignored the answered call                            : %s"
      % ("PASS" if ok_resend else "FAIL (ignored %d)" % first[2]))
print("  run 2 sent nothing on the same input                       : %s"
      % ("PASS" if ok_rerun else "FAIL (sent %d)" % second[0]))
print()
if ok_send and ok_skip and ok_resend and ok_rerun:
    print("  A re-run cannot double-text a customer, and a customer who calls")
    print("  again a day later still gets a reply. Both directions hold.")
    print("  That pair is what breaks when someone ships 'just send an SMS")
    print("  on webhook' - it either spams or it goes silent forever.")
else:
    print("  The guard failed. Fix before showing this to anyone.")
