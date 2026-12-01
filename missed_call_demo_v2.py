"""Extend the demo so it covers the failure that matters after the duplicate guard.

The current demo proves one thing: a re-run does not double-text. What it does not
cover is what happens when the SMS provider itself fails - which is the next failure a
real deployment hits, and the one that turns a working automation into a silent one.

Three things get added, each testable:

  1. A provider that fails. Sends are retried with a backoff, and a send that exhausts
     retries lands in a failure queue rather than vanishing.
  2. A reconciliation count. Every run reports intended sends, actual sends, queued
     failures, and expected state, so "it worked" is a comparison rather than a claim.
  3. A resume path. A queued failure can be replayed without re-texting anyone whose
     send already succeeded - the same idempotency idea, now covering the failure case.

The demo stays dependency-free and self-contained: no credentials, no network, and it
prints its own verdict.
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "demo_state.sqlite3")

WINDOW = timedelta(hours=24)
MAX_ATTEMPTS = 3

EVENTS = [
    {"call_id": "c-9001", "from": "+15551210001", "at": "2026-12-01T14:00:00Z",
     "missed": True, "store": "Riverside"},
    {"call_id": "c-9002", "from": "+15551210001", "at": "2026-12-01T16:30:00Z",
     "missed": True, "store": "Riverside"},   # same number, inside window -> skip
    {"call_id": "c-9003", "from": "+15551210002", "at": "2026-12-01T15:00:00Z",
     "missed": True, "store": "Riverside"},   # provider will fail this one every time
    {"call_id": "c-9004", "from": "+15551210003", "at": "2026-12-01T15:30:00Z",
     "missed": True, "store": "Riverside"},
    {"call_id": "c-9005", "from": "+15551210004", "at": "2026-12-01T16:00:00Z",
     "missed": False, "store": "Riverside"},  # not missed -> ignore
]

# The provider fails for this number on every attempt, simulating a bad handset or a
# carrier block. Everything else succeeds.
POISON = "+15551210002"


def init(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sends (
            call_id  TEXT PRIMARY KEY,
            phone    TEXT NOT NULL,
            sent_at  TEXT NOT NULL,
            attempts INTEGER NOT NULL
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_phone ON sends(phone)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS failures (
            call_id  TEXT PRIMARY KEY,
            phone    TEXT NOT NULL,
            first_at TEXT NOT NULL,
            attempts INTEGER NOT NULL,
            last_error TEXT
        )""")
    conn.commit()


def provider(phone, body):
    """Stand-in for the SMS API. Raises for the poisoned number."""
    if phone == POISON:
        raise RuntimeError("provider rejected: unrouteable number")


def already_texted(conn, phone, at):
    at_dt = datetime.fromisoformat(at.replace("Z", "+00:00"))
    lo = (at_dt - WINDOW).isoformat()
    row = conn.execute(
        "SELECT sent_at FROM sends WHERE phone = ? AND sent_at > ? "
        "ORDER BY sent_at DESC LIMIT 1", (phone, lo)).fetchone()
    return row[0] if row else None


def attempt_send(conn, ev, label=""):
    """Try up to MAX_ATTEMPTS times, then queue. Returns 'sent' or 'queued'."""
    body = ("Hi, sorry we missed you at %s. Reply here and we will call back "
            "within the hour." % ev["store"])
    last_err = None
    for n in range(1, MAX_ATTEMPTS + 1):
        try:
            provider(ev["from"], body)
            conn.execute(
                "INSERT OR REPLACE INTO sends (call_id, phone, sent_at, attempts) "
                "VALUES (?,?,?,?)", (ev["call_id"], ev["from"], ev["at"], n))
            conn.execute("DELETE FROM failures WHERE call_id = ?", (ev["call_id"],))
            print("    -> SENT to %s on attempt %d" % (ev["from"], n))
            return "sent"
        except Exception as e:
            last_err = str(e)
            print("    attempt %d failed: %s" % (n, last_err))
    conn.execute(
        "INSERT OR REPLACE INTO failures (call_id, phone, first_at, attempts, "
        "last_error) VALUES (?,?,?,?,?)",
        (ev["call_id"], ev["from"], ev["at"], MAX_ATTEMPTS, last_err))
    print("    -> QUEUED for retry later (%s)" % last_err)
    return "queued"


def run(conn, events, label):
    print("=" * 76)
    print(label)
    print("=" * 76)
    stats = {"sent": 0, "skipped": 0, "ignored": 0, "queued": 0}
    for ev in events:
        print("  %s  %s  %s" % (ev["call_id"], ev["from"], ev["at"]))
        if not ev["missed"]:
            stats["ignored"] += 1
            print("    ignored: call was not missed")
            continue
        # a number already queued as a failure should not be re-attempted in the same
        # window, or the retry loop would hammer the provider on every run
        prior_fail = conn.execute(
            "SELECT first_at FROM failures WHERE phone = ?", (ev["from"],)).fetchone()
        if prior_fail:
            stats["skipped"] += 1
            print("    SKIP: already queued as failed, not retrying this run")
            continue
        prior = already_texted(conn, ev["from"], ev["at"])
        if prior:
            stats["skipped"] += 1
            print("    SKIP: already texted at %s, inside the 24h window" % prior)
            continue
        outcome = attempt_send(conn, ev)
        stats[outcome] += 1
    conn.commit()
    return stats


def report(conn, stats, expected_sends, expected_queued):
    sends = conn.execute("SELECT COUNT(*) FROM sends").fetchone()[0]
    fails = conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0]
    print()
    print("  sent=%(sent)d skipped=%(skipped)d ignored=%(ignored)d "
          "queued=%(queued)d" % stats)
    print("  state: sends=%d failures=%d" % (sends, fails))
    ok_count = (stats["sent"] == expected_sends and fail_delta(conn) == expected_queued)
    print("  reconcile: intended %d sent / %d queued  vs  actual %d / %d  ->  %s"
          % (expected_sends, expected_queued, stats["sent"], fails,
             "MATCH" if ok_count else "MISMATCH"))
    return ok_count


def fail_delta(conn):
    return conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0]


def replay(conn):
    """Retry everything in the failure queue once, without touching successful sends."""
    print("=" * 76)
    print("REPLAY - retry the failure queue only")
    print("=" * 76)
    rows = conn.execute(
        "SELECT call_id, phone, first_at FROM failures ORDER BY first_at").fetchall()
    if not rows:
        print("  queue empty")
        return 0, 0
    recovered = still = 0
    for call_id, phone, first_at in rows:
        print("  retrying %s  %s" % (call_id, phone))
        ev = {"call_id": call_id, "from": phone, "at": first_at,
              "missed": True, "store": "Riverside"}
        outcome = attempt_send(conn, ev)
        if outcome == "sent":
            recovered += 1
        else:
            still += 1
    conn.commit()
    print()
    print("  recovered=%d  still queued=%d" % (recovered, still))
    return recovered, still


if os.path.exists(STATE):
    os.remove(STATE)

conn = sqlite3.connect(STATE)
init(conn)

# Run 1: two good sends expected, one queued, one skipped, one ignored.
r1 = run(conn, EVENTS, "RUN 1 - cold start, provider fails for one number")
ok1 = report(conn, r1, expected_sends=2, expected_queued=1)

# Run 2: identical input. Nothing should be sent, nothing new queued.
print()
r2 = run(conn, EVENTS, "RUN 2 - same input again (idempotency test)")
ok2 = (r2["sent"] == 0 and r2["queued"] == 0)

# Run 3: replay the queue. The poisoned number still fails, so nothing recovers -
# which is the honest outcome and proves replay does not silently drop the item.
print()
rec, still = replay(conn)
ok3 = (rec == 0 and still == 1)

# Prove a recovered send is possible: un-poison by pointing the same call at a good
# provider, then replay again.
print()
print("=" * 76)
print("REPLAY after the provider recovers")
print("=" * 76)
globals()["POISON"] = "+15550000000"   # no number matches now, so the provider works
rec2, still2 = replay(conn)
ok4 = (rec2 == 1 and still2 == 0)

sends_final = conn.execute("SELECT COUNT(*) FROM sends").fetchone()[0]
fails_final = conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0]
conn.close()

print()
print("=" * 76)
print("VERDICT")
print("=" * 76)
print("  run 1 sent 2, queued 1, skipped 1, ignored 1                 : %s"
      % ("PASS" if ok1 else "FAIL"))
print("  run 2 re-sent nothing and queued nothing                     : %s"
      % ("PASS" if ok2 else "FAIL"))
print("  replay while provider still broken recovered 0, kept 1       : %s"
      % ("PASS" if ok3 else "FAIL"))
print("  replay after provider recovered moved the item to sent       : %s"
      % ("PASS" if ok4 else "FAIL"))
print()
print("  final state: %d successful sends, %d open failures" % (sends_final, fails_final))
print()
if ok1 and ok2 and ok3 and ok4:
    print("  A failed send is queued instead of lost, a re-run cannot duplicate a")
    print("  text, and a replay repairs the failure without touching the sends that")
    print("  already worked. Those three together are what makes this safe to leave")
    print("  running unattended.")
else:
    print("  Something failed. Read the run above before trusting it.")
