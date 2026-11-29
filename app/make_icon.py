"""
Genera logo.ico: la faccia di Baymax in un cerchio, con sfondo trasparente.
Uso:  py -3.14 make_icon.py
"""
import io
import os

from PIL import Image
from PyQt6.QtCore import QPointF, QBuffer, QIODevice, Qt
from PyQt6.QtGui import QGuiApplication, QImage, QPainter, QColor, QPen, QBrush, QRadialGradient

SIZES = [16, 24, 32, 48, 64, 128, 256]


def draw(size: int) -> Image.Image:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = size / 2
    r = size / 2 - max(0.6, size * 0.01)

    # cerchio bianco con una leggera sfumatura, come la testa di Baymax
    g = QRadialGradient(QPointF(c, c - r * 0.35), r * 1.5)
    g.setColorAt(0.0, QColor("#FFFFFF"))
    g.setColorAt(0.7, QColor("#F1F4F8"))
    g.setColorAt(1.0, QColor("#D9DFE8"))
    p.setBrush(QBrush(g))
    p.setPen(QPen(QColor(150, 160, 175, 90), max(0.8, size * 0.008)))
    p.drawEllipse(QPointF(c, c), r, r)

    # occhi e linea (più spessi nelle icone piccole, così restano leggibili)
    ink = QColor("#15171C")
    ex = r * 0.50
    ey = c + r * 0.04
    er = r * (0.17 if size <= 32 else 0.15)
    lw = max(1.2, r * (0.07 if size <= 32 else 0.045))
    p.setPen(QPen(ink, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(c - ex, ey), QPointF(c + ex, ey))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    p.drawEllipse(QPointF(c - ex, ey), er, er)
    p.drawEllipse(QPointF(c + ex, ey), er, er)
    p.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return Image.open(io.BytesIO(bytes(buf.data()))).convert("RGBA")


def main():
    app = QGuiApplication([])
    here = os.path.dirname(os.path.abspath(__file__))
    images = {s: draw(s) for s in SIZES}
    big = images[256]
    big.save(os.path.join(here, "logo.ico"), format="ICO",
             sizes=[(s, s) for s in SIZES],
             append_images=[images[s] for s in SIZES if s != 256])
    big.save(os.path.join(here, "logo.png"))
    print("Creati logo.ico e logo.png")


if __name__ == "__main__":
    main()
