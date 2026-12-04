import json
import os
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import Mock, patch

with tempfile.TemporaryDirectory() as import_mounts:
    with patch.dict(os.environ, {
        "O365_CLIENT_ID": "",
        "O365_CLIENT_SECRET": "",
        "O365_TENANT_ID": "",
        "MOUNTS_ROOT": import_mounts,
        "PRELIMS_PATH": import_mounts,
        "BACKGROUND_POLL_ENABLED": "false",
        "CONTAINER_DNS_REPAIR_ENABLED": "false",
    }):
        import app


class FtpRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            **dict.fromkeys(app.service_state),
            "recent_events": [],
        }
        state_patch = patch.object(app, "service_state", self.state)
        state_patch.start()
        self.addCleanup(state_patch.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.json"
        path_patch = patch.object(app, "FTP_STATE_PATH", self.path)
        path_patch.start()
        self.addCleanup(path_patch.stop)

    def emit(self, status, second, **fields):
        app.record_service_event("ftp_event", {
            "status": status, "timestamp": f"2026-12-04T13:00:{second:02d}Z", **fields,
        })

    def test_mailbox_recovery_does_not_mask_an_upload_failure(self):
        self.emit("transfer_failed", 1)
        self.emit("not_authenticated", 2)
        self.emit("authenticated", 3)
        self.assertIsNotNone(self.state["last_mailbox_error"])
        self.emit("poll_completed", 4)
        self.assertIsNone(self.state["last_mailbox_error"])
        self.assertEqual(self.state["last_transfer_error"]["status"], "transfer_failed")
        self.emit("message_moved", 5)
        self.assertIsNotNone(self.state["last_transfer_error"])
        self.emit("transfer_success", 6, ok=True)
        self.assertIsNone(self.state["last_transfer_error"])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), self.state)

    def test_legacy_state_reinstates_recent_unresolved_transfer_error(self):
        self.path.write_text(json.dumps({
            "last_poll_success": "2026-12-04T13:00:04Z",
            "last_transfer_error": {
                "status": "not_authenticated", "timestamp": "2026-12-04T13:00:02Z", "message": "timeout",
            },
            "recent_events": [{
                "status": "script_failed", "timestamp": "2026-12-04T13:00:01Z", "message": "failed",
            }],
        }), encoding="utf-8")
        app.load_service_state()
        self.assertIsNone(self.state["last_mailbox_error"])
        self.assertEqual(self.state["last_transfer_error"]["status"], "script_failed")

    def test_auth_timeout_does_not_queue_another_request(self):
        future = Future()
        executor = Mock()
        executor.submit.return_value = future
        with patch.multiple(app, O365_CONFIGURED=True, account=Mock(), auth_executor=executor,
                            auth_future=None, auth_failures=0, last_auth_check=0,
                            last_auth_ok=False, last_auth_error=None, O365_AUTH_TIMEOUT=0):
            self.assertFalse(app.ensure_authenticated()[0])
            self.assertFalse(app.ensure_authenticated(force=True)[0])
            executor.submit.assert_called_once()
            future.set_result(True)
            self.assertTrue(app.ensure_authenticated()[0])
            executor.submit.assert_called_once()
