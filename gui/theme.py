from __future__ import annotations

DARK_STYLE = """
QMainWindow, QWidget {
    background: #111827;
    color: #e5e7eb;
}
QListWidget {
    background: #0f172a;
    border: none;
    padding: 8px;
}
QListWidget::item {
    padding: 10px;
    border-radius: 6px;
}
QListWidget::item:selected {
    background: #2563eb;
    color: white;
}
QGroupBox {
    border: 1px solid #374151;
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 12px;
    font-weight: bold;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
}
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
    background: #1f2937;
    border: 1px solid #4b5563;
    border-radius: 4px;
    padding: 6px;
}
QPushButton {
    background: #374151;
    border-radius: 5px;
    padding: 7px 12px;
}
QPushButton:hover {
    background: #4b5563;
}
QPushButton:disabled {
    color: #6b7280;
}
QProgressBar {
    border: 1px solid #4b5563;
    border-radius: 4px;
    text-align: center;
}
QProgressBar::chunk {
    background: #2563eb;
}
"""
