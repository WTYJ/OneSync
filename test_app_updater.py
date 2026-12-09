"""Unit tests for GitHub release checking, verified downloading, and Windows portable updates."""

from dataclasses import replace
import hashlib
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest import mock
from zipfile import ZipFile

import app_updater


class _FakeResponse:
    def __init__(self, payload: bytes, *, headers=None, on_read=None, url: str = ""):
        self._stream = BytesIO(payload)
        self.headers = headers if headers is not None else {"Content-Length": str(len(payload))}
        self._on_read = on_read
        self._url = url

    def geturl(self):
        return self._url

    def read(self, size=-1):
        if self._on_read is not None:
            self._on_read()
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class AppUpdaterTests(unittest.TestCase):
    def test_version_comparison_handles_tags_padding_and_prereleases(self):
        self.assertTrue(app_updater.is_newer_version("v1.3.2", "1.3.1"))
        self.assertTrue(app_updater.is_newer_version("1.4", "1.3.9"))
        self.assertTrue(app_updater.is_newer_version("1.3.1", "1.3.1-beta.1"))
        self.assertFalse(app_updater.is_newer_version("v1.3.1", "1.3.1"))
        self.assertFalse(app_updater.is_newer_version("1.3.0", "1.3.1"))
        self.assertFalse(app_updater.is_newer_version("1.3.1-rc.1", "1.3.1"))

    def test_parse_release_payload_extracts_api_and_body_digests_and_filters_http(self):
        sha_mac = "a" * 64
        sha_win = "b" * 64
        payload = {
            "tag_name": "v1.4.0",
            "name": "OneSync v1.4.0",
            "published_at": "2026-12-01T08:00:00Z",
            "html_url": "https://github.com/WTYJ/OneSync/releases/tag/v1.4.0",
            "body": (
                "## OneSync v1.4.0\n\n"
                "### 更新内容\n- 新增关于页与检查更新。\n\n"
                "### 附件说明\n| 文件 | 说明 |\n\n"
                "### SHA-256 校验值\n```text\n"
                f"{sha_win}  OneSync-1.4.0-Windows-x64-update.zip\n"
                "```\n"
            ),
            "assets": [
                {
                    "name": "OneSync-1.4.0-macOS-arm64.zip",
                    "browser_download_url": "https://github.com/WTYJ/OneSync/releases/download/v1.4.0/OneSync-1.4.0-macOS-arm64.zip",
                    "size": 30_000_000,
                    "digest": f"sha256:{sha_mac.upper()}",
                },
                {
                    "name": "OneSync-1.4.0-Windows-x64-update.zip",
                    "browser_download_url": "https://github.com/WTYJ/OneSync/releases/download/v1.4.0/OneSync-1.4.0-Windows-x64-update.zip",
                    "size": 68_000,
                },
                {
                    "name": "OneSync-1.4.0-Windows-x64-portable.zip",
                    "browser_download_url": "https://github.com/WTYJ/OneSync/releases/download/v1.4.0/OneSync-1.4.0-Windows-x64-portable.zip",
                    "size": 29_000_000,
                },
                {
                    "name": "insecure.zip",
                    "browser_download_url": "http://example.com/insecure.zip",
                    "size": 100,
                },
            ],
        }
        release = app_updater.parse_release_payload(payload)
        self.assertEqual(release.version, "1.4.0")
        self.assertEqual(release.published_at, "2026-12-01")
        self.assertEqual(len(release.assets), 3)
        by_name = {a.name: a for a in release.assets}
        self.assertEqual(by_name["OneSync-1.4.0-macOS-arm64.zip"].sha256, sha_mac)
        self.assertEqual(by_name["OneSync-1.4.0-Windows-x64-update.zip"].sha256, sha_win)
        self.assertNotIn("附件说明", app_updater.format_release_notes(release.notes))
        self.assertIn("新增关于页与检查更新", app_updater.format_release_notes(release.notes))

        mac_asset, mac_mode = app_updater.select_asset(release, platform_name="darwin", portable=False, machine="arm64")
        self.assertEqual((mac_asset.name, mac_mode), ("OneSync-1.4.0-macOS-arm64.zip", "download"))

        win_upd, win_upd_mode = app_updater.select_asset(release, platform_name="win32", portable=True, machine="amd64")
        self.assertEqual((win_upd.name, win_upd_mode), ("OneSync-1.4.0-Windows-x64-update.zip", "windows_portable_update"))

        win_full, win_full_mode = app_updater.select_asset(release, platform_name="win32", portable=False, machine="amd64")
        self.assertEqual((win_full.name, win_full_mode), ("OneSync-1.4.0-Windows-x64-portable.zip", "download"))

        lin_asset, lin_mode = app_updater.select_asset(release, platform_name="linux", portable=False, machine="x86_64")
        self.assertEqual((lin_asset, lin_mode), (None, "browser"))

    def test_download_asset_verifies_sha256_caches_and_supports_cancel(self):
        data = b"release-binary-payload" * 100
        good_sha = hashlib.sha256(data).hexdigest()
        asset = app_updater.ReleaseAsset(
            name="OneSync-1.4.0-macOS-arm64.zip",
            download_url="https://github.com/WTYJ/OneSync/releases/download/v1.4.0/OneSync-1.4.0-macOS-arm64.zip",
            size=len(data),
            sha256=good_sha,
        )
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            ticks = []
            with mock.patch.object(app_updater, "urlopen", return_value=_FakeResponse(data)) as fetch:
                saved = app_updater.download_asset(asset, dest, progress=lambda d, t: ticks.append((d, t)))
            self.assertEqual(saved, dest / asset.name)
            self.assertEqual(saved.read_bytes(), data)
            self.assertEqual(ticks[-1], (len(data), len(data)))
            fetch.assert_called_once()

            # Second download with identical SHA-256 reuses existing file without hitting the network.
            with mock.patch.object(app_updater, "urlopen") as fetch_again:
                reused = app_updater.download_asset(asset, dest)
            self.assertEqual(reused, saved)
            fetch_again.assert_not_called()

            # Corrupted download fails SHA-256 verification and cleans up partial file.
            bad_asset = app_updater.ReleaseAsset(asset.name, asset.download_url, len(data), sha256="0" * 64)
            saved.unlink()
            with mock.patch.object(app_updater, "urlopen", return_value=_FakeResponse(data)):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    app_updater.download_asset(bad_asset, dest)
            self.assertEqual(list(dest.iterdir()), [])

            cancel = Event()
            with mock.patch.object(
                app_updater, "urlopen", return_value=_FakeResponse(data, on_read=cancel.set)
            ):
                with self.assertRaises(app_updater.UpdateCancelled):
                    app_updater.download_asset(asset, dest, cancel_event=cancel)
            self.assertEqual(list(dest.iterdir()), [])

    def test_select_asset_respects_architecture_package_type_and_installer_digest(self):
        def select(names, machine, platform, portable=False, sha256="a" * 64):
            assets = tuple(app_updater.ReleaseAsset(name, "https://example.com/file", 64, sha256) for name in names)
            release = app_updater.ReleaseInfo("1", "v1", "test", "", "", "", assets)
            asset, mode = app_updater.select_asset(release, platform_name=platform, machine=machine, portable=portable)
            return asset.name if asset else None, mode

        arm = "OneSync-macOS-arm64.zip"
        intel = "OneSync-macOS-x86_64.zip"
        universal = "OneSync-macOS-universal2.zip"
        self.assertEqual(select([arm], "x86_64", "darwin"), (None, "browser"))
        self.assertEqual(select([arm, universal], "amd64", "darwin"), (universal, "download"))
        self.assertEqual(select([universal, intel], "x86_64", "darwin"), (intel, "download"))
        self.assertEqual(select([intel], "arm64", "darwin"), (None, "browser"))

        build_kit = "一键同步-Windows构建包.zip"
        update = "一键同步-Windows-x64-程序更新包.zip"
        full = "一键同步-Windows-x64-免安装测试包.zip"
        self.assertEqual(select([build_kit, update], "AMD64", "win32"), (None, "browser"))
        self.assertEqual(select([build_kit, update, full], "AMD64", "win32"), (full, "download"))
        self.assertEqual(select([full, update], "AMD64", "win32", True), (update, "windows_portable_update"))
        self.assertEqual(select([full, update], "arm64", "win32", True), (None, "browser"))
        self.assertEqual(select([update], "AMD64", "win32", True, sha256=""), (update, "download"))
        self.assertEqual(select([update], "AMD64", "win32", True, sha256="z" * 64), (None, "browser"))

    def test_download_checks_all_known_lengths_and_preserves_previous_file(self):
        data = b"new"
        asset = app_updater.ReleaseAsset("release.zip", "https://example.com/release.zip", len(data))
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            target = dest / asset.name
            previous = b"previous download"
            target.write_bytes(previous)
            for size, headers in (
                (100, {"Content-Length": "100"}), (100, {}), (100, {"Content-Length": "3"}),
                (None, {"Content-Length": "100"}), (0, {}), (None, {"Content-Length": "0"}),
            ):
                with self.subTest(size=size, headers=headers), mock.patch.object(
                    app_updater, "urlopen", return_value=_FakeResponse(data, headers=headers),
                ), self.assertRaises(ValueError):
                    app_updater.download_asset(replace(asset, size=size), dest)
                self.assertEqual(target.read_bytes(), previous)
                self.assertEqual(list(dest.iterdir()), [target])
            with mock.patch.object(app_updater, "urlopen", return_value=_FakeResponse(data, headers={})):
                self.assertEqual(app_updater.download_asset(replace(asset, size=None), dest).read_bytes(), data)

    def test_overlapping_downloads_own_their_staging_files(self):
        data = b"downloaded data"
        asset = app_updater.ReleaseAsset("release.zip", "https://example.com/a", len(data), hashlib.sha256(data).hexdigest())
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            target = dest / asset.name
            target.write_bytes(b"previous")

            def run_competing_download(done, total):
                if done == total:
                    with self.assertRaisesRegex(ValueError, "SHA-256"):
                        app_updater.download_asset(replace(asset, sha256="c" * 64), dest)
                    self.assertEqual(target.read_bytes(), b"previous")

            with mock.patch.object(app_updater, "urlopen", side_effect=[_FakeResponse(data), _FakeResponse(data)]):
                app_updater.download_asset(asset, dest, progress=run_competing_download)
            self.assertEqual(list(dest.iterdir()), [target])
            self.assertEqual(target.read_bytes(), data)

    def test_find_portable_launcher_and_apply_update_supports_new_modules_and_nested_releases(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "一键同步-Windows-x64"
            app_dir = root / "app"
            runtime = root / "runtime"
            nested = app_dir / ".releases" / ("c" * 64)
            for folder in (app_dir, runtime, nested):
                folder.mkdir(parents=True)
            launcher = root / "一键同步.exe"
            launcher.write_bytes(b"launcher")
            (app_dir / "sync_qt.py").write_text("print('v1')\n", encoding="utf-8")
            (app_dir / "app_updater.py").write_text("# v1\n", encoding="utf-8")
            (nested / "app_updater.py").write_text("# v2\n", encoding="utf-8")
            (runtime / "python.exe").write_bytes(b"py")
            (runtime / "python313._pth").write_text("python313.zip\n", encoding="utf-8")

            # Works from both initial app/ and previously updated app/.releases/<id>/.
            self.assertEqual(app_updater.find_portable_launcher(app_dir / "app_updater.py"), launcher.resolve())
            self.assertEqual(app_updater.find_portable_launcher(nested / "app_updater.py"), launcher.resolve())

            # Build an outer update zip containing program.zip with a brand-new extra module.
            inner_buf = BytesIO()
            with ZipFile(inner_buf, "w") as inner:
                inner.writestr("app_runtime.py", "APP_VERSION = '1.4.0'\n")
                inner.writestr("brand_new_module.py", "LABEL = 'v1.4.0-ok'\n")
                inner.writestr("sync_qt.py", "import brand_new_module\nprint(brand_new_module.LABEL)\n")
            update_zip = Path(tmp) / "OneSync-1.4.0-Windows-x64-update.zip"
            with ZipFile(update_zip, "w") as outer:
                outer.writestr("一键同步-Windows-x64-程序更新/program.zip", inner_buf.getvalue())
                outer.writestr("一键同步-Windows-x64-程序更新/先看这里.txt", "notes")

            for digest in ("", "invalid", "0" * 64):
                with self.subTest(digest=digest), self.assertRaisesRegex(ValueError, "SHA-256"):
                    app_updater.apply_windows_portable_update(update_zip, launcher, expected_sha256=digest)
                self.assertEqual((app_dir / "sync_qt.py").read_text(encoding="utf-8"), "print('v1')\n")
            digest = hashlib.sha256(update_zip.read_bytes()).hexdigest()
            app_updater.apply_windows_portable_update(update_zip, launcher, expected_sha256=digest)
            output = subprocess.check_output([sys.executable, "-B", str(app_dir / "sync_qt.py")], text=True)
            self.assertEqual(output.strip(), "v1.4.0-ok")

    def test_body_checksums_parse_binary_star_and_markdown_backticks(self):
        sha1 = "1" * 64
        sha2 = "2" * 64
        body = (
            f"{sha1} *OneSync-1.5.0-macOS-arm64.zip\n"
            f"`{sha2}`  `OneSync-1.5.0-Windows-x64-update.zip`\n"
        )
        parsed = app_updater._body_checksums(body)
        self.assertEqual(parsed["OneSync-1.5.0-macOS-arm64.zip"], sha1)
        self.assertEqual(parsed["OneSync-1.5.0-Windows-x64-update.zip"], sha2)

    def test_portable_update_supports_future_python_pth_and_isolates_removed_app_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "一键同步-Windows-x64"
            app_dir, runtime = root / "app", root / "runtime"
            app_dir.mkdir(parents=True)
            runtime.mkdir(parents=True)
            launcher = root / "一键同步.exe"
            launcher.write_bytes(b"exe")
            (app_dir / "sync_qt.py").write_text("print('old')\n", encoding="utf-8")
            (app_dir / "stale_removed.py").write_text("STALE = True\n", encoding="utf-8")
            (runtime / "python.exe").write_bytes(b"py")
            (runtime / "python314._pth").write_text("python314.zip\n", encoding="utf-8")

            self.assertEqual(app_updater.find_portable_launcher(app_dir / "sync_qt.py"), launcher.resolve())

            inner_buf = BytesIO()
            with ZipFile(inner_buf, "w") as inner:
                inner.writestr("app_runtime.py", "APP_VERSION = '1.5.0'\n")
                inner.writestr(
                    "sync_qt.py",
                    "try:\n    import stale_removed\n    print('leaked')\nexcept ModuleNotFoundError:\n    print('isolated')\n",
                )
            update_zip = Path(tmp) / "update.zip"
            with ZipFile(update_zip, "w") as outer:
                outer.writestr("pkg/program.zip", inner_buf.getvalue())
            digest = hashlib.sha256(update_zip.read_bytes()).hexdigest()
            app_updater.apply_windows_portable_update(update_zip, launcher, expected_sha256=digest)
            output = subprocess.check_output([sys.executable, "-B", str(app_dir / "sync_qt.py")], text=True)
            self.assertEqual(output.strip(), "isolated")

    def test_fetch_latest_release_falls_back_to_web_on_api_rate_limit(self):
        from urllib.error import HTTPError

        sha_win = "c" * 64
        sha_mac = "d" * 64
        tag_html = (
            '<html><body>'
            '<relative-time datetime="2026-12-09T05:39:18Z"></relative-time>'
            '<div class="markdown-body my-3">'
            '<h2>OneSync v1.8.0</h2>'
            '<p>修复问题并优化关于页。</p>'
            '<h3>附件说明</h3><p>table</p>'
            f'<pre>{sha_mac}  OneSync-1.8.0-macOS-arm64.zip</pre>'
            '</div></body></html>'
        ).encode("utf-8")
        assets_html = (
            '<ul>'
            f'<li><a href="/WTYJ/OneSync/releases/download/v1.8.0/OneSync-1.8.0-Windows-x64-update.zip">win</a>'
            f'<span>sha256:{sha_win}</span></li>'
            '<li><a href="/WTYJ/OneSync/releases/download/v1.8.0/OneSync-1.8.0-macOS-arm64.zip">mac</a></li>'
            '</ul>'
        ).encode("utf-8")

        def fake_urlopen(req, timeout=15.0, context=None):
            url = req.full_url
            if url.startswith("https://api.github.com/"):
                raise HTTPError(url, 403, "rate limit exceeded", {}, None)
            if url.endswith("/releases/latest"):
                return _FakeResponse(
                    b'{"tag_name":"v1.8.0"}',
                    url="https://github.com/WTYJ/OneSync/releases/tag/v1.8.0",
                )
            if "/releases/tag/" in url:
                return _FakeResponse(tag_html, url=url)
            if "/releases/expanded_assets/" in url:
                return _FakeResponse(assets_html, url=url)
            raise AssertionError(f"unexpected url: {url}")

        with mock.patch.object(app_updater, "urlopen", side_effect=fake_urlopen):
            release = app_updater.fetch_latest_release("WTYJ/OneSync")
        self.assertEqual(release.version, "1.8.0")
        self.assertEqual(release.published_at, "2026-12-09")
        self.assertIn("修复问题并优化关于页", release.notes)
        self.assertNotIn("OneSync v1.8.0", release.notes)
        self.assertNotIn("附件说明", release.notes)
        by_name = {a.name: a for a in release.assets}
        self.assertEqual(by_name["OneSync-1.8.0-Windows-x64-update.zip"].sha256, sha_win)
        self.assertEqual(by_name["OneSync-1.8.0-macOS-arm64.zip"].sha256, sha_mac)
        asset, mode = app_updater.select_asset(release, platform_name="win32", portable=True, machine="AMD64")
        self.assertEqual((asset.name, mode), ("OneSync-1.8.0-Windows-x64-update.zip", "windows_portable_update"))


if __name__ == "__main__":
    unittest.main()
