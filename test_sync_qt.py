"""Headless unit tests for the Qt interface, models, and version backup helpers."""

import os
import json
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover - optional when testing engine with system Python
    QApplication = None

import sync_versions
from sync_engine import Action, apply_sync, scan


@unittest.skipIf(QApplication is None, "PySide6 is not installed in this Python environment")
class SyncQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sync_qt

        cls.app = QApplication.instance() or sync_qt.create_application("light")

    def setUp(self):
        import sync_qt

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        sync_qt.apply_theme(self.app, "light")

    def test_restore_worker_keeps_ui_available_and_rejects_reentry(self):
        from threading import Event, get_ident
        from types import SimpleNamespace
        from time import monotonic
        import sync_qt

        window = sync_qt.SyncWindow(backup_dir=self.base)
        self.addCleanup(window.close)
        entered, release = Event(), Event()
        threads = []
        def restore(*args, **kwargs):
            threads.append(get_ident())
            entered.set()
            release.wait(3)
        entry = SimpleNamespace(source_path=self.base / "doc")
        with (mock.patch.object(sync_qt, "restore_backup_entry", side_effect=restore) as worker,
              mock.patch.object(window, "_message") as popup):
            try:
                window._restore_backup(entry)
                self.assertTrue(entered.wait(2))
                self.app.processEvents()
                self.assertFalse(window.versions_button.isEnabled())
                window._restore_backup(entry)
            finally:
                release.set()
            until = monotonic() + 3
            while window.future is not None and monotonic() < until:
                self.app.processEvents()
            self.assertIsNone(window.future)
            worker.assert_called_once()
            popup.assert_called_once()
            self.assertNotEqual(threads, [get_ident()])

    def test_session_ignore_hides_selected_items_and_folders_with_restore_and_skip_on_sync(self):
        from PySide6.QtCore import QItemSelectionModel
        import sync_qt

        left, right, backup = self.base / "left", self.base / "right", self.base / "backups"
        (left / "sub").mkdir(parents=True)
        right.mkdir()
        (left / "keep.txt").write_bytes(b"keep-data")
        (left / "skip-me.txt").write_bytes(b"skip-data")
        (left / "sub/nested.txt").write_bytes(b"nested-data")
        # Close mtime conflict -> pending decision item
        (left / "conflict.txt").write_bytes(b"left-version")
        (right / "conflict.txt").write_bytes(b"right-version")
        same_ts = 1_700_000_000
        os.utime(left / "conflict.txt", (same_ts, same_ts))
        os.utime(right / "conflict.txt", (same_ts, same_ts))

        plan = scan(left, right, backup_dir=backup)
        window = sync_qt.SyncWindow(backup_dir=backup)
        self.addCleanup(window.close)
        window.show()
        window._show_plan(plan)
        QApplication.processEvents()

        self.assertEqual(window.proxy.rowCount(), 4)
        self.assertFalse(window.filter_buttons["ignored"].isVisible())
        self.assertTrue(window.session_ignore_button.isVisible())
        self.assertFalse(window.restore_ignored_button.isVisible())
        self.assertEqual(window.model.counts()[3], 1)  # 1 unresolved conflict

        # Verify FilterTab is vertically centered inside filterTrack (no QSS min-height > fixedHeight conflict).
        all_chip = window.filter_buttons["all"]
        track = all_chip.parentWidget()
        self.assertEqual(all_chip.y(), track.height() - (all_chip.y() + all_chip.height()))
        self.assertEqual(all_chip.height(), 30)

        # Select both `skip-me.txt` and `conflict.txt` in the proxy view, then click session ignore.
        sel = window.table.selectionModel()
        sel.clearSelection()
        target_names = {"skip-me.txt", "conflict.txt"}
        for pr in range(window.proxy.rowCount()):
            src_row = window.proxy.mapToSource(window.proxy.index(pr, 0)).row()
            if window.model.difference_at(src_row).relative_path in target_names:
                sel.select(
                    window.proxy.index(pr, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )
        QApplication.processEvents()
        self.assertEqual(window.session_ignore_button.text(), "本次忽略 (2)")

        window.session_ignore_button.click()
        QApplication.processEvents()
        self.assertEqual(window.proxy.rowCount(), 2)
        self.assertEqual(window.model.ignored_count(), 2)
        self.assertEqual(window.model.counts()[3], 0)  # unresolved conflict no longer clutters pending count
        self.assertTrue(window.filter_buttons["ignored"].isVisible())
        self.assertEqual(window.model.actions()["skip-me.txt"], Action.SKIP)
        self.assertEqual(window.model.actions()["conflict.txt"], Action.SKIP)

        # Ignore an entire folder ("sub").
        self.assertIn("sub", window.folder_tree.items_by_key)
        window.model.set_folder_ignored("sub", True)
        QApplication.processEvents()
        self.assertEqual(window.proxy.rowCount(), 1)
        self.assertNotIn("sub", window.folder_tree.items_by_key)
        self.assertEqual(window.model.ignored_count(), 3)

        # Switch to "本次忽略" tab: all 3 ignored rows appear as read-only "本次忽略".
        window.filter_buttons["ignored"].click()
        QApplication.processEvents()
        self.assertEqual(window.proxy.rowCount(), 3)
        self.assertTrue(window.restore_ignored_button.isVisible())
        self.assertEqual(window.session_ignore_button.text(), "恢复此项")
        action_idx = window.proxy.index(0, 3)
        self.assertEqual(action_idx.data(Qt.ItemDataRole.DisplayRole), "本次忽略")
        self.assertFalse(bool(action_idx.flags() & Qt.ItemFlag.ItemIsEditable))

        # Inline quick-action icon restores 1 item directly, staying on ignored tab with 2 remaining.
        window.table.quick_ignore_requested.emit(action_idx)
        QApplication.processEvents()
        self.assertEqual(window.model.ignored_count(), 2)
        self.assertEqual(window.proxy.rowCount(), 2)

        # Restore all -> automatically returns to "all" tab and hides "本次忽略" chip.
        window.restore_ignored_button.click()
        QApplication.processEvents()
        self.assertEqual(window.model.ignored_count(), 0)
        self.assertEqual(window.proxy.category, "all")
        self.assertFalse(window.filter_buttons["ignored"].isVisible())
        self.assertEqual(window.proxy.rowCount(), 4)

        # Selecting the conflict row surfaces contextual side buttons in the bottom detail bar.
        conflict_pr = next(
            pr for pr in range(window.proxy.rowCount())
            if window.model.difference_at(window.proxy.mapToSource(window.proxy.index(pr, 0)).row()).relative_path == "conflict.txt"
        )
        window.table.selectRow(conflict_pr)
        QApplication.processEvents()
        self.assertTrue(window.ctx_use_left_button.isVisible())
        self.assertTrue(window.ctx_use_right_button.isVisible())
        row_menu = window._build_table_context_menu([window.proxy.mapToSource(window.proxy.index(conflict_pr, 0)).row()])
        self.assertIsNotNone(row_menu)
        self.assertTrue(any("采用" in act.text() and "①" in act.text() for act in row_menu.actions()))
        row_menu.deleteLater()
        folder_menu = window._build_folder_context_menu("sub")
        self.assertIsNotNone(folder_menu)
        self.assertTrue(any("本次忽略此目录" in act.text() for act in folder_menu.actions()))
        folder_menu.deleteLater()
        window.ctx_use_left_button.click()
        QApplication.processEvents()
        self.assertEqual(window.model.actions()["conflict.txt"], Action.LEFT_TO_RIGHT)

        # Ignore ALL items -> empty state points user directly to "查看本次忽略".
        window.model.set_folder_ignored("", True)
        QApplication.processEvents()
        self.assertEqual(window.proxy.rowCount(), 0)
        self.assertEqual(window.empty_title.text(), "当前差异均已本次忽略")
        self.assertEqual(window.clear_filters_button.text(), "查看本次忽略")
        window.clear_filters_button.click()
        QApplication.processEvents()
        self.assertEqual(window.proxy.category, "ignored")
        self.assertEqual(window.proxy.rowCount(), 4)

        # Restore all, ignore only `skip-me.txt`, then apply sync -> `skip-me.txt` stays skipped and uncopied.
        window.restore_ignored_button.click()
        QApplication.processEvents()
        skip_row = next(
            r for r in range(window.model.rowCount())
            if window.model.difference_at(r).relative_path == "skip-me.txt"
        )
        window.model.set_rows_ignored([skip_row], True)
        QApplication.processEvents()
        result = apply_sync(plan, window.model.actions(), backup)
        window._sync_finished(result)
        QApplication.processEvents()
        self.assertTrue((right / "keep.txt").is_file())
        self.assertFalse((right / "skip-me.txt").exists())
        self.assertEqual(window.proxy.rowCount(), 4)  # full audit table restored after sync
        self.assertIn("已设为本次忽略", window.model.index(skip_row, 3).data(Qt.ItemDataRole.ToolTipRole))

    def test_continue_remaining_supports_batched_sync_without_rescan(self):
        import sync_qt

        left, right, backup = self.base / "left_b", self.base / "right_b", self.base / "backups_b"
        left.mkdir()
        right.mkdir()
        (left / "a.txt").write_bytes(b"aaa")
        (left / "b.txt").write_bytes(b"bbb")
        (left / "c.txt").write_bytes(b"ccc")
        (left / "conflict.txt").write_bytes(b"left-v")
        (right / "conflict.txt").write_bytes(b"right-v")
        same_ts = 1_700_000_000
        os.utime(left / "conflict.txt", (same_ts, same_ts))
        os.utime(right / "conflict.txt", (same_ts, same_ts))

        plan = scan(left, right, backup_dir=backup)
        window = sync_qt.SyncWindow(backup_dir=backup)
        self.addCleanup(window.close)
        window.show()
        window._show_plan(plan)
        QApplication.processEvents()

        # Batch 1: keep `a.txt` checked, uncheck `b.txt`, session-ignore `c.txt`, leave `conflict.txt` pending.
        row_of = lambda name: next(
            r for r in range(window.model.rowCount()) if window.model.difference_at(r).relative_path == name
        )
        window.model.set_included(row_of("b.txt"), False)
        window.model.set_rows_ignored([row_of("c.txt")], True)
        QApplication.processEvents()

        res1 = apply_sync(window.plan, window.model.actions(), backup)
        window._sync_finished(res1)
        window._refresh_controls()
        QApplication.processEvents()
        self.assertTrue((right / "a.txt").is_file())
        self.assertFalse((right / "b.txt").exists())
        self.assertFalse((right / "c.txt").exists())
        self.assertTrue(window.continue_remaining_button.isVisible())
        self.assertEqual(window.continue_remaining_button.text(), "继续处理剩余 (3)")

        # Click "继续处理剩余 (3)" -> `a.txt` dropped, states of `b.txt`/`c.txt`/`conflict.txt` preserved.
        window.continue_remaining_button.click()
        QApplication.processEvents()
        self.assertFalse(window.plan_applied)
        self.assertFalse(window.continue_remaining_button.isVisible())
        self.assertEqual(len(window.plan.differences), 3)
        self.assertEqual(window.plan.identical_count, 1)
        self.assertFalse(window.model.is_included(row_of("b.txt")))
        self.assertTrue(window.model.is_ignored(row_of("c.txt")))
        self.assertTrue(window.model.needs_decision(row_of("conflict.txt")))

        # Batch 2: check `b.txt` and resolve `conflict.txt` -> sync without rescanning!
        window.model.set_included(row_of("b.txt"), True)
        window.model.set_action(row_of("conflict.txt"), Action.LEFT_TO_RIGHT)
        res2 = apply_sync(window.plan, window.model.actions(), backup)
        window._sync_finished(res2)
        window._refresh_controls()
        QApplication.processEvents()
        self.assertTrue((right / "b.txt").is_file())
        self.assertEqual((right / "conflict.txt").read_bytes(), b"left-v")
        self.assertEqual(window.continue_remaining_button.text(), "继续处理剩余 (1)")

        # Click "继续处理剩余 (1)" -> only session-ignored `c.txt` remains, auto-opens "ignored" tab!
        window.continue_remaining_button.click()
        QApplication.processEvents()
        self.assertEqual(window.proxy.category, "ignored")
        self.assertEqual(window.proxy.rowCount(), 1)
        window.restore_ignored_button.click()
        QApplication.processEvents()
        res3 = apply_sync(window.plan, window.model.actions(), backup)
        window._sync_finished(res3)
        window._refresh_controls()
        QApplication.processEvents()
        self.assertTrue((right / "c.txt").is_file())
        self.assertFalse(window.continue_remaining_button.isVisible())

    def test_preview_filters_scoped_selection_and_sync_results(self):
        import sync_qt

        window = sync_qt.preview_window(self.base)
        self.addCleanup(window.close)
        window.show()
        QApplication.processEvents()

        self.assertEqual(window.model.rowCount(), 8)
        self.assertEqual(window.proxy.rowCount(), 8)
        self.assertTrue(window.home_button.isVisible())
        self.assertTrue(window.clear_selection_button.isVisible())
        self.assertFalse(hasattr(window, "only_visible_button"))
        self.assertFalse(hasattr(window, "toggle_visible_button"))
        # Top-right action buttons use uniform visible bordered styles with text labels.
        for ctrl in (
            window.home_button, window.theme_button, window.log_button,
            window.versions_button, window.about_button,
        ):
            self.assertNotEqual(ctrl.property("role"), "ghost")
            self.assertTrue(ctrl.text())
        self.assertTrue(window.version_button.isVisible())
        self.assertEqual(window.version_button.property("role"), "versionBtn")
        self.assertTrue(window.pending_jump_button.isVisible())
        self.assertIn("2 项待确认", window.pending_jump_button.text())
        self.assertTrue(window.filter_buttons["relocated"].isVisible())
        self.assertEqual(window.filter_buttons["relocated"]._count, 1)
        self.assertTrue(window.align_button.isVisible())

        # Header checkbox toggles only the currently visible rows under a category filter.
        window.filter_buttons["left"].click()
        self.assertEqual(window.proxy.rowCount(), 2)
        self.assertTrue(window.clear_selection_button.isVisible())
        self.assertEqual(window.table.horizontalHeader()._check_state, Qt.CheckState.Checked)
        self.assertFalse(window.table.horizontalHeader()._check_pending)

        window.table.horizontalHeader().toggle_visible_requested.emit()
        self.assertEqual(sum(window.model.counts()[:2]), 4)
        self.assertEqual(window.table.horizontalHeader()._check_state, Qt.CheckState.Unchecked)
        window.table.horizontalHeader().toggle_visible_requested.emit()
        self.assertEqual(sum(window.model.counts()[:2]), 6)
        self.assertEqual(window.table.horizontalHeader()._check_state, Qt.CheckState.Checked)

        # Clearing all selections while filtered keeps only-visible toggling clean.
        window.clear_selection_button.click()
        self.assertEqual(window.model.counts()[:2], (0, 0))
        window.table.horizontalHeader().toggle_visible_requested.emit()
        self.assertEqual(window.model.counts()[:2], (2, 0))
        self.assertEqual(window.sync_button.text(), "确认同步 (2)")

        # Reset restores default plan suggestions.
        window.clear_filters_button.setVisible(False)
        window.reset_button.click()
        self.assertEqual(sum(window.model.counts()[:2]), 6)

        # Clicking the pending badge jumps straight to unresolved rows; header checkbox stays interactive (pending).
        window.folder_tree.setCurrentItem(window.folder_tree.items_by_key["品牌素材"])
        window.search.setText("没有匹配")
        window.pending_jump_button.click()
        self.assertEqual(window.folder_tree.scope, "")
        self.assertEqual(window.search.text(), "")
        self.assertTrue(window.filter_buttons["pending"].isChecked())
        self.assertEqual(window.proxy.rowCount(), 2)
        header = window.table.horizontalHeader()
        self.assertTrue(header._check_enabled)
        self.assertTrue(header._check_pending)
        with mock.patch.object(window, "_show_header_pending_menu") as open_pending_menu:
            header.toggle_visible_requested.emit()
        open_pending_menu.assert_called_once()

        # Relocated filter shows only the relocated pair, searchable by either side's path.
        window.filter_buttons["relocated"].click()
        self.assertEqual(window.proxy.rowCount(), 1)
        self.assertTrue(header._check_enabled)
        self.assertTrue(header._check_pending)
        # Batch resolving visible pending rows via set_rows_action resolves and checks them.
        relocated_rows = window._visible_source_rows()
        window.model.set_rows_action(relocated_rows, Action.ALIGN_RIGHT)
        self.assertEqual(window.model.counts()[4], 1)
        self.assertFalse(header._check_pending)
        self.assertEqual(header._check_state, Qt.CheckState.Checked)
        window.reset_button.click()

        window.search.setText("归档/合同模板")
        self.assertEqual(window.proxy.rowCount(), 1)
        window.search.setText("合同模板.docx")
        self.assertEqual(window.proxy.rowCount(), 1)

        # Searching with no matches exposes the reset button and restores cleanly.
        window.search.setText("不存在的文件")
        self.assertEqual(window.proxy.rowCount(), 0)
        self.assertTrue(window.clear_filters_button.isVisible())
        window.clear_filters_button.click()
        self.assertEqual(window.proxy.rowCount(), 8)
        self.assertTrue(window.filter_buttons["all"].isChecked())

        # Batch align resolves relocated rows; resolving remaining pending clears pending badge.
        window.model.align_relocated(Action.ALIGN_RIGHT)
        self.assertEqual(window.model.counts()[4], 1)
        self.assertEqual(window.model.counts()[3], 1)
        for row in range(window.model.rowCount()):
            if window.model.needs_decision(row):
                self.assertTrue(window.model.set_action(row, Action.LEFT_TO_RIGHT))
        self.assertFalse(window.pending_jump_button.isVisible())

        # Clearing selection on full view unchecks all; header checkbox re-checks all.
        window.clear_selection_button.click()
        self.assertEqual(window.model.counts()[:2], (0, 0))
        self.assertEqual(window.model.counts()[4], 0)
        window.table.horizontalHeader().toggle_visible_requested.emit()
        to_right, to_left, _, _, moves = window.model.counts()
        self.assertEqual(to_right + to_left + moves, 8)
        window.reset_button.click()
        self.assertEqual(window.model.counts()[3], 2)

        # Directory subtree toggle unchecks only items in that directory.
        window.folder_tree.directory_toggled.emit("品牌素材", False)
        self.assertEqual(sum(window.model.counts()[:2]), 5)
        self.assertEqual(
            window.folder_tree.items_by_key[""].checkState(0),
            Qt.CheckState.PartiallyChecked,
        )

        # Executing sync with aligned move populates result counts cleanly.
        window.reset_button.click()
        window.model.align_relocated(Action.ALIGN_RIGHT)
        result = apply_sync(window.plan, window.model.actions(), window.backup_dir)
        self.assertEqual((result.copied, result.moved), (6, 1))
        window._sync_finished(result)
        window._refresh_controls()
        self.assertFalse(window.align_button.isVisible())
        self.assertEqual(window.filter_buttons["all"]._count, 8)
        self.assertEqual(window.filter_buttons["copied"]._count, 7)
        self.assertEqual(window.filter_buttons["skipped"]._count, 1)
        self.assertEqual(window.filter_buttons["review"]._count, 0)

    def test_relocated_scopes_include_both_parents_and_count_shared_ancestors_once(self):
        import sync_qt

        left, right = self.base / "left", self.base / "right"
        (left / "Shared/Drafts").mkdir(parents=True)
        (right / "Shared/Archive").mkdir(parents=True)
        (left / "Shared/Drafts/notes.md").write_text("notes")
        (right / "Shared/Archive/final.md").write_text("notes")
        (left / "Shared/cover.md").write_text("cover")
        (right / "Shared/Archive/front.md").write_text("cover")
        (left / "Shared/extra.txt").write_text("extra")
        window = sync_qt.SyncWindow(backup_dir=self.base / "backup")
        self.addCleanup(window.close)
        window.left_card.set_folder(left)
        window.right_card.set_folder(right)
        window._show_plan(scan(left, right, backup_dir=window.backup_dir))
        tree = window.folder_tree
        self.assertEqual(tree.summaries[""].total, 3)
        self.assertEqual(tree.summaries["shared"].total, 3)
        self.assertEqual(tree.summaries["shared"].direct, 2)
        self.assertEqual(tree.summaries["shared/archive"].direct, 2)
        self.assertEqual(tree.summaries["shared/drafts"].direct, 1)
        tree.setCurrentItem(tree.items_by_key["shared/archive"])
        self.assertEqual(window.proxy.rowCount(), 2)
        self.assertEqual(window.filter_buttons["pending"]._count, 2)
        self.assertEqual(window.model.relocated_counts(tree.scope), (2, 2))
        window.model.align_relocated(Action.ALIGN_RIGHT, tree.scope)
        self.assertEqual(tree.subtree_checks["shared"], (3, 3))
        self.assertEqual(tree.subtree_checks["shared/archive"], (2, 2))
        tree.items_by_key["shared/archive"].setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(tree.subtree_checks["shared"], (1, 3))
        self.assertEqual(tree.subtree_checks["shared/drafts"], (0, 1))
        tree.items_by_key["shared/archive"].setCheckState(0, Qt.CheckState.Checked)
        result = apply_sync(window.plan, window.model.actions(), window.backup_dir)
        self.assertEqual((result.moved, result.copied, result.errors), (2, 1, ()))
        window._sync_finished(result)
        tree.setCurrentItem(tree.items_by_key["shared/archive"])
        self.assertEqual(window.proxy.rowCount(), 2)
        self.assertEqual(window.filter_buttons["copied"]._count, 2)
        tree.setCurrentItem(tree.items_by_key["shared"])
        self.assertEqual(window.filter_buttons["copied"]._count, 3)
        for section in (1, 2):
            self.assertIn("同步前", window.model.headerData(section, Qt.Orientation.Horizontal))
        window._show_plan(scan(left, right, backup_dir=window.backup_dir))
        self.assertNotIn("同步前", window.model.headerData(1, Qt.Orientation.Horizontal))

    def test_qt69_filter_uses_legacy_invalidation(self):
        import sync_qt

        proxy = mock.Mock(spec=["beginFilterChange", "invalidateRowsFilter"])
        sync_qt.PlanFilter.filter_by(proxy, "pending", " FiLe ", "Shared")
        proxy.invalidateRowsFilter.assert_called_once()
        self.assertEqual((proxy.category, proxy.query, proxy.folder_prefix), ("pending", "file", "Shared/"))

    def test_about_dialog_can_be_released_while_update_check_is_running(self):
        import sync_qt
        from PySide6.QtCore import QEvent, QTimer

        window = sync_qt.SyncWindow(backup_dir=self.base / "backups")
        self.addCleanup(window.close)
        window.show()

        def start_and_close():
            dialog = QApplication.activeModalWidget()
            dialog.start_check()
            dialog.reject()

        import qt_dialogs

        with mock.patch.object(qt_dialogs, "Thread") as thread:
            QTimer.singleShot(0, start_and_close)
            window._show_about()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(window.findChildren(sync_qt.AboutDialog), [])
        with mock.patch.object(qt_dialogs, "fetch_latest_release", side_effect=OSError("offline")):
            thread.call_args.kwargs["target"]()
        QApplication.processEvents()

    def test_go_home_and_dark_mode_switching(self):
        import qt_style
        import sync_qt

        window = sync_qt.preview_window(self.base)
        self.addCleanup(window.close)
        window.show()
        QApplication.processEvents()

        # Switch to dark mode and back to light mode dynamically.
        window.set_theme_mode("dark", persist=False)
        self.assertTrue(qt_style.T.is_dark)
        self.assertEqual(window.theme_mode, "dark")
        self.assertEqual(window.theme_button.text(), "深色模式")
        window.set_theme_mode("light", persist=False)
        self.assertFalse(qt_style.T.is_dark)
        self.assertEqual(window.theme_mode, "light")
        self.assertEqual(window.theme_button.text(), "浅色模式")

        # Return to home asks for confirmation before clearing plan and folders.
        self.assertTrue(window.home_button.isVisible())
        with mock.patch.object(window, "_message", return_value=False) as home_cancel:
            window.home_button.click()
        home_cancel.assert_called_once()
        self.assertIsNotNone(window.plan)
        self.assertTrue(window.home_button.isVisible())

        with mock.patch.object(window, "_message", return_value=True) as home_ok:
            window.home_button.click()
        home_ok.assert_called_once()
        self.assertFalse(window.preview)
        self.assertFalse(window.preview_badge.isVisible())
        self.assertIsNone(window.plan)
        self.assertIsNone(window.left_card.folder)
        self.assertIsNone(window.right_card.folder)
        self.assertTrue(window.left_card.pick_button.isEnabled())
        self.assertFalse(window.home_button.isVisible())
        self.assertEqual(window.empty_title.text(), "选择要比较的两个文件夹")

    def test_folder_card_disabled_state_and_empty_cleanup_preserve_guide(self):
        import sync_qt

        window = sync_qt.SyncWindow(backup_dir=self.base / "backups")
        self.addCleanup(window.close)
        window.show()
        QApplication.processEvents()

        self.assertEqual(window.left_card.cursor().shape(), Qt.CursorShape.PointingHandCursor)
        window.left_card.set_interactive(False)
        self.assertEqual(window.left_card.cursor().shape(), Qt.CursorShape.ArrowCursor)
        self.assertFalse(window.left_card.property("hovered"))
        window.left_card.set_interactive(True)
        self.assertEqual(window.left_card.cursor().shape(), Qt.CursorShape.PointingHandCursor)

        with mock.patch.object(window, "_message") as popup:
            window._cleanup_finished(2)
        popup.assert_called_once()
        self.assertNotIn("废纸篓", window.empty_help.full_text)

    def test_nested_dialog_uses_rounded_scrim(self):
        import sync_qt
        from qt_style import RoundedDialog

        window = sync_qt.SyncWindow()
        self.addCleanup(window.close)
        window.show()

        parent_dialog = RoundedDialog(window, "外层弹窗")
        self.addCleanup(parent_dialog.close)
        parent_dialog.show()
        QApplication.processEvents()
        self.assertIsNotNone(parent_dialog._scrim)
        self.assertFalse(parent_dialog._scrim._rounded)

        child_dialog = RoundedDialog(parent_dialog, "内层弹窗")
        self.addCleanup(child_dialog.close)
        child_dialog.show()
        QApplication.processEvents()
        self.assertIsNotNone(child_dialog._scrim)
        self.assertTrue(child_dialog._scrim._rounded)

    def test_identical_scan_shows_verified_count(self):
        import sync_qt

        left, right = self.base / "a", self.base / "b"
        left.mkdir()
        right.mkdir()
        (left / "same.txt").write_bytes(b"hello")
        (right / "same.txt").write_bytes(b"hello")

        window = sync_qt.SyncWindow(backup_dir=self.base / "backups")
        self.addCleanup(window.close)
        self.assertEqual(window.setup_scan_button.text(), "选择文件夹 ①")
        self.assertEqual(window.setup_scan_button.property("role"), "primary")
        self.assertFalse(window.swap_button.isEnabled())
        window.left_card.set_folder(left)
        self.assertEqual(window.setup_scan_button.text(), "选择文件夹 ②")
        self.assertEqual(window.setup_scan_button.property("role"), "primarySide2")
        self.assertTrue(window.swap_button.isEnabled())

        # Swapping with one folder selected moves it cleanly from ① to ② and flips setup CTA back to ①.
        window.swap_button.click()
        self.assertIsNone(window.left_card.folder)
        self.assertEqual(window.right_card.folder, left)
        self.assertEqual(window.setup_scan_button.text(), "选择文件夹 ①")
        self.assertEqual(window.setup_scan_button.property("role"), "primary")

        # Swapping with both folders selected (before scan) swaps immediately without confirmation.
        window.left_card.set_folder(right)
        self.assertEqual((window.left_card.folder, window.right_card.folder), (right, left))
        window.swap_button.click()
        self.assertEqual((window.left_card.folder, window.right_card.folder), (left, right))
        self.assertEqual(window.setup_scan_button.text(), "开始扫描差异")
        self.assertEqual(window.setup_scan_button.property("role"), "primary")

        window._show_plan(scan(left, right, backup_dir=window.backup_dir))
        self.assertEqual(window.empty_title.text(), "两处文件内容一致")
        self.assertIn("1 个文件", window.empty_help.full_text)

        # Swapping after a plan exists asks for confirmation to prevent accidental re-scan loss.
        with mock.patch.object(window, "_message", return_value=False) as confirm_cancel:
            window.swap_button.click()
        confirm_cancel.assert_called_once()
        self.assertIsNotNone(window.plan)
        self.assertEqual((window.left_card.folder, window.right_card.folder), (left, right))

        with mock.patch.object(window, "_message", return_value=True) as confirm_ok:
            window.swap_button.click()
        confirm_ok.assert_called_once()
        self.assertIsNone(window.plan)
        self.assertEqual((window.left_card.folder, window.right_card.folder), (right, left))

    def test_cleanup_feedback_in_active_plan_theme_no_reentry_and_pending_folder(self):
        import qt_folders
        import sync_qt

        window = sync_qt.preview_window(self.base)
        self.addCleanup(window.close)
        window.show()
        QApplication.processEvents()

        # Cleaning backups while viewing an active plan still notifies the user via dialog.
        with mock.patch.object(window, "_message") as popup:
            window._cleanup_finished(1)
            window._refresh_controls()
        popup.assert_called_once()
        self.assertIn("1 批", popup.call_args.args[2])

        with mock.patch.object(window, "_message") as popup_zero:
            window._cleanup_finished(0)
        popup_zero.assert_called_once()
        self.assertIn("没有已完成", popup_zero.call_args.args[2])

        # Switching from dark to system does not re-entrantly rebuild theme twice.
        window.set_theme_mode("dark", persist=False)
        real_apply = sync_qt.apply_theme
        with mock.patch.object(sync_qt, "apply_theme", wraps=real_apply) as apply_spy:
            window.set_theme_mode("system", persist=False)
        self.assertEqual(apply_spy.call_count, 1)

        # A folder containing only pending differences is flagged for amber pending rendering.
        left, right = self.base / "p1", self.base / "p2"
        (left / "待审").mkdir(parents=True)
        (right / "待审").mkdir(parents=True)
        (left / "待审" / "doc.txt").write_bytes(b"aaaa")
        (right / "待审" / "doc.txt").write_bytes(b"bbbb")
        ts = 1_700_000_000
        os.utime(left / "待审" / "doc.txt", (ts, ts))
        os.utime(right / "待审" / "doc.txt", (ts, ts))
        window._show_plan(scan(left, right, backup_dir=window.backup_dir))
        pending_item = window.folder_tree.items_by_key["待审"]
        self.assertTrue(pending_item.data(0, qt_folders._PENDING_ROLE))
        self.assertTrue(window.model.set_action(0, Action.LEFT_TO_RIGHT))
        self.assertFalse(pending_item.data(0, qt_folders._PENDING_ROLE))

        # configure_logging is idempotent and does not stack duplicate handlers.
        import app_runtime

        original_handlers = list(app_runtime.LOG.handlers)
        original_configured = app_runtime._LOGGING_CONFIGURED
        try:
            app_runtime._LOGGING_CONFIGURED = False
            with mock.patch.object(app_runtime, "LOG_FILE", self.base / "test.log"):
                app_runtime.configure_logging()
                handler_count = len(app_runtime.LOG.handlers)
                app_runtime.configure_logging()
                self.assertEqual(len(app_runtime.LOG.handlers), handler_count)
        finally:
            for h in list(app_runtime.LOG.handlers):
                if h not in original_handlers:
                    app_runtime.LOG.removeHandler(h)
                    h.close()
            app_runtime._LOGGING_CONFIGURED = original_configured

    def test_about_dialog_update_states_and_windows_portable_flow(self):
        import app_runtime
        import app_updater
        import qt_dialogs
        import sync_qt

        window = sync_qt.SyncWindow(backup_dir=self.base / "backups")
        self.addCleanup(window.close)
        window.show()
        dialog = sync_qt.AboutDialog(window)
        self.addCleanup(dialog.close)
        dialog.show()
        QApplication.processEvents()

        self.assertEqual(dialog._state, "idle")
        self.assertEqual(dialog.check_button.text(), "检查更新")

        # Up-to-date release transitions cleanly to "up_to_date".
        same_release = app_updater.ReleaseInfo(
            version=sync_qt.APP_VERSION, tag_name=f"v{sync_qt.APP_VERSION}", title=f"OneSync v{sync_qt.APP_VERSION}",
            notes="", published_at="2026-11-28", html_url=app_runtime.APP_RELEASES_URL, assets=(),
        )
        dialog._on_check_completed(same_release, "")
        self.assertEqual(dialog._state, "up_to_date")
        self.assertIn("已是最新", dialog.status_title.full_text)

        # Newer release with matched asset exposes release notes and download button.
        newer = app_updater.ReleaseInfo(
            version="9.9.9",
            tag_name="v9.9.9",
            title="OneSync v9.9.9",
            notes="## OneSync v9.9.9\n\n### 更新内容\n- 修复问题并提升速度。\n",
            published_at="2026-12-01",
            html_url="https://github.com/WTYJ/OneSync/releases/tag/v9.9.9",
            assets=(
                app_updater.ReleaseAsset(
                    name="OneSync-9.9.9-macOS-arm64.zip",
                    download_url="https://github.com/WTYJ/OneSync/releases/download/v9.9.9/OneSync-9.9.9-macOS-arm64.zip",
                    size=25_000_000,
                    sha256="a" * 64,
                ),
                app_updater.ReleaseAsset(
                    name="OneSync-9.9.9-Windows-x64-update.zip",
                    download_url="https://github.com/WTYJ/OneSync/releases/download/v9.9.9/OneSync-9.9.9-Windows-x64-update.zip",
                    size=68_000,
                    sha256="b" * 64,
                ),
            ),
        )
        with mock.patch.object(qt_dialogs, "select_asset", return_value=(newer.assets[0], "download")):
            dialog._on_check_completed(newer, "")
        self.assertEqual(dialog._state, "available")
        self.assertTrue(dialog.notes_box.isVisible())
        self.assertIn("下载新版本", dialog.primary_action_button.text())

        # Downloaded state shows SHA-256 verification and reveal button.
        fake_zip = self.base / "OneSync-9.9.9-macOS-arm64.zip"
        fake_zip.write_bytes(b"zip")
        dialog._on_download_completed("downloaded", fake_zip, "")
        self.assertEqual(dialog._state, "downloaded")
        self.assertIn("SHA-256", dialog.status_title.full_text)

        # Windows portable update mode shows "下载并更新" and transitions cleanly to "applied".
        dialog._portable_launcher = self.base / "一键同步.exe"
        with mock.patch.object(qt_dialogs, "select_asset", return_value=(newer.assets[1], "windows_portable_update")):
            dialog._on_check_completed(newer, "")
        self.assertIn("下载并更新", dialog.primary_action_button.text())
        dialog._on_download_completed("applied", None, "")
        self.assertEqual(dialog._state, "applied")
        self.assertIn("重启", dialog.status_title.full_text)

        # Error state shows clear message and fallback release link.
        dialog._on_check_completed(None, "无法连接 GitHub")
        self.assertEqual(dialog._state, "error")
        self.assertIn("无法连接 GitHub", dialog.status_detail.full_text)
        self.assertTrue(dialog.secondary_action_button.isVisible())


class SyncVersionsTests(unittest.TestCase):
    def test_move_versions_to_trash_only_moves_completed_runs_in_custom_dir(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            completed = root / "run-20261126-a"
            incomplete = root / "run-20261126-b"
            damaged_complete = root / "run-20261126-c"
            other = root / "notes"
            for folder in (completed, incomplete, damaged_complete, other):
                folder.mkdir()
            (completed / ".complete").write_bytes(b"")
            (damaged_complete / ".complete").write_bytes(b"")
            recovery = damaged_complete / "right" / "docs" / ".__oneclicksync-transfer-abc"
            recovery.mkdir(parents=True)
            (recovery / "recovery.txt").write_text("file.txt", encoding="utf-8")

            trashed = []

            class DummySession:
                def __enter__(self):
                    return trashed.append

                def __exit__(self, *args):
                    return False

            session_attr = "_mac_trash_session" if os.name != "nt" else "_windows_trash_session"
            platform_target = "darwin" if os.name != "nt" else sync_versions.sys.platform
            with (
                mock.patch.object(sync_versions.sys, "platform", platform_target),
                mock.patch.object(sync_versions, session_attr, return_value=DummySession()),
            ):
                count = sync_versions.move_versions_to_trash(root)

            self.assertEqual(count, 1)
            self.assertEqual(trashed, [completed])

    def test_backup_listing_and_verified_restore_archives_replaced_current_file(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            left, right, backup = base / "left", base / "right", base / "backups"
            left.mkdir()
            right.mkdir()
            (left / "note.txt").write_bytes(b"v2-from-left")
            (right / "note.txt").write_bytes(b"v1-original")
            os.utime(left / "note.txt", (1_700_000_100, 1_700_000_100))
            os.utime(right / "note.txt", (1_700_000_000, 1_700_000_000))

            plan = scan(left, right, backup_dir=backup)
            apply_sync(plan, {plan.differences[0].key: Action.LEFT_TO_RIGHT}, backup)
            self.assertEqual((right / "note.txt").read_bytes(), b"v2-from-left")

            entries = sync_versions.list_backup_entries(backup)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].relative_path, "note.txt")
            self.assertTrue(entries[0].complete)

            # Modify destination again to v3, then restore v1; v3 must be auto-archived!
            (right / "note.txt").write_bytes(b"v3-user-edited")
            archived_v3 = sync_versions.restore_backup_entry(entries[0], versions_dir=backup)
            self.assertIsNotNone(archived_v3)
            self.assertEqual(archived_v3.read_bytes(), b"v3-user-edited")
            self.assertEqual((right / "note.txt").read_bytes(), b"v1-original")
            self.assertEqual(len(sync_versions.list_backup_entries(backup)), 2)

            # Tampered SHA-256 refuses to restore.
            bad_entry = sync_versions.BackupEntry(**{**entries[0].__dict__, "sha256": "0" * 64})
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                sync_versions.restore_backup_entry(bad_entry, versions_dir=backup)

    def test_restore_rejects_concurrent_edits_and_new_destinations(self):
        import sync_engine
        for already_exists in (True, False):
            with self.subTest(existing=already_exists), TemporaryDirectory() as tmp:
                root = Path(tmp)
                batch = root / "backups/run-test"
                archive = batch / "left/doc"
                archive.parent.mkdir(parents=True)
                archive.write_bytes(b"backup")
                target = root / "doc"
                if already_exists:
                    target.write_bytes(b"original")
                entry = sync_versions.BackupEntry(batch.name, batch, "", "left", "doc", target,
                                                  archive, 6, archive.stat().st_mtime_ns,
                                                  hashlib.sha256(b"backup").hexdigest(), True)
                publish = sync_engine._Transfer.publish

                def save_before_publish(transfer, snapshot=None):
                    if Path(str(transfer.destination)) == target.resolve():
                        target.write_bytes(b"concurrent save")
                    return publish(transfer, snapshot)

                with mock.patch.object(sync_engine._Transfer, "publish", save_before_publish):
                    with self.assertRaises(OSError):
                        sync_versions.restore_backup_entry(entry)
                self.assertEqual(target.read_bytes(), b"concurrent save")
                self.assertEqual(archive.read_bytes(), b"backup")

    def test_restore_sets_manifest_mtime_in_single_pass_and_rejects_dir_or_link_target(self):
        import sync_engine
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch = root / "backups/run-test"
            archive = batch / "left/doc.txt"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b"backup-body")
            desired_mtime_ns = 1_700_000_000_000_000_000
            sha = hashlib.sha256(b"backup-body").hexdigest()

            target = root / "doc.txt"
            entry = sync_versions.BackupEntry(
                batch.name, batch, "", "left", "doc.txt", target, archive, 11, desired_mtime_ns, sha, True,
            )
            opened_flags = []
            orig_open_fd = sync_engine._PinnedFile.open_fd

            def spy_open_fd(pinned, flags, mode=0o600):
                opened_flags.append(flags)
                return orig_open_fd(pinned, flags, mode)

            with mock.patch.object(sync_engine._PinnedFile, "open_fd", spy_open_fd):
                sync_versions.restore_backup_entry(entry)
            self.assertEqual(target.read_bytes(), b"backup-body")
            self.assertEqual(target.stat().st_mtime_ns, desired_mtime_ns)
            self.assertNotIn(os.O_RDWR, opened_flags)

            dir_target = root / "occupied-dir"
            dir_target.mkdir()
            dir_entry = sync_versions.BackupEntry(
                batch.name, batch, "", "left", "doc.txt", dir_target, archive, 11, desired_mtime_ns, sha, True,
            )
            with self.assertRaisesRegex(OSError, "文件夹或符号链接"):
                sync_versions.restore_backup_entry(dir_entry)

    def test_bad_manifest_rows_preserve_valid_records_and_identify_batch(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch = root / "run-example"
            archive = batch / "right/doc"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b"hello")
            good = dict(type="file", side="right", backup_path="right/doc", relative_path="doc",
                        source_path=str(root / "doc"), sha256=hashlib.sha256(b"hello").hexdigest())
            records = [dict(good, size=None), dict(good, relative_path="../outside"),
                       dict(good, backup_path="../outside"), good]
            (batch / "清单.jsonl").write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            warnings = []
            entries = sync_versions.list_backup_entries(root, warnings=warnings)
            self.assertEqual([entry.relative_path for entry in entries], ["doc"])
            self.assertEqual(len(warnings), 3)
            self.assertTrue(all(batch.name in message for message in warnings))

    def test_prune_old_logs_retains_latest_sessions_and_preserves_active_file(self):
        import app_runtime

        with TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            active = log_dir / "active.log"
            active.write_text("current", encoding="utf-8")
            created = []
            for idx in range(6):
                p = log_dir / f"20261129-00000{idx}.log"
                p.write_text(f"log-{idx}", encoding="utf-8")
                os.utime(p, (1_700_000_000 + idx, 1_700_000_000 + idx))
                created.append(p)
            removed = app_runtime.prune_old_logs(log_dir, keep=4, preserve=active)
            self.assertEqual(removed, 3)
            self.assertTrue(active.is_file())
            remaining = sorted(p.name for p in log_dir.glob("2026*.log"))
            self.assertEqual(remaining, [p.name for p in created[3:]])

    def test_windows_trash_session_batches_multiple_folders_into_one_operation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            b1, b2 = root / "run-1", root / "run-2"
            b1.mkdir()
            b2.mkdir()
            calls = []

            class FakeWinDLL:
                def __init__(self, name):
                    self.name = name
                    self.CoInitializeEx = mock.Mock(side_effect=self._co_init)
                    self.CoCreateInstance = mock.Mock(side_effect=self._co_create)
                    self.CoUninitialize = mock.Mock(side_effect=lambda: calls.append("CoUninitialize"))
                    self.SHCreateItemFromParsingName = mock.Mock(side_effect=self._sh_create)

                def _co_init(self, _pv, _coinit):
                    calls.append("CoInitializeEx")
                    return sync_versions._RPC_E_CHANGED_MODE  # Already MTA: must not fail or CoUninitialize

                def _co_create(self, _clsid, _unk, _ctx, _iid, out_ptr):
                    calls.append("CoCreateInstance")
                    out_ptr._obj.value = 1001
                    return 0

                def _sh_create(self, path_str, _ctx, _iid, out_ptr):
                    calls.append(("SHCreateItem", path_str))
                    out_ptr._obj.value = 2002
                    return 0

            def fake_vtable_call(_obj, index, _res_type, _arg_types, *args):
                calls.append(("vtable", index, args))
                if index == 21:  # PerformOperations
                    b1.rmdir()
                    b2.rmdir()
                elif index == 22:  # GetAnyOperationsAborted
                    args[0]._obj.value = 0
                return 0

            fake_wintypes = mock.MagicMock()
            fake_wintypes.BOOL = sync_versions.ctypes.c_int
            fake_wintypes.DWORD = sync_versions.ctypes.c_uint32
            fake_wintypes.ULONG = sync_versions.ctypes.c_uint32
            fake_wintypes.HWND = sync_versions.ctypes.c_void_p
            fake_wintypes.LPCWSTR = sync_versions.ctypes.c_wchar_p

            with (mock.patch.object(sync_versions.ctypes, "WinDLL", side_effect=FakeWinDLL, create=True),
                  mock.patch.dict("sys.modules", {"ctypes.wintypes": fake_wintypes}),
                  mock.patch.object(sync_versions.ctypes, "cast") as fake_cast):
                # Intercept `call()` vtable dispatch cleanly via WINFUNCTYPE replacement.
                def fake_winfunctype(res_type, *arg_types):
                    def wrapper(func_tag):
                        index = func_tag
                        return lambda obj, *a: fake_vtable_call(obj, index, res_type, arg_types, *a)
                    return wrapper

                fake_cast.return_value.contents = list(range(30))
                with mock.patch.object(sync_versions.ctypes, "WINFUNCTYPE", side_effect=fake_winfunctype, create=True):
                    with sync_versions._windows_trash_session(owner_hwnd=999) as move_item:
                        move_item(b1)
                        move_item(b2)

            vtable_indices = [entry[1] for entry in calls if isinstance(entry, tuple) and entry[0] == "vtable"]
            self.assertEqual(vtable_indices.count(18), 2)  # 2 DeleteItem calls queued
            self.assertEqual(vtable_indices.count(21), 1)  # Only 1 PerformOperations transaction!
            self.assertIn(6, vtable_indices)               # SetOwnerWindow bound
            self.assertNotIn("CoUninitialize", calls)      # Balanced when RPC_E_CHANGED_MODE

    @unittest.skipIf(QApplication is None, "PySide6 is not installed in this Python environment")
    def test_renamed_relocation_multiselect_space_recent_ignore_and_dialogs(self):
        import qt_dialogs
        import qt_style
        import sync_qt

        _app = QApplication.instance() or sync_qt.create_application("light")
        sync_qt.apply_theme(_app, "light")

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            settings_path = base / "settings.json"
            with mock.patch.object(qt_style, "SETTINGS_FILE", settings_path):
                qt_style.save_recent_pair("/tmp/a", "/tmp/b")
                qt_style.save_ignore_patterns(("~$*", ".git/"))
                self.assertEqual(qt_style.load_recent_pairs(), [("/tmp/a", "/tmp/b")])
                self.assertEqual(qt_style.load_ignore_patterns(), ("~$*", ".git/"))

                left, right, backup = base / "l", base / "r", base / "b"
                left.mkdir()
                right.mkdir()
                (left / "合同-最终版.docx").write_bytes(b"contract-content")
                (right / "合同-草稿.docx").write_bytes(b"contract-content")
                (left / "a.txt").write_bytes(b"1")
                (left / "b.txt").write_bytes(b"2")
                (left / "~$ignored.docx").write_bytes(b"lock")

                window = sync_qt.SyncWindow(backup_dir=backup)
                self.addCleanup(window.close)
                window.left_card.set_folder(left)
                window.right_card.set_folder(right)
                plan = scan(left, right, backup_dir=backup, ignore_patterns=window.ignore_patterns)
                window._show_plan(plan, select_filename="合同-最终版.docx")

                # Renamed relocated item shows both names in table primary text and detail bar.
                self.assertEqual(window.model.rowCount(), 3)
                self.assertIn("合同-最终版.docx", window.detail_text.full_text)
                self.assertIn("合同-草稿.docx", window.detail_text.full_text)

                # Multi-row selection + Space toggle unchecks and re-checks selected ready rows.
                window.filter_buttons["left"].click()
                self.assertEqual(window.proxy.rowCount(), 2)
                window.table.selectAll()
                window._toggle_selected_rows()
                self.assertEqual(window.model.counts()[0], 0)
                window._toggle_selected_rows()
                self.assertEqual(window.model.counts()[0], 2)

                # LogDialog and IgnoreRulesDialog instantiate and operate cleanly.
                log_file = base / "session.log"
                log_file.write_text("hello log", encoding="utf-8")
                log_dlg = qt_dialogs.LogDialog(window, log_file=log_file, log_dir=base)
                self.addCleanup(log_dlg.close)
                self.assertIn("hello log", log_dlg.viewer.toPlainText())

                ign_dlg = qt_dialogs.IgnoreRulesDialog(window, window.ignore_patterns)
                self.addCleanup(ign_dlg.close)
                ign_dlg._append_preset(("*.tmp",))
                ign_dlg._save()
                self.assertIn("*.tmp", ign_dlg.result_patterns)


if __name__ == "__main__":
    unittest.main()
