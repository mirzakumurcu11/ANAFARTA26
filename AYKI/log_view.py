from datetime import datetime

from PyQt6.QtWidgets import QListWidget


class LogView(QListWidget):
    def append_line(self, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.addItem(f"[{stamp}] {text}")
        self.scrollToBottom()

