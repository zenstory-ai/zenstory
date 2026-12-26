"""Manage only the existing ZenStory staging deployments. No deploy or remove path."""

import argparse
import base64
import json
import os
import shlex
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROJECT = "cbe4812b-c4fd-4d4d-ae13-b06395b2c7f0"
ENV = "3fe557b3-467e-4256-98f7-961cfbe9394a"
SERVICES = {
    "Postgres-yaNy": "618cf7f2-b447-4df9-8fd1-2a77d61e117a",
    "Postgres-bZLy": "dbe59f6a-9265-4628-8f8d-eda2aca17fac",
    "Redis-VRTZ": "b21a4302-9ff3-48c2-8324-1712176475db",
    "staging-prefect-server": "d72bd93c-db4f-4002-975e-761f05b53c6b",
    "staging-prefect-worker": "f8c74749-aa35-4dc7-be9a-1b5a0fda4ea7",
    "staging-api": "9bd3a8b6-81df-4202-a3e2-104fcfd3486a",
}
DB, FLOW_DB, REDIS, SERVER, WORKER, API = SERVICES
READY = "https://staging-api-staging-a289.up.railway.app/health/ready"
IDLE = 90 * 60


class Unsafe(RuntimeError):
    """A missing or contradicted precondition must not authorize a change."""


def require(condition, message):
    if not condition:
        raise Unsafe(message)


def wait_for(check, label, timeout=180, delay=6):
    deadline = time.monotonic() + timeout
    while True:
        result = check()
        if result:
            return result
        require(time.monotonic() < deadline, "Timed out waiting for " + label)
        time.sleep(delay)


def graphql(query, *, read_probe=False, **variables):
    token = os.environ.get("STAGING_RAILWAY_TOKEN")
    if token:
        req = Request(
            "https://backboard.railway.com/graphql/v2",
            json.dumps(dict(query=query, variables=variables)).encode(),
            {
                "Project-Access-Token": token,
                "Content-Type": "application/json",
                "User-Agent": "ZenStory-Staging-CI/1.0",
            },
        )
        # A lost response is ambiguous for writes. Never reissue a stop, restart,
        # pool change, receipt write or sandbox lifecycle mutation automatically.
        attempts = 3 if read_probe or not query.lstrip().startswith("mutation") else 1
        for attempt in range(attempts):
            try:
                with urlopen(req, timeout=40) as response:
                    result = json.load(response)
                break
            except (URLError, TimeoutError, ConnectionError) as exc:
                if attempt + 1 == attempts or (
                    isinstance(exc, HTTPError) and exc.code not in (429, 502, 503, 504)
                ):
                    raise
                time.sleep(2**attempt)
    else:
        require(not os.getenv("GITHUB_ACTIONS"), "Missing staging project token")
        proc = subprocess.run(
            ["railway", "api", query, "--variables", json.dumps(variables)],
            capture_output=True,
            timeout=50,
        )
        require(proc.returncode == 0, "Railway CLI request failed")
        result = json.loads(proc.stdout)
    require(not result.get("errors") and result.get("data"), "Railway rejected operation")
    return result["data"]


def authenticate():
    if os.getenv("GITHUB_ACTIONS") or os.getenv("STAGING_RAILWAY_TOKEN"):
        scope = graphql("{projectToken{projectId environmentId}}")["projectToken"]
        require(scope == {"projectId": PROJECT, "environmentId": ENV}, "Wrong token scope")


def serving_deployment(name):
    # A skipped build is not a runnable image. Railway marks superseded images
    # REMOVED. Require exactly one still-successful deployment, never pick by age.
    query = """query($input:DeploymentListInput!){
      deployments(input:$input,first:2){edges{node{
        id serviceId environmentId status deploymentStopped instances{status} meta createdAt
      }}}}"""
    selector = dict(
        projectId=PROJECT, environmentId=ENV, serviceId=SERVICES[name], status={"in": ["SUCCESS"]}
    )
    edges = graphql(query, input=selector)["deployments"]["edges"]
    require(len(edges) == 1, "No unique serving deployment for " + name)
    d = edges[0]["node"]
    require(
        d["serviceId"] == SERVICES[name] and d["environmentId"] == ENV and d["status"] == "SUCCESS",
        "Invalid serving deployment",
    )
    check_source({name: d})
    return d


def inventory():
    env = graphql(
        """query($id:String!){
      environment(id:$id){id name projectId serviceInstances{edges{node{
        serviceId serviceName environmentId activeDeployments{id status deploymentStopped}
        latestDeployment{id status deploymentStopped instances{status} meta createdAt}
      }}}}}""",
        id=ENV,
    )["environment"]
    require(
        (env["id"], env["name"], env["projectId"]) == (ENV, "staging", PROJECT),
        "Unexpected Railway environment",
    )
    items = {}
    for edge in env["serviceInstances"]["edges"]:
        node = edge["node"]
        name = node["serviceName"]
        require(
            node["environmentId"] == ENV
            and SERVICES.get(name) == node["serviceId"]
            and name not in items,
            "Unexpected staging service",
        )
        d = node["latestDeployment"]
        require(d and d["id"], "Missing deployment for " + name)
        if d["status"] in ("FAILED", "SKIPPED") or (name == SERVER and d["status"] == "WAITING"):
            pending = d["status"]
            d = serving_deployment(name)
            d["newer"] = pending
        d["overlap"] = any(
            other["id"] != d["id"] and not other["deploymentStopped"]
            for other in node["activeDeployments"]
        )
        items[name] = d
    require(items.keys() == SERVICES.keys(), "Incomplete staging inventory")
    return items


def stable(d):
    return d["status"] == "SUCCESS" and not d["overlap"]


def running(d):
    return (
        stable(d)
        and d["deploymentStopped"] is False
        and any(instance["status"] == "RUNNING" for instance in d["instances"])
    )


def stopped(d):
    return (
        stable(d)
        and d["deploymentStopped"] is True
        and not any(instance["status"] == "RUNNING" for instance in d["instances"])
    )


def fingerprint(items):
    return {
        name: [d["id"], d["meta"]["imageDigest"], d["meta"].get("commitHash")]
        for name, d in items.items()
    }


def check_source(items):
    for name, d in items.items():
        meta = d["meta"]
        require(meta.get("imageDigest"), "Missing digest for " + name)
        if name in (API, SERVER, WORKER):
            require(
                meta.get("branch") == "main" and meta.get("commitHash"),
                "Unexpected Git source for " + name,
            )


def transition(name, start, baseline):
    items = inventory()
    d = items[name]
    require(
        stable(d) and fingerprint({name: d})[name] == baseline[name], "Deployment changed for " + name
    )
    if not start:
        require(
            fingerprint(items) == baseline
            and all(stable(x) and not x.get("newer") for x in items.values()),
            "Staging rollout detected during close",
        )
    desired, previous = (running, stopped) if start else (stopped, running)
    if desired(d):
        return
    require(previous(d), "Ambiguous service state for " + name)
    field = "deploymentRestart" if start else "deploymentStop"
    print(field, name, flush=True)
    result = graphql("mutation($id:String!){" + field + "(id:$id)}", id=d["id"])
    require(result.get(field) is True, "Unconfirmed " + field)

    def arrived():
        current = inventory()
        require(
            fingerprint({name: current[name]})[name] == baseline[name], "Deployment replaced for " + name
        )
        return desired(current[name])

    wait_for(arrived, name, timeout=360)


@contextmanager
def private_probe():
    # Resolve only these references inside staging. No DB passwords in Actions.
    spec = {
        "environmentId": ENV,
        "networkIsolation": "PRIVATE",
        "image": "postgres:17-bookworm",
        "destroyAfterIdleMinutes": 10,
        "variables": {
            "DB": "${{Postgres-yaNy.DATABASE_URL}}",
            "PREFECT_API_URL": "${{staging-api.PREFECT_API_URL}}",
            "PREFECT_API_AUTH_STRING": "${{staging-api.PREFECT_API_AUTH_STRING}}",
        },
    }
    box = graphql(
        """mutation($spec:SandboxCreateInput!){
      sandboxCreate(input:$spec){id environmentId networkIsolation}}""",
        spec=spec,
    )["sandboxCreate"]
    require(
        box["environmentId"] == ENV and box["networkIsolation"] == "PRIVATE", "Unexpected sandbox scope"
    )
    args = {"env": ENV, "id": box["id"]}
    try:

        def available():
            status = graphql(
                """query($id:String!,$env:String!){
              sandbox(id:$id,environmentId:$env){status}}""",
                **args,
            )["sandbox"]["status"]
            require(status in ("CREATING", "RUNNING"), "Sandbox failed")
            return status == "RUNNING"

        wait_for(available, "private staging probe")
        script = Path(__file__).with_name("staging-probe.pl").read_text()

        def probe(action, receipt=None):
            command = ["perl", "-", action]
            if receipt is not None:
                command.append(base64.b64encode(json.dumps(receipt).encode()).decode())
            cmd = shlex.join(command) + " <<'PROBE'\n" + script + "\nPROBE"
            result = graphql(
                """mutation($id:String!,$env:String!,$cmd:String!){
              sandboxExec(id:$id,environmentId:$env,command:$cmd,timeoutSec:25)
              {exitCode stdout timedOut truncated}}""",
                **args,
                read_probe=action in ("snapshot", "offline", "db"),
                cmd=cmd,
            )["sandboxExec"]
            require(
                result["exitCode"] == 0 and not result["truncated"] and not result["timedOut"],
                "Private probe failed at " + action,
            )
            report = json.loads(result["stdout"])
            if action in ("pause", "resume", "receipt"):
                require(report["ok"] is True, "Unconfirmed " + action)
            return report

        yield probe
    finally:
        destroyed = graphql(
            """mutation($id:String!,$env:String!){
          sandboxDestroy(id:$id,environmentId:$env){id}}""",
            **args,
        )["sandboxDestroy"]
        require(destroyed and destroyed["id"] == args["id"], "Sandbox cleanup not acknowledged")


def recent_traffic(api):
    logs = graphql(
        """query($id:String!){
      httpLogs(deploymentId:$id,limit:100){timestamp path}}""",
        id=api["id"],
    )["httpLogs"]
    return any(
        row["path"].split("?")[0] not in ("/health", "/health/ready")
        and timestamp(row["timestamp"]) >= time.time() - IDLE
        for row in logs
    ) or (len(logs) >= 100 and min(timestamp(row["timestamp"]) for row in logs) >= time.time() - IDLE)


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def ready():
    try:
        with urlopen(READY, timeout=8) as response:
            return response.status == 200 and response.url == READY
    except OSError:
        return False


def snapshot(probe):
    info = probe("snapshot")
    require(
        info["pool"] and len(info["deployments"]) >= 4 and type(info["paused"]) is bool,
        "Invalid staging pool",
    )
    return info


def idle(info):
    return info["jobs"] == 0 and info["flows"] == 0


def matching(info, receipt):
    require(
        info["pool"] == receipt["pool"] and info["deployments"] == receipt["deployments"],
        "Prefect pool or registration changed",
    )


def heartbeat(info, previous):
    return any(
        worker in previous
        and timestamp(at) > timestamp(previous[worker])
        and timestamp(at) > time.time() - 120
        for worker, at in info["workers"].items()
    )


def wake(probe, before, *, prepare=False, minutes=90):
    # Wait for CI may already have queued the new API/worker. Never wait for
    # Git deployments from the push workflow that Railway itself is waiting on.
    deferred = {name for name, d in before.items() if d["status"] == "WAITING"}
    require(not deferred or (prepare and deferred <= {WORKER, API}), "Concurrent Git deployment")
    base = fingerprint({k: v for k, v in before.items() if k not in deferred})
    for name in SERVICES:
        if name in deferred:
            continue
        if name == API and WORKER in deferred:
            continue
        transition(name, True, base)
        if name == SERVER:

            def live_pool():
                try:
                    return snapshot(probe)
                except Unsafe:
                    return None

            info = wait_for(live_pool, "Prefect health")
            receipt = info["receipt"] or {}
            if receipt.get("closing"):
                matching(info, receipt)
                for service in (DB, FLOW_DB, REDIS):
                    require(
                        base[service] == receipt["sources"][service],
                        "Data deployment changed while stopped",
                    )
    if deferred:
        print("Dependencies ready, awaiting provider Git deployment")
        return
    wait_for(ready, "API readiness")
    if receipt.get("closing") or not all(map(running, before.values())) or not info["workers"]:
        initial = wait_for(lambda: snapshot(probe)["workers"], "online worker")

        def fresh():
            current = snapshot(probe)
            return current if heartbeat(current, initial) else None

        info = wait_for(fresh, "advancing worker heartbeat", delay=12)
    require(len(info["workers"]) == 1, "Expected exactly one online staging worker")
    current = inventory()
    require(
        all(map(running, current.values())) and fingerprint(current) == base,
        "Unstable deployments after wake",
    )
    if receipt.get("closing"):
        matching(info, receipt)
        if receipt.get("worker_stopped"):
            require(
                not set(info["workers"]).intersection(receipt["workers"]), "Previous worker still online"
            )
        old_worker = receipt["sources"][WORKER][0]
        if base[WORKER][0] != old_worker:
            old = graphql(
                "query($id:String!){deployment(id:$id){environmentId serviceId status}}", id=old_worker
            )["deployment"]
            require(
                (old["environmentId"], old["serviceId"], old["status"])
                == (ENV, SERVICES[WORKER], "REMOVED"),
                "Old worker deployment not removed",
            )
        if not receipt["was_paused"] and info["paused"]:
            probe("resume")
        require(snapshot(probe)["paused"] == receipt["was_paused"], "Pool pause state changed")
    probe(
        "receipt",
        {"closing": False, "until": max(receipt.get("until", 0), int(time.time() + 60 * minutes))},
    )
    print("Staging ready. Window extended", minutes, "minutes")


def close(probe, before, manual=False):
    initial = snapshot(probe)
    saved = initial["receipt"] or {}
    if saved.get("closing"):
        print("Recovering an interrupted close")
        wake(probe, before)
        return
    if not manual and saved.get("until", 0) > time.time():
        print("Active test window, keeping staging online")
        return
    if not idle(initial) or recent_traffic(before[API]):
        print("Recent traffic or unfinished work, keeping staging online")
        return
    require(len(initial["workers"]) == 1, "Cannot confirm single worker state")
    base = fingerprint(before)
    receipt = dict(
        closing=True,
        sources=base,
        workers=initial["workers"],
        was_paused=initial["paused"],
        pool=initial["pool"],
        deployments=initial["deployments"],
    )
    probe("receipt", receipt)
    try:
        if not initial["paused"]:
            probe("pause")

        def drained():
            state = snapshot(probe)
            matching(state, receipt)
            require(
                state["paused"] and idle(state) and state["receipt"] == receipt,
                "Pool resumed, lease changed or new work arrived",
            )
            return state

        first = drained()
        time.sleep(max(30, first["interval"]) + 2)
        second = drained()
        require(
            set(first["workers"]) == set(second["workers"]) == set(initial["workers"])
            and heartbeat(second, first["workers"]),
            "Worker changed or stopped heartbeating",
        )
        require(not recent_traffic(before[API]), "New staging activity")
        # Fence new submissions before disconnecting the consumer.
        transition(API, False, base)
        drained()
        transition(WORKER, False, base)
        wait_for(lambda: not drained()["workers"], "all workers offline", timeout=240, delay=12)
        time.sleep(5)
        require(not drained()["workers"], "Worker returned")
        receipt["worker_stopped"] = True
        probe("receipt", receipt)
        drained()
        transition(SERVER, False, base)
        require(probe("offline")["offline"], "Prefect Server still responding")
        require(probe("db")["jobs"] == 0, "Job appeared after drain")
        for name in (REDIS, FLOW_DB, DB):
            transition(name, False, base)
        require(all(map(stopped, inventory().values())), "Incomplete stop")
        print("All six staging deployments stopped, volumes retained")
    except Exception:
        print("Close interrupted. Restoring the current staging deployments", flush=True)
        current = inventory()
        check_source(current)
        wake(probe, current, prepare=True)
        raise


def run(action, minutes):
    authenticate()
    items = inventory()
    print(
        {
            name: "stopped" if stopped(d) else "running" if running(d) else d["status"]
            for name, d in items.items()
        },
        flush=True,
    )
    if action == "status":
        return
    if action in ("idle", "close") and all(map(stopped, items.values())):
        return
    if action in ("idle", "close") and any(d.get("newer") or not stable(d) for d in items.values()):
        print("New or unsettled deployment, refusing shutdown")
        return
    check_source({k: d for k, d in items.items() if d["status"] == "SUCCESS"})
    if action == "prepare":
        require(
            all(
                stable(d) or (d["status"] == "WAITING" and d["meta"].get("branch") == "main")
                for d in items.values()
            ),
            "Unexpected concurrent rollout",
        )
        if all(map(running, items.values())) or (
            all(running(items[n]) for n in (DB, FLOW_DB, REDIS, SERVER))
            and any(d["status"] == "WAITING" for d in items.values())
        ):
            print("Required data services and Prefect Server already running")
            return
    if action == "verify":
        sha = os.environ["DEPLOYED_SHA"]
        if not sha or not any(items[n]["meta"].get("commitHash") == sha for n in (API, WORKER, SERVER)):
            print("Ignoring superseded deployment event")
            return
        if (
            not all(map(stable, items.values()))
            or any(d.get("newer") for d in items.values())
            or all(map(stopped, items.values()))
        ):
            print("Awaiting final deployment event or next reconciliation")
            return
    if action in ("close", "idle") and all(map(running, items.values())):
        if recent_traffic(items[API]):
            print("Recent API traffic, skipping close")
            return
        if action == "idle" and any(
            timestamp(d["createdAt"]) > time.time() - IDLE for d in items.values()
        ):
            print("Recent deployment, keeping preview online")
            # A successful rolling deployment can leave the work pool paused
            # when the provider webhook is delayed. Recheck its receipt below.
            with private_probe() as probe:
                if (snapshot(probe)["receipt"] or {}).get("closing"):
                    wake(probe, items)
            return
    elif action == "close":
        raise Unsafe("Incomplete staging state, use open first")
    with private_probe() as probe:
        if action in ("idle", "close") and all(map(running, items.values())):
            close(probe, items, manual=action == "close")
        else:
            wake(probe, items, prepare=action == "prepare", minutes=minutes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["open", "prepare", "verify", "idle", "status", "close"])
    parser.add_argument("--minutes", type=int, choices=[90, 180, 360], default=90)
    opts = parser.parse_args()
    run(opts.action, opts.minutes)
