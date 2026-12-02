"""Read and conditionally update the four family login files on GitHub."""

import base64
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from family_login_check import LoginRecord, check_before_work


_FILES = {
    "Arthur": "Arthur登入檔.md",
    "Joseph": "Joseph登入檔.md",
    "MOU": "MOU登入檔.md",
    "Lilian": "Lilian登入檔.md",
}
_REPOSITORY = "a23882005/livingwaterai-family-login-public"
_REPO_API = f"https://api.github.com/repos/{_REPOSITORY}"
_CONTENTS = f"{_REPO_API}/contents/"
_BRANCH = "main"


class LoginStoreError(RuntimeError):
    """GitHub could not confirm the operation."""


class _ConnectorSnapshot:
    def __init__(self, connector_file, result):
        self.connector_file = connector_file
        self.result = result
        self.update = None

    def read(self, household):
        return self.connector_file.read_result(self.result)

    def compare_and_set(self, household, version, markdown):
        self.update = self.connector_file.prepare_update(
            self.result, version=version, markdown=markdown
        )
        return self.update is not None


def _file_path(household):
    if household not in _FILES:
        raise ValueError("戶別不符")
    return f"login/{_FILES[household]}"


def _format_update(previous, markdown):
    record = LoginRecord.parse(markdown)
    if record.status == "登入":
        if not record.has_standard_duration():
            raise ValueError("新登入期限必須為 24 小時")
        before = LoginRecord.parse(previous)
        if record.key == before.key and record != before:
            raise ValueError("既有登入不得以同一 Key 重新啟用或延長")
    newline = "\r\n" if "\r\n" in previous else "\n"
    updated = newline.join(record.render().splitlines())
    return updated + newline if previous.endswith("\n") else updated


def _update_message(household, operation_id=None):
    if operation_id is None:
        return f"Update {household} login status"
    if household != "Arthur" or not re.fullmatch(r"[0-9a-f]{32}", operation_id):
        raise LoginStoreError("登入寫入操作代號不符")
    return f"Register Arthur login ({operation_id})"


class GitHubConnectorLoginFile:
    """Build and verify requests for the trusted GitHub connector.

    The caller runs fetch_file, hands its structured result to prepare_update,
    runs update_file with the returned arguments, then fetches again to verify.
    Identity checks belong to the existing login flow, before any dispatch.
    The link_id comes from the runtime's authorized connector, not the user.
    """

    def __init__(self, household, *, link_id):
        self._household = household
        self._link_id = link_id
        self._path = _file_path(household)

    def fetch_args(self):
        return {
            "link_id": self._link_id,
            "repository_full_name": _REPOSITORY,
            "path": self._path,
            "ref": _BRANCH,
        }

    @staticmethod
    def read_result(result):
        try:
            markdown = result["content"]
            if result["encoding"] != "utf-8" or not isinstance(markdown, str):
                raise ValueError("登入檔格式不符")
            LoginRecord.parse(markdown)
            version = result.get("sha")
        except (AttributeError, KeyError, TypeError, ValueError):
            raise LoginStoreError("GitHub 連線工具回傳的登入檔格式不符") from None
        return markdown, version

    def prepare_update(self, result, *, version, markdown, operation_id=None):
        previous, current_version = self.read_result(result)
        if not isinstance(current_version, str) or not current_version:
            raise LoginStoreError("GitHub 未回傳更新所需的版本欄位")
        if version != current_version:
            return None
        record = LoginRecord.parse(markdown)
        if not record.matches_household(self._household):
            raise LoginStoreError("登入檔 Key 戶別不符")
        if operation_id is not None and (record.status != "登入" or not record.key.startswith("Arthur")):
            raise LoginStoreError("操作代號只用於 Arthur 新登入登記")
        updated = _format_update(previous, markdown)
        return {
            "link_id": self._link_id,
            "repository_full_name": _REPOSITORY,
            "path": self._path,
            "branch": _BRANCH,
            "content": updated,
            "sha": version,
            "message": _update_message(self._household, operation_id),
        }

    def check_request(self, result, *, verifier, now=None):
        """Check a protected request and return any required expiry write.

        A pending write has not changed GitHub. Dispatch it and verify the
        read-back before reporting that expiry was written.
        """
        snapshot = _ConnectorSnapshot(self, result)
        check = check_before_work(
            self._household, verifier=verifier, store=snapshot, now=now
        )
        return check, snapshot.update

    def verify_update(self, result, update):
        if any(update[field] != value for field, value in self.fetch_args().items() if field != "ref"):
            raise LoginStoreError("GitHub 寫入位置不符")
        expected = update["content"]
        if update["branch"] != _BRANCH or self.read_result(result)[0] != expected:
            raise LoginStoreError("GitHub 寫入後讀回不一致")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubLoginStore:
    """Implements LoginStore for the public login directory.

    Give the trusted runtime a token with Contents write access to this repo
    via FAMILY_LOGIN_GITHUB_TOKEN. Reading the public files requires no token.
    The caller is responsible for verifying the person and their conversation
    before requesting a change.
    """

    def __init__(self):
        self._token = os.environ.get("FAMILY_LOGIN_GITHUB_TOKEN", "").strip()
        self._opener = build_opener(_NoRedirect())

    def _request(self, url, *, payload=None):
        headers = {
            "Accept": "application/vnd.github+json",
            "Cache-Control": "no-cache",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        method = "GET"
        data = None
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if payload is not None:
            method = "PUT"
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=15) as response:
                return json.load(response)
        except HTTPError:
            raise
        except (URLError, OSError, ValueError):
            raise LoginStoreError(f"GitHub {method} 未能確認結果") from None

    @staticmethod
    def _url(household):
        return _CONTENTS + quote(_file_path(household), safe="/")

    def read(self, household):
        url = f"{self._url(household)}?{urlencode({'ref': _BRANCH})}"
        try:
            file = self._request(url)
        except HTTPError as error:
            raise LoginStoreError(f"GitHub 讀取登入檔失敗（HTTP {error.code}）") from None
        try:
            version = file.get("sha")
            if file["type"] != "file" or file["encoding"] != "base64":
                raise ValueError("登入檔類型不符")
            encoded = "".join(file["content"].splitlines())
            markdown = base64.b64decode(encoded, validate=True).decode("utf-8")
            LoginRecord.parse(markdown)
        except (AttributeError, KeyError, TypeError, ValueError):
            raise LoginStoreError("GitHub 回傳的登入檔格式不符") from None
        return markdown, version

    def _replace_file(self, household, version, markdown, message):
        if not self._token:
            raise LoginStoreError("未設定 GitHub 登入庫寫入憑證")
        if not isinstance(version, str) or not version:
            raise LoginStoreError("GitHub 未回傳更新所需的版本欄位")
        payload = {
            "message": message,
            "content": base64.b64encode(markdown.encode("utf-8")).decode("ascii"),
            "sha": version,
            "branch": _BRANCH,
        }
        try:
            self._request(self._url(household), payload=payload)
        except HTTPError as error:
            if error.code in (409, 422) and self.read(household)[1] != version:
                return False
            raise
        return True

    def write_observed(self, household, *, previous, version, markdown, operation_id=None):
        """Update Arthur's record using the file version already read by the caller."""
        record = LoginRecord.parse(markdown)
        if household != "Arthur" or not record.key.startswith("Arthur"):
            raise LoginStoreError("登入檔 Key 戶別不符")
        if (operation_id is not None) != (record.status == "登入"):
            raise LoginStoreError("操作代號只用於 Arthur 新登入登記")
        updated = _format_update(previous, markdown)
        try:
            return self._replace_file(household, version, updated, _update_message(household, operation_id))
        except HTTPError as error:
            raise LoginStoreError(f"GitHub 寫入登入檔失敗（HTTP {error.code}）") from None

    def latest_registration_is(self, household, operation_id):
        """Match this attempt to the latest main-branch commit for the login file."""
        message = _update_message(household, operation_id)
        query = urlencode({"sha": _BRANCH, "path": _file_path(household), "per_page": 1})
        try:
            commits = self._request(f"{_REPO_API}/commits?{query}")
            return bool(commits) and commits[0]["commit"]["message"] == message
        except (HTTPError, KeyError, TypeError, IndexError, ValueError):
            raise LoginStoreError("GitHub 未確認登入檔最近的寫入") from None

    def compare_and_set(self, household, version, markdown):
        requested = LoginRecord.parse(markdown)
        if not requested.matches_household(household):
            raise LoginStoreError("登入檔 Key 戶別不符")
        if not self._token:
            raise LoginStoreError("未設定 GitHub 登入庫寫入憑證")
        previous, current_version = self.read(household)
        if not isinstance(current_version, str) or not current_version:
            raise LoginStoreError("GitHub 未回傳更新所需的版本欄位")
        if current_version != version:
            return False
        updated = _format_update(previous, markdown)
        if updated == previous:
            return True
        try:
            if not self._replace_file(household, version, updated, _update_message(household)):
                return False
        except HTTPError as error:
            raise LoginStoreError(f"GitHub 寫入登入檔失敗（HTTP {error.code}）") from None
        except LoginStoreError:
            # An identical same-second Arthur login might belong to a competing
            # conversation. Only the successful write can establish a new login.
            if requested.key.startswith("Arthur") and requested.status == "登入":
                raise
            observed, _ = self.read(household)
            if observed == updated:
                return True
            raise
        observed, _ = self.read(household)
        if observed != updated:
            raise LoginStoreError("GitHub 寫入後讀回不一致")
        return True
