"""Check GitHub Releases, download verified assets, and apply Windows portable updates."""

from dataclasses import dataclass
import hashlib
from html.parser import HTMLParser
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import ssl
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from typing import Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

from app_runtime import APP_DATA_DIR, APP_REPO, APP_VERSION
from apply_windows_update import (
    SUPPORTED_LAUNCHERS as _PORTABLE_LAUNCHERS,
    _plain,
    has_portable_runtime,
    install_program_payload,
    parse_program_archive,
)


_CHUNK_SIZE = 64 * 1024
_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)(.*)$")
_BODY_SHA256_RE = re.compile(r"`?([0-9a-fA-F]{64})`?[ \t]+\*?`?([^\s`*]+)`?")
_SHA256_RE = re.compile(r"[a-fA-F0-9]{64}")
_ARCHITECTURES = {
    "arm64": "arm64", "aarch64": "arm64", "x64": "x64", "x86_64": "x64",
    "amd64": "x64", "x86": "x86", "i386": "x86", "i686": "x86", "armv7l": "armv7l",
}
_ARCH_RE = re.compile(r"(?<![a-z0-9])(" + "|".join(_ARCHITECTURES) + r")(?![a-z0-9])")


class UpdateCancelled(Exception):
    """Raised when the user cancels an in-progress update download."""


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    download_url: str
    size: Optional[int]
    sha256: str = ""

    @property
    def has_valid_sha256(self) -> bool:
        return _SHA256_RE.fullmatch(self.sha256) is not None


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag_name: str
    title: str
    notes: str
    published_at: str
    html_url: str
    assets: tuple[ReleaseAsset, ...]


def parse_version(text: str) -> tuple[tuple[int, ...], bool]:
    """Return ((major, minor, ...), is_prerelease) for a version or tag string."""
    match = _VERSION_RE.match(text.strip())
    if not match:
        return (0,), True
    numbers = tuple(int(part) for part in match.group(1).split("."))
    suffix = match.group(2).strip()
    is_prerelease = bool(suffix and suffix.startswith("-"))
    return numbers, is_prerelease


def is_newer_version(candidate: str, current: str = APP_VERSION) -> bool:
    cand_nums, cand_pre = parse_version(candidate)
    curr_nums, curr_pre = parse_version(current)
    width = max(len(cand_nums), len(curr_nums))
    cand_padded = cand_nums + (0,) * (width - len(cand_nums))
    curr_padded = curr_nums + (0,) * (width - len(curr_nums))
    if cand_padded != curr_padded:
        return cand_padded > curr_padded
    return curr_pre and not cand_pre


def format_release_notes(markdown: str) -> str:
    """Keep the human-readable release summary while stripping boilerplate tables and checksums."""
    lines = []
    for raw in markdown.splitlines():
        stripped = raw.strip()
        if stripped.startswith("### 附件说明") or stripped.startswith("### SHA-256"):
            break
        if stripped.startswith("## "):
            continue
        cleaned = stripped.replace("**", "")
        cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
        cleaned = cleaned.replace("`", "")
        if cleaned.startswith("### "):
            cleaned = cleaned[4:]
        lines.append(cleaned)
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _body_checksums(body: str) -> dict[str, str]:
    found = {}
    for digest, filename in _BODY_SHA256_RE.findall(body or ""):
        found[filename] = digest.lower()
    return found


def parse_release_payload(payload: dict) -> ReleaseInfo:
    tag = str(payload.get("tag_name") or "").strip()
    if not tag:
        raise ValueError("GitHub 返回的版本信息缺少标签号。")
    version = tag.lstrip("vV")
    title = str(payload.get("name") or tag).strip()
    notes = str(payload.get("body") or "")
    published_raw = str(payload.get("published_at") or "")
    published_at = published_raw[:10] if len(published_raw) >= 10 else published_raw
    html_url = str(payload.get("html_url") or f"https://github.com/{APP_REPO}/releases/tag/{tag}")
    fallback_digests = _body_checksums(notes)

    assets = []
    for item in payload.get("assets") or ():
        name = str(item.get("name") or "").strip()
        url = str(item.get("browser_download_url") or "").strip()
        size = int(item["size"]) if item.get("size") is not None else None
        if not name or not url.startswith("https://"):
            continue
        digest_field = str(item.get("digest") or "").strip()
        if digest_field.lower().startswith("sha256:"):
            sha256 = digest_field.split(":", 1)[1].strip().lower()
        else:
            sha256 = fallback_digests.get(name, "")
        assets.append(ReleaseAsset(name=name, download_url=url, size=size, sha256=sha256))
    return ReleaseInfo(
        version=version,
        tag_name=tag,
        title=title,
        notes=notes,
        published_at=published_at,
        html_url=html_url,
        assets=tuple(assets),
    )


class _HtmlNotesExtractor(HTMLParser):
    """Extract readable plain text from GitHub's rendered markdown-body HTML."""

    _BLOCK_TAGS = frozenset({"p", "div", "br", "h1", "h2", "h3", "h4", "li", "tr", "pre"})

    def __init__(self):
        super().__init__()
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "h2":
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self._BLOCK_TAGS and self._parts and not self._parts[-1].endswith("\n"):
            self._parts.append("\n")
        if tag == "li":
            self._parts.append("- ")

    def handle_endtag(self, tag):
        if tag == "h2" and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag in self._BLOCK_TAGS and self._parts and not self._parts[-1].endswith("\n"):
            self._parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        text = data.replace("\r", "")
        if text:
            self._parts.append(text)

    def text(self) -> str:
        lines = []
        for raw in "".join(self._parts).splitlines():
            cleaned = " ".join(raw.split())
            if cleaned.startswith("附件说明") or cleaned.startswith("SHA-256"):
                break
            if cleaned:
                lines.append(cleaned)
        return "\n".join(lines)


def _extract_web_release_notes(html: str) -> tuple[str, str, dict[str, str]]:
    """Return `(published_at, notes, fallback_digests)` from a GitHub Release tag page."""
    date_match = re.search(r'<relative-time\b[^>]*datetime="([^"]+)"', html)
    published_at = date_match.group(1)[:10] if date_match else ""
    body_match = re.search(r'<div\b[^>]*class="[^"]*\bmarkdown-body\b[^"]*"[^>]*>(.*?)</div>', html, re.S)
    notes = ""
    fallback_digests: dict[str, str] = {}
    if body_match:
        body_html = body_match.group(1)
        extractor = _HtmlNotesExtractor()
        extractor.feed(body_html)
        notes = extractor.text()
        plain = re.sub(r"<[^>]+>", " ", body_html)
        fallback_digests = _body_checksums(plain)
    return published_at, notes, fallback_digests


def _fetch_latest_release_web(repo: str, *, timeout: float, context) -> ReleaseInfo:
    """Fallback to GitHub web release endpoints when `api.github.com` is rate-limited (403/429)."""
    headers = {"User-Agent": f"OneSync/{APP_VERSION}"}
    latest_req = Request(
        f"https://github.com/{repo}/releases/latest",
        headers={**headers, "Accept": "application/json"},
    )
    with urlopen(latest_req, timeout=timeout, context=context) as response:
        final_url = response.geturl()
        raw = response.read().decode("utf-8", "replace")
    tag = ""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            tag = str(data.get("tag_name") or "").strip()
    except ValueError:
        pass
    if not tag:
        tag_match = re.search(r"/releases/tag/([^/?#]+)", final_url)
        if tag_match:
            tag = unquote(tag_match.group(1)).strip()
    if not tag:
        raise ValueError("无法从 GitHub 发布页解析最新版本号。")

    quoted_tag = quote(tag, safe="")
    html_url = f"https://github.com/{repo}/releases/tag/{quoted_tag}"
    published_at, notes, fallback_digests = "", "", {}
    try:
        tag_req = Request(html_url, headers={**headers, "Accept": "text/html"})
        with urlopen(tag_req, timeout=timeout, context=context) as response:
            published_at, notes, fallback_digests = _extract_web_release_notes(
                response.read().decode("utf-8", "replace")
            )
    except OSError:
        pass

    assets_req = Request(
        f"https://github.com/{repo}/releases/expanded_assets/{quoted_tag}",
        headers={**headers, "Accept": "text/html"},
    )
    assets: list[ReleaseAsset] = []
    seen_names: set[str] = set()
    try:
        with urlopen(assets_req, timeout=timeout, context=context) as response:
            assets_html = response.read().decode("utf-8", "replace")
    except OSError:
        assets_html = ""
    download_re = re.compile(rf'href="(/{re.escape(repo)}/releases/download/[^"]+)"', re.I)
    for block in re.findall(r"<li\b[^>]*>(.*?)</li>", assets_html, re.S):
        href_match = download_re.search(block)
        if not href_match:
            continue
        href = href_match.group(1)
        name = unquote(href.rsplit("/", 1)[-1]).strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        sha_match = re.search(r"sha256:([0-9a-fA-F]{64})", block)
        sha256 = sha_match.group(1).lower() if sha_match else fallback_digests.get(name, "")
        assets.append(
            ReleaseAsset(
                name=name,
                download_url=f"https://github.com{href}",
                size=None,
                sha256=sha256,
            )
        )

    return ReleaseInfo(
        version=tag.lstrip("vV"),
        tag_name=tag,
        title=f"OneSync {tag}",
        notes=notes,
        published_at=published_at,
        html_url=html_url,
        assets=tuple(assets),
    )


def fetch_latest_release(repo: str = APP_REPO, *, timeout: float = 15.0) -> ReleaseInfo:
    """Query the GitHub Releases API, falling back to web release endpoints on API rate limits."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"OneSync/{APP_VERSION}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    context = ssl.create_default_context()
    try:
        with urlopen(request, timeout=timeout, context=context) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        if error.code in (403, 429):
            try:
                return _fetch_latest_release_web(repo, timeout=timeout, context=context)
            except (HTTPError, URLError, TimeoutError, OSError, ValueError):
                raise OSError("GitHub 接口请求受限，请稍后再试或直接前往发布页查看。") from error
        if error.code == 404:
            raise OSError("未在 GitHub 仓库找到已发布的正式版本。") from error
        raise OSError(f"检查更新失败（HTTP {error.code}），请稍后重试。") from error
    except (URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise OSError(f"无法连接 GitHub（{reason}），请检查网络或系统代理后重试。") from error
    except ValueError as error:
        raise OSError("无法解析 GitHub 返回的版本数据。") from error
    return parse_release_payload(payload)


def select_asset(
    release: ReleaseInfo,
    *,
    platform_name: Optional[str] = None,
    portable: Optional[bool] = None,
    machine: Optional[str] = None,
) -> tuple[Optional[ReleaseAsset], str]:
    """Choose the best release asset and update mode for the current environment."""
    plat = platform_name if platform_name is not None else sys.platform
    is_portable = (os.environ.get("ONESYNC_PORTABLE") == "1") if portable is None else portable
    machine_name = (machine if machine is not None else platform.machine()).lower()
    arch = _ARCHITECTURES.get(machine_name, machine_name)
    candidates = []
    for asset in release.assets:
        name = asset.name.lower()
        if asset.sha256 and not asset.has_valid_sha256:
            continue
        architectures = {_ARCHITECTURES[token] for token in _ARCH_RE.findall(name)}
        if architectures and arch not in architectures:
            continue
        if plat == "darwin" and "macos" in name and name.endswith(".zip"):
            if arch in architectures or (arch in ("arm64", "x64") and "universal" in name):
                candidates.append((asset, name))
        elif plat == "win32" and (("windows" in name and name.endswith(".zip")) or name.endswith(".exe")):
            if not any(token in name for token in ("build-kit", "buildkit", "构建包")):
                candidates.append((asset, name))

    def find_matching(*predicates):
        for pred in predicates:
            for asset, name in candidates:
                if pred(name):
                    return asset
        return None

    if plat == "darwin":
        asset = find_matching(lambda n: "universal" not in n, lambda n: "universal" in n)
        return (asset, "download") if asset is not None else (None, "browser")

    if plat == "win32":
        def is_update(name):
            return "update" in name or "更新包" in name

        if is_portable:
            updates = [asset for asset, name in candidates if is_update(name) and name.endswith(".zip")]
            for update_asset in updates:
                if update_asset.has_valid_sha256:
                    return update_asset, "windows_portable_update"
            if updates:
                return updates[0], "download"
        asset = find_matching(
            lambda n: not is_update(n) and ("portable" in n or "免安装" in n),
            lambda n: not is_update(n) and n.endswith(".zip"),
            lambda n: not is_update(n) and n.endswith(".exe"),
        )
        return (asset, "download") if asset is not None else (None, "browser")

    return None, "browser"


def default_download_dir() -> Path:
    downloads = Path.home() / "Downloads"
    try:
        downloads.mkdir(parents=True, exist_ok=True)
        if downloads.is_dir():
            return downloads
    except OSError:
        pass
    fallback = APP_DATA_DIR / "下载"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def download_asset(
    asset: ReleaseAsset,
    dest_dir: Path,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[Event] = None,
    timeout: float = 30.0,
) -> Path:
    """Download `asset` into `dest_dir` with progress, cancellation, and SHA-256 verification."""
    if not asset.download_url.startswith("https://"):
        raise ValueError("仅允许通过 HTTPS 下载发布文件。")
    filename = Path(asset.name).name
    if not filename or filename != asset.name or filename in (".", ".."):
        raise ValueError(f"无效的下载文件名：{asset.name}")
    if asset.sha256 and not asset.has_valid_sha256:
        raise ValueError("发布文件的 SHA-256 摘要无效。")
    if asset.size is not None and asset.size < 0:
        raise ValueError("发布文件大小无效。")
    if cancel_event is not None and cancel_event.is_set():
        raise UpdateCancelled("下载已取消。")

    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / filename

    # Reuse an already-downloaded file if it matches the published SHA-256 digest.
    if asset.sha256 and target.is_file():
        try:
            size = target.stat().st_size
            if (asset.size is None or size == asset.size) and _sha256_file(target) == asset.sha256.lower():
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateCancelled("下载已取消。")
                if progress is not None:
                    progress(size, size)
                return target
        except OSError:
            pass

    request = Request(
        asset.download_url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": f"OneSync/{APP_VERSION}",
        },
    )
    context = ssl.create_default_context()
    digest = hashlib.sha256()
    downloaded = 0

    # Each downloader owns its staging file, including when two instances request the same release.
    with TemporaryDirectory(prefix=".onesync-download-", dir=dest_dir) as staging:
        part = Path(staging) / filename
        with urlopen(request, timeout=timeout, context=context) as response, part.open("xb") as output:
            total = asset.size
            header = response.headers.get("Content-Length")
            if header is not None:
                if not re.fullmatch(r"[0-9]+", header.strip()):
                    raise ValueError("服务器返回的下载文件长度无效。")
                response_size = int(header)
                if total is not None and response_size != total:
                    raise ValueError("服务器返回的文件长度与发布信息不一致。")
                total = response_size
            if progress is not None:
                progress(0, total or 0)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateCancelled("下载已取消。")
                chunk = response.read(_CHUNK_SIZE)
                if not chunk:
                    break
                downloaded += len(chunk)
                if total is not None and downloaded > total:
                    raise ValueError("下载文件长度超过发布信息。")
                output.write(chunk)
                digest.update(chunk)
                if progress is not None:
                    progress(downloaded, total or 0)
        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelled("下载已取消。")
        if total is not None and downloaded != total:
            raise ValueError(f"下载文件不完整，应为 {total:,} 字节，实际收到 {downloaded:,} 字节。")
        if asset.sha256 and digest.hexdigest() != asset.sha256.lower():
            raise ValueError("下载文件 SHA-256 校验失败，已自动清理损坏文件，请重试。")
        os.replace(part, target)
        return target


def find_portable_launcher(start_path: Optional[Path] = None) -> Optional[Path]:
    """Locate the Windows portable root launcher even when running from app/.releases/<id>/."""
    if start_path is None and os.environ.get("ONESYNC_PORTABLE") != "1":
        return None
    current = (Path(start_path) if start_path is not None else Path(__file__)).resolve()
    if current.is_file():
        current = current.parent
    candidates = (current, *current.parents[:4])
    for root in candidates:
        if not has_portable_runtime(root):
            continue
        for launcher_name in _PORTABLE_LAUNCHERS:
            launcher = root / launcher_name
            if _plain(launcher, stat.S_ISREG):
                return launcher
    return None


def _read_program_zip(update_zip: Path, expected_sha256: str) -> tuple[bytes, dict[str, bytes]]:
    if not _SHA256_RE.fullmatch(expected_sha256):
        raise ValueError("应用内安装需要发布文件的有效 SHA-256 摘要。")
    archive_bytes = update_zip.read_bytes()
    if hashlib.sha256(archive_bytes).hexdigest() != expected_sha256.lower():
        raise ValueError("安装前校验更新包 SHA-256 失败，请重新下载。")
    with ZipFile(BytesIO(archive_bytes), "r") as outer:
        matches = [name for name in outer.namelist() if Path(name).name == "program.zip" and not name.endswith("/")]
        if len(matches) != 1:
            raise ValueError("更新包中未找到有效的 program.zip，请前往发布页下载完整包。")
        payload = outer.read(matches[0])

    files = parse_program_archive(payload, strict_manifest=False)
    return payload, files


def apply_windows_portable_update(update_zip: Path, launcher: Path, *, expected_sha256: str) -> None:
    """Atomically install a verified Windows portable update zip; takes effect on next restart."""
    unsupported = "当前目录不是受支持的免安装版结构，请前往发布页下载完整包。"
    if (
        launcher.name.casefold() not in tuple(n.casefold() for n in _PORTABLE_LAUNCHERS)
        or not _plain(launcher, stat.S_ISREG)
        or not has_portable_runtime(launcher.parent)
    ):
        raise ValueError(unsupported)

    try:
        payload, files = _read_program_zip(update_zip, expected_sha256)
    except (BadZipFile, SyntaxError) as error:
        raise ValueError(f"更新包损坏或无法解析（{error}）。") from error

    install_program_payload(launcher, payload, files, unsupported_message=unsupported)


def reveal_in_file_manager(path: Path) -> None:
    """Highlight `path` in Finder or File Explorer."""
    target = Path(path).resolve()
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", "-R", str(target)], check=True)
    elif os.name == "nt":
        subprocess.run(["explorer", f"/select,{target}"], check=False)
    else:
        raise OSError("当前系统不支持在文件管理器中定位该文件。")
