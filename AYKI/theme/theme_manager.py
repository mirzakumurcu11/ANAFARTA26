APP_QSS = """
* {
    font-family: 'Space Grotesk', 'Bahnschrift', 'Segoe UI', sans-serif;
    font-size: 11pt;
    color: #FAFAFA;
}

QMainWindow, QWidget {
    background-color: #09090B;
}

#overlayButtons {
    background: rgba(9, 9, 11, 220);
    border: 2px solid #3F3F46;
    border-radius: 0px;
}

QGroupBox {
    font-weight: 700;
    border: 2px solid #3F3F46;
    border-radius: 0px;
    margin-top: 16px;
    background: #111318;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 2px 8px;
    background: #11385f;
    color: #f4f8ff;
    border-radius: 0px;
}

QPushButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0b2a4a, stop:1 #1a3f66);
    color: #FAFAFA;
    border: 2px solid #3F3F46;
    border-radius: 0px;
    padding: 9px 16px;
    font-weight: 700;
}

QPushButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #14426e, stop:1 #255d90);
    color: #FAFAFA;
    border-color: #2f6ea7;
}

QPushButton:pressed {
    background: #0f3356;
    color: #FAFAFA;
}

QPushButton:checked {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #12395f, stop:1 #215380);
    color: #FAFAFA;
    border-color: #2d679a;
}

#mapOverlayBtn {
    font-size: 10pt;
    padding: 4px 8px;
    border-width: 1px;
}

QScrollBar:vertical {
    background: #0b1016;
    width: 12px;
    margin: 2px 0 2px 0;
    border: 1px solid #1e2a36;
}

QScrollBar::handle:vertical {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #1d4f7f, stop:1 #2a6ca7);
    min-height: 24px;
    border: 1px solid #3b6f9e;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    background: #0f3356;
    height: 10px;
    border: 1px solid #2d679a;
}

QScrollBar::up-arrow:vertical,
QScrollBar::down-arrow:vertical {
    width: 7px;
    height: 7px;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: #0b1016;
}

QScrollBar:horizontal {
    background: #0b1016;
    height: 12px;
    margin: 0 2px 0 2px;
    border: 1px solid #1e2a36;
}

QScrollBar::handle:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1d4f7f, stop:1 #2a6ca7);
    min-width: 24px;
    border: 1px solid #3b6f9e;
}

QScrollBar::add-line:horizontal,
QScrollBar::sub-line:horizontal {
    background: #0f3356;
    width: 10px;
    border: 1px solid #2d679a;
}

QScrollBar::left-arrow:horizontal,
QScrollBar::right-arrow:horizontal {
    width: 7px;
    height: 7px;
}

QScrollBar::add-page:horizontal,
QScrollBar::sub-page:horizontal {
    background: #0b1016;
}

QLineEdit, QSpinBox, QDoubleSpinBox, QTextEdit, QListWidget {
    background: #0d0f14;
    border: 2px solid #3F3F46;
    border-radius: 0px;
    padding: 6px;
    selection-background-color: #1b4f80;
    selection-color: #ffffff;
}

QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    width: 0px;
    height: 0px;
    border: none;
    background: none;
}

QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus, QListWidget:focus {
    border-color: #2d679a;
}

QDockWidget {
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
    font-weight: 700;
}

QDockWidget::title {
    background: #ffffff;
    color: #000000;
    text-align: left;
    padding-left: 8px;
    height: 26px;
}

QTextEdit, QListWidget {
    selection-background-color: #1b4f80;
    selection-color: #ffffff;
}

QTabWidget::pane {
    border: 2px solid #3F3F46;
    border-radius: 0px;
    background: #09090B;
}

QTabBar::tab {
    background: #09090B;
    color: #A1A1AA;
    border: 2px solid #3F3F46;
    border-bottom: none;
    border-radius: 0px;
    padding: 8px 28px 8px 12px;
    margin-right: 2px;
}

QTabBar::tab:selected {
    background: #184873;
    color: #ffffff;
    border-color: #2d679a;
}

QTabBar::tab:hover {
    color: #e0e0e0;
}

QTabBar::close-button {
    subcontrol-origin: padding;
    subcontrol-position: right center;
    margin-right: 6px;
    width: 14px;
    height: 14px;
    border-radius: 0px;
    background: #09090B;
}

QTabBar::close-button:hover {
    background: #ef476f;
}

QTabBar::close-button:pressed {
    background: #cc2244;
}

QSplitter::handle {
    background: #3F3F46;
    width: 4px;
    height: 2px;
    margin: 0;
    padding: 0;
}

QLabel {
    color: #FAFAFA;
}

#heroPanel {
    border-top: 2px solid #3F3F46;
    border-bottom: 2px solid #3F3F46;
    background: #09090B;
}

#heroTitle {
    font-size: 27px;
    font-weight: 800;
    color: #FAFAFA;
}

#heroWord {
    font-size: 25px;
    font-weight: 800;
    color: #2d679a;
}

#panelTitle {
    font-size: 30px;
    font-weight: 800;
    color: #FAFAFA;
}

#panelMeta {
    font-size: 13px;
    font-weight: 700;
    color: #A1A1AA;
}
"""


def apply_app_theme(app) -> None:
    app.setStyleSheet(APP_QSS)
