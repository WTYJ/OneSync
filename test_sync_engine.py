import ctypes
import errno
import hashlib
import os
import shutil
import stat
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import mock

import sync_engine
from scan_progress import ScanCancelled, ScanControl, SyncControl
from sync_engine import Action, Outcome, apply_sync, check_disk_space, scan


BASE_TIME_NS = 1_700_000_000_000_000_000
TEN_SECONDS_NS = 10_000_000_000


class SyncEngineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.left = self.workspace / "computer"
        self.right = self.workspace / "drive"
        self.backup = self.workspace / "backups"
        self.left.mkdir()
        self.right.mkdir()

    def write_file(self, root, relative_path, content, modified_ns=BASE_TIME_NS):
        path = root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        os.utime(path, ns=(modified_ns, modified_ns))
        return path

    def test_rescan_detects_changed_bytes_with_unchanged_size_and_time(self):
        left = self.write_file(self.left, "same.txt", b"first")
        self.write_file(
            self.right, "same.txt", b"first", BASE_TIME_NS - TEN_SECONDS_NS
        )

        first_scan = scan(self.left, self.right)
        self.assertEqual(first_scan.identical_count, 1)
        self.assertFalse(first_scan.differences)

        before = left.stat()
        self.write_file(self.left, "same.txt", b"other", before.st_mtime_ns)
        self.assertEqual(left.stat().st_size, before.st_size)
        self.assertEqual(left.stat().st_mtime_ns, before.st_mtime_ns)

        second_scan = scan(self.left, self.right)
        difference, = second_scan.differences
        self.assertEqual(second_scan.identical_count, 0)
        self.assertEqual(difference.left.size, difference.right.size)
        self.assertEqual(difference.left.modified_ns, before.st_mtime_ns)
        self.assertEqual(difference.suggested, Action.LEFT_TO_RIGHT)
        self.assertTrue(difference.reason)

    def test_scan_pauses_inside_a_file_and_resumes_the_same_plan(self):
        self.write_file(self.left, "large.bin", b"A" * (sync_engine._BLOCK_SIZE * 3))
        self.write_file(self.right, "large.bin", b"B" * (sync_engine._BLOCK_SIZE * 3))
        expected = scan(self.left, self.right)
        control = ScanControl()
        paused_at_chunk = Event()
        read_bytes = control.read_bytes

        def pause_after_first_chunk(size):
            read_bytes(size)
            if not paused_at_chunk.is_set():
                control.pause()
                paused_at_chunk.set()

        with mock.patch.object(control, "read_bytes", side_effect=pause_after_first_chunk):
            with ThreadPoolExecutor(max_workers=1) as pool:
                job = pool.submit(scan, self.left, self.right, control=control)
                try:
                    self.assertTrue(paused_at_chunk.wait(5))
                    deadline = monotonic() + 5
                    while control.snapshot().pause_state != "paused" and monotonic() < deadline:
                        sleep(0.005)
                    paused = control.snapshot()
                    self.assertEqual(paused.pause_state, "paused")
                    self.assertEqual((paused.phase, paused.done, paused.total), ("hashing", 0, 2))
                    self.assertGreater(paused.fraction, 0)
                    self.assertLess(paused.fraction, 1)
                    self.assertEqual(control.snapshot(), paused)
                    self.assertFalse(job.done())
                finally:
                    control.resume()
                self.assertEqual(job.result(timeout=5), expected)

        self.assertEqual(control.snapshot().fraction, 1)

    def test_scan_cancellation_releases_paused_worker(self):
        self.write_file(self.left, "copy.txt", b"unchanged")
        control = ScanControl()
        control.pause()
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(scan, self.left, self.right, control=control)
            control.cancel()
            with self.assertRaises(ScanCancelled):
                job.result(timeout=5)
        self.assertEqual((self.left / "copy.txt").read_bytes(), b"unchanged")
        self.assertFalse(list(self.right.iterdir()))

    def test_scan_time_estimate_excludes_paused_time(self):
        with mock.patch("scan_progress.monotonic", return_value=10) as clock:
            control = ScanControl()
            control.found_file(1024 * 1024)
            control.start_hashing(1)
            control.read_bytes(512 * 1024)
            clock.return_value = 12
            before = control.snapshot()
            self.assertGreater(before.remaining_seconds, 0)
            control.pause()
            clock.return_value = 1212
            self.assertEqual(control.snapshot().remaining_seconds, before.remaining_seconds)
            control.resume()
            self.assertEqual(control.snapshot(), before)

    def test_windows_scan_uses_one_path_check_with_native_read_handle(self):
        payload = b"line\r\n\x00\x1a" * 128
        path = self.write_file(self.left, "binary.dat", payload)
        expected = sync_engine._signature(path.lstat())
        lstat = Path.lstat
        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        windows_os.O_NOFOLLOW = 0
        binary_read = os.O_RDONLY | getattr(os, "O_BINARY", 0)

        for direct, calls in ((True, 1), (False, 2)):
            with self.subTest(direct=direct):
                reader = sync_engine._ScanReader(ScanControl())
                def open_file(file, sequential):
                    return os.open(file, binary_read) if direct else None

                with (mock.patch.object(sync_engine, "os", windows_os),
                      mock.patch.object(Path, "lstat", autospec=True, side_effect=lstat) as path_stat,
                      mock.patch.object(sync_engine, "_open_windows_scan_file", side_effect=open_file) as open_native):
                    digest = sync_engine._read_file(path, expected, reader=reader)

                self.assertEqual(digest, hashlib.sha256(payload).digest())
                self.assertEqual(reader.windows_direct, direct)
                open_native.assert_called_once_with(path, False)
                self.assertEqual(path_stat.call_count, calls)

    def test_windows_native_scan_rejects_a_reparse_handle_before_reading(self):
        path = self.write_file(self.left, "binary.dat", b"file data")
        expected = sync_engine._signature(path.lstat())
        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        windows_os.fstat = mock.Mock(return_value=SimpleNamespace(
            st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
        ))
        reader = sync_engine._ScanReader(ScanControl())
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))

        with (mock.patch.object(sync_engine, "os", windows_os),
              mock.patch.object(sync_engine, "_open_windows_scan_file", return_value=descriptor)):
            with self.assertRaisesRegex(OSError, "文件已更改"):
                sync_engine._read_file(path, expected, reader=reader)

        self.assertEqual(reader.bytes_read, 0)

    def test_windows_313_path_and_descriptor_times_allow_scan_copy_and_backup(self):
        self.write_file(self.left, "same.txt", b"identical")
        self.write_file(self.right, "same.txt", b"identical")
        modified = BASE_TIME_NS + TEN_SECONDS_NS
        self.write_file(self.left, "updated.txt", b"current", modified)
        self.write_file(self.right, "updated.txt", b"old")
        self.write_file(self.left, "left-only.txt", b"left", modified)
        self.write_file(self.right, "right-only.txt", b"right", modified)

        def windows_info(info, *, descriptor=False):
            birth = BASE_TIME_NS - TEN_SECONDS_NS
            return SimpleNamespace(
                st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino, st_size=info.st_size,
                st_mtime_ns=info.st_mtime_ns, st_birthtime_ns=birth,
                st_ctime_ns=info.st_mtime_ns + 100 if descriptor else birth,
                st_file_attributes=getattr(info, "st_file_attributes", 0),
            )

        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        windows_os.O_NOFOLLOW = 0
        windows_os.stat = lambda *args, **kwargs: windows_info(os.stat(*args, **kwargs))
        windows_os.fstat = lambda fd: windows_info(os.fstat(fd), descriptor=True)
        lstat = Path.lstat
        windows_set_time = sync_engine._set_windows_file_time

        def set_time(fd, stamp):
            if os.name == "nt":
                windows_set_time(fd, stamp)
            else:
                os.utime(fd, ns=(stamp, stamp))

        with (mock.patch.object(sync_engine, "os", windows_os),
              mock.patch.object(Path, "lstat", new=lambda path: windows_info(lstat(path))),
              mock.patch.object(sync_engine, "_pin_windows_directory"),
              mock.patch.object(sync_engine, "_set_windows_file_time", side_effect=set_time),
              mock.patch.object(sync_engine, "_open_windows_scan_file", side_effect=lambda path, _: os.open(
                  path, os.O_RDONLY | getattr(os, "O_BINARY", 0)))):
            plan = scan(self.left, self.right)
            self.assertFalse(plan.issues)
            self.assertEqual(plan.identical_count, 1)
            self.assertEqual(len(plan.differences), 3)
            result = apply_sync(plan, {entry.key: entry.suggested for entry in plan.differences}, self.backup)

        self.assertEqual((result.copied, result.backed_up, result.errors), (3, 1, ()))
        for folder, name, content in ((self.right, "left-only.txt", b"left"),
                                      (self.left, "right-only.txt", b"right"),
                                      (self.right, "updated.txt", b"current")):
            path = folder / name
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(path.stat().st_mtime_ns, modified)
        (backup,) = list(self.backup.glob("run-*/right/updated.txt"))
        self.assertEqual(backup.read_bytes(), b"old")

    def test_windows_path_and_handle_ids_can_disagree_for_the_same_file(self):
        left = self.write_file(self.left, "资料.txt", b"from folder 1", BASE_TIME_NS + TEN_SECONDS_NS)
        right = self.write_file(self.right, "资料.txt", b"old version")

        def handle_info(fd):
            info = os.fstat(fd)
            return SimpleNamespace(
                st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino ^ (1 << 64),
                st_size=info.st_size, st_mtime_ns=info.st_mtime_ns, st_ctime_ns=info.st_ctime_ns,
                st_birthtime_ns=getattr(info, "st_birthtime_ns", None),
                st_birthtime=getattr(info, "st_birthtime", None),
                st_file_attributes=getattr(info, "st_file_attributes", 0),
            )

        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        windows_os.O_NOFOLLOW = 0
        windows_os.fstat = handle_info
        with (mock.patch.object(sync_engine, "os", windows_os),
              mock.patch.object(sync_engine, "_pin_windows_directory"),
              mock.patch.object(sync_engine, "_set_windows_file_time"),
              mock.patch.object(sync_engine, "_open_windows_scan_file", side_effect=lambda path, _: os.open(
                  path, os.O_RDONLY | getattr(os, "O_BINARY", 0)))):
            plan = scan(self.left, self.right)
            self.assertFalse(plan.issues)
            (entry,) = plan.differences
            result = apply_sync(plan, {entry.key: entry.suggested}, self.backup)

        self.assertEqual((result.copied, result.backed_up, result.errors), (1, 1, ()))
        self.assertEqual(right.read_bytes(), left.read_bytes())
        self.assertEqual(next(self.backup.glob("run-*/right/资料.txt")).read_bytes(), b"old version")

    def test_windows_reopened_handle_must_match_before_it_reads(self):
        original = self.write_file(self.left, "file.txt", b"first")
        replacement = self.write_file(self.right, "file.txt", b"other")
        device, inode, size, modified, last_change = sync_engine._signature(original.lstat())
        expected = (device, inode ^ (1 << 63), size, modified, last_change)
        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        reader = sync_engine._ScanReader(ScanControl())

        opened_paths = iter((original, replacement))

        def open_file(path, sequential):
            return os.open(next(opened_paths), os.O_RDONLY | getattr(os, "O_BINARY", 0))

        with (mock.patch.object(sync_engine, "os", windows_os),
              mock.patch.object(sync_engine, "_open_windows_scan_file", side_effect=open_file)):
            with self.assertRaisesRegex(OSError, "Windows 无法确认"):
                sync_engine._read_file(original, expected, reader=reader)

        self.assertEqual(reader.bytes_read, 0)

    def test_partial_scan_reports_files_that_could_not_be_verified(self):
        self.write_file(self.left, "same.txt", b"same")
        self.write_file(self.right, "same.txt", b"same")
        self.write_file(self.left, "unreadable.txt", b"blocked")
        read_file = sync_engine._read_file

        def fail_one(path, *args, **kwargs):
            if path.name == "unreadable.txt":
                raise OSError("无法读取文件")
            return read_file(path, *args, **kwargs)

        with mock.patch.object(sync_engine, "_read_file", side_effect=fail_one):
            plan = scan(self.left, self.right)
        self.assertEqual(plan.unverified_files, 1)
        self.assertEqual(plan.identical_count, 1)
        self.assertFalse(plan.differences)
        self.assertEqual(len(plan.issues), 1)

    def test_scan_fails_instead_of_showing_a_plan_when_one_side_cannot_verify_any_file(self):
        self.write_file(self.left, "left.txt", b"left")
        self.write_file(self.right, "right.txt", b"right")
        read_file = sync_engine._read_file

        def fail_right(path, *args, **kwargs):
            if path.name == "right.txt":
                raise OSError("无法读取文件")
            return read_file(path, *args, **kwargs)

        with mock.patch.object(sync_engine, "_read_file", side_effect=fail_right):
            with self.assertRaisesRegex(OSError, "文件夹 ②.*均未通过读取校验"):
                scan(self.left, self.right)

    def test_close_modification_times_leave_the_direction_to_the_user(self):
        self.write_file(self.left, "close.txt", b"left")
        self.write_file(self.right, "close.txt", b"right", BASE_TIME_NS + 2_000_000_000)

        plan = scan(self.left, self.right)
        difference, = plan.differences
        self.assertEqual(difference.suggested, Action.SKIP)
        self.assertEqual(
            set(difference.allowed_actions),
            {Action.LEFT_TO_RIGHT, Action.RIGHT_TO_LEFT, Action.SKIP},
        )

    def test_one_plan_supports_both_directions_manual_override_and_skip(self):
        left_only = self.write_file(self.left, "nested/from-left.txt", b"left")
        right_only = self.write_file(self.right, "from-right.txt", b"right")
        older = self.write_file(self.left, "override.txt", b"chosen")
        newer = self.write_file(
            self.right, "override.txt", b"newer", BASE_TIME_NS + TEN_SECONDS_NS
        )
        skipped = self.write_file(self.right, "skip.txt", b"skip")

        plan = scan(self.left, self.right)
        differences = {item.relative_path: item for item in plan.differences}
        left_item = differences["nested/from-left.txt"]
        right_item = differences["from-right.txt"]
        conflict = differences["override.txt"]
        self.assertEqual(
            set(left_item.allowed_actions), {Action.LEFT_TO_RIGHT, Action.SKIP}
        )
        self.assertEqual(
            set(right_item.allowed_actions), {Action.RIGHT_TO_LEFT, Action.SKIP}
        )
        self.assertEqual(left_item.suggested, Action.LEFT_TO_RIGHT)
        self.assertEqual(right_item.suggested, Action.RIGHT_TO_LEFT)
        self.assertEqual(conflict.suggested, Action.RIGHT_TO_LEFT)
        self.assertFalse((self.right / "nested").exists())
        self.assertFalse((self.left / "from-right.txt").exists())
        self.assertEqual(newer.read_bytes(), b"newer")

        result = apply_sync(
            plan,
            {
                left_item.key: Action.LEFT_TO_RIGHT,
                right_item.key: Action.RIGHT_TO_LEFT,
                conflict.key: Action.LEFT_TO_RIGHT,
                differences["skip.txt"].key: Action.SKIP,
            },
            self.backup,
        )

        self.assertFalse(result.errors)
        self.assertEqual(result.copied, 3)
        self.assertEqual(result.backed_up, 1)
        outcomes = {item.key: item.outcome for item in result.files}
        self.assertEqual(outcomes[differences["skip.txt"].key], Outcome.SKIPPED)
        self.assertEqual(outcomes[conflict.key], Outcome.COPIED)
        self.assertEqual((self.right / "nested/from-left.txt").read_bytes(), b"left")
        self.assertEqual((self.left / "from-right.txt").read_bytes(), b"right")
        self.assertEqual(left_only.read_bytes(), b"left")
        self.assertEqual(right_only.read_bytes(), b"right")
        self.assertEqual(older.read_bytes(), b"chosen")
        self.assertEqual(newer.read_bytes(), b"chosen")
        self.assertEqual(skipped.read_bytes(), b"skip")
        self.assertFalse((self.left / "skip.txt").exists())

    def test_overwrite_keeps_older_versions_available_for_manual_restore(self):
        right = self.write_file(self.right, "nested/notes.txt", b"initial")
        initial_time = right.stat().st_mtime_ns
        expected_backup_times = {}

        updates = ((b"initial", b"second"), (b"second", b"third"))
        for version_number, (previous, contents) in enumerate(updates, start=1):
            with self.subTest(contents=contents):
                expected_backup_times[previous] = right.stat().st_mtime_ns
                left = self.write_file(
                    self.left,
                    "nested/notes.txt",
                    contents,
                    BASE_TIME_NS + version_number * TEN_SECONDS_NS,
                )
                plan = scan(self.left, self.right)
                difference, = plan.differences
                result = apply_sync(
                    plan, {difference.key: Action.LEFT_TO_RIGHT}, self.backup
                )

                self.assertFalse(result.errors)
                self.assertEqual(result.copied, 1)
                self.assertEqual(result.backed_up, 1)
                self.assertEqual(left.read_bytes(), contents)
                self.assertEqual(right.read_bytes(), contents)
                self.assertEqual(right.stat().st_mtime_ns, left.stat().st_mtime_ns)

        versions = {}
        for path in self.backup.rglob("*"):
            if path.is_file():
                contents = path.read_bytes()
                if contents in expected_backup_times:
                    versions[contents] = path
        self.assertEqual(set(versions), {b"initial", b"second"})
        self.assertNotEqual(versions[b"initial"].parent, versions[b"second"].parent)
        for contents, version in versions.items():
            self.assertEqual(
                version.stat().st_mtime_ns, expected_backup_times[contents]
            )

        shutil.copy2(versions[b"initial"], right)
        self.assertEqual(right.read_bytes(), b"initial")
        self.assertEqual(right.stat().st_mtime_ns, initial_time)
        self.assertEqual(left.read_bytes(), b"third")
        self.assertEqual(versions[b"initial"].read_bytes(), b"initial")

    def test_windows_stage_preserves_time_through_the_open_handle(self):
        name = "dated.txt"
        timestamp = BASE_TIME_NS + 12_345_600
        self.write_file(self.left, name, b"source data", timestamp)
        plan = scan(self.left, self.right)
        (entry,) = plan.differences
        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        windows_os.supports_fd = set()
        windows_os.utime = mock.Mock(side_effect=NotImplementedError("utime: follow_symlinks unavailable on this platform"))
        crt = SimpleNamespace(get_osfhandle=mock.Mock(return_value=321))
        set_time = mock.Mock(return_value=1)
        kernel = SimpleNamespace(SetFileTime=set_time)

        with (sync_engine._pinned_file(plan.left_root, plan._left_id, (name,)) as source,
              sync_engine._pinned_file(plan.right_root, plan._right_id, (name,)) as destination):
            with (mock.patch.object(sync_engine, "os", windows_os),
                  mock.patch.dict(sys.modules, {"msvcrt": crt}),
                  mock.patch.object(ctypes, "WinDLL", return_value=kernel, create=True)):
                sync_engine._staged_copy(source, entry.left, destination)

        self.assertEqual((self.right / name).read_bytes(), b"source data")
        windows_os.utime.assert_not_called()
        crt.get_osfhandle.assert_called_once()
        set_time.assert_called_once()
        handle, creation, access, modified = set_time.call_args.args
        self.assertEqual(handle, 321)
        self.assertIsNone(creation)
        self.assertIs(access, modified)
        file_time = modified._obj
        ticks = (file_time.dwHighDateTime << 32) | file_time.dwLowDateTime
        self.assertEqual(ticks, entry.left.modified_ns // 100 + 116_444_736_000_000_000)

    def test_deletion_is_never_propagated(self):
        left = self.write_file(self.left, "document.txt", b"keep me")
        right = self.write_file(self.right, "document.txt", b"keep me")
        self.assertEqual(scan(self.left, self.right).identical_count, 1)
        left.unlink()

        plan = scan(self.left, self.right)
        difference, = plan.differences
        self.assertEqual(difference.suggested, Action.RIGHT_TO_LEFT)
        result = apply_sync(plan, {difference.key: difference.suggested}, self.backup)

        self.assertFalse(result.errors)
        self.assertEqual(result.copied, 1)
        self.assertEqual(result.backed_up, 0)
        self.assertEqual(left.read_bytes(), b"keep me")
        self.assertEqual(right.read_bytes(), b"keep me")

    def test_source_and_target_changes_after_scan_leave_both_items_intact(self):
        source_changed = self.write_file(
            self.left, "changed-source.txt", b"source", BASE_TIME_NS + TEN_SECONDS_NS
        )
        self.write_file(
            self.left, "changed-target.txt", b"newer", BASE_TIME_NS + TEN_SECONDS_NS
        )
        self.write_file(self.left, "copy.txt", b"copy")
        source_target = self.write_file(self.right, "changed-source.txt", b"original")
        target_changed = self.write_file(self.right, "changed-target.txt", b"before")
        plan = scan(self.left, self.right)

        self.write_file(
            self.left, source_changed.name, b"edited", source_changed.stat().st_mtime_ns
        )
        self.write_file(
            self.right, target_changed.name, b"edited", target_changed.stat().st_mtime_ns
        )
        result = apply_sync(
            plan,
            {item.key: Action.LEFT_TO_RIGHT for item in plan.differences},
            self.backup,
        )

        self.assertEqual(len(result.errors), 2)
        self.assertEqual(result.copied, 1)
        self.assertEqual(result.backed_up, 0)
        self.assertEqual(source_changed.read_bytes(), b"edited")
        self.assertEqual(source_target.read_bytes(), b"original")
        self.assertEqual((self.left / "changed-target.txt").read_bytes(), b"newer")
        self.assertEqual(target_changed.read_bytes(), b"edited")
        self.assertEqual((self.right / "copy.txt").read_bytes(), b"copy")
        outcomes = {item.key: item for item in result.files}
        self.assertEqual(outcomes["copy.txt"].outcome, Outcome.COPIED)
        self.assertEqual(outcomes["changed-target.txt"].outcome, Outcome.FAILED)
        self.assertTrue(outcomes["changed-target.txt"].notes)

    def test_committed_copy_with_directory_flush_error_is_reported_as_copied(self):
        self.write_file(self.left, "copy.txt", b"finished")
        plan = scan(self.left, self.right)
        difference, = plan.differences
        target = self.right / "copy.txt"
        flush_directory = sync_engine._flush_directory

        def fail_after_commit(*args, **kwargs):
            if target.exists():
                raise OSError("flush failed")
            flush_directory(*args, **kwargs)

        with mock.patch.object(sync_engine, "_flush_directory", side_effect=fail_after_commit):
            result = apply_sync(plan, {difference.key: Action.LEFT_TO_RIGHT}, self.backup)

        outcome, = result.files
        self.assertEqual((self.right / "copy.txt").read_bytes(), b"finished")
        self.assertEqual(outcome.outcome, Outcome.COPIED)
        self.assertEqual(outcome.notes, ("flush failed",))
        self.assertEqual(result.errors, ("copy.txt：flush failed",))

    def test_target_created_after_scan_is_not_overwritten(self):
        source = self.write_file(self.left, "new.txt", b"source")
        plan = scan(self.left, self.right)
        difference, = plan.differences

        target = self.write_file(self.right, "new.txt", b"new target")
        result = apply_sync(plan, {difference.key: Action.LEFT_TO_RIGHT}, self.backup)

        self.assertTrue(result.errors)
        self.assertEqual(result.copied, 0)
        self.assertEqual(source.read_bytes(), b"source")
        self.assertEqual(target.read_bytes(), b"new target")

    @unittest.skipIf(os.name == "nt", "Windows uses an exclusive rename directly")
    @mock.patch.object(sync_engine, "sys", SimpleNamespace(platform="darwin"))
    @mock.patch.object(
        sync_engine, "_rename_macos", side_effect=OSError(errno.ENOTSUP, "Unsupported")
    )
    def test_exfat_fallback_verifies_the_destination_after_close(self, rename):
        source = self.write_file(self.left, "copy.txt", b"contents")
        target = self.right / source.name
        plan = scan(self.left, self.right)
        difference, = plan.differences
        real_open = os.open
        real_fstat = os.fstat
        destination_fd = None
        saw_destination = False
        target_inode = plan.right_root.stat().st_ino

        def open_file(path, flags, *args, **kwargs):
            nonlocal destination_fd, saw_destination
            descriptor = real_open(path, flags, *args, **kwargs)
            directory_fd = kwargs.get("dir_fd")
            if (flags & os.O_EXCL and Path(path).name == source.name and directory_fd is not None
                    and real_fstat(directory_fd).st_ino == target_inode):
                destination_fd = descriptor
                saw_destination = True
            elif descriptor == destination_fd:
                destination_fd = None
            return descriptor

        def fstat_file(descriptor):
            self.assertNotEqual(descriptor, destination_fd, "Destination is still open")
            return real_fstat(descriptor)

        with mock.patch.object(os, "open", side_effect=open_file):
            with mock.patch.object(os, "fstat", side_effect=fstat_file):
                result = apply_sync(
                    plan, {difference.key: Action.LEFT_TO_RIGHT}, self.backup
                )

        self.assertGreaterEqual(rename.call_count, 2)
        self.assertTrue(saw_destination)
        self.assertFalse(result.errors)
        self.assertEqual(result.copied, 1)
        self.assertEqual(target.read_bytes(), b"contents")
        self.assertEqual(list(self.right.iterdir()), [target])

    def test_interrupted_exfat_fallback_preserves_target_and_blocks_rescan(self):
        source = self.write_file(self.left, "copy.txt", b"contents")
        target = self.right / source.name
        plan = scan(self.left, self.right)
        difference, = plan.differences

        write_copy = sync_engine._write_copy

        def interrupt_commit(source, signature, destination, descriptor, expected_digest=None):
            if destination.name == target.name:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(b"partial copy")
                raise OSError(errno.EIO, "Interrupted commit")
            return write_copy(source, signature, destination, descriptor, expected_digest)

        with mock.patch.object(
            sync_engine, "_commit_new", sync_engine._publish_copy
        ):
            with mock.patch.object(sync_engine, "_write_copy", side_effect=interrupt_commit):
                result = apply_sync(
                    plan, {difference.key: Action.LEFT_TO_RIGHT}, self.backup
                )

        self.assertTrue(result.errors)
        self.assertEqual(result.copied, 0)
        self.assertEqual(target.read_bytes(), b"partial copy")
        self.assertEqual(source.read_bytes(), b"contents")
        recovery, = self.right.glob(sync_engine._TRANSFER_PREFIX + "*")
        self.assertEqual((recovery / "incoming").read_bytes(), b"contents")
        rescan = scan(self.left, self.right)
        self.assertTrue(any(target.name in issue and "待写入的新副本" in issue for issue in rescan.issues))
        self.assertFalse(rescan.differences)

    def test_legacy_recovery_reports_when_the_staged_copy_is_missing(self):
        source = self.write_file(self.left, "copy.txt", b"contents")
        record = self.right / (sync_engine._RESERVATION_PREFIX + "legacy")
        staged = sync_engine._TEMP_PREFIX + "missing.tmp"
        for newline in (b"\n", b"\r\n"):
            with self.subTest(newline=newline):
                record.write_bytes(source.name.encode("utf-8") + newline + staged.encode("utf-8"))

                plan = scan(self.left, self.right)

                self.assertFalse(plan.differences)
                self.assertTrue(any("当前没有可用的临时副本" in issue for issue in plan.issues))
                self.assertTrue(all(staged not in issue for issue in plan.issues))

        record.unlink()
        journal = self.right / (sync_engine._TRANSFER_PREFIX + sync_engine._journal_key(source.name))
        journal.mkdir()
        (journal / sync_engine._RECORD).write_bytes(b"copy.txt\r\nmove\t../copy.txt\r\n")
        plan_crlf = scan(self.left, self.right)
        self.assertFalse(plan_crlf.differences)
        self.assertTrue(any("关联位置（相对于本目录）：../copy.txt" in issue for issue in plan_crlf.issues))

    def test_rejects_identical_and_nested_sync_roots(self):
        nested = self.left / "nested"
        nested.mkdir()
        roots = ((self.left, self.left), (self.left, nested), (nested, self.left))
        for left, right in roots:
            with self.subTest(left=left, right=right), self.assertRaises(ValueError):
                scan(left, right)

    def test_symlinks_are_skipped_and_do_not_expose_external_files(self):
        outside = self.write_file(self.workspace, "outside/private.txt", b"private")
        try:
            (self.left / "linked-file.txt").symlink_to(outside)
            (self.left / "linked-folder").symlink_to(
                outside.parent, target_is_directory=True
            )
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"Cannot create a symlink on this host: {error}")

        plan = scan(self.left, self.right)

        self.assertTrue(plan.issues)
        self.assertFalse(plan.differences)
        self.assertEqual(outside.read_bytes(), b"private")
        self.assertEqual(list(self.right.iterdir()), [])

    def test_new_symlink_parent_does_not_redirect_write_outside_sync_folder(self):
        source = self.write_file(self.left, "nested/file.txt", b"source")
        outside = self.workspace / "outside"
        outside.mkdir()
        plan = scan(self.left, self.right)
        difference, = plan.differences
        try:
            (self.right / "nested").symlink_to(outside, target_is_directory=True)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"Cannot create a symlink on this host: {error}")

        result = apply_sync(plan, {difference.key: Action.LEFT_TO_RIGHT}, self.backup)

        self.assertTrue(result.errors)
        self.assertEqual(result.copied, 0)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(source.read_bytes(), b"source")

    @unittest.skipIf(os.name == "nt", "Windows pins the parent against renaming")
    def test_replaced_parent_cannot_redirect_the_temporary_copy(self):
        self.write_file(self.left, "nested/file.txt", b"source")
        original = self.right / "nested"
        original.mkdir()
        outside = self.workspace / "outside"
        outside.mkdir()
        plan = scan(self.left, self.right)
        difference, = plan.differences
        stage_copy = sync_engine._staged_copy

        def change_parent(source, snapshot, staged):
            original.rename(self.right / "moved")
            original.symlink_to(outside, target_is_directory=True)
            stage_copy(source, snapshot, staged)
            self.assertEqual(list(outside.iterdir()), [])

        with mock.patch.object(sync_engine, "_staged_copy", side_effect=change_parent):
            result = apply_sync(plan, {difference.key: difference.suggested}, self.backup)

        self.assertEqual(result.copied, 0)
        self.assertTrue(result.errors)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(list((self.right / "moved").iterdir()), [])

    def test_two_plans_cannot_commit_to_the_same_target_at_once(self):
        self.write_file(self.left, "same.txt", b"first", BASE_TIME_NS + TEN_SECONDS_NS)
        other = self.workspace / "other"
        self.write_file(other, "same.txt", b"second", BASE_TIME_NS + TEN_SECONDS_NS)
        target = self.write_file(self.right, "same.txt", b"previous")
        plan, competing_plan = scan(self.left, self.right), scan(other, self.right)
        committing, resume = Event(), Event()
        commit_new = sync_engine._commit_new

        def stagger_commit(staged, destination):
            if destination.folder.path == plan.right_root:
                committing.set()
                self.assertTrue(resume.wait(5))
            commit_new(staged, destination)

        actions = {"same.txt": Action.LEFT_TO_RIGHT}
        with mock.patch.object(sync_engine, "_commit_new", side_effect=stagger_commit):
            with ThreadPoolExecutor(max_workers=1) as pool:
                first = pool.submit(apply_sync, plan, actions, self.backup)
                try:
                    self.assertTrue(committing.wait(5))
                    second = apply_sync(competing_plan, actions, self.backup)
                finally:
                    resume.set()
                result = first.result(timeout=5)

        self.assertEqual(result.copied, 1)
        self.assertEqual(second.copied, 0)
        self.assertTrue(any("正在同步" in error for error in second.errors))
        self.assertEqual(target.read_bytes(), b"first")
        self.assertEqual([file.read_bytes() for file in self.backup.glob("run-*/right/same.txt")], [b"previous"])

    def test_last_moment_edit_is_restored_instead_of_overwritten(self):
        self.write_file(self.left, "same.txt", b"selected", BASE_TIME_NS + TEN_SECONDS_NS)
        target = self.write_file(self.right, "same.txt", b"previous")
        plan = scan(self.left, self.right)
        rename_to = sync_engine._PinnedFile.rename_to

        def edit_then_rename(source, destination):
            if destination.name == "previous":
                self.write_file(self.right, target.name, b"external", BASE_TIME_NS + TEN_SECONDS_NS)
            rename_to(source, destination)

        with mock.patch.object(sync_engine._PinnedFile, "rename_to", new=edit_then_rename):
            result = apply_sync(plan, {"same.txt": Action.LEFT_TO_RIGHT}, self.backup)

        self.assertEqual(result.copied, 0)
        self.assertEqual(target.read_bytes(), b"external")
        self.assertTrue(any("目标在提交前已被更改" in error for error in result.errors))

    def test_target_recreated_during_commit_keeps_both_recovery_versions(self):
        self.write_file(self.left, "same.txt", b"selected", BASE_TIME_NS + TEN_SECONDS_NS)
        target = self.write_file(self.right, "same.txt", b"previous")
        plan = scan(self.left, self.right)
        commit_new = sync_engine._commit_new

        def create_competing_target(staged, destination):
            if staged.name == "incoming" and destination.folder.path == plan.right_root:
                with target.open("xb") as file:
                    file.write(b"external")
            commit_new(staged, destination)

        with mock.patch.object(sync_engine, "_commit_new", side_effect=create_competing_target):
            result = apply_sync(plan, {"same.txt": Action.LEFT_TO_RIGHT}, self.backup)

        self.assertEqual(result.copied, 0)
        self.assertEqual(target.read_bytes(), b"external")
        recovery, = self.right.glob(sync_engine._TRANSFER_PREFIX + "*")
        self.assertEqual((recovery / "incoming").read_bytes(), b"selected")
        self.assertEqual((recovery / "previous").read_bytes(), b"previous")
        self.assertFalse(scan(self.left, self.right).differences)

    def test_case_collision_within_one_side_is_reported_and_blocked(self):
        self.write_file(self.left, "Report.txt", b"uppercase")
        if (self.left / "report.txt").exists():
            self.skipTest("The test filesystem is case-insensitive")
        self.write_file(self.left, "report.txt", b"lowercase")

        plan = scan(self.left, self.right)

        self.assertTrue(plan.issues)
        self.assertFalse(plan.differences)
        self.assertEqual((self.left / "Report.txt").read_bytes(), b"uppercase")
        self.assertEqual((self.left / "report.txt").read_bytes(), b"lowercase")
        self.assertEqual(list(self.right.iterdir()), [])

    def test_matching_paths_preserve_relative_spelling_on_each_side(self):
        left = self.write_file(
            self.left, "Report.txt", b"chosen", BASE_TIME_NS + TEN_SECONDS_NS
        )
        right = self.write_file(self.right, "report.txt", b"old")
        plan = scan(self.left, self.right)
        difference, = plan.differences

        result = apply_sync(plan, {difference.key: Action.LEFT_TO_RIGHT}, self.backup)

        self.assertFalse(result.errors)
        self.assertEqual(result.copied, 1)
        self.assertEqual(left.read_bytes(), b"chosen")
        self.assertEqual(right.read_bytes(), b"chosen")
        self.assertEqual([path.name for path in self.left.iterdir()], ["Report.txt"])
        self.assertEqual([path.name for path in self.right.iterdir()], ["report.txt"])

    def test_unicode_distinct_names_never_become_an_overwrite_plan(self):
        left = self.write_file(self.left, "Straße.txt", b"left", BASE_TIME_NS + TEN_SECONDS_NS)
        right = self.write_file(self.right, "Strasse.txt", b"right")

        plan = scan(self.left, self.right)
        if (self.left / right.name).exists() or (self.right / left.name).exists():
            self.assertTrue(any("不同拼写" in issue for issue in plan.issues))
        else:
            self.assertEqual(len(plan.differences), 2)
        self.assertTrue(all(difference.left is None or difference.right is None for difference in plan.differences))

        result = apply_sync(plan, {d.key: d.suggested for d in plan.differences}, self.backup)

        self.assertEqual(result.copied, len(plan.differences))
        self.assertFalse(result.errors)
        self.assertEqual(left.read_bytes(), b"left")
        self.assertEqual(right.read_bytes(), b"right")
        self.assertEqual(result.backed_up, 0)

    def test_relocated_file_pairs_one_to_one_and_aligns_right_without_duplication(self):
        left = self.write_file(self.left, "A/B/report.pdf", b"same-report-bytes", BASE_TIME_NS)
        right = self.write_file(self.right, "A/report.pdf", b"same-report-bytes", BASE_TIME_NS)

        plan = scan(self.left, self.right)
        (entry,) = plan.differences
        self.assertTrue(entry.is_relocated)
        self.assertEqual(entry.relative_path, "A/B/report.pdf")
        self.assertEqual(entry.right_relative_path, "A/report.pdf")
        self.assertEqual(entry.suggested, Action.SKIP)
        self.assertEqual(entry.allowed_actions, (Action.ALIGN_RIGHT, Action.ALIGN_LEFT, Action.SKIP))

        result = apply_sync(plan, {entry.key: Action.ALIGN_RIGHT}, self.backup)
        self.assertEqual((result.copied, result.moved, result.backed_up, result.errors), (0, 1, 0, ()))
        self.assertEqual(result.files[0].outcome, Outcome.MOVED)
        self.assertEqual(left.read_bytes(), b"same-report-bytes")
        self.assertFalse(right.exists())
        moved_target = self.right / "A/B/report.pdf"
        self.assertEqual(moved_target.read_bytes(), b"same-report-bytes")
        self.assertEqual(moved_target.stat().st_mtime_ns, BASE_TIME_NS)

        rescan = scan(self.left, self.right)
        self.assertFalse(rescan.differences)
        self.assertEqual(rescan.identical_count, 1)

    def test_relocated_file_align_left_supports_folder_and_name_change(self):
        left = self.write_file(self.left, "A/B/final.pdf", b"same-content", BASE_TIME_NS)
        right = self.write_file(self.right, "A/draft.pdf", b"same-content", BASE_TIME_NS)

        plan = scan(self.left, self.right)
        (entry,) = plan.differences
        self.assertTrue(entry.is_relocated)

        result = apply_sync(plan, {entry.key: Action.ALIGN_LEFT}, self.backup)
        self.assertEqual((result.copied, result.moved, result.backed_up, result.errors), (0, 1, 0, ()))
        self.assertFalse(left.exists())
        self.assertEqual((self.left / "A/draft.pdf").read_bytes(), b"same-content")
        self.assertEqual(right.read_bytes(), b"same-content")
        self.assertEqual(scan(self.left, self.right).identical_count, 1)

    @unittest.skipIf(os.name == "nt", "Windows uses an exclusive rename directly")
    @mock.patch.object(sync_engine, "sys", SimpleNamespace(platform="darwin"))
    @mock.patch.object(
        sync_engine, "_rename_macos", side_effect=OSError(errno.ENOTSUP, "Unsupported")
    )
    def test_relocated_move_on_exfat_fallback_verifies_before_removing_source(self, _rename):
        self.write_file(self.left, "A/B/video.mov", b"video-payload", BASE_TIME_NS)
        old_right = self.write_file(self.right, "A/video.mov", b"video-payload", BASE_TIME_NS)

        plan = scan(self.left, self.right)
        (entry,) = plan.differences
        result = apply_sync(plan, {entry.key: Action.ALIGN_RIGHT}, self.backup)

        self.assertEqual((result.copied, result.moved, result.errors), (0, 1, ()))
        self.assertFalse(old_right.exists())
        self.assertEqual((self.right / "A/B/video.mov").read_bytes(), b"video-payload")

    @unittest.skipIf(os.name == "nt", "Windows uses an exclusive rename directly")
    @mock.patch.object(sync_engine, "sys", SimpleNamespace(platform="darwin"))
    @mock.patch.object(
        sync_engine, "_rename_macos", side_effect=OSError(errno.ENOTSUP, "Unsupported")
    )
    def test_relocated_move_exfat_interruption_retains_recovery_and_blocks_rescan(self, _rename):
        self.write_file(self.left, "A/B/video.mov", b"video-payload", BASE_TIME_NS)
        old_right = self.write_file(self.right, "A/video.mov", b"video-payload", BASE_TIME_NS)
        plan = scan(self.left, self.right)
        (entry,) = plan.differences

        def interrupted_publish(staged, destination):
            with os.fdopen(destination.open_fd(sync_engine._CREATE_FILE), "wb") as handle:
                handle.write(b"half")
            raise sync_engine._IncompleteCopy("disk removed mid-copy")

        with mock.patch.object(sync_engine, "_publish_copy", side_effect=interrupted_publish):
            result = apply_sync(plan, {entry.key: Action.ALIGN_RIGHT}, self.backup)

        self.assertEqual(result.moved, 0)
        self.assertTrue(result.errors)
        self.assertEqual(old_right.read_bytes(), b"video-payload")
        (old_recovery,) = (self.right / "A").glob(sync_engine._TRANSFER_PREFIX + "*")
        (new_recovery,) = (self.right / "A/B").glob(sync_engine._TRANSFER_PREFIX + "*")
        self.assertEqual((new_recovery / "incoming").read_bytes(), b"video-payload")
        self.assertIn(b"move\t", (old_recovery / sync_engine._RECORD).read_bytes())
        self.assertIn(b"move\t", (new_recovery / sync_engine._RECORD).read_bytes())
        rescan = scan(self.left, self.right)
        self.assertTrue(any("未完成的复制" in issue for issue in rescan.issues))
        self.assertFalse(rescan.differences)

    def test_relocated_move_aborts_if_destination_appears_or_source_changes(self):
        self.write_file(self.left, "A/B/doc.txt", b"shared", BASE_TIME_NS)
        old_right = self.write_file(self.right, "A/doc.txt", b"shared", BASE_TIME_NS)
        plan = scan(self.left, self.right)
        (entry,) = plan.differences

        competing = self.write_file(self.right, "A/B/doc.txt", b"external", BASE_TIME_NS + TEN_SECONDS_NS)
        result = apply_sync(plan, {entry.key: Action.ALIGN_RIGHT}, self.backup)
        self.assertEqual(result.moved, 0)
        self.assertTrue(result.errors)
        self.assertEqual(competing.read_bytes(), b"external")
        self.assertEqual(old_right.read_bytes(), b"shared")

        competing.unlink()
        self.write_file(self.right, "A/doc.txt", b"edited-after-scan", BASE_TIME_NS + TEN_SECONDS_NS)
        result2 = apply_sync(plan, {entry.key: Action.ALIGN_RIGHT}, self.backup)
        self.assertEqual(result2.moved, 0)
        self.assertTrue(result2.errors)
        self.assertFalse((self.right / "A/B/doc.txt").exists())
        self.assertEqual(old_right.read_bytes(), b"edited-after-scan")

    def test_empty_files_and_non_unique_duplicates_are_not_paired_as_relocated(self):
        self.write_file(self.left, "a/empty.txt", b"")
        self.write_file(self.right, "b/empty.txt", b"")
        self.write_file(self.left, "a/logo.png", b"logo-bytes")
        self.write_file(self.left, "b/logo.png", b"logo-bytes")
        self.write_file(self.right, "a/logo.png", b"logo-bytes")
        self.write_file(self.left, "d1/dup.bin", b"multi-dup")
        self.write_file(self.left, "d2/dup.bin", b"multi-dup")
        self.write_file(self.right, "d0/dup.bin", b"multi-dup")

        plan = scan(self.left, self.right)
        self.assertTrue(all(not item.is_relocated for item in plan.differences))
        by_path = {item.relative_path: item for item in plan.differences}
        self.assertEqual(by_path["a/empty.txt"].duplicate_hint, "")
        self.assertEqual(by_path["b/empty.txt"].duplicate_hint, "")
        self.assertIn("a/logo.png", by_path["b/logo.png"].duplicate_hint)
        self.assertIn("d0/dup.bin", by_path["d1/dup.bin"].duplicate_hint)
        self.assertIn("d1/dup.bin", by_path["d0/dup.bin"].duplicate_hint)

    def test_damaged_recovery_record_blocks_matching_path_or_entire_directory(self):
        # Case 1: unreadable recovery.txt whose directory hash matches a partial target file.
        self.write_file(self.left, "sub/partial.txt", b"good-source")
        self.write_file(self.left, "sub/safe.txt", b"safe-sibling")
        self.write_file(self.right, "sub/partial.txt", b"corrupt-half")
        journal = self.right / "sub" / (sync_engine._TRANSFER_PREFIX + sync_engine._journal_key("partial.txt"))
        journal.mkdir(parents=True)
        (journal / sync_engine._RECORD).write_bytes(b"")  # corrupted empty record

        plan = scan(self.left, self.right)
        self.assertEqual([d.relative_path for d in plan.differences], ["sub/safe.txt"])
        self.assertTrue(any("已根据记录名称暂停 sub/partial.txt" in issue for issue in plan.issues))

        # Case 2: unidentifiable damaged record pauses the entire directory and subdirectories.
        self.write_file(self.left, "other/ok.txt", b"other-ok")
        self.write_file(self.left, "sub/nested/deep.txt", b"deep-file")
        bad_journal = self.right / "sub" / (sync_engine._TRANSFER_PREFIX + "0" * 64)
        bad_journal.mkdir()
        (bad_journal / sync_engine._RECORD).write_bytes(b"corrupt")

        plan2 = scan(self.left, self.right)
        self.assertEqual([d.relative_path for d in plan2.differences], ["other/ok.txt"])
        self.assertTrue(any("无法确定目标，已暂停此目录及子目录的同步" in issue for issue in plan2.issues))

    def test_relocated_move_detects_same_size_same_mtime_edits_before_commit(self):
        left = self.write_file(self.left, "A/B/doc.txt", b"AAAA", BASE_TIME_NS)
        right = self.write_file(self.right, "A/doc.txt", b"AAAA", BASE_TIME_NS)
        plan = scan(self.left, self.right)
        (entry,) = plan.differences

        # Same-size, same-mtime edit on the moving file before execution must be rejected.
        self.write_file(self.right, "A/doc.txt", b"BBBB", BASE_TIME_NS)
        result = apply_sync(plan, {entry.key: Action.ALIGN_RIGHT}, self.backup)
        self.assertEqual(result.moved, 0)
        self.assertTrue(result.errors)
        self.assertFalse((self.right / "A/B/doc.txt").exists())
        self.assertEqual(right.read_bytes(), b"BBBB")

        # Same-size, same-mtime edit on the reference side must also abort and restore/preserve.
        self.write_file(self.right, "A/doc.txt", b"AAAA", BASE_TIME_NS)
        self.write_file(self.left, "A/B/doc.txt", b"CCCC", BASE_TIME_NS)
        result2 = apply_sync(plan, {entry.key: Action.ALIGN_RIGHT}, self.backup)
        self.assertEqual(result2.moved, 0)
        self.assertTrue(result2.errors)
        self.assertFalse((self.right / "A/B/doc.txt").exists())
        self.assertEqual(left.read_bytes(), b"CCCC")
        self.assertEqual(right.read_bytes(), b"AAAA")

    def test_move_detects_concurrent_edit_after_publication(self):
        self.write_file(self.left, "new/doc.txt", b"same", BASE_TIME_NS)
        self.write_file(self.right, "old/doc.txt", b"same", BASE_TIME_NS)
        plan = scan(self.left, self.right)
        item, = plan.differences
        commit = sync_engine._commit_new
        destination = self.right / "new/doc.txt"

        def publish_then_save(staged, target):
            commit(staged, target)
            if Path(str(target)) == destination.resolve():
                destination.write_bytes(b"edited-after-publish")

        with mock.patch.object(sync_engine, "_commit_new", side_effect=publish_then_save):
            result = apply_sync(plan, {item.key: Action.ALIGN_RIGHT}, self.backup)
        self.assertEqual(result.moved, 0)
        self.assertTrue(result.errors)
        self.assertEqual(destination.read_bytes(), b"edited-after-publish")

    def test_dot_underscore_user_directory_and_file_sync_while_appledouble_sidecars_are_skipped(self):
        self.write_file(self.left, "._drafts/report.txt", b"user-draft")
        self.write_file(self.left, "._notes.txt", b"ordinary-text-file-longer-than-26-bytes")
        appledouble = b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"\x00" * 32
        self.write_file(self.left, "._photo.jpg", appledouble)

        plan = scan(self.left, self.right)
        paths = sorted(d.relative_path for d in plan.differences)
        self.assertEqual(paths, ["._drafts/report.txt", "._notes.txt"])
        result = apply_sync(plan, {d.key: d.suggested for d in plan.differences}, self.backup)
        self.assertEqual((result.copied, result.errors), (2, ()))
        self.assertEqual((self.right / "._drafts/report.txt").read_bytes(), b"user-draft")
        self.assertEqual((self.right / "._notes.txt").read_bytes(), b"ordinary-text-file-longer-than-26-bytes")
        self.assertFalse((self.right / "._photo.jpg").exists())

    def test_backup_manifest_records_provenance_and_failed_backup_omits_complete_marker(self):
        import json

        self.write_file(self.left, "docs/a.txt", b"new-a", BASE_TIME_NS + TEN_SECONDS_NS)
        self.write_file(self.right, "docs/a.txt", b"old-a", BASE_TIME_NS)
        self.write_file(self.left, "docs/b.txt", b"new-b", BASE_TIME_NS + TEN_SECONDS_NS)
        self.write_file(self.right, "docs/b.txt", b"old-b", BASE_TIME_NS)
        plan = scan(self.left, self.right, backup_dir=self.backup)

        # Clean run writes 清单.jsonl with run header + per-file provenance + .complete.
        result = apply_sync(plan, {d.key: d.suggested for d in plan.differences}, self.backup)
        self.assertEqual((result.copied, result.backed_up, result.errors), (2, 2, ()))
        (run_dir,) = list(self.backup.glob("run-*"))
        self.assertTrue((run_dir / ".complete").is_file())
        lines = [json.loads(line) for line in (run_dir / sync_engine._MANIFEST).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines[0]["type"], "run")
        self.assertEqual(lines[0]["left_root"], str(plan.left_root))
        self.assertEqual(lines[0]["right_root"], str(plan.right_root))
        by_rel = {item["relative_path"]: item for item in lines[1:]}
        self.assertEqual(set(by_rel), {"docs/a.txt", "docs/b.txt"})
        self.assertEqual(by_rel["docs/a.txt"]["side"], "right")
        self.assertEqual(by_rel["docs/a.txt"]["backup_path"], "right/docs/a.txt")
        self.assertEqual(by_rel["docs/a.txt"]["source_path"], str(plan.right_root / "docs/a.txt"))
        self.assertEqual((run_dir / by_rel["docs/a.txt"]["backup_path"]).read_bytes(), b"old-a")

        # If a backup write fails mid-batch, the run must NOT get a .complete marker.
        self.write_file(self.left, "docs/a.txt", b"newer-a", BASE_TIME_NS + 2 * TEN_SECONDS_NS)
        self.write_file(self.left, "docs/b.txt", b"newer-b", BASE_TIME_NS + 2 * TEN_SECONDS_NS)
        plan2 = scan(self.left, self.right, backup_dir=self.backup)
        real_backup = sync_engine._backup
        calls = 0

        def fail_second_backup(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated backup disk full")
            return real_backup(*args, **kwargs)

        with mock.patch.object(sync_engine, "_backup", side_effect=fail_second_backup):
            result2 = apply_sync(plan2, {d.key: d.suggested for d in plan2.differences}, self.backup)
        self.assertEqual((result2.copied, result2.backed_up), (1, 1))
        self.assertTrue(any("未标记完成" in err for err in result2.errors))
        new_runs = [p for p in self.backup.glob("run-*") if p != run_dir]
        self.assertEqual(len(new_runs), 1)
        self.assertFalse((new_runs[0] / ".complete").exists())

    def test_large_same_folder_sync_avoids_quadratic_directory_enumeration(self):
        count = 400
        for i in range(count):
            self.write_file(self.left, f"batch/f{i:03d}.txt", f"payload-{i}".encode())
        plan = scan(self.left, self.right, backup_dir=self.backup)
        self.assertEqual(len(plan.differences), count)

        real_names = sync_engine._PinnedDirectory.names
        enum_calls = 0

        def counted_names(pinned):
            nonlocal enum_calls
            enum_calls += 1
            return real_names(pinned)

        with mock.patch.object(sync_engine._PinnedDirectory, "names", new=counted_names):
            result = apply_sync(plan, {d.key: d.suggested for d in plan.differences}, self.backup)

        self.assertEqual((result.copied, result.errors), (count, ()))
        # Should enumerate each destination folder once rather than once per file.
        self.assertLessEqual(enum_calls, 10)
        self.assertEqual(len(list((self.right / "batch").iterdir())), count)

        # A competing file created externally mid-run is still caught rather than overwritten.
        self.write_file(self.left, "batch/z0.txt", b"new-z0")
        self.write_file(self.left, "batch/z1.txt", b"new-z1")
        plan2 = scan(self.left, self.right, backup_dir=self.backup)
        publish_real = sync_engine._Transfer.publish

        def sneak_external_file(transfer_self, target=None):
            if transfer_self.destination.name == "z0.txt":
                (self.right / "batch" / "z1.txt").write_bytes(b"external-z1")
            return publish_real(transfer_self, target)

        with mock.patch.object(sync_engine._Transfer, "publish", new=sneak_external_file):
            result2 = apply_sync(plan2, {d.key: d.suggested for d in plan2.differences}, self.backup)
        self.assertEqual(result2.copied, 1)
        self.assertTrue(result2.errors)
        self.assertEqual((self.right / "batch" / "z1.txt").read_bytes(), b"external-z1")

    def test_scan_cancel_while_paused_clears_paused_state(self):
        control = ScanControl()
        control.pause()
        self.assertIn(control.snapshot().pause_state, ("pausing", "paused"))
        control.cancel()
        self.assertEqual(control.snapshot().pause_state, "running")

    def test_windows_cloud_hydrated_reparse_allows_scan_and_sync_while_unhydrated_is_skipped(self):
        hydrated_left = self.write_file(self.left, "onedrive/report.txt", b"cloud-hydrated", BASE_TIME_NS + TEN_SECONDS_NS)
        self.write_file(self.left, "onedrive/offline.txt", b"placeholder")
        self.write_file(self.right, "onedrive/report.txt", b"older-local", BASE_TIME_NS)

        real_lstat = Path.lstat
        real_fstat = os.fstat

        def fake_lstat(path_obj):
            info = real_lstat(path_obj)
            attrs = getattr(info, "st_file_attributes", 0)
            tag = 0
            path_str = str(path_obj)
            if "offline.txt" in path_str:
                attrs |= stat.FILE_ATTRIBUTE_REPARSE_POINT | sync_engine._FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
                tag = 0x9000001A
            elif "onedrive" in path_str:
                attrs |= stat.FILE_ATTRIBUTE_REPARSE_POINT
                tag = 0x9000001A  # IO_REPARSE_TAG_CLOUD
            return SimpleNamespace(
                st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                st_size=info.st_size, st_mtime_ns=info.st_mtime_ns,
                st_ctime_ns=info.st_ctime_ns, st_birthtime_ns=info.st_ctime_ns,
                st_file_attributes=attrs, st_reparse_tag=tag,
            )

        def fake_fstat(fd):
            # Real Windows GetFileInformationByHandle sets FILE_ATTRIBUTE_REPARSE_POINT with st_reparse_tag=0.
            info = real_fstat(fd)
            return SimpleNamespace(
                st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                st_size=info.st_size, st_mtime_ns=info.st_mtime_ns,
                st_ctime_ns=info.st_ctime_ns, st_birthtime_ns=info.st_ctime_ns,
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT, st_reparse_tag=0,
            )

        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        windows_os.O_NOFOLLOW = 0
        windows_os.stat = lambda p, *a, **kw: fake_lstat(Path(p))
        windows_os.fstat = fake_fstat

        open_reparse_flags = []

        def fake_open_scan(path_obj, sequential, *, open_reparse=True):
            open_reparse_flags.append(open_reparse)
            return os.open(path_obj, os.O_RDONLY | getattr(os, "O_BINARY", 0))

        def fake_pin(path_obj, stack, *, open_reparse=True):
            # Simulate Access Denied on high-level ancestor above sync root to verify tolerance.
            if path_obj == self.workspace.parent:
                raise PermissionError("traverse-only parent")

        windows_set_time = sync_engine._set_windows_file_time

        def set_time(fd, stamp):
            if os.name == "nt":
                windows_set_time(fd, stamp)
            else:
                os.utime(fd, ns=(stamp, stamp))

        with (mock.patch.object(sync_engine, "os", windows_os),
              mock.patch.object(Path, "lstat", new=fake_lstat),
              mock.patch.object(sync_engine, "_pin_windows_directory", side_effect=fake_pin),
              mock.patch.object(sync_engine, "_set_windows_file_time", side_effect=set_time),
              mock.patch.object(sync_engine, "_open_windows_scan_file", side_effect=fake_open_scan)):
            plan = scan(self.left, self.right)
            self.assertEqual([d.relative_path for d in plan.differences], ["onedrive/report.txt"])
            self.assertTrue(any("云盘占位文件" in issue for issue in plan.issues))
            self.assertIn(False, open_reparse_flags)
            result = apply_sync(plan, {plan.differences[0].key: Action.LEFT_TO_RIGHT}, self.backup)

        self.assertEqual((result.copied, result.backed_up, result.errors), (1, 1, ()))
        self.assertEqual((self.right / "onedrive/report.txt").read_bytes(), hydrated_left.read_bytes())

    def test_unicode_nfc_and_nfd_pair_symmetrically_without_duplicate_copy(self):
        nfc_name = "caf\u00e9.txt"
        nfd_name = "cafe\u0301.txt"
        self.assertNotEqual(nfc_name, nfd_name)
        self.write_file(self.left, nfc_name, b"same-bytes", BASE_TIME_NS)
        self.write_file(self.right, nfd_name, b"same-bytes", BASE_TIME_NS)

        plan = scan(self.left, self.right)
        self.assertEqual(plan.identical_count, 1)
        self.assertEqual(plan.differences, ())
        self.assertEqual(plan.issues, ())

        # Different contents pair as a version update and preserve each side's native spelling.
        self.write_file(self.left, nfc_name, b"updated-from-nfc", BASE_TIME_NS + TEN_SECONDS_NS)
        plan2 = scan(self.left, self.right)
        (diff,) = plan2.differences
        self.assertIsNotNone(diff.left)
        self.assertIsNotNone(diff.right)
        result = apply_sync(plan2, {diff.key: Action.LEFT_TO_RIGHT}, self.backup)
        self.assertEqual((result.copied, result.backed_up, result.errors), (1, 1, ()))
        self.assertEqual(len(list(self.right.iterdir())), 1)
        self.assertEqual(next(self.right.iterdir()).read_bytes(), b"updated-from-nfc")

    def test_ignore_patterns_skip_matching_entries_but_preserve_recovery_locks(self):
        self.write_file(self.left, "keep.txt", b"keep")
        self.write_file(self.left, "~$temp.docx", b"office-lock")
        self.write_file(self.left, ".git/config", b"git-data")
        self.write_file(self.left, "sub/cache.tmp", b"temp")
        journal = self.right / (sync_engine._TRANSFER_PREFIX + sync_engine._journal_key("locked.txt"))
        journal.mkdir()
        (journal / sync_engine._RECORD).write_text("locked.txt", encoding="utf-8")
        self.write_file(self.left, "locked.txt", b"blocked-by-recovery")

        plan = scan(
            self.left, self.right,
            ignore_patterns=("~$*", ".git/", "*.tmp", ".*"),
        )
        self.assertEqual([d.relative_path for d in plan.differences], ["keep.txt"])
        self.assertGreaterEqual(plan.ignored_files, 3)
        self.assertTrue(any("locked.txt" in issue and "未完成的复制" in issue for issue in plan.issues))

    def test_overwrite_and_move_avoid_redundant_full_reads(self):
        self.write_file(self.left, "over.bin", b"N" * 4096, BASE_TIME_NS + TEN_SECONDS_NS)
        target = self.write_file(self.right, "over.bin", b"O" * 4096, BASE_TIME_NS)
        self.write_file(self.left, "moved/item.bin", b"M" * 4096, BASE_TIME_NS)
        self.write_file(self.right, "item.bin", b"M" * 4096, BASE_TIME_NS)
        plan = scan(self.left, self.right)

        real_read = sync_engine._read_file
        reads_by_name = {}

        def spy_read(path, *args, **kwargs):
            key = Path(str(path)).name
            reads_by_name[key] = reads_by_name.get(key, 0) + 1
            return real_read(path, *args, **kwargs)

        actions = {
            d.key: (Action.ALIGN_RIGHT if d.is_relocated else Action.LEFT_TO_RIGHT)
            for d in plan.differences
        }
        with mock.patch.object(sync_engine, "_read_file", side_effect=spy_read):
            result = apply_sync(plan, actions, self.backup)

        self.assertEqual((result.copied, result.moved, result.errors), (1, 1, ()))
        self.assertEqual(target.read_bytes(), b"N" * 4096)
        # Relocated atomic move reads reference once and moving file once on macOS/Windows (3 on hardlink fallback).
        expected_move_reads = 2 if (os.name == "nt" or sys.platform == "darwin") else 3
        self.assertEqual(reads_by_name.get("item.bin"), expected_move_reads)
        # Overwrite reads `previous` only once in publish (not re-read in finish or twice before publish).
        self.assertEqual(reads_by_name.get("previous"), 1)

    def test_sync_control_tracks_progress_and_stops_cleanly_during_staging(self):
        chunk = b"X" * (sync_engine._BLOCK_SIZE * 2)
        self.write_file(self.left, "01-first.bin", b"first-done")
        self.write_file(self.left, "02-large.bin", chunk)
        self.write_file(self.left, "03-later.bin", b"never-started")
        plan = scan(self.left, self.right)
        actions = {d.key: d.suggested for d in plan.differences}

        control = SyncControl()
        real_advance = control.advance_bytes

        def stop_mid_large(size, *, allow_stop=False):
            real_advance(size, allow_stop=allow_stop)
            if control.snapshot().path == "02-large.bin":
                control.stop()

        with mock.patch.object(control, "advance_bytes", side_effect=stop_mid_large):
            result = apply_sync(plan, actions, self.backup, control=control)

        self.assertTrue(result.stopped)
        self.assertEqual(result.copied, 1)
        self.assertEqual(result.errors, ())
        outcomes = {f.key: f.outcome for f in result.files}
        self.assertEqual(outcomes["01-first.bin"], Outcome.COPIED)
        self.assertEqual(outcomes["02-large.bin"], Outcome.SKIPPED)
        self.assertEqual(outcomes["03-later.bin"], Outcome.SKIPPED)
        self.assertTrue((self.right / "01-first.bin").is_file())
        self.assertFalse((self.right / "02-large.bin").exists())
        self.assertEqual(list(self.right.glob(sync_engine._TEMP_PREFIX + "*")), [])

    def test_check_disk_space_flags_insufficient_free_bytes(self):
        self.write_file(self.left, "big.bin", b"A" * 2048)
        plan = scan(self.left, self.right)
        actions = {plan.differences[0].key: Action.LEFT_TO_RIGHT}

        with mock.patch("sync_engine.shutil.disk_usage", return_value=SimpleNamespace(total=4096, used=3500, free=596)):
            warnings = check_disk_space(plan, actions, self.backup)
        self.assertEqual(len(warnings), 1)
        self.assertIn("空间不足", warnings[0])

        with mock.patch("sync_engine.shutil.disk_usage", return_value=SimpleNamespace(total=10**9, used=0, free=10**9)):
            self.assertEqual(check_disk_space(plan, actions, self.backup), ())

    @unittest.skipUnless(sys.platform == "darwin", "macOS birthtime/xattr ctime behavior")
    def test_macos_metadata_ctime_bump_does_not_fail_sync(self):
        source = self.write_file(self.left, "notes.docx", b"original-doc-bytes", BASE_TIME_NS)
        plan = scan(self.left, self.right)
        before_ctime = source.lstat().st_ctime_ns
        # Simulate macOS LaunchServices/Finder writing an xattr on read-only open (bumps st_ctime_ns only).
        sleep(0.01)
        os.chmod(source, 0o600)
        os.chmod(source, 0o644)
        self.assertGreater(source.lstat().st_ctime_ns, before_ctime)

        result = apply_sync(plan, {plan.differences[0].key: Action.LEFT_TO_RIGHT}, self.backup)
        self.assertEqual((result.copied, result.errors), (1, ()))
        self.assertEqual((self.right / "notes.docx").read_bytes(), b"original-doc-bytes")

    @unittest.skipUnless(sys.platform == "darwin", "macOS AppleDouble sidecar cleanup")
    def test_macos_appledouble_cleanup_removes_only_provenance_and_transfer_sidecars(self):
        ad_payload = b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"Mac OS X        " + b"\x00" * 64
        folder = self.right
        dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            # 1. Provenance-only AppleDouble sidecar is removed.
            (folder / "doc.txt").write_bytes(b"hello")
            (folder / "._doc.txt").write_bytes(ad_payload)
            with mock.patch.object(sync_engine, "_list_xattrs_fd", return_value={"com.apple.provenance"}):
                sync_engine._cleanup_appledouble_at(dfd, "doc.txt")
            self.assertFalse((folder / "._doc.txt").exists())

            # 2. AppleDouble sidecar carrying user metadata (e.g. Finder tags) is preserved.
            (folder / "tagged.txt").write_bytes(b"hello")
            (folder / "._tagged.txt").write_bytes(ad_payload)
            with mock.patch.object(
                sync_engine,
                "_list_xattrs_fd",
                return_value={"com.apple.provenance", "com.apple.metadata:_kMDItemUserTags"},
            ):
                sync_engine._cleanup_appledouble_at(dfd, "tagged.txt")
            self.assertTrue((folder / "._tagged.txt").exists())

            # 3. Ordinary user file starting with `._` (not AppleDouble magic) is never deleted.
            (folder / "plain.txt").write_bytes(b"hello")
            (folder / "._plain.txt").write_bytes(b"ordinary user content not appledouble")
            with mock.patch.object(sync_engine, "_list_xattrs_fd", return_value={"com.apple.provenance"}):
                sync_engine._cleanup_appledouble_at(dfd, "plain.txt")
            self.assertTrue((folder / "._plain.txt").exists())

            # 4. Symlink named `._link.txt` is never deleted.
            (folder / "link.txt").write_bytes(b"hello")
            real_ad = folder / "real_ad.bin"
            real_ad.write_bytes(ad_payload)
            (folder / "._link.txt").symlink_to(real_ad)
            with mock.patch.object(sync_engine, "_list_xattrs_fd", return_value={"com.apple.provenance"}):
                sync_engine._cleanup_appledouble_at(dfd, "link.txt")
            self.assertTrue((folder / "._link.txt").is_symlink())

            # 5. Orphaned transfer temp-dir sidecar (`._.__oneclicksync-transfer-*`) is removed when target is gone.
            transfer_name = sync_engine._TRANSFER_PREFIX + "abc123"
            (folder / ("._" + transfer_name)).write_bytes(ad_payload)
            sync_engine._cleanup_appledouble_at(dfd, transfer_name, target_exists=False)
            self.assertFalse((folder / ("._" + transfer_name)).exists())
        finally:
            os.close(dfd)

    def test_relocate_prunes_empty_source_ancestors_and_stale_transfer_sidecars(self):
        ad_payload = b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"Mac OS X        " + b"\x00" * 64
        self.write_file(self.left, "new_dir/sub/report.pdf", b"relocated-content-1234", BASE_TIME_NS)
        self.write_file(self.right, "old_dir/nested/report.pdf", b"relocated-content-1234", BASE_TIME_NS)
        # Simulate a stale orphaned `._.__oneclicksync-transfer-*` left by an older macOS run.
        stale_sidecar = self.right / "old_dir" / "nested" / ("._" + sync_engine._TRANSFER_PREFIX + "deadbeef")
        stale_sidecar.write_bytes(ad_payload)

        # Also verify a non-empty sibling directory is NOT pruned.
        self.write_file(self.left, "keep_parent/moved.txt", b"second-relocated-5678", BASE_TIME_NS)
        self.write_file(self.right, "keep_old/moved.txt", b"second-relocated-5678", BASE_TIME_NS)
        self.write_file(self.right, "keep_old/stay.txt", b"stay-here", BASE_TIME_NS)
        self.write_file(self.left, "keep_old/stay.txt", b"stay-here", BASE_TIME_NS)

        plan = scan(self.left, self.right, backup_dir=self.backup)
        actions = {
            d.key: (Action.ALIGN_RIGHT if d.is_relocated else Action.SKIP)
            for d in plan.differences
        }
        result = apply_sync(plan, actions, self.backup)
        self.assertEqual((result.moved, result.errors), (2, ()))
        self.assertTrue((self.right / "new_dir" / "sub" / "report.pdf").is_file())
        self.assertFalse((self.right / "old_dir" / "nested").exists())
        self.assertFalse((self.right / "old_dir").exists())
        self.assertTrue((self.right / "keep_old" / "stay.txt").is_file())
        self.assertTrue(self.right.is_dir())


if __name__ == "__main__":
    unittest.main()
