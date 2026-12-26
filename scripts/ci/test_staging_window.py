"""Run the full staging stop/restart protocol against a simulated control plane."""

import copy
import os
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import staging_window as w


def fixtures():
    return {
        name: {
            "id": name + "-id",
            "status": "SUCCESS",
            "deploymentStopped": False,
            "overlap": False,
            "instances": [{"status": "RUNNING"}],
            "createdAt": "2026-01-01T00:00:00Z",
            "meta": {"branch": "main", "commitHash": name + "-source", "imageDigest": name + "-digest"},
        }
        for name in w.SERVICES
    }


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.items = fixtures()
        self.ops = []
        self.worker = "original"
        self.tick = 0
        self.state = dict(
            lease=None,
            receipt=None,
            pool="test-pool",
            deployments=list("abcd"),
            paused=False,
            jobs=0,
            flows=0,
            interval=30,
        )
        self.mock("inventory", side_effect=lambda: copy.deepcopy(self.items))
        self.mock("graphql", side_effect=self.graphql)
        self.mock("private_probe", return_value=nullcontext(self.probe))
        self.mock("ready", return_value=True)
        self.traffic = self.mock("recent_traffic", return_value=False)
        self.mock("authenticate")
        self.sleep = self.enterContext(patch.object(w.time, "sleep"))

    def mock(self, name, **kwargs):
        return self.enterContext(patch.object(w, name, **kwargs))

    def graphql(self, query, id):
        start = "deploymentRestart" in query
        field = "deploymentRestart" if start else "deploymentStop"
        self.assertIn(field, query)
        name = id.removesuffix("-id")
        self.assertIn(name, w.SERVICES)
        self.ops.append((field, name))
        self.items[name].update(
            deploymentStopped=not start, instances=[{"status": "RUNNING"}] if start else []
        )
        if name == w.WORKER and start:
            self.worker = "new"
        return {field: True}

    def probe(self, action, receipt=None):
        if action == "snapshot":
            self.tick += 1
            at = datetime.now(timezone.utc) + timedelta(seconds=self.tick)
            workers = {self.worker: at.isoformat()} if w.running(self.items[w.WORKER]) else {}
            return dict(copy.deepcopy(self.state), workers=workers)
        if action == "offline":
            return {"offline": w.stopped(self.items[w.SERVER])}
        if action == "db":
            return {"jobs": self.state["jobs"]}
        if action == "receipt":
            self.state["receipt"] = copy.deepcopy(receipt)
        else:
            self.assertIn(action, ("pause", "resume"))
            self.state["paused"] = action == "pause"
        return {"ok": True}

    def test_whole_environment_cycle_preserves_identity_and_lease(self):
        initial = w.fingerprint(self.items)
        w.run("close", 90)
        self.assertEqual(self.ops, [("deploymentStop", k) for k in reversed(w.SERVICES)])
        self.assertTrue(self.state["paused"])
        self.sleep.assert_any_call(32)
        w.run("idle", 90)
        w.run("open", 180)
        self.assertEqual(self.ops[6:], [("deploymentRestart", k) for k in w.SERVICES])
        self.assertFalse(self.state["paused"])
        self.assertEqual(w.fingerprint(self.items), initial)
        w.run("idle", 90)
        self.assertEqual(len(self.ops), 12)

    def test_operator_pause_is_preserved(self):
        self.state["paused"] = True
        w.run("close", 90)
        w.run("open", 90)
        self.assertTrue(self.state["paused"])

    def test_active_jobs_and_requests_block_even_manual_close(self):
        for kind in ("jobs", "flows"):
            self.state[kind] = 1
            w.run("close", 90)
            self.state[kind] = 0
        self.traffic.return_value = True
        w.run("close", 90)
        self.assertFalse(self.ops)
        self.assertIsNone(self.state["receipt"])

    def test_new_work_during_drain_restores_original_state(self):
        self.sleep.side_effect = lambda _: self.state.update(jobs=1)
        with self.assertRaisesRegex(w.Unsafe, "new work"):
            w.run("close", 90)
        self.assertFalse(self.ops)
        self.assertFalse(self.state["paused"])

    def test_job_arriving_after_api_stop_reopens_api(self):
        original = self.graphql

        def late_job(query, id):
            self.state["jobs"] = 1
            return original(query, id)

        w.graphql.side_effect = late_job
        with self.assertRaisesRegex(w.Unsafe, "new work"):
            w.run("close", 90)
        self.assertEqual(self.ops, [("deploymentStop", w.API), ("deploymentRestart", w.API)])
        self.assertFalse(self.state["paused"])

    def test_git_waiting_prepares_dependencies_without_waiting_for_provider(self):
        w.run("close", 90)
        self.ops.clear()
        for name in (w.API, w.WORKER):
            self.items[name].update(status="WAITING", meta={"branch": "main"})
        w.run("prepare", 90)
        self.assertEqual([name for _, name in self.ops], [w.DB, w.FLOW_DB, w.REDIS, w.SERVER])
        self.assertTrue(self.state["paused"])
        w.ready.assert_not_called()

    def test_changed_deployment_and_overlap_refuse_stop(self):
        base = w.fingerprint(self.items)
        self.items[w.WORKER]["id"] = "replacement"
        with self.assertRaises(w.Unsafe):
            w.transition(w.API, False, base)
        self.items[w.API]["overlap"] = True
        w.run("idle", 90)
        self.assertFalse(self.ops)

    def test_running_main_push_has_no_probe_dependency(self):
        w.run("prepare", 90)
        w.private_probe.assert_not_called()
        self.assertFalse(self.ops)

    def test_webhook_only_accepts_current_source(self):
        with patch.dict(os.environ, {"DEPLOYED_SHA": "obsolete"}):
            w.run("verify", 90)
        w.private_probe.assert_not_called()
        with patch.dict(os.environ, {"DEPLOYED_SHA": self.items[w.API]["meta"]["commitHash"]}):
            w.run("verify", 90)
        self.assertFalse(self.state["receipt"]["closing"])
        self.assertFalse(self.ops)

    def test_manual_pause_and_failed_latest_do_not_authorize_stop(self):
        self.items[w.SERVER]["newer"] = "FAILED"
        w.run("close", 90)
        self.assertFalse(self.ops)
        w.private_probe.assert_not_called()

    def test_wrong_branch_rejected(self):
        self.items[w.WORKER]["meta"]["branch"] = "release-production"
        with self.assertRaises(w.Unsafe):
            w.run("close", 90)
        self.assertFalse(self.ops)


class ScopeTests(unittest.TestCase):
    def test_disconnect_retries_reads_only(self):
        with (
            patch.dict(os.environ, {"STAGING_RAILWAY_TOKEN": "dummy"}),
            patch.object(w, "urlopen", side_effect=w.URLError("EOF")) as send,
            patch.object(w.time, "sleep"),
        ):
            for query, reading, attempts in [
                ("query { environment }", False, 3),
                ("mutation { sandboxExec }", True, 3),
                ("mutation { deploymentStop }", False, 1),
                ("mutation { deploymentRestart }", False, 1),
                ("mutation { sandboxExec }", False, 1),
            ]:
                send.reset_mock()
                with self.assertRaises(w.URLError):
                    w.graphql(query, read_probe=reading)
                self.assertEqual(send.call_count, attempts)

    def test_recovery_requires_a_single_serving_deployment(self):
        item = fixtures()[w.SERVER]
        item.update(serviceId=w.SERVICES[w.SERVER], environmentId=w.ENV)
        edges = [{"node": item}]
        with patch.object(w, "graphql", return_value={"deployments": {"edges": edges}}):
            self.assertEqual(w.serving_deployment(w.SERVER), item)
            edges.append({"node": item})
            with self.assertRaisesRegex(w.Unsafe, "unique"):
                w.serving_deployment(w.SERVER)

    def test_production_token_refused_before_inventory(self):
        with (
            patch.dict(os.environ, {"STAGING_RAILWAY_TOKEN": "dummy"}),
            patch.object(
                w,
                "graphql",
                return_value={"projectToken": {"projectId": w.PROJECT, "environmentId": "prod"}},
            ) as gql,
        ):
            with self.assertRaisesRegex(w.Unsafe, "scope"):
                w.run("open", 90)
            gql.assert_called_once()

    def test_substituted_service_rejected(self):
        env = {
            "projectId": w.PROJECT,
            "name": "staging",
            "id": w.ENV,
            "serviceInstances": {
                "edges": [
                    {"node": {"environmentId": w.ENV, "serviceName": w.API, "serviceId": "foreign"}}
                ]
            },
        }
        with patch.object(w, "graphql", return_value={"environment": env}):
            with self.assertRaisesRegex(w.Unsafe, "Unexpected staging service"):
                w.inventory()

    def test_readiness_does_not_extend_window_but_user_activity_does(self):
        rows = [{"timestamp": datetime.now(timezone.utc).isoformat(), "path": "/health/ready"}]
        with patch.object(w, "graphql", return_value={"httpLogs": rows}):
            self.assertFalse(w.recent_traffic({"id": "test"}))
            rows[0]["path"] = "/api/v1/projects"
            self.assertTrue(w.recent_traffic({"id": "test"}))


if __name__ == "__main__":
    unittest.main()
