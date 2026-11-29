import sys
import os
import io
import re
import json
import math
import time
import wave
import random
import subprocess
import tempfile
import urllib.request
from datetime import datetime

import numpy as np

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QLineEdit, QFrame, QScrollArea,
    QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QDialog, QProgressBar,
)
from PyQt6.QtCore import (
    Qt, QThread, pyqtSignal, QTimer, QPropertyAnimation, QVariantAnimation,
    QEasingCurve, QRectF, QPointF, QPoint, QSettings,
    QObject, QBuffer, QByteArray, QIODevice,
)
from PyQt6.QtGui import (
    QFont, QColor, QPainter, QPen, QBrush, QIcon, QLinearGradient,
    QRadialGradient, QFontMetrics, QPainterPath, QCursor, QPolygonF,
    QShortcut, QKeySequence,
)
from PyQt6.QtMultimedia import QMediaDevices, QAudioFormat, QAudioSink, QAudioSource
try:
    from PyQt6.QtMultimedia import QtAudio as _QtAudio
except ImportError:
    from PyQt6.QtMultimedia import QAudio as _QtAudio

from google import genai
from google.genai import types


def env_path() -> str:
    """Percorso del file .env: accanto a gui.py, oppure accanto a Baymax.exe."""
    if getattr(sys, "frozen", False):
        folder = os.path.dirname(sys.executable)
    else:
        folder = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(folder, ".env")


def load_env():
    """Legge il file .env e lo mette nelle variabili d'ambiente."""
    path = env_path()
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()
GEMINI_KEY = os.getenv("GEMINI_API_KEY")
# attempts=1: la libreria di Google non ritenta da sola (altrimenti aspetta fino a un minuto
# prima di dare l'errore); ai tentativi e ai modelli di riserva pensiamo noi, più in fretta.
_HTTP = types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1), timeout=45_000)


class _NoChat:
    """Chat finta usata quando manca la chiave: l'app si apre lo stesso, ma ogni messaggio dà 'chiave mancante'."""
    def send_message(self, *a, **k):
        raise RuntimeError("API key missing")

    def get_history(self, curated=False):
        return []


class _NoClient:
    """Sostituto del client di Gemini quando manca la chiave."""
    class chats:
        @staticmethod
        def create(*a, **k):
            return _NoChat()

    class models:
        @staticmethod
        def generate_content(*a, **k):
            raise RuntimeError("API key missing")


def key_missing() -> bool:
    return not GEMINI_KEY or GEMINI_KEY.startswith("incolla")


def set_key(key: str):
    """Usa questa chiave da subito e ricrea il client di Gemini."""
    global GEMINI_KEY, client
    GEMINI_KEY = (key or "").strip()
    os.environ["GEMINI_API_KEY"] = GEMINI_KEY
    try:
        client = _NoClient() if key_missing() else genai.Client(api_key=GEMINI_KEY, http_options=_HTTP)
    except Exception:
        client = _NoClient()


def save_key(key: str):
    """Salva la chiave nel file .env (tenendo le altre righe) e la attiva."""
    path = env_path()
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            lines = [l.rstrip("\n") for l in f if not l.strip().startswith("GEMINI_API_KEY")]
    lines.append(f"GEMINI_API_KEY={key.strip()}")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError as e:
        print(f"[Baymax] impossibile salvare .env: {e}")
    set_key(key)


client = _NoClient()
set_key(GEMINI_KEY)

MODEL = "gemini-2.5-flash"

# --------------------------------------------------------------------------- #
#  Aggiornamenti
#  Quando pubblichi una nuova versione: alza APP_VERSION qui E AppVersion in
#  installer\BaymaxSetup.iss, ricompila, e crea su GitHub una release con tag
#  "v<versione>" (es. v1.0.1) che contiene BaymaxSetup.exe.
# --------------------------------------------------------------------------- #
APP_VERSION = "1.0.0"
GITHUB_REPO = "baymaxrelease-ctrl/Baymax"
SETUP_ASSET = "BaymaxSetup.exe"

# Se un modello è sovraccarico (errore 503) o ha finito la quota (429),
# Baymax riprova e poi passa al modello successivo della lista.
CHAT_MODELS = [MODEL, "gemini-3.5-flash", "gemini-3.5-flash-lite"]
RETRY_DELAYS = [2, 4]          # secondi di attesa tra un tentativo e l'altro sullo stesso modello


def error_kind(e: Exception) -> str:
    s = str(e)
    low = s.lower()
    if ("api key" in low or "api_key" in low or "401" in s or "UNAUTHENTICATED" in s
            or ("403" in s and "PERMISSION_DENIED" in s)):
        return "auth"
    if "503" in s or "UNAVAILABLE" in s or "overloaded" in low or "high demand" in low:
        return "busy"
    if "504" in s or "DEADLINE_EXCEEDED" in s or "timed out" in low:
        return "busy"          # modello troppo lento: si passa al successivo
    if "429" in s or "RESOURCE_EXHAUSTED" in s or "quota" in low:
        return "quota"
    if any(k in low for k in ("getaddrinfo", "connection", "timed out", "timeout", "network", "ssl")):
        return "network"
    return "other"


FRIENDLY_ERRORS = {
    "auth": "La chiave di Gemini manca o non è valida. Inseriscine una nuova nella finestra che ti apro. 🔑",
    "busy": "I server di Gemini sono molto occupati in questo momento. Riprova tra qualche minuto. 🙏",
    "quota": "Ho finito le richieste gratuite di Gemini per adesso. Riprova più tardi.",
    "network": "Non riesco a collegarmi a internet. Controlla la connessione e riprova.",
    "other": "Ops, qualcosa è andato storto nel collegarmi a Gemini. Riprova tra poco.",
}


def call_with_fallback(models, fn, on_retry=None):
    """
    Prova fn(model) su ogni modello della lista, ritentando sugli errori 'occupato'.
    Restituisce (risultato, modello_usato). Se fallisce tutto, rilancia l'ultimo errore.
    """
    last = None
    for i, model in enumerate(models):
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                return fn(model), model
            except Exception as e:
                last = e
                kind = error_kind(e)
                print(f"[Baymax] {model}: {kind} — {str(e)[:150]}")
                if kind == "busy" and attempt < len(RETRY_DELAYS):
                    if on_retry:
                        on_retry("●  Gemini è occupato, riprovo…")
                    time.sleep(RETRY_DELAYS[attempt])
                    continue
                break
        if error_kind(last) not in ("busy", "quota"):
            break                      # altri errori (es. internet): inutile cambiare modello
        if on_retry and i + 1 < len(models):
            on_retry("●  Provo un altro modello…")
    raise last

SYSTEM_INSTRUCTION = """
Sei un assistente virtuale empatico di nome "Baymax", progettato per l'ascolto attivo e il supporto emotivo.
Valida le emozioni dell'utente, fai domande aperte e proponi brevi esercizi pratici senza fare diagnosi mediche.

IMPORTANTE: Per ogni risposta, devi RESTITUIRMI ESCLUSIVAMENTE un oggetto JSON valido (senza blocchi di codice markdown ```json) con questa struttura precisa:
{
  "risposta": "Il tuo messaggio empatico all'utente",
  "stress": "Basso" / "Medio" / "Alto",
  "umore": "Positivo" / "Neutro" / "Triste" / "Ansioso",
  "stato": "Sereno" / "Preoccupato" / "Riflessivo" / "Sopraffatto"
}
"""

CRISIS_KEYWORDS = [
    "suicidio", "suicidarmi", "voglio morire", "farla finita",
    "autolesionismo", "tagliarmi", "male a me stesso", "non voglio più vivere",
]
CRISIS_RESPONSE = (
    "Mi sembra che tu stia attraversando un momento davvero difficile, e ci tengo alla tua sicurezza. "
    "Non sei solo/a.\n\n"
    "Per favore contatta subito qualcuno che può aiutarti:\n\n"
    "- **Telefono Amico Italia:** 02 2327 2327\n"
    "- **Samaritans Onlus:** 06 77208977\n"
    "- **Emergenza:** 112"
)

QUIT_PHRASE = "sono soddisfatto del trattamento"

# Frasi positive che fanno partire il "pugno... ba-la-la-la"
POSITIVE_WORDS = [
    "grazie", "sto meglio", "mi sento meglio", "sto bene", "mi sento bene",
    "fantastico", "evviva", "ce l'ho fatta", "ti voglio bene", "sei il migliore",
]

SLEEP_AFTER_SECONDS = 120      # dopo quanto tempo di inattività Baymax si addormenta
BATTERY_MINUTES = 30           # in quanti minuti la batteria passa da 100% a quasi scarica

# --- Voce ---------------------------------------------------------------
TTS_MODEL = "gemini-3.8-flash-tts"      # modello che "parla"
TTS_VOICE = "Achird"                    # voce preimpostata di Gemini
TTS_DIRECTION = (                       # note di regia: lo stile della voce (non viene letto)
    "# AUDIO PROFILE\nUn gentile robot infermiere.\n"
    "## DIRECTOR'S NOTES\nStile: calmo, lento, morbido e rassicurante. Ritmo lento, con pause dolci.\n"
    "## TRANSCRIPT\n"
)
ROBOT_VOICE = True                      # leggero effetto "robot morbido"
VOICE_PITCH = -1.0                      # tono in semitoni: + più acuta, - più grave, 0 = originale
VOICE_SPEED = 1.04                      # velocità: 1 = originale, 1.1 = 10% più veloce
TRANSCRIBE_MODEL = "gemini-2.5-flash"   # modello che trascrive i vocali
TRANSCRIBE_PROMPT = (
    "Trascrivi esattamente in italiano ciò che dice la persona in questo audio. "
    "Rispondi solo con la trascrizione, senza virgolette. Se non si sente nessuna voce, non scrivere nulla."
)
MAX_RECORD_SECONDS = 60
TTS_MODELS = [TTS_MODEL, "gemini-3.8-flash-lite-tts",              # voce: principale + riserve
              "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
TRANSCRIBE_MODELS = [TRANSCRIBE_MODEL, "gemini-3.5-flash-lite"]     # vocali: principale + riserva


def check_crisis(text: str) -> bool:
    return any(k in text.lower() for k in CRISIS_KEYWORDS)


def is_positive(text: str) -> bool:
    return any(k in text.lower() for k in POSITIVE_WORDS)


def resource_path(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def ease_out_back(x: float) -> float:
    c1, c3 = 1.70158, 2.70158
    return 1 + c3 * (x - 1) ** 3 + c1 * (x - 1) ** 2


def ease_out_cubic(x: float) -> float:
    return 1 - (1 - x) ** 3


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def mix(c1: str, c2: str, t: float) -> str:
    a, b = QColor(c1), QColor(c2)
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
    ).name()


# --------------------------------------------------------------------------- #
#  Temi
# --------------------------------------------------------------------------- #
LIGHT = {
    "dark": False,
    "bg": "#F3F5F9", "card": "#FFFFFF", "ink": "#1D2230", "muted": "#8B93A7",
    "line": "#E6E9F0", "line_hover": "#CDD3DE",
    "accent": "#E0474C", "accent_hover": "#C93A3F", "accent_soft": "#FDECEC", "accent_off": "#E3B9BB",
    "green": "#2FA36B", "green_soft": "#E9F7F0", "amber": "#E99A2C",
    "scan": "#2BA6E0", "scan_soft": "#E6F5FC",
    "avatar_bg": "#EEF1F7", "scroll": "#D5DAE3", "scroll_hover": "#BCC3D0",
    "crisis_bg": "#FFF5E6", "crisis_ink": "#6B3E00", "crisis_line": "#F3CF93",
    "shadow": 22,
}
DARK = {
    "dark": True,
    "bg": "#12151C", "card": "#1B1F29", "ink": "#E8EBF2", "muted": "#8C95A8",
    "line": "#2A303D", "line_hover": "#3D4555",
    "accent": "#EF5A5F", "accent_hover": "#F27377", "accent_soft": "#3A2226", "accent_off": "#5A3236",
    "green": "#45C285", "green_soft": "#1D3329", "amber": "#F0AA45",
    "scan": "#4CC3F5", "scan_soft": "#17303D",
    "avatar_bg": "#252B37", "scroll": "#343B49", "scroll_hover": "#465062",
    "crisis_bg": "#33281A", "crisis_ink": "#F7D9A8", "crisis_line": "#6B5126",
    "shadow": 80,
}
C = dict(LIGHT)   # tema attivo: viene aggiornato al volo

FONT_UI = ["Segoe UI Variable Text", "Segoe UI", "Arial"]
FONT_DISPLAY = ["Segoe UI Variable Display", "Segoe UI", "Arial"]


def font(size, weight=QFont.Weight.Normal, display=False):
    f = QFont()
    f.setFamilies(FONT_DISPLAY if display else FONT_UI)
    f.setPointSizeF(size)
    f.setWeight(weight)
    return f


_SHADOWS = []


def add_shadow(widget, blur=36, dy=8, strength=1.0):
    eff = QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.strength = strength
    widget.setGraphicsEffect(eff)
    _SHADOWS.append(eff)
    _color_shadow(eff)


def _color_shadow(eff):
    base = (0, 0, 0) if C["dark"] else (24, 34, 64)
    eff.setColor(QColor(*base, int(C["shadow"] * eff.strength)))


def set_dark_titlebar(window, dark: bool):
    """Barra del titolo scura su Windows 10/11."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        value = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            int(window.winId()), 20, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


# --------------------------------------------------------------------------- #
#  Avatar animato
# --------------------------------------------------------------------------- #
class BaymaxAvatar(QWidget):
    """
    La testa di Baymax, disegnata a mano. Sa:
    respirare, sbattere le palpebre, pensare, gonfiarsi/sgonfiarsi, saltellare,
    inclinare la testa, fare la scansione, seguire il mouse, guardare la chat
    mentre scrivi, addormentarsi e avere sonno quando la batteria è scarica.
    """
    sleepChanged = pyqtSignal(bool)

    def __init__(self, size=180, animated=True, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.animated = animated

        self.thinking = False
        self.mood = "normal"          # "normal" oppure "worried"
        self.low_battery = 0.0        # 0 = carico, 1 = scarico (occhi assonnati)
        self.voice_level = 0.0        # 0..1 mentre parla (la linea tra gli occhi vibra)
        self.listen_level = 0.0       # 0..1 mentre ascolta un vocale (anello che pulsa)
        self._voice = 0.0
        self._listen = 0.0
        self.sleeping = False
        self.sleep_after = SLEEP_AFTER_SECONDS

        self._t = 0.0
        self._blink = 0.0
        self._next_blink = random.uniform(2.5, 4.5)
        self._blink_start = None

        self._deflate = 0.0           # 0 = gonfio, 1 = sgonfio
        self._hop = 0.0
        self._tilt = 0.0
        self._scan = -1.0             # -1 = nessuna scansione
        self._sleep = 0.0
        self._look = QPointF(0, 0)
        self._attend_point = None
        self._attend_until = 0.0
        self._last_cursor = None
        self._last_activity = 0.0
        self._anims = {}

        if animated:
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
            self._timer.start(33)

    # ------------------------------------------------------------ comandi
    def _run(self, name, start, end, duration, easing, setter, on_done=None):
        old = self._anims.get(name)
        if old is not None:
            old.stop()
        a = QVariantAnimation(self)
        a.setDuration(duration)
        a.setStartValue(float(start))
        a.setEndValue(float(end))
        a.setEasingCurve(easing)
        a.valueChanged.connect(lambda v: (setter(float(v)), self.update()))
        if on_done:
            a.finished.connect(on_done)
        self._anims[name] = a
        a.start()

    def set_thinking(self, value: bool):
        self.thinking = value
        self.poke()

    def poke(self):
        """Segna attività: tiene sveglio Baymax."""
        self._last_activity = self._t

    def set_deflated(self):
        self._deflate = 1.0
        self.update()

    def inflate(self, on_done=None):
        """Animazione di avvio: Baymax si gonfia."""
        self.poke()
        self._run("deflate", self._deflate, 0.0, 1700, QEasingCurve.Type.OutBack,
                  lambda v: setattr(self, "_deflate", v), on_done)

    def deflate(self, on_done=None):
        """Animazione di uscita: Baymax si sgonfia, come nel film."""
        self.thinking = False
        self._run("deflate", self._deflate, 1.0, 2200, QEasingCurve.Type.InOutCubic,
                  lambda v: setattr(self, "_deflate", v), on_done)

    def hop(self):
        """Saltello di felicità."""
        self._run("hop", 0, 1, 750, QEasingCurve.Type.Linear, lambda v: setattr(self, "_hop", v))

    def tilt(self):
        """Inclina la testa come se ascoltasse."""
        self._run("tilt", 0, 1, 1200, QEasingCurve.Type.InOutSine, lambda v: setattr(self, "_tilt", v))

    def scan(self, on_done=None):
        """Linea di scansione che scende e risale."""
        self.poke()

        def done():
            self._scan = -1.0
            self.update()
            if on_done:
                on_done()
        self._run("scan", 0, 1, 1600, QEasingCurve.Type.InOutSine,
                  lambda v: setattr(self, "_scan", v), done)

    def attend(self, global_point: QPoint):
        """Guarda verso un punto dello schermo (es. la casella dove stai scrivendo)."""
        self._attend_point = global_point
        self._attend_until = self._t + 1.6
        self.poke()

    # ------------------------------------------------------------ ciclo
    def _tick(self):
        self._t += 0.033

        # palpebre
        if self._blink_start is None and self._t >= self._next_blink:
            self._blink_start = self._t
        if self._blink_start is not None:
            p = (self._t - self._blink_start) / 0.2
            if p >= 1:
                self._blink, self._blink_start = 0.0, None
                self._next_blink = self._t + random.uniform(2.5, 5.0)
            else:
                self._blink = 1 - abs(p * 2 - 1)

        # attività: il mouse si è mosso?
        cursor = QCursor.pos()
        if cursor != self._last_cursor:
            self._last_cursor = cursor
            self.poke()
        self._voice += (self.voice_level - self._voice) * 0.5
        self._listen += (self.listen_level - self._listen) * 0.4
        if self.thinking or self._scan >= 0 or self.voice_level > 0.01 or self.listen_level > 0.01:
            self.poke()

        # sonno
        want_sleep = (self._t - self._last_activity) > self.sleep_after and self._deflate <= 0.01
        if want_sleep:
            self._sleep = min(1.0, self._sleep + 0.012)
        else:
            self._sleep = max(0.0, self._sleep - 0.15)
        if want_sleep != self.sleeping:
            self.sleeping = want_sleep
            self.sleepChanged.emit(want_sleep)
            if not want_sleep:
                self.hop()

        # dove guardare
        target = QPointF(0, 0)
        if not self.sleeping and self._deflate < 0.5:
            if self._attend_point is not None and self._t < self._attend_until:
                tp = self._attend_point
            else:
                tp = cursor
            center = self.mapToGlobal(QPoint(self.width() // 2, self.height() // 2))
            dx, dy = tp.x() - center.x(), tp.y() - center.y()
            dist = math.hypot(dx, dy)
            if dist > 1:
                k = min(1.0, dist / 260)
                target = QPointF(dx / dist * k, dy / dist * k)
        self._look += (target - self._look) * 0.14
        self.update()

    # ------------------------------------------------------------ disegno
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.width()
        cx, cy = s / 2, s / 2
        d = self._deflate
        worried = self.mood == "worried"

        period = 7.0 if self._sleep > 0.5 else 6.0 if worried else 4.0
        amp = 0.03 if (worried or self._sleep > 0.5) else 0.018
        breathe = math.sin(self._t * 2 * math.pi / period) * amp * (1 - clamp(d)) if self.animated else 0

        if self.animated:
            # alone quando pensa
            if self.thinking:
                halo_r = s * 0.48
                pulse = (math.sin(self._t * 4) + 1) / 2
                g = QRadialGradient(QPointF(cx, cy), halo_r)
                c = QColor(C["accent"])
                c.setAlpha(int(25 + 45 * pulse))
                g.setColorAt(0.55, c)
                c.setAlpha(0)
                g.setColorAt(1.0, c)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(g))
                p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C["scan_soft"]) if self._scan >= 0 else QColor(C["avatar_bg"]))
            p.drawEllipse(QPointF(cx, cy), s * 0.40, s * 0.40)

            # anello che pulsa con la tua voce mentre registri un vocale
            if self._listen > 0.01:
                c = QColor(C["scan"])
                c.setAlpha(int(70 + 160 * clamp(self._listen)))
                p.setPen(QPen(c, 3))
                p.setBrush(Qt.BrushStyle.NoBrush)
                rr = s * 0.40 + 3 + clamp(self._listen) * s * 0.06
                p.drawEllipse(QPointF(cx, cy), rr, rr)
                p.setPen(Qt.PenStyle.NoPen)

        # saltello e inclinazione
        hop_y = -abs(math.sin(self._hop * 2 * math.pi)) * s * 0.07 * (1 - 0.5 * self._hop) if self._hop else 0
        angle = math.sin(self._tilt * math.pi) * 13 if self._tilt else 0

        p.save()
        p.translate(cx, cy + hop_y)
        p.rotate(angle)
        p.translate(-cx, -cy)

        # testa: sgonfiandosi si schiaccia verso il basso e si allarga
        rx0 = s * (0.33 if self.animated else 0.44)
        ry0 = s * (0.25 if self.animated else 0.33)
        wobble = 1 + 0.05 * math.sin(d * 18) * (1 - d)
        rx = rx0 * (1 + breathe) * (1 + 0.28 * d) * wobble
        ry = ry0 * (1 - breathe * 0.6) * (1 - 0.78 * d) / wobble
        hy = cy + (s * 0.01 if self.animated else 0) + (ry0 - ry) * 0.95

        if self.animated:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 40 if C["dark"] else 18))
            p.drawEllipse(QPointF(cx, hy + ry * 0.12), rx * 1.02, ry)

        grad = QLinearGradient(QPointF(cx, hy - ry), QPointF(cx, hy + ry))
        grad.setColorAt(0, QColor("#FFFFFF"))
        grad.setColorAt(1, QColor("#E3E8F0"))
        p.setBrush(QBrush(grad))
        p.setPen(QPen(QColor("#D5DBE5"), max(1.0, s / 120)))
        p.drawEllipse(QPointF(cx, hy), rx, ry)

        # occhi
        if self.thinking:
            lx, ly = math.sin(self._t * 2.6), 0.0
        else:
            lx, ly = self._look.x(), self._look.y()
        offx, offy = lx * rx * 0.2, ly * ry * 0.22
        ex = rx * 0.42
        ey = hy - ry * 0.04 + offy
        er = ry0 * (1 - 0.5 * clamp(d)) * 0.15 * (0.85 if worried else 1)
        closed = max(self._blink, clamp(d * 2.2), self._sleep, self.low_battery * 0.55)
        eh = er * max(0.08, 1 - closed)
        ink = QColor("#15171C")

        pen = QPen(ink, max(1.5, ry0 * 0.07), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        left = QPointF(cx - ex + offx, ey)
        right = QPointF(cx + ex + offx, ey)
        if self._voice > 0.02:
            # mentre parla la linea vibra a tempo con la voce
            path = QPainterPath(left)
            n = 28
            for i in range(1, n + 1):
                f = i / n
                x = left.x() + (right.x() - left.x()) * f
                y = ey + math.sin(f * math.pi * 4 + self._t * 14) * ry * 0.14 * clamp(self._voice) * math.sin(f * math.pi)
                path.lineTo(QPointF(x, y))
            p.drawPath(path)
        elif worried:
            path = QPainterPath(left)
            path.quadTo(QPointF(cx + offx, ey + ry * 0.16), right)
            p.drawPath(path)
        else:
            p.drawLine(left, right)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawEllipse(left, er, eh)
        p.drawEllipse(right, er, eh)
        p.restore()

        if not self.animated:
            return

        # scansione
        if self._scan >= 0:
            clip = QPainterPath()
            clip.addEllipse(QPointF(cx, cy), s * 0.40, s * 0.40)
            p.setClipPath(clip)
            top, bottom = cy - s * 0.40, cy + s * 0.40
            pos = math.sin(self._scan * math.pi)            # scende e risale
            y = top + (bottom - top) * pos
            going_down = self._scan < 0.5
            trail = s * 0.16
            y0, y1 = (y - trail, y) if going_down else (y, y + trail)
            g = QLinearGradient(QPointF(0, y0), QPointF(0, y1))
            c = QColor(C["scan"])
            c.setAlpha(0)
            g.setColorAt(0 if going_down else 1, c)
            c.setAlpha(90)
            g.setColorAt(1 if going_down else 0, c)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(g))
            p.drawRect(QRectF(0, y0, s, y1 - y0))
            c.setAlpha(230)
            p.setPen(QPen(c, 2.2))
            p.drawLine(QPointF(0, y), QPointF(s, y))
            p.setClipping(False)

        # zzz
        if self._sleep > 0.3:
            p.setFont(font(max(7.0, s * 0.055), QFont.Weight.Bold, display=True))
            for i in range(3):
                ph = (self._t * 0.45 + i / 3) % 1
                c = QColor(C["muted"])
                c.setAlpha(int(255 * math.sin(math.pi * ph) * clamp((self._sleep - 0.3) / 0.7)))
                p.setPen(c)
                p.save()
                p.translate(cx + s * 0.26 + ph * s * 0.12, cy - s * 0.16 - ph * s * 0.24)
                p.scale(0.7 + ph * 0.6, 0.7 + ph * 0.6)
                p.drawText(QPointF(0, 0), "z")
                p.restore()


# --------------------------------------------------------------------------- #
#  Piccoli componenti
# --------------------------------------------------------------------------- #
class LevelBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(6)
        self._value = 0.0
        self._color_key = "green"
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(600)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def _on_anim(self, v):
        self._value = float(v)
        self.update()

    def set_level(self, value: float, color_key: str):
        self._color_key = color_key
        self._anim.stop()
        self._anim.setStartValue(self._value)
        self._anim.setEndValue(float(value))
        self._anim.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = self.height() / 2
        p.setBrush(QColor(C["line"]))
        p.drawRoundedRect(QRectF(self.rect()), r, r)
        if self._value > 0:
            w = max(self.height(), self.width() * self._value)
            p.setBrush(QColor(C[self._color_key]))
            p.drawRoundedRect(QRectF(0, 0, w, self.height()), r, r)


class MetricCard(QFrame):
    VALUE_SIZE = 15
    ICON_SIZE = 13

    def __init__(self, icon, title, value, with_bar=False):
        super().__init__()
        self.setObjectName("card")
        add_shadow(self, blur=28, dy=6, strength=0.75)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.icon = QLabel(icon)
        self.icon.setObjectName("metricIcon")
        self.icon.setFixedSize(34, 34)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon.setFont(font(self.ICON_SIZE))
        t = QLabel(title)
        t.setObjectName("muted")
        t.setFont(font(9))
        top.addWidget(self.icon)
        top.addWidget(t, 1)
        lay.addLayout(top)
        lay.addSpacing(2)

        self.value = QLabel(value)
        self.value.setFont(font(self.VALUE_SIZE, QFont.Weight.DemiBold, display=True))
        # altezza fissa: così l'effetto "pop" non fa saltare il layout
        self.value.setFixedHeight(QFontMetrics(font(self.VALUE_SIZE + 4, QFont.Weight.DemiBold, True)).height())
        lay.addWidget(self.value)

        self.bar = LevelBar() if with_bar else None
        if self.bar:
            lay.addWidget(self.bar)

    def set_value(self, text, icon=None, pop=False):
        changed = text != self.value.text() or (icon and icon != self.icon.text())
        self.value.setText(text)
        if icon:
            self.icon.setText(icon)
        if pop and changed:
            self.pop()

    def pop(self):
        """Piccolo 'pop': il valore si ingrandisce, l'emoji rimbalza, la scheda si illumina."""
        anim = QVariantAnimation(self)
        anim.setDuration(520)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)

        def step(v):
            k = math.sin(math.pi * float(v))
            self.value.setFont(font(self.VALUE_SIZE + 3 * k, QFont.Weight.DemiBold, display=True))
            self.icon.setFont(font(self.ICON_SIZE + 6 * k))
            self.setStyleSheet(f"QFrame#card {{ background: {mix(C['card'], C['line'], 0.9 * k)}; }}")

        def done():
            self.value.setFont(font(self.VALUE_SIZE, QFont.Weight.DemiBold, display=True))
            self.icon.setFont(font(self.ICON_SIZE))
            self.setStyleSheet("")

        anim.valueChanged.connect(step)
        anim.finished.connect(done)
        anim.start()
        self._pop_anim = anim


class TypingDots(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(46, 18)
        self._t = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    def _tick(self):
        self._t += 0.033
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            phase = (math.sin(self._t * 6 - i * 0.8) + 1) / 2
            c = QColor(C["muted"])
            c.setAlpha(int(90 + 150 * phase))
            p.setBrush(c)
            p.drawEllipse(QPointF(9 + i * 14, 9 - phase * 3), 4, 4)


class BatteryWidget(QWidget):
    """Batteria di Baymax: si scarica col tempo, cliccala per ricaricarla."""
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(30, 16)
        self.level = 1.0
        self.charging = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Batteria di Baymax — clicca per ricaricarlo")

    def set_level(self, v):
        self.level = clamp(v)
        self.update()

    def mousePressEvent(self, e):
        self.clicked.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        body = QRectF(1, 1, w - 6, h - 2)
        p.setPen(QPen(QColor(C["muted"]), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(body, 3.5, 3.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C["muted"]))
        p.drawRoundedRect(QRectF(w - 4, h * 0.32, 3, h * 0.36), 1, 1)

        key = "green" if self.level > 0.5 else "amber" if self.level > 0.2 else "accent"
        inner = body.adjusted(2.5, 2.5, -2.5, -2.5)
        inner.setWidth(max(1.5, inner.width() * self.level))
        p.setBrush(QColor(C[key]))
        p.drawRoundedRect(inner, 1.5, 1.5)

        if self.charging:
            bolt = QPolygonF([QPointF(15, 2), QPointF(9, 9), QPointF(13, 9),
                              QPointF(11, 14), QPointF(18, 6.5), QPointF(14, 6.5)])
            p.setBrush(QColor(C["ink"]))
            p.setPen(QPen(QColor(C["card"]), 1))
            p.drawPolygon(bolt)


class FistBump(QWidget):
    """Pugno... ba-la-la-la! Si disegna sopra la chat e poi sparisce da solo."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(parent.rect())
        self._v = 0.0
        self.raise_()
        self.show()
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(2300)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(lambda v: (setattr(self, "_v", float(v)), self.update()))
        self._anim.finished.connect(self.deleteLater)
        self._anim.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        v = self._v
        cx, cy = self.width() / 2, self.height() * 0.44
        R = 44.0

        p.setOpacity(1 - clamp((v - 0.82) / 0.18))

        # alone morbido dietro, per staccare dalla chat
        g = QRadialGradient(QPointF(cx, cy + 10), 150)
        bg = QColor(C["card"])
        bg.setAlpha(235)
        g.setColorAt(0.0, bg)
        g.setColorAt(0.6, bg)
        bg.setAlpha(0)
        g.setColorAt(1.0, bg)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(QPointF(cx, cy + 10), 150, 150)

        appear = ease_out_back(clamp(v / 0.22))
        bump = math.sin(math.pi * clamp((v - 0.22) / 0.14)) if 0.22 < v < 0.36 else 0
        scale = appear * (1 + 0.15 * bump)
        r = R * scale

        white = QColor("#FFFFFF")
        outline = QColor("#AEB7C6")

        # ombra morbida sotto la mano
        if r > 0:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 30))
            p.drawEllipse(QPointF(cx, cy + r * 1.15), r * 0.9, r * 0.18)

        # dita che "esplodono" a ventaglio e si muovono (ba-la-la-la)
        if v > 0.36:
            e = ease_out_cubic(clamp((v - 0.36) / 0.3))
            for i in range(5):
                base = -150 + i * 30
                wiggle = math.sin(v * 55 + i * 1.4) * 9 * clamp((v - 0.45) / 0.1)
                a = math.radians(base + wiggle)
                start = QPointF(cx + math.cos(a) * r * 0.55, cy + math.sin(a) * r * 0.55)
                end = QPointF(cx + math.cos(a) * (r * 0.6 + R * 1.25 * e),
                              cy + math.sin(a) * (r * 0.6 + R * 1.25 * e))
                p.setPen(QPen(outline, R * 0.46 + 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(start, end)
                p.setPen(QPen(white, R * 0.46, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(start, end)

        # palmo / pugno
        if r > 0:
            p.setPen(QPen(outline, 2))
            p.setBrush(white)
            p.drawEllipse(QPointF(cx, cy), r, r * 0.92)
            if v <= 0.36:   # nocche del pugno chiuso
                for k in range(4):
                    kx = cx - r * 0.54 + k * r * 0.36
                    p.drawEllipse(QPointF(kx, cy - r * 0.62), r * 0.22, r * 0.2)

        # scritta che rimbalza
        if v > 0.42:
            text = "ba-la-la-la!"
            f = font(15, QFont.Weight.Bold, display=True)
            p.setFont(f)
            fm = QFontMetrics(f)
            x = cx - fm.horizontalAdvance(text) / 2
            ta = clamp((v - 0.42) / 0.1)
            for i, ch in enumerate(text):
                yb = -abs(math.sin(v * 22 - i * 0.55)) * 6
                c = QColor(C["accent"])
                c.setAlpha(int(255 * ta))
                p.setPen(c)
                p.drawText(QPointF(x, cy + R * 2.2 + yb), ch)
                x += fm.horizontalAdvance(ch)


# --------------------------------------------------------------------------- #
#  Chat
# --------------------------------------------------------------------------- #
class Bubble(QWidget):
    def __init__(self, sender, text="", kind="normal", typing=False, on_speak=None):
        super().__init__()
        self.sender = sender
        self.plain = re.sub(r"\*\*|__|\*", "", text)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(10)

        self.label = None
        if typing:
            content = QFrame()
            content.setObjectName("typingBubble")
            cl = QHBoxLayout(content)
            cl.setContentsMargins(14, 12, 14, 12)
            cl.addWidget(TypingDots())
        else:
            self.label = QLabel()
            self.label.setWordWrap(True)
            self.label.setFont(font(10.5))
            self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            if sender == "Tu":
                self.label.setTextFormat(Qt.TextFormat.PlainText)
                self.label.setObjectName("bubbleUser")
            else:
                self.label.setTextFormat(Qt.TextFormat.MarkdownText)
                self.label.setObjectName("bubbleCrisis" if kind == "crisis" else "bubbleBot")
            self.label.setText(text)
            content = self.label

        if sender == "Tu":
            lay.addStretch(1)
            lay.addWidget(content, 0, Qt.AlignmentFlag.AlignTop)
        else:
            mini = BaymaxAvatar(size=30, animated=False)
            lay.addWidget(mini, 0, Qt.AlignmentFlag.AlignTop)
            lay.addWidget(content, 0, Qt.AlignmentFlag.AlignTop)
            if on_speak and self.label is not None:
                btn = QPushButton("🔊")
                btn.setObjectName("speakBtn")
                btn.setFixedSize(28, 28)
                btn.setFont(font(10))
                btn.setToolTip("Ascolta Baymax")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _=False: on_speak(text))
                lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignBottom)
            lay.addStretch(1)

    def fit(self, max_w):
        if not self.label:
            return
        fm = QFontMetrics(self.label.font())
        natural = max((fm.horizontalAdvance(l) for l in self.plain.split("\n")), default=0) + 36
        self.label.setFixedWidth(int(min(natural, max_w)))


class ChatView(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setObjectName("chatView")

        self.inner = QWidget()
        self.inner.setObjectName("chatInner")
        self.vbox = QVBoxLayout(self.inner)
        self.vbox.setContentsMargins(4, 8, 12, 8)
        self.vbox.setSpacing(10)
        self.vbox.addStretch(1)
        self.setWidget(self.inner)

        self._typing = None
        self.on_speak = None          # funzione chiamata dal pulsante 🔊 delle bolle
        sb = self.verticalScrollBar()
        sb.rangeChanged.connect(lambda _a, b: sb.setValue(b))

    def _max_w(self):
        return max(220, int(self.viewport().width() * 0.72))

    def _insert(self, w):
        self.vbox.insertWidget(self.vbox.count() - 1, w)
        eff = QGraphicsOpacityEffect(w)
        w.setGraphicsEffect(eff)
        anim = QPropertyAnimation(eff, b"opacity", w)
        anim.setDuration(260)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: w.setGraphicsEffect(None))
        anim.start()

    def add(self, sender, text, kind="normal"):
        self.hide_typing()
        b = Bubble(sender, text, kind, on_speak=self.on_speak if sender != "Tu" else None)
        b.fit(self._max_w())
        self._insert(b)

    def show_typing(self):
        if self._typing is None:
            self._typing = Bubble("Baymax", typing=True)
            self._insert(self._typing)

    def hide_typing(self):
        if self._typing is not None:
            self._typing.setParent(None)
            self._typing.deleteLater()
            self._typing = None

    def clear(self):
        self.hide_typing()
        while self.vbox.count() > 1:
            item = self.vbox.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        mw = self._max_w()
        for i in range(self.vbox.count()):
            w = self.vbox.itemAt(i).widget()
            if isinstance(w, Bubble):
                w.fit(mw)


# --------------------------------------------------------------------------- #
#  Worker
# --------------------------------------------------------------------------- #
def parse_reply(text: str) -> dict:
    t = (text or "").strip().replace("```json", "").replace("```", "").strip()
    for candidate in (t, (re.search(r"\{.*\}", t, re.S) or [None])[0]):
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {"risposta": t}


def new_chat(model, history=None):
    return client.chats.create(
        model=model,
        config=types.GenerateContentConfig(system_instruction=SYSTEM_INSTRUCTION, temperature=0.7),
        history=history,
    )


class WorkerThread(QThread):
    finished = pyqtSignal(dict)
    progress = pyqtSignal(str)

    def __init__(self, chat_session, chat_model, user_text):
        super().__init__()
        self.chat_session = chat_session
        self.chat_model = chat_model
        self.user_text = user_text

    def run(self):
        def send(model):
            # stesso modello: continuo la chat; modello diverso: nuova chat con la stessa conversazione
            if model == self.chat_model:
                chat = self.chat_session
            else:
                chat = new_chat(model, self.chat_session.get_history(curated=True))
            return chat, chat.send_message(self.user_text).text

        try:
            (chat, text), model = call_with_fallback(CHAT_MODELS, send, self.progress.emit)
            data = parse_reply(text)
            data["_chat"], data["_model"] = chat, model
            self.finished.emit(data)
        except Exception as e:
            kind = error_kind(e)
            self.finished.emit({"risposta": FRIENDLY_ERRORS[kind], "_error": True, "_auth": kind == "auth"})


# --------------------------------------------------------------------------- #
#  Voce: Baymax che parla e vocali
# --------------------------------------------------------------------------- #
def speech_text(text: str) -> str:
    """Toglie markdown ed emoji, che la voce leggerebbe in modo strano."""
    t = re.sub(r"[*_#`>]", "", text)
    t = re.sub(r"^\s*-\s+", "", t, flags=re.M)
    t = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", t)
    return t.strip()


def to_mono_float(raw: bytes, fmt: QAudioFormat) -> np.ndarray:
    sf = fmt.sampleFormat()
    if sf == QAudioFormat.SampleFormat.Float:
        x = np.frombuffer(raw, dtype=np.float32)
    elif sf == QAudioFormat.SampleFormat.Int32:
        x = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2 ** 31
    elif sf == QAudioFormat.SampleFormat.UInt8:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128) / 128
    else:
        x = np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
    ch = max(1, fmt.channelCount())
    if ch > 1:
        x = x[: len(x) // ch * ch].reshape(-1, ch).mean(axis=1)
    return x


def output_format():
    """Formato audio che le casse/cuffie accettano."""
    dev = QMediaDevices.defaultAudioOutput()
    rate = dev.preferredFormat().sampleRate() or 48000
    for ch in (1, 2):
        fmt = QAudioFormat()
        fmt.setSampleRate(rate)
        fmt.setChannelCount(ch)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if dev.isFormatSupported(fmt):
            return dev, fmt
    return dev, dev.preferredFormat()


def time_stretch(x: np.ndarray, ratio: float, rate: int) -> np.ndarray:
    """Cambia la durata (ratio > 1 = più lungo) senza cambiare il tono (WSOLA)."""
    if abs(ratio - 1) < 0.005 or len(x) < rate // 10:
        return x
    frame = int(rate * 0.04)
    hop_out = frame // 2
    hop_in = hop_out / ratio
    tol = int(rate * 0.01)
    win = np.hanning(frame).astype(np.float32)
    n_out = int(len(x) * ratio)
    y = np.zeros(n_out + frame, dtype=np.float32)
    wsum = np.zeros(n_out + frame, dtype=np.float32)
    pos_in, pos_out, prev = 0.0, 0, None
    while pos_out + frame <= len(y):
        c = int(pos_in)
        if prev is not None:
            target = x[prev + hop_out: prev + hop_out + frame]
            lo, hi = max(0, c - tol), min(len(x) - frame, c + tol)
            if len(target) == frame and hi > lo:
                corr = np.correlate(x[lo: hi + frame], target, mode="valid")
                c = lo + int(np.argmax(corr))
        if c + frame > len(x):
            break
        y[pos_out: pos_out + frame] += x[c: c + frame] * win
        wsum[pos_out: pos_out + frame] += win
        prev = c
        pos_in += hop_in
        pos_out += hop_out
    y /= np.maximum(wsum, 1e-3)
    return y[:n_out]


def prepare_speech(wav_bytes: bytes, fmt: QAudioFormat):
    """WAV di Gemini -> audio pronto per le casse, con effetto robot e 'inviluppo' per animare la bocca."""
    with wave.open(io.BytesIO(wav_bytes)) as w:
        rate, ch = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        x = x[: len(x) // ch * ch].reshape(-1, ch).mean(axis=1)

    if ROBOT_VOICE and len(x) > 1000:
        d = int(rate * 0.011)               # piccola eco ravvicinata: timbro "metallico" morbido
        y = x.copy()
        y[d:] += 0.25 * x[:-d]
        x = y

    # Tono e velocità indipendenti: prima allungo/accorcio il tempo senza cambiare il tono,
    # poi ricampiono (che alza il tono e accorcia di nuovo), così il risultato ha
    # tono = VOICE_PITCH semitoni e velocità = VOICE_SPEED.
    pitch = 2 ** (VOICE_PITCH / 12)
    x = time_stretch(x, pitch / VOICE_SPEED, rate)

    out_rate = fmt.sampleRate()
    n = max(1, int(len(x) * out_rate / (rate * pitch)))
    x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak > 0.9:
        x *= 0.9 / peak

    win_sec = 0.03
    win = max(1, int(out_rate * win_sec))
    k = len(x) // win
    if k:
        rms = np.sqrt(np.mean(x[: k * win].reshape(k, win) ** 2, axis=1))
        ref = float(np.percentile(rms, 95)) or 1.0
        env = np.clip(rms / ref, 0, 1).tolist()
    else:
        env = []

    if fmt.channelCount() == 2:
        x = np.repeat(x, 2)
    if fmt.sampleFormat() == QAudioFormat.SampleFormat.Float:
        data = x.astype(np.float32).tobytes()
    else:
        data = (np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes()
    return data, env, win_sec


def to_wav(raw: bytes, fmt: QAudioFormat) -> bytes:
    """Registrazione grezza del microfono -> WAV mono 16 bit."""
    x = to_mono_float(raw, fmt)
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(fmt.sampleRate())
        w.writeframes(pcm)
    return buf.getvalue()


class TTSWorker(QThread):
    done = pyqtSignal(int, object, object, float)    # generazione, audio, inviluppo, finestra
    failed = pyqtSignal(int, str)

    def __init__(self, gen, text, fmt):
        super().__init__()
        self.gen, self.text, self.fmt = gen, text, fmt

    def _generate(self, model):
        return client.models.generate_content(
            model=model,
            contents=TTS_DIRECTION + self.text,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=TTS_VOICE))),
            ),
        )

    def run(self):
        try:
            r, _ = call_with_fallback(TTS_MODELS, self._generate)
            part = r.candidates[0].content.parts[0]
            data, mime = part.inline_data.data, (part.inline_data.mime_type or "")
            if "wav" not in mime:   # PCM grezzo (es. audio/L16;rate=24000): lo impacchetto in WAV
                m = re.search(r"rate=(\d+)", mime)
                buf = io.BytesIO()
                with wave.open(buf, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(int(m.group(1)) if m else 24000)
                    w.writeframes(data)
                data = buf.getvalue()
            audio, env, win = prepare_speech(data, self.fmt)
            self.done.emit(self.gen, audio, env, win)
        except Exception as e:
            self.failed.emit(self.gen, str(e))


class TranscribeWorker(QThread):
    done = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, wav_bytes):
        super().__init__()
        self.wav = wav_bytes

    def run(self):
        try:
            r, _ = call_with_fallback(TRANSCRIBE_MODELS, lambda model: client.models.generate_content(
                model=model,
                contents=[types.Part.from_bytes(data=self.wav, mime_type="audio/wav"), TRANSCRIBE_PROMPT],
            ))
            self.done.emit((r.text or "").strip())
        except Exception as e:
            self.failed.emit(str(e))


class Speaker(QObject):
    """Fa parlare Baymax: chiede l'audio a Gemini, lo suona e manda il volume all'avatar."""
    state = pyqtSignal(str)       # "loading", "speaking", "idle"
    level = pyqtSignal(float)
    failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.dev, self.fmt = output_format()
        self._gen = 0
        self._sink = None
        self._buf = None
        self._env, self._win = [], 0.03
        self._cache = {}
        self.workers = set()
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._update_level)

    def speak(self, text: str):
        clean = speech_text(text)
        if not clean:
            return
        self.stop()
        gen = self._gen
        if clean in self._cache:
            self._play(*self._cache[clean])
            return
        self.state.emit("loading")
        w = TTSWorker(gen, clean, self.fmt)
        w.done.connect(lambda g, audio, env, win, clean=clean: self._on_done(g, clean, audio, env, win))
        w.failed.connect(self._on_failed)
        w.finished.connect(lambda w=w: self.workers.discard(w))
        self.workers.add(w)
        w.start()

    def _on_done(self, gen, clean, audio, env, win):
        self._cache[clean] = (audio, env, win)
        if gen == self._gen:
            self._play(audio, env, win)

    def _on_failed(self, gen, msg):
        if gen == self._gen:
            self.state.emit("idle")
            self.failed.emit(msg)

    def _play(self, audio, env, win):
        self._buf = QBuffer(self)
        self._buf.setData(QByteArray(audio))
        self._buf.open(QIODevice.OpenModeFlag.ReadOnly)
        self._env, self._win = env, win
        self._sink = QAudioSink(self.dev, self.fmt, self)
        self._sink.stateChanged.connect(self._on_sink_state)
        self._sink.start(self._buf)
        self._timer.start()
        self.state.emit("speaking")

    def _on_sink_state(self, st):
        if st == _QtAudio.State.IdleState:      # audio finito
            self.stop()

    def _update_level(self):
        if self._sink is None:
            return
        t = self._sink.processedUSecs() / 1e6
        i = int(t / self._win)
        self.level.emit(self._env[i] if i < len(self._env) else 0.0)

    def stop(self):
        self._gen += 1                          # invalida eventuali audio in arrivo
        self._timer.stop()
        if self._sink is not None:
            sink, self._sink = self._sink, None
            sink.stateChanged.disconnect()
            sink.stop()
            sink.deleteLater()
        if self._buf is not None:
            self._buf.close()
            self._buf = None
        self.level.emit(0.0)
        self.state.emit("idle")


class Recorder(QObject):
    """Registra dal microfono predefinito."""
    level = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.dev = QMediaDevices.defaultAudioInput()
        fmt = QAudioFormat()
        fmt.setSampleRate(16000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self.fmt = fmt if self.dev.isFormatSupported(fmt) else self.dev.preferredFormat()
        self._src = None
        self._buf = None
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._update_level)

    def available(self) -> bool:
        return not self.dev.isNull()

    def start(self):
        self._buf = QBuffer(self)
        self._buf.open(QIODevice.OpenModeFlag.ReadWrite)
        self._src = QAudioSource(self.dev, self.fmt, self)
        self._src.start(self._buf)
        self._timer.start()

    def _update_level(self):
        if self._buf is None:
            return
        n = int(self.fmt.sampleRate() * 0.05) * max(1, self.fmt.bytesPerFrame())
        tail = bytes(self._buf.data().right(n))
        x = to_mono_float(tail, self.fmt)
        rms = float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0
        self.level.emit(clamp(rms * 9))

    def stop(self):
        """Ferma e restituisce (wav, secondi)."""
        self._timer.stop()
        if self._src is None:
            return b"", 0.0
        self._src.stop()
        raw = bytes(self._buf.data())
        self._buf.close()
        self._src.deleteLater()
        self._src, self._buf = None, None
        self.level.emit(0.0)
        secs = len(raw) / max(1, self.fmt.bytesPerFrame() * self.fmt.sampleRate())
        return to_wav(raw, self.fmt), secs


# --------------------------------------------------------------------------- #
#  Finestra principale
# --------------------------------------------------------------------------- #
STRESS_MAP = {"basso": (0.33, "green"), "medio": (0.66, "amber"), "alto": (1.0, "accent")}
UMORE_ICON = {"positivo": "😊", "neutro": "😐", "triste": "😢", "ansioso": "😟"}
STATO_ICON = {"sereno": "🌤️", "preoccupato": "🌧️", "riflessivo": "💭", "sopraffatto": "🌊"}

MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
        "agosto", "settembre", "ottobre", "novembre", "dicembre"]
GIORNI = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]

ACTIVITIES = [
    ("🌬️", "Respirazione 4-7-8", "3 min · calma il sistema nervoso"),
    ("💡", "Micro-pausa creativa", "5 min · disegna o scrivi"),
    ("🎧", "Sessione audio calma", "15 min · musica d'ambiente"),
    ("🌿", "Bagno di sole e natura", "10 min · esci all'aria aperta"),
    ("🧘", "Stretching mindful", "5 min · esercizi dolci"),
]

SUGGESTIONS = ["Mi sento stressato", "Non riesco a dormire", "Ho solo bisogno di parlare"]


def build_style():
    c = C
    return f"""
QMainWindow, QWidget#root {{ background: {c['bg']}; }}
QWidget {{ color: {c['ink']}; }}
QLabel {{ background: transparent; }}

QFrame#sidebar {{ background: {c['card']}; border-right: 1px solid {c['line']}; }}
QFrame#card {{ background: {c['card']}; border-radius: 18px; }}

QLabel#muted {{ color: {c['muted']}; }}
QLabel#sectionTitle {{ color: {c['muted']}; letter-spacing: 1px; }}
QLabel#metricIcon {{ background: {c['bg']}; border-radius: 10px; }}

QLabel#statusPill {{
    background: {c['green_soft']}; color: {c['green']}; border-radius: 11px; padding: 3px 12px;
}}
QLabel#statusPill[mode="busy"] {{ background: {c['accent_soft']}; color: {c['accent']}; }}
QLabel#statusPill[mode="scan"] {{ background: {c['scan_soft']}; color: {c['scan']}; }}
QLabel#statusPill[mode="idle"] {{ background: {c['bg']}; color: {c['muted']}; }}

QFrame#note {{ background: {c['bg']}; border-radius: 12px; }}

QPushButton#pain {{ border: none; border-radius: 10px; font-weight: 600; min-height: 34px; }}

QPushButton#activity {{
    background: transparent; border: 1px solid transparent; border-radius: 14px; text-align: left;
}}
QPushButton#activity:hover {{ background: {c['bg']}; border: 1px solid {c['line']}; }}
QPushButton#activity:disabled {{ background: transparent; }}

QPushButton#ghost {{
    background: transparent; color: {c['muted']}; border: 1px solid {c['line']};
    border-radius: 14px; padding: 6px 14px;
}}
QPushButton#ghost:hover {{ color: {c['ink']}; border-color: {c['line_hover']}; }}

QPushButton#chip {{
    background: {c['card']}; color: {c['ink']}; border: 1px solid {c['line']};
    border-radius: 15px; padding: 6px 14px;
}}
QPushButton#chip:hover {{ border-color: {c['accent']}; color: {c['accent']}; }}

QFrame#inputBar {{ background: {c['bg']}; border-radius: 24px; border: 1px solid {c['line']}; }}
QLineEdit#input {{ background: transparent; border: none; padding: 8px 6px; color: {c['ink']}; }}

QPushButton#sendBtn {{ background: {c['accent']}; color: white; border: none; border-radius: 20px; }}
QPushButton#sendBtn:hover {{ background: {c['accent_hover']}; }}
QPushButton#sendBtn:disabled {{ background: {c['accent_off']}; }}

QPushButton#micBtn {{ background: {c['card']}; border: 1px solid {c['line']}; border-radius: 20px; }}
QPushButton#micBtn:hover {{ border-color: {c['accent']}; }}
QPushButton#micBtn[rec="true"] {{ background: {c['accent']}; color: white; border: none; }}
QPushButton#micBtn:disabled {{ background: {c['bg']}; border-color: {c['line']}; }}

QPushButton#speakBtn {{ background: transparent; border: none; border-radius: 14px; }}
QPushButton#speakBtn:hover {{ background: {c['bg']}; }}

QLabel#bubbleUser {{
    background: {c['accent']}; color: white; padding: 10px 14px;
    border-radius: 16px; border-top-right-radius: 4px;
}}
QLabel#bubbleBot {{
    background: {c['bg']}; color: {c['ink']}; padding: 10px 14px;
    border-radius: 16px; border-top-left-radius: 4px;
}}
QFrame#typingBubble {{ background: {c['bg']}; border-radius: 16px; border-top-left-radius: 4px; }}
QLabel#bubbleCrisis {{
    background: {c['crisis_bg']}; color: {c['crisis_ink']}; border: 1px solid {c['crisis_line']};
    padding: 12px 14px; border-radius: 16px; border-top-left-radius: 4px;
}}

QScrollArea#chatView, QWidget#chatInner {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 4px 0; }}
QScrollBar::handle:vertical {{ background: {c['scroll']}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {c['scroll_hover']}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
"""


def pain_style(n: int) -> str:
    """1 = verde, 10 = rosso."""
    hue = int(140 - (n - 1) * (140 / 9))
    if C["dark"]:
        strong = QColor.fromHsv(hue, 150, 235).name()
        soft = QColor.fromHsv(hue, 110, 62).name()
    else:
        strong = QColor.fromHsv(hue, 175, 205).name()
        soft = QColor.fromHsv(hue, 30, 250).name()
    return (
        f"QPushButton#pain {{ background: {soft}; color: {strong}; }}"
        f"QPushButton#pain:hover {{ background: {strong}; color: {'#12151C' if C['dark'] else 'white'}; }}"
        f"QPushButton#pain:disabled {{ background: {C['bg']}; color: {C['line_hover']}; }}"
    )


def dialog_css() -> str:
    """Stile comune delle finestrelle (chiave e aggiornamenti), con i colori del tema attivo."""
    return f"""
        QDialog {{ background: {C['card']}; }}
        QLabel#kTitle {{ color: {C['ink']}; }}
        QLabel#kText {{ color: {C['muted']}; }}
        QLabel#kError {{ color: {C['accent']}; }}
        QLineEdit {{
            background: {C['bg']}; color: {C['ink']};
            border: 1px solid {C['line']}; border-radius: 10px; padding: 0 12px;
        }}
        QLineEdit:focus {{ border-color: {C['accent']}; }}
        QPushButton#kPrimary {{
            background: {C['accent']}; color: white; border: none;
            border-radius: 10px; padding: 0 20px; font-weight: 600;
        }}
        QPushButton#kPrimary:hover {{ background: {C['accent_hover']}; }}
        QPushButton#kPrimary:disabled {{ background: {C['accent_off']}; }}
        QPushButton#kGhost {{
            background: transparent; color: {C['ink']};
            border: 1px solid {C['line']}; border-radius: 10px; padding: 0 16px;
        }}
        QPushButton#kGhost:hover {{ border-color: {C['line_hover']}; }}
        QProgressBar {{
            background: {C['bg']}; border: none; border-radius: 5px; height: 10px;
        }}
        QProgressBar::chunk {{ background: {C['accent']}; border-radius: 5px; }}
    """


# --------------------------------------------------------------------------- #
#  Aggiornamenti da GitHub
# --------------------------------------------------------------------------- #
def parse_version(v: str) -> tuple:
    """'v1.2.3' -> (1, 2, 3). Le parti non numeriche vengono ignorate."""
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - len(nums[:3]))


def _http_get(url: str, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": f"Baymax-updater/{APP_VERSION}",
        "Accept": "application/vnd.github+json",
    })
    return urllib.request.urlopen(req, timeout=timeout)


class UpdateChecker(QThread):
    """Chiede a GitHub qual è l'ultima release e se è più nuova di questa app."""
    found = pyqtSignal(str, str, str)    # versione, link del setup, note della release
    none = pyqtSignal()                  # sei già all'ultima versione
    failed = pyqtSignal(str)

    def run(self):
        try:
            with _http_get(f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest") as r:
                data = json.loads(r.read().decode("utf-8"))
            tag = data.get("tag_name", "")
            if parse_version(tag) <= parse_version(APP_VERSION):
                self.none.emit()
                return
            asset = next((a for a in data.get("assets", []) if a.get("name") == SETUP_ASSET), None)
            if not asset:
                self.failed.emit(f"La release {tag} non contiene {SETUP_ASSET}.")
                return
            self.found.emit(tag.lstrip("vV"), asset["browser_download_url"], data.get("body") or "")
        except Exception as e:
            self.failed.emit(str(e))


class UpdateDownloader(QThread):
    """Scarica il nuovo setup nella cartella temporanea, mostrando l'avanzamento."""
    progress = pyqtSignal(int)
    done = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        try:
            path = os.path.join(tempfile.gettempdir(), "BaymaxSetup-aggiornamento.exe")
            with _http_get(self.url, timeout=60) as r, open(path, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if total:
                        self.progress.emit(int(got * 100 / total))
            if total and got != total:
                raise IOError("download incompleto")
            self.done.emit(path)
        except Exception as e:
            self.failed.emit(str(e))


class UpdateDialog(QDialog):
    """Finestrella 'È disponibile una nuova versione': scarica e installa senza passare dal sito."""

    def __init__(self, parent, version, url, notes):
        super().__init__(parent)
        self.url = url
        self.setup_path = None
        self.downloader = None
        self.setWindowTitle("Aggiornamento di Baymax")
        try:
            self.setWindowIcon(QIcon(resource_path("logo.ico")))
        except Exception:
            pass
        self.setModal(True)
        self.setFixedWidth(460)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 26, 28, 24)
        lay.setSpacing(12)

        title = QLabel(f"È arrivato Baymax {version} ✨")
        title.setFont(font(15, QFont.Weight.DemiBold, display=True))
        title.setObjectName("kTitle")

        info = f"Tu hai la versione {APP_VERSION}. Posso scaricare e installare l'aggiornamento adesso: " \
               "ci vuole un minuto e la tua chiave e le tue impostazioni restano come sono."
        notes = re.sub(r"[#*`>]", "", notes).strip()
        if notes:
            info += "\n\nNovità:\n" + (notes[:400] + "…" if len(notes) > 400 else notes)
        self.text = QLabel(info)
        self.text.setWordWrap(True)
        self.text.setFont(font(10))
        self.text.setObjectName("kText")

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        self.bar.hide()

        self.status = QLabel("")
        self.status.setObjectName("kText")
        self.status.setFont(font(9))

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.later = QPushButton("Più tardi")
        self.later.setObjectName("kGhost")
        self.later.setMinimumHeight(38)
        self.later.setCursor(Qt.CursorShape.PointingHandCursor)
        self.later.clicked.connect(self.reject)
        self.go = QPushButton("Aggiorna ora")
        self.go.setObjectName("kPrimary")
        self.go.setMinimumHeight(38)
        self.go.setCursor(Qt.CursorShape.PointingHandCursor)
        self.go.setDefault(True)
        self.go.clicked.connect(self._start)
        btns.addWidget(self.later)
        btns.addWidget(self.go)

        lay.addWidget(title)
        lay.addWidget(self.text)
        lay.addSpacing(4)
        lay.addWidget(self.bar)
        lay.addWidget(self.status)
        lay.addLayout(btns)

        self.setStyleSheet(dialog_css())
        set_dark_titlebar(self, C["dark"])

    def _start(self):
        self.go.setEnabled(False)
        self.later.setEnabled(False)
        self.bar.show()
        self.status.setText("Scarico l'aggiornamento…")
        self.downloader = UpdateDownloader(self.url)
        self.downloader.progress.connect(self.bar.setValue)
        self.downloader.done.connect(self._downloaded)
        self.downloader.failed.connect(self._failed)
        self.downloader.start()

    def _downloaded(self, path):
        self.setup_path = path
        self.bar.setValue(100)
        self.status.setText("Fatto! Baymax si chiude, si aggiorna e si riapre da solo.")
        QTimer.singleShot(900, self.accept)

    def _failed(self, msg):
        print(f"[Baymax] aggiornamento non riuscito: {msg}")
        self.bar.hide()
        self.status.setText("Non sono riuscito a scaricare l'aggiornamento. Controlla internet e riprova.")
        self.go.setText("Riprova")
        self.go.setEnabled(True)
        self.later.setEnabled(True)

    def reject(self):
        if self.downloader is not None and self.downloader.isRunning():
            return                      # durante il download non si chiude
        super().reject()


def launch_installer(path: str):
    """Avvia il setup in modalità silenziosa: chiude Baymax, installa la nuova versione e la riapre."""
    subprocess.Popen(
        [path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
        close_fds=True,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
    )


class KeyDialog(QDialog):
    """Finestrella per inserire (o cambiare) la chiave API di Gemini."""

    def __init__(self, parent=None, change=False):
        super().__init__(parent)
        self.setWindowTitle("Chiave di Gemini")
        try:
            self.setWindowIcon(QIcon(resource_path("logo.ico")))
        except Exception:
            pass
        self.setModal(True)
        self.setFixedWidth(460)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 26, 28, 24)
        lay.setSpacing(12)

        title = QLabel("Cambia la chiave di Gemini" if change else "Ciao! Mi serve una chiave 🔑")
        title.setFont(font(15, QFont.Weight.DemiBold, display=True))
        title.setObjectName("kTitle")

        text = QLabel(
            "Per parlare con te uso Google Gemini, che richiede una chiave API personale. "
            "Puoi crearne una gratis su "
            f"<a style='color:{C['accent']}' href='https://aistudio.google.com/apikey'>aistudio.google.com/apikey</a>, "
            "poi incollala qui sotto. La salvo sul tuo computer e non te la chiedo più."
        )
        text.setWordWrap(True)
        text.setOpenExternalLinks(True)
        text.setFont(font(10))
        text.setObjectName("kText")

        row = QHBoxLayout()
        row.setSpacing(8)
        self.field = QLineEdit()
        self.field.setPlaceholderText("Incolla qui la chiave")
        self.field.setEchoMode(QLineEdit.EchoMode.Password)
        self.field.setFont(font(10))
        self.field.setMinimumHeight(38)
        if change and GEMINI_KEY:
            self.field.setText(GEMINI_KEY)
        self.show_btn = QPushButton("Mostra")
        self.show_btn.setCheckable(True)
        self.show_btn.setMinimumHeight(38)
        self.show_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_btn.setObjectName("kGhost")
        self.show_btn.toggled.connect(lambda on: (
            self.field.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password),
            self.show_btn.setText("Nascondi" if on else "Mostra")))
        row.addWidget(self.field, 1)
        row.addWidget(self.show_btn)

        self.error = QLabel("")
        self.error.setObjectName("kError")
        self.error.setFont(font(9))

        btns = QHBoxLayout()
        btns.addStretch(1)
        later = QPushButton("Più tardi")
        later.setObjectName("kGhost")
        later.setCursor(Qt.CursorShape.PointingHandCursor)
        later.setMinimumHeight(38)
        later.clicked.connect(self.reject)
        save = QPushButton("Salva chiave")
        save.setObjectName("kPrimary")
        save.setCursor(Qt.CursorShape.PointingHandCursor)
        save.setMinimumHeight(38)
        save.setDefault(True)
        save.clicked.connect(self._save)
        btns.addWidget(later)
        btns.addWidget(save)

        lay.addWidget(title)
        lay.addWidget(text)
        lay.addSpacing(4)
        lay.addLayout(row)
        lay.addWidget(self.error)
        lay.addLayout(btns)

        self.setStyleSheet(dialog_css())
        set_dark_titlebar(self, C["dark"])

    def _save(self):
        key = self.field.text().strip().strip('"').strip("'")
        if len(key) < 20 or " " in key:
            self.error.setText("Questa non sembra una chiave valida: controlla di averla copiata tutta.")
            return
        save_key(key)
        self.accept()


class BaymaxDashboard(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Baymax")
        icon_path = resource_path("logo.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        self.resize(1240, 800)
        self.setMinimumSize(1040, 680)

        self.settings = QSettings("Baymax", "Baymax")
        self.chat = self._new_chat()
        self.chat_model = MODEL
        self.busy = False
        self.scanning = False
        self.closing = False
        self.starting = True
        self.charging = False
        self.battery_warned = False
        self.recording = False
        self.transcribing = False
        self.speaking = False
        self.voice_loading = False
        self.voice_on = self.settings.value("voice", "on") != "off"
        self.voice_error_shown = False
        self.worker = None
        self.transcriber = None
        self.started_at = datetime.now()
        self.battery_since = datetime.now()

        self.speaker = Speaker(self)
        self.speaker.state.connect(self._on_voice_state)
        self.speaker.level.connect(lambda v: setattr(self.avatar, "voice_level", v))
        self.speaker.failed.connect(self._on_voice_failed)
        self.recorder = Recorder(self)
        self.recorder.level.connect(self._on_mic_level)

        self.init_ui()
        self.chat_view.on_speak = self.speaker.speak
        self._update_voice_btn()
        if not self.recorder.available():
            self.mic_btn.setToolTip("Nessun microfono trovato")
        self.apply_theme(self._initial_dark())

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick_clock)
        self._clock.start(1000)

        self._prepare_intro()

    def _new_chat(self):
        return new_chat(MODEL)

    def _on_progress(self, text):
        if self.busy and not self.closing:
            self._set_status(text, "busy")

    # ---------------------------------------------------------------- tema
    def _initial_dark(self) -> bool:
        saved = self.settings.value("theme")
        if saved in ("dark", "light"):
            return saved == "dark"
        try:  # se non hai mai scelto, segue il tema di Windows
            return QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        except Exception:
            return False

    def apply_theme(self, dark: bool):
        C.clear()
        C.update(DARK if dark else LIGHT)
        self.setStyleSheet(build_style())
        for n, b in enumerate(self.pain_buttons, start=1):
            b.setStyleSheet(pain_style(n))
        for eff in _SHADOWS:
            _color_shadow(eff)
        self.theme_btn.setText("☀️  Tema chiaro" if dark else "🌙  Tema scuro")
        set_dark_titlebar(self, dark)
        for w in self.findChildren(QWidget):
            w.update()

    def toggle_theme(self):
        dark = not C["dark"]
        self.settings.setValue("theme", "dark" if dark else "light")
        self.apply_theme(dark)

    # ---------------------------------------------------------------- avvio
    def _prepare_intro(self):
        """Baymax parte sgonfio, si gonfia, poi compare il resto dell'app."""
        self.avatar.set_deflated()
        self._content_fx = QGraphicsOpacityEffect(self.content)
        self._content_fx.setOpacity(0.0)
        self.content.setGraphicsEffect(self._content_fx)
        self._set_status("●  Accensione…", "idle")
        self._set_inputs_enabled(False)
        self.input_field.setEnabled(False)
        QTimer.singleShot(350, self._start_intro)

    def _start_intro(self):
        if self.closing:
            return
        self.avatar.inflate(self._intro_done)
        QTimer.singleShot(1000, self._fade_in_content)

    def _fade_in_content(self):
        if self.closing:
            return
        self._content_anim = QPropertyAnimation(self._content_fx, b"opacity", self)
        self._content_anim.setDuration(650)
        self._content_anim.setStartValue(0.0)
        self._content_anim.setEndValue(1.0)
        self._content_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._content_anim.finished.connect(lambda: self.content.setGraphicsEffect(None))
        self._content_anim.start()

    def _intro_done(self):
        self.starting = False
        self._refresh_status()
        self._set_inputs_enabled(True)
        self.input_field.setEnabled(True)
        self.input_field.setFocus()
        greeting = "Ciao! Io sono **Baymax**, il tuo operatore sanitario personale. Come ti senti oggi?"
        self.chat_view.add("Baymax", greeting)
        self._auto_speak(greeting)

    # ---------------------------------------------------------------- layout
    def init_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        h.addWidget(self._build_sidebar())

        self.content = QWidget()
        content = QVBoxLayout(self.content)
        content.setContentsMargins(28, 24, 28, 24)
        content.setSpacing(20)
        content.addLayout(self._build_header())
        content.addLayout(self._build_metrics())

        body = QHBoxLayout()
        body.setSpacing(20)
        body.addWidget(self._build_chat(), 1)
        body.addWidget(self._build_activities())
        content.addLayout(body, 1)
        h.addWidget(self.content, 1)

    def _build_sidebar(self):
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(290)
        v = QVBoxLayout(side)
        v.setContentsMargins(26, 30, 26, 22)
        v.setSpacing(0)

        self.avatar = BaymaxAvatar(size=190)
        self.avatar.sleepChanged.connect(self._on_sleep_changed)
        v.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignHCenter)
        v.addSpacing(6)

        name = QLabel("Baymax")
        name.setFont(font(22, QFont.Weight.Bold, display=True))
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(name)

        sub = QLabel("Il tuo operatore sanitario personale")
        sub.setObjectName("muted")
        sub.setFont(font(9.5))
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(sub)
        v.addSpacing(12)

        status_row = QHBoxLayout()
        status_row.setSpacing(10)
        status_row.addStretch()
        self.status = QLabel("●  In ascolto")
        self.status.setObjectName("statusPill")
        self.status.setFont(font(9, QFont.Weight.DemiBold))
        status_row.addWidget(self.status)
        self.battery = BatteryWidget()
        self.battery.clicked.connect(self.recharge)
        status_row.addWidget(self.battery, 0, Qt.AlignmentFlag.AlignVCenter)
        self.battery_lbl = QLabel("100%")
        self.battery_lbl.setObjectName("muted")
        self.battery_lbl.setFont(font(8.5, QFont.Weight.DemiBold))
        status_row.addWidget(self.battery_lbl)
        status_row.addStretch()
        v.addLayout(status_row)
        v.addSpacing(30)

        t = QLabel("SCALA DEL DOLORE")
        t.setObjectName("sectionTitle")
        t.setFont(font(8.5, QFont.Weight.Bold))
        v.addWidget(t)
        v.addSpacing(4)
        q = QLabel("Da 1 a 10, come valuti il tuo malessere?")
        q.setObjectName("muted")
        q.setFont(font(9))
        q.setWordWrap(True)
        v.addWidget(q)
        v.addSpacing(10)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.pain_buttons = []
        for n in range(1, 11):
            b = QPushButton(str(n))
            b.setObjectName("pain")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFont(font(10, QFont.Weight.DemiBold))
            b.clicked.connect(lambda _=False, n=n: self.pain_clicked(n))
            grid.addWidget(b, (n - 1) // 5, (n - 1) % 5)
            self.pain_buttons.append(b)
        v.addLayout(grid)
        legend = QHBoxLayout()
        a, z = QLabel("Sto bene"), QLabel("Molto male")
        for l in (a, z):
            l.setObjectName("muted")
            l.setFont(font(8))
        legend.addWidget(a)
        legend.addStretch()
        legend.addWidget(z)
        v.addSpacing(4)
        v.addLayout(legend)

        v.addStretch(1)

        note = QFrame()
        note.setObjectName("note")
        nl = QVBoxLayout(note)
        nl.setContentsMargins(14, 12, 14, 12)
        nt = QLabel("Baymax è un prototipo e non sostituisce un professionista. "
                    "In caso di emergenza chiama il <b>112</b>.")
        nt.setWordWrap(True)
        nt.setObjectName("muted")
        nt.setFont(font(8.5))
        nl.addWidget(nt)
        v.addWidget(note)
        v.addSpacing(12)

        credit = QLabel("By: Matteo Marigo")
        credit.setObjectName("muted")
        credit.setFont(font(8))
        credit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(credit)
        return side

    def _build_header(self):
        h = QHBoxLayout()
        h.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(2)
        hour = datetime.now().hour
        greet = "Buongiorno" if 5 <= hour < 13 else "Buon pomeriggio" if hour < 18 else "Buonasera"
        title = QLabel(f"{greet}, come ti senti oggi?")
        title.setFont(font(20, QFont.Weight.Bold, display=True))
        now = datetime.now()
        date = QLabel(f"{GIORNI[now.weekday()]} {now.day} {MESI[now.month - 1]} {now.year}")
        date.setObjectName("muted")
        date.setFont(font(10))
        col.addWidget(title)
        col.addWidget(date)
        h.addLayout(col)
        h.addStretch()

        self.voice_btn = QPushButton()
        self.voice_btn.setObjectName("ghost")
        self.voice_btn.setFont(font(9.5))
        self.voice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.voice_btn.setToolTip("Baymax legge ad alta voce le sue risposte")
        self.voice_btn.clicked.connect(self.toggle_voice)
        h.addWidget(self.voice_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.theme_btn = QPushButton()
        self.theme_btn.setObjectName("ghost")
        self.theme_btn.setFont(font(9.5))
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_btn.clicked.connect(self.toggle_theme)
        h.addWidget(self.theme_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        reset = QPushButton("↻  Nuova conversazione")
        reset.setObjectName("ghost")
        reset.setFont(font(9.5))
        reset.setCursor(Qt.CursorShape.PointingHandCursor)
        reset.clicked.connect(self.reset_conversation)
        h.addWidget(reset, 0, Qt.AlignmentFlag.AlignVCenter)
        return h

    def _build_metrics(self):
        row = QHBoxLayout()
        row.setSpacing(16)
        self.m_stress = MetricCard("🎧", "Livello di stress", "—", with_bar=True)
        self.m_umore = MetricCard("🙂", "Umore", "—")
        self.m_stato = MetricCard("💡", "Stato d'animo", "—")
        self.m_time = MetricCard("⏱️", "Tempo con Baymax", "0 min")
        for m in (self.m_stress, self.m_umore, self.m_stato, self.m_time):
            row.addWidget(m, 1)
        return row

    def _build_chat(self):
        card = QFrame()
        card.setObjectName("card")
        add_shadow(card)
        self.chat_card = card
        v = QVBoxLayout(card)
        v.setContentsMargins(22, 18, 22, 18)
        v.setSpacing(12)

        t = QLabel("CONVERSAZIONE")
        t.setObjectName("sectionTitle")
        t.setFont(font(8.5, QFont.Weight.Bold))
        v.addWidget(t)

        self.chat_view = ChatView()
        v.addWidget(self.chat_view, 1)

        self.chips = QWidget()
        cl = QHBoxLayout(self.chips)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(8)
        for s in SUGGESTIONS:
            c = QPushButton(s)
            c.setObjectName("chip")
            c.setFont(font(9))
            c.setCursor(Qt.CursorShape.PointingHandCursor)
            c.clicked.connect(lambda _=False, s=s: self.send_text(s))
            cl.addWidget(c)
        cl.addStretch()
        v.addWidget(self.chips)

        bar = QFrame()
        bar.setObjectName("inputBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(16, 4, 4, 4)
        self.input_field = QLineEdit()
        self.input_field.setObjectName("input")
        self.input_field.setFont(font(10.5))
        self.input_field.setPlaceholderText("Scrivi a Baymax come ti senti…")
        self.input_field.returnPressed.connect(self.send_message)
        # Baymax guarda la casella mentre scrivi
        self.input_field.textEdited.connect(lambda _t: self.avatar.attend(
            self.input_field.mapToGlobal(self.input_field.rect().center())))
        bl.addWidget(self.input_field, 1)

        self.mic_btn = QPushButton("🎤")
        self.mic_btn.setObjectName("micBtn")
        self.mic_btn.setFixedSize(40, 40)
        self.mic_btn.setFont(font(12))
        self.mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_btn.setToolTip("Registra un vocale")
        self.mic_btn.clicked.connect(self.toggle_recording)
        bl.addWidget(self.mic_btn)

        self.send_btn = QPushButton("➤")
        self.send_btn.setObjectName("sendBtn")
        self.send_btn.setFixedSize(40, 40)
        self.send_btn.setFont(font(13))
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.clicked.connect(self.send_message)
        bl.addWidget(self.send_btn)
        v.addWidget(bar)
        return card

    def _build_activities(self):
        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(290)
        add_shadow(card)
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 18, 14, 18)
        v.setSpacing(4)

        t = QLabel("ATTIVITÀ SUGGERITE")
        t.setObjectName("sectionTitle")
        t.setFont(font(8.5, QFont.Weight.Bold))
        v.addWidget(t)
        hint = QLabel("Tocca un'attività e Baymax ti guiderà")
        hint.setObjectName("muted")
        hint.setFont(font(9))
        v.addWidget(hint)
        v.addSpacing(8)

        self.activity_buttons = []
        for emoji, name, desc in ACTIVITIES:
            b = QPushButton()
            b.setObjectName("activity")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setMinimumHeight(64)
            bl = QHBoxLayout(b)
            bl.setContentsMargins(10, 8, 10, 8)
            bl.setSpacing(12)
            ic = QLabel(emoji)
            ic.setObjectName("metricIcon")
            ic.setFixedSize(40, 40)
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ic.setFont(font(14))
            txt = QVBoxLayout()
            txt.setSpacing(1)
            n = QLabel(name)
            n.setFont(font(10, QFont.Weight.DemiBold))
            d = QLabel(desc)
            d.setObjectName("muted")
            d.setFont(font(8.5))
            txt.addWidget(n)
            txt.addWidget(d)
            for w in (ic, n, d):
                w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            bl.addWidget(ic)
            bl.addLayout(txt, 1)
            b.clicked.connect(lambda _=False, name=name, desc=desc: self.send_text(
                f"Guidami passo passo in questa attività: {name} ({desc})."))
            v.addWidget(b)
            self.activity_buttons.append(b)
        v.addStretch(1)
        return card

    # ---------------------------------------------------------------- stato
    def _set_status(self, text, mode="ok"):
        """mode: ok (verde), busy (rosso), scan (azzurro), idle (grigio)."""
        self.status.setText(text)
        self.status.setProperty("mode", mode)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _refresh_status(self):
        """Mostra lo stato più importante del momento."""
        if self.closing or self.starting:
            return
        if self.recording:
            s = ("●  Ti sto ascoltando…", "scan")
        elif self.transcribing:
            s = ("●  Sto trascrivendo…", "busy")
        elif self.scanning:
            s = ("●  Scansione in corso…", "scan")
        elif self.busy:
            s = ("●  Sta pensando…", "busy")
        elif self.speaking:
            s = ("●  Sta parlando…", "ok")
        elif self.voice_loading:
            s = ("●  Prepara la voce…", "idle")
        elif self.avatar.sleeping:
            s = ("●  Sta riposando 💤", "idle")
        else:
            s = ("●  In ascolto", "ok")
        self._set_status(*s)

    def _set_inputs_enabled(self, enabled: bool):
        self.send_btn.setEnabled(enabled)
        self.mic_btn.setEnabled(enabled and self.recorder.available())
        for b in self.pain_buttons + self.activity_buttons:
            b.setEnabled(enabled)

    def _can_act(self):
        return not (self.busy or self.scanning or self.closing or self.starting
                    or self.recording or self.transcribing)

    def _on_sleep_changed(self, sleeping):
        self._refresh_status()

    # ---------------------------------------------------------------- voce
    def _update_voice_btn(self):
        self.voice_btn.setText("🔊  Voce attiva" if self.voice_on else "🔇  Voce spenta")

    def toggle_voice(self):
        self.voice_on = not self.voice_on
        self.settings.setValue("voice", "on" if self.voice_on else "off")
        self._update_voice_btn()
        if not self.voice_on:
            self.speaker.stop()

    def _auto_speak(self, text):
        if self.voice_on and not self.closing:
            self.speaker.speak(text)

    def _on_voice_state(self, st):
        self.voice_loading = st == "loading"
        self.speaking = st == "speaking"
        if not self.speaking:
            self.avatar.voice_level = 0.0
        self._refresh_status()

    def _on_voice_failed(self, msg):
        print("Voce non disponibile:", msg)
        if not self.voice_error_shown and not self.closing:
            self.voice_error_shown = True
            self.chat_view.add("Baymax", "Non riesco a usare la voce in questo momento, "
                                         "quindi per ora ti rispondo solo per iscritto.")

    def toggle_recording(self):
        if self.recording:
            self._stop_recording()
            return
        if not self._can_act() or not self.recorder.available():
            return
        self.speaker.stop()
        try:
            self.recorder.start()
        except Exception as e:
            self.chat_view.add("Baymax", f"Non riesco ad accedere al microfono.\n\n_{e}_")
            return
        self.recording = True
        self._set_inputs_enabled(False)
        self.mic_btn.setEnabled(True)
        self.mic_btn.setText("■")
        self.mic_btn.setToolTip("Ferma e invia il vocale")
        self.mic_btn.setProperty("rec", "true")
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        self.input_field.setEnabled(False)
        self.input_field.setPlaceholderText("Ti ascolto… clicca ■ quando hai finito")
        self._rec_started = datetime.now()
        QTimer.singleShot(MAX_RECORD_SECONDS * 1000, self._auto_stop_recording)
        self._refresh_status()

    def _auto_stop_recording(self):
        if self.recording and (datetime.now() - self._rec_started).total_seconds() >= MAX_RECORD_SECONDS - 0.5:
            self._stop_recording()

    def _on_mic_level(self, v):
        self.avatar.listen_level = v
        if self.recording:   # Baymax guarda verso il microfono
            self.avatar.attend(self.mic_btn.mapToGlobal(self.mic_btn.rect().center()))

    def _reset_mic_btn(self):
        self.mic_btn.setText("🎤")
        self.mic_btn.setToolTip("Registra un vocale")
        self.mic_btn.setProperty("rec", "false")
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        self.input_field.setEnabled(True)
        self.input_field.setPlaceholderText("Scrivi a Baymax come ti senti…")

    def _stop_recording(self):
        wav, secs = self.recorder.stop()
        self.recording = False
        self.avatar.listen_level = 0.0
        self._reset_mic_btn()
        if secs < 0.6:   # troppo corto: probabilmente un clic per sbaglio
            self._set_inputs_enabled(True)
            self._refresh_status()
            return
        self.transcribing = True
        self._set_inputs_enabled(False)
        self._refresh_status()
        self.transcriber = TranscribeWorker(wav)
        self.transcriber.done.connect(self._on_transcript)
        self.transcriber.failed.connect(self._on_transcript_failed)
        self.transcriber.start()

    def _on_transcript(self, text):
        self.transcribing = False
        if self.closing:
            return
        self._set_inputs_enabled(True)
        text = text.strip().strip('"“”«»').strip()
        if not text:
            self._refresh_status()
            self.chat_view.add("Baymax", "Non sono riuscito a sentirti bene. Puoi riprovare?")
            return
        self.send_text(text, shown="🎤  " + text)

    def _on_transcript_failed(self, msg):
        self.transcribing = False
        if self.closing:
            return
        self._set_inputs_enabled(True)
        self._refresh_status()
        self.chat_view.add("Baymax", "Non sono riuscito a trascrivere il vocale. " + FRIENDLY_ERRORS[error_kind(msg)])

    def _tick_clock(self):
        now = datetime.now()
        mins = int((now - self.started_at).total_seconds() // 60)
        self.m_time.set_value(f"{mins} min")

        if self.charging:
            return
        elapsed = (now - self.battery_since).total_seconds() / 60
        level = max(0.05, 1 - elapsed / BATTERY_MINUTES)
        self.battery.set_level(level)
        self.battery_lbl.setText(f"{round(level * 100)}%")
        self.avatar.low_battery = clamp((0.2 - level) / 0.15)
        if level <= 0.2 and not self.battery_warned and self._can_act():
            self.battery_warned = True
            self.chat_view.add("Baymax", "La mia batteria è quasi scarica… mi sento un po' assonnato. 🔋 "
                                         "Clicca sull'icona della batteria per ricaricarmi.")

    def recharge(self):
        if self.charging or self.closing:
            return
        self.charging = True
        self.battery.charging = True
        self.avatar.poke()
        anim = QVariantAnimation(self)
        anim.setDuration(1300)
        anim.setStartValue(self.battery.level)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

        def step(v):
            self.battery.set_level(float(v))
            self.battery_lbl.setText(f"{round(float(v) * 100)}%")
            self.avatar.low_battery = clamp((0.2 - float(v)) / 0.15)

        def done():
            self.charging = False
            self.battery.charging = False
            self.battery.update()
            self.battery_since = datetime.now()
            self.battery_warned = False
            self.avatar.hop()

        anim.valueChanged.connect(step)
        anim.finished.connect(done)
        anim.start()
        self._charge_anim = anim

    # ---------------------------------------------------------------- logica
    def set_busy(self, busy: bool):
        self.busy = busy
        self.avatar.set_thinking(busy)
        self._refresh_status()
        self._set_inputs_enabled(not busy)
        if busy:
            self.chat_view.show_typing()
        else:
            self.chat_view.hide_typing()
            self.input_field.setFocus()

    def pain_clicked(self, n: int):
        """Scala del dolore: Baymax inclina la testa e fa la scansione, poi risponde."""
        if not self._can_act():
            return
        self.speaker.stop()
        self.scanning = True
        self._set_inputs_enabled(False)
        self._refresh_status()
        self.avatar.tilt()
        self.avatar.scan(lambda: self._after_scan(n))

    def _after_scan(self, n):
        self.scanning = False
        if self.closing:
            return
        self.send_text(f"Su una scala da 1 a 10, il mio livello di malessere oggi è {n}.")

    def send_message(self):
        self.send_text(self.input_field.text())

    def send_text(self, text: str, shown: str = None):
        user_text = text.strip()
        if not user_text or not self._can_act():
            return

        self.speaker.stop()
        self.avatar.poke()
        self.chips.hide()
        self.chat_view.add("Tu", shown or user_text)
        self.input_field.clear()

        if QUIT_PHRASE in user_text.lower():
            self.start_exit("Sono felice di esserti stato d'aiuto! Abbi cura di te. 👋")
            return

        if check_crisis(user_text):
            self.chat_view.add("Baymax", CRISIS_RESPONSE, kind="crisis")
            self.avatar.mood = "worried"
            self._auto_speak(CRISIS_RESPONSE)
            return

        if is_positive(user_text):
            FistBump(self.chat_card)
            self.avatar.hop()

        self.set_busy(True)
        self.worker = WorkerThread(self.chat, self.chat_model, user_text)
        self.worker.progress.connect(self._on_progress)
        self.worker.finished.connect(self.handle_response)
        self.worker.start()

    def handle_response(self, data: dict):
        if self.closing:
            return
        self.set_busy(False)
        if data.get("_chat") is not None:      # la chat continua sul modello che ha risposto
            self.chat, self.chat_model = data["_chat"], data["_model"]
        reply = str(data.get("risposta", "")).strip() or "…"
        self.chat_view.add("Baymax", reply)
        if not data.get("_error"):
            self._auto_speak(reply)
        if data.get("_auth"):
            QTimer.singleShot(500, self.ask_key)

        stress = str(data.get("stress", "")).strip()
        if stress.lower() in STRESS_MAP:
            level, color_key = STRESS_MAP[stress.lower()]
            self.m_stress.set_value(stress.capitalize(), pop=True)
            self.m_stress.bar.set_level(level, color_key)
            # stress alto: Baymax si preoccupa e respira più lentamente, per calmarti
            self.avatar.mood = "worried" if stress.lower() == "alto" else "normal"

        umore = str(data.get("umore", "")).strip()
        if umore:
            self.m_umore.set_value(umore.capitalize(), UMORE_ICON.get(umore.lower()), pop=True)
            if umore.lower() == "positivo":
                self.avatar.hop()

        stato = str(data.get("stato", "")).strip()
        if stato:
            self.m_stato.set_value(stato.capitalize(), STATO_ICON.get(stato.lower()), pop=True)

    def reset_conversation(self):
        if not self._can_act():
            return
        self.chat = self._new_chat()
        self.chat_model = MODEL
        self.chat_view.clear()
        self.chips.show()
        self.m_stress.set_value("—")
        self.m_stress.bar.set_level(0, "green")
        self.m_umore.set_value("—", "🙂")
        self.m_stato.set_value("—", "💡")
        self.avatar.mood = "normal"
        self.started_at = datetime.now()
        self._tick_clock()
        self.speaker.stop()
        self.chat_view.add("Baymax", "Eccomi di nuovo. Come ti senti adesso?")
        self._auto_speak("Eccomi di nuovo. Come ti senti adesso?")

    # ---------------------------------------------------------------- uscita
    def start_exit(self, goodbye: str):
        """Saluto → Baymax si sgonfia → la finestra sfuma → chiusura."""
        if self.closing:
            return
        self.closing = True
        self.speaker.stop()
        if self.recording:
            self.recorder.stop()
            self.recording = False
            self.avatar.listen_level = 0.0
        self.chat_view.hide_typing()
        self.chat_view.add("Baymax", goodbye)
        self.avatar.set_thinking(False)
        self._set_status("●  Arrivederci", "busy")
        self.input_field.setEnabled(False)
        self._set_inputs_enabled(False)
        QTimer.singleShot(900, lambda: self.avatar.deflate(self._fade_out))

    def _fade_out(self):
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(500)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade.finished.connect(self._really_quit)
        self._fade.start()

    def _really_quit(self):
        for t in [self.worker, self.transcriber, *self.speaker.workers]:
            if t is not None and t.isRunning():
                t.wait(3000)
        QApplication.instance().quit()

    def check_updates(self, manual=False):
        """Controlla su GitHub se c'è una versione nuova (all'avvio, oppure con Ctrl+U)."""
        if self.closing or getattr(self, "_update_busy", False):
            return
        self._update_busy = True
        self._upd_checker = UpdateChecker()

        def finished_check():
            self._update_busy = False

        def on_found(version, url, notes):
            finished_check()
            if self.closing:
                return
            dlg = UpdateDialog(self, version, url, notes)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.setup_path:
                try:
                    launch_installer(dlg.setup_path)
                except Exception as e:
                    self.chat_view.add("Baymax", f"Non sono riuscito ad avviare l'aggiornamento: {e}")
                    return
                self.start_exit("Mi aggiorno! Torno tra un attimo. 🔄")

        def on_none():
            finished_check()
            if manual:
                self.chat_view.add("Baymax", f"Hai già l'ultima versione di Baymax ({APP_VERSION}). 👍")

        def on_failed(msg):
            finished_check()
            print(f"[Baymax] controllo aggiornamenti: {msg}")
            if manual:
                self.chat_view.add("Baymax", "Non riesco a controllare gli aggiornamenti adesso. "
                                             "Controlla la connessione e riprova più tardi.")

        self._upd_checker.found.connect(on_found)
        self._upd_checker.none.connect(on_none)
        self._upd_checker.failed.connect(on_failed)
        if manual:
            self.chat_view.add("Baymax", "Controllo se ci sono aggiornamenti… 🔍")
        self._upd_checker.start()

    def ask_key(self):
        """Apre la finestra per inserire o cambiare la chiave (anche con Ctrl+K)."""
        if self.closing or getattr(self, "_key_dialog_open", False):
            return
        self._key_dialog_open = True
        try:
            dlg = KeyDialog(self, change=not key_missing())
            if dlg.exec() == QDialog.DialogCode.Accepted:
                # nuova chat col nuovo client, tenendo la conversazione fatta finora
                try:
                    history = self.chat.get_history(curated=True)
                except Exception:
                    history = []
                self.chat = new_chat(self.chat_model, history)
                self.chat_view.add("Baymax", "Chiave salvata! Ora possiamo parlare. Come ti senti oggi?")
        finally:
            self._key_dialog_open = False

    def closeEvent(self, event):
        # Anche chiudendo con la X, Baymax saluta e si sgonfia
        if not self.closing:
            event.ignore()
            self.start_exit("Arrivederci! Abbi cura di te. 👋")
        else:
            event.accept()


def avvia_gui():
    app = QApplication(sys.argv)
    app.setFont(font(10))
    # Primo avvio senza chiave: la chiediamo prima di aprire Baymax
    if key_missing():
        KeyDialog().exec()
    window = BaymaxDashboard()
    QShortcut(QKeySequence("Ctrl+K"), window, activated=window.ask_key)
    QShortcut(QKeySequence("Ctrl+U"), window, activated=lambda: window.check_updates(manual=True))
    window.show()
    # Controllo automatico degli aggiornamenti, solo nell'app installata (non quando provi gui.py)
    if getattr(sys, "frozen", False):
        QTimer.singleShot(4000, window.check_updates)
    sys.exit(app.exec())


if __name__ == "__main__":
    avvia_gui()
