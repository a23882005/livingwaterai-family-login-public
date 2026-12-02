"""Arthur login contracts with an isolated GitHub and conversation host."""

import base64
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "login"))

from arthur_login import ArthurLogin, PreparedLogin, VerifiedLoginReceipt, VerifiedLoginReply
from family_login_check import LoginRecord
from family_login_store import GitHubConnectorLoginFile, GitHubLoginStore, LoginStoreError

START = datetime(2026, 12, 2, 4, 52, 1, tzinfo=timezone.utc)
EMPTY = "Key \n起始時間 \n結束時間 \nStatus 未啟用\n"
HEADER = "登入成功｜本次登入編號："


class TestGitHub:
    def __init__(self, path):
        self.path = path
        self.interrupt = None

    def _data(self):
        if not self.path.exists():
            return {"text": EMPTY, "version": "0", "operation_id": None}
        return json.loads(self.path.read_text())

    def read(self, household="Arthur"):
        if household != "Arthur":
            raise AssertionError("wrong household")
        state = self._data()
        return state["text"], state["version"]

    def _replace(self, household, version, markdown, operation_id=None):
        if household != "Arthur":
            raise AssertionError("wrong household")
        if self._data()["version"] != version:
            return False
        if self.interrupt == "before":
            raise LoginStoreError("interruption before commit")
        self.path.write_text(json.dumps({
            "text": markdown, "version": str(int(version) + 1), "operation_id": operation_id,
        }))
        if self.interrupt == "after":
            raise LoginStoreError("interruption after commit")
        return True

    def write_observed(self, household, *, previous, version, markdown, operation_id=None):
        return self._replace(household, version, markdown, operation_id)

    def latest_registration_is(self, household, operation_id):
        if household != "Arthur":
            raise AssertionError("wrong household")
        return self._data()["operation_id"] == operation_id

    def compare_and_set(self, household, version, markdown):
        return self._replace(household, version, markdown)


def encode_receipt(receipt):
    return {**asdict(receipt), "expires_at": receipt.expires_at.isoformat()}


def decode_receipt(data):
    return VerifiedLoginReceipt(data["conversation_id"], data["key"], data["client_id"],
                                datetime.fromisoformat(data["expires_at"]))


class TestConversation:
    def __init__(self, folder, conversation_id, inherited=None):
        self.folder = folder
        self.conversation_id = conversation_id
        self.inherited = inherited

    def current_conversation_id(self):
        return self.conversation_id

    def record_pending_login(self, pending):
        path = self.folder / (self.conversation_id + "-pending.json")
        path.write_text(json.dumps({"receipt": encode_receipt(pending.receipt),
                                    "record": pending.record.render(), "operation_id": pending.operation_id}))

    def read_pending_login(self):
        path = self.folder / (self.conversation_id + "-pending.json")
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        return PreparedLogin(decode_receipt(data["receipt"]), LoginRecord.parse(data["record"]), data["operation_id"])

    def _read_replies(self, conversation_id):
        path = self.folder / (conversation_id + "-replies.json")
        return json.loads(path.read_text()) if path.exists() else []

    def record_verified_login(self, reply):
        path = self.folder / (self.conversation_id + "-replies.json")
        replies = self._read_replies(self.conversation_id)
        item = {"receipt": encode_receipt(reply.receipt), "message": reply.message}
        if not replies or replies[0] != item:
            path.write_text(json.dumps([item, *replies]))

    def verified_replies_newest_first(self):
        for data in self._read_replies(self.inherited or self.conversation_id):
            yield VerifiedLoginReply(decode_receipt(data["receipt"]), data["message"])


class Pilot:
    def __init__(self, path):
        self.root = path
        self.now = START
        self.verified = 0
        self.github = TestGitHub(path / "synthetic-github.json")

    def verify(self, password):
        self.verified += 1
        if password != "fixture-only":
            raise PermissionError("invalid password")
        return self.now

    def copy(self, markdown):
        workspace = self.root / "workspace"
        workspace.mkdir(exist_ok=True)
        path = workspace / "AR.github-login.md"
        path.write_bytes(markdown.encode("utf-8"))
        return path.read_bytes().decode("utf-8")

    def flow(self, chat_id="original", inherited=None):
        return ArthurLogin(client_id="fixture-client", verify_password=self.verify, github=self.github,
                           conversation=TestConversation(self.root, chat_id, inherited),
                           save_workspace_copy=self.copy, clock=lambda: self.now)

    def login(self, chat_id="original"):
        flow = self.flow(chat_id)
        prepared = flow.prepare_login("fixture-only")
        return flow, prepared, flow.retry_login()


class ArthurLoginTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pilot = Pilot(self.root)

    def test_wrong_password_creates_no_pending_record_and_performs_no_github_reads(self):
        flow = self.pilot.flow()
        with patch.object(self.pilot.github, "read", side_effect=AssertionError("unexpected GitHub read")):
            with self.assertRaises(PermissionError):
                flow.prepare_login("incorrect")
        self.assertIsNone(flow.conversation.read_pending_login())
        self.assertEqual(self.pilot.github.read()[0], EMPTY)

    def test_verify_once_and_render_exactly_two_lines_after_readback(self):
        flow, pending, result = self.pilot.login()
        self.assertEqual(self.pilot.verified, 1)
        self.assertEqual(result.message.splitlines(), [HEADER, "Arthur20261202125201"])
        self.assertEqual(result.auth.expires_at, START + timedelta(hours=24))
        self.assertEqual(self.pilot.github.read(), (pending.record.render(), "1"))
        self.assertEqual((self.root / "workspace" / "AR.github-login.md").read_text(), pending.record.render())
        self.assertEqual(next(flow.conversation.verified_replies_newest_first()),
                         VerifiedLoginReply(pending.receipt, result.message))

    def test_fresh_python_process_resumes_original_and_preserves_expiry(self):
        _, pending, _ = self.pilot.login()
        shutil.rmtree(self.root / "workspace")
        run = subprocess.run([sys.executable, __file__, "--fresh", str(self.root)],
                             check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(run.stdout), {
            "status": "MENU12_AUTHORIZED", "account": "AR", "key": pending.record.key,
            "expires_at": pending.receipt.expires_at.isoformat(), "github_reads": 1, "password_calls": 0,
        })
        self.assertFalse((self.root / "workspace").exists())

    def test_new_chat_supersedes_old_and_old_logout_cannot_change_new(self):
        old, _, _ = self.pilot.login()
        self.pilot.now += timedelta(seconds=1)
        new, second, result = self.pilot.login("new")
        self.assertEqual(result.status, "LOGIN_CONFIRMED")
        self.assertEqual(old.resume().status, "GITHUB_REGISTRATION_CHANGED")
        self.assertEqual(old.logout().status, "GITHUB_REGISTRATION_CHANGED")
        self.assertEqual(new.resume().status, "MENU12_AUTHORIZED")
        self.assertEqual(self.pilot.github.read(), (second.record.render(), "2"))

    def test_logout_cannot_update_a_login_replaced_after_it_read_github(self):
        old, _, _ = self.pilot.login()
        self.pilot.now += timedelta(seconds=1)
        new = self.pilot.flow("new")
        latest = new.prepare_login("fixture-only")
        write = self.pilot.github.write_observed

        def race(household, *, previous, version, markdown, operation_id=None):
            if operation_id is None:
                self.assertEqual(new.retry_login().status, "LOGIN_CONFIRMED")
            return write(household, previous=previous, version=version, markdown=markdown,
                         operation_id=operation_id)

        with patch.object(self.pilot.github, "write_observed", side_effect=race):
            self.assertEqual(old.logout().status, "GITHUB_REGISTRATION_CHANGED")
        self.assertEqual(self.pilot.github.read(), (latest.record.render(), "2"))

    def test_same_second_cannot_claim_another_attempts_github_write(self):
        first = self.pilot.flow()
        second = self.pilot.flow("second")
        one = first.prepare_login("fixture-only")
        two = second.prepare_login("fixture-only")
        self.assertEqual(one.record.key, two.record.key)
        self.assertNotEqual(one.operation_id, two.operation_id)
        self.pilot.github.interrupt = "after"
        self.assertEqual(first.retry_login().status, "GITHUB_REGISTRATION_PENDING")
        self.pilot.github.interrupt = None
        self.assertEqual(second.retry_login().status, "GITHUB_REGISTRATION_CHANGED")
        self.assertEqual(list(second.conversation.verified_replies_newest_first()), [])
        self.assertEqual(first.retry_login().status, "LOGIN_CONFIRMED")
        self.assertEqual(self.pilot.github.read()[1], "1")

    def test_paste_quote_and_inherited_reply_do_not_authorize_or_logout(self):
        _, pending, result = self.pilot.login()
        text = "\n".join("> " + line for line in result.message.splitlines())
        full = result.message.replace("\n", "  \n") + "\n\n☰ Menu"
        for label, item in {
            "pasted key": pending.receipt.key, "quoted reply": text,
            "pasted full reply": full,
            "branch": VerifiedLoginReply(pending.receipt, full),
            "other chat": VerifiedLoginReply(pending.receipt, full),
        }.items():
            flow = self.pilot.flow(label)
            with (self.subTest(label=label),
                  patch.object(flow.conversation, "verified_replies_newest_first", side_effect=lambda: iter([item])),
                  patch.object(self.pilot.github, "read", side_effect=AssertionError("unexpected GitHub read"))):
                self.assertEqual(flow.resume().status, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
                self.assertEqual(flow.logout().status, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")

    def test_visible_number_must_be_the_only_second_line_and_match_its_receipt(self):
        flow, pending, result = self.pilot.login()
        for message in (f"{HEADER} {pending.record.key}", HEADER,
                        f"{result.message} ☰ Menu", f"{HEADER}\n\n{pending.record.key}",
                        f"{HEADER}\nArthur20261202125202", result.message.replace("：", ":"),
                        f"前言\n{result.message}", "> " + result.message):
            item = VerifiedLoginReply(pending.receipt, message)
            with (self.subTest(message=message),
                  patch.object(flow.conversation, "verified_replies_newest_first", return_value=iter([item])),
                  patch.object(self.pilot.github, "read", side_effect=AssertionError("unexpected GitHub read"))):
                self.assertEqual(flow.authorize_work().status, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")

    def test_original_reply_format_matches_the_visible_header_and_uses_one_github_read(self):
        flow, pending, result = self.pilot.login()
        key = pending.record.key
        for message in (
            result.message,
            f"{HEADER}  \n{key}",
            f"{HEADER}\\\r\n{key}\r\n\r\n☰ Menu",
            f"{HEADER}  \n{key}\n\n歡迎回來！\n\n☰ Menu\n💡 操作小幫手",
            f"{HEADER}  \n{key}\n\n🍎 12｜持倉健檢\n接續待辦",
        ):
            reply = VerifiedLoginReply(pending.receipt, message)
            with (self.subTest(message=message),
                  patch.object(flow.conversation, "verified_replies_newest_first", return_value=iter([reply])),
                  patch.object(self.pilot.github, "read", wraps=self.pilot.github.read) as read):
                authorized = flow.authorize_work()
                self.assertEqual(authorized.status, "MENU_WORK_AUTHORIZED")
                self.assertEqual(authorized.auth.expires_at, pending.receipt.expires_at)
                read.assert_called_once_with("Arthur")
        self.assertEqual(self.pilot.verified, 1)

    def test_registration_confirms_the_same_receipt_in_a_rendered_reply(self):
        flow = self.pilot.flow()
        pending = flow.prepare_login("fixture-only")
        save_reply = flow.conversation.record_verified_login

        def render_reply(reply):
            save_reply(replace(reply, message=reply.message.replace("\n", "  \n") + "\n\n☰ Menu"))

        with patch.object(flow.conversation, "record_verified_login", side_effect=render_reply):
            result = flow.retry_login()
        self.assertEqual(result.status, "LOGIN_CONFIRMED")
        self.assertEqual(result.message.splitlines(), [HEADER, pending.record.key])

    def test_unreadable_latest_verified_reply_does_not_fall_back(self):
        flow, pending, result = self.pilot.login()

        def replies():
            yield VerifiedLoginReply(pending.receipt, "回件缺少第二行")
            yield VerifiedLoginReply(pending.receipt, result.message)

        with (patch.object(flow.conversation, "verified_replies_newest_first", side_effect=replies),
              patch.object(self.pilot.github, "read", side_effect=AssertionError("unexpected GitHub read"))):
            self.assertEqual(flow.authorize_work().status, "ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")

    def test_latest_verified_reply_is_the_only_candidate_even_if_older_key_would_work(self):
        flow, old, _ = self.pilot.login()
        self.pilot.now += timedelta(minutes=1)
        _, newest, second = self.pilot.login()
        ordered = list(flow.conversation.verified_replies_newest_first())
        self.assertEqual([reply.receipt for reply in ordered], [newest.receipt, old.receipt])
        self.assertEqual(flow.resume().status, "MENU12_AUTHORIZED")

        def only_latest():
            yield second.message  # A later pasted message has no verified origin.
            yield VerifiedLoginReply(newest.receipt, second.message)
            raise AssertionError("must not inspect an older login reply")

        for label, markdown, now, expected, reads in (
            ("changed", old.record.render(), self.pilot.now, "GITHUB_REGISTRATION_CHANGED", 1),
            ("closed", replace(newest.record, status="登出").render(), self.pilot.now, "LOGIN_INACTIVE", 1),
            ("expired", newest.record.render(), newest.receipt.expires_at, "逾時", 2),
        ):
            self.pilot.now = now
            with (self.subTest(label=label),
                  patch.object(flow.conversation, "verified_replies_newest_first", side_effect=only_latest),
                  patch.object(self.pilot.github, "read", side_effect=[(markdown, "2"),
                      (replace(newest.record, status="逾時").render(), "3")]) as read,
                  patch.object(self.pilot.github, "write_observed", return_value=True)):
                self.assertEqual(flow.authorize_work().status, expected)
                self.assertEqual(read.call_count, reads)

    def test_interrupted_write_resumes_same_attempt_before_and_after_commit(self):
        for stage, version in (("before", "0"), ("after", "1")):
            with self.subTest(stage=stage):
                folder = self.root / stage
                folder.mkdir()
                pilot = Pilot(folder)
                flow = pilot.flow()
                pending = flow.prepare_login("fixture-only")
                pilot.github.interrupt = stage
                result = flow.retry_login()
                self.assertEqual(result.status, "GITHUB_REGISTRATION_PENDING")
                self.assertIsNone(result.message)
                self.assertEqual(list(flow.conversation.verified_replies_newest_first()), [])
                self.assertEqual(pilot.github.read()[1], version)
                next_pilot = Pilot(folder)
                next_pilot.now += timedelta(minutes=5)
                next_flow = next_pilot.flow()
                self.assertEqual(next_flow.conversation.read_pending_login(), pending)
                result = next_flow.retry_login()
                self.assertEqual(result.status, "LOGIN_CONFIRMED")
                self.assertEqual(result.message.splitlines()[1], pending.record.key)
                self.assertEqual(result.auth.expires_at, pending.receipt.expires_at)
                self.assertEqual(next_pilot.github.read(), (pending.record.render(), "1"))
                self.assertEqual((pilot.verified, next_pilot.verified), (1, 0))

    def test_workspace_interruption_retries_existing_write_with_no_new_expiry(self):
        flow = self.pilot.flow()
        pending = flow.prepare_login("fixture-only")
        with patch.object(flow, "save_workspace_copy", side_effect=OSError("workspace unavailable")):
            self.assertEqual(flow.retry_login().status, "WORKSPACE_COPY_PENDING")
        self.assertEqual(flow.retry_login().status, "LOGIN_CONFIRMED")
        self.assertEqual(self.pilot.github.read(), (pending.record.render(), "1"))

    def test_stale_pending_login_leaves_newer_registration_intact(self):
        flow = self.pilot.flow()
        flow.prepare_login("fixture-only")
        self.pilot.now += timedelta(seconds=1)
        _, newer, _ = self.pilot.login("new")
        self.assertEqual(flow.retry_login().status, "GITHUB_REGISTRATION_CHANGED")
        self.assertEqual(self.pilot.github.read(), (newer.record.render(), "1"))

    def test_expires_at_original_second(self):
        flow, pending, _ = self.pilot.login()
        self.pilot.now = pending.receipt.expires_at - timedelta(seconds=1)
        self.assertEqual(flow.resume().status, "MENU12_AUTHORIZED")
        self.pilot.now = pending.receipt.expires_at
        self.assertEqual(flow.resume().status, "逾時")
        self.assertEqual(self.pilot.github.read(), (replace(pending.record, status="逾時").render(), "2"))

    def test_logout_interrupted_after_write_reads_back_same_closed_record(self):
        flow, pending, _ = self.pilot.login()
        self.pilot.github.interrupt = "after"
        self.assertEqual(flow.logout().status, "GITHUB_LOGIN_CHECK_PENDING")
        self.pilot.github.interrupt = None
        self.assertEqual(flow.logout().status, "登出")
        self.assertEqual(self.pilot.github.read(), (replace(pending.record, status="登出").render(), "2"))
        self.assertEqual(flow.resume().status, "LOGIN_INACTIVE")
        self.assertEqual(flow.retry_login().status, "GITHUB_REGISTRATION_CHANGED")

    def test_fails_before_password_and_write_without_trusted_conversation(self):
        flow = self.pilot.flow()
        with patch.object(flow.conversation, "current_conversation_id", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "LOGIN_CONTEXT_UNVERIFIED"):
                flow.prepare_login("fixture-only")
        self.assertEqual(self.pilot.verified, 0)
        self.assertEqual(self.pilot.github.read(), (EMPTY, "0"))

    def test_older_format_is_still_read_and_arthur_cannot_write_another_household(self):
        legacy = LoginRecord.from_verified_at(START)
        self.assertEqual((legacy.key, len(legacy.start)), ("20261202125201", 12))
        for household in ("Joseph", "MOU", "Lilian"):
            with self.subTest(household=household):
                connector = GitHubConnectorLoginFile(household, link_id="fixture")
                text, version = connector.read_result({"encoding": "utf-8", "content": legacy.render(), "sha": "0"})
                self.assertEqual((LoginRecord.parse(text), version), (legacy, "0"))
                with self.assertRaises(LoginStoreError):
                    connector.prepare_update({"encoding": "utf-8", "content": EMPTY, "sha": "0"}, version="0",
                                             markdown=LoginRecord.from_verified_at(START, household="Arthur").render())

    def test_arthur_github_store_conditions_write_and_checks_only_target_file_history(self):
        store = GitHubLoginStore()
        store._token = "fixture-token"
        record = LoginRecord.from_verified_at(START, household="Arthur")
        operation_id = "1" * 32
        message = f"Register Arthur login ({operation_id})"
        with patch.object(store, "_request", side_effect=[{}, [{"commit": {"message": message}}]]) as request:
            self.assertTrue(store.write_observed("Arthur", previous=EMPTY, version="previous", markdown=record.render(),
                                                operation_id=operation_id))
            self.assertTrue(store.latest_registration_is("Arthur", operation_id))
        put, history = request.call_args_list
        self.assertEqual(put.kwargs["payload"], {
            "sha": "previous", "branch": "main", "message": message,
            "content": base64.b64encode(record.render().encode()).decode(),
        })
        self.assertEqual(parse_qs(urlsplit(history.args[0]).query), {
            "sha": ["main"], "path": ["login/Arthur登入檔.md"], "per_page": ["1"],
        })


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fresh"]:
        pilot = Pilot(Path(sys.argv[2]))
        flow = pilot.flow()
        with patch.object(pilot.github, "read", wraps=pilot.github.read) as read:
            value = flow.resume()
        reply = next(flow.conversation.verified_replies_newest_first())
        print(json.dumps({"status": value.status, "account": value.auth.require_login(),
                          "key": reply.message.splitlines()[1], "expires_at": value.auth.expires_at.isoformat(),
                          "github_reads": read.call_count, "password_calls": pilot.verified}))
    else:
        unittest.main(verbosity=2)
