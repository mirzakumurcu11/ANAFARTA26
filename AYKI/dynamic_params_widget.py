"""
Dynamic custom parameters widget — UI'dan + ile parametre ekle/sil,
her biri spinbox (number) veya checkbox (bool).
Mouse wheel değer değiştirmez. Default değer kaydedilir.
"""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class _NoWheelSpin(QDoubleSpinBox):
    """Mouse wheel ile değer değişimini engelleyen spinbox."""
    def wheelEvent(self, ev):
        ev.ignore()


class _DragHandle(QLabel):
    """Satırın solundaki sürükleme tutamacı — basılı tutup sürükleyerek
    satırın listedeki sırası değiştirilir."""

    def __init__(self, row_index_getter, on_drag_move, on_drag_end):
        super().__init__("⠿")
        self._row_index_getter = row_index_getter
        self._on_drag_move = on_drag_move
        self._on_drag_end = on_drag_end
        self._dragging = False
        self.setFixedSize(14, 20)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setStyleSheet(
            "color: #52525b; background: transparent; font-size: 10pt;")

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._dragging:
            self._on_drag_move(self._row_index_getter(),
                               ev.globalPosition().y())
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._dragging:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._on_drag_end()
            ev.accept()
            return
        super().mouseReleaseEvent(ev)


class DynamicParamsWidget(QWidget):
    """Dinamik parametre listesi — number / bool tipleri, default değer kaydı."""

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self._rows: list = []  # {name, widget, type, row_widget}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Ekleme satırı ──────────────────────────────────────────────
        add_row = QHBoxLayout()
        add_row.setContentsMargins(4, 4, 4, 4)
        add_row.setSpacing(3)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("param adı")
        self.name_edit.setStyleSheet(
            "QLineEdit { color: #d4d4d8; background: #18181b;"
            " border: 1px solid #3f3f46; padding: 2px 4px; font-size: 9pt; }")
        add_row.addWidget(self.name_edit, 1)

        self.type_combo = QComboBox()
        self.type_combo.addItems(["number", "bool"])
        self.type_combo.setFixedWidth(62)
        self.type_combo.setStyleSheet(
            "QComboBox { color: #d4d4d8; background: #18181b;"
            " border: 1px solid #3f3f46; padding: 1px 3px; font-size: 8pt; }"
            "QComboBox::drop-down { border: none; }"
            "QComboBox QAbstractItemView { background: #18181b; color: #d4d4d8; }")
        add_row.addWidget(self.type_combo)

        self.add_btn = QPushButton("+")
        self.add_btn.setFixedSize(24, 24)
        self.add_btn.setStyleSheet(
            "QPushButton { font-weight: 900; font-size: 10pt; color: #4ade80;"
            " background: #18181b; border: 1px solid #3f3f46; }"
            "QPushButton:hover { background: #1f3a2a; border-color: #4ade80; }")
        self.add_btn.clicked.connect(self._add_param)
        self.name_edit.returnPressed.connect(self._add_param)
        add_row.addWidget(self.add_btn)

        root.addLayout(add_row)

        # ── Parametre listesi ───────────────────────────────────────────
        self._list_layout = QVBoxLayout()
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(2)
        root.addLayout(self._list_layout, 1)
        root.addStretch()

        # ── Mevcut custom_params'ları yükle ───────────────────────────
        for p in state.custom_params:
            if isinstance(p, dict) and "name" in p:
                ptype = p.get("type", "number")
                if ptype == "sep" or not p.get("name"):
                    # Görsel ayırıcı satır — boş alan olarak geri yüklenir
                    self._add_row("", 0.0, 0.0, "sep")
                    continue
                dflt = p.get("default", 0)
                # Açılışta değer = default ile başla
                val = dflt
                self._add_row(p["name"], val, dflt, ptype)
        # Açılışta state'e ilk değerleri yaz (broadcast'e dahil olsun)
        if self._rows:
            self._save_to_state()

    def _add_param(self) -> None:
        name = self.name_edit.text().strip()
        ptype = self.type_combo.currentText()
        if not name:
            # Boş ad → görsel ayırıcı satır (param olarak YAYINLANMAZ;
            # kaydedilir ve yeniden açılışta listede kalır).
            self._add_row("", 0.0, 0.0, "sep")
            self._save_to_state()
            return
        for row in self._rows:
            if row["name"] == name:
                return
        dflt = 0.0
        self._add_row(name, 0.0, dflt, ptype)
        self.name_edit.clear()
        self._save_to_state()

    def _add_row(self, name: str, val: float, default_val: float, ptype: str) -> None:
        row_wrap = QWidget()
        row_layout = QHBoxLayout(row_wrap)
        row_layout.setContentsMargins(4, 0, 4, 0)
        row_layout.setSpacing(3)

        row_entry = {"name": name, "widget": None, "type": ptype,
                     "default_widget": None, "row": row_wrap}

        # ── Sol tutamaç: tutup sürükleyerek satır sırası değiştirilebilir ──
        handle = _DragHandle(
            lambda: self._row_index(row_entry),
            self._on_drag_move,
            self._on_drag_end,
        )
        row_layout.addWidget(handle)

        if ptype == "sep":
            # Boş satır — görsel ayırıcı. Değer widget'ı YOK; listede
            # silinene dek kalır ve hiçbir zaman UDP/broadcast'e çıkmaz.
            spacer = QWidget()
            spacer.setFixedHeight(12)
            spacer.setStyleSheet("background: transparent;")
            row_layout.addWidget(spacer, 1)
            widget = None
            default_widget = None
        else:
            lbl = QLabel(name)
            lbl.setStyleSheet(
                "color: #a1a1aa; font-size: 9pt; font-weight: 600;"
                " background: transparent; min-width: 100px;")
            row_layout.addWidget(lbl)

            if ptype == "bool":
                cb = QCheckBox()
                cb.setChecked(bool(val >= 0.5))
                cb.setStyleSheet("color:#d4d4d8;background:transparent;")
                cb.toggled.connect(lambda v, n=name: self._on_value_changed(n, v))
                row_layout.addWidget(cb)
                widget = cb
                # Default bool
                def_lbl = QLabel("def:")
                def_lbl.setStyleSheet("color:#71717a;font-size:7pt;background:transparent;min-width:22px;")
                row_layout.addWidget(def_lbl)
                def_cb = QCheckBox()
                def_cb.setChecked(bool(default_val >= 0.5))
                def_cb.setStyleSheet("color:#71717a;background:transparent;")
                def_cb.toggled.connect(lambda: self._save_to_state())
                row_layout.addWidget(def_cb)
                default_widget = def_cb
            else:
                spin = _NoWheelSpin()
                spin.setRange(-99999, 99999)
                spin.setDecimals(5)
                spin.setValue(float(val))
                spin.setStyleSheet(
                    "QDoubleSpinBox { color: #d4d4d8; background: #18181b;"
                    " border: 1px solid #3f3f46; padding: 2px 3px; font-size: 9pt; }")
                spin.valueChanged.connect(lambda v, n=name: self._on_value_changed(n, v))
                row_layout.addWidget(spin, 1)
                widget = spin
                # Default number
                def_lbl = QLabel("def:")
                def_lbl.setStyleSheet("color:#71717a;font-size:7pt;background:transparent;min-width:22px;")
                row_layout.addWidget(def_lbl)
                def_spin = _NoWheelSpin()
                def_spin.setRange(-99999, 99999)
                def_spin.setDecimals(5)
                def_spin.setValue(float(default_val))
                def_spin.setFixedWidth(62)
                def_spin.setStyleSheet(
                    "QDoubleSpinBox { color: #71717a; background: #18181b;"
                    " border: 1px solid #3f3f46; padding: 1px 2px; font-size: 8pt; }")
                def_spin.valueChanged.connect(lambda: self._save_to_state())
                row_layout.addWidget(def_spin)
                default_widget = def_spin

        del_btn = QPushButton("✕")
        del_btn.setFixedSize(20, 20)
        del_btn.setStyleSheet(
            "QPushButton { font-weight: 700; font-size: 9pt; color: #ef476f;"
            " background: transparent; border: 1px solid #3f3f46; }"
            "QPushButton:hover { background: #2a0000; border-color: #ef476f; }")
        del_btn.clicked.connect(lambda checked, n=name: self._remove_param(n))
        row_layout.addWidget(del_btn)

        self._list_layout.addWidget(row_wrap)
        row_entry["widget"] = widget
        row_entry["default_widget"] = default_widget
        self._rows.append(row_entry)

    def _remove_param(self, name: str) -> None:
        for i, row in enumerate(self._rows):
            if row["name"] == name:
                row["row"].setParent(None)
                self._rows.pop(i)
                break
        self._save_to_state()

    # ── Sürükleme ile sıralama ────────────────────────────────────────
    def _row_index(self, entry) -> int:
        try:
            return self._rows.index(entry)
        except ValueError:
            return -1

    def _on_drag_move(self, row_idx: int, global_y: float) -> None:
        """Sürüklenen satırı, imlecin üzerinde olduğu satırla yer değiştir."""
        if row_idx < 0 or row_idx >= len(self._rows):
            return
        for j, r in enumerate(self._rows):
            if j == row_idx:
                continue
            w = r["row"]
            tl = w.mapToGlobal(w.rect().topLeft())
            br = w.mapToGlobal(w.rect().bottomRight())
            if tl.y() <= global_y <= br.y():
                self._move_row(row_idx, j)
                break

    def _move_row(self, i: int, j: int) -> None:
        entry = self._rows[i]
        w = entry["row"]
        self._list_layout.removeWidget(w)
        self._list_layout.insertWidget(j, w)
        self._rows.pop(i)
        self._rows.insert(j, entry)

    def _on_drag_end(self) -> None:
        self._save_to_state()

    def _on_value_changed(self, name: str, value) -> None:
        self._save_to_state()

    def _save_to_state(self) -> None:
        params = []
        for row in self._rows:
            ptype = row["type"]
            if ptype == "sep":
                # Ayırıcı satır — isimsiz, yayınlanmaz ama sırası korunur
                params.append({"name": "", "value": 0.0, "type": "sep",
                               "default": 0.0})
                continue
            w = row["widget"]
            dw = row["default_widget"]
            if ptype == "bool":
                val = 1.0 if w.isChecked() else 0.0
                dflt = 1.0 if dw.isChecked() else 0.0
            else:
                val = w.value()
                dflt = dw.value()
            params.append({
                "name": row["name"],
                "value": val,
                "type": ptype,
                "default": dflt,
            })
        self.state.custom_params = params
        self.state.save()
