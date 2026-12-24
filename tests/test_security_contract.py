"""Offline DLKLAP sensitive-output, storage and dependency security invariants."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class SecurityContracts(unittest.TestCase):
    def test_private_sessions_and_redacted_exceptions(self):
        component = ROOT / "custom_components/tapo_local"
        source = (component / "__init__.py").read_text()
        self.assertIn("private=True", source)
        self.assertIn("private=True", (component / "lock_session_store.py").read_text())
        self.assertNotIn("automatic session provisioning failed: {exc}", source)
        self.assertNotIn("local session is invalid: {exc}", source)

    def test_shared_dlklap_layout_preserves_legacy_storage(self):
        component = ROOT / "custom_components/tapo_local"
        for suffix in ("auth", "backend"):
            self.assertTrue((component / f"dlklap_{suffix}.py").is_file())
            self.assertFalse((component / f"dl100_{suffix}.py").exists())
        source = (component / "__init__.py").read_text()
        storage = (component / "lock_session_store.py").read_text()
        self.assertIn('f"{DOMAIN}.dl100_session.{entry_id}"', storage)
        self.assertIn("DL100_SESSION_STORE_VERSION", storage)
        self.assertIn("lock_store(hass, entry.entry_id)", source)
        for message in ("automatic session provisioning failed: {exc}",
                        "local session is invalid: {exc}"):
            self.assertNotIn(message, source)

    def test_no_unverified_tls_anywhere(self):
        for path in (ROOT / "custom_components/tapo_local").glob("*.py"):
            source = path.read_text()
            self.assertNotIn("CERT_NONE", source, path.name)
            self.assertNotIn("check_hostname = False", source, path.name)
            self.assertNotIn("_create_unverified_context", source, path.name)

    def test_dependency_range(self):
        manifest = json.loads((ROOT / "custom_components/tapo_local/manifest.json").read_text())
        self.assertIn("python-kasa>=0.11.0.1,<0.14.0", manifest["requirements"])

if __name__ == "__main__":
    unittest.main()
