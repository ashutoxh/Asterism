import io
import stat
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient

from asterism.live.provider_settings import ProviderSettings
from asterism.live.web import app_for
from asterism.live.workspace_access import announce_workspace
from asterism.store import ArtifactStore
from tests.workspace_client import workspace_client


class WorkspaceAccessTests(unittest.TestCase):
    address = "http://127.0.0.1:8765"

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.artifacts = ArtifactStore(Path(folder.name) / "artifacts")
        self.settings = ProviderSettings(self.artifacts.root)
        self.providers = Mock()
        self.providers.capabilities.return_value = {}
        self.app = self.new_app()

    def new_app(self):
        return app_for(
            "dbname=workspace_access_test",
            self.artifacts,
            "fixture-owner",
            self.providers,
            settings=self.settings,
        )

    def test_private_routes_require_authentication_before_dispatch(self):
        project = uuid4()
        run = uuid4()
        base = f"/api/live/{project}"
        with TestClient(self.app, base_url=self.address) as client:
            for path in ("/", "/workspace-session.js", "/app.js"):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(self.app.state.workspace_token, response.text)
                self.assertEqual(response.headers["referrer-policy"], "no-referrer")
            for method, path in (
                ("GET", "/api/investigations"),
                ("GET", "/api/live/config"),
                ("PUT", "/api/live/settings/openai"),
                ("POST", "/api/live/settings/openai/test"),
                ("DELETE", f"/api/investigations/{project}"),
                ("GET", f"{base}/events"),
                ("POST", f"{base}/runs"),
                ("GET", f"{base}/evidence/{run}"),
                ("GET", f"{base}/report?format=json"),
                ("POST", f"{base}/review-batch"),
                ("POST", f"{base}/restored-runs/{run}/approve"),
            ):
                with self.subTest(path=path):
                    response = client.request(method, path, json={})
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    self.assertEqual(response.headers["x-content-type-options"], "nosniff")
                    self.assertEqual(response.headers["referrer-policy"], "no-referrer")
                    self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertFalse(self.settings.path.exists())
            self.providers.capabilities.assert_not_called()

    def test_credentials_are_bound_to_the_running_workspace_and_origin(self):
        path = "/api/live/config"
        with workspace_client(self.app, base_url=self.address) as client:
            response = client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["providers"], {})
            for headers in (
                {"Host": "foreign.example"},
                {"Origin": "https://foreign.example"},
                {"Origin": "http://127.0.0.1:8766"},
                {"Sec-Fetch-Site": "same-site"},
            ):
                denied = client.get(path, headers=headers)
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(denied.headers["x-content-type-options"], "nosniff")
                self.assertEqual(denied.headers["referrer-policy"], "no-referrer")
            old_header = client.headers["Authorization"]
        with TestClient(self.new_app(), base_url=self.address) as restarted:
            self.assertEqual(
                restarted.get(path, headers={"Authorization": old_header}).status_code,
                401,
            )

    def test_redirected_server_output_never_logs_the_launch_credential(self):
        output = io.StringIO()
        token = self.app.state.workspace_token
        with redirect_stdout(output), announce_workspace(self.address, token):
            log = output.getvalue()
            self.assertNotIn(token, log)
            link = Path(log.strip().split("saved in ", 1)[1])
            self.assertEqual(
                link.read_text().strip(), f"{self.address}/#access={token}"
            )
            self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(link.parent.stat().st_mode), 0o700)
        self.assertFalse(link.exists())
