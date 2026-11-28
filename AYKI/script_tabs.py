import os

from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class ScriptTab(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = QProcess(self)
        self.script_path = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.select_btn = QPushButton("Select Script")
        self.start_btn = QPushButton("Start")
        self.clear_btn = QPushButton("Clear")
        self.path_label = QLabel("No script selected")
        self.path_label.setStyleSheet("color: #A1A1AA; font-size: 10pt;")
        row.addWidget(self.select_btn)
        row.addWidget(self.start_btn)
        row.addWidget(self.clear_btn)
        row.addWidget(self.path_label, 1)
        root.addLayout(row)

        self.terminal = QTextEdit()
        self.terminal.setReadOnly(True)
        self.terminal.setMinimumHeight(160)
        self.terminal.setStyleSheet(
            "QTextEdit {"
            " background: #050508;"
            " color: #E0E0E0;"
            " border: 2px solid #3F3F46;"
            " border-radius: 0px;"
            " padding: 6px;"
            " font-family: 'Space Grotesk','Segoe UI',sans-serif;"
            " font-weight: 600;"  # SemiBold (SpaceGrotesk-SemiBold.otf)
            " font-size: 10pt;"
            "}"
        )
        root.addWidget(self.terminal, 1)

        self.select_btn.clicked.connect(self.select_script)
        self.start_btn.clicked.connect(self.toggle_script)
        self.clear_btn.clicked.connect(self.terminal.clear)
        self.process.readyReadStandardOutput.connect(self._on_stdout)
        self.process.readyReadStandardError.connect(self._on_stderr)
        self.process.finished.connect(self._on_finished)
        self.process.errorOccurred.connect(self._on_error)

    def select_script(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select Python Script", "", "Python (*.py)")
        if path:
            self.script_path = path
            self.path_label.setText(os.path.basename(path))
            self.path_label.setToolTip(path)

    def toggle_script(self):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self._stop_process()
            self.start_btn.setText("Start")
            return

        if not self.script_path:
            return

        self.terminal.clear()
        # Merge stdout+stderr into a single channel for correct interleaving.
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        # Force unbuffered + UTF-8 output for real-time terminal display.
        # Without these, Windows subprocesses use cp1254 and buffer lines,
        # causing garbled Turkish characters and invisible output.
        env = self.process.processEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUTF8", "1")
        self.process.setProcessEnvironment(env)
        self.process.start("python", ["-u", "-X", "utf8", self.script_path])
        self.start_btn.setText("Stop")

    def _append_terminal(self, text: str):
        """Smart-scroll: auto-follow bottom unless user has scrolled up."""
        if not text:
            return
        vbar = self.terminal.verticalScrollBar()
        at_bottom = vbar is None or (vbar.value() >= vbar.maximum() - 3)

        # Move to end, insert, restore scroll position if user was reading history.
        cursor = self.terminal.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.terminal.setTextCursor(cursor)
        self.terminal.insertPlainText(text + "\n")

        if at_bottom:
            vbar.setValue(vbar.maximum())

    def _on_stdout(self):
        data = self.process.readAllStandardOutput()
        if data:
            text = data.data().decode("utf-8", errors="replace")
            self._append_terminal(text.rstrip())

    def _on_stderr(self):
        data = self.process.readAllStandardError()
        if data:
            text = data.data().decode("utf-8", errors="replace")
            self._append_terminal(text.rstrip())

    def _on_error(self, error):
        self.terminal.append(f"[ERROR] Process error: {error}")

    def stop(self):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self._stop_process()

    def _stop_process(self):
        self.process.terminate()
        if not self.process.waitForFinished(500):
            self.process.kill()
            self.process.waitForFinished(1000)

    def _on_finished(self, *args):
        self.start_btn.setText("Start")


class ScriptTabs(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.add_btn = QPushButton("＋ New")
        self.add_btn.setFixedHeight(28)
        self.add_btn.setStyleSheet(
            "QPushButton {"
            " font-size: 10pt;"
            " font-weight: 700;"
            " padding: 4px 12px;"
            "}"
        )
        self.add_btn.setToolTip("Add a new script terminal tab")

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.setCornerWidget(self.add_btn, Qt.Corner.TopRightCorner)
        self.tabs.tabCloseRequested.connect(self.close_tab)

        root.addWidget(self.tabs)

        self.add_btn.clicked.connect(self.add_tab)
        self.add_tab()

    def add_tab(self):
        tab = ScriptTab(self)
        idx = self.tabs.addTab(tab, f"Terminal {self.tabs.count() + 1}")
        self.tabs.setCurrentIndex(idx)

    def close_tab(self, index: int):
        if self.tabs.count() <= 1:
            return
        tab = self.tabs.widget(index)
        if isinstance(tab, ScriptTab):
            tab.stop()
        self.tabs.removeTab(index)

    def stop_all(self):
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if isinstance(tab, ScriptTab):
                tab.stop()

