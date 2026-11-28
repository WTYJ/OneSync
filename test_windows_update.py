import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from zipfile import ZipFile

from apply_windows_update import APP_FILES, ENTRY_NAME, LAUNCHER_NAME, LEGACY_LAUNCHER_NAME, apply_update


class WindowsPortableUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "原来的测试版"
        self.root.mkdir()
        self.payload = self.root.parent / "program.zip"
        with ZipFile(self.payload, "w") as archive:
            for name in APP_FILES:
                source = ""
                if name == ENTRY_NAME:
                    source = "import qt_diff\nprint(qt_diff.VERSION)\n"
                elif name == "qt_diff.py":
                    source = "VERSION = 'updated'\n"
                archive.writestr(name, source)

    def portable_install(self, launcher_name=LAUNCHER_NAME):
        launcher = self.root / launcher_name
        launcher.write_text("original launcher")
        app = self.root / "app"
        app.mkdir()
        (app / ENTRY_NAME).write_text("print('old')\n")
        (app / "qt_diff.py").write_text("VERSION = 'old'\n")
        (app / "my-note.txt").write_text("keep")
        runtime = self.root / "runtime"
        runtime.mkdir()
        (runtime / "python.exe").write_bytes(b"runtime")
        (runtime / "python313._pth").write_text("unchanged")
        return launcher, app, runtime

    def test_rejects_old_exe_and_leaves_contents_in_place(self):
        old_exe = self.root / "一键同步.exe"
        old_exe.write_bytes(b"original exe")
        notes = self.root / "使用说明.md"
        notes.write_text("original notes")

        with self.assertRaisesRegex(ValueError, "完整免安装测试包"):
            apply_update(old_exe, self.payload)

        self.assertEqual(set(self.root.iterdir()), {old_exe, notes})
        self.assertEqual(old_exe.read_bytes(), b"original exe")
        self.assertEqual(notes.read_text(), "original notes")

    def test_original_entry_loads_updated_modules_and_preserves_runtime(self):
        launcher, app, runtime = self.portable_install()

        apply_update(launcher, self.payload)
        apply_update(launcher, self.payload)

        output = subprocess.check_output([sys.executable, "-B", str(app / ENTRY_NAME)], text=True)
        self.assertEqual(output.strip(), "updated")
        self.assertEqual(launcher.read_text(), "original launcher")
        self.assertEqual((runtime / "python.exe").read_bytes(), b"runtime")
        self.assertEqual((app / "my-note.txt").read_text(), "keep")
        self.assertEqual(len(list((app / ".releases").iterdir())), 1)

    def test_legacy_portable_command_still_accepts_updates(self):
        launcher, app, _ = self.portable_install(LEGACY_LAUNCHER_NAME)

        apply_update(launcher, self.payload)

        output = subprocess.check_output([sys.executable, "-B", str(app / ENTRY_NAME)], text=True)
        self.assertEqual(output.strip(), "updated")
        self.assertEqual(launcher.read_text(), "original launcher")

    def test_failure_to_activate_leaves_the_old_entry_usable(self):
        launcher, app, _ = self.portable_install()

        with mock.patch("apply_windows_update.os.replace", side_effect=OSError("locked")):
            with self.assertRaisesRegex(OSError, "locked"):
                apply_update(launcher, self.payload)

        self.assertEqual((app / ENTRY_NAME).read_text(), "print('old')\n")
        apply_update(launcher, self.payload)
        output = subprocess.check_output([sys.executable, "-B", str(app / ENTRY_NAME)], text=True)
        self.assertEqual(output.strip(), "updated")
