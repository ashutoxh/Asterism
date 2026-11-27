import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from asterism.live.provider_settings import APISettings, ProviderSettings
from asterism.live.providers import Providers
from asterism.live.web import app_for
from asterism.store import ArtifactStore, DomainError, connect, migrate
from tests.workspace_client import workspace_client


SAVED_KEY = "settings-test-key"
ENV_KEY = "environment-test-key"
ENV = {"OPENAI_API_KEY": ENV_KEY, "ASTERISM_OPENAI_MODEL": "environment-model"}


class ProviderSettingsTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.artifacts = ArtifactStore(Path(folder.name) / "artifacts")
        self.store = ProviderSettings(self.artifacts.root)

    def test_independent_provider_readers_see_changes_without_exposing_keys(self):
        server = Providers(ENV, settings=self.store)
        worker = Providers(ENV, settings=ProviderSettings(self.artifacts.root))
        self.assertEqual(
            server.api_credentials("openai"), (ENV_KEY, "environment-model")
        )
        self.store.save("openai", APISettings(model="saved-model", api_key=SAVED_KEY))
        self.store.save(
            "anthropic", APISettings(model="anthropic-model", api_key="other-key")
        )
        self.store.save("openai", APISettings(model="updated-model"))
        self.assertEqual(worker.api_credentials("openai"), (SAVED_KEY, "updated-model"))
        self.assertEqual(
            worker.api_credentials("anthropic"), ("other-key", "anthropic-model")
        )
        view = server.settings_view()["openai"]
        self.assertEqual(view["credential_source"], "workspace")
        self.assertNotIn(SAVED_KEY, str(view))
        self.assertNotIn(ENV_KEY, str(view))
        self.assertEqual(stat.S_IMODE(self.store.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o600)
        self.assertEqual(self.store.path.parent.parent, self.artifacts.root.parent.resolve())
        self.store.clear("openai")
        self.assertEqual(
            worker.api_credentials("openai"), (ENV_KEY, "environment-model")
        )
        self.assertTrue(worker.capabilities()["anthropic"]["ready"])

    def test_settings_reader_rejects_shared_file_or_symlink(self):
        self.store.save("openai", APISettings(model="saved-model", api_key=SAVED_KEY))
        self.store.path.chmod(0o644)
        with self.assertRaisesRegex(DomainError, "owner-only"):
            self.store.read()
        self.store.path.unlink()
        self.store.path.symlink_to(self.artifacts.root)
        with self.assertRaises(DomainError):
            self.store.read()

    def test_settings_routes_keep_health_explicit_and_block_active_provider_changes(
        self,
    ):
        dsn = os.environ.get("ASTERISM_TEST_DSN")
        if not dsn:
            self.skipTest("Set ASTERISM_TEST_DSN to a disposable database")
        with connect(dsn) as conn:
            migrate(conn)
        client = workspace_client(
            app_for(
                dsn,
                self.artifacts,
                "settings-test-owner",
                Providers(ENV, settings=self.store),
                settings=self.store,
            ),
            base_url="http://127.0.0.1",
        )
        path = "/api/live/settings"
        with (
            client,
            patch(
                "asterism.live.settings_web.check_api_model",
                return_value={"ok": True, "message": "Confirmed"},
            ) as check,
        ):
            state = client.get(path)
            self.assertEqual(state.status_code, 200)
            self.assertEqual(
                state.json()["workspace"],
                {"database_ready": True, "worker": "external"},
            )
            denied = client.put(
                f"{path}/openai",
                json={"model": "blocked", "api_key": SAVED_KEY},
                headers={"Origin": "https://example.com"},
            )
            self.assertEqual(denied.status_code, 403)
            self.assertFalse(self.store.path.exists())
            saved = client.put(
                f"{path}/openai", json={"model": "saved-model", "api_key": SAVED_KEY}
            )
            self.assertEqual(saved.status_code, 200)
            self.assertNotIn(SAVED_KEY, saved.text)
            config = client.get("/api/live/config")
            self.assertTrue(config.json()["providers"]["openai"]["ready"])
            self.assertNotIn(SAVED_KEY, config.text)
            check.assert_not_called()
            result = client.post(f"{path}/openai/test", json={})
            self.assertEqual(result.json(), {"ok": True, "message": "Confirmed"})
            check.assert_called_once_with("openai", SAVED_KEY, "saved-model")
            self.assertEqual(client.post(f"{path}/zai/test", json={}).status_code, 409)

            created = client.post(
                "/api/live/investigations",
                json={
                    "title": "Settings fixture",
                    "question": "Who provides the service?",
                },
            )
            self.assertEqual(created.status_code, 201)
            runs = f"/api/live/{created.json()['id']}/runs"
            approved = client.post(
                runs,
                json={
                    "question": "Who provides the service?",
                    "request_id": str(uuid4()),
                    "scope": {
                        "goal": "Identify the provider",
                        "questions": ["Who provides the service?"],
                        "queries": ["service provider"],
                    },
                    "roles": dict.fromkeys(
                        ("planning", "discovery", "extraction", "verification"),
                        "openai",
                    ),
                },
            )
            self.assertEqual(approved.status_code, 202)
            self.assertEqual(client.delete(f"{path}/openai").status_code, 409)
            self.assertEqual(
                client.put(f"{path}/openai", json={"model": "new-model"}).status_code,
                409,
            )
            self.assertEqual(
                client.put(
                    f"{path}/zai", json={"model": "zai-model", "api_key": "zai-key"}
                ).status_code,
                200,
            )
            client.post(f"{runs}/{approved.json()['id']}/cancel", json={})
            cleared = client.delete(f"{path}/openai")
            self.assertEqual(cleared.status_code, 200)
            self.assertEqual(
                cleared.json()["providers"]["openai"]["credential_source"],
                "environment",
            )
            self.assertNotIn(ENV_KEY, cleared.text)
