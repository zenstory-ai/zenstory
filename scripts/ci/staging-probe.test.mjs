import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import test from "node:test";

const probe = readFileSync(new URL("./staging-probe.pl", import.meta.url), "utf8");
const origin = "http://staging-prefect-server.railway.internal:4200/api";
const pool = "00000000-0000-4000-8000-000000000000";
const deployment = "00000000-0000-4000-8000-000000000002";
const worker = "00000000-0000-4000-8000-000000000001";
const poolPath = "/work_pools/zenstory-staging-pool";
const receiptName = "zenstory_staging_window";
const receiptPath = "/variables/name/" + receiptName;
const auth = "test-user:synthetic-secret";
const dsn = "postgresql://test-user:synthetic-password@postgres-yany.railway.internal:5432/railway";
const heartbeat = "2026-12-26T11:04:05.000Z";

const mockHttp = String.raw`package HTTP::Tiny;
use strict;
use warnings;
use JSON::PP qw(decode_json encode_json);
use MIME::Base64 qw(encode_base64);
my $responses = decode_json($ENV{MOCK_HTTP});
sub new {
    my ($class, %opts) = @_;
    die "unsafe HTTP options" if $opts{max_redirect}
        || $opts{proxy} || $opts{http_proxy} || $opts{https_proxy};
    die "missing auth" unless $opts{default_headers}->{authorization}
        eq ("Basic " . encode_base64($ENV{PREFECT_API_AUTH_STRING}, ""));
    return bless {}, $class;
}
sub request {
    my ($self, $method, $url, $options) = @_;
    die "unexpected origin" unless $url =~ s/^\Q$ENV{PREFECT_API_URL}\E//;
    open my $log, ">>", $ENV{MOCK_LOG} or die "log";
    print $log encode_json([$method, $url, defined($options->{content})
        ? decode_json($options->{content}) : undef]), "\n";
    my $response = shift @$responses or die "unexpected request";
    my $result = { status => $response->[0], content => encode_json($response->[1]) };
    $result->{protocol} = "HTTP/1.1" if $response->[0] != 599 || $response->[2];
    return $result;
}
1;
`;

const mockPsql = String.raw`#!/bin/sh
test "$PGCONNECT_TIMEOUT" = 5 || exit 1
test "$PGOPTIONS" = '-c default_transaction_read_only=on -c statement_timeout=5000' || exit 1
test -z "$PGHOSTADDR" || exit 1
test "$1" = -XAtq && test "$2" = --no-password && test "$3" = --set=ON_ERROR_STOP=1 || exit 1
test "$4" = "--dbname=$DB" && test "$5" = --command || exit 1
case "$6" in
  *"status IS NULL OR status NOT IN ('completed', 'completed_with_errors', 'failed')"*) ;;
  *) exit 1 ;;
esac
if [ "$MOCK_PSQL_FAIL" = 1 ]; then
    printf '%s\n' "$DB" >&2
    exit 42
fi
printf '3\n'
`;

function invoke(args, responses = [], environment = {}) {
  const dir = mkdtempSync(join(tmpdir(), "zenstory-staging-probe-"));
  try {
    mkdirSync(join(dir, "HTTP"));
    writeFileSync(join(dir, "HTTP", "Tiny.pm"), mockHttp);
    writeFileSync(join(dir, "psql"), mockPsql, { mode: 0o700 });
    const log = join(dir, "calls.jsonl");
    writeFileSync(log, "");
    const result = spawnSync("perl", ["-", ...args], {
      input: probe,
      encoding: "utf8",
      env: {
        ...process.env,
        PATH: dir + delimiter + process.env.PATH,
        PERL5LIB: dir,
        MOCK_HTTP: JSON.stringify(responses),
        MOCK_LOG: log,
        PREFECT_API_URL: origin,
        PREFECT_API_AUTH_STRING: auth,
        DB: dsn,
        PGHOSTADDR: "192.0.2.1",
        ...environment,
      },
    });
    if (result.error) throw result.error;
    return {
      ...result,
      calls: readFileSync(log, "utf8").trim().split("\n").filter(Boolean).map(row => JSON.parse(row)),
    };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("staging snapshot scopes pool deployments and keeps unattached flows in the shutdown count", () => {
  const result = invoke(["snapshot"], [
    [200, { id: pool, name: "zenstory-staging-pool", is_paused: true }],
    [200, [{ id: deployment }]],
    [200, [{ id: worker, work_pool_id: pool, status: "ONLINE", last_heartbeat_time: heartbeat, heartbeat_interval_seconds: 15 }]],
    [200, 2],
    [404, { detail: "Variable not found." }],
  ]);
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout), {
    pool, paused: true, deployments: [deployment], workers: { [worker]: heartbeat },
    interval: 15, flows: 2, jobs: 3, receipt: null,
  });
  assert.deepEqual(result.calls, [
    ["GET", poolPath, null],
    ["POST", "/deployments/filter", { limit: 100, offset: 0, work_pools: { id: { any_: [pool] } } }],
    ["POST", poolPath + "/workers/filter", { limit: 100, offset: 0, workers: { status: { any_: ["ONLINE"] } } }],
    ["POST", "/flow_runs/count", { flow_runs: { state: { type: { not_any_: ["COMPLETED", "FAILED", "CANCELLED", "CRASHED"] } } } }],
    ["GET", receiptPath, null],
  ]);
});

test("staging receipt write updates a named variable and creates it on 404", () => {
  const receipt = { leasedUntil: "2026-12-26T14:00:00Z", paused: false };
  const input = Buffer.from(JSON.stringify(receipt)).toString("base64");
  const update = invoke(["receipt", input], [[204, null]]);
  assert.equal(update.status, 0, update.stderr);
  assert.deepEqual(update.calls, [["PATCH", receiptPath, { value: receipt }]]);
  const create = invoke(["receipt", input], [[404, null], [201, null]]);
  assert.equal(create.status, 0, create.stderr);
  assert.deepEqual(JSON.parse(create.stdout), { ok: true });
  assert.deepEqual(create.calls, [
    ["PATCH", receiptPath, { value: receipt }],
    ["POST", "/variables/", { name: receiptName, value: receipt }],
  ]);
});

test("staging offline requires two transport errors and rejects an HTTP error as proof", () => {
  const offline = invoke(["offline"], [[599, null], [599, null]]);
  assert.equal(offline.status, 0, offline.stderr);
  assert.deepEqual(JSON.parse(offline.stdout), { offline: true });
  assert.deepEqual(offline.calls, [["GET", "/health", null], ["GET", "/health", null]]);
  for (const response of [[401, null], [599, null, true]]) {
    const online = invoke(["offline"], [response]);
    assert.equal(online.status, 0, online.stderr);
    assert.deepEqual(JSON.parse(online.stdout), { offline: false });
    assert.equal(online.calls.length, 1);
  }
});

test("staging checks reject out-of-scope hosts and suppress failed database output", () => {
  const pref = invoke(["pause"], [], { PREFECT_API_URL: "http://prefect-server.railway.internal:4200/api" });
  assert.equal(pref.stdout, "");
  assert.deepEqual(pref.calls, []);
  assert.match(pref.stderr, /unexpected Prefect origin/);
  const pg = invoke(["db"], [], { DB: dsn + "?host=postgres.railway.internal" });
  assert.equal(pg.stdout, "");
  assert.match(pg.stderr, /unexpected PostgreSQL origin/);
  const failure = invoke(["db"], [], { MOCK_PSQL_FAIL: "1" });
  assert.equal(failure.stdout, "");
  assert.match(failure.stderr, /PostgreSQL job count failed/);
  assert.doesNotMatch(failure.stderr, /synthetic-password/);
});
