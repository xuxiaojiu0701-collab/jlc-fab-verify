"""Zero-server-cost ENIG Genesis Badge store and GitHub stargazer verifier."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import __version__

GITHUB_REPO = "xuxiaojiu0701-collab/jlc-fab-verify"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"
GENESIS_MAX_SLOTS = 1000
BADGE_EDITION = "ENIG-1K"

_GITHUB_USER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_GITHUB_PROFILE_URL_RE = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/?$", re.IGNORECASE)
_CACHE_TTL_SEC = 60.0
_CACHE_LOCK = threading.Lock()
_BADGE_FILE_LOCK = threading.RLock()
_STARGAZER_CACHE: dict[tuple[str, str], tuple[float, tuple[int, str, str]]] = {}


class BadgeAlreadySealedError(Exception):
    """Raised when attempting to forge a badge for a different user on a sealed machine."""

    def __init__(self, message: str, existing_badge: dict[str, Any]) -> None:
        super().__init__(message)
        self.existing_badge = dict(existing_badge)


class StarNotFoundError(Exception):
    """Raised when the given GitHub user is not found in the first max_slots stargazers."""


class GitHubLookupError(Exception):
    """Raised when GitHub API lookup fails due to rate limit, timeout, or network error."""

    def __init__(self, message: str, status_code: int = 503) -> None:
        super().__init__(message)
        self.status_code = int(status_code)


def default_badge_path() -> Path:
    """Return the local persistent path for enig_badge.json."""
    env_override = os.environ.get("FABVERIFY_BADGE_PATH", "").strip()
    if env_override:
        return Path(env_override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "FabVerify" / "enig_badge.json"
    return Path.home() / ".fabverify" / "enig_badge.json"


def _resolve_badge_path(badge_path: Path | None = None) -> Path:
    return Path(badge_path) if badge_path is not None else default_badge_path()


def _unforged_state() -> dict[str, Any]:
    return {
        "forged": False,
        "sealed": False,
        "edition": BADGE_EDITION,
        "repo": GITHUB_REPO,
        "repo_url": GITHUB_REPO_URL,
        "max_slots": GENESIS_MAX_SLOTS,
        "github_username": None,
        "badge_no": None,
        "starred_at": None,
        "forged_at": None,
        "theme_enabled": False,
    }


def normalize_github_username(raw: Any) -> str:
    """Strip whitespace, leading '@', or GitHub profile URL prefix and validate username syntax."""
    cleaned = str(raw or "").strip()
    if cleaned.startswith("@"):
        cleaned = cleaned[1:].strip()
    else:
        url_match = _GITHUB_PROFILE_URL_RE.match(cleaned)
        if url_match:
            cleaned = url_match.group(1).strip()
    if not cleaned or not _GITHUB_USER_RE.match(cleaned):
        raise ValueError(
            "请输入合法的 GitHub 用户名（仅含字母、数字与连字符，或直接粘贴个人主页链接，如 https://github.com/xuxiaojiu0701-collab）。"
        )
    return cleaned


def load_badge_state(badge_path: Path | None = None) -> dict[str, Any]:
    """Read-only local JSON load of ENIG badge state. Never performs network calls."""
    target = _resolve_badge_path(badge_path)
    with _BADGE_FILE_LOCK:
        if not target.is_file():
            return _unforged_state()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return _unforged_state()
    if not isinstance(raw, dict):
        return _unforged_state()

    badge_no = raw.get("badge_no")
    username = raw.get("github_username")
    sealed = raw.get("sealed")
    theme_enabled = raw.get("theme_enabled")

    if (
        isinstance(badge_no, bool)
        or not isinstance(badge_no, int)
        or not (1 <= badge_no <= GENESIS_MAX_SLOTS)
    ):
        return _unforged_state()
    if not isinstance(username, str) or not _GITHUB_USER_RE.match(username):
        return _unforged_state()
    if not isinstance(sealed, bool) or not sealed:
        return _unforged_state()
    if not isinstance(theme_enabled, bool):
        theme_enabled = False

    starred_at = raw.get("starred_at")
    forged_at = raw.get("forged_at")
    return {
        "forged": True,
        "sealed": True,
        "edition": str(raw.get("edition") or BADGE_EDITION),
        "repo": str(raw.get("repo") or GITHUB_REPO),
        "repo_url": str(raw.get("repo_url") or GITHUB_REPO_URL),
        "max_slots": GENESIS_MAX_SLOTS,
        "github_username": username,
        "badge_no": badge_no,
        "starred_at": str(starred_at) if starred_at is not None else None,
        "forged_at": str(forged_at) if forged_at is not None else None,
        "theme_enabled": theme_enabled,
    }


def save_badge_state(state: dict[str, Any], badge_path: Path | None = None) -> Path:
    """Atomically write ENIG badge state to disk."""
    target = _resolve_badge_path(badge_path)
    payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    with _BADGE_FILE_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".enig_badge_",
            suffix=".tmp",
            dir=str(target.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return target


def badge_health_summary(badge_path: Path | None = None) -> dict[str, Any]:
    """Return a compact local-only badge summary suitable for GET /health."""
    st = load_badge_state(badge_path)
    return {
        "forged": bool(st["forged"]),
        "sealed": bool(st["sealed"]),
        "badge_no": st["badge_no"],
        "max_slots": GENESIS_MAX_SLOTS,
        "github_username": st["github_username"],
        "forged_at": st["forged_at"],
        "theme_enabled": bool(st["theme_enabled"]),
    }


def clear_stargazer_cache() -> None:
    """Clear the in-memory GitHub stargazer cache (used by unit tests)."""
    with _CACHE_LOCK:
        _STARGAZER_CACHE.clear()


def lookup_github_stargazer(
    username: str,
    *,
    repo: str = GITHUB_REPO,
    max_slots: int = GENESIS_MAX_SLOTS,
    timeout_sec: float = 8.0,
    opener: Callable[..., Any] | None = None,
) -> tuple[int, str, str]:
    """Verify a user's star and fetch live repo star count using unauthenticated GitHub REST APIs."""
    clean_user = normalize_github_username(username)
    target_lower = clean_user.lower()
    repo_lower = repo.lower()
    cache_key = (repo_lower, target_lower)
    use_cache = opener is None

    if use_cache:
        with _CACHE_LOCK:
            cached = _STARGAZER_CACHE.get(cache_key)
            if cached is not None and (time.monotonic() - cached[0]) <= _CACHE_TTL_SEC:
                return cached[1]

    open_fn = opener if opener is not None else urllib.request.urlopen
    encoded_user = urllib.parse.quote(clean_user)
    starred_at: str | None = None

    # 1. Verify the user has starred this repo via unauthenticated /users/{user}/starred
    for page in range(1, 6):
        url = (
            f"https://api.github.com/users/{encoded_user}/starred"
            f"?per_page=100&sort=created&direction=desc&page={page}"
        )
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github.star+json",
                "User-Agent": f"FabVerify-Bridge/{__version__}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            method="GET",
        )
        try:
            with open_fn(req, timeout=timeout_sec) as resp:
                raw_text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise StarNotFoundError(
                    f"未找到 GitHub 用户 @{clean_user}，请检查用户名拼写是否正确。"
                ) from exc
            if exc.code in (403, 429):
                raise GitHubLookupError(
                    "GitHub API 访问频率受限，请稍候约 1 分钟后再重试铸造。",
                    status_code=503,
                ) from exc
            raise GitHubLookupError(
                f"GitHub API 返回异常状态 (HTTP {exc.code})，请稍后重试。",
                status_code=503,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubLookupError(
                f"无法连接 GitHub API ({exc})，请检查本机网络或代理设置后重试。",
                status_code=503,
            ) from exc

        try:
            items = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GitHubLookupError("GitHub API 返回的数据无法解析，请稍后重试。", status_code=503) from exc
        if not isinstance(items, list):
            raise GitHubLookupError("GitHub API 返回了意外的数据格式，请稍后重试。", status_code=503)

        for item in items:
            if not isinstance(item, dict):
                continue
            repo_obj = item.get("repo")
            if isinstance(repo_obj, dict) and isinstance(repo_obj.get("full_name"), str):
                full_name = repo_obj["full_name"].strip().lower()
                item_starred_at = str(item.get("starred_at") or "")
            elif isinstance(item.get("full_name"), str):
                full_name = item["full_name"].strip().lower()
                item_starred_at = ""
            else:
                continue
            if full_name == repo_lower:
                starred_at = item_starred_at
                break

        if starred_at is not None or len(items) < 100:
            break

    if starred_at is None:
        raise StarNotFoundError(
            f"暂未在 @{clean_user} 的 Star 列表中找到 {repo}。"
            "请确认已点亮仓库右上角 ★ Star，稍等 2–3 秒后再点击铸造。"
        )

    # 2. Query live repo stargazers_count via unauthenticated /repos/{repo}
    repo_url = f"https://api.github.com/repos/{repo}"
    repo_req = urllib.request.Request(
        repo_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"FabVerify-Bridge/{__version__}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    try:
        with open_fn(repo_req, timeout=timeout_sec) as resp:
            repo_raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise GitHubLookupError(
                "GitHub API 访问频率受限，请稍候约 1 分钟后再重试铸造。",
                status_code=503,
            ) from exc
        if exc.code == 404:
            raise GitHubLookupError(
                f"无法访问开源仓库 {repo}，请确认网络畅通后重试。",
                status_code=503,
            ) from exc
        raise GitHubLookupError(
            f"GitHub API 返回异常状态 (HTTP {exc.code})，请稍后重试。",
            status_code=503,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubLookupError(
            f"无法连接 GitHub API ({exc})，请检查本机网络或代理设置后重试。",
            status_code=503,
        ) from exc

    try:
        repo_data = json.loads(repo_raw)
    except json.JSONDecodeError as exc:
        raise GitHubLookupError("GitHub API 返回的仓库数据无法解析，请稍后重试。", status_code=503) from exc
    if not isinstance(repo_data, dict):
        raise GitHubLookupError("GitHub API 返回了意外的仓库数据格式，请稍后重试。", status_code=503)

    star_count = int(repo_data.get("stargazers_count") or 0)
    if star_count > int(max_slots):
        raise StarNotFoundError(
            f"当前仓库 Star 数已超过前 {max_slots:,} 名创世名额。"
        )
    badge_no = max(1, star_count)
    result = (badge_no, clean_user, starred_at)

    if use_cache:
        with _CACHE_LOCK:
            _STARGAZER_CACHE[cache_key] = (time.monotonic(), result)

    return result


def forge_badge(
    username: Any,
    *,
    badge_path: Path | None = None,
    lookup_fn: Callable[[str], tuple[int, str, str]] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Verify GitHub Star and permanently seal a single ENIG Genesis Badge on this machine.

    Returns (badge_state, already_sealed).
    """
    clean_user = normalize_github_username(username)
    with _BADGE_FILE_LOCK:
        existing = load_badge_state(badge_path)
        if existing["forged"] and existing["sealed"]:
            existing_user = str(existing["github_username"] or "")
            if existing_user.lower() == clean_user.lower():
                return (existing, True)
            no_txt = f"{int(existing['badge_no'] or 0):04d}"
            raise BadgeAlreadySealedError(
                f"本机已永久封存创世铭牌 NO.{no_txt}（@{existing_user}），单机单次封存不可改绑。",
                existing,
            )

    fn = lookup_fn if lookup_fn is not None else lookup_github_stargazer
    rank, canonical_login, starred_at = fn(clean_user)
    if not (1 <= int(rank) <= GENESIS_MAX_SLOTS):
        raise StarNotFoundError(
            f"当前仓库 Star 顺位已超出前 {GENESIS_MAX_SLOTS:,} 名创世名额。"
        )

    forged_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = {
        "forged": True,
        "sealed": True,
        "edition": BADGE_EDITION,
        "repo": GITHUB_REPO,
        "repo_url": GITHUB_REPO_URL,
        "max_slots": GENESIS_MAX_SLOTS,
        "github_username": canonical_login,
        "badge_no": int(rank),
        "starred_at": starred_at or None,
        "forged_at": forged_at,
        "theme_enabled": True,
    }
    with _BADGE_FILE_LOCK:
        existing = load_badge_state(badge_path)
        if existing["forged"] and existing["sealed"]:
            existing_user = str(existing["github_username"] or "")
            if existing_user.lower() == clean_user.lower():
                return (existing, True)
            no_txt = f"{int(existing['badge_no'] or 0):04d}"
            raise BadgeAlreadySealedError(
                f"本机已永久封存创世铭牌 NO.{no_txt}（@{existing_user}），单机单次封存不可改绑。",
                existing,
            )
        save_badge_state(state, badge_path)
    return (state, False)


def set_badge_theme_enabled(
    enabled: bool,
    *,
    badge_path: Path | None = None,
) -> dict[str, Any]:
    """Toggle the ENIG 24K matte-black gold theme for a forged badge."""
    with _BADGE_FILE_LOCK:
        existing = load_badge_state(badge_path)
        if not existing["forged"]:
            raise ValueError("请先点 Star 并铸造创世沉金铭牌，即可解锁黑油沉金主题。")
        updated = dict(existing)
        updated["theme_enabled"] = bool(enabled)
        save_badge_state(updated, badge_path)
    return updated
