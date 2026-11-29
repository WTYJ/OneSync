"""Assemble the offline Windows x64 test bundle from official binary archives."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

from app_runtime import APP_NAME, APP_VERSION
from apply_windows_update import APP_FILES, LAUNCHER_NAME, SUPPORTED_LAUNCHERS


PACK_DIRECTORY = "一键同步-Windows-x64"
UPDATE_DIRECTORY = "一键同步-Windows-x64-程序更新"
BUILD_KIT_DIRECTORY = "一键同步-Windows构建包"
PORTABLE_ZIP = "一键同步-Windows-x64-免安装测试包.zip"
UPDATE_ZIP = "一键同步-Windows-x64-程序更新包.zip"
BUILD_KIT_ZIP = "一键同步-Windows构建包.zip"
BUILD_KIT_EXTRAS = (
    "AGENTS.md",
    "build-windows.bat",
    "build_app.py",
    "start-windows.bat",
    "requirements-build.txt",
    "requirements-qt.txt",
)
ASSETS = (
    (
        "python-3.13.17-embed-amd64.zip",
        "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip",
        "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38",
    ),
    (
        "pyside6_essentials-6.12.0-cp310-abi3-win_amd64.whl",
        "https://files.pythonhosted.org/packages/03/61/9a7e32a37b224f68506785bfb0f288d516098ec71681782d72b695a6c95d/pyside6_essentials-6.12.0-cp310-abi3-win_amd64.whl",
        "c9a95102aa23c1f86516a30d5a9be37552d324eee7e567eb7508973f1218cb42",
    ),
    (
        "shiboken6-6.12.0-cp310-abi3-win_amd64.whl",
        "https://files.pythonhosted.org/packages/2a/b6/bee97e7a2edeab72aafabb46ee5adc939790a638d107860b4cad7a20e407/shiboken6-6.12.0-cp310-abi3-win_amd64.whl",
        "a1906cb8116869178c64b6bab52623bbc8b4ceed7b30bfc3c9aa0f6e67f6438e",
    ),
    (
        "LGPL-3.0.txt",
        "https://www.gnu.org/licenses/lgpl-3.0.txt",
        "e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118",
    ),
    (
        "GPL-3.0.txt",
        "https://www.gnu.org/licenses/gpl-3.0.txt",
        "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986",
    ),
)
QT_MODULES = {
    "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "pyside6.abi3.dll",
    "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd",
}
INSTRUCTIONS = f"""{APP_NAME} {APP_VERSION} · Windows x64 免安装测试包

把整个 ZIP 解压到 Windows 本机的新文件夹，打开解压得到的「一键同步-Windows-x64」文件夹，再双击顶层的「一键同步.exe」。
保持 app、runtime 和一键同步.exe 在同一目录中。启动不需要联网或安装 Python。
本包适用于 Intel 或 AMD 64 位 Windows。运行日志和旧版本位于 %LOCALAPPDATA%\\一键同步。

如需使用模拟文件测试，在解压目录打开 PowerShell，运行：
  & '.\\一键同步.exe' --preview

如果双击后没有打开窗口，在同一目录打开 PowerShell 查看启动输出：
  $env:ONESYNC_PORTABLE = '1'
  & '.\\runtime\\python.exe' -B '.\\app\\sync_qt.py' --preview

以后如果收到小的程序更新包，解压到单独的文件夹，双击「更新一键同步.cmd」，在弹窗中选择平时打开软件的文件。
"""
UPDATE_MESSAGES = {
    "title": "更新一键同步",
    "prompt": "选择已有免安装版的「一键同步.exe」或「启动一键同步.cmd」",
    "launchers": SUPPORTED_LAUNCHERS,
    "unsupported": "这个位置没有完整的免安装版，未写入任何文件。"
                   "请使用完整免安装测试包，在新文件夹解压后双击顶层的一键同步.exe。",
}
UPDATE_POWERSHELL = (
    "$ErrorActionPreference = 'Stop'; "
    "Add-Type -AssemblyName System.Windows.Forms; "
    "$ui = Get-Content -LiteralPath (Join-Path $env:ONESYNC_UPDATE_ROOT 'messages.json') -Raw -Encoding UTF8 | ConvertFrom-Json; "
    "$picker = New-Object System.Windows.Forms.OpenFileDialog; "
    "$picker.Title = $ui.prompt; "
    "$picker.Filter = 'Application launcher (*.cmd;*.exe)|*.cmd;*.exe'; "
    "$picker.InitialDirectory = [IO.Path]::GetFullPath((Join-Path $env:ONESYNC_UPDATE_ROOT '..')); "
    "if ($picker.ShowDialog() -ne 'OK') { exit 0 }; "
    "$root = [IO.Path]::GetDirectoryName($picker.FileName); "
    "$python = Join-Path $root 'runtime\\python.exe'; "
    "if ($ui.launchers -notcontains $picker.SafeFileName -or !(Test-Path -LiteralPath $python -PathType Leaf) "
    "-or !(Test-Path -Path (Join-Path $root 'runtime\\python*._pth') -PathType Leaf) "
    "-or !(Test-Path -LiteralPath (Join-Path $root 'app\\sync_qt.py') -PathType Leaf)) "
    "{ [void][System.Windows.Forms.MessageBox]::Show($ui.unsupported, $ui.title); exit 0 }; "
    "& $python -B (Join-Path $env:ONESYNC_UPDATE_ROOT 'apply_windows_update.py') $picker.FileName; "
    "exit $LASTEXITCODE"
)
UPDATE_LAUNCHER = (
    '@echo off\nsetlocal DisableDelayedExpansion\nset "ONESYNC_UPDATE_ROOT=%~dp0"\n'
    f'powershell.exe -NoLogo -NoProfile -STA -Command "{UPDATE_POWERSHELL}"\n'
    'if errorlevel 1 pause\n'
)
UPDATE_INSTRUCTIONS = f"""将已有的 Windows x64 免安装版更新为 {APP_VERSION}

1. 关闭正在运行的一键同步。
2. 把本 ZIP 解压到单独的文件夹，双击「更新一键同步.cmd」。
3. 在弹窗中选中免安装版里原来使用的「一键同步.exe」或「启动一键同步.cmd」。看到「更新完成」后，从原来的启动文件打开软件。

启动文件旁需要有 app 和 runtime 文件夹。如果没有，请使用完整免安装测试包，在新文件夹解压后双击顶层的「一键同步.exe」。
"""
LAUNCHER_MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security><requestedPrivileges>
      <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
    </requestedPrivileges></security>
  </trustInfo>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
    </windowsSettings>
  </application>
</assembly>
"""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _runtime_asset(cache: Path, filename: str, url: str, checksum: str) -> Path:
    asset = cache / filename
    if asset.is_file() and _sha256(asset) == checksum:
        return asset
    print(f"准备 Windows 运行组件 · {filename}", flush=True)
    with TemporaryDirectory(prefix="download-", dir=cache) as temporary:
        pending = Path(temporary) / filename
        with urlopen(url, timeout=60) as source, pending.open("wb") as output:
            shutil.copyfileobj(source, output)
        if _sha256(pending) != checksum:
            raise ValueError(f"下载的文件不完整或校验失败 · {filename}")
        pending.replace(asset)
    return asset


def _runtime_member(name: str) -> bool:
    item = PurePosixPath(name)
    package, *parts = item.parts
    if package.endswith(".dist-info"):
        return item.name == "METADATA" or "licenses" in parts
    if package == "shiboken6":
        return len(parts) == 1 and item.suffix in {".py", ".pyd", ".dll"}
    if package != "PySide6":
        return False
    if len(parts) == 1:
        runtime_dll = item.suffix == ".dll" and item.name.startswith(("msvcp", "vcruntime", "concrt"))
        return item.name in QT_MODULES or item.suffix == ".py" or runtime_dll
    if parts[:1] == ["support"]:
        return item.suffix == ".py"
    return tuple(parts[:2]) in {("plugins", "platforms"), ("plugins", "styles")} and item.suffix == ".dll"


def _add_runtime(archive: ZipFile, root: PurePosixPath, sources) -> None:
    python, qt, shiboken, *licenses = sources
    runtime = root / "runtime"
    with ZipFile(python) as embedded:
        for member in embedded.infolist():
            if not member.is_dir() and member.filename != "python313._pth":
                archive.writestr(str(runtime / member.filename), embedded.read(member))
    archive.writestr(str(runtime / "python313._pth"), "python313.zip\n.\nLib\\site-packages\n..\\app\n")
    archive.writestr(str(runtime / "qt.conf"), "[Paths]\nPrefix = Lib/site-packages/PySide6\nPlugins = plugins\n")
    packages = runtime / "Lib" / "site-packages"
    for source in (qt, shiboken):
        with ZipFile(source) as wheel:
            for member in wheel.infolist():
                if not member.is_dir() and _runtime_member(member.filename):
                    archive.writestr(str(packages / member.filename), wheel.read(member))
    notice = "\n".join((
        "CPython 3.13.17 · Python Software Foundation · runtime/LICENSE.txt",
        "PySide6-Essentials and Shiboken6 6.12.0 · The Qt Company · LGPLv3 / GPLv2 / GPLv3",
        "Qt for Python source: https://code.qt.io/cgit/pyside/pyside-setup.git/",
        "Qt source: https://download.qt.io/official_releases/qt/6.12/6.12.0/submodules/",
        "The GNU LGPL v3 and GPL v3 license texts are in the licenses folder.",
        "The Microsoft runtime DLLs kept from the upstream wheels are listed in their original packages.",
    ))
    archive.writestr(str(root / "THIRD_PARTY.txt"), notice + "\n")
    for license_file in licenses:
        archive.write(license_file, str(root / "licenses" / license_file.name))


def _windows_version_info() -> bytes:
    def block(key, value=b"", children=(), *, text=False):
        # Version strings count UTF-16 code units. Binary values count bytes.
        value_length = len(value) // 2 if text else len(value)
        data = struct.pack("<HHH", 0, value_length, int(text)) + (key + "\0").encode("utf-16le")
        for part in (value, *children):
            data += bytes(-len(data) % 4) + part
        return struct.pack("<H", len(data)) + data[2:]

    major, minor, patch = map(int, APP_VERSION.split("."))
    version_ms, version_ls = (major << 16) | minor, patch << 16
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, version_ms, version_ls,
                        version_ms, version_ls, 0x3F, 0, 0x40004, 1, 0, 0, 0)
    fields = {
        "FileDescription": APP_NAME,
        "FileVersion": APP_VERSION,
        "OriginalFilename": LAUNCHER_NAME,
        "ProductName": APP_NAME,
        "ProductVersion": APP_VERSION,
    }
    language, code_page = 0x0409, 1200
    strings = tuple(block(key, (value + "\0").encode("utf-16le"), text=True) for key, value in fields.items())
    table = block(f"{language:04X}{code_page:04X}", children=strings, text=True)
    string_info = block("StringFileInfo", children=(table,), text=True)
    translation = block("Translation", struct.pack("<HH", language, code_page))
    var_info = block("VarFileInfo", children=(translation,), text=True)
    return block("VS_VERSION_INFO", fixed, (string_info, var_info))


def _windows_resources(icon: Path) -> bytes:
    def record(resource_type, resource_id, data, language=0):
        # A numeric identifier is encoded as 0xFFFF followed by a WORD.
        header = struct.pack("<IIHHHHIHHII", len(data), 32, 0xFFFF, resource_type,
                             0xFFFF, resource_id, 0, 0, language, 0, 0)
        return header + data + bytes(-len(data) % 4)

    # The PE linker accepts a .res stream, starting with an empty resource header.
    ico = icon.read_bytes()
    count, = struct.unpack_from("<H", ico, 4)
    group = bytearray(ico[:6])
    resources = [record(0, 0, b"")]
    for index in range(count):
        entry = ico[6 + index * 16:6 + (index + 1) * 16]
        size, offset = struct.unpack_from("<II", entry, 8)
        icon_id = index + 1
        resources.append(record(3, icon_id, ico[offset:offset + size]))
        group.extend(entry[:12] + struct.pack("<H", icon_id))
    resources.append(record(14, 1, group))
    resources.append(record(16, 1, _windows_version_info(), language=0x0409))
    resources.append(record(24, 1, LAUNCHER_MANIFEST.encode("utf-8")))
    return b"".join(resources)


def _build_launcher(project: Path, work: Path, cache: Path) -> Path:
    from build_app import create_icon

    machine = platform.machine().lower()
    host_arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(machine, machine)
    system = platform.system().lower()
    host_system = "macos" if system == "darwin" else system
    zig_name = "zig.exe" if os.name == "nt" else "zig"
    bundled = cache.glob(f"toolchain/zig-{host_arch}-{host_system}-*/{zig_name}")
    zig = shutil.which("zig") or max(bundled, key=lambda path: path.stat().st_mtime, default=None)
    if zig is None:
        raise SystemExit("需要在打包电脑上安装 Zig，并让 zig 命令可用，才能生成 Windows 启动程序。")
    zig = os.fspath(zig)
    env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(cache / "zig-cache"), ZIG_LOCAL_CACHE_DIR=str(work / "zig-cache"))
    create_icon(work, mac=False)
    (work / "launcher.res").write_bytes(_windows_resources(work / "app.ico"))
    output = work / LAUNCHER_NAME
    subprocess.run([zig, "cc", "-target", "x86_64-windows-gnu", "-Os", "-s", "-municode", "-Wl,--subsystem,windows",
                    str(project / "windows_launcher.c"), "launcher.res", "-luser32", "-o", str(output)],
                   cwd=work, env=env, check=True)
    return output


def _add_update(archive: ZipFile, project: Path) -> None:
    root = PurePosixPath(UPDATE_DIRECTORY)
    payload = BytesIO()
    with ZipFile(payload, "w", ZIP_DEFLATED) as program:
        for name in APP_FILES:
            program.write(project / name, name)
    archive.writestr(str(root / "program.zip"), payload.getvalue())
    archive.write(project / "apply_windows_update.py", str(root / "apply_windows_update.py"))
    archive.writestr(str(root / "messages.json"), json.dumps(UPDATE_MESSAGES, ensure_ascii=False))
    archive.writestr(str(root / "更新一键同步.cmd"), UPDATE_LAUNCHER.replace("\n", "\r\n"))
    archive.writestr(str(root / "先看这里.txt"), UPDATE_INSTRUCTIONS.replace("\n", "\r\n").encode("utf-8-sig"))


def _add_build_kit(archive: ZipFile, project: Path) -> None:
    root = PurePosixPath(BUILD_KIT_DIRECTORY)
    kit_instructions = f"""{APP_NAME} {APP_VERSION} · Windows 构建包

1. 把这个 ZIP 解压到 Windows 电脑上的本机文件夹。
2. 安装适用于该电脑的 Python 3.10 或更新版本。
   官方安装页 https://www.python.org/downloads/windows/
3. 保持联网，双击解压后的 build-windows.bat。
4. 等窗口提示 Build complete，再打开 dist 中的 一键同步.exe。

构建依赖安装到解压目录的 .venv。exe 内含运行环境，可单独复制。
打包版的运行日志和旧版本位于 %LOCALAPPDATA%\\一键同步。
重新构建前请先关闭正在运行的旧版 exe。
这个 ZIP 内的源码对应打包时的项目版本。
"""
    for extra in BUILD_KIT_EXTRAS:
        archive.write(project / extra, str(root / extra))
    for source in APP_FILES:
        archive.write(project / source, str(root / source))
    archive.writestr(str(root / "使用说明.txt"), kit_instructions.replace("\n", "\r\n").encode("utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--app-only", action="store_true", help="仅生成用于现有免安装版的小更新包")
    mode.add_argument("--build-kit", action="store_true", help="生成用于在 Windows 本机自构建单文件 exe 的源码构建包")
    options = parser.parse_args()
    project = Path(__file__).resolve().parent
    dist = project / "dist"
    dist.mkdir(exist_ok=True)
    root = PurePosixPath(PACK_DIRECTORY)
    sources = ()
    cache = dist / ".windows-portable-cache"
    if not options.app_only and not options.build_kit:
        cache.mkdir(exist_ok=True)
        sources = tuple(_runtime_asset(cache, *asset) for asset in ASSETS)
    if options.app_only:
        destination = dist / UPDATE_ZIP
    elif options.build_kit:
        destination = dist / BUILD_KIT_ZIP
    else:
        destination = dist / PORTABLE_ZIP
    with TemporaryDirectory(prefix=".windows-portable-", dir=dist) as temporary:
        work = Path(temporary)
        staged = work / destination.name
        launcher = None if (options.app_only or options.build_kit) else _build_launcher(project, work, cache)
        with ZipFile(staged, "w", ZIP_DEFLATED) as archive:
            if options.app_only:
                _add_update(archive, project)
            elif options.build_kit:
                _add_build_kit(archive, project)
            else:
                for source in APP_FILES:
                    archive.write(project / source, str(root / "app" / source))
                archive.write(launcher, str(root / LAUNCHER_NAME))
                archive.writestr(str(root / "使用说明.txt"), INSTRUCTIONS.replace("\n", "\r\n").encode("utf-8-sig"))
                _add_runtime(archive, root, sources)
        with ZipFile(staged) as archive:
            if broken := archive.testzip():
                raise OSError(f"ZIP 校验失败 · {broken}")
        staged.replace(destination)
    print(f"打包完成 · {destination}")


if __name__ == "__main__":
    main()
