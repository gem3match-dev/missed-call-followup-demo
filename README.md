# Missed-call follow-up that survives three things going wrong

A small automation for the shape of business that misses calls: a plumber, a dental
office, a vet clinic. A call is missed, the caller gets a text, nobody watches a
screen.

The interesting part is not the text. It is what happens when the text cannot be sent,
or when the process runs twice. Those are the two failures that turn a working
automation into a silent one, and this repo demonstrates handling both:

```
1. a re-run cannot text the same person twice
2. a customer who calls again after the window still gets a reply
3. a failed send is queued, not lost, and a replay repairs it without
   touching the sends that already succeeded
```

## What it does

```
input   missed-call events (the shape a phone system webhook returns)
state   SQLite: one row per successful send, one row per open failure
rule    one text per number per 24 hours
action  send, skip with a reason, or queue after N failed attempts
output  a run report with intended vs actual counts, and a verdict
```

## Proven, not claimed

Four runs, in order:

```
RUN 1   sent=2  skipped=1  ignored=1  queued=1     reconcile: MATCH
RUN 2   sent=0  skipped=4  ignored=1  queued=0     (same input again)
REPLAY  provider still broken   -> recovered=0  still queued=1
REPLAY  provider recovered      -> recovered=1  still queued=0

final state: 3 successful sends, 0 open failures
```

```
run 1 sent 2, queued 1, skipped 1, ignored 1                 : PASS
run 2 re-sent nothing and queued nothing                     : PASS
replay while provider still broken recovered 0, kept 1       : PASS
replay after provider recovered moved the item to sent       : PASS
```

The third assertion matters as much as the second. A retry loop that drops a
permanently-failing item looks identical to one that fixed it, unless the queue count
is checked both before and after.

## Run it

```
python missed_call_demo_v2.py
```

No dependencies, no credentials, no network. It deletes its own state file at the
start so the run is reproducible, then prints all four passes.

## Why the failure queue is the part people skip

The usual build is "on missed call, send SMS". It works until the provider rejects one
number, and then one of two things happens:

- the item is dropped, and nobody learns a customer was never contacted
- the whole run aborts, and every later caller in the batch is also missed

Neither is visible on a dashboard, because nothing failed loudly - the workflow simply
did less than it claimed. A queue plus an explicit replay turns that into a number
somebody can look at.

## What this is not

- **No SMS provider.** `provider()` raises for one number on purpose; swapping in a
  real API is one function.
- **No phone system.** The events are a list in the file, matching a real webhook
  payload shape.
- **No deploy, no scheduler.** It runs on a laptop.
- **No exponential backoff.** Three immediate attempts, then queue. A real build wants
  a delay between them, and the retry timing is deliberately left obvious rather than
  hidden in a helper.

## Related

The same class of failure - a run that reports success while writing wrong or missing
data - is the subject of a separate one-page spec for ad platform pipelines, where the
platforms restate past days and an append-only write drifts permanently:

**[Ad attribution: re-pull windows and upsert keys](https://gem3match-dev.github.io/ad-attribution-spec/)**

Same lesson, different source: a stable key plus an upsert, never a plain insert.

---

Written by Chengjiao Long - longjiao1986@vip.qq.com
