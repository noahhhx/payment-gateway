#!/usr/bin/env python3
"""Reruns the experiments behind docs/notes/01-the-bank.md against a throwaway mock bank
and writes experiments/results.md. It never changes the note.

    python3 experiments/bank.py                  run everything, write the results
    python3 experiments/bank.py --only <id>      run one finding, print only

Exit code is 0 only if every finding is confirmed.
"""
import http.client, json, os, signal, socket, subprocess, sys, time, uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / 'experiments/results.md'
HOST, PORT = '127.0.0.1', 8788
COMPOSE = ['docker', 'compose', '-p', 'bankprobe',
           '-f', str(ROOT / 'mock-bank/docker/docker-compose.yaml'),
           '-f', str(ROOT / 'experiments/override.yaml')]


# ---- bank under test: one temporary stack, chaos settings per group of experiments

class Chaos(NamedTuple):
    failure_rate: float
    min_ms: int
    max_ms: int
    expiry_hours: int


BASE = Chaos(0, 300, 300, 168)  # no random failures, fixed latency so overlaps are certain
VARIED = BASE._replace(min_ms=100, max_ms=2000)  # so overlapping requests finish at clearly different times
FAILING = BASE._replace(failure_rate=1)
EXPIRING = BASE._replace(expiry_hours=0)
DEFAULT = Chaos(0.05, 100, 2000, 168)  # what the bank ships with
current = None


def compose(*args, chaos=BASE):
    env = dict(os.environ, FAILURE_RATE=str(chaos.failure_rate), MIN_LATENCY_MS=str(chaos.min_ms),
               MAX_LATENCY_MS=str(chaos.max_ms), AUTH_EXPIRY_HOURS=str(chaos.expiry_hours))
    p = subprocess.run(COMPOSE + list(args), cwd=ROOT, env=env, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(f'docker compose {" ".join(args)} failed:\n{p.stderr}')


def configure(chaos):
    """Starts the bank, or recreates only bank-api when the settings differ. The data stays."""
    global current
    if chaos == current:
        return
    current = None
    compose('up', '-d', 'bank-api', chaos=chaos)
    wait_until(lambda: call('GET', '/health').status == 200, 'bank-api to become healthy')
    current = chaos


def wait_until(ready, what, seconds=180):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if ready():
                return
        except OSError:
            pass
        time.sleep(1)
    raise TimeoutError(f'timed out waiting for {what}')


def teardown():
    global current
    current = None
    compose('down', '-v', '--remove-orphans')


# ---- HTTP

class Resp(NamedTuple):
    status: int
    body: object  # parsed JSON, or the raw text when it is not JSON
    replayed: str  # X-Idempotent-Replayed header
    ms: int

    @property
    def code(self):
        return self.body.get('error') if isinstance(self.body, dict) else None


def call(method, path, body=None, key=None, raw=None):
    c = http.client.HTTPConnection(HOST, PORT, timeout=60)
    headers = {'Content-Type': 'application/json'}
    if key is not None:
        headers['Idempotency-Key'] = key
    data = raw if raw is not None else json.dumps(body) if body is not None else None
    start = time.time()
    c.request(method, path if path.startswith('/') else '/api/v1/' + path, data, headers)
    r = c.getresponse()
    text = r.read().decode()
    ms = round((time.time() - start) * 1000)
    try:
        text = json.loads(text)
    except ValueError:
        pass
    return Resp(r.status, text, r.getheader('X-Idempotent-Replayed'), ms)


def abandon(body, key, seconds):
    """Sends an authorization, then closes the connection without reading the response."""
    b = json.dumps(body)
    s = socket.create_connection((HOST, PORT))
    s.sendall(f'POST /api/v1/authorizations HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n'
              f'Idempotency-Key: {key}\r\nContent-Length: {len(b)}\r\n\r\n{b}'.encode())
    time.sleep(seconds)
    s.close()


def par(*fns):
    with ThreadPoolExecutor(len(fns)) as pool:
        return [f.result() for f in [pool.submit(fn) for fn in fns]]


# ---- bank operations. Everything created is remembered and undone after each finding.

def key():
    return str(uuid.uuid4())


AUTHS, CAPTURES = [], []
LIMITED = dict(number='4242424242424242', cvv='456', month=6, year=2030)  # $500 balance
RICH = dict(number='4111111111111111', cvv='123', month=12, year=2030)  # $10,000 balance


def auth(amount=100, k=None, **card):
    c = {**LIMITED, **card}
    r = call('POST', 'authorizations', dict(card_number=c['number'], cvv=c['cvv'], expiry_month=c['month'],
                                            expiry_year=c['year'], amount=amount), k or key())
    if r.status == 200 and not r.replayed:
        AUTHS.append(r.body['authorization_id'])
    return r


def capture(auth_id, amount=100, k=None):
    r = call('POST', 'captures', dict(authorization_id=auth_id, amount=amount), k or key())
    if r.status == 200:
        CAPTURES.append((r.body['capture_id'], amount))
    return r


def void(auth_id, k=None):
    return call('POST', 'voids', dict(authorization_id=auth_id), k or key())


def refund(capture_id, amount=100, k=None):
    return call('POST', 'refunds', dict(capture_id=capture_id, amount=amount), k or key())


def get(path):
    return call('GET', path)


def retrying(fn):
    for _ in range(10):
        r = fn()
        if r.status != 500:
            return r
    return r


def tidy():
    for a in AUTHS:
        retrying(lambda: void(a))
    for c, amount in CAPTURES:
        retrying(lambda: refund(c, amount))
    AUTHS.clear()
    CAPTURES.clear()


def held():
    """True if the $500 card already has a $300 hold, because a second one is then declined."""
    r = auth(30000)
    if r.status == 200:
        void(r.body['authorization_id'])
        return False
    assert r.status == 402, r
    return True


def seen(rs):
    return ', '.join(sorted({f'{r.status} {r.code or "no error"}' for r in rs}))


def created(r):
    seconds, _, fraction = r.body['created_at'].rstrip('Z').partition('.')
    return seconds, fraction.ljust(9, '0')


# ---- findings, in report order. A check returns (observed, ok); ok None means not reproduced.

class Finding(NamedTuple):
    id: str
    section: str
    claim: str
    chaos: Chaos
    check: object


FINDINGS = []


def finding(id, section, claim, chaos=BASE):
    def register(check):
        FINDINGS.append(Finding(id, section, claim, chaos, check))
        return check
    return register


def tally(n, total, what):
    return f'{n} of {total} {what}'


IDEM = 'Idempotency keys'


def overlapping_authorizations():
    k = key()
    rs = par(lambda: auth(100, k, **RICH), lambda: auth(100, k, **RICH))
    return rs, auth(100, k, **RICH)


@finding('idem-overlap-authorize', IDEM,
         'Two overlapping authorizations with one key create two different authorizations, and both can be captured')
def _():
    both = 0
    for _ in range(5):
        rs, _later = overlapping_authorizations()
        ids = [r.body['authorization_id'] for r in rs]
        caps = [capture(i) for i in ids]
        both += len(set(ids)) == 2 and all(c.status == 200 for c in caps)
    return tally(both, 5, 'attempts made two authorizations, and both were captured'), both == 5


@finding('idem-overlap-replay', IDEM, 'A later request with that key returns the authorization that finished first', VARIED)
def _():
    first = 0
    for _ in range(5):
        rs, later = overlapping_authorizations()
        winner = min(rs, key=created)
        first += later.body['authorization_id'] == winner.body['authorization_id'] and later.replayed == 'true'
    return tally(first, 5, 'replays returned the authorization created first'), first == 5


@finding('idem-overlap-capture', IDEM,
         'Two overlapping captures with one key give one success and one authorization_already_used')
def _():
    split = 0
    for _ in range(3):
        a = auth(100, **RICH).body['authorization_id']
        k = key()
        rs = par(lambda: capture(a, 100, k), lambda: capture(a, 100, k))
        split += sorted((r.status, r.code) for r in rs) == [(200, None), (400, 'authorization_already_used')]
    return tally(split, 3, 'attempts gave one 200 and one 400 authorization_already_used'), split == 3


@finding('idem-replay-header', IDEM, 'A sequential repeat with the same key returns the original response, marked replayed')
def _():
    k = key()
    first, second = auth(100, k, **RICH), auth(100, k, **RICH)
    same = second.body == first.body
    return (f'first {first.status} replayed={first.replayed}; second {second.status} replayed={second.replayed}; '
            f'same body={same}',
            (first.status, first.replayed, second.status, second.replayed, same) == (200, None, 200, 'true', True))


@finding('idem-different-amount', IDEM, 'Reusing a key with a different amount returns the original response, with no error')
def _():
    k = key()
    first, second = auth(100, k, **RICH), auth(999, k, **RICH)
    return (f'{second.status} replayed={second.replayed}, amount {second.body.get("amount")}',
            (second.status, second.replayed, second.body == first.body) == (200, 'true', True))


@finding('idem-decline', IDEM, 'A decline is not remembered, so the same key succeeds once the funds are freed')
def _():
    hold = auth(30000).body['authorization_id']
    k = key()
    first, again = auth(30000, k), auth(30000, k)
    void(hold)
    retry = auth(30000, k)
    return (f'{first.status} {first.code}, then {again.status} {again.code}; after freeing the funds '
            f'{retry.status} replayed={retry.replayed}',
            [(r.status, r.code) for r in (first, again)] == [(402, 'insufficient_funds')] * 2
            and (retry.status, retry.replayed) == (200, None))


@finding('idem-per-operation', IDEM, 'Keys are separate for each operation: an authorization key used for a capture makes a new capture')
def _():
    k = key()
    a = auth(100, k, **RICH).body['authorization_id']
    c = capture(a, 100, k)
    return f'capture {c.status} replayed={c.replayed}', (c.status, c.replayed) == (200, None)


@finding('idem-long-key', IDEM, 'A 256-character key is accepted but not remembered')
def _():
    k = 'x' * 256
    first, second = auth(100, k, **RICH), auth(100, k, **RICH)
    return (f'{first.status} then {second.status}, replayed={second.replayed}, '
            f'same authorization={first.body == second.body}',
            (first.status, second.status, second.replayed, first.body == second.body) == (200, 200, None, False))


LOST = 'Lost responses'


def lost_response(close_after, hold_expected, replayed_expected):
    """Closes the connection before the bank's answer, checks for a hold, then retries with the same key."""
    results = []
    for _ in range(4):
        k = key()
        abandon(dict(card_number=LIMITED['number'], cvv=LIMITED['cvv'], expiry_month=6, expiry_year=2030,
                     amount=30000), k, close_after)
        time.sleep(1)
        hold = held()
        retry = auth(30000, k)
        if retry.status == 200:
            void(retry.body['authorization_id'])
        results.append((hold, retry.status, retry.replayed))
    return results.count((hold_expected, 200, replayed_expected))


@finding('lost-early', LOST, 'Closing the connection well before the bank finishes leaves no hold, and a retry makes a new authorization')
def _():
    n = lost_response(0.05, False, None)
    return tally(n, 4, 'attempts left no hold, and the retry made a new authorization'), n == 4


@finding('lost-late', LOST, 'Closing the connection after the bank finishes leaves a hold, and a retry replays it')
def _():
    n = lost_response(1, True, 'true')
    return tally(n, 4, 'attempts left a hold, and the retry replayed it'), n == 4


@finding('lost-stranded-hold', LOST,
         'Closing the connection at the moment the bank finishes can leave a hold whose key was not saved, so a same-key retry is treated as new')
def _():
    attempts = 200
    for n in range(1, attempts + 1):
        close_ms = 300 + (n - 1) % 10
        k = key()
        abandon(dict(card_number=RICH['number'], cvv=RICH['cvv'], expiry_month=12, expiry_year=2030, amount=600000),
                k, close_ms / 1000)
        time.sleep(.5)
        retry = auth(600000, k, **RICH)
        if retry.status == 402:
            return (f'Attempt {n}, connection closed at {close_ms} ms. The hold existed, and the retry with the same '
                    f'key was treated as new ({retry.status} {retry.code})',
                    (retry.status, retry.code) == (402, 'insufficient_funds'))
        void(retry.body['authorization_id'])
    return f'No stranded hold in {attempts} attempts, closing between 300 and 309 ms', None


ERRORS = 'Errors'


@finding('err-injected-500', ERRORS,
         'With FAILURE_RATE=1 an authorization returns 500 internal_error and leaves no hold, and a retry with the same key succeeds',
         FAILING)
def _():
    keys = [key() for _ in range(5)]
    failed = [auth(30000, k) for k in keys]
    configure(BASE)
    hold = held()
    retries = []
    for k in keys:
        retry = auth(30000, k)
        if retry.status == 200:
            void(retry.body['authorization_id'])
        retries.append(retry)
    return (f'{sum((r.status, r.code) == (500, "internal_error") for r in failed)} of 5 returned 500 internal_error; '
            f'hold exists={hold}; retries {seen(retries)} (new, not replayed)',
            all((r.status, r.code) == (500, 'internal_error') for r in failed) and not hold
            and all((r.status, r.replayed) == (200, None) for r in retries))


@finding('err-database-down', ERRORS,
         'With the database stopped, all four operations return 400 internal_error, lookups return 404 not_found and /health returns 503. '
         'Lookups work again once the database is back')
def _():
    a = auth(100).body['authorization_id']
    c = capture(auth(100).body['authorization_id']).body['capture_id']
    compose('stop', 'postgres')
    try:
        rs = par(lambda: auth(), lambda: capture(a), lambda: void(a), lambda: refund(c),
                 lambda: get('authorizations/' + a), lambda: get('captures/' + c), lambda: get('/health'))
    finally:
        compose('start', 'postgres')
    wait_until(lambda: get('/health').status == 200 and get('authorizations/' + a).status == 200, 'database to return')
    after = [get('authorizations/' + a), get('captures/' + c)]
    ops, lookups, health = rs[:4], rs[4:6], rs[6]
    slowest = max(r.ms for r in rs)
    return (f'operations {seen(ops)}; lookups {seen(lookups)}; '
            f'health {health.status}; slowest response {slowest / 1000:.1f} s; '
            f'lookups afterwards {seen(after)}',
            all((r.status, r.code) == (400, 'internal_error') for r in ops)
            and all((r.status, r.code) == (404, 'not_found') for r in lookups)
            and health.status == 503 and all(r.status == 200 for r in after))


@finding('err-plain-text', ERRORS, 'A missing Idempotency-Key and malformed JSON return a 400 with a body that is not JSON')
def _():
    missing = call('POST', 'authorizations', dict(card_number='4242424242424242', cvv='456', expiry_month=6,
                                                  expiry_year=2030, amount=100))
    malformed = call('POST', 'authorizations', key=key(), raw='{')
    return (f'missing key: {missing.status}, body is JSON={not isinstance(missing.body, str)}; '
            f'malformed JSON: {malformed.status}, body is JSON={not isinstance(malformed.body, str)}',
            all(r.status == 400 and isinstance(r.body, str) for r in (missing, malformed)))


@finding('err-decline-codes', ERRORS,
         'insufficient_funds is a 402. card_expired, invalid_cvv, invalid_card, invalid_amount, amount_mismatch, '
         'authorization_not_found and capture_not_found are 400')
def _():
    a = auth().body['authorization_id']
    c = capture(auth().body['authorization_id']).body['capture_id']
    cases = [  # (response, expected status, expected code)
        (auth(100, number='5555555555554444', cvv='789', month=9), 402, 'insufficient_funds'),
        (auth(50001), 402, 'insufficient_funds'),
        (auth(100, number='5105105105105100', cvv='321', month=3, year=2020), 400, 'card_expired'),
        (auth(100, cvv='999'), 400, 'invalid_cvv'),
        (auth(100, number='4242424242424241'), 400, 'invalid_card'),
        (auth(100, number='4532015112830366'), 400, 'invalid_card'),
        (auth(0), 400, 'invalid_amount'),
        (capture(a, 99), 400, 'amount_mismatch'),
        (refund(c, 99), 400, 'amount_mismatch'),
        (capture('auth_' + key()), 400, 'authorization_not_found'),
        (void('auth_' + key()), 400, 'authorization_not_found'),
        (refund('cap_' + key()), 400, 'capture_not_found'),
    ]
    seen = dict.fromkeys(f'{r.code} {r.status}' for r, _, _ in cases)
    return ', '.join(seen), all((r.status, r.code) == (status, code) for r, status, code in cases)


STATE = 'Payment state'


@finding('state-get-status', STATE, 'GET stays approved after a capture and after a void, and stays captured after a refund')
def _():
    a, b = (auth().body['authorization_id'] for _ in range(2))
    c = capture(a).body['capture_id']
    after_capture = get('authorizations/' + a).body['status']
    void(b)
    after_void = get('authorizations/' + b).body['status']
    refund(c)
    after_refund = get('captures/' + c).body['status']
    return (f'{after_capture} after capture, {after_void} after void, {after_refund} after refund',
            (after_capture, after_void, after_refund) == ('approved', 'approved', 'captured'))


@finding('state-already-used', STATE, 'Capturing or voiding an authorization that was already captured or voided returns authorization_already_used')
def _():
    a, b = (auth().body['authorization_id'] for _ in range(2))
    capture(a)
    void(b)
    rs = [capture(a), void(a), capture(b), void(b)]
    return (seen(rs),
            all((r.status, r.code) == (400, 'authorization_already_used') for r in rs))


@finding('state-second-refund', STATE, 'A second refund returns already_refunded')
def _():
    c = capture(auth().body['authorization_id']).body['capture_id']
    first, second = refund(c), refund(c)
    return (f'first {first.status}, second {second.status} {second.code}',
            (first.status, second.status, second.code) == (200, 400, 'already_refunded'))


@finding('state-capture-void-race', STATE, 'When a capture and a void are sent together, exactly one succeeds')
def _():
    one = 0
    for _ in range(3):
        a = auth().body['authorization_id']
        rs = par(lambda: capture(a), lambda: void(a))
        one += sorted((r.status, r.code) for r in rs) == [(200, None), (400, 'authorization_already_used')]
    return tally(one, 3, 'attempts had exactly one success and one authorization_already_used'), one == 3


@finding('state-wrong-expiry', STATE, 'A wrong card expiry date in the request is approved')
def _():
    r = auth(100, month=1, year=2024)
    return f'{r.status} {r.body.get("status")}', (r.status, r.body.get('status')) == (200, 'approved')


@finding('state-no-lookup', STATE, 'Voids cannot be looked up and nothing can be listed')
def _():
    v = void(auth().body['authorization_id']).body['void_id']
    rs = [get('voids/' + v), get('authorizations'), get('voids')]
    return f'GET void {rs[0].status}, list authorizations {rs[1].status}, list voids {rs[2].status}', \
        [r.status for r in rs] == [404, 405, 405]


@finding('state-expiry', STATE,
         'With AUTH_EXPIRY_HOURS=0, GET stays approved, capture returns authorization_expired, the funds are still held a minute later, and a void releases them',
         EXPIRING)
def _():
    a = auth(30000).body['authorization_id']
    status = get('authorizations/' + a).body['status']
    late_capture = capture(a, 30000)
    blocked = auth(30000)
    time.sleep(60)
    still_blocked = auth(30000)
    voided = void(a)
    freed = auth(30000)
    return (f'GET {status}; capture {late_capture.status} {late_capture.code}; second hold {blocked.status} at once and '
            f'{still_blocked.status} after 60 s; void {voided.status}; new hold afterwards {freed.status}',
            (status, late_capture.status, late_capture.code, blocked.status, still_blocked.status, voided.status,
             freed.status) == ('approved', 400, 'authorization_expired', 402, 402, 200, 200))


CHAOS = 'Chaos at the default settings'


@finding('chaos-lookups', CHAOS,
         'About 5% of lookups return 500 (accepted: 2% to 9%) and latency is 100 to 2000 ms (accepted: 100 to 2100)', DEFAULT)
def _():
    a = retrying(auth).body['authorization_id']
    with ThreadPoolExecutor(20) as pool:
        rs = list(pool.map(lambda _: get('authorizations/' + a), range(600)))
    failures = sum(r.status == 500 for r in rs)
    ms = sorted(r.ms for r in rs)
    return (f'{failures} of 600 lookups returned 500 ({failures / 6:.1f}%); latency min {ms[0]}, median {ms[300]}, '
            f'max {ms[-1]} ms', 12 <= failures <= 54 and ms[0] >= 100 and ms[-1] <= 2100)


@finding('chaos-exempt', CHAOS, '/health and replayed responses never fail in 100 calls each', DEFAULT)
def _():
    with ThreadPoolExecutor(20) as pool:
        health = [r.status for r in pool.map(lambda _: get('/health'), range(100))]
    k = key()
    retrying(lambda: auth(100, k))
    replays = [auth(100, k) for _ in range(100)]
    ok = set(health) == {200} and {(r.status, r.replayed) for r in replays} == {(200, 'true')}
    return f'{health.count(200)} of 100 /health calls and {sum(r.status == 200 for r in replays)} of 100 replays returned 200', ok


# ---- runner and report

STATUS = {True: 'confirmed', False: 'changed', None: 'not reproduced'}  # plus 'error' when a check crashes

NOT_COVERED = [
    'How long the bank keeps idempotency keys. The docs do not say, and finding out needs a wait of over a day.',
    'Whether a 500 that was not injected can follow a completed payment. Only the injected ones were seen.',
]


def run(f):
    start = time.time()
    try:
        configure(f.chaos)
        try:
            observed, ok = f.check()
        finally:
            tidy()
        status = STATUS[ok]
    except Exception as e:
        observed, status = ' '.join(f'The check raised {type(e).__name__}: {e}'.split())[:250], 'error'
    return observed, status, time.time() - start


def write_report(results):
    commit = subprocess.run(['git', '-C', str(ROOT / 'mock-bank'), 'rev-parse', 'HEAD'],
                            capture_output=True, text=True).stdout.strip()
    confirmed = sum(status == 'confirmed' for _, status in results.values())
    out = ['# The bank: experiment results', '',
           'This file is generated by `experiments/bank.py`. Do not edit it. '
           'To regenerate it, run `python3 experiments/bank.py`.', '',
           f'- Run date: {date.today()}', f'- Mock bank commit: `{commit}`',
           f'- {confirmed} of {len(FINDINGS)} findings confirmed', '']
    for section in dict.fromkeys(f.section for f in FINDINGS):
        out += [f'## {section}', '', '| Finding | Observed | Status |', '|---------|----------|--------|']
        for f in FINDINGS:
            if f.section == section:
                observed, status = results[f.id]
                out.append(f'| {f.claim} | {observed.replace("|", "/")} | {status} |')
        out.append('')
    out += ['## Not covered', ''] + [f'- {line}' for line in NOT_COVERED]
    REPORT.write_text('\n'.join(out) + '\n')


def main():
    only = sys.argv[sys.argv.index('--only') + 1] if '--only' in sys.argv else None
    todo = [f for f in FINDINGS if only in (None, f.id)]
    if not todo:
        sys.exit(f'No finding "{only}". Known: {", ".join(f.id for f in FINDINGS)}')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    results = {}
    start = time.time()
    try:
        teardown()
        for n, f in enumerate(todo, 1):
            print(f'[{n}/{len(todo)}] {f.id} ...', flush=True)
            observed, status, seconds = run(f)
            results[f.id] = observed, status
            print(f'    {status} ({seconds:.0f} s): {observed}', flush=True)
    finally:
        teardown()
    confirmed = sum(status == 'confirmed' for _, status in results.values())
    print(f'{confirmed} of {len(todo)} findings confirmed in {time.time() - start:.0f} s')
    if not only:
        write_report(results)
        print(f'Wrote {REPORT.relative_to(ROOT)}')
    sys.exit(0 if confirmed == len(todo) else 1)


if __name__ == '__main__':
    main()
