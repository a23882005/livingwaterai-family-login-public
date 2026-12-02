"""Verify the authorization boundary and its exact login-store call counts."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_arthur_login import Pilot, VerifiedLoginReply
from menu_work import MenuWork


class LocalMenu:
    def __init__(self, auth):
        self.auth = auth

    def select(self, number, *, payload=None):
        return self.auth.require_login(), number, payload


class WorkTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.pilot = Pilot(Path(temp.name))
        self.flow, self.registration, self.login = self.pilot.login()
        self.context = "original"
        self.auth_used_by_menu = None
        self.work = self.make_work()

    def make_work(self):
        def build(auth):
            self.auth_used_by_menu = auth
            return LocalMenu(auth)

        return MenuWork(
            account="AR", client_id="fixture-client", current_context=lambda: self.context,
            authorize_entry=lambda: self.flow.authorize_work(), build_menu=build,
            logout=lambda: self.flow.logout(),
        )

    def run_counted_step(self, github, expected, operation):
        before = github.call_count, self.pilot.verified
        result = operation()
        after = github.call_count, self.pilot.verified
        self.assertEqual(tuple(current - earlier for current, earlier in zip(after, before)), expected)
        return result

    def test_all_14_items_read_github_once_only_on_entry(self):
        with patch.object(self.pilot.github, "read", wraps=self.pilot.github.read) as gh:
            for number in range(1, 15):
                with self.subTest(menu=f"{number:02}"):
                    selected = self.run_counted_step(gh, (1, 0), lambda: self.work.start(f"{number:02}"))
                    self.assertEqual(selected, ("AR", number, None))

    def test_arthur_readonly_12_uses_one_read_and_passes_only_scoped_auth(self):
        original = next(self.flow.conversation.verified_replies_newest_first())
        reply = VerifiedLoginReply(original.receipt, original.message.replace("\n", "  \n") + "\n\n☰ Menu")
        seen = []

        def select_target(auth):
            seen.append(auth)
            return auth.require_login(), auth.client_id, "fixture-target"

        gate = self.flow.readonly_menu12_work(select_target)
        with (patch.object(self.flow.conversation, "verified_replies_newest_first", return_value=iter([reply])),
              patch.object(self.pilot.github, "read", wraps=self.pilot.github.read) as gh):
            self.assertEqual(gate.start("12"), ("AR", "fixture-client", "fixture-target"))
            with self.assertRaisesRegex(ValueError, "READONLY_MENU12_ONLY"):
                gate.advance(12, payload={"action": "save"})
            gh.assert_called_once_with("Arthur")
        self.assertEqual(len(seen), 1)
        self.assertEqual(self.pilot.verified, 1)
        gate.finish()
        with self.assertRaises(PermissionError):
            seen[0].require_login()

    def test_arthur_readonly_12_preserves_waiting_selection_without_original_evidence(self):
        other = self.pilot.flow("branch", inherited="original")
        gate = other.readonly_menu12_work(lambda auth: self.fail("Opened 12 without original evidence"))
        with patch.object(self.pilot.github, "read", side_effect=AssertionError("unexpected GitHub read")):
            with self.assertRaisesRegex(PermissionError, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE"):
                gate.start(12)
        self.assertEqual(gate.pending_selection.number, 12)

    def test_03_06_12_substeps_and_closure_make_no_login_queries(self):
        steps_by_menu = {
            3: ("回答訪談", "改答案", "比較方案", "確認採用目標"),
            6: ("填券商", "補金額", "上傳截圖", "確認儲存"),
            12: ("回答健檢題", "查看建議", "重算比例", "看預覽", "先不儲存"),
        }
        with patch.object(self.pilot.github, "read", wraps=self.pilot.github.read) as gh:
            for menu, steps in steps_by_menu.items():
                with self.subTest(menu=menu, step="開工"):
                    self.run_counted_step(gh, (1, 0), lambda: self.work.start(menu))
                for step in steps:
                    with self.subTest(menu=menu, step=step):
                        payload = {"step": step}
                        result = self.run_counted_step(
                            gh, (0, 0), lambda: self.work.advance(menu, payload=payload)
                        )
                        self.assertEqual(result, ("AR", menu, payload))
                with self.subTest(menu=menu, step="結束"):
                    self.run_counted_step(gh, (0, 0), self.work.finish)
                    with self.assertRaisesRegex(PermissionError, "NEEDS_ENTRY_CHECK"):
                        self.work.advance(menu)
                with self.subTest(menu=menu, step="重開同一選單"):
                    self.run_counted_step(gh, (1, 0), lambda: self.work.start(menu))

    def test_waiting_item_opens_with_just_confirmed_login_without_github_read(self):
        self.context = "waiting"
        self.flow = self.pilot.flow(self.context)
        self.work = self.make_work()
        payload = {"review_id": "preserved"}
        with self.assertRaisesRegex(PermissionError, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE"):
            self.work.start(12, payload=payload)
        pending = self.work.pending_selection
        self.assertEqual((pending.conversation_id, pending.number, pending.payload), (self.context, 12, payload))
        self.pilot.now += timedelta(seconds=1)
        _, _, confirmed = self.pilot.login(self.context)
        cold = self.make_work()
        with patch.object(self.pilot.github, "read", side_effect=AssertionError("unexpected GitHub read")):
            self.context = "fork"
            with self.assertRaisesRegex(PermissionError, "CONTEXT_UNAVAILABLE"):
                cold.continue_after_login(confirmed, pending=pending)
            self.context = "waiting"
            self.assertEqual(cold.continue_after_login(confirmed, pending=pending), ("AR", 12, payload))
            self.assertEqual(cold.advance(12), ("AR", 12, None))

    def test_new_work_rechecks_and_ends_previous_local_authorization(self):
        self.work.start(12)
        previous_auth = self.auth_used_by_menu
        self.work.start(3)
        with self.assertRaisesRegex(PermissionError, "CONTEXT_UNAVAILABLE"):
            previous_auth.require_login()
        with self.assertRaisesRegex(PermissionError, "NEEDS_ENTRY_CHECK"):
            self.work.advance(12, payload={"step": "previous item"})
        self.assertEqual(self.work.advance(3), ("AR", 3, None))

    def test_cold_work_recovery_checks_once_when_opening_again(self):
        self.work.start(12)
        cold = self.make_work()
        with patch.object(self.pilot.github, "read", wraps=self.pilot.github.read) as gh:
            with self.assertRaisesRegex(PermissionError, "NEEDS_ENTRY_CHECK"):
                cold.advance(12)
            self.assertEqual(gh.call_count, 0)
            self.assertEqual(cold.start(12, payload={"review_id": "preserved"}), ("AR", 12, {"review_id": "preserved"}))
            self.assertEqual(gh.call_count, 1)
            self.assertEqual(cold.advance(12), ("AR", 12, None))
            self.assertEqual(gh.call_count, 1)
        self.assertEqual(self.pilot.verified, 1)

    def test_context_change_and_deadline_block_locally(self):
        self.work.start(12)
        with patch.object(self.pilot.github, "read", side_effect=AssertionError("unexpected GitHub read")):
            self.context = "fork"
            with self.assertRaisesRegex(PermissionError, "CONTEXT_UNAVAILABLE"):
                self.work.advance(12)
            self.context = "original"
            self.pilot.now = self.registration.receipt.expires_at
            with self.assertRaisesRegex(PermissionError, "LOGIN_EXPIRED"):
                self.work.advance(12)

    def test_new_login_event_invalidation_and_old_new_entry(self):
        self.work.start(12)
        old = self.auth_used_by_menu
        self.pilot.now += timedelta(seconds=1)
        _, other, _ = self.pilot.login("another")
        self.work.finish()
        with self.assertRaisesRegex(PermissionError, "CONTEXT_UNAVAILABLE"):
            old.require_login()
        with self.assertRaisesRegex(PermissionError, "NEEDS_ENTRY_CHECK"):
            self.work.advance(12)
        with self.assertRaisesRegex(PermissionError, "GITHUB_REGISTRATION_CHANGED"):
            self.work.start(12)
        self.assertEqual(self.pilot.github.read()[0], other.record.render())

    def test_15_closes_work_and_updates_prefixed_arthur_record(self):
        self.work.start(12)
        old = self.auth_used_by_menu
        with self.assertRaises(ValueError):
            self.work.start(15)
        self.assertEqual(self.work.logout().status, "登出")
        with self.assertRaises(PermissionError):
            old.require_login()
        closed = self.registration.record.render().replace("Status 登入", "Status 登出")
        self.assertEqual(self.pilot.github.read()[0], closed)
        self.assertEqual(self.pilot.verified, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
