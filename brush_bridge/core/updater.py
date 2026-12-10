"""Opt-in, dismissible update checker and release announcement fetcher.

Fetches a small static JSON manifest from the project website first (fast and
accessible without a proxy in Mainland China), falling back to the GitHub
Releases API if needed. Sends no telemetry or user identifiers.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Optional
from urllib.error import URLError
from urllib.request import Request, urlopen

from .. import __version__, meta as app_meta

SETTINGS_AUTO_CHECK_KEY = "updates/auto_check"
SETTINGS_SKIPPED_VERSION_KEY = "updates/skipped_version"

_VERSION_RE = re.compile(r"^\s*v?(\d+(?:\.\d+)*)")


class UpdateCheckError(RuntimeError):
    """Raised when both the website manifest and GitHub fallback fail."""


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    title: str
    date: str = ""
    highlights: tuple[str, ...] = ()
    notes: str = ""
    website_url: str = app_meta.WEBSITE_URL
    release_url: str = f"{app_meta.REPO_URL}/releases/latest"
    mirror_url: str = ""
    mirror_label: str = "国内网盘分流"
    source: str = "manifest"

    def announcement_text(self) -> str:
        lines: list[str] = []
        if self.title:
            lines.append(self.title)
        if self.date:
            lines.append(f"发布日期：{self.date}")
        if self.highlights:
            if lines:
                lines.append("")
            lines.append("更新内容：")
            for item in self.highlights:
                text = str(item).strip()
                if text:
                    lines.append(f"· {text}")
        if self.notes.strip():
            if lines:
                lines.append("")
            lines.append(self.notes.strip())
        return "\n".join(lines).strip() or f"发现新版本 v{self.version}，可前往官网查看更新详情。"


def parse_version(text: str) -> tuple[int, ...]:
    """Extract numeric version segments (e.g. ``'v0.7.2-user'`` -> ``(0, 7, 2)``)."""
    m = _VERSION_RE.match(str(text or ""))
    if not m:
        return ()
    return tuple(int(part) for part in m.group(1).split("."))


def is_newer_version(latest: str, current: str) -> bool:
    """Return True when ``latest`` is strictly newer than ``current``."""
    lv = parse_version(latest)
    cv = parse_version(current)
    if not lv or not cv:
        return False
    width = max(len(lv), len(cv))
    lv_pad = lv + (0,) * (width - len(lv))
    cv_pad = cv + (0,) * (width - len(cv))
    return lv_pad > cv_pad


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("0", "false", "no", "off"):
        return False
    if text in ("1", "true", "yes", "on"):
        return True
    return default


def should_auto_check(settings: Any) -> bool:
    """Return whether startup update checks are enabled in QSettings-like storage."""
    if settings is None:
        return True
    return _as_bool(settings.value(SETTINGS_AUTO_CHECK_KEY, True), default=True)


def set_auto_check(settings: Any, enabled: bool) -> None:
    if settings is None:
        return
    settings.setValue(SETTINGS_AUTO_CHECK_KEY, bool(enabled))
    if hasattr(settings, "sync"):
        settings.sync()


def skipped_version(settings: Any) -> str:
    if settings is None:
        return ""
    return str(settings.value(SETTINGS_SKIPPED_VERSION_KEY, "") or "").strip()


def set_skipped_version(settings: Any, version: str) -> None:
    if settings is None:
        return
    settings.setValue(SETTINGS_SKIPPED_VERSION_KEY, str(version or "").strip())
    if hasattr(settings, "sync"):
        settings.sync()


def parse_manifest_payload(data: Any) -> Optional[UpdateInfo]:
    if not isinstance(data, dict):
        return None
    version = str(data.get("version") or data.get("tag") or "").strip().lstrip("vV")
    if not parse_version(version):
        return None
    raw_highlights = data.get("highlights") or []
    highlights = tuple(str(x).strip() for x in raw_highlights if str(x).strip()) if isinstance(raw_highlights, list) else ()
    return UpdateInfo(
        version=version,
        title=str(data.get("title") or f"Brush Bridge v{version} 更新公告").strip(),
        date=str(data.get("date") or "").strip(),
        highlights=highlights,
        notes=str(data.get("notes") or "").strip(),
        website_url=str(data.get("website_url") or app_meta.WEBSITE_URL).strip(),
        release_url=str(data.get("release_url") or f"{app_meta.REPO_URL}/releases/latest").strip(),
        mirror_url=str(data.get("mirror_url") or "").strip(),
        mirror_label=str(data.get("mirror_label") or "国内网盘分流").strip(),
        source="manifest",
    )


def parse_github_release_payload(data: Any) -> Optional[UpdateInfo]:
    if not isinstance(data, dict):
        return None
    tag = str(data.get("tag_name") or "").strip()
    nums = parse_version(tag)
    if not nums:
        return None
    version = ".".join(str(n) for n in nums)
    title = str(data.get("name") or f"Brush Bridge v{version}").strip()
    date = str(data.get("published_at") or "").strip()[:10]
    body = str(data.get("body") or "").strip()
    html_url = str(data.get("html_url") or f"{app_meta.REPO_URL}/releases/latest").strip()
    return UpdateInfo(
        version=version,
        title=title,
        date=date,
        highlights=(),
        notes=body,
        website_url=app_meta.WEBSITE_URL,
        release_url=html_url,
        mirror_url="",
        mirror_label="国内网盘分流",
        source="github",
    )


def _fetch_json(url: str, timeout: float, opener: Optional[Callable[..., Any]] = None) -> Any:
    req = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"BrushBridge/{__version__}",
        },
    )
    open_fn = opener or urlopen
    with open_fn(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8", errors="replace"))


def fetch_latest_update(
    *,
    manifest_url: str = app_meta.UPDATE_MANIFEST_URL,
    github_api_url: str = app_meta.GITHUB_RELEASES_API_URL,
    timeout: float = 5.0,
    opener: Optional[Callable[..., Any]] = None,
) -> UpdateInfo:
    """Fetch the latest release metadata from website manifest, falling back to GitHub API."""
    errors: list[str] = []
    if manifest_url:
        try:
            payload = _fetch_json(manifest_url, timeout=timeout, opener=opener)
            info = parse_manifest_payload(payload)
            if info is not None:
                return info
            errors.append("官网更新清单格式无效")
        except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"官网清单不可达 ({exc})")
    if github_api_url:
        try:
            payload = _fetch_json(github_api_url, timeout=timeout, opener=opener)
            info = parse_github_release_payload(payload)
            if info is not None:
                return info
            errors.append("GitHub Release 数据格式无效")
        except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"GitHub 接口不可达 ({exc})")
    raise UpdateCheckError("；".join(errors) or "无法连接更新源")


def check_for_updates(
    current_version: str = __version__,
    *,
    manifest_url: str = app_meta.UPDATE_MANIFEST_URL,
    github_api_url: str = app_meta.GITHUB_RELEASES_API_URL,
    timeout: float = 5.0,
    opener: Optional[Callable[..., Any]] = None,
) -> Optional[UpdateInfo]:
    """Return :class:`UpdateInfo` if a strictly newer version exists, else ``None``."""
    latest = fetch_latest_update(
        manifest_url=manifest_url,
        github_api_url=github_api_url,
        timeout=timeout,
        opener=opener,
    )
    if is_newer_version(latest.version, current_version):
        return latest
    return None
