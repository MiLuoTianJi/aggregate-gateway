import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge.server import BridgeServer
from bridge.store import StateStore
from bridge.task_hub import TaskHub
from bridge.util import ProviderError


class FakeTaskProvider:
    def __init__(self, key, models, response=None):
        self.key = key
        self.name = key.upper()
        self.state = {
            "status": "connected",
            "plan": {"remaining": 100},
            "models": [dict(model, enabled=True, callable=True) for model in models],
        }
        self.response = response or (key + " result")
        self.requests = []
        self.fail = False

    def chat(self, payload, model):
        self.requests.append((payload, model))
        if self.fail:
            raise ProviderError("upstream unavailable", code="upstream_failed", status=502)
        return {"choices": [{"message": {"role": "assistant", "content": self.response}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}}


class FakeTaskManager:
    def __init__(self, providers):
        self.providers = {provider.key: provider for provider in providers}

    def get(self, key):
        return self.providers.get(key)

    def public_models(self):
        result = []
        for provider in self.providers.values():
            if provider.state.get("status") != "connected":
                continue
            for model in provider.state.get("models", []):
                if model.get("enabled", True) is False or model.get("callable", True) is False:
                    continue
                result.append({
                    **model, "provider": provider.key, "providerName": provider.name,
                    "publicId": "%s/%s" % (provider.key, model["id"]),
                    "free": model.get("free", False), "remaining": provider.state.get("plan", {}).get("remaining"),
                })
        return result


def wait_for_task(hub, task_id, timeout=2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = hub.get_task(task_id)
        if task and task["status"] not in ("queued", "running"):
            return task
        time.sleep(0.01)
    raise AssertionError("task did not finish")


class TaskHubTest(unittest.TestCase):
    def setUp(self):
        self.first = FakeTaskProvider("first", [
            {"id": "free-a", "name": "Free A", "free": True, "billing": "free"},
            {"id": "paid-a", "name": "Paid A", "free": False, "billing": "paid"},
        ], response="first plan")
        self.second = FakeTaskProvider("second", [
            {"id": "free-b", "name": "Free B", "free": True, "billing": "free"},
        ], response="second work")
        self.manager = FakeTaskManager([self.first, self.second])
        self.hub = TaskHub(self.manager, max_workers=2)

    def tearDown(self):
        self.hub.close()

    def test_free_only_single_call_picks_known_free_model(self):
        task = self.hub.create({"prompt": "Explain the plan", "workflow": "single", "costPolicy": "free-only"})
        result = wait_for_task(self.hub, task["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["steps"][0]["publicId"], "first/free-a")
        self.assertEqual(result["finalOutput"], "first plan")
        self.assertEqual(result["usage"]["total_tokens"], 12)

    def test_free_only_collaboration_spreads_across_providers_and_passes_prior_output(self):
        task = self.hub.create({"prompt": "Prepare a proposal", "workflow": "collaborate", "costPolicy": "free-only"})
        result = wait_for_task(self.hub, task["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual([step["role"] for step in result["steps"]], ["规划", "执行", "复核"])
        self.assertEqual(result["steps"][0]["provider"], "first")
        self.assertEqual(result["steps"][1]["provider"], "second")
        second_user = self.second.requests[0][0]["messages"][1]["content"]
        self.assertIn("first plan", second_user)
        third_user = self.first.requests[1][0]["messages"][1]["content"]
        self.assertIn("second work", third_user)
        self.assertIn("first plan", third_user)

    def test_free_only_never_falls_back_to_paid(self):
        manager = FakeTaskManager([FakeTaskProvider("paid", [{"id": "paid", "free": False}])])
        hub = TaskHub(manager)
        self.addCleanup(hub.close)
        with self.assertRaises(ProviderError) as caught:
            hub.create({"prompt": "Do it", "workflow": "single", "costPolicy": "free-only"})
        self.assertEqual(caught.exception.code, "task_no_free_model")

    def test_free_only_excludes_model_when_provider_quota_is_zero(self):
        self.first.state["plan"]["remaining"] = 0
        task = self.hub.create({"prompt": "Use an available free model", "workflow": "single", "costPolicy": "free-only"})
        result = wait_for_task(self.hub, task["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["steps"][0]["publicId"], "second/free-b")

    def test_free_only_rejects_model_with_unparseable_quota(self):
        self.first.state["plan"]["remaining"] = "not reported"
        self.second.state["plan"]["remaining"] = 0
        with self.assertRaises(ProviderError) as caught:
            self.hub.create({"prompt": "Use only verified free quota", "workflow": "single", "costPolicy": "free-only"})
        self.assertEqual(caught.exception.code, "task_no_free_model")

    def test_selected_workflow_rejects_unavailable_model(self):
        with self.assertRaises(ProviderError) as caught:
            self.hub.create({"prompt": "Do it", "workflow": "single", "costPolicy": "selected", "model": "missing/model"})
        self.assertEqual(caught.exception.code, "task_model_unavailable")

    def test_failed_step_skips_remaining_steps(self):
        self.second.fail = True
        task = self.hub.create({"prompt": "Review this", "workflow": "collaborate", "costPolicy": "selected",
                                "steps": [{"role": "规划", "model": "first/free-a"},
                                          {"role": "执行", "model": "second/free-b"},
                                          {"role": "复核", "model": "first/free-a"}]})
        result = wait_for_task(self.hub, task["id"])
        self.assertEqual(result["status"], "error")
        self.assertEqual([step["status"] for step in result["steps"]], ["completed", "error", "skipped"])
        self.assertIn("upstream unavailable", result["error"])

    def test_prompt_validation_and_history_are_memory_only(self):
        with self.assertRaises(ProviderError):
            self.hub.create({"prompt": "   "})
        task = self.hub.create({"prompt": "Private request", "workflow": "single", "costPolicy": "selected", "model": "first/free-a"})
        wait_for_task(self.hub, task["id"])
        self.assertIn("Private request", self.hub.get_task(task["id"])["prompt"])
        self.assertFalse(os.path.exists(os.path.join(tempfile.gettempdir(), "task-runs.json")))


class TaskHubApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ab-task-api-")
        cls.store = StateStore(root=cls.tmp.name)
        provider = FakeTaskProvider("first", [{"id": "free-a", "name": "Free A", "free": True}], response="API result")
        cls.manager = FakeTaskManager([provider])
        cls.server = BridgeServer(cls.store, cls.manager, port=0).start()
        cls.base = "http://127.0.0.1:%d" % cls.server.port
        cls.admin = cls.server.admin_token

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.tmp.cleanup()

    def request(self, path, method="GET", body=None, token=None):
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-Bridge-Token"] = token
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_task_api_requires_admin_token(self):
        status, _ = self.request("/api/tasks")
        self.assertEqual(status, 401)
        status, _ = self.request("/api/tasks", "POST", {"prompt": "x"})
        self.assertEqual(status, 401)

    def test_console_serves_task_hub_assets(self):
        for path in ("/", "/app.js", "/app.css"):
            with urllib.request.urlopen(self.base + path, timeout=5) as response:
                self.assertEqual(response.status, 200)
                content = response.read().decode("utf-8")
                if path == "/":
                    self.assertIn("任务中心", content)
                    self.assertIn(self.admin, content)
                    self.assertNotIn("__ADMIN_TOKEN__", content)
                elif path == "/app.js":
                    self.assertIn("/api/tasks", content)
                    self.assertIn("开始三步协作", content)
                else:
                    self.assertIn(".task-layout", content)
                    self.assertIn("@media (max-width:620px)", content)

    def test_task_submit_list_and_detail(self):
        status, body = self.request("/api/tasks", "POST", {"prompt": "Answer once", "workflow": "single", "costPolicy": "free-only"}, self.admin)
        self.assertEqual(status, 202)
        task_id = body["task"]["id"]
        deadline = time.time() + 2
        while time.time() < deadline:
            status, detail = self.request("/api/tasks/" + task_id, token=self.admin)
            if detail.get("task", {}).get("status") == "completed":
                break
            time.sleep(0.01)
        self.assertEqual(status, 200)
        self.assertEqual(detail["task"]["finalOutput"], "API result")
        status, listing = self.request("/api/tasks", token=self.admin)
        self.assertEqual(status, 200)
        self.assertEqual(listing["tasks"][0]["id"], task_id)


if __name__ == "__main__":
    unittest.main()
