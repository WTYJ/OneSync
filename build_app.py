"""Build the desktop application for the operating system running this script."""

import os
from pathlib import Path
import plistlib
import subprocess
import sys
from tempfile import TemporaryDirectory

from app_runtime import APP_NAME, APP_VERSION


def create_icon(work, mac):
    # Rendering the icon does not need an open desktop session.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication

    from qt_style import app_icon_pixmap

    application = QGuiApplication(["one-sync-icon"])
    if mac:
        iconset = work / "app.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            for scale, suffix in ((1.0, ""), (2.0, "@2x")):
                target = iconset / f"icon_{size}x{size}{suffix}.png"
                if not app_icon_pixmap(size, scale).save(str(target)):
                    raise OSError(f"无法生成图标 {target.name}")
        output = work / "app.icns"
        subprocess.run(["/usr/bin/iconutil", "-c", "icns", str(iconset), "-o", str(output)], check=True)
    else:
        output = work / "app.ico"
        if not app_icon_pixmap(256).save(str(output), "ICO"):
            raise OSError(f"无法生成图标 {output.name}")
    application.quit()
    return str(output)


def create_windows_version_file(work):
    major, minor, patch = map(int, APP_VERSION.split("."))
    numbers = (major, minor, patch, 0)
    output = work / "version_info.txt"
    output.write_text(f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, OS=0x40004, fileType=0x1),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('FileDescription', {APP_NAME!r}),
            StringStruct('FileVersion', {APP_VERSION!r}),
            StringStruct('ProductName', {APP_NAME!r}),
            StringStruct('ProductVersion', {APP_VERSION!r}),
        ])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])]),
    ],
)
""", encoding="utf-8")
    return str(output)


def set_macos_bundle_version(bundle):
    path = bundle / "Contents" / "Info.plist"
    with path.open("rb") as source:
        metadata = plistlib.load(source)
    metadata["CFBundleShortVersionString"] = APP_VERSION
    metadata["CFBundleVersion"] = APP_VERSION
    with path.open("wb") as output:
        plistlib.dump(metadata, output)
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(bundle)], check=True)


def main():
    mac = sys.platform == "darwin"
    if not mac and sys.platform != "win32":
        raise SystemExit("请在目标系统（Windows 或 macOS）上运行此脚本。")

    project = Path(__file__).resolve().parent
    output = project / "dist"
    output.mkdir(exist_ok=True)
    suffix = ".app" if mac else ".exe"
    destination = output / (APP_NAME + suffix)

    with TemporaryDirectory(prefix=".build-", dir=output) as work_path:
        work = Path(work_path)
        staging = work / "output"
        arguments = [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed",
            "--onedir" if mac else "--onefile", "--name", APP_NAME,
            "--distpath", str(staging), "--workpath", str(work / "build"),
            "--specpath", str(work), "--icon", create_icon(work, mac),
        ]
        if mac:
            arguments.extend(["--osx-bundle-identifier", "local.onesync.desktop"])
        else:
            arguments.extend(["--version-file", create_windows_version_file(work)])
        subprocess.run([*arguments, str(project / "sync_qt.py")], cwd=project, check=True)

        package = staging / destination.name
        if mac:
            set_macos_bundle_version(package)
        previous = work / destination.name
        if destination.exists():
            destination.rename(previous)
        try:
            package.rename(destination)
        except OSError:
            if previous.exists():
                previous.rename(destination)
            raise

    print(f"打包完成 · {destination}")


if __name__ == "__main__":
    main()
