# The bank

The gateway depends on a bank I can't change, so I need to know how it fails before I design anything. The docs describe what should happen. They say little about lost responses, overlapping requests or outages, which are the cases that lose money.

So I created a script, `experiments/bank.py`, that causes those failures on purpose and records what the bank does.

Everything here comes from the bank's Swagger docs or from HTTP requests to a running instance. The settings I changed come from its Compose file.

## How this maps to reality

With a real scenario, we'd learn this more slowly. A timeout alert fires, a customer reports two holds, or the daily reconciliation doesn't match. Each one means working back from metrics, then changing the gateway.

The script runs the same loop before there are any customers:

| In a live system | In this project |
|------------------|-----------------|
| An incident shows a behaviour the docs don't mention | The script causes it on purpose |
| Logs and bank statements show what happened | The script reads the responses, then checks whether a hold exists |
| The finding goes into a runbook or a design change | It goes into this note, then into the design |
| Monitoring shows when the bank's behaviour changes | A rerun fails and names the finding that changed |

The mapping has limits:

- I can stop this bank's database or fix its latency. With a real bank, I'd have to wait for an outage.
- The failures are cleaner than real ones. The 5% error rate is random, while real errors tend to arrive together.
- The script shows that something can happen, not how often it would. Only production data can show that.

So the gateway still has to record every bank request and response. That record is how I'd find the behaviour this script missed.

## Running it

```sh
python3 experiments/bank.py
```

The script starts its own temporary bank, checks each finding and writes `experiments/results.md`. It exits with an error if any finding isn't confirmed.

To detect a hold without seeing the response, it uses the $500 test card. While a $300 hold exists, a second one returns `402`.

## Results

Run on 2026-12-23 against mock bank commit `35ba5dd`. 24 of 24 findings confirmed.

### Idempotency keys

| Test | Result | Runs |
|------|--------|------|
| Same key, 2 overlapping authorizations | 2 holds, both capturable | 5/5 |
| Same key, sent again after the overlap | First authorization only | 5/5 |
| Same key, 2 overlapping captures | 1 × `200`, 1 × `400 authorization_already_used` | 3/3 |
| Same key, after a success | Original response, `X-Idempotent-Replayed: true` | 1/1 |
| Same key, different amount | Original response, no error | 1/1 |
| Same key, after a decline | New attempt | 1/1 |
| Same key, different operation | New operation | 1/1 |
| 256-character key, sent twice | 2 authorizations | 1/1 |

**Gateway:**

- Never have two requests in flight for the same operation.
- Check that a reused key carries the same request.
- Store declines if FicMart should get the same answer twice.

### Lost responses

Bank latency fixed at 300 ms.

| Connection closed at | Hold | Retry with same key | Runs |
|----------------------|------|---------------------|------|
| 50 ms | No | New authorization | 4/4 |
| 1 s | Yes | Original response | 4/4 |
| 303 ms | Yes, key not saved | Treated as new, `402` | Seen once, then the test stops |

The last row can't be repaired. The hold exists, but I have no `authorization_id` to void it with, and a retry can create a second hold.

**Gateway:**

- Treat no response as unknown, not failed.
- Set the timeout well above the slowest response, which was 8.1 s during an outage.
- Accept and document the 303 ms case, because a crash can still cause it.

### Errors

| Response | Cause | Retry with same key |
|----------|-------|---------------------|
| `500 internal_error` | Injected failure, no hold left (5/5) | Yes |
| `400 internal_error` | Bank database down | Yes |
| `402 insufficient_funds` | Declined | No |
| `400 authorization_already_used`, `already_refunded` | Already done, possibly by an earlier attempt | No. Unknown if an earlier attempt is unknown |
| `400` with any other code | Bad card, amount or ID | No |
| `400` with plain text | Missing key or malformed JSON | No, gateway bug |

With the bank's database stopped:

| Request | Result |
|---------|--------|
| Authorize, capture, void, refund | `400 internal_error` |
| `GET` an existing authorization or capture | `404 not_found`, then `200` once the database is back |
| `GET /health` | `503` |

**Gateway:**

- Decide on retries from the `error` code as well as the status.
- Handle a body that isn't JSON.
- Never read a `404` as proof that a payment doesn't exist.

### Payment state

| Test | Result |
|------|--------|
| `GET` authorization after capture, void or expiry | `approved` |
| `GET` capture after refund | `captured` |
| Capture or void a used authorization | `400 authorization_already_used` |
| Refund twice | `400 already_refunded` |
| Capture and void together | Exactly 1 succeeds (3/3) |
| `GET` a void | `404` |
| List authorizations or voids | `405` |
| Capture after expiry | `400 authorization_expired` |
| Funds 60 s after expiry | Still held |
| Void after expiry | `200`, funds released |
| Wrong card expiry date in the request | `200 approved` |

**Gateway:**

- Keep its own record of state.
- Save every ID the bank returns.
- Track `expires_at` and void authorizations that expire.

### Default failure settings

| Measure | Docs | Measured |
|---------|------|----------|
| Lookups returning `500` | 5% | 6.0% (36/600) |
| Latency | 100 to 2000 ms | 103 to 2002 ms, median 1051 ms |
| `/health` failures | Not stated | 0/100 |
| Replayed response failures | Not stated | 0/100 |

**Gateway:** retry lookups as well as payments.

### Where the docs are wrong

| Docs | Bank |
|------|------|
| `already_captured`, `already_voided` | Never seen. Returns `authorization_already_used` |
| `missing_idempotency_key` | Never seen. Returns `400` with plain text |
| `500` for internal errors | `400` when the database is down |
| No `500` listed for lookups | Lookups return `500` |

## Not confirmed

| Question | Until I know |
|----------|--------------|
| How long does the bank keep keys? I assume about 24 hours, but the docs don't say | Finish recovery well within a day |
| Can a `500` follow a completed payment? I only saw injected ones | Treat every `500` as unknown and retry with the same key |
