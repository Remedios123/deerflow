"""Employee-scoped SkillHub selections and a private cache of validated packages."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urljoin, urlsplit

import httpx
from deerflow.utils.file_lock import retry_until_locked

from deerflow_enterprise.catalog import CatalogError
from deerflow_enterprise.credentials import CredentialError

try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt

SkillHubNamespaceScope = Literal["PERSONAL", "ENTERPRISE"]

DEFAULT_BASE_URL = "https://mcpgateway.geehy.com/skillhub"
_MAX_JSON_BYTES = 2 * 1024**2
_MAX_ARCHIVE_BYTES = 100 * 1024**2
_PAGE_SIZE = 20
_LOCK_TIMEOUT = 180
_DIGEST = re.compile(r"[a-f0-9]{64}")
_ACCOUNT_CODES = {
    "skillhub.enterprise.account.required": "Sign in with your enterprise account to use SkillHub.",
    "skillhub.enterprise.account.pending": "Your SkillHub account is awaiting approval.",
    "skillhub.enterprise.account.blocked": "Your enterprise account is blocked in SkillHub.",
}
_CONTENTION = (errno.EACCES, errno.EAGAIN, errno.EDEADLK)


@dataclass(frozen=True)
class SkillHubSettings:
    enabled: bool = False
    base_url: str = DEFAULT_BASE_URL
    cache_max_bytes: int = 10 * 1024**3
    cache_idle_seconds: int = 7 * 24 * 60 * 60

    def __post_init__(self):
        if type(self.enabled) is not bool or not isinstance(self.base_url, str) or any(ord(char) <= 32 or char == "\\" for char in self.base_url):
            raise ValueError("Invalid SkillHub settings.")
        url = urlsplit(self.base_url)
        if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
            raise ValueError("SkillHub requires an HTTPS base URL without credentials, query parameters or fragments.")
        _origin(self.base_url)
        if any(type(value) is not int or value <= 0 for value in (self.cache_max_bytes, self.cache_idle_seconds)):
            raise ValueError("SkillHub cache limits must be positive integers.")
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))


class SkillHubError(RuntimeError):
    def __init__(self, code: str, message: str, status: int):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _unavailable() -> SkillHubError:
    return SkillHubError("skillhub.unavailable", "SkillHub is temporarily unavailable.", 503)


def _version_unavailable() -> SkillHubError:
    return SkillHubError("skillhub.version_unavailable", "This SkillHub version is unavailable or your account no longer has access.", 409)


def _invalid_archive() -> SkillHubError:
    return SkillHubError("skillhub.invalid_archive", "The SkillHub package failed validation.", 409)


def _account_error(code: str) -> SkillHubError:
    return SkillHubError(code, _ACCOUNT_CODES[code], 403)


def skillhub_name(namespace: str, slug: str) -> str:
    """Return the stable run-time identifier for a SkillHub catalog entry."""
    return "skillhub-" + _hash(namespace + "\0" + slug)[:32]


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _origin(url: str) -> tuple[str, str | None, int]:
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or 443


def _path_segment(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128 or value in {".", ".."} or any(char in value for char in "/\\%") or any(ord(char) <= 32 for char in value):
        raise _version_unavailable()
    return quote(value, safe="")


def _skill_path(namespace: str, slug: str) -> str:
    return f"/api/v1/skills/{_path_segment(namespace)}/{_path_segment(slug)}"


def _version_path(skill_path: str, version: str) -> str:
    return f"{skill_path}/versions/{_path_segment(version)}"


def _published_version(data: dict) -> str | None:
    published = data.get("publishedVersion")
    if not isinstance(published, dict) or published.get("status") != "PUBLISHED":
        return None
    version = published.get("version")
    return version if isinstance(version, str) and version else None


def _text(value, fallback="", *, limit=1024):
    return (value.strip()[:limit] if isinstance(value, str) else "") or fallback


@contextmanager
def _file_lock(path: Path, *, wait: bool = True) -> Iterator[bool]:
    """Lock on the descriptor so an offloaded run can exit on a different thread."""
    with path.open("a+b") as lock:

        def acquire():
            if fcntl is not None:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)

        if wait:
            retry_until_locked(acquire, interval=0.05, deadline=time.monotonic() + _LOCK_TIMEOUT)
        else:
            try:
                acquire()
            except OSError as error:
                if error.errno not in _CONTENTION:
                    raise
                yield False
                return
        yield True
        # Closing the descriptor releases the advisory lock, including on process exit.


@dataclass(frozen=True)
class _CacheEntry:
    path: Path
    size: int
    last_used: float


class _PackageCache:
    def __init__(self, root: Path, settings: SkillHubSettings, clock: Callable[[], float]):
        self.root = root
        self.packages = root / "packages"
        self.staging = root / "staging"
        self.locks = root / "locks"
        self.capacity = settings.cache_max_bytes
        self.idle = settings.cache_idle_seconds
        self.clock = clock

    def _initialize(self):
        self.root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.mkdir(mode=0o700, exist_ok=True)
        for path in (self.packages, self.staging, self.locks):
            path.mkdir(mode=0o700, exist_ok=True)

    def _entry_lock(self, key: str, *, wait: bool = True):
        # A fixed set of locks bounds the bookkeeping across releases and survives eviction.
        return _file_lock(self.locks / key[0], wait=wait)

    @contextmanager
    def acquire(self, key: str, authorize, stage) -> Iterator[tuple[dict, Path]]:
        entry = self.packages / key
        with ExitStack() as lease:
            try:
                self._initialize()
                with self._entry_lock(key):
                    # Check current access after waiting for any other downloader.
                    token, release = authorize()
                    with _file_lock(self.root / "metadata.lock"):
                        hit = self._admit_cached(entry, lease)
                    if not hit:
                        self._publish(key, entry, lease, lambda pending: stage(pending, release, token))
            except (OSError, TimeoutError):
                raise _unavailable() from None

            try:
                yield release, entry / "content"
            finally:
                with _file_lock(self.root / "metadata.lock"):
                    self._touch(entry)
                    lease.close()

    def _publish(self, key: str, entry: Path, lease: ExitStack, stage: Callable[[Path], int]):
        pending = self.staging / key
        if pending.is_dir():
            shutil.rmtree(pending)
        pending.mkdir(mode=0o700)
        try:
            size = stage(pending)
            marker = pending / "size"
            size += 17  # The size marker is 16 decimal digits followed by a newline.
            marker.write_bytes(f"{size:016d}\n".encode())
            with _file_lock(self.root / "metadata.lock"):
                if size > self.capacity or self._prune_locked(size) + size > self.capacity:
                    raise SkillHubError("skillhub.cache_full", "The SkillHub cache is full. Try again when an active run has finished.", 503)
                self._touch(pending)
                pending.rename(entry)
                try:
                    self._take_lease(entry, lease)
                except OSError:
                    shutil.rmtree(entry)
                    raise
        finally:
            if pending.is_dir():
                shutil.rmtree(pending)

    def _admit_cached(self, entry: Path, lease: ExitStack) -> bool:
        if not entry.is_dir():
            return False
        if (entry / "size").stat().st_mtime <= self.clock() - self.idle and not self._has_leases(entry):
            shutil.rmtree(entry)
            return False
        self._take_lease(entry, lease)
        return True

    def _take_lease(self, entry: Path, stack: ExitStack):
        leases = entry / "leases"
        leases.mkdir(mode=0o700, exist_ok=True)
        lease_path = leases / uuid.uuid4().hex
        stack.callback(lease_path.unlink, missing_ok=True)
        stack.enter_context(_file_lock(lease_path))
        self._touch(entry)

    def _touch(self, entry: Path):
        now = self.clock()
        os.utime(entry / "size", (now, now))

    @staticmethod
    def _has_leases(entry: Path) -> bool:
        leases = entry / "leases"
        if not leases.is_dir():
            return False
        active = False
        for path in leases.iterdir():
            with _file_lock(path, wait=False) as available:
                active |= not available
            if available:
                path.unlink()
        return active

    def _prune_locked(self, incoming: int = 0) -> int:
        entries = []
        for path in self.packages.iterdir():
            if _DIGEST.fullmatch(path.name) and path.is_dir():
                marker = path / "size"
                entries.append(_CacheEntry(path, int(marker.read_bytes()), marker.stat().st_mtime))
        total = sum(entry.size for entry in entries)
        idle_before = self.clock() - self.idle
        for entry in sorted(entries, key=lambda entry: entry.last_used):
            if entry.last_used > idle_before and total + incoming <= self.capacity:
                break
            if not self._has_leases(entry.path):
                shutil.rmtree(entry.path)
                total -= entry.size
        return total

    def prune(self):
        self._initialize()
        with _file_lock(self.root / "metadata.lock"):
            self._prune_locked()
        # Any staging directory with no current downloader is left over from a crashed worker.
        for pending in self.staging.iterdir():
            if _DIGEST.fullmatch(pending.name):
                with self._entry_lock(pending.name, wait=False) as available:
                    if available and pending.is_dir():
                        shutil.rmtree(pending)


class SkillHubService:
    """Synchronous service called by the web integration off the event loop."""

    def __init__(
        self,
        settings: SkillHubSettings,
        root: Path,
        access_token: Callable[[str], str],
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        app_config=None,
    ):
        self.login_url = settings.base_url
        self._root = root
        self._access_token = access_token
        self._transport = transport
        self._app_config = app_config
        self._cache = _PackageCache(root / "cache", settings, clock)

    def _token(self, owner: str) -> str:
        try:
            token = self._access_token(owner)
        except CredentialError:
            raise _unavailable() from None
        except CatalogError:
            raise _account_error("skillhub.enterprise.account.required") from None
        if not token:
            raise _account_error("skillhub.enterprise.account.required")
        return token

    @contextmanager
    def _request(self, url: str, token: str, *, params=None):
        try:
            # Use a request-local client. A Set-Cookie response cannot carry identity
            # between users or become a fallback when their bearer is rejected.
            with httpx.Client(transport=self._transport, trust_env=False, timeout=15.0, follow_redirects=False) as client:
                with client.stream("GET", url, headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "identity"}, params=params) as response:
                    yield response
        except (httpx.HTTPError, httpx.InvalidURL):
            raise _unavailable() from None

    @staticmethod
    def _chunks(response: httpx.Response, limit: int):
        length = response.headers.get("content-length")
        if length and (not length.isascii() or not length.isdecimal() or len(length) > 12 or int(length) > limit):
            raise _invalid_archive() if limit == _MAX_ARCHIVE_BYTES else _unavailable()
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise _unavailable()
        size = 0
        deadline = time.monotonic() + 90
        chunks = response.iter_bytes(65536) if response.is_stream_consumed else response.iter_raw(65536)
        for chunk in chunks:
            size += len(chunk)
            if time.monotonic() > deadline:
                raise _unavailable()
            if size > limit:
                raise _invalid_archive() if limit == _MAX_ARCHIVE_BYTES else _unavailable()
            yield chunk

    def _payload(self, response: httpx.Response, *, version_request: bool) -> dict:
        try:
            payload = json.loads(b"".join(self._chunks(response, _MAX_JSON_BYTES)))
        except (ValueError, RecursionError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        error_code = payload.get("errorCode")
        if isinstance(error_code, str) and error_code in _ACCOUNT_CODES:
            raise _account_error(error_code)
        if response.status_code == 401:
            raise _account_error("skillhub.enterprise.account.required")
        if version_request and response.status_code in {400, 403, 404, 409, 410}:
            raise _version_unavailable()
        data = payload.get("data")
        if response.status_code != 200 or payload.get("code") != 0 or not isinstance(data, dict):
            raise _unavailable()
        return data

    def _get(self, path: str, token: str, *, params=None, version_request=False) -> dict:
        with self._request(self.login_url + path, token, params=params) as response:
            return self._payload(response, version_request=version_request)

    @contextmanager
    def _database(self):
        try:
            self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._root / "selections.sqlite3")) as database, database:
                database.row_factory = sqlite3.Row
                database.execute(
                    """
                    CREATE TABLE IF NOT EXISTS selections (
                        origin TEXT NOT NULL, owner TEXT NOT NULL, name TEXT NOT NULL,
                        namespace TEXT NOT NULL, slug TEXT NOT NULL, version TEXT NOT NULL,
                        version_id INTEGER NOT NULL, fingerprint TEXT NOT NULL,
                        display_name TEXT NOT NULL, description TEXT NOT NULL,
                        PRIMARY KEY (origin, owner, name)
                    )
                    """
                )
                yield database
        except (sqlite3.Error, OSError):
            raise _unavailable() from None

    def _selections(self, owner: str, name: str | None = None) -> list[dict]:
        with self._database() as database:
            if name is None:
                rows = database.execute("SELECT * FROM selections WHERE origin = ? AND owner = ? ORDER BY name", (self.login_url, owner))
            else:
                rows = database.execute("SELECT * FROM selections WHERE origin = ? AND owner = ? AND name = ?", (self.login_url, owner, name))
            return [dict(row) for row in rows]

    def catalog(self, owner: str, q: str, page: int, namespace_scope: SkillHubNamespaceScope | None = None) -> dict:
        token = self._token(owner)
        params = {"q": q, "page": page, "size": _PAGE_SIZE}
        if namespace_scope is not None:
            params["namespaceScope"] = namespace_scope
        with self._request(self.login_url + "/api/web/skills", token, params=params) as response:
            payload = self._payload(response, version_request=False)
            if namespace_scope is not None and response.headers.get("X-SkillHub-Namespace-Scope") != namespace_scope:
                raise _unavailable()
        rows, total = payload.get("items"), payload.get("total")
        if not isinstance(rows, list) or len(rows) > _PAGE_SIZE or type(total) is not int or total < 0:
            raise _unavailable()
        selections = {row["name"]: row for row in self._selections(owner)}
        items = []
        for row in rows:
            if not isinstance(row, dict):
                raise _unavailable()
            namespace, slug = row.get("namespace"), row.get("slug")
            if not isinstance(namespace, str) or not isinstance(slug, str):
                raise _unavailable()
            _skill_path(namespace, slug)
            selection = selections.get(skillhub_name(namespace, slug))
            latest = _published_version(row)
            if not latest and selection is None:
                continue
            state = "available"
            if selection is not None:
                try:
                    self._resolve_selected(token, selection)
                    state = "enabled"
                except SkillHubError as error:
                    if error.code != "skillhub.version_unavailable":
                        raise
                    state = "version_unavailable"
            items.append(
                {
                    "namespace": namespace,
                    "slug": slug,
                    "name": _text(row.get("displayName"), slug, limit=200),
                    "description": _text(row.get("summary")),
                    "version": latest,
                    "enabled": selection is not None,
                    "pinned_version": selection["version"] if selection else None,
                    "state": state,
                }
            )
        return {"items": items, "total": total, "page": page, "size": _PAGE_SIZE}

    def _resolve(self, token: str, namespace: str, slug: str, version: str) -> dict:
        path = _skill_path(namespace, slug)
        resolved = self._get(path + "/resolve", token, params={"version": version}, version_request=True)
        actual_version = resolved.get("version")
        version_id = resolved.get("versionId")
        fingerprint = resolved.get("fingerprint")
        if resolved.get("namespace") != namespace or resolved.get("slug") != slug or version != actual_version:
            raise _version_unavailable()
        if type(version_id) is not int or not 0 < version_id < 2**63 or not isinstance(fingerprint, str) or not fingerprint.startswith("sha256:") or not _DIGEST.fullmatch(fingerprint[7:]):
            raise _unavailable()
        # Resolve alone can also install owner previews on some SkillHub deployments.
        details = self._get(_version_path(path, actual_version), token, version_request=True)
        if details.get("status") != "PUBLISHED" or details.get("version") != actual_version or details.get("id") != version_id:
            raise _version_unavailable()
        try:
            parsed = json.loads(details.get("parsedMetadataJson") or "{}")
        except (ValueError, TypeError, RecursionError):
            raise _unavailable() from None
        if not isinstance(parsed, dict):
            raise _unavailable()
        frontmatter = parsed.get("frontmatter")
        presentation = frontmatter.get("metadata") if isinstance(frontmatter, dict) else None
        presentation = presentation if isinstance(presentation, dict) else {}
        display_name = _text(parsed.get("displayNameOverride"), _text(presentation.get("display-name"), _text(parsed.get("name"), slug, limit=200), limit=200), limit=200)
        summary = _text(parsed.get("shortDescriptionOverride"), _text(presentation.get("short-description"), _text(parsed.get("description"))))
        return {
            "namespace": namespace,
            "slug": slug,
            "name": skillhub_name(namespace, slug),
            "display_name": display_name,
            "description": summary,
            "version": actual_version,
            "version_id": version_id,
            "fingerprint": fingerprint,
        }

    def _resolve_selected(self, token: str, selection: dict) -> dict:
        current = self._resolve(token, selection["namespace"], selection["slug"], selection["version"])
        if current["version_id"] != selection["version_id"] or current["fingerprint"] != selection["fingerprint"]:
            raise _version_unavailable()
        return current

    def set_selection(self, owner: str, namespace: str, slug: str, enabled: bool) -> dict:
        path = _skill_path(namespace, slug)
        name = skillhub_name(namespace, slug)
        token = self._token(owner)
        if not enabled:
            with self._database() as database:
                database.execute("DELETE FROM selections WHERE origin = ? AND owner = ? AND name = ?", (self.login_url, owner, name))
            return {"enabled": False, "pinned_version": None}

        rows = self._selections(owner, name)
        if rows:
            selected = self._resolve_selected(token, rows[0])
            return {"enabled": True, "pinned_version": selected["version"]}

        # A private owner preview can advance SkillHub's raw latest pointer.
        # Pin the published projection and resolve that exact release.
        published = _published_version(self._get(path, token, version_request=True))
        if published is None:
            raise _version_unavailable()
        selected = self._resolve(token, namespace, slug, published)
        with self._database() as database:
            database.execute(
                """
                INSERT INTO selections (origin, owner, name, namespace, slug, version, version_id, fingerprint, display_name, description)
                VALUES (:origin, :owner, :name, :namespace, :slug, :version, :version_id, :fingerprint, :display_name, :description)
                ON CONFLICT(origin, owner, name) DO NOTHING
                """,
                {"origin": self.login_url, "owner": owner, **selected},
            )
            pinned = database.execute("SELECT * FROM selections WHERE origin = ? AND owner = ? AND name = ?", (self.login_url, owner, name)).fetchone()
        if pinned["version"] != selected["version"] or pinned["version_id"] != selected["version_id"] or pinned["fingerprint"] != selected["fingerprint"]:
            selected = self._resolve_selected(token, pinned)
        return {"enabled": True, "pinned_version": selected["version"]}

    def list_enabled(self, owner: str) -> list[dict]:
        rows = self._selections(owner)
        if not rows:
            return []
        token = self._token(owner)
        enabled = []
        for selection in rows:
            try:
                current = self._resolve_selected(token, selection)
            except SkillHubError as error:
                if error.code != "skillhub.version_unavailable":
                    raise
            else:
                enabled.append({key: current[key] for key in ("name", "display_name", "description")})
        return enabled

    def _selection(self, owner: str, name: str, expected_version: str | None) -> dict:
        rows = self._selections(owner, name)
        if not rows or (expected_version is not None and rows[0]["version"] != expected_version):
            raise _version_unavailable()
        return rows[0]

    def resolve_selection(self, owner: str, name: str, expected_version: str | None = None) -> dict:
        selection = self._selection(owner, name, expected_version)
        return self._resolve_selected(self._token(owner), selection)

    @contextmanager
    def prepare(self, owner: str, name: str, expected_version: str | None = None) -> Iterator[tuple[dict, Path]]:
        selection = self._selection(owner, name, expected_version)
        key = _hash(f"{self.login_url}\0{selection['version_id']}\0{selection['fingerprint']}")

        def authorize():
            if self._selection(owner, name, expected_version) != selection:
                raise _version_unavailable()
            token = self._token(owner)
            return token, self._resolve_selected(token, selection)

        with self._cache.acquire(key, authorize, self._stage) as prepared:
            yield prepared

    def prune(self):
        try:
            self._cache.prune()
        except (OSError, TimeoutError, ValueError):
            raise _unavailable() from None

    def _download(self, target: Path, release: dict, token: str):
        path = _version_path(_skill_path(release["namespace"], release["slug"]), release["version"])
        url = self.login_url + path + "/download"
        for _ in range(4):
            with self._request(url, token) as response:
                if response.status_code == 200:
                    with target.open("wb") as archive:
                        for chunk in self._chunks(response, _MAX_ARCHIVE_BYTES):
                            archive.write(chunk)
                    return
                if response.status_code not in {301, 302, 303, 307, 308}:
                    self._payload(response, version_request=True)
                location = response.headers.get("Location")
                if not location or "\\" in location or any(ord(char) <= 32 for char in location):
                    raise _unavailable()
                try:
                    url = urljoin(url, location)
                    destination = urlsplit(url)
                    same_origin = _origin(url) == _origin(self.login_url)
                except ValueError:
                    raise _unavailable() from None
                if destination.username is not None or destination.fragment or not same_origin:
                    raise _unavailable()
        raise _unavailable()

    def _stage(self, pending: Path, release: dict, token: str) -> int:
        from deerflow.skills.installer import (
            _run_async_install,
            _scan_skill_archive_contents_or_raise,
            resolve_skill_dir_from_archive,
            safe_extract_skill_archive,
            scan_archive_preflight_or_raise,
        )
        from deerflow.skills.validation import _validate_skill_frontmatter

        archive = pending / "package.skill"
        self._download(archive, release, token)
        extracted = pending / "extracted"
        extracted.mkdir(mode=0o700)
        try:
            scan_archive_preflight_or_raise(archive, app_config=self._app_config)
            with zipfile.ZipFile(archive) as package:
                safe_extract_skill_archive(package, extracted, max_total_size=min(self._cache.capacity, _MAX_ARCHIVE_BYTES))
            directory = resolve_skill_dir_from_archive(extracted)
            size, fingerprint = _package_digest(directory)
            if fingerprint != release["fingerprint"]:
                raise _invalid_archive()
            valid, _, name = _validate_skill_frontmatter(directory)
            if not valid or not name:
                raise _invalid_archive()
            _run_async_install(_scan_skill_archive_contents_or_raise(directory, name, app_config=self._app_config))
            directory.rename(pending / "content")
        except (ValueError, RuntimeError, UnicodeError, zipfile.BadZipFile, NotImplementedError):
            raise _invalid_archive() from None
        archive.unlink()
        if extracted.exists():
            shutil.rmtree(extracted)
        return size


def _package_digest(directory: Path) -> tuple[int, str]:
    entries = list((path.relative_to(directory).as_posix(), path) for path in directory.rglob("*") if path.is_file())
    # Java String.compareTo sorts paths by UTF-16 code units.
    entries.sort(key=lambda item: item[0].encode("utf-16-be"))
    digest = hashlib.sha256()
    size = 0
    for name, source in entries:
        with source.open("rb") as content:
            file_digest = hashlib.file_digest(content, "sha256").hexdigest()
            size += content.tell()
        digest.update(f"{name}:{file_digest}\n".encode())
    return size, "sha256:" + digest.hexdigest()


@lru_cache(maxsize=1)
def get_skillhub() -> SkillHubService | None:
    from deerflow.config.paths import get_paths

    from deerflow_enterprise.service import get_service

    service = get_service()
    if not service.settings.skillhub.enabled:
        return None
    return SkillHubService(service.settings.skillhub, get_paths().base_dir / "enterprise" / "skillhub", service.access_token)
