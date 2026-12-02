from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from arthur_conversation_lease import (
    Connection,
    LoginRecord,
    PrivateConversation,
    Snapshot,
    authorize,
    complete_login,
    prepare_login,
    prompt_to_login,
    receipt_number,
)


class ArthurConversationLeaseTest(unittest.TestCase):
    def setUp(self):
        self.conversation_id = "a" * 32
        previous = Snapshot("before", LoginRecord("Arthur20990101000000", "登出"))
        prompt = prompt_to_login(self.conversation_id, previous)
        self.change = prepare_login(
            prompt,
            self.conversation_id,
            previous,
            confirmed=True,
            now=datetime(2099, 1, 2, tzinfo=timezone.utc),
        )
        self.snapshot = Snapshot("after", self.change.record)
        self.receipt = f"登入成功｜本次登入編號：\n{self.change.record.key}"
        self.connection = Connection(self.conversation_id, self.change.record.key)

    def finish(self, save, load):
        return complete_login(
            self.change,
            self.snapshot,
            self.conversation_id,
            save_connection=save,
            load_connection=load,
        )

    def test_receipt_is_returned_after_saving_and_reading_back(self):
        events = []
        with TemporaryDirectory() as directory:
            store = PrivateConversation(directory)

            def save(connection):
                events.append("save")
                store.save(connection)

            def load():
                events.append("load")
                return store.load()

            self.assertEqual(receipt_number(self.finish(save, load)), self.change.record.key)
            self.assertEqual(events, ["save", "load"])
            self.assertEqual(store.load(), self.connection)

    def test_save_return_without_persisting_is_not_a_success(self):
        save = Mock(return_value=None)
        with self.assertRaisesRegex(PermissionError, "PROOF_READBACK_MISSING"):
            self.finish(save, lambda: None)
        save.assert_called_once_with(self.connection)

    def test_save_failure_is_distinct_from_missing_readback(self):
        load = Mock()
        with self.assertRaisesRegex(PermissionError, "PROOF_SAVE_FAILED"):
            self.finish(Mock(side_effect=OSError("test save failure")), load)
        load.assert_not_called()

    def test_readback_must_match_the_registered_conversation_and_key(self):
        with self.assertRaisesRegex(PermissionError, "PROOF_READBACK_MISMATCH"):
            self.finish(Mock(), lambda: Connection("b" * 32, self.change.record.key))

    def test_original_private_record_is_required_even_when_registration_matches(self):
        for connection, current, error in (
            (None, None, "CONVERSATION_SOURCE_UNAVAILABLE"),
            (None, self.conversation_id, "PROOF_MISSING"),
            (self.connection, "b" * 32, "CONVERSATION_MISMATCH"),
        ):
            with self.subTest(error=error):
                with self.assertRaisesRegex(PermissionError, error):
                    authorize(connection, current, self.receipt, self.snapshot, client_id="test")

    def test_corrupt_private_record_is_distinct_from_missing_record(self):
        with TemporaryDirectory() as directory:
            store = PrivateConversation(directory)
            store.path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(PermissionError, "PROOF_INVALID"):
                store.load()

    def test_inactive_registration_is_rejected_even_when_private_record_matches(self):
        inactive = Snapshot("logged-out", LoginRecord(self.change.record.key, "登出"))
        with self.assertRaisesRegex(PermissionError, "CONVERSATION_NO_LONGER_ACTIVE"):
            authorize(self.connection, self.conversation_id, self.receipt, inactive, client_id="test")

    def test_fresh_process_can_resume_from_original_private_store(self):
        module_dir = Path(__file__).resolve().parent
        script = """
import sys
sys.path.insert(0, sys.argv[1])
from arthur_conversation_lease import LoginRecord, PrivateConversation, Snapshot, authorize
store = PrivateConversation(sys.argv[2])
current_id, key, receipt = sys.argv[3:]
snapshot = Snapshot("after", LoginRecord(key, "登入"))
print(authorize(store.load(), current_id, receipt, snapshot, client_id="test").require_login())
"""
        with TemporaryDirectory() as persistent_dir, TemporaryDirectory() as fresh_runtime:
            store = PrivateConversation(persistent_dir)
            receipt = self.finish(store.save, store.load)
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    script,
                    str(module_dir),
                    persistent_dir,
                    self.conversation_id,
                    self.change.record.key,
                    receipt,
                ],
                cwd=fresh_runtime,
                check=True,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.stdout.strip(), "AR")


if __name__ == "__main__":
    unittest.main()
