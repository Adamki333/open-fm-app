"""Rysuje ikonę aplikacji dla macOS (openfm.icns) – to samo logo co w oknie, na ciemnym kaflu."""
import subprocess
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

ROOT = Path(__file__).resolve().parent


def draw(size):
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 1024, size / 1024)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#18181d"))
    p.drawRoundedRect(QRectF(100, 100, 824, 824), 185, 185)  # siatka ikon macOS
    c, r = QPointF(512, 512), 300
    for color, k in (("#ef0025", 1), ("#000000", .65), ("#d8d8d8", .2)):
        p.setBrush(QColor(color))
        p.drawEllipse(c, r * k, r * k)
    p.end()
    return img


def main():
    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    iconset = ROOT / "openfm.iconset"
    iconset.mkdir(exist_ok=True)
    for s in (16, 32, 128, 256, 512):
        draw(s).save(str(iconset / f"icon_{s}x{s}.png"))
        draw(2 * s).save(str(iconset / f"icon_{s}x{s}@2x.png"))
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(ROOT / "openfm.icns")], check=True)


if __name__ == "__main__":
    main()
