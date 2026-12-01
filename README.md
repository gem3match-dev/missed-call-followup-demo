# Missed-call follow-up, with the guard that actually matters

A small automation for the shape of business that misses calls: a plumber, a dental
office, a vet clinic. A call is missed, the caller gets a text within a minute, and
nobody has to watch a screen.

The interesting part is not the text. It is that **running it twice does not text the
same person twice**, and a customer who calls again two days later still gets a
reply. Those two requirements pull in opposite directions, and getting one right
usually breaks the other.

## What it does

```
input   missed-call events (the shape a phone system webhook returns)
state   one row per send, in SQLite, keyed by call id
rule    one text per number per 24 hours
action  send, or skip with the reason
output  a run report showing sent / skipped / ignored and the row count
```

## Proven, not claimed

Running it twice, in order:

```
RUN 1   sent=3  skipped=2  ignored=1   rows in state=3
RUN 2   sent=0  skipped=5  ignored=1   rows in state=3
```

Run 1 sends once per number, and sends again to the same number after the 24 hour
window has passed. Run 2, given the identical input, sends nothing - every event is
recognised as already handled.

```
run 1 sent 3 - once per number, and again after the window : PASS
run 1 skipped the two calls inside the 24h window          : PASS
run 1 ignored the answered call                            : PASS
run 2 sent nothing on the same input                       : PASS
```

## Run it

```
python missed_call_demo.py
```

No dependencies, no credentials, no network. It deletes its own state file at the
start so the run is reproducible, then prints both passes.

## What this is not

Stated up front, because it is the first thing worth asking:

- **No SMS provider.** `send()` prints instead of calling Twilio. Swapping in a real
  provider is one function, but the demo does not pretend to have done it.
- **No phone system.** The events are a literal list in the file, matching the shape
  a real webhook would deliver, not a live integration.
- **No deploy.** It runs on a laptop. Nothing is hosted.
- **No retry on provider failure.** A real build needs a failed-send queue; the
  duplicate guard here only covers the case where the process runs twice.

## Why the duplicate guard is the whole point

The usual implementation is "on missed call, send SMS". It works in the happy path
and then does one of two things in production:

1. The webhook fires twice, or the workflow is retried, and the customer gets two
   texts - which reads as spam and gets the number reported.
2. Someone adds a naive "already texted" flag that never expires, so a customer who
   calls back a week later is silently ignored, and the business loses the lead
   without ever knowing.

This demo handles both, and the run report shows which branch every event took, so
"it worked" is a statement about the log rather than about hope.
