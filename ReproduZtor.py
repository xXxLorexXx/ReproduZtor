import sys
import os
import json
import random
import cv2
import time
import re
import platform
import subprocess
import numpy as np
import logging
import traceback
import ctypes
import shutil
import tempfile
import bisect
import math
import hashlib
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from datetime import datetime

# ───────────────── FFMPEG CON AV1 PARA EL MOTOR DE VÍDEO DE QT ─────────────────
# Las bibliotecas de FFmpeg que trae Qt no tienen decodificador AV1 por software (dav1d): en equipos cuya
# tarjeta gráfica no decodifica AV1 (vídeos de YouTube, .webm...) se oía el audio con la pantalla en negro.
# En la carpeta ffmpeg_av1 van las mismas bibliotecas (FFmpeg 7.1, la versión de Qt 6.11) con dav1d. Se cargan
# ANTES de que Qt cargue las suyas: Windows reutiliza la que ya está en memoria con ese nombre.
APP_NAME = "ReproduZtor"
IS_MAC = sys.platform == "darwin"
APP_TITLE = APP_NAME + (" - WIN11 EDITION" if os.name == "nt" else "")
FILE_MANAGER = "Finder" if IS_MAC else "Explorador"

FFMPEG_AV1_LOADED = False
def _preload_ffmpeg_av1():
    global FFMPEG_AV1_LOADED
    if os.name != "nt": return
    root = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    names = ("avutil-59.dll", "swresample-5.dll", "swscale-8.dll", "avcodec-61.dll", "avformat-61.dll")  # orden de dependencias
    base = None
    for cand in (os.path.join(root, "ffmpeg_av1"), os.path.join(root, "Reproductor Clásico", "ffmpeg_av1")):
        if all(os.path.isfile(os.path.join(cand, n)) for n in names):
            base = cand; break
    if not base: return
    try:
        for n in names: ctypes.WinDLL(os.path.join(base, n))
        FFMPEG_AV1_LOADED = True
    except OSError:
        pass
_preload_ffmpeg_av1()

from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                             QHBoxLayout, QPushButton, QSlider, QLabel, 
                             QListWidget, QListWidgetItem, QFileDialog, 
                             QLineEdit, QComboBox, QCheckBox, QMessageBox, 
                             QSplitter, QDialog, QFormLayout, QSpinBox, 
                             QProgressBar, QGroupBox, QDialogButtonBox, QMenu, 
                             QInputDialog, QStyleOptionSlider, QStyle, QKeySequenceEdit, 
                             QTableWidget, QTableWidgetItem, QHeaderView, QFrame, QSizePolicy, 
                             QDoubleSpinBox, QTextEdit, QTabWidget, QGridLayout, QStackedWidget)
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput, QMediaMetaData, QVideoSink, QVideoFrame, QtVideo
from PyQt6.QtWidgets import QListView, QAbstractItemView
from PyQt6.QtCore import QAbstractListModel, QModelIndex
from PyQt6.QtGui import QFont
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtCore import (Qt, QUrl, QTimer, QThread, QObject, pyqtSignal, QStandardPaths, QPoint, QPointF, QSize,
                          QRect, QRectF, QEvent)
from PyQt6.QtGui import (QDragEnterEvent, QDropEvent, QShortcut, QKeySequence, 
                         QAction, QImage, QPixmap, QPainter, QColor, QPen, 
                         QDesktopServices, QIcon, QPalette, QWindow, QCursor, QPainterPath, QFontMetrics,
                         QLinearGradient, QPolygonF)

try:
    import send2trash
    SEND2TRASH_AVAILABLE = True
except ImportError:
    SEND2TRASH_AVAILABLE = False

# ───────────────── BUSCAR FFMPEG ─────────────────
FFMPEG_EXE = shutil.which("ffmpeg")
if not FFMPEG_EXE and sys.platform == "darwin":
    # En Mac, una app abierta desde el Finder no ve el PATH de Homebrew: se mira en sus rutas habituales
    for _cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if os.path.isfile(_cand) and os.access(_cand, os.X_OK):
            FFMPEG_EXE = _cand; break
if not FFMPEG_EXE:
    try:
        import imageio_ffmpeg
        FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
        # En Mac/Linux el binario incluido en la app puede perder el permiso de ejecución
        if FFMPEG_EXE and os.name != 'nt' and not os.access(FFMPEG_EXE, os.X_OK):
            try: os.chmod(FFMPEG_EXE, 0o755)
            except Exception: pass
    except Exception:
        pass

# ───────────────── LOGGING ─────────────────
LOG_FILE = os.path.join(os.path.expanduser("~"), "reprozuctor_win11_crashlog.txt")
if IS_MAC:
    try:
        os.makedirs(os.path.expanduser("~/Library/Logs"), exist_ok=True)
        LOG_FILE = os.path.expanduser("~/Library/Logs/ReproduZtor.log")
    except Exception: pass
# Log rotativo: como máximo ~2 MB por archivo y 2 copias antiguas (antes crecía sin límite)
_log_handlers = [logging.StreamHandler(sys.stdout)] if sys.stdout else []  # en el .exe sin consola stdout es None
try:
    _rfh = RotatingFileHandler(LOG_FILE, mode='a', maxBytes=2 * 1024 * 1024, backupCount=2, encoding='utf-8')
    # PRIVACIDAD: el registro que se ve con «🐞 Log» empieza vacío en cada sesión (lleva las rutas de los vídeos
    # abiertos: la siguiente persona veía lo que había visto la anterior). Lo anterior pasa a las copias .1/.2.
    try:
        if os.path.getsize(LOG_FILE) > 0: _rfh.doRollover()
    except Exception:
        pass   # (otro ReproduZtor abierto lo tiene en uso, o aún no existe)
    _log_handlers.insert(0, _rfh)
except Exception:
    pass
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s', handlers=_log_handlers)

def crash_handler(etype, value, tb):
    error_msg = "".join(traceback.format_exception(etype, value, tb))
    logging.critical(f"🔥 CRASH FATAL:\n{error_msg}")
    sys.__excepthook__(etype, value, tb)
sys.excepthook = crash_handler

logging.info(f"🚀 INICIO {APP_TITLE} - Log: {LOG_FILE}")

# ───────────────── AJUSTES OS WINDOWS 11 ─────────────────
CURRENT_OS = platform.system()
if CURRENT_OS == "Windows":
    try:
        myappid = 'reprozuctor.video.ultimate.win11.v104' 
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except Exception: pass

# ───────────────── UTILIDADES (ESTABILIDAD) ─────────────────
# Oculta la ventana de consola de ffmpeg en Windows
_NO_WINDOW = 0x08000000 if os.name == 'nt' else 0  # CREATE_NO_WINDOW

def imwrite_unicode(path, img, params=None):
    """cv2.imwrite falla en silencio en Windows con rutas con tildes/ñ. Esto sí las admite."""
    try:
        ext = os.path.splitext(path)[1] or ".png"
        ok, buf = cv2.imencode(ext, img, params or [])
        if not ok: return False
        buf.tofile(path)
        return True
    except Exception as e:
        logging.error(f"No se pudo guardar la imagen {path}: {e}")
        return False

def run_ffmpeg(args, should_continue=lambda: True):
    """Ejecuta ffmpeg sin bloquear pipes, cancelable. Devuelve (ok, texto_error)."""
    if not FFMPEG_EXE: return False, "FFmpeg no encontrado"
    cmd = [FFMPEG_EXE, '-hide_banner', '-nostdin', '-loglevel', 'error'] + list(args)
    with tempfile.TemporaryFile() as errf:   # stderr a archivo: imposible que se llene el pipe
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errf, creationflags=_NO_WINDOW)
        except Exception as e:
            return False, str(e)
        while True:
            try:
                proc.wait(timeout=0.15); break
            except subprocess.TimeoutExpired:
                if not should_continue():
                    proc.kill(); proc.wait()
                    return False, "Cancelado"
        errf.seek(0)
        err = errf.read().decode('utf-8', 'replace').strip()
    return proc.returncode == 0, err[-800:]

def atomic_json_dump(path, data):
    """Guarda JSON de forma segura: escribe en temporal y sustituye; conserva copia .bak."""
    tmp = path + ".tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
        f.flush(); os.fsync(f.fileno())
    if os.path.exists(path):
        try: shutil.copy2(path, path + ".bak")
        except Exception: pass
    os.replace(tmp, path)

def load_json_with_backup(path):
    """Lee el JSON; si está corrupto intenta la copia .bak. Devuelve dict o None."""
    for p in (path, path + ".bak"):
        if not os.path.exists(p): continue
        try:
            with open(p, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict):
                if p != path: logging.warning(f"Configuración principal dañada; se recuperó desde {p}")
                return d
        except Exception as e:
            logging.error(f"No se pudo leer {p}: {e}")
    return None

def remove_partial(path):
    try:
        if path and os.path.exists(path): os.remove(path)
    except Exception: pass

# ───────────────── VÍDEOS QUE QT NO PUEDE DECODIFICAR (AV1...) ─────────────────
# Qt reproduce el audio pero deja la imagen en negro si el equipo no tiene decodificador para el códec del
# vídeo (p. ej. AV1, típico de YouTube, en portátiles sin AV1 por hardware). En ese caso se hace una copia
# compatible (H.264) con FFmpeg, que sí trae decodificador AV1, y se reproduce esa. Se guarda para la próxima vez.
COMPAT_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Reprodux", "compatibles")
COMPAT_MAX_BYTES = 15 * 1024 ** 3   # como mucho ~15 GB de copias; se borran las más antiguas
# Codificadores por orden de preferencia: primero los de la tarjeta gráfica (rápidos y archivos pequeños)
COMPAT_ENCODERS = [
    ("Intel Quick Sync", ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "24", "-look_ahead", "0", "-pix_fmt", "nv12"]),
    ("NVIDIA", ["-c:v", "h264_nvenc", "-preset", "p2", "-cq", "24", "-pix_fmt", "yuv420p"]),
    ("AMD", ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "24", "-qp_p", "24", "-pix_fmt", "yuv420p"]),
    ("procesador", ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p"]),
]
if IS_MAC:
    # en Mac no hay Quick Sync / NVENC / AMF: primero el codificador por hardware de Apple
    COMPAT_ENCODERS = [("VideoToolbox", ["-c:v", "h264_videotoolbox", "-b:v", "8M", "-pix_fmt", "yuv420p"])] + \
                      [e for e in COMPAT_ENCODERS if e[0] == "procesador"]

def probe_duration_ms(path):
    """Duración de un vídeo leída por FFmpeg (para formatos que Qt ni siquiera abre). 0 si no se sabe."""
    if not FFMPEG_EXE: return 0
    try:
        r = subprocess.run([FFMPEG_EXE, "-hide_banner", "-nostdin", "-i", path], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20, creationflags=_NO_WINDOW)
        m = re.search(rb"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
        if m: return int((int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) * 1000)
    except Exception:
        pass
    return 0

def probe_video_codec(path):
    """Códec del vídeo según FFmpeg ('av1', 'h264'...), leyendo solo la cabecera (~0,2 s). '' si no se sabe."""
    if not FFMPEG_EXE: return ""
    try:
        r = subprocess.run([FFMPEG_EXE, "-hide_banner", "-nostdin", "-i", path], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15, creationflags=_NO_WINDOW)
        for line in r.stderr.decode("utf-8", "replace").splitlines():
            m = re.search(r"Stream #\S+.*?: Video: (\w+)", line)
            if m and "attached pic" not in line: return m.group(1).lower()
    except Exception:
        pass
    return ""

# Códecs que este equipo NO muestra (aprendidos la primera vez que pasa). Con ellos se va directo a la copia
# compatible, sin la fase de «suena pero no se ve» mientras se detectaba el problema.
_BAD_CODECS_FILE = os.path.join(COMPAT_DIR, "codecs_sin_imagen.json")
def load_bad_codecs():
    try:
        with open(_BAD_CODECS_FILE, encoding="utf-8") as f: return set(json.load(f))
    except Exception:
        return set()
BAD_CODECS = load_bad_codecs()
# Si la tarjeta gráfica de este equipo no muestra AV1 (aprendido) y están cargadas las bibliotecas con dav1d,
# se decodifica por software: Qt no sabe usar la gráfica para unos formatos y el procesador para otros, y con la
# gráfica elegiría su AV1 por hardware (que aquí falla) en vez de dav1d. Así AV1 se ve al instante, como en VLC.
# En un equipo con AV1 por hardware se sigue usando la gráfica para todo.
# IMPORTANTE: con estas bibliotecas se decodifica SIEMPRE por software. Antes solo se hacía si el equipo ya había
# «aprendido» que su gráfica no hace AV1; un día no se pudo leer ese dato, Qt intentó AV1 con la gráfica Intel
# (que no lo soporta), el controlador fue perdiendo memoria en cada intento y el equipo acabó bloqueándose.
AV1_SOFTWARE = FFMPEG_AV1_LOADED
if AV1_SOFTWARE:
    os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"] = "none"
logging.info(f"FFmpeg con AV1 (dav1d): {'cargado' if FFMPEG_AV1_LOADED else 'NO encontrado'}; "
             f"decodificación {'por software (AV1 directo)' if AV1_SOFTWARE else 'con la tarjeta gráfica'}")

def codec_needs_compat(codec):
    """¿Hay que convertir este códec para verlo aquí? (AV1 ya no, si se decodifica con dav1d)"""
    return codec in BAD_CODECS and not (codec == "av1" and AV1_SOFTWARE)

def known_bad_before_open(path):
    """
    Sin las bibliotecas con dav1d: antes de dar a Qt un archivo se mira su códec (~0,2 s) y, si es uno que este
    equipo no muestra, ni se intenta (intentar AV1 con una gráfica que no lo soporta puede agotar la memoria).
    """
    if not FFMPEG_EXE or not any(codec_needs_compat(c) for c in BAD_CODECS): return False
    return codec_needs_compat(probe_video_codec(path))

class _MemStatus(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
def free_commit_gb():
    """Memoria virtual libre en todo el sistema (RAM + archivo de paginación), en GB. 99 si no se sabe."""
    try:
        m = _MemStatus(); m.dwLength = ctypes.sizeof(_MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)): return m.ullAvailPageFile / 2 ** 30
    except Exception:
        pass
    return 99.0
LOW_MEMORY_GB = 1.5   # por debajo de esto no se empiezan conversiones (cada FFmpeg necesita cientos de MB)
def remember_bad_codec(codec):
    if not codec or codec in BAD_CODECS: return
    BAD_CODECS.add(codec)
    try:
        os.makedirs(COMPAT_DIR, exist_ok=True); atomic_json_dump(_BAD_CODECS_FILE, sorted(BAD_CODECS))
        logging.info(f"Códec sin imagen en este equipo (se convertirá directamente a partir de ahora): {codec}")
    except Exception:
        pass

class CodecProbeThread(QThread):
    """Lee el códec de un vídeo en segundo plano, para no frenar la apertura de los vídeos normales."""
    result = pyqtSignal(str, str)   # ruta, códec
    def __init__(self, path, parent=None):
        super().__init__(parent); self.path = path
    def run(self):
        self.result.emit(self.path, probe_video_codec(self.path))

def compat_cache_path(path):
    """Ruta de la copia compatible de un vídeo (cambia si el original se modifica)."""
    st = os.stat(path)
    key = hashlib.sha1(f"{os.path.abspath(path).lower()}|{st.st_size}|{int(st.st_mtime)}".encode("utf-8")).hexdigest()[:16]
    stem = re.sub(r'[^\w\- ]+', '', Path(path).stem)[:50].strip() or "video"
    return os.path.join(COMPAT_DIR, f"{stem}_{key}.mp4")

def compat_cached(path):
    """Si ya existe una copia compatible de este vídeo, su ruta; si no, None."""
    try:
        p = compat_cache_path(path)
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            try: os.utime(p, None)   # "usada hace poco": no se borra al hacer sitio
            except Exception: pass
            return p
    except Exception:
        pass
    return None

def prune_compat_cache(keep=None):
    """Borra las copias compatibles más antiguas si entre todas pasan de COMPAT_MAX_BYTES."""
    try:
        files = [os.path.join(COMPAT_DIR, f) for f in os.listdir(COMPAT_DIR) if f.endswith(".mp4")]
        files = sorted(files, key=lambda f: os.path.getmtime(f))
        total = sum(os.path.getsize(f) for f in files)
        for f in files:
            if total <= COMPAT_MAX_BYTES: break
            if keep and os.path.normcase(f) == os.path.normcase(keep): continue
            try:
                sz = os.path.getsize(f); os.remove(f); total -= sz
            except Exception: pass
    except Exception:
        pass

# ───────────────── ESTILOS (TEMA CLARO: DEGRADADO BLANCO → NARANJA) ─────────────────
STYLE_SHEET = """
QMainWindow, QDialog, QMessageBox, QInputDialog {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #FFFFFF, stop:0.45 #FFF3E6, stop:0.8 #FFD2A6, stop:1 #FFB067);
}
QWidget {
    color: #3B2414;
    font-family: 'Segoe UI', 'Roboto', sans-serif;
    font-size: 13px;
}
QToolTip { background-color: #FFFFFF; color: #3B2414; border: 1px solid #F3B27A; border-radius: 6px; padding: 4px 8px; }

/* ---------- Paneles ---------- */
#VideoStack { background-color: #000000; }
#ControlsBar { background-color: rgba(255, 255, 255, 0.93); border-top: 1px solid #F6C89B; }
#Sidebar { background-color: rgba(255, 255, 255, 0.45); border-left: 1px solid #F6C89B; }
#AppTitle { font-size: 17px; font-weight: 700; color: #E2620A; padding: 2px 2px 6px 2px; }
#SectionTitle { font-size: 11px; font-weight: 700; color: #B8672A; letter-spacing: 1px; padding-top: 6px; }
#TimeLabel { font-weight: 600; color: #3B2414; min-width: 56px; }

/* ---------- Botones (base) ---------- */
QPushButton {
    background-color: #FFFFFF; color: #7A3E0C;
    border: 1px solid #F3B27A; border-radius: 12px;
    padding: 6px 9px;
}
QPushButton:hover { background-color: #FFF1E3; border-color: #EE8E3C; }
QPushButton:pressed { background-color: #FFD9B5; }
QPushButton:disabled { background-color: #F6F1EC; color: #B9A89A; border-color: #E8DDD2; }

/* Colores por tipo de botón */
QPushButton[role="primary"] { background-color: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #FF9A3D, stop:1 #F27405); color: white; border: 1px solid #E06A00; font-weight: 700; }
QPushButton[role="primary"]:hover { background-color: #FF8A1F; }
QPushButton[role="primary"]:pressed { background-color: #D96300; }
QPushButton[role="play"] { min-width: 46px; max-width: 46px; min-height: 46px; max-height: 46px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #FF9A3D, stop:1 #F27405); color: white; border: 2px solid #FFFFFF; border-radius: 23px; font-size: 18px; font-weight: 700; padding: 0px; }
QPushButton[role="play"]:hover { background-color: #FF8A1F; }
QPushButton[role="play"]:pressed { background-color: #D96300; }
QPushButton[role="transport"] { min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: #FFFFFF; color: #E2620A; border: 1px solid #F3B27A; border-radius: 18px; font-size: 15px; padding: 0px; }
QPushButton[role="transport"]:hover { background-color: #FFF1E3; }
QPushButton[role="toggle"] { min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: #F5FCFB; color: #00796B; border: 1px solid #D2EEEA; border-radius: 18px; font-size: 15px; padding: 0px; }
QPushButton[role="toggle"]:hover { background-color: #E9F7F5; border-color: #A9DDD6; }
QPushButton[role="toggle"][active="true"] { background-color: #DDF4F0; border: 2px solid #4DB6AC; }
QPushButton[role="tool"][active="true"] { background-color: #FFF7DC; border: 2px solid #F2B705; }
QPushButton[role="tool"] { min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: #F1ECFA; color: #5E35B1; border: 1px solid #CDBDF0; border-radius: 18px; font-size: 15px; padding: 0px; }
QPushButton[role="tool"]:hover { background-color: #E6DDF7; }
QPushButton[role="sound"] { min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: #EAF3FD; color: #1565C0; border: 1px solid #AFCFF2; border-radius: 18px; font-size: 15px; padding: 0px; }
QPushButton[role="sound"]:hover { background-color: #DCEBFB; }
QPushButton[role="seg"] { min-width: 24px; max-width: 24px; min-height: 22px; max-height: 22px; background-color: #FFF6EE; color: #B8672A; border: 1px solid #F6C89B; border-radius: 11px; font-size: 11px; font-weight: 600; padding: 0px; }
QPushButton[role="seg"]:hover { background-color: #FFE3C7; }
QPushButton[role="info"] { background-color: #EAF3FD; color: #1565C0; border: 1px solid #AFCFF2; }
QPushButton[role="info"]:hover { background-color: #DCEBFB; }
QPushButton[role="violet"] { background-color: #F1ECFA; color: #5E35B1; border: 1px solid #CDBDF0; }
QPushButton[role="violet"]:hover { background-color: #E6DDF7; }
QPushButton[role="teal"] { background-color: #E6F6F4; color: #00796B; border: 1px solid #9ED8D0; }
QPushButton[role="teal"]:hover { background-color: #D3EFEB; }
QPushButton[role="success"] { background-color: #EAF6EA; color: #2E7D32; border: 1px solid #A9D8AB; }
QPushButton[role="success"]:hover { background-color: #DAF0DB; }
QPushButton[role="danger"] { background-color: #FDECEC; color: #C62828; border: 1px solid #F2AAAA; }
QPushButton[role="danger"]:hover { background-color: #FADADA; }
QPushButton[role="live"] { background-color: #FFF1F1; color: #B71C1C; border: 1px solid #F4B6B6; font-weight: 600; }
QPushButton[role="live"]:hover { background-color: #FFE1E1; border-color: #E57373; }
QPushButton[role="live"][active="true"] { background-color: #E53935; color: #FFFFFF; border: 1px solid #C62828; }
QPushButton[role="tile"] { min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; padding: 0px; border-radius: 12px;
    background-color: #FFFFFF; color: #7A3E0C; border: 1px solid #F3C9A0; font-size: 12px; font-family: 'Segoe UI Symbol', 'Segoe UI'; }
QPushButton[role="tile"]:hover { background-color: #FFF1E3; }
QPushButton[role="tile"][active="true"] { background-color: #DDF4F0; border: 1px solid #4DB6AC; }
QPushButton[role="tilebig"] { padding: 4px 10px; border-radius: 10px; background-color: #FFF6EE; color: #7A3E0C; border: 1px solid #F3C9A0; }
QPushButton[role="tilebig"]:hover { background-color: #FFE3C7; }
QPushButton[role="donate"] { background-color: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #FFD66B, stop:1 #FFB627); color: #4A2A00; border: 1px solid #E59E00; border-radius: 11px; font-weight: 700; padding: 3px 10px; }
QPushButton[role="donate"]:hover { background-color: #FFC94A; border-color: #C98700; }
#MadePor { color: #B89A84; font-size: 10px; font-style: italic; padding-top: 2px; }
QPushButton#SectionToggle { background: transparent; border: none; border-radius: 4px; padding: 6px 2px 0px 0px; text-align: left;
    font-size: 11px; font-weight: 700; color: #B8672A; letter-spacing: 1px; }
QPushButton#SectionToggle:hover { color: #E2620A; background: transparent; }

/* ---------- Entradas ---------- */
QLineEdit, QSpinBox, QKeySequenceEdit, QDoubleSpinBox {
    background-color: #FFFFFF; border: 1px solid #F3C9A0; padding: 4px 6px; border-radius: 10px; color: #3B2414;
    selection-background-color: #F57C00; selection-color: white;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QKeySequenceEdit:focus { border: 1px solid #F57C00; }
QComboBox { background-color: #FFFFFF; border: 1px solid #F3C9A0; padding: 4px 10px; border-radius: 10px; color: #3B2414; }
QComboBox:hover { border-color: #EE8E3C; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 22px; border: none; background: transparent; }
QComboBox:disabled { background-color: #F6F1EC; color: #B9A89A; }
QComboBox QAbstractItemView { background-color: #FFFFFF; color: #3B2414; border: 1px solid #F3C9A0; selection-background-color: #FFD9B5; selection-color: #3B2414; outline: none; }

QCheckBox { spacing: 6px; background: transparent; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 5px; border: 1px solid #E8A86C; background: #FFFFFF; }
QCheckBox::indicator:checked { background: #F57C00; border-color: #E06A00; }

/* ---------- Lista ---------- */
QListWidget { background-color: rgba(255, 255, 255, 0.9); border: 1px solid #F3C9A0; border-radius: 12px; outline: none; padding: 4px; color: #3B2414; }
QListWidget::item { padding: 3px 8px; border-radius: 7px; margin: 0px 1px; }
QListWidget::item:selected { background-color: #F57C00; color: white; }
QListWidget::item:hover:!selected { background-color: #FFF0E0; }
QListView#TileList, QListView#Playlist { background-color: rgba(255, 255, 255, 0.9); border: 1px solid #F3C9A0; border-radius: 12px; outline: none; padding: 4px; color: #3B2414; }
QListView#TileList::item, QListView#Playlist::item { padding: 3px 8px; border-radius: 7px; margin: 0px 1px; }
QListView#TileList::item:selected, QListView#Playlist::item:selected { background-color: #F57C00; color: white; }
QListView#TileList::item:hover:!selected, QListView#Playlist::item:hover:!selected { background-color: #FFF0E0; }

/* ---------- Sliders ---------- */
QSlider { background: transparent; }
QSlider::groove:horizontal { height: 6px; background: #F6DEC6; border-radius: 3px; }
QSlider::sub-page:horizontal { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #FFB067, stop:1 #F27405); border-radius: 3px; }
QSlider::handle:horizontal { background: #FFFFFF; border: 2px solid #F27405; width: 12px; height: 12px; margin: -5px 0; border-radius: 8px; }
QSlider::handle:horizontal:hover { background: #FFE3C7; }
QSlider::sub-page:horizontal:disabled { background: #D9CFC6; }
QSlider::handle:horizontal:disabled { border-color: #C8B8AA; }

/* ---------- Progreso / menús / tablas ---------- */
QProgressBar { border: 1px solid #F3C9A0; border-radius: 9px; text-align: center; background-color: #FFFFFF; color: #3B2414; font-weight: bold; min-height: 18px; }
QProgressBar::chunk { background-color: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #FFB067, stop:1 #F27405); border-radius: 8px; }

QMenu { background-color: #FFFFFF; color: #3B2414; border: 1px solid #F3C9A0; border-radius: 8px; padding: 5px; }
QMenu::item { padding: 6px 22px; border-radius: 6px; }
QMenu::item:selected { background-color: #FFE3C7; color: #3B2414; }
QMenu::separator { height: 1px; background: #F6DEC6; margin: 4px 8px; }

QTableWidget { gridline-color: #F6DEC6; background-color: #FFFFFF; border: 1px solid #F3C9A0; border-radius: 8px; }
QHeaderView::section { background-color: #FFF1E3; color: #7A3E0C; padding: 5px; border: none; border-bottom: 1px solid #F3C9A0; font-weight: 600; }
QTextEdit { background-color: #2A1E16; color: #FFE0B8; font-family: 'Consolas', monospace; border: 1px solid #F3C9A0; border-radius: 10px; padding: 6px; }

QGroupBox { background-color: rgba(255, 255, 255, 0.75); border: 1px solid #F3C9A0; border-radius: 12px; margin-top: 12px; padding: 14px 10px 10px 10px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 12px; padding: 0 6px; color: #E2620A; font-weight: bold; }

QTabWidget::pane { background-color: rgba(255, 255, 255, 0.75); border: 1px solid #F3C9A0; border-radius: 10px; top: -1px; }
QTabBar::tab { background: rgba(255, 255, 255, 0.6); color: #7A3E0C; border: 1px solid #F3C9A0; padding: 7px 16px; margin-right: 3px; border-top-left-radius: 10px; border-top-right-radius: 10px; }
QTabBar::tab:selected { background: #FFFFFF; color: #E2620A; font-weight: bold; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #F3C09A; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #EE8E3C; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #F3C09A; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""

# Pequeñas flechas para desplegables y contadores (solo decoración)
def _crear_flechas_ui():
    try:
        d = os.path.join(tempfile.gettempdir(), "reproductor_clasico_ui"); os.makedirs(d, exist_ok=True)
        rutas = {}
        for nombre, pts in (("down", [(3, 8), (21, 8), (12, 18)]), ("up", [(3, 16), (21, 16), (12, 6)])):
            ruta = os.path.join(d, f"arrow_{nombre}.png")
            if not os.path.exists(ruta):   # solo se generan la primera vez
                img = np.zeros((24, 24, 4), np.uint8)
                cv2.fillPoly(img, [np.array(pts, np.int32)], (12, 116, 242, 255), lineType=cv2.LINE_AA)
                imwrite_unicode(ruta, img)
            rutas[nombre] = ruta.replace("\\", "/")
        return f"""
QComboBox::down-arrow {{ image: url({rutas['down']}); width: 10px; height: 10px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right; width: 20px; border: none; border-left: 1px solid #F3C9A0; border-top-right-radius: 10px; background: #FFF6EE; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right; width: 20px; border: none; border-left: 1px solid #F3C9A0; border-bottom-right-radius: 10px; background: #FFF6EE; }}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{ background: #FFE3C7; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({rutas['up']}); width: 8px; height: 8px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({rutas['down']}); width: 8px; height: 8px; }}
"""
    except Exception:
        return ""

_FLECHAS_CSS = _crear_flechas_ui()
STYLE_SHEET += _FLECHAS_CSS
LIGHT_STYLE_SHEET = STYLE_SHEET

DARK_STYLE_SHEET = """
QMainWindow, QDialog, QMessageBox, QInputDialog {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #181412, stop:0.5 #211B17, stop:1 #2C221C);
}
QWidget {
    color: #F5E6D8;
    font-family: 'Segoe UI', 'Roboto', sans-serif;
    font-size: 13px;
}
QToolTip { background-color: #2A211B; color: #F5E6D8; border: 1px solid #D96B0B; border-radius: 6px; padding: 4px 8px; }

/* ---------- Paneles ---------- */
#VideoStack { background-color: #000000; }
#ControlsBar { background-color: rgba(30, 24, 20, 0.96); border-top: 1px solid #4A3728; }
#Sidebar { background-color: rgba(28, 22, 18, 0.85); border-left: 1px solid #4A3728; }
#AppTitle { font-size: 17px; font-weight: 700; color: #FF8C24; padding: 2px 2px 6px 2px; }
#SectionTitle { font-size: 11px; font-weight: 700; color: #E09145; letter-spacing: 1px; padding-top: 6px; }
#TimeLabel { font-weight: 600; color: #F5E6D8; min-width: 56px; }

/* ---------- Botones (base) ---------- */
QPushButton {
    background-color: #2D231C; color: #F5D7B8;
    border: 1px solid #5C4330; border-radius: 12px;
    padding: 6px 9px;
}
QPushButton:hover { background-color: #3D2F25; border-color: #FF8C24; }
QPushButton:pressed { background-color: #523D2E; }
QPushButton:disabled { background-color: #221C18; color: #6E5D50; border-color: #362C25; }

QPushButton[role="primary"] { background-color: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #FF9A3D, stop:1 #E86B00); color: white; border: 1px solid #FF8C24; font-weight: 700; }
QPushButton[role="primary"]:hover { background-color: #FF8A1F; }
QPushButton[role="primary"]:pressed { background-color: #C85A00; }
QPushButton[role="play"] { min-width: 46px; max-width: 46px; min-height: 46px; max-height: 46px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #FF9A3D, stop:1 #F27405); color: white; border: 2px solid #3D2F25; border-radius: 23px; font-size: 18px; font-weight: 700; padding: 0px; }
QPushButton[role="play"]:hover { background-color: #FF8A1F; }
QPushButton[role="play"]:pressed { background-color: #D96300; }
QPushButton[role="transport"] { min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: #2D231C; color: #FF9A3D; border: 1px solid #6B4C35; border-radius: 18px; font-size: 15px; padding: 0px; }
QPushButton[role="transport"]:hover { background-color: #3E3026; }
QPushButton[role="toggle"] { min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: #1D2D2B; color: #4DB6AC; border: 1px solid #2E524E; border-radius: 18px; font-size: 15px; padding: 0px; }
QPushButton[role="toggle"]:hover { background-color: #263D3A; border-color: #4DB6AC; }
QPushButton[role="toggle"][active="true"] { background-color: #1B4D47; border: 2px solid #4DB6AC; color: #A7FFEB; }
QPushButton[role="tool"][active="true"] { background-color: #4A3B18; border: 2px solid #FFB300; }
QPushButton[role="tool"] { min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: #2B2238; color: #B39DDB; border: 1px solid #4D3B63; border-radius: 18px; font-size: 15px; padding: 0px; }
QPushButton[role="tool"]:hover { background-color: #392D4A; }
QPushButton[role="sound"] { min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; font-family: 'Segoe UI Symbol', 'Segoe UI'; background-color: #1E2B3A; color: #64B5F6; border: 1px solid #354F6B; border-radius: 18px; font-size: 15px; padding: 0px; }
QPushButton[role="sound"]:hover { background-color: #283A4F; }
QPushButton[role="seg"] { min-width: 24px; max-width: 24px; min-height: 22px; max-height: 22px; background-color: #2D231C; color: #FFB067; border: 1px solid #5C4330; border-radius: 11px; font-size: 11px; font-weight: 600; padding: 0px; }
QPushButton[role="seg"]:hover { background-color: #3E3026; }
QPushButton[role="info"] { background-color: #1E2B3A; color: #90CAF9; border: 1px solid #354F6B; }
QPushButton[role="info"]:hover { background-color: #283A4F; }
QPushButton[role="violet"] { background-color: #2B2238; color: #D1C4E9; border: 1px solid #4D3B63; }
QPushButton[role="violet"]:hover { background-color: #392D4A; }
QPushButton[role="teal"] { background-color: #1D2E2C; color: #80CBC4; border: 1px solid #2E524E; }
QPushButton[role="teal"]:hover { background-color: #263D3A; }
QPushButton[role="success"] { background-color: #1E3020; color: #81C784; border: 1px solid #345738; }
QPushButton[role="success"]:hover { background-color: #27402A; }
QPushButton[role="danger"] { background-color: #381F1F; color: #EF9A9A; border: 1px solid #633232; }
QPushButton[role="danger"]:hover { background-color: #4A2828; }
QPushButton[role="live"] { background-color: #331D1D; color: #FF8A80; border: 1px solid #633232; font-weight: 600; }
QPushButton[role="live"]:hover { background-color: #452626; border-color: #E57373; }
QPushButton[role="live"][active="true"] { background-color: #D32F2F; color: #FFFFFF; border: 1px solid #FF5252; }
QPushButton[role="tile"] { min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; padding: 0px; border-radius: 12px;
    background-color: #2D231C; color: #F5D7B8; border: 1px solid #5C4330; font-size: 12px; font-family: 'Segoe UI Symbol', 'Segoe UI'; }
QPushButton[role="tile"]:hover { background-color: #3E3026; }
QPushButton[role="tile"][active="true"] { background-color: #1B4D47; border: 1px solid #4DB6AC; }
QPushButton[role="tilebig"] { padding: 4px 10px; border-radius: 10px; background-color: #2D231C; color: #F5D7B8; border: 1px solid #5C4330; }
QPushButton[role="tilebig"]:hover { background-color: #3E3026; }
QPushButton[role="donate"] { background-color: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #FFD66B, stop:1 #FFB627); color: #3B2000; border: 1px solid #E59E00; border-radius: 11px; font-weight: 700; padding: 3px 10px; }
QPushButton[role="donate"]:hover { background-color: #FFC94A; border-color: #C98700; }
#MadePor { color: #8A7463; font-size: 10px; font-style: italic; padding-top: 2px; }
QPushButton#SectionToggle { background: transparent; border: none; border-radius: 4px; padding: 6px 2px 0px 0px; text-align: left;
    font-size: 11px; font-weight: 700; color: #E09145; letter-spacing: 1px; }
QPushButton#SectionToggle:hover { color: #FF9A3D; background: transparent; }

/* ---------- Entradas ---------- */
QLineEdit, QSpinBox, QKeySequenceEdit, QDoubleSpinBox {
    background-color: #261E18; border: 1px solid #5C4330; padding: 4px 6px; border-radius: 10px; color: #F5E6D8;
    selection-background-color: #F57C00; selection-color: white;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QKeySequenceEdit:focus { border: 1px solid #FF8C24; }
QComboBox { background-color: #261E18; border: 1px solid #5C4330; padding: 4px 10px; border-radius: 10px; color: #F5E6D8; }
QComboBox:hover { border-color: #FF8C24; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 22px; border: none; background: transparent; }
QComboBox:disabled { background-color: #1F1915; color: #6E5D50; }
QComboBox QAbstractItemView { background-color: #261E18; color: #F5E6D8; border: 1px solid #5C4330; selection-background-color: #E2620A; selection-color: #FFFFFF; outline: none; }

QCheckBox { spacing: 6px; background: transparent; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 5px; border: 1px solid #7A5A40; background: #261E18; }
QCheckBox::indicator:checked { background: #F57C00; border-color: #FF9A3D; }

/* ---------- Lista ---------- */
QListWidget, QListView#TileList, QListView#Playlist { background-color: rgba(24, 19, 16, 0.92); border: 1px solid #4A3728; border-radius: 12px; outline: none; padding: 4px; color: #F5E6D8; }
QListWidget::item, QListView#TileList::item, QListView#Playlist::item { padding: 3px 8px; border-radius: 7px; margin: 0px 1px; }
QListWidget::item:selected, QListView#TileList::item:selected, QListView#Playlist::item:selected { background-color: #E2620A; color: white; }
QListWidget::item:hover:!selected, QListView#TileList::item:hover:!selected, QListView#Playlist::item:hover:!selected { background-color: #33271F; }

/* ---------- Sliders ---------- */
QSlider { background: transparent; }
QSlider::groove:horizontal { height: 6px; background: #3D2F25; border-radius: 3px; }
QSlider::sub-page:horizontal { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #FFB067, stop:1 #F27405); border-radius: 3px; }
QSlider::handle:horizontal { background: #261E18; border: 2px solid #FF8C24; width: 12px; height: 12px; margin: -5px 0; border-radius: 8px; }
QSlider::handle:horizontal:hover { background: #4A3728; }
QSlider::sub-page:horizontal:disabled { background: #2E251F; }
QSlider::handle:horizontal:disabled { border-color: #524338; }

/* ---------- Progreso / menús / tablas ---------- */
QProgressBar { border: 1px solid #5C4330; border-radius: 9px; text-align: center; background-color: #261E18; color: #F5E6D8; font-weight: bold; min-height: 18px; }
QProgressBar::chunk { background-color: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #FFB067, stop:1 #F27405); border-radius: 8px; }

QMenu { background-color: #261E18; color: #F5E6D8; border: 1px solid #5C4330; border-radius: 8px; padding: 5px; }
QMenu::item { padding: 6px 22px; border-radius: 6px; }
QMenu::item:selected { background-color: #4A3525; color: #FFFFFF; }
QMenu::separator { height: 1px; background: #4A3728; margin: 4px 8px; }

QTableWidget { gridline-color: #3D2F25; background-color: #261E18; border: 1px solid #5C4330; border-radius: 8px; color: #F5E6D8; }
QHeaderView::section { background-color: #33271F; color: #FFB067; padding: 5px; border: none; border-bottom: 1px solid #5C4330; font-weight: 600; }
QTextEdit { background-color: #14100D; color: #FFE0B8; font-family: 'Consolas', monospace; border: 1px solid #5C4330; border-radius: 10px; padding: 6px; }

QGroupBox { background-color: rgba(38, 30, 24, 0.85); border: 1px solid #5C4330; border-radius: 12px; margin-top: 12px; padding: 14px 10px 10px 10px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 12px; padding: 0 6px; color: #FF8C24; font-weight: bold; }

QTabWidget::pane { background-color: rgba(38, 30, 24, 0.85); border: 1px solid #5C4330; border-radius: 10px; top: -1px; }
QTabBar::tab { background: rgba(30, 24, 20, 0.7); color: #D4B499; border: 1px solid #5C4330; padding: 7px 16px; margin-right: 3px; border-top-left-radius: 10px; border-top-right-radius: 10px; }
QTabBar::tab:selected { background: #33271F; color: #FF8C24; font-weight: bold; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #5C4330; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #FF8C24; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #5C4330; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
""" + _FLECHAS_CSS

DARK_MODE_ACTIVE = False
def get_active_stylesheet():
    return DARK_STYLE_SHEET if DARK_MODE_ACTIVE else LIGHT_STYLE_SHEET

def fit_window_to_screen(w):
    """
    Encaja una ventana en el espacio útil de su pantalla (sin la barra de tareas). En un portátil 1080p
    con la escala de Windows al 150 % solo hay 1280×672 puntos útiles, y ventanas pensadas para 1200×800
    (el reproductor) o 980×680 (el ecualizador) se salían por abajo o por la derecha.
    """
    try:
        if w.isMaximized() or w.isFullScreen(): return
        scr = w.screen() or QApplication.primaryScreen()
        if scr is None: return
        av = scr.availableGeometry()
        fg, g = w.frameGeometry(), w.geometry()
        borde_w = max(0, fg.width() - g.width()) or 2
        borde_h = max(0, fg.height() - g.height()) or 32   # barra de título si aún no se conoce
        max_w, max_h = av.width() - borde_w, av.height() - borde_h
        if w.width() > max_w or w.height() > max_h:
            w.resize(max(w.minimumWidth(), min(w.width(), max_w)), max(w.minimumHeight(), min(w.height(), max_h)))
        fg = w.frameGeometry()
        x = max(av.left(), min(fg.x(), av.right() + 1 - fg.width()))
        y = max(av.top(), min(fg.y(), av.bottom() + 1 - fg.height()))
        if (x, y) != (fg.x(), fg.y()): w.move(x, y)
    except Exception as e:
        logging.warning(f"No se pudo encajar la ventana en la pantalla: {e}")

class MacFileOpener(QObject):
    """En macOS, al abrir vídeos con doble clic, «Abrir con» o arrastrándolos al icono del Dock, el sistema no
    los pasa por la línea de comandos: llegan como eventos FileOpen (uno por archivo). Se juntan y se abren
    de una vez; si llegan antes de que exista la ventana, se guardan hasta entonces."""
    def __init__(self, app):
        super().__init__(app); self.window = None; self.pending = []
        self._timer = QTimer(self); self._timer.setSingleShot(True); self._timer.setInterval(250)
        self._timer.timeout.connect(self._flush)
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.FileOpen:
            target = ev.file() or ev.url().toString()
            if target: self.pending.append(target); self._timer.start()
            return True
        return False
    def attach(self, window):
        self.window = window
        if self.pending: self._timer.start()
    def _flush(self):
        if self.window is None or not self.pending: return
        items, self.pending = self.pending, []
        self.window.open_from_args(items)
        self.window.raise_(); self.window.activateWindow()

class ScreenFitter(QObject):
    """Cada ventana o diálogo que se abre se encaja en la pantalla (una vez, al mostrarse por primera vez)."""
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow() \
                and obj.windowType() in (Qt.WindowType.Window, Qt.WindowType.Dialog) \
                and not obj.property("_fitted_to_screen"):
            obj.setProperty("_fitted_to_screen", True)
            QTimer.singleShot(0, lambda w=obj: fit_window_to_screen(w))
        return False

def _role(widget, role):
    """Asigna un 'tipo' visual a un botón (solo afecta al color/estilo)."""
    widget.setProperty("role", role)
    return widget

def _set_active(widget, active):
    """Marca un botón como activo/inactivo (estilo [active="true"] de la hoja de estilos)."""
    widget.setProperty("active", "true" if active else "false")
    widget.style().unpolish(widget); widget.style().polish(widget); widget.update()

def make_icon(kind, color="#5E35B1", active=False, px=20):
    """
    Iconos vectoriales dibujados a mano (antes eran emojis, que cada sistema dibuja distinto).
    Se pintan al doble de resolución para que se vean nítidos en pantallas con escala.
    """
    dpr = 3
    pm = QPixmap(px * dpr, px * dpr); pm.fill(Qt.GlobalColor.transparent); pm.setDevicePixelRatio(dpr)
    p = QPainter(pm); p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(color)
    def pen(w=1.8, col=None):
        return QPen(QColor(col) if col else c, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    def arrow(tip, back1, back2, w=1.8):
        p.setPen(pen(w)); p.drawPolyline(QPolygonF([back1, tip, back2]))

    if kind == "camera":
        body = QPainterPath(); body.addRoundedRect(QRectF(2.2, 6.2, 15.6, 10.6), 3.2, 3.2)
        top = QPainterPath(); top.addRoundedRect(QRectF(6.6, 3.6, 6.8, 4.2), 1.6, 1.6)
        g = QLinearGradient(0, 3, 0, 17); g.setColorAt(0, c.lighter(165)); g.setColorAt(1, c.lighter(125))
        p.setPen(pen(1.5)); p.setBrush(g); p.drawPath(body.united(top))
        p.setBrush(QColor("#FFFFFF")); p.setPen(pen(1.5)); p.drawEllipse(QPointF(10, 11.5), 3.4, 3.4)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(c); p.drawEllipse(QPointF(10, 11.5), 1.6, 1.6)
        p.setBrush(QColor("#FFFFFF")); p.drawEllipse(QPointF(9.4, 10.9), 0.55, 0.55)   # brillo del objetivo
        p.setBrush(c); p.drawEllipse(QPointF(15.2, 8.6), 0.9, 0.9)                       # flash
    elif kind == "marker":
        # Marcapáginas con un "+" (añadir marcador)
        path = QPainterPath()
        path.moveTo(5, 2.4); path.lineTo(15, 2.4); path.lineTo(15, 17.6); path.lineTo(10, 13.6); path.lineTo(5, 17.6); path.closeSubpath()
        g = QLinearGradient(0, 2, 0, 18); g.setColorAt(0, c.lighter(140)); g.setColorAt(1, c)
        p.setPen(pen(1.3, c.darker(115).name())); p.setBrush(g); p.drawPath(path)
        p.setPen(pen(1.7, "#FFFFFF")); p.drawLine(QPointF(10, 5.4), QPointF(10, 10.6)); p.drawLine(QPointF(7.4, 8), QPointF(12.6, 8))
    elif kind == "star":
        pts = []
        for i in range(10):
            r = 8.2 if i % 2 == 0 else 3.6
            a = math.radians(-90 + i * 36)
            pts.append(QPointF(10 + r * math.cos(a), 10.6 + r * math.sin(a)))
        poly = QPolygonF(pts)
        if active:
            g = QLinearGradient(0, 2, 0, 19); g.setColorAt(0, QColor("#FFE082")); g.setColorAt(1, QColor("#FFA000"))
            p.setPen(pen(1.3, "#E08E00")); p.setBrush(g)
        else:
            fill = QColor(c); fill.setAlpha(28)
            p.setPen(pen(1.6)); p.setBrush(fill)
        p.drawPolygon(poly)
    elif kind == "shuffle":
        p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(pen())
        a = QPainterPath(); a.moveTo(2.5, 6); a.cubicTo(8.5, 6, 10.5, 14, 16.2, 14); p.drawPath(a)
        b = QPainterPath(); b.moveTo(2.5, 14); b.cubicTo(8.5, 14, 10.5, 6, 16.2, 6); p.drawPath(b)
        arrow(QPointF(17.2, 6), QPointF(14.4, 3.4), QPointF(14.4, 8.6))
        arrow(QPointF(17.2, 14), QPointF(14.4, 11.4), QPointF(14.4, 16.6))
    elif kind in ("repeat", "repeat_one"):
        p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(pen())
        t = QPainterPath(); t.moveTo(3.5, 10.5); t.lineTo(3.5, 8.6); t.quadTo(3.5, 5.2, 7, 5.2); t.lineTo(15.6, 5.2); p.drawPath(t)
        arrow(QPointF(16.4, 5.2), QPointF(13.8, 2.7), QPointF(13.8, 7.7))
        bt = QPainterPath(); bt.moveTo(16.5, 9.5); bt.lineTo(16.5, 11.4); bt.quadTo(16.5, 14.8, 13, 14.8); bt.lineTo(4.4, 14.8); p.drawPath(bt)
        arrow(QPointF(3.6, 14.8), QPointF(6.2, 12.3), QPointF(6.2, 17.3))
        if kind == "repeat_one":
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(c); p.drawEllipse(QPointF(10, 10), 3.9, 3.9)
            f = p.font(); f.setPixelSize(6); f.setBold(True); p.setFont(f); p.setPen(QColor("#FFFFFF"))
            p.drawText(QRectF(6, 6, 8, 8), int(Qt.AlignmentFlag.AlignCenter), "1")
    elif kind == "images":
        # Foto (ver última captura)
        p.setPen(pen(1.5)); f = QColor(c); f.setAlpha(30); p.setBrush(f)
        p.drawRoundedRect(QRectF(2.5, 4, 15, 12), 2.5, 2.5)
        m = QPainterPath(); m.moveTo(4.5, 14); m.lineTo(8.5, 9); m.lineTo(11.3, 12); m.lineTo(13, 10.4); m.lineTo(15.5, 14); m.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(c); p.drawPath(m); p.drawEllipse(QPointF(13.6, 7.2), 1.4, 1.4)
    elif kind == "folder":
        path = QPainterPath(); path.moveTo(2.5, 5.5); path.quadTo(2.5, 4, 4, 4); path.lineTo(8, 4); path.lineTo(9.6, 5.8)
        path.lineTo(16, 5.8); path.quadTo(17.5, 5.8, 17.5, 7.3); path.lineTo(17.5, 14.5); path.quadTo(17.5, 16, 16, 16)
        path.lineTo(4, 16); path.quadTo(2.5, 16, 2.5, 14.5); path.closeSubpath()
        g = QLinearGradient(0, 4, 0, 16); g.setColorAt(0, c.lighter(150)); g.setColorAt(1, c.lighter(115))
        p.setPen(pen(1.4)); p.setBrush(g); p.drawPath(path)
    p.end()
    return QIcon(pm)

STATE_FILE = os.path.join(os.path.expanduser("~"), ".reprozuctor_config.json")
LEGACY_STATE_FILE = os.path.join(os.path.expanduser("~"), ".ultra_player_config_final.json")
# Todas las extensiones de vídeo habituales. Las que Qt no sabe abrir o mostrar en este equipo se convierten
# automáticamente con FFmpeg (ver CompatConvertThread), así que aquí puede ir cualquier formato que FFmpeg lea.
EXTENSIONS = (
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".qt", ".avi", ".divx", ".xvid", ".wmv", ".asf", ".flv", ".f4v",
    ".ts", ".mts", ".m2ts", ".m2t", ".tp", ".trp", ".mpg", ".mpeg", ".mpe", ".mpv", ".m1v", ".m2v", ".mp2v",
    ".vob", ".evo", ".3gp", ".3g2", ".ogv", ".ogm", ".ogg", ".rm", ".rmvb", ".dv", ".dif", ".mxf", ".nut",
    ".nsv", ".amv", ".dav", ".y4m", ".ivf", ".hevc", ".h264", ".h265", ".264", ".265", ".gifv", ".wtv",
    ".dvr-ms", ".bik", ".vro", ".mod", ".tod", ".mk3d", ".avs", ".roq", ".smk", ".viv", ".yuv",
)
SUB_EXTENSIONS = (".srt", ".vtt", ".ass", ".ssa")
VIDEO_FILTER = (f"Vídeos ({' '.join('*' + x for x in EXTENSIONS)});;Todos los archivos (*)")

def open_item_system(path, is_folder=False):
    if not os.path.exists(path): return
    try:
        if CURRENT_OS == "Windows": os.startfile(path)
        elif CURRENT_OS == "Darwin": subprocess.call(["open", path])
        else: subprocess.call(["xdg-open", path])
    except Exception as e: logging.error(f"Error sistema: {e}")

def show_in_explorer(path):
    """Abre el Explorador de Windows seleccionando el archivo indicado."""
    if not path or not os.path.exists(path): return
    try:
        norm = os.path.normpath(path)
        if CURRENT_OS == "Windows":
            subprocess.Popen(["explorer", "/select,", norm])
        elif CURRENT_OS == "Darwin":
            subprocess.Popen(["open", "-R", norm])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(norm)])
    except Exception as e:
        logging.error(f"Error al mostrar en explorador: {e}")

def probe_media_info(path):
    """Obtiene información técnica detallada de un archivo de vídeo usando OpenCV y FFmpeg."""
    info = {
        "Archivo": os.path.basename(path),
        "Ruta": path,
        "Tamaño": f"{os.path.getsize(path) / (1024*1024):.2f} MB" if os.path.exists(path) else "?",
        "Resolución": "Desconocida",
        "FPS": "Desconocido",
        "Duración": "Desconocida",
        "Códec de vídeo": "Desconocido",
        "Audio": "Sin audio / Desconocido",
        "Bitrate": "Desconocido",
    }
    try:
        c = cv2.VideoCapture(path)
        if c.isOpened():
            w = int(c.get(cv2.CAP_PROP_FRAME_WIDTH))
            h = int(c.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = c.get(cv2.CAP_PROP_FPS)
            fc = c.get(cv2.CAP_PROP_FRAME_COUNT)
            if w > 0 and h > 0: info["Resolución"] = f"{w} × {h} px"
            if fps and fps > 0: info["FPS"] = f"{fps:.2f} fps"
            if fps and fps > 0 and fc and fc > 0:
                sec = int(fc / fps)
                mn, s = divmod(sec, 60); hr, mn = divmod(mn, 60)
                info["Duración"] = f"{hr:02d}:{mn:02d}:{s:02d}"
        c.release()
    except Exception:
        pass
    if FFMPEG_EXE and os.path.exists(path):
        try:
            r = subprocess.run([FFMPEG_EXE, "-hide_banner", "-nostdin", "-i", path],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, timeout=10, creationflags=_NO_WINDOW)
            txt = r.stderr.decode("utf-8", "replace")
            m_dur = re.search(r"Duration:\s*(\d+:\d+:\d+(?:\.\d+)?).*?bitrate:\s*([^\r\n]+)", txt)
            if m_dur:
                info["Duración"] = m_dur.group(1)
                info["Bitrate"] = m_dur.group(2).strip()
            v_streams = []
            a_streams = []
            for line in txt.splitlines():
                if "Stream #" in line and "Video:" in line and "attached pic" not in line:
                    v_streams.append(line.split("Video:", 1)[1].strip())
                elif "Stream #" in line and "Audio:" in line:
                    a_streams.append(line.split("Audio:", 1)[1].strip())
            if v_streams: info["Códec de vídeo"] = v_streams[0][:100]
            if a_streams: info["Audio"] = f"{len(a_streams)} pista(s): " + " | ".join(a[:65] for a in a_streams[:3])
        except Exception:
            pass
    return info

def generate_contact_sheet(video_path, out_path, rows=4, cols=4):
    """Genera una hoja de contacto (mosaico R×C) con marcas de tiempo y cabecera técnica."""
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return False, "No se pudo abrir el vídeo"
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        if np.isnan(fps) or fps <= 0: fps = 25.0
        tot_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        vw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1280
        vh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 720
        dur_ms = int((tot_frames / fps) * 1000) if tot_frames > 0 else probe_duration_ms(video_path)
        n_cells = max(1, rows * cols)
        thumb_w = 320
        thumb_h = max(120, int(thumb_w * vh / max(1, vw)))
        pad = 12
        header_h = 74
        sheet_w = cols * thumb_w + (cols + 1) * pad
        sheet_h = header_h + rows * thumb_h + (rows + 1) * pad
        sheet = np.full((sheet_h, sheet_w, 3), (24, 20, 18), dtype=np.uint8)
        # Cabecera con QPainter para soportar tildes/ñ y tipografía limpia
        qimg = QImage(sheet.data, sheet_w, sheet_h, sheet.strides[0], QImage.Format.Format_BGR888)
        painter = QPainter(qimg)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        f_title = QFont("Segoe UI", 13, QFont.Weight.Bold)
        f_sub = QFont("Segoe UI", 10)
        f_time = QFont("Segoe UI", 9, QFont.Weight.Bold)
        painter.setFont(f_title); painter.setPen(QColor("#FF9A3D"))
        painter.drawText(pad, 28, os.path.basename(video_path))
        sz_mb = os.path.getsize(video_path) / (1024 * 1024) if os.path.exists(video_path) else 0
        dur_s = max(0, dur_ms // 1000)
        dh, dm = divmod(dur_s, 3600); dm, ds = divmod(dm, 60)
        dur_txt = f"{dh:02d}:{dm:02d}:{ds:02d}" if dh else f"{dm:02d}:{ds:02d}"
        painter.setFont(f_sub); painter.setPen(QColor("#E0C8B4"))
        painter.drawText(pad, 52, f"Resolución: {vw}×{vh}  ·  FPS: {fps:.1f}  ·  Duración: {dur_txt}  ·  Tamaño: {sz_mb:.1f} MB")
        painter.end()

        for idx in range(n_cells):
            frac = (idx + 0.5) / n_cells
            t_ms = int(dur_ms * frac) if dur_ms > 0 else 0
            if tot_frames > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(tot_frames * frac))
            elif dur_ms > 0:
                cap.set(cv2.CAP_PROP_POS_MSEC, t_ms)
            ret, fr = cap.read()
            if not ret or fr is None:
                fr = np.zeros((thumb_h, thumb_w, 3), dtype=np.uint8)
            else:
                fr = cv2.resize(fr, (thumb_w, thumb_h), interpolation=cv2.INTER_AREA)
            r_i, c_i = divmod(idx, cols)
            x0 = pad + c_i * (thumb_w + pad)
            y0 = header_h + pad + r_i * (thumb_h + pad)
            sheet[y0:y0 + thumb_h, x0:x0 + thumb_w] = fr
            cv2.rectangle(sheet, (x0, y0), (x0 + thumb_w - 1, y0 + thumb_h - 1), (70, 120, 220), 1)
            ts = max(0, t_ms // 1000)
            th, tm = divmod(ts, 3600); tm, tsec = divmod(tm, 60)
            lbl = f"{th:02d}:{tm:02d}:{tsec:02d}" if th else f"{tm:02d}:{tsec:02d}"
            cv2.rectangle(sheet, (x0 + 6, y0 + thumb_h - 24), (x0 + 72, y0 + thumb_h - 6), (0, 0, 0), -1)
            cv2.putText(sheet, lbl, (x0 + 10, y0 + thumb_h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
        ok = imwrite_unicode(out_path, sheet, [int(cv2.IMWRITE_JPEG_QUALITY), 93])
        return (True, out_path) if ok else (False, "No se pudo escribir la imagen")
    except Exception as e:
        return False, str(e)
    finally:
        cap.release()


# ───────────────── HERRAMIENTAS INTEGRADAS (RECORTES Y EXPERIMENTAL) ─────────────────

class EscritorFFmpeg_PyQt:
    def __init__(self, ruta_out, ruta_src, inicio, fps):
        self.ruta_out = ruta_out
        self.ruta_src = ruta_src
        self.inicio = inicio
        self.fps = fps
        self.duracion = 0.0
        self.ultimo_error = ""

    def cerrar_clip(self, fin, rx, ry, rw, rh, should_continue=lambda: True):
        if not FFMPEG_EXE:
            self.ultimo_error = "FFmpeg no encontrado"
            return False
        self.duracion = fin - self.inicio
        rw_par = max(2, int(rw) - (int(rw) % 2))
        rh_par = max(2, int(rh) - (int(rh) % 2))

        cmd = [
            '-y',
            '-ss', f"{self.inicio:.3f}",
            '-i', self.ruta_src,
            '-t', f"{self.duracion:.3f}",
            '-vf', f"crop={rw_par}:{rh_par}:{int(rx)}:{int(ry)}",
            '-c:v', 'libx264',
            '-preset', 'superfast',
            '-crf', '18',
            '-c:a', 'aac',
            '-b:a', '192k',
            '-movflags', '+faststart',
            self.ruta_out
        ]
        ok, err = run_ffmpeg(cmd, should_continue)
        if ok and os.path.exists(self.ruta_out) and os.path.getsize(self.ruta_out) > 0:
            return True
        self.ultimo_error = err or "salida vacía"
        if err == "Cancelado": remove_partial(self.ruta_out)
        return False

class RecorteWorker(QThread):
    progress = pyqtSignal(int)
    log = pyqtSignal(str)
    status = pyqtSignal(str)
    done = pyqtSignal(int, bool)   # (clips generados, cancelado)  — antes 'finished', que tapaba la señal propia de QThread

    # Máximo de píxeles por lado que se analizan. Se toma 1 de cada N píxeles (sin promediar),
    # así media, desviación y saturación salen prácticamente iguales que con la imagen completa.
    MAX_LADO_ANALISIS = 320

    def __init__(self, archivos, salida, roi, sin_roi, dur_min):
        super().__init__()
        self.archivos = archivos
        self.salida = salida
        self.x, self.y, self.w, self.h = [int(v) for v in roi]
        self.sin_roi = sin_roi
        self.dur_min = dur_min
        self.procesando = True

    def es_ruido(self, recorte):
        paso = max(1, int(max(recorte.shape[0], recorte.shape[1]) // self.MAX_LADO_ANALISIS))
        if paso > 1:
            recorte = np.ascontiguousarray(recorte[::paso, ::paso])
        gris = cv2.cvtColor(recorte, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(recorte, cv2.COLOR_BGR2HSV)
        mean, std, sat = gris.mean(), gris.std(), hsv[:, :, 1].mean()
        b, g, r = cv2.split(recorte)
        color_diff = (cv2.absdiff(r, g).mean() + cv2.absdiff(r, b).mean() + cv2.absdiff(g, b).mean()) / 3.0
        return (mean >= 15.0) and (sat < 20.0) and (color_diff < 5.0) and (std > 6.0)

    def run(self):
        tot_clips = 0
        try:
            tot_vids = len(self.archivos)
            for i_vid, ruta in enumerate(self.archivos):
                if not self.procesando: break
                try:
                    tot_clips = self._procesar_video(i_vid, tot_vids, ruta, tot_clips)
                except Exception as e:
                    # Un vídeo problemático ya no detiene todo el lote
                    logging.error(f"Recorte: error en {ruta}: {traceback.format_exc()}")
                    self.log.emit(f"  ✗ Error inesperado con este vídeo: {e}")

            if self.procesando:
                self.progress.emit(100)
                self.status.emit(f"Finalizado. {tot_clips} clips generados.")
                self.log.emit(f"\n✅ PROCESO COMPLETADO EXITOSAMENTE.")
            else:
                self.status.emit(f"Cancelado. {tot_clips} clips generados.")
                self.log.emit("\n⏹ Proceso cancelado.")
        except Exception as e:
            logging.error(f"Recorte: error general: {traceback.format_exc()}")
            self.log.emit(f"✗ Error: {e}")
        finally:
            self.done.emit(tot_clips, not self.procesando)

    def _procesar_video(self, i_vid, tot_vids, ruta, tot_clips):
        nombre = os.path.splitext(os.path.basename(ruta))[0]
        self.log.emit(f"\n▶ [{i_vid+1}/{tot_vids}] Procesando: {nombre}")
        self.status.emit(f"Procesando: {nombre}")

        cap = cv2.VideoCapture(ruta)
        if not cap.isOpened():
            self.log.emit("✗ Error al abrir video.")
            return tot_clips
        try:
            fps_prop = cap.get(cv2.CAP_PROP_FPS)
            fps = fps_prop if (fps_prop and 1 <= fps_prop <= 120) else 25.0
            tot_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))   # puede ser 0 o negativo en algunos .ts/.mkv
            vid_w, vid_h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

            if self.sin_roi or self.w < 10 or self.h < 10:
                rx, ry, rw, rh = 0, 0, vid_w, vid_h
            else:
                # La zona se eligió sobre el primer vídeo: se ajusta a la resolución de este
                rx, ry = max(0, self.x), max(0, self.y)
                rw = min(self.w, vid_w - rx) if vid_w > 0 else self.w
                rh = min(self.h, vid_h - ry) if vid_h > 0 else self.h
                if rw < 10 or rh < 10:
                    self.log.emit("  ⚠ La zona elegida queda fuera de este vídeo; se analiza completo.")
                    rx, ry, rw, rh = 0, 0, vid_w, vid_h

            en_chat, cnt_ruido, cnt_chat = False, 0, 0
            FRAMES_CONFIRM_RUIDO = int(fps * 0.3)
            FRAMES_CONFIRM_CHAT = max(3, int(fps * 0.15))
            segmentos, inicio_t, f_idx = [], 0.0, 0

            while self.procesando:
                ret, frame = cap.read()
                if not ret: break

                t_msec = cap.get(cv2.CAP_PROP_POS_MSEC)
                t_actual = t_msec / 1000.0 if t_msec > 0 else f_idx / fps
                recorte = frame[ry:ry+rh, rx:rx+rw]
                if recorte.size == 0:   # fotograma más pequeño de lo anunciado
                    recorte = frame
                ruido = self.es_ruido(recorte)

                if not en_chat:
                    if not ruido:
                        cnt_chat += 1
                        if cnt_chat >= FRAMES_CONFIRM_CHAT:
                            en_chat = True
                            inicio_t = max(0.0, t_actual - (cnt_chat / fps))
                            cnt_ruido, cnt_chat = 0, 0
                    else: cnt_chat = 0
                else:
                    if ruido:
                        cnt_ruido += 1
                        if cnt_ruido >= FRAMES_CONFIRM_RUIDO:
                            en_chat = False
                            fin_t = t_actual - (cnt_ruido / fps)
                            if (fin_t - inicio_t) >= self.dur_min:
                                segmentos.append((inicio_t, fin_t))
                            cnt_ruido, cnt_chat = 0, 0
                    else: cnt_ruido = max(0, cnt_ruido - 1)

                f_idx += 1
                if f_idx % 20 == 0 and tot_f > 0:
                    pct = int(((i_vid / tot_vids)*100) + (min(1.0, f_idx / tot_f)*(100/tot_vids)))
                    self.progress.emit(min(100, pct))

            if en_chat and ((f_idx / fps) - inicio_t) >= self.dur_min:
                segmentos.append((inicio_t, f_idx / fps))
        finally:
            cap.release()
        if not self.procesando: return tot_clips

        self.log.emit(f"  → Se detectaron {len(segmentos)} clips. Exportando...")
        for j, (st, en) in enumerate(segmentos):
            if not self.procesando: break
            clip_idx = tot_clips + 1
            ruta_out = os.path.join(self.salida, f"{nombre}_clip_{clip_idx:03d}.mp4")

            escritor = EscritorFFmpeg_PyQt(ruta_out, ruta, st, fps)
            self.status.emit(f"Exportando clip {clip_idx} ({st:.1f}s - {en:.1f}s)")

            if escritor.cerrar_clip(en, rx, ry, rw, rh, should_continue=lambda: self.procesando):
                self.log.emit(f"  ✓ Guardado: clip_{clip_idx:03d}.mp4 ({(en-st):.1f}s)")
                tot_clips += 1
            elif escritor.ultimo_error != "Cancelado":
                self.log.emit(f"  ✗ Error al guardar clip {clip_idx}: {escritor.ultimo_error}")
                logging.error(f"FFmpeg clip {ruta_out}: {escritor.ultimo_error}")
        return tot_clips

class RecorteVideosDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Cortes Automáticos - Precisión 100%")
        self.resize(650, 600)
        self.setStyleSheet(get_active_stylesheet())
        self.archivos = []
        self.salida = ""
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        
        gb1 = QGroupBox("1. Origen de Videos")
        l1 = QVBoxLayout(gb1)
        h1 = QHBoxLayout()
        btn_files = QPushButton("Elegir Archivos"); btn_files.clicked.connect(self.elegir_archivos)
        btn_dir = QPushButton("Elegir Carpeta"); btn_dir.clicked.connect(self.elegir_carpeta)
        h1.addWidget(btn_files); h1.addWidget(btn_dir)
        self.lbl_in = QLabel("Ningún video seleccionado")
        self.lbl_in.setStyleSheet("color: #9A7458;")
        l1.addLayout(h1); l1.addWidget(self.lbl_in)
        layout.addWidget(gb1)

        gb2 = QGroupBox("2. Destino")
        l2 = QVBoxLayout(gb2)
        btn_out = QPushButton("Elegir Carpeta de Salida"); btn_out.clicked.connect(self.elegir_salida)
        self.lbl_out = QLabel("Ninguna carpeta seleccionada")
        self.lbl_out.setStyleSheet("color: #9A7458;")
        l2.addWidget(btn_out); l2.addWidget(self.lbl_out)
        layout.addWidget(gb2)

        gb3 = QGroupBox("3. Opciones")
        l3 = QFormLayout(gb3)
        self.spin_dur = QDoubleSpinBox()
        self.spin_dur.setRange(0.5, 30.0); self.spin_dur.setSingleStep(0.5); self.spin_dur.setValue(1.5)
        l3.addRow("Duración mínima del clip (seg):", self.spin_dur)
        self.chk_completo = QCheckBox("Analizar el video completo (sin elegir zona)")
        l3.addRow("", self.chk_completo)
        layout.addWidget(gb3)

        h_btn = QHBoxLayout()
        self.btn_run = QPushButton("▶ INICIAR PROCESO")
        self.btn_run.setStyleSheet("background-color: #2E7D32; color: white; border: 1px solid #256B29; font-weight: bold; padding: 10px;")
        self.btn_run.clicked.connect(self.iniciar)
        self.btn_stop = QPushButton("⏹ CANCELAR")
        self.btn_stop.setStyleSheet("QPushButton { background-color: #C62828; color: white; border: 1px solid #A82020; font-weight: bold; padding: 10px; } QPushButton:disabled { background-color: #F2D4D4; color: #B98A8A; border-color: #EBC0C0; }")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.detener)
        h_btn.addWidget(self.btn_run); h_btn.addWidget(self.btn_stop)
        layout.addLayout(h_btn)

        self.lbl_estado = QLabel("")
        self.lbl_estado.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.lbl_estado)

        self.bar = QProgressBar()
        layout.addWidget(self.bar)

        self.txt_log = QTextEdit()
        self.txt_log.setReadOnly(True)
        layout.addWidget(self.txt_log)

    def elegir_archivos(self):
        fs, _ = QFileDialog.getOpenFileNames(self, "Videos", "", VIDEO_FILTER)
        if fs:
            self.archivos = fs
            self.lbl_in.setText(f"{len(self.archivos)} video(s) seleccionado(s)")

    def elegir_carpeta(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de origen")
        if d:
            self.archivos = [os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(EXTENSIONS)]
            self.lbl_in.setText(f"{len(self.archivos)} video(s) en carpeta")

    def elegir_salida(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de destino")
        if d:
            self.salida = d
            self.lbl_out.setText(d)

    def buscar_frame_visible(self, ruta):
        cap = cv2.VideoCapture(ruta)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        for pct in [0.05, 0.15, 0.25, 0.35, 0.5]:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * pct))
            ret, fr = cap.read()
            if ret and cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY).mean() > 25:
                cap.release()
                return fr
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        ret, fr = cap.read()
        cap.release()
        return fr if ret else None

    def iniciar(self):
        if not self.archivos or not self.salida:
            QMessageBox.warning(self, "Aviso", "Selecciona videos y la carpeta de destino.")
            return
        if not FFMPEG_EXE:
            QMessageBox.critical(self, "Error", "No se encontró FFmpeg en el sistema.")
            return

        self.btn_run.setEnabled(False); self.btn_stop.setEnabled(True)
        self.txt_log.clear()
        
        sin_roi = self.chk_completo.isChecked()
        roi = (0, 0, 0, 0)
        
        if not sin_roi:
            fr = self.buscar_frame_visible(self.archivos[0])
            if fr is None:
                QMessageBox.critical(self, "Error", "No se pudo leer el video.")
                self.reset_ui()
                return
            # Selección de zona dentro de la propia interfaz (antes: ventana aparte de OpenCV)
            dlg = ROISelectDialog(self, fr)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                self.txt_log.append("Proceso cancelado (no se eligió zona).")
                self.reset_ui()
                return
            roi_raw = dlg.roi
            if roi_raw is None or roi_raw[2] < 10 or roi_raw[3] < 10:
                self.txt_log.append("⚠ No se seleccionó área. Se usará el video completo.")
                sin_roi = True
            else:
                roi = roi_raw

        self.worker = RecorteWorker(self.archivos, self.salida, roi, sin_roi, self.spin_dur.value())
        self.worker.log.connect(self.txt_log.append)
        self.worker.progress.connect(self.bar.setValue)
        self.worker.status.connect(self.lbl_estado.setText)
        self.worker.done.connect(self.proceso_terminado)
        self.worker.start()

    def detener(self):
        if getattr(self, 'worker', None) and self.worker.isRunning():
            self.worker.procesando = False
            self.lbl_estado.setText("Cancelando...")

    def proceso_terminado(self, total, cancelado):
        self.reset_ui()
        if cancelado:
            QMessageBox.information(self, "Cancelado", f"Proceso cancelado. Se exportaron {total} clips antes de parar.")
        else:
            QMessageBox.information(self, "Completado", f"Se exportaron {total} clips con éxito.")

    def reset_ui(self):
        self.btn_run.setEnabled(True); self.btn_stop.setEnabled(False)

    def closeEvent(self, e):
        # Antes no existía: cerrar con el proceso en marcha podía tumbar el programa
        if getattr(self, 'worker', None) and self.worker.isRunning():
            try: self.worker.done.disconnect()
            except Exception: pass
            self.worker.procesando = False
            self.worker.wait(15000)
        e.accept()

class ExperimentalWorker(QThread):
    log = pyqtSignal(str)
    done = pyqtSignal(int)   # antes 'finished' (tapaba la señal propia de QThread)

    # Contenedores que aceptan H.264 al recodificar. El resto (p. ej. .webm) se guarda como .mp4
    EXT_COMPATIBLES_H264 = {".mp4", ".mkv", ".mov", ".m4v", ".ts", ".mts", ".avi"}

    def __init__(self, archivos, salida):
        super().__init__()
        self.archivos = archivos
        self.salida = salida
        self.procesando = True

    def detect_clear_start(self, video_path):
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            self.log.emit(f"Error: No se pudo abrir {video_path}")
            return None
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not fps or np.isnan(fps) or fps <= 0: fps = 24
        scores = []
        try:
            while self.procesando:
                ret, frame = cap.read()
                if not ret or len(scores) > fps * 30: break
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                scores.append(int(np.count_nonzero(cv2.Canny(gray, 50, 150))))  # mismo resultado, más rápido
        finally:
            cap.release()
        if not self.procesando: return None

        if not scores or len(scores) < int(fps * 0.5): return 0
        baseline = np.mean(scores[:int(fps * 0.5)])
        threshold = baseline * 1.5 if baseline >= 1000 else baseline + 1000

        clear_start_frame, consecutive_clear = 0, 0
        required_consecutive = max(1, int(fps * 0.2))
        
        for i, score in enumerate(scores):
            if score > threshold:
                consecutive_clear += 1
                if consecutive_clear >= required_consecutive:
                    clear_start_frame = i - required_consecutive + 1
                    break
            else: consecutive_clear = 0
        return clear_start_frame / fps

    def run(self):
        success_count = 0
        try:
            if not FFMPEG_EXE:
                self.log.emit("Error: FFmpeg no encontrado.")
                return

            for path in self.archivos:
                if not self.procesando: break
                try:
                    self.log.emit(f"Analizando video: {os.path.basename(path)}")
                    start_time = self.detect_clear_start(path)

                    if start_time is None: continue
                    if start_time <= 0.1:
                        self.log.emit("El video parece estar claro desde el principio.\n")
                        start_time = 0
                    else:
                        self.log.emit(f"Transición detectada a los {start_time:.2f} segundos.")

                    name, ext = os.path.splitext(os.path.basename(path))
                    audio_codec = ["-c:a", "copy"]
                    if start_time != 0 and ext.lower() not in self.EXT_COMPATIBLES_H264:
                        self.log.emit(f"(El formato {ext} no admite H.264: se guardará como .mp4)")
                        ext = ".mp4"; audio_codec = ["-c:a", "aac", "-b:a", "192k"]
                    out_path = os.path.join(self.salida, f"{name}_claro{ext}")
                    self.log.emit("Cortando la parte borrosa usando ffmpeg...")

                    cmd = ["-y", "-i", path, "-c", "copy", out_path] if start_time == 0 else \
                          ["-y", "-ss", str(start_time), "-i", path, "-c:v", "libx264", "-preset", "fast", "-crf", "23"] + audio_codec + [out_path]

                    ok, err = run_ffmpeg(cmd, should_continue=lambda: self.procesando)
                    if ok:
                        self.log.emit(f"¡Completado! Guardado en: {out_path}\n")
                        success_count += 1
                    elif err == "Cancelado":
                        remove_partial(out_path)
                        self.log.emit("Cancelado.\n")
                    else:
                        self.log.emit(f"Error al ejecutar ffmpeg: {err}\n")
                        logging.error(f"FFmpeg limpiar {path}: {err}")
                except Exception as e:
                    logging.error(f"Limpiar: error en {path}: {traceback.format_exc()}")
                    self.log.emit(f"Error inesperado con este vídeo: {e}\n")
        except Exception as e:
            logging.error(f"Limpiar: error general: {traceback.format_exc()}")
            self.log.emit(f"Error: {e}")
        finally:
            self.done.emit(success_count)

class ExperimentalDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Limpiador de Videos (Precisión Exacta)")
        self.resize(600, 500)
        self.setStyleSheet(get_active_stylesheet())
        self.archivos = []
        self.salida = ""
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        
        gb1 = QGroupBox("1. Origen de Videos")
        l1 = QVBoxLayout(gb1)
        h1 = QHBoxLayout()
        btn_files = QPushButton("Seleccionar Video"); btn_files.clicked.connect(self.elegir_archivos)
        btn_dir = QPushButton("Seleccionar Carpeta"); btn_dir.clicked.connect(self.elegir_carpeta)
        h1.addWidget(btn_files); h1.addWidget(btn_dir)
        self.lbl_in = QLabel("Ningún origen seleccionado")
        self.lbl_in.setStyleSheet("color: #9A7458;")
        l1.addLayout(h1); l1.addWidget(self.lbl_in)
        layout.addWidget(gb1)

        gb2 = QGroupBox("2. Destino")
        l2 = QVBoxLayout(gb2)
        btn_out = QPushButton("Seleccionar Carpeta de Guardado"); btn_out.clicked.connect(self.elegir_salida)
        self.lbl_out = QLabel("Ningún destino seleccionado")
        self.lbl_out.setStyleSheet("color: #9A7458;")
        l2.addWidget(btn_out); l2.addWidget(self.lbl_out)
        layout.addWidget(gb2)

        self.btn_run = QPushButton("¡Procesar Videos!")
        _role(self.btn_run, "primary"); self.btn_run.setStyleSheet("padding: 12px;")
        self.btn_run.clicked.connect(self.iniciar)
        layout.addWidget(self.btn_run)

        gb3 = QGroupBox("Registro de Actividad")
        l3 = QVBoxLayout(gb3)
        self.txt_log = QTextEdit(); self.txt_log.setReadOnly(True)
        l3.addWidget(self.txt_log)
        layout.addWidget(gb3)

    def elegir_archivos(self):
        fs, _ = QFileDialog.getOpenFileNames(self, "Videos", "", VIDEO_FILTER)
        if fs:
            self.archivos = fs
            self.lbl_in.setText(f"Archivo: {os.path.basename(fs[0])}" if len(fs)==1 else f"{len(fs)} videos seleccionados")

    def elegir_carpeta(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de origen")
        if d:
            self.archivos = [os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(EXTENSIONS)]
            self.lbl_in.setText(f"{len(self.archivos)} video(s) encontrados")

    def elegir_salida(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de destino")
        if d:
            self.salida = d
            self.lbl_out.setText(d)

    def iniciar(self):
        if not self.archivos or not self.salida:
            QMessageBox.warning(self, "Error", "Selecciona videos y la carpeta de destino primero.")
            return
        self.btn_run.setEnabled(False)
        self.txt_log.clear()
        
        self.worker = ExperimentalWorker(self.archivos, self.salida)
        self.worker.log.connect(self.txt_log.append)
        self.worker.done.connect(self.proceso_terminado)
        self.worker.start()

    def proceso_terminado(self, success_count):
        self.btn_run.setEnabled(True)
        QMessageBox.information(self, "Completado", f"Videos procesados con éxito: {success_count}/{len(self.archivos)}")

    def closeEvent(self, e):
        # ffmpeg ahora se interrumpe al cancelar, así que la espera es corta (antes podía congelar minutos)
        if getattr(self, 'worker', None) and self.worker.isRunning():
            try: self.worker.done.disconnect()
            except Exception: pass
            self.worker.procesando = False
            self.worker.wait(15000)
        e.accept()

# ───────────────── NUEVAS CLASES PARA EL ECUALIZADOR/EDITOR ─────────────────

class TimelineSlider(QSlider):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.segments = [] # lista de tuplas (start_ms, end_ms, QColor)
        self.pending_mark = None # tupla (start_ms, QColor)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        rect = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self)
        
        r_width = self.maximum() - self.minimum()
        if r_width <= 0: return
        
        # Dibujar los clips confirmados (zona que se guardará)
        for start, end, color in self.segments:
            x1 = rect.x() + int(rect.width() * (start - self.minimum()) / r_width)
            x2 = rect.x() + int(rect.width() * (end - self.minimum()) / r_width)
            p.fillRect(QRect(x1, rect.y() - 2, max(2, x2 - x1), rect.height() + 4), color)
            
        # Dibujar la marca pendiente si existe
        if self.pending_mark:
            start = self.pending_mark[0]
            color = self.pending_mark[1]
            x1 = rect.x() + int(rect.width() * (start - self.minimum()) / r_width)
            p.fillRect(QRect(x1, rect.y() - 4, 4, rect.height() + 8), color)

class InteractivePreviewLabel(QLabel):
    rect_changed = pyqtSignal(int, int, int, int)
    
    def __init__(self):
        super().__init__()
        self.drawing = False
        self.start_pt = QPoint()
        self.end_pt = QPoint()
        self.enabled = False

    def _clamp(self, pt):
        # Evita coordenadas negativas o fuera de la imagen si se arrastra fuera del recuadro
        return QPoint(min(max(pt.x(), 0), max(0, self.width() - 1)), min(max(pt.y(), 0), max(0, self.height() - 1)))

    def mousePressEvent(self, event):
        if not self.enabled: return
        self.drawing = True
        self.start_pt = self._clamp(event.pos())
        self.end_pt = self.start_pt
        self.update()

    def mouseMoveEvent(self, event):
        if not self.enabled or not self.drawing: return
        self.end_pt = self._clamp(event.pos())
        self.update()

    def mouseReleaseEvent(self, event):
        if not self.enabled or not self.drawing: return
        self.drawing = False
        self.end_pt = self._clamp(event.pos())
        self.update()
        
        x = min(self.start_pt.x(), self.end_pt.x())
        y = min(self.start_pt.y(), self.end_pt.y())
        w = abs(self.start_pt.x() - self.end_pt.x())
        h = abs(self.start_pt.y() - self.end_pt.y())
        self.rect_changed.emit(x, y, w, h)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.enabled and self.start_pt and self.end_pt:
            p = QPainter(self)
            p.setPen(QPen(QColor(0, 255, 0), 2, Qt.PenStyle.DashLine))
            p.drawRect(QRect(self.start_pt, self.end_pt))

def fit_size(w, h, max_w, max_h):
    """Tamaño que cabe en max_w x max_h manteniendo la proporción del vídeo."""
    if w <= 0 or h <= 0: return max_w, max_h
    r = min(max_w / w, max_h / h)
    return max(1, int(w * r)), max(1, int(h * r))

def bgr_to_pixmap(img):
    rgb = np.ascontiguousarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    h, w = rgb.shape[:2]
    qimg = QImage(rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())   # copia: el QImage no depende del array temporal

class ROISelectDialog(QDialog):
    """Selección de la zona del chat dentro de Qt (sustituye a la ventana de cv2.selectROI)."""
    def __init__(self, parent, frame):
        super().__init__(parent)
        self.setWindowTitle("Selecciona el área del chat")
        self.setStyleSheet(get_active_stylesheet())
        self.roi = None
        self.fh, self.fw = frame.shape[:2]
        self.pw, self.ph = fit_size(self.fw, self.fh, 960, 600)
        l = QVBoxLayout(self)
        info = QLabel("Dibuja un recuadro con el ratón sobre la zona activa del chat y pulsa Aceptar.\n"
                      "Si aceptas sin dibujar nada se analizará el vídeo completo.")
        l.addWidget(info)
        self.lbl = InteractivePreviewLabel(); self.lbl.enabled = True
        self.lbl.setPixmap(bgr_to_pixmap(cv2.resize(frame, (self.pw, self.ph), interpolation=cv2.INTER_AREA)))
        self.lbl.setFixedSize(self.pw, self.ph)
        self.lbl.rect_changed.connect(self._on_rect)
        l.addWidget(self.lbl, alignment=Qt.AlignmentFlag.AlignCenter)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject); l.addWidget(bb)

    def _on_rect(self, x, y, w, h):
        sx, sy = self.fw / self.pw, self.fh / self.ph
        self.roi = (int(x * sx), int(y * sy), int(w * sx), int(h * sy))

class VideoRenderThreadEq(QThread):
    progress = pyqtSignal(int)
    status = pyqtSignal(str)
    done = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, s, d, p, crop, segments, fast_copy=False, merge_clips=False, as_gif=False):
        super().__init__()
        self.s, self.d, self.p = s, d, dict(p)
        self.crop = crop
        self.segments = list(segments)
        self.fast_copy = bool(fast_copy)
        self.merge_clips = bool(merge_clips)
        self.as_gif = bool(as_gif)
        self.run_flag = True
        self._proc = None

    def cancel(self):
        self.run_flag = False
        try:
            if self._proc and self._proc.poll() is None: self._proc.kill()
        except Exception: pass

    def run(self):
        cube_path = None
        temp_clips = []
        concat_list_path = None
        try:
            c = cv2.VideoCapture(self.s)
            if not c.isOpened(): raise RuntimeError("No se pudo abrir el vídeo de origen.")
            fps = c.get(cv2.CAP_PROP_FPS) or 25.0
            if np.isnan(fps) or fps <= 0: fps = 25.0

            tot_frames = int(c.get(cv2.CAP_PROP_FRAME_COUNT))
            orig_w = int(c.get(cv2.CAP_PROP_FRAME_WIDTH))
            orig_h = int(c.get(cv2.CAP_PROP_FRAME_HEIGHT))
            total_ms = int(tot_frames / fps * 1000) if tot_frames > 0 else 0

            segs = self.segments if self.segments else [(0, total_ms)]

            # Ajuste crítico para el tamaño, garantizando números pares para compatibilidad MP4
            if self.crop:
                cx, cy, cw, ch = [int(v) for v in self.crop]
                cx, cy = max(0, cx), max(0, cy)
                cw, ch = min(cw, orig_w - cx), min(ch, orig_h - cy)
                w, h = cw - (cw % 2), ch - (ch % 2) # forzar a pares
            else:
                cx, cy = 0, 0
                w, h = orig_w - (orig_w % 2), orig_h - (orig_h % 2)
            if w < 2 or h < 2:
                raise RuntimeError("La zona de recorte es demasiado pequeña.")

            is_neutral_color = ImageProcessor.is_neutral(self.p)
            can_fast_copy = (self.fast_copy and is_neutral_color and not self.crop and not self.as_gif and bool(FFMPEG_EXE))

            if FFMPEG_EXE:
                c.release()
                filtros = [f"crop={w}:{h}:{cx}:{cy}"]
                if not ImageProcessor.is_lut_neutral(self.p):
                    cube_name = f"reprozuctor_eq_{os.getpid()}_{id(self)}.cube"
                    cube_path = os.path.join(tempfile.gettempdir(), cube_name)
                    ImageProcessor.write_cube(self.p, cube_path)
                    filtros += ["format=rgb24", f"lut1d=file={cube_name}:interp=nearest"]
                sat = float(self.p.get('saturation', 1.0))
                if abs(sat - 1.0) > 1e-3:
                    filtros.append(f"hue=s={sat:.3f}")
                if self.as_gif:
                    gif_w = min(480, w)
                    filtros.append(f"fps=12,scale={gif_w}:-2:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse")
                else:
                    filtros.append("format=yuv420p")
                vf = ",".join(filtros)

            do_merge = self.merge_clips and len(segs) > 1 and not self.as_gif and bool(FFMPEG_EXE)

            for idx, seg in enumerate(segs):
                if not self.run_flag: break

                self.status.emit(f"Exportando clip {idx + 1} de {len(segs)}...")
                self.progress.emit(0)

                start_ms = seg[0] if type(seg) in (tuple, list) else 0
                end_ms = seg[1] if type(seg) in (tuple, list) and len(seg) > 1 else total_ms

                if do_merge:
                    out_path = os.path.join(tempfile.gettempdir(), f"reprozuctor_part_{os.getpid()}_{idx}.mp4")
                    temp_clips.append(out_path)
                else:
                    out_path = self.d
                    if len(segs) > 1:
                        base, ext = os.path.splitext(self.d)
                        out_path = f"{base}_clip_{idx+1}{ext}"

                if FFMPEG_EXE:
                    st_sec, dur_sec = start_ms / 1000.0, max(0.0, (end_ms - start_ms) / 1000.0)
                    args = ['-y']
                    if st_sec > 0: args += ['-ss', f"{st_sec:.3f}"]
                    args += ['-i', self.s]
                    if self.segments and dur_sec > 0: args += ['-t', f"{dur_sec:.3f}"]
                    if self.as_gif:
                        args += ['-lavfi', vf, '-loop', '0', '-progress', 'pipe:1', '-nostats', out_path]
                    elif can_fast_copy:
                        args += ['-map', '0:v:0', '-map', '0:a?', '-c', 'copy', '-movflags', '+faststart',
                                 '-progress', 'pipe:1', '-nostats', out_path]
                    else:
                        args += ['-map', '0:v:0', '-map', '0:a?', '-vf', vf,
                                 '-c:v', 'libx264', '-preset', 'fast', '-crf', '20',
                                 '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart',
                                 '-progress', 'pipe:1', '-nostats', out_path]
                    ok, err = self._ffmpeg_con_progreso(args, dur_sec)
                    if not self.run_flag:
                        remove_partial(out_path); break
                    if not ok:
                        raise RuntimeError(f"FFmpeg falló en el clip {idx + 1}:\n{err}")
                else:
                    self._exportar_opencv(c, fps, start_ms, end_ms, cx, cy, w, h, out_path)

            if do_merge and self.run_flag and temp_clips:
                self.status.emit("Uniendo todos los clips en un solo vídeo...")
                self.progress.emit(95)
                concat_list_path = os.path.join(tempfile.gettempdir(), f"reprozuctor_concat_{os.getpid()}.txt")
                with open(concat_list_path, "w", encoding="utf-8") as cf:
                    for tc in temp_clips:
                        safe_tc = tc.replace("'", "'\\''")
                        cf.write(f"file '{safe_tc}'\n")
                ok, err = run_ffmpeg(["-y", "-f", "concat", "-safe", "0", "-i", concat_list_path,
                                      "-c", "copy", "-movflags", "+faststart", self.d],
                                     should_continue=lambda: self.run_flag)
                if not ok:
                    raise RuntimeError(f"Fallo al unir los clips:\n{err}")

            try: c.release()
            except Exception: pass
            if self.run_flag:
                self.done.emit("Hecho.")
        except Exception as e:
            logging.error(f"Render error: {traceback.format_exc()}")
            if self.run_flag: self.error.emit(str(e))
        finally:
            remove_partial(cube_path)
            remove_partial(concat_list_path)
            for tc in temp_clips: remove_partial(tc)

    def _ffmpeg_con_progreso(self, args, dur_sec):
        cmd = [FFMPEG_EXE, '-hide_banner', '-nostdin', '-loglevel', 'error'] + args
        with tempfile.TemporaryFile() as errf:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errf,
                                    creationflags=_NO_WINDOW, cwd=tempfile.gettempdir())
            self._proc = proc
            try:
                for raw in proc.stdout:
                    if not self.run_flag:
                        proc.kill(); break
                    line = raw.decode('ascii', 'ignore').strip()
                    if dur_sec > 0 and (line.startswith('out_time_us=') or line.startswith('out_time_ms=')):
                        try: us = int(line.split('=', 1)[1])
                        except ValueError: continue
                        self.progress.emit(max(0, min(100, int(us / 1e6 / dur_sec * 100))))
            finally:
                proc.wait(); self._proc = None
            errf.seek(0)
            err = errf.read().decode('utf-8', 'replace').strip()[-800:]
        return proc.returncode == 0, err

    def _exportar_opencv(self, c, fps, start_ms, end_ms, cx, cy, w, h, out_path):
        """Alternativa sin FFmpeg (sin audio). Escribe en una ruta temporal sin tildes y luego mueve."""
        start_frame = int((start_ms / 1000.0) * fps)
        end_frame = int((end_ms / 1000.0) * fps)
        c.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
        fd, tmp_out = tempfile.mkstemp(suffix=os.path.splitext(out_path)[1] or ".mp4"); os.close(fd)
        out = cv2.VideoWriter(tmp_out, cv2.VideoWriter_fourcc(*'mp4v'), fps, (w, h))
        try:
            cnt = 0
            total_expected = max(1, end_frame - start_frame)
            while self.run_flag:
                if end_frame > 0 and int(c.get(cv2.CAP_PROP_POS_FRAMES)) >= end_frame: break
                r, f = c.read()
                if not r: break
                out.write(ImageProcessor.apply(f[cy:cy+h, cx:cx+w], self.p))
                cnt += 1
                if cnt % 5 == 0: self.progress.emit(min(100, int((cnt / total_expected) * 100)))
        finally:
            out.release()
        if self.run_flag:
            shutil.move(tmp_out, out_path)
        else:
            remove_partial(tmp_out)

class VideoEqualizerDialog(QDialog):
    def __init__(self, p, v, ms):
        super().__init__(p)
        self.setWindowTitle("Editor y Ecualizador de Video")
        self.resize(980, 700)
        self.v, self.ms, self.p = v, ms, {}
        self._color_sliders = {}
        self.setStyleSheet(get_active_stylesheet())
        
        self.crop_rect = None 
        
        self.cap = cv2.VideoCapture(self.v)
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 25
        if np.isnan(self.fps) or self.fps <= 0: self.fps = 25
        self.tot_ms = int((max(0, self.cap.get(cv2.CAP_PROP_FRAME_COUNT)) / self.fps) * 1000)
        if self.tot_ms <= 0:   # algunos formatos no informan del nº de fotogramas: usamos la duración del reproductor
            self.tot_ms = int(getattr(p, 'duration', 0) or 0)
        self.orig_w = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1280
        self.orig_h = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 720
        # Vista previa con la proporción real del vídeo (antes siempre 640x360 y deformaba los verticales)
        self.prev_w, self.prev_h = fit_size(self.orig_w, self.orig_h, 640, 360)
        self.orig_small = None

        self.setup()
        self.load(ms)
        
    def setup(self):
        main_layout = QHBoxLayout(self)
        
        left_panel = QWidget(); left_layout = QVBoxLayout(left_panel); left_panel.setFixedWidth(345)
        self.tabs = QTabWidget()
        
        # --- Pestaña de Color ---
        t_color = QWidget(); l_color = QVBoxLayout(t_color)
        for k, t in [('brightness','Brillo'),('contrast','Contraste'),('gamma','Gamma'),('saturation','Saturación'),
                     ('r_intensity','Rojo'),('g_intensity','Verde'),('b_intensity','Azul')]:
            self.add_s(l_color, t, k)
        btn_reset_col = _role(QPushButton("↺ Restablecer valores de color"), "info")
        btn_reset_col.clicked.connect(self.reset_color)
        l_color.addWidget(btn_reset_col)
        l_color.addStretch()
        self.tabs.addTab(t_color, "🎨 Color")
        
        # --- Pestaña de Edición ---
        t_edit = QWidget(); l_edit = QVBoxLayout(t_edit)
        
        self.chk_crop = QCheckBox("Habilitar Recorte de Pantalla")
        self.chk_crop.stateChanged.connect(self.toggle_crop)
        l_edit.addWidget(self.chk_crop)
        
        self.lbl_crop_info = QLabel("Dibuja un rectángulo en el video")
        self.lbl_crop_info.setStyleSheet("color: #9A7458; font-size: 11px;")
        l_edit.addWidget(self.lbl_crop_info)
        
        l_edit.addWidget(QLabel("Línea de tiempo:"))
        self.slider_time = TimelineSlider(Qt.Orientation.Horizontal)
        self.slider_time.setRange(0, self.tot_ms)
        self._seek_timer = QTimer(self); self._seek_timer.setSingleShot(True); self._seek_timer.setInterval(120)
        self._seek_timer.timeout.connect(lambda: self.load(self.slider_time.value()))
        self.slider_time.valueChanged.connect(self._on_time_changed)
        self.slider_time.sliderReleased.connect(lambda: (self._seek_timer.stop(), self.load(self.slider_time.value())))
        l_edit.addWidget(self.slider_time)
        
        self.btn_mark = QPushButton("📍 Poner 1ª Marca (Inicio de Clip)")
        self.btn_mark.setStyleSheet("background-color: #0078D4; color: white; border: 1px solid #0063B1; font-weight: bold; padding: 8px;")
        self.btn_mark.clicked.connect(self.toggle_mark)
        l_edit.addWidget(self.btn_mark)
        
        self.list_clips = QListWidget()
        self.list_clips.setToolTip("Doble clic para saltar al inicio del clip · Clic derecho o Supr para borrarlo")
        self.list_clips.itemDoubleClicked.connect(self._jump_to_selected_clip)
        self.list_clips.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_clips.customContextMenuRequested.connect(self._clip_context_menu)
        l_edit.addWidget(self.list_clips)
        
        row_clip_btns = QHBoxLayout()
        self.btn_del_one_clip = _role(QPushButton("✖ Quitar clip"), "info")
        self.btn_del_one_clip.setToolTip("Borrar solo el clip seleccionado")
        self.btn_del_one_clip.clicked.connect(self.delete_selected_clip)
        self.btn_clear_clips = _role(QPushButton("🗑 Borrar Todos"), "danger")
        self.btn_clear_clips.clicked.connect(self.clear_clips)
        row_clip_btns.addWidget(self.btn_del_one_clip)
        row_clip_btns.addWidget(self.btn_clear_clips)
        l_edit.addLayout(row_clip_btns)

        self.chk_merge_clips = QCheckBox("🔗 Unir todos los clips en 1 solo vídeo")
        self.chk_merge_clips.setToolTip("Si marcas varios clips, los junta en un único archivo .mp4 en lugar de archivos separados")
        l_edit.addWidget(self.chk_merge_clips)

        self.chk_fast_copy = QCheckBox("⚡ Corte rápido sin recodificar (si no hay color/recorte)")
        self.chk_fast_copy.setChecked(True)
        self.chk_fast_copy.setToolTip("Exporta casi al instante copiando los flujos originales cuando no se modifica el color ni el área")
        l_edit.addWidget(self.chk_fast_copy)
        
        self.tabs.addTab(t_edit, "✂ Recortes")
        
        left_layout.addWidget(self.tabs)
        
        save_row = QHBoxLayout()
        self.btn_save = QPushButton("💾 Exportar MP4")
        _role(self.btn_save, "primary"); self.btn_save.setStyleSheet("padding: 10px;")
        self.btn_save.clicked.connect(lambda: self.save(as_gif=False))
        self.btn_save_gif = _role(QPushButton("🎞 Exportar GIF"), "violet")
        self.btn_save_gif.setStyleSheet("padding: 10px; font-weight: bold;")
        self.btn_save_gif.setToolTip("Exportar los clips o el vídeo como GIF animado de alta calidad")
        self.btn_save_gif.clicked.connect(lambda: self.save(as_gif=True))
        save_row.addWidget(self.btn_save, 2)
        save_row.addWidget(self.btn_save_gif, 1)
        left_layout.addLayout(save_row)
        
        # --- UI DE PROGRESO ---
        self.lbl_status = QLabel("")
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_status.hide()
        left_layout.addWidget(self.lbl_status)
        
        self.progress_bar = QProgressBar()
        self.progress_bar.hide()
        left_layout.addWidget(self.progress_bar)
        
        # --- Previsualización ---
        self.lbl = InteractivePreviewLabel()
        self.lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl.setStyleSheet("background: #000; border: 1px solid #F3C9A0; border-radius: 6px;")
        self.lbl.rect_changed.connect(self.on_rect_drawn)
        
        right_panel = QWidget(); right_layout = QVBoxLayout(right_panel)
        right_layout.addWidget(self.lbl, alignment=Qt.AlignmentFlag.AlignCenter)
        
        main_layout.addWidget(left_panel)
        main_layout.addWidget(right_panel, 1)

    def add_s(self, l, t, k):
        sc = 0.01 if k != 'brightness' else 1.0; d = 100 if k != 'brightness' else 0; mi, ma = (0, 300) if k != 'brightness' else (-100, 100)
        self.p[k] = d*sc; l.addWidget(QLabel(t))
        s = QSlider(Qt.Orientation.Horizontal); s.setRange(mi, ma); s.setValue(d)
        s.valueChanged.connect(lambda v: (self.p.update({k: v*sc}), self.upd())); l.addWidget(s)
        self._color_sliders[k] = (s, d, sc)

    def reset_color(self):
        for k, (s, d, sc) in self._color_sliders.items():
            s.blockSignals(True); s.setValue(d); s.blockSignals(False)
            self.p[k] = d * sc
        self.upd()

    def _jump_to_selected_clip(self, item):
        row = self.list_clips.row(item)
        if 0 <= row < len(self.slider_time.segments):
            self.load(self.slider_time.segments[row][0])

    def _clip_context_menu(self, pos):
        item = self.list_clips.itemAt(pos)
        if not item: return
        row = self.list_clips.row(item)
        m = QMenu(self)
        m.addAction("▶ Ir al inicio de este clip", lambda: self._jump_to_selected_clip(item))
        m.addAction("🗑 Eliminar este clip", lambda: self._delete_clip_row(row))
        m.exec(self.list_clips.mapToGlobal(pos))

    def delete_selected_clip(self):
        row = self.list_clips.currentRow()
        if 0 <= row < len(self.slider_time.segments):
            self._delete_clip_row(row)

    def _delete_clip_row(self, row):
        if 0 <= row < len(self.slider_time.segments):
            self.slider_time.segments.pop(row)
            self.slider_time.update()
            self.update_clip_list()

    def _on_time_changed(self, v):
        self.ms = v                 # las marcas usan ya el tiempo que se ve en la barra
        self._seek_timer.start()    # y la imagen se recarga cuando se para de mover (evita decodificar de más)

    def load(self, ms):
        self.ms = ms
        self.slider_time.blockSignals(True); self.slider_time.setValue(ms); self.slider_time.blockSignals(False)
        self.cap.set(cv2.CAP_PROP_POS_MSEC, ms)
        r, f = self.cap.read()
        self.orig = f if r else np.zeros((self.orig_h, self.orig_w, 3), np.uint8)
        # Se reduce UNA vez al cargar; los sliders de color solo procesan la imagen pequeña
        self.orig_small = cv2.resize(self.orig, (self.prev_w, self.prev_h), interpolation=cv2.INTER_AREA)
        self.upd()

    def upd(self):
        if self.orig_small is None: return
        p_resized = ImageProcessor.apply(self.orig_small, self.p)
        h, w = p_resized.shape[:2]
        self.lbl.setPixmap(bgr_to_pixmap(p_resized))
        self.lbl.setFixedSize(w, h)

    def toggle_crop(self, state):
        self.lbl.enabled = (state == 2)
        if not self.lbl.enabled:
            self.crop_rect = None
            self.lbl.start_pt = QPoint(); self.lbl.end_pt = QPoint()
            self.lbl.update()
            self.lbl_crop_info.setText("Dibuja un rectángulo en el video")

    def on_rect_drawn(self, x, y, w, h):
        scale_x = self.orig_w / self.prev_w
        scale_y = self.orig_h / self.prev_h
        self.crop_rect = (int(x * scale_x), int(y * scale_y), int(w * scale_x), int(h * scale_y))
        self.lbl_crop_info.setText(f"Área conservada: {self.crop_rect[2]}x{self.crop_rect[3]} px")

    def toggle_mark(self):
        if self.slider_time.pending_mark is None:
            col = QColor.fromHsv(random.randint(0, 359), 200, 255)
            self.slider_time.pending_mark = (self.ms, col)
            self.btn_mark.setText("📍 Poner 2ª Marca (Fin y Guardar Clip)")
            self.btn_mark.setStyleSheet(f"background-color: {col.name()}; color: black; font-weight: bold; padding: 8px;")
            self.slider_time.update()
        else:
            start_ms = self.slider_time.pending_mark[0]
            end_ms = self.ms
            col = self.slider_time.pending_mark[1]
            
            if start_ms > end_ms:
                start_ms, end_ms = end_ms, start_ms
                
            self.slider_time.segments.append((start_ms, end_ms, col))
            self.slider_time.pending_mark = None
            self.slider_time.update()
            
            self.btn_mark.setText("📍 Poner 1ª Marca (Inicio de Clip)")
            self.btn_mark.setStyleSheet("background-color: #0078D4; color: white; border: 1px solid #0063B1; font-weight: bold; padding: 8px;")
            self.update_clip_list()

    def update_clip_list(self):
        self.list_clips.clear()
        fmt = lambda ms: f"{(ms//60000):02.0f}:{((ms%60000)//1000):02.0f}.{(ms%1000):03.0f}"
        for i, (st, en, col) in enumerate(self.slider_time.segments):
            item = QListWidgetItem(f"Clip {i+1}: {fmt(st)} a {fmt(en)}")
            item.setBackground(QColor(col.red(), col.green(), col.blue(), 50))
            self.list_clips.addItem(item)

    def clear_clips(self):
        self.slider_time.segments.clear()
        self.slider_time.pending_mark = None
        self.slider_time.update()
        self.list_clips.clear()
        self.btn_mark.setText("📍 Poner 1ª Marca (Inicio de Clip)")
        self.btn_mark.setStyleSheet("background-color: #0078D4; color: white; border: 1px solid #0063B1; font-weight: bold; padding: 8px;")

    def save(self, as_gif=False):
        if getattr(self, 'th', None) and self.th.isRunning(): return
        ext_filter = "GIF Animado (*.gif)" if as_gif else "Video (*.mp4)"
        def_ext = ".gif" if as_gif else ".mp4"
        d, _ = QFileDialog.getSaveFileName(self, "Guardar Exportación", "", ext_filter)
        if d:
            if not os.path.splitext(d)[1]: d += def_ext
            self.btn_save.setEnabled(False); self.btn_save_gif.setEnabled(False)
            self.lbl_status.setText("Iniciando exportación...")
            self.lbl_status.show()
            self.progress_bar.setValue(0)
            self.progress_bar.show()
            
            self.th = VideoRenderThreadEq(self.v, d, self.p, self.crop_rect, self.slider_time.segments,
                                          fast_copy=self.chk_fast_copy.isChecked(),
                                          merge_clips=self.chk_merge_clips.isChecked(),
                                          as_gif=as_gif)
            self.th.progress.connect(self.progress_bar.setValue)
            self.th.status.connect(self.lbl_status.setText)
            self.th.done.connect(self.on_export_finished)
            self.th.error.connect(self.on_export_error)
            self.th.start()

    def on_export_finished(self, msg):
        self.progress_bar.setValue(100)
        self.lbl_status.setText("¡Completado!")
        self.btn_save.setEnabled(True); self.btn_save_gif.setEnabled(True)
        QMessageBox.information(self, "Exportación Completada", "El archivo se ha procesado y guardado correctamente.")
        self.accept()

    def on_export_error(self, err):
        self.btn_save.setEnabled(True); self.btn_save_gif.setEnabled(True)
        self.lbl_status.setText("Error en la exportación.")
        QMessageBox.critical(self, "Error", f"Fallo al exportar:\n{err}")

    def _stop_export(self):
        # Detener el hilo (y matar ffmpeg) si el usuario cierra la ventana a la fuerza
        if getattr(self, 'th', None) and self.th.isRunning():
            for sig in (self.th.done, self.th.error):
                try: sig.disconnect()
                except Exception: pass
            self.th.cancel()
            self.th.wait(15000)

    def reject(self):
        # Esc cierra el diálogo por reject() sin pasar por closeEvent: también hay que parar el hilo
        self._stop_export()
        try: self.cap.release()
        except Exception: pass
        super().reject()

    def closeEvent(self, e):
        self._stop_export()
        try: self.cap.release()
        except Exception: pass
        super().closeEvent(e)

# ───────────────── CLASES AUXILIARES (ORIGINALES + MEJORAS) ─────────────────
class LogViewerDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent); self.setWindowTitle("Consola de Depuración"); self.resize(600, 400)
        self.setStyleSheet(get_active_stylesheet())
        l = QVBoxLayout(self); self.txt = QTextEdit(); self.txt.setReadOnly(True); l.addWidget(self.txt)
        h = QHBoxLayout(); b1 = QPushButton("Recargar"); b1.clicked.connect(self.load); b2 = QPushButton("Cerrar"); b2.clicked.connect(self.accept)
        h.addWidget(b1); h.addWidget(b2); l.addLayout(h); self.load()
    def load(self):
        if os.path.exists(LOG_FILE):
            try:
                with open(LOG_FILE, 'rb') as f:
                    f.seek(0, os.SEEK_END); size = f.tell()
                    f.seek(max(0, size - 65536))
                    data = f.read().decode('utf-8', 'replace')
                self.txt.setText("".join(data.splitlines(True)[-200:])); self.txt.verticalScrollBar().setValue(self.txt.verticalScrollBar().maximum())
            except Exception as e: self.txt.setText(f"No se pudo leer el log: {e}")

class SubtitleReader:
    @staticmethod
    def _read_text_auto_encoding(filepath):
        with open(filepath, 'rb') as f:
            raw = f.read()
        for enc in ('utf-8-sig', 'utf-8', 'cp1252', 'latin-1'):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode('utf-8', errors='replace')

    @staticmethod
    def parse(filepath):
        subs = []
        if not filepath or not os.path.exists(filepath): return []
        try:
            content = SubtitleReader._read_text_auto_encoding(filepath).replace('\r\n', '\n').replace('\r', '\n')
            ext = os.path.splitext(filepath)[1].lower()
            if ext in ('.ass', '.ssa'):
                for line in content.splitlines():
                    if line.startswith("Dialogue:"):
                        parts = line.split(",", 9)
                        if len(parts) >= 10:
                            start = SubtitleReader.time_to_ms(parts[1].strip())
                            end = SubtitleReader.time_to_ms(parts[2].strip())
                            txt = re.sub(r'\{[^}]*\}', '', parts[9]).replace('\\N', '\n').replace('\\n', '\n').strip()
                            if txt: subs.append((start, end, txt))
                return subs
            # Compatible con .srt y .vtt (con o sin horas, con coma o punto decimal)
            pattern = re.compile(
                r'((?:\d{1,2}:)?\d{2}:\d{2}[,\.]\d{2,3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[,\.]\d{2,3})[^\n]*\n((?:(?!\n\n).|\n)*)',
                re.MULTILINE
            )
            for block in re.split(r'\n\s*\n', content):
                m = pattern.search(block.strip())
                if m:
                    s_str, e_str, text = m.group(1), m.group(2), m.group(3)
                    start = SubtitleReader.time_to_ms(s_str)
                    end = SubtitleReader.time_to_ms(e_str)
                    clean = re.sub(r'<[^>]+>', '', text).strip()
                    if clean: subs.append((start, end, clean))
            return subs
        except Exception as e:
            logging.error(f"No se pudieron leer los subtítulos {filepath}: {e}")
            return []

    @staticmethod
    def time_to_ms(t):
        parts = t.replace(',', '.').split(':')
        if len(parts) == 3:
            h, m, s = parts
        elif len(parts) == 2:
            h, m, s = 0, parts[0], parts[1]
        else:
            return 0
        return int(float(h)*3600000 + float(m)*60000 + float(s)*1000)

    @staticmethod
    def find_for_video(video_path):
        """Busca automáticamente .srt, .vtt, .ass o variantes de idioma junto al vídeo."""
        if not video_path: return None
        base = os.path.splitext(video_path)[0]
        for suffix in (".srt", ".vtt", ".es.srt", ".spa.srt", ".es.vtt", ".en.srt", ".ass", ".ssa"):
            cand = base + suffix
            if os.path.isfile(cand):
                return cand
        return None

class ClickableSlider(QSlider):
    marker_jump = pyqtSignal(int)
    marker_rename = pyqtSignal(int)
    marker_delete = pyqtSignal(int)
    marker_clear_all = pyqtSignal()
    marker_set_ab = pyqtSignal(int, str)

    def __init__(self, o, p=None):
        super().__init__(o, p)
        self.markers = []
        self.marker_labels = {}   # {ms: "Nombre"}
        self.ab_a = None
        self.ab_b = None
        self.setMouseTracking(True)

    @staticmethod
    def _fmt(ms):
        s = max(0, int(ms)) // 1000; mn, s = divmod(s, 60); h, mn = divmod(mn, 60)
        return f"{mn:02}:{s:02}" if h == 0 else f"{h}:{mn:02}:{s:02}"

    def _marker_near(self, x):
        if not self.markers: return None
        groove, _ = self._groove_and_handle()
        cerca = [(abs(mx - x), m) for m in self.markers if (mx := self._marker_x(m, groove)) is not None and abs(mx - x) <= 7]
        return min(cerca)[1] if cerca else None

    def mousePressEvent(self, e):
        x = e.position().x()
        m_hit = self._marker_near(x)
        if e.button() == Qt.MouseButton.RightButton:
            if m_hit is not None:
                self._show_marker_menu(m_hit, e.globalPosition().toPoint())
                e.accept(); return
        elif e.button() == Qt.MouseButton.LeftButton:
            if m_hit is not None:
                self.setValue(int(m_hit))
                self.marker_jump.emit(int(m_hit))
                e.accept(); return
            v = self.minimum() + ((self.maximum()-self.minimum()) * e.pos().x()) / max(1, self.width())
            self.setValue(int(v)); self.sliderMoved.emit(int(v)); e.accept()
        super().mousePressEvent(e)

    def _show_marker_menu(self, ms, global_pos):
        menu = QMenu(self)
        t_str = self._fmt(ms)
        lbl = self.marker_labels.get(ms, "")
        title = f"📍 {lbl} ({t_str})" if lbl else f"📍 Marcador en {t_str}"
        act_hdr = menu.addAction(title); act_hdr.setEnabled(False)
        menu.addSeparator()
        menu.addAction(f"▶ Saltar a {t_str}", lambda: self.marker_jump.emit(ms))
        menu.addAction("✏ Poner nombre / editar etiqueta…", lambda: self.marker_rename.emit(ms))
        menu.addAction("🔁 Fijar como Inicio A del bucle A-B", lambda: self.marker_set_ab.emit(ms, "A"))
        menu.addAction("🔁 Fijar como Fin B del bucle A-B", lambda: self.marker_set_ab.emit(ms, "B"))
        menu.addSeparator()
        menu.addAction("🗑 Eliminar este marcador", lambda: self.marker_delete.emit(ms))
        if len(self.markers) > 1:
            menu.addAction("🗑 Eliminar todos los marcadores del vídeo", lambda: self.marker_clear_all.emit())
        menu.exec(global_pos)

    def set_markers(self, m, d, labels=None):
        self.markers = m if d > 0 else []
        self.marker_labels = dict(labels) if labels else {}
        self.update()

    def set_ab_range(self, a, b):
        self.ab_a, self.ab_b = a, b
        self.update()

    def _groove_and_handle(self):
        opt = QStyleOptionSlider(); self.initStyleOption(opt)
        st = self.style()
        return (st.subControlRect(QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self),
                st.subControlRect(QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self))

    def _marker_x(self, m, groove):
        r = self.maximum() - self.minimum()
        return groove.x() + groove.width() * (m - self.minimum()) / r if r > 0 else None

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        r = self.maximum() - self.minimum()
        if r <= 0:
            self.setToolTip(""); return
        groove, _ = self._groove_and_handle()
        x = e.position().x()
        m_hit = self._marker_near(x)
        if m_hit is not None:
            t_str = self._fmt(m_hit)
            lbl = self.marker_labels.get(m_hit, "")
            if lbl:
                self.setToolTip(f"📍 {lbl} · {t_str}\n(Clic izq: saltar · Clic der: editar/borrar)")
            else:
                self.setToolTip(f"📍 Marcador {t_str}\n(Clic izq: saltar · Clic der: editar/borrar)")
        else:
            frac = max(0.0, min(1.0, (x - groove.x()) / max(1, groove.width())))
            hover_ms = int(self.minimum() + frac * r)
            self.setToolTip(f"⏱ {self._fmt(hover_ms)}")

    def paintEvent(self, e):
        super().paintEvent(e)
        r = self.maximum() - self.minimum()
        if r <= 0: return
        groove, handle = self._groove_and_handle()
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Dibujar tramo Bucle A-B si está activo
        if self.ab_a is not None:
            xa = self._marker_x(self.ab_a, groove)
            if xa is not None:
                if self.ab_b is not None:
                    xb = self._marker_x(self.ab_b, groove)
                    if xb is not None:
                        x1, x2 = min(xa, xb), max(xa, xb)
                        p.fillRect(QRectF(x1, groove.y() - 2, max(3.0, x2 - x1), groove.height() + 4), QColor(0, 188, 212, 135))
                        p.setPen(QPen(QColor("#00ACC1"), 2))
                        p.drawLine(QPointF(x2, groove.y() - 4), QPointF(x2, groove.bottom() + 4))
                p.setPen(QPen(QColor("#00ACC1"), 2))
                p.drawLine(QPointF(xa, groove.y() - 4), QPointF(xa, groove.bottom() + 4))
        if self.markers:
            cy = groove.center().y() + 0.5; s = 6.0   # rombo de 12 px
            for m in self.markers:
                x = self._marker_x(m, groove)
                if x is None or (handle.left() - 2 <= x <= handle.right() + 2): continue
                diamond = QPolygonF([QPointF(x, cy - s), QPointF(x + s, cy), QPointF(x, cy + s), QPointF(x - s, cy)])
                p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(60, 20, 90, 60)); p.drawPolygon(diamond.translated(0, 1.2))
                has_lbl = bool(self.marker_labels.get(m))
                g = QLinearGradient(0, cy - s, 0, cy + s)
                g.setColorAt(0, QColor("#FFD54F") if has_lbl else QColor("#B39DDB"))
                g.setColorAt(1, QColor("#F57C00") if has_lbl else QColor("#5E35B1"))
                p.setPen(QPen(QColor("#FFFFFF"), 1.5)); p.setBrush(g); p.drawPolygon(diamond)
        p.end()

class SizeFilterDialog(QDialog):
    def __init__(self, p, f):
        super().__init__(p); self.f = f.copy(); self.setStyleSheet(get_active_stylesheet())
        l = QFormLayout(self)
        self.s_min = QDoubleSpinBox(); self.s_min.setRange(0, 9e9); self.s_min.setValue(self.f['min_val'])
        self.c_min = QComboBox(); self.c_min.addItems(["MB","KB","GB"]); self.c_min.setCurrentText(self.f['min_unit'])
        r1 = QHBoxLayout(); r1.addWidget(self.s_min); r1.addWidget(self.c_min); l.addRow("Min:", r1)
        self.s_max = QDoubleSpinBox(); self.s_max.setRange(0, 9e9); self.s_max.setValue(self.f['max_val'])
        self.c_max = QComboBox(); self.c_max.addItems(["MB","KB","GB"]); self.c_max.setCurrentText(self.f['max_unit'])
        r2 = QHBoxLayout(); r2.addWidget(self.s_max); r2.addWidget(self.c_max); l.addRow("Max (0=Inf):", r2)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject); l.addRow(bb)
    def get_data(self): return {'min_val': self.s_min.value(), 'min_unit': self.c_min.currentText(), 'max_val': self.s_max.value(), 'max_unit': self.c_max.currentText()}

class ShortcutsEditor(QDialog):
    def __init__(self, p, s):
        super().__init__(p); self.setWindowTitle("Atajos"); self.res = s.copy()
        self.setStyleSheet(get_active_stylesheet())
        l = QVBoxLayout(self); t = QTableWidget(len(s), 2); t.setHorizontalHeaderLabels(["Acción","Tecla"])
        t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for i, (k, v) in enumerate(self.res.items()):
            t.setItem(i,0,QTableWidgetItem(k)); e = QKeySequenceEdit(QKeySequence(v))
            e.editingFinished.connect(lambda r=i, ed=e, ak=k: self.res.update({ak: ed.keySequence().toString()}))
            t.setCellWidget(i,1,e)
        l.addWidget(t); bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject); l.addWidget(bb)
    def get_s(self): return self.res

class ImageProcessor:
    """
    Todos los ajustes por canal (ganancia, R/G/B, contraste, brillo, gamma) se precalculan en UNA
    tabla de 256 entradas por canal y se aplican con cv2.LUT sobre uint8, más ajuste opcional de saturación.
    """
    _DEFAULTS = (('gain', 1.0), ('b_intensity', 1.0), ('g_intensity', 1.0), ('r_intensity', 1.0),
                 ('contrast', 1.0), ('brightness', 0.0), ('gamma', 1.0))
    _cache = (None, None)

    @staticmethod
    def _key(p):
        return tuple(float(p.get(k, d)) for k, d in ImageProcessor._DEFAULTS)

    @staticmethod
    def is_lut_neutral(p):
        return ImageProcessor._key(p) == tuple(d for _, d in ImageProcessor._DEFAULTS)

    @staticmethod
    def is_neutral(p):
        return ImageProcessor.is_lut_neutral(p) and abs(float(p.get('saturation', 1.0)) - 1.0) <= 1e-3

    @staticmethod
    def build_lut(p):
        key = ImageProcessor._key(p)
        cached_key, cached_lut = ImageProcessor._cache
        if cached_key == key: return cached_lut
        gain, bi, gi, ri, contrast, bright, g = key
        x = np.arange(256, dtype=np.float32)
        gamma_tab = None
        if g != 1.0:
            g = max(g, 0.01)
            gamma_tab = np.array([((v/255.0)**(1.0/g))*255 for v in range(256)]).astype("uint8")
        canales = []
        for inten in (bi, gi, ri):
            v = x * np.float32(gain)
            v *= np.float32(inten)
            v = np.clip(v * np.float32(contrast) + np.float32(bright), 0, 255).astype(np.uint8)
            canales.append(gamma_tab[v] if gamma_tab is not None else v)
        lut = np.ascontiguousarray(np.stack(canales, axis=-1).reshape(1, 256, 3))
        ImageProcessor._cache = (key, lut)
        return lut

    @staticmethod
    def apply(f, p):
        if ImageProcessor.is_neutral(p): return f.copy()
        out = f.copy() if ImageProcessor.is_lut_neutral(p) else cv2.LUT(f, ImageProcessor.build_lut(p))
        sat = float(p.get('saturation', 1.0))
        if abs(sat - 1.0) > 1e-3:
            hsv = cv2.cvtColor(out, cv2.COLOR_BGR2HSV).astype(np.float32)
            hsv[:, :, 1] = np.clip(hsv[:, :, 1] * sat, 0, 255)
            out = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
        return out

    @staticmethod
    def write_cube(p, path):
        """Exporta la misma tabla como LUT 1D (.cube) para que FFmpeg aplique exactamente el mismo color."""
        lut = ImageProcessor.build_lut(p)[0]
        with open(path, 'w', encoding='ascii') as f:
            f.write("TITLE \"ReproduZtor EQ\"\nLUT_1D_SIZE 256\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n")
            for b, g, r in lut:
                f.write(" ".join(f"{min(1.0, (int(c) + 0.25) / 255.0) if c < 255 else 1.0:.6f}" for c in (r, g, b)) + "\n")

class FrameExtractorThread(QThread):
    progress = pyqtSignal(int); op_finished = pyqtSignal(str); error = pyqtSignal(str); log = pyqtSignal(str)
    def __init__(self, p, s): super().__init__(); self.p = p; self.s = s; self.running = True
    def run(self):
        try:
            c = cv2.VideoCapture(self.p)
            if not c.isOpened(): self.error.emit("Error video"); return
            tot = int(c.get(cv2.CAP_PROP_FRAME_COUNT)); base = Path(self.p).stem
            out = self.s['output_folder']; os.makedirs(out, exist_ok=True)
            step, lim = self.s['frame_step'], self.s['limit']; cnt, sav, idx = 0, 0, 0
            fallos = 0
            last_emit = 0.0; last_pct = -1
            try:
                while self.running:
                    if lim and sav >= lim: break
                    if idx % step == 0:
                        ret, f = c.read()
                        if not ret: break
                        fn = f"{base}_{idx:06d}.{self.s['format']}"; fp = os.path.join(out, fn)
                        if self.save(self.resize(f), fp): sav += 1
                        else: fallos += 1
                    else:
                        if not c.grab(): break
                    idx += 1; cnt += 1
                    now = time.monotonic()
                    if now - last_emit >= 0.1:
                        last_emit = now
                        if tot > 0:
                            pct = min(100, int(cnt/tot*100))
                            if pct != last_pct: self.progress.emit(pct); last_pct = pct
                        self.log.emit(f"Guardados: {sav}  (fotograma {idx})")
            finally:
                c.release()
            self.progress.emit(100)
            msg = f"{'Fin' if self.running else 'Detenido'}. {sav} frames extraídos."
            if fallos: msg += f" ⚠ {fallos} no se pudieron guardar (revisa la carpeta de destino)."
            self.op_finished.emit(msg)
        except Exception as e:
            logging.error(f"Frames: {traceback.format_exc()}")
            self.error.emit(str(e))
    def resize(self, f):
        h, w = f.shape[:2]; tw, th = self.s['width'], self.s['height']
        if self.s['maintain_aspect']:
            r = w/h; tr = tw/th
            if r > tr: nw = tw; nh = int(nw/r)
            else: nh = th; nw = int(nh*r)
        else: nw, nh = tw, th
        nw, nh = max(1, nw), max(1, nh)
        if (nw, nh) == (w, h): return f
        return cv2.resize(f, (nw, nh), interpolation=cv2.INTER_AREA)
    def save(self, f, p):
        q = self.s['quality']
        if self.s['format'] == 'jpg': return imwrite_unicode(p, f, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        else: return imwrite_unicode(p, f)
    def stop(self): self.running = False

class FramesDialog(QDialog):
    def __init__(self, parent, video_path):
        super().__init__(None); self.setWindowTitle("Extractor de Frames y Hoja de Contacto"); self.resize(520, 650); self.path = video_path
        self.setStyleSheet(get_active_stylesheet())
        self.vw, self.vh = 1920, 1080
        try:
            c = cv2.VideoCapture(self.path); 
            if c.isOpened(): self.vw, self.vh = int(c.get(3)) or 1920, int(c.get(4)) or 1080
            c.release()
        except Exception: pass
        l = QVBoxLayout(self); form = QFormLayout()
        desk = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
        self.out = QLineEdit(os.path.join(desk, "Frames")); b = QPushButton("..."); b.clicked.connect(self.browse)
        h = QHBoxLayout(); h.addWidget(self.out); h.addWidget(b); form.addRow("Carpeta:", h)
        self.lim = QSpinBox(); self.lim.setRange(0,9999); form.addRow("Límite:", self.lim)
        self.step = QSpinBox(); self.step.setRange(1,1000); self.step.setValue(1); form.addRow("Cada N:", self.step)
        self.sw = QSpinBox(); self.sw.setRange(1,9999); self.sw.setValue(self.vw)
        self.sh = QSpinBox(); self.sh.setRange(1,9999); self.sh.setValue(self.vh)
        d = QHBoxLayout(); d.addWidget(QLabel("W:")); d.addWidget(self.sw); d.addWidget(QLabel("H:")); d.addWidget(self.sh); form.addRow("Size:", d)
        self.asp = QCheckBox("Aspecto"); self.asp.setChecked(True); form.addRow("", self.asp)
        self.fmt = QComboBox(); self.fmt.addItems(["jpg","png"]); form.addRow("Fmt:", self.fmt)
        self.qual = QSpinBox(); self.qual.setRange(1,100); self.qual.setValue(95); form.addRow("Calidad:", self.qual)
        gb = QGroupBox("Config"); gb.setLayout(form); l.addWidget(gb)

        gb_cs = QGroupBox("Hoja de Contacto (Mosaico Resumen)")
        cs_lay = QHBoxLayout(gb_cs)
        cs_lay.addWidget(QLabel("Cuadrícula:"))
        self.combo_grid = QComboBox(); self.combo_grid.addItems(["3x3 (9 fotos)", "4x4 (16 fotos)", "5x5 (25 fotos)", "6x4 (24 fotos)"])
        self.combo_grid.setCurrentIndex(1)
        self.btn_mosaic = _role(QPushButton("🖼 Generar Hoja de Contacto"), "violet")
        self.btn_mosaic.clicked.connect(self.make_mosaic)
        cs_lay.addWidget(self.combo_grid); cs_lay.addWidget(self.btn_mosaic, 1)
        l.addWidget(gb_cs)

        self.pb = QProgressBar(); l.addWidget(self.pb); self.st = QLabel("Listo"); l.addWidget(self.st)
        hb = QHBoxLayout()
        self.b_st = QPushButton("Iniciar"); self.b_st.clicked.connect(self.start)
        self.b_sp = QPushButton("Cancelar"); self.b_sp.clicked.connect(self.stop_process); self.b_sp.setEnabled(False)
        self.b_cl = QPushButton("Cerrar"); self.b_cl.clicked.connect(self.close)
        _role(self.b_st, "primary"); _role(self.b_sp, "danger")
        hb.addWidget(self.b_st); hb.addWidget(self.b_sp); hb.addWidget(self.b_cl); l.addStretch(); l.addLayout(hb)
    def make_mosaic(self):
        out_dir = self.out.text().strip() or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        os.makedirs(out_dir, exist_ok=True)
        gtxt = self.combo_grid.currentText().split()[0]
        cols, rows = [int(x) for x in gtxt.split("x")]
        out_file = os.path.join(out_dir, f"Mosaico_{Path(self.path).stem}_{cols}x{rows}.jpg")
        self.st.setText("Generando hoja de contacto...")
        QApplication.processEvents()
        ok, res = generate_contact_sheet(self.path, out_file, rows=rows, cols=cols)
        if ok:
            self.st.setText(f"Hoja de contacto guardada: {out_file}")
            open_item_system(out_file)
        else:
            self.st.setText(f"Error: {res}")
            QMessageBox.warning(self, "Error", f"No se pudo crear el mosaico:\n{res}")
    def browse(self):
        d = QFileDialog.getExistingDirectory(self, "Dir", self.out.text())
        if d: self.out.setText(d)
    def start(self):
        s = {'output_folder': self.out.text(), 'limit': self.lim.value() or None, 'frame_step': self.step.value(),
             'width': self.sw.value(), 'height': self.sh.value(), 'maintain_aspect': self.asp.isChecked(),
             'format': self.fmt.currentText(), 'quality': self.qual.value()}
        self.b_st.setEnabled(False); self.b_sp.setEnabled(True)
        self.th = FrameExtractorThread(self.path, s)
        self.th.progress.connect(self.pb.setValue); self.th.log.connect(self.st.setText)
        self.th.op_finished.connect(self.on_process_finished)
        self.th.error.connect(lambda m: self.on_process_finished(f"Error: {m}"))
        self.th.start()
    def is_running(self):
        return getattr(self, 'th', None) is not None and self.th.isRunning()
    def stop_process(self):
        if self.is_running(): self.th.stop(); self.st.setText("Cancelando...")
    def on_process_finished(self, m):
        self.b_st.setEnabled(True); self.b_sp.setEnabled(False)
        self.st.setText(str(m))
        if self.isVisible(): QMessageBox.information(self, "Info", str(m))
    def closeEvent(self, event):
        if self.is_running():
            for sig in (self.th.op_finished, self.th.error):
                try: sig.disconnect()
                except Exception: pass
            self.th.stop(); self.th.wait(15000)
        event.accept()

# ───────────────── TV EN DIRECTO ─────────────────
# Cadenas fijas: RTVE, en abierto y sin registro (solo desde España). Enlaces oficiales comprobados; si alguno
# deja de funcionar se prueban los siguientes y, si hace falta, se descargan los actuales de la lista pública
# TDTChannels (tdtchannels.com). Las del resto del mundo están más abajo (TV DEL MUNDO).
LIVE_CHANNELS = {
    "La 1": ["https://rtvelivestream.rtve.es/rtvesec/la1/la1_main_dvr.m3u8"],
    "La 2": ["https://rtvelivestream.rtve.es/rtvesec/la2/la2_main_dvr.m3u8",
             "https://stream.ads.ottera.tv/playlist.m3u8?network_id=15618"],
    "24h":  ["https://rtvelivestream.rtve.es/rtvesec/24h/24h_main_dvr.m3u8",
             "https://ztnr.rtve.es/ztnr/1694255.m3u8",
             "https://stream.ads.ottera.tv/playlist.m3u8?network_id=15621"],
}
EXTRA_LIVE_CHANNELS = {
    "Teledeporte": ["https://rtvelivestream.rtve.es/rtvesec/tdp/tdp_main_dvr.m3u8",
                    "https://ztnr.rtve.es/ztnr/1712295.m3u8"],
    "Clan":        ["https://rtvelivestream.rtve.es/rtvesec/clan/clan_main_dvr.m3u8"],
}
CUSTOM_LIVE_CHANNELS = {}   # {nombre: [url_m3u8]} guardados por el usuario (se guardan al cerrar)
# Enlaces abiertos una sola vez (escritos, arrastrados o pasados al programa): NO se guardan al cerrar.
# Antes iban a CUSTOM_LIVE_CHANNELS y reaparecían como "canales personalizados" en cada arranque.
TEMP_LIVE_CHANNELS = {}
REC_TOOLTIP = "Grabar: la emisión en directo, o un fragmento del vídeo que estás viendo (pulsa al empezar y al terminar)"
TEMP_STREAM_NAMES = ("Stream Directo", "Directo Externo", "Stream Arrastrado")
TDTCHANNELS_URL = "https://www.tdtchannels.com/lists/tv.json"

def all_live_channels():
    """Cadenas que salen en los menús: las fijas y las guardadas por el usuario (no las miles del mundo)."""
    d = {}
    d.update(LIVE_CHANNELS)
    d.update(EXTRA_LIVE_CHANNELS)
    d.update(CUSTOM_LIVE_CHANNELS)
    return d

def channel_urls(name):
    """Enlaces de una cadena: temporal, personalizada, fija o del mundo (en ese orden de prioridad)."""
    if not name: return []
    for d in (TEMP_LIVE_CHANNELS, CUSTOM_LIVE_CHANNELS, EXTRA_LIVE_CHANNELS, LIVE_CHANNELS):
        if name in d: return list(d[name])
    return world_channel_urls(name)

def is_live_channel(name):
    return bool(channel_urls(name))

def is_rtve_channel(name):
    return (name in LIVE_CHANNELS or name in EXTRA_LIVE_CHANNELS) and name not in CUSTOM_LIVE_CHANNELS

def safe_file_part(name, maxlen=40):
    """Nombre de cadena apto para un nombre de archivo (las del mundo llevan emojis, '/', ':'...)."""
    return (re.sub(r'[^\w\-]+', '_', name or "").strip("_") or "Directo")[:maxlen]

_SSL_CTX = []
def ssl_context():
    """Certificados para HTTPS. En macOS el Python de python.org no usa los del sistema y todas las
    descargas fallarían con CERTIFICATE_VERIFY_FAILED: se usan los del paquete certifi si está."""
    if not _SSL_CTX:
        import ssl
        try:
            import certifi
            _SSL_CTX.append(ssl.create_default_context(cafile=certifi.where()))
        except Exception:
            _SSL_CTX.append(ssl.create_default_context())
    return _SSL_CTX[0]

def http_get_text(url, timeout=20):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "ReproduZtor"})
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as r:
        return r.read().decode("utf-8", errors="replace")

class _BgJob(QObject):
    """Entrega en el hilo de la interfaz el resultado de una tarea hecha en un hilo aparte."""
    done = pyqtSignal(object)
    def __init__(self, callback):
        super().__init__()
        self._cb = callback
        self.done.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
    def _deliver(self, res):
        _BG_JOBS.discard(self)
        try: self._cb(res)
        except Exception: logging.error(traceback.format_exc())
_BG_JOBS = set()

def run_in_background(fn, callback):
    """Ejecuta fn() en un hilo 'daemon' y llama a callback(resultado) en el hilo de la interfaz (None si falla).
    Al cerrar el programa no hace falta esperarlo: antes el cierre podía quedarse colgado hasta 16 s
    esperando a que terminase la descarga de la lista de canales."""
    job = _BgJob(callback); _BG_JOBS.add(job)
    def _work():
        try: res = fn()
        except Exception as e:
            logging.warning(f"Tarea en segundo plano: {e}"); res = None
        try: job.done.emit(res)
        except RuntimeError: pass   # el programa ya se está cerrando
    threading.Thread(target=_work, daemon=True).start()

# ───────────────── TV DEL MUNDO (lista pública iptv-org) ─────────────────
# iptv-org (github.com/iptv-org/iptv) recopila más de 12.000 emisiones en abierto de todo el mundo, sin
# canales para adultos. Se descargan su lista por países y la de categorías (~6 MB), se guardan en caché y
# se actualizan como mucho una vez al día. Se descartan las emisiones que piden cabeceras especiales
# (Referer/User-Agent: el motor de Qt no puede enviarlas) y las que no son HTTP (RTMP, DASH .mpd...).
WORLD_PREFIX = "🌍 "
WORLD_COUNTRY_URL = "https://iptv-org.github.io/iptv/index.country.m3u"
WORLD_CATEGORY_URL = "https://iptv-org.github.io/iptv/index.category.m3u"
WORLD_CACHE_FILE = os.path.join(os.path.expanduser("~"), ".reprozuctor_tv_mundo.json")
WORLD_MAX_AGE = 24 * 3600
WORLD = {"loaded": False, "ts": 0, "list": [], "busy": False, "waiting": []}
WORLD_CHANNELS = {}   # clave ("🌍 Nombre (calidad) · País") -> datos de la emisión
WORLD_FAVS = {}       # clave -> {"u": url, "n": nombre, "c": país}: se guardan y funcionan sin descargar la lista
WORLD_FAILED = set()  # claves que no han funcionado en esta sesión (se marcan en el buscador)

COUNTRY_ES = {
    "Afghanistan": "Afganistán", "Albania": "Albania", "Algeria": "Argelia", "Andorra": "Andorra", "Angola": "Angola",
    "Antigua and Barbuda": "Antigua y Barbuda", "Argentina": "Argentina", "Armenia": "Armenia", "Aruba": "Aruba",
    "Australia": "Australia", "Austria": "Austria", "Azerbaijan": "Azerbaiyán", "Bahamas": "Bahamas",
    "Bahrain": "Baréin", "Bangladesh": "Bangladés", "Barbados": "Barbados", "Belarus": "Bielorrusia",
    "Belgium": "Bélgica", "Belize": "Belice", "Benin": "Benín", "Bolivia": "Bolivia", "Bonaire": "Bonaire",
    "Bosnia and Herzegovina": "Bosnia y Herzegovina", "Brazil": "Brasil", "British Virgin Islands": "Islas Vírgenes Británicas",
    "Brunei": "Brunéi", "Bulgaria": "Bulgaria", "Burkina Faso": "Burkina Faso", "Burundi": "Burundi",
    "Cambodia": "Camboya", "Cameroon": "Camerún", "Canada": "Canadá", "Cape Verde": "Cabo Verde", "Chad": "Chad",
    "Chile": "Chile", "China": "China", "Colombia": "Colombia", "Comoros": "Comoras", "Costa Rica": "Costa Rica",
    "Croatia": "Croacia", "Cuba": "Cuba", "Curacao": "Curazao", "Cyprus": "Chipre", "Czech Republic": "Chequia",
    "Democratic Republic of the Congo": "R. D. del Congo", "Denmark": "Dinamarca", "Dominican Republic": "República Dominicana",
    "Ecuador": "Ecuador", "Egypt": "Egipto", "El Salvador": "El Salvador", "Equatorial Guinea": "Guinea Ecuatorial",
    "Eritrea": "Eritrea", "Estonia": "Estonia", "Ethiopia": "Etiopía", "Fiji": "Fiyi", "Finland": "Finlandia",
    "France": "Francia", "French Guiana": "Guayana Francesa", "French Polynesia": "Polinesia Francesa",
    "Gambia": "Gambia", "Georgia": "Georgia", "Germany": "Alemania", "Ghana": "Ghana", "Greece": "Grecia",
    "Guadeloupe": "Guadalupe", "Guam": "Guam", "Guatemala": "Guatemala", "Guernsey": "Guernsey", "Guinea": "Guinea",
    "Guyana": "Guyana", "Haiti": "Haití", "Honduras": "Honduras", "Hong Kong": "Hong Kong", "Hungary": "Hungría",
    "Iceland": "Islandia", "India": "India", "Indonesia": "Indonesia", "International": "Internacional",
    "Iran": "Irán", "Iraq": "Irak", "Ireland": "Irlanda", "Israel": "Israel", "Italy": "Italia",
    "Ivory Coast": "Costa de Marfil", "Jamaica": "Jamaica", "Japan": "Japón", "Jordan": "Jordania",
    "Kazakhstan": "Kazajistán", "Kenya": "Kenia", "Kosovo": "Kosovo", "Kuwait": "Kuwait", "Kyrgyzstan": "Kirguistán",
    "Laos": "Laos", "Latvia": "Letonia", "Lebanon": "Líbano", "Libya": "Libia", "Liechtenstein": "Liechtenstein",
    "Lithuania": "Lituania", "Luxembourg": "Luxemburgo", "Macao": "Macao", "Madagascar": "Madagascar",
    "Malaysia": "Malasia", "Maldives": "Maldivas", "Mali": "Malí", "Malta": "Malta", "Martinique": "Martinica",
    "Mauritania": "Mauritania", "Mauritius": "Mauricio", "Mexico": "México", "Moldova": "Moldavia", "Monaco": "Mónaco",
    "Mongolia": "Mongolia", "Montenegro": "Montenegro", "Morocco": "Marruecos", "Mozambique": "Mozambique",
    "Myanmar": "Myanmar", "Namibia": "Namibia", "Nepal": "Nepal", "Netherlands": "Países Bajos",
    "New Caledonia": "Nueva Caledonia", "New Zealand": "Nueva Zelanda", "Nicaragua": "Nicaragua", "Niger": "Níger",
    "Nigeria": "Nigeria", "North Korea": "Corea del Norte", "North Macedonia": "Macedonia del Norte", "Norway": "Noruega",
    "Oman": "Omán", "Pakistan": "Pakistán", "Palestine": "Palestina", "Panama": "Panamá",
    "Papua New Guinea": "Papúa Nueva Guinea", "Paraguay": "Paraguay", "Peru": "Perú", "Philippines": "Filipinas",
    "Poland": "Polonia", "Portugal": "Portugal", "Puerto Rico": "Puerto Rico", "Qatar": "Catar",
    "Republic of the Congo": "República del Congo", "Reunion": "Reunión", "Romania": "Rumanía", "Russia": "Rusia",
    "Rwanda": "Ruanda", "Saint Kitts and Nevis": "San Cristóbal y Nieves", "Saint Lucia": "Santa Lucía",
    "Saint Vincent and the Grenadines": "San Vicente y las Granadinas", "Samoa": "Samoa", "San Marino": "San Marino",
    "Saudi Arabia": "Arabia Saudí", "Senegal": "Senegal", "Serbia": "Serbia", "Sierra Leone": "Sierra Leona",
    "Singapore": "Singapur", "Sint Maarten": "San Martín", "Slovakia": "Eslovaquia", "Slovenia": "Eslovenia",
    "Somalia": "Somalia", "South Africa": "Sudáfrica", "South Korea": "Corea del Sur", "Spain": "España",
    "Sri Lanka": "Sri Lanka", "Sudan": "Sudán", "Suriname": "Surinam", "Sweden": "Suecia", "Switzerland": "Suiza",
    "Syria": "Siria", "Taiwan": "Taiwán", "Tajikistan": "Tayikistán", "Tanzania": "Tanzania", "Thailand": "Tailandia",
    "Togo": "Togo", "Trinidad and Tobago": "Trinidad y Tobago", "Tunisia": "Túnez", "Turkiye": "Turquía",
    "Turkmenistan": "Turkmenistán", "Uganda": "Uganda", "Ukraine": "Ucrania", "United Arab Emirates": "Emiratos Árabes Unidos",
    "United Kingdom": "Reino Unido", "United States": "Estados Unidos", "Uruguay": "Uruguay", "Uzbekistan": "Uzbekistán",
    "Vatican City": "Ciudad del Vaticano", "Venezuela": "Venezuela", "Vietnam": "Vietnam",
    "Western Sahara": "Sáhara Occidental", "Yemen": "Yemen", "Zimbabwe": "Zimbabue", "Undefined": "Sin país",
}
CATEGORY_ES = {
    "General": "Generalista", "News": "Noticias", "Entertainment": "Entretenimiento", "Religious": "Religión",
    "Music": "Música", "Movies": "Cine", "Sports": "Deportes", "Series": "Series", "Kids": "Infantil",
    "Documentary": "Documentales", "Education": "Educación", "Culture": "Cultura", "Comedy": "Comedia",
    "Legislative": "Parlamento", "Animation": "Animación", "Lifestyle": "Estilo de vida", "Outdoor": "Naturaleza",
    "Classic": "Clásicos", "Shop": "Teletienda", "Business": "Economía", "Travel": "Viajes", "Family": "Familia",
    "Cooking": "Cocina", "Public": "Pública", "Auto": "Motor", "Science": "Ciencia", "Weather": "El tiempo",
    "Relax": "Relax", "Interactive": "Interactiva",
}
def country_es(c): return COUNTRY_ES.get(c, c)
def category_es(c): return CATEGORY_ES.get(c, c)

_M3U_ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
_M3U_INFO_RE = re.compile(r'^#EXTINF:\s*-?\d+((?:\s+[\w-]+="[^"]*")*)\s*,(.*)$')

def parse_m3u(text):
    """[(atributos, título, url, pide_cabeceras)] de una lista .m3u."""
    out, cur, needs_headers = [], None, False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            m = _M3U_INFO_RE.match(line)
            cur = (dict(_M3U_ATTR_RE.findall(m.group(1))), m.group(2).strip()) if m else None
            needs_headers = False
        elif line.startswith("#EXTVLCOPT") or line.startswith("#KODIPROP"):
            needs_headers = True
        elif line and not line.startswith("#") and cur:
            out.append((cur[0], cur[1], line, needs_headers)); cur = None
    return out

def _split_title(title):
    """'Canal (1080p) [Not 24/7;Geo-blocked]' -> ('Canal', '1080p', geo, no_24h)."""
    labels = ""
    m = re.search(r'\s*\[([^\]]*)\]\s*$', title)
    if m: labels = m.group(1).lower(); title = title[:m.start()]
    q = ""
    m = re.search(r'\s*\((\d{3,4}[pi])\)\s*$', title)
    if m: q = m.group(1); title = title[:m.start()]
    return title.strip(), q, "geo" in labels, "24/7" in labels

def _playable_url(url):
    low = url.lower()
    return low.startswith(("http://", "https://")) and ".mpd" not in low

def fetch_world_list():
    """Descarga y procesa las listas de iptv-org (se ejecuta en un hilo aparte) y guarda la caché."""
    by_country = http_get_text(WORLD_COUNTRY_URL, timeout=40)
    try: by_category = http_get_text(WORLD_CATEGORY_URL, timeout=40)
    except Exception as e:
        logging.warning(f"TV del mundo: sin lista de categorías ({e})"); by_category = ""
    cats = {}
    for attrs, _t, url, _h in parse_m3u(by_category):
        g = attrs.get("group-title", "")
        if g and g != "Undefined" and g not in cats.setdefault(url, []): cats[url].append(g)
    entries = {}
    for attrs, title, url, needs_headers in parse_m3u(by_country):
        if needs_headers or not _playable_url(url): continue
        country = attrs.get("group-title") or "Undefined"
        e = entries.get(url)
        if e is not None:
            if country not in e["c"]: e["c"].append(country)
            continue
        name, q, geo, part = _split_title(title)
        if not name: continue
        entries[url] = {"n": name, "q": q, "c": [country], "k": cats.get(url, []), "u": url,
                        "g": geo, "p": part, "l": attrs.get("tvg-logo", "")}
    if len(entries) < 100:
        raise ValueError(f"lista sospechosamente corta ({len(entries)} emisiones)")
    data = {"ts": time.time(), "channels": list(entries.values())}
    atomic_json_dump(WORLD_CACHE_FILE, data)
    return data

def _world_key(e):
    q = f" ({e['q']})" if e.get("q") else ""
    return f"{WORLD_PREFIX}{e['n']}{q} · {country_es(e['c'][0])}"

def _install_world(data):
    """Pone en uso una lista ya procesada (desde la caché o recién descargada)."""
    chans = data.get("channels") if isinstance(data, dict) else None
    if not isinstance(chans, list): return False
    WORLD_CHANNELS.clear(); lst = []
    for e in chans:
        if not (isinstance(e, dict) and e.get("u") and e.get("n") and e.get("c")): continue
        key = base = _world_key(e); n = 2
        while key in WORLD_CHANNELS:
            key = f"{base} #{n}"; n += 1
        WORLD_CHANNELS[key] = e; lst.append(key)
    lst.sort(key=lambda k: WORLD_CHANNELS[k]["n"].casefold())
    WORLD["list"] = lst; WORLD["ts"] = float(data.get("ts", 0) or 0); WORLD["loaded"] = True
    for k, f in WORLD_FAVS.items():   # los favoritos se quedan con el enlace más reciente
        if k in WORLD_CHANNELS: f["u"] = WORLD_CHANNELS[k]["u"]
    return True

def ensure_world_loaded():
    """Carga la lista del mundo desde la caché del disco (solo la primera vez; no descarga nada)."""
    if WORLD["loaded"]: return bool(WORLD["list"])
    WORLD["loaded"] = True
    d = load_json_with_backup(WORLD_CACHE_FILE) if os.path.exists(WORLD_CACHE_FILE) else None
    if d: _install_world(d)
    return bool(WORLD["list"])

def world_is_stale():
    return not WORLD["list"] or (time.time() - WORLD["ts"]) > WORLD_MAX_AGE

def request_world_download(callback):
    """Descarga la lista del mundo (una sola descarga compartida). callback(ok) en el hilo de la interfaz."""
    WORLD["waiting"].append(callback)
    if WORLD["busy"]: return
    WORLD["busy"] = True
    def _done(data):
        WORLD["busy"] = False
        ok = bool(data) and _install_world(data)
        if not ok: logging.warning("TV del mundo: no se pudo descargar la lista de iptv-org")
        cbs, WORLD["waiting"] = WORLD["waiting"], []
        for cb in cbs:
            try: cb(ok)
            except Exception: logging.error(traceback.format_exc())
    run_in_background(fetch_world_list, _done)

def world_channel_urls(name):
    if not name or not name.startswith(WORLD_PREFIX): return []
    ensure_world_loaded()
    e = WORLD_CHANNELS.get(name)
    if e: return [e["u"]]
    f = WORLD_FAVS.get(name)
    return [f["u"]] if f and f.get("u") else []

def world_channel_info(name):
    return WORLD_CHANNELS.get(name) or WORLD_FAVS.get(name)

# ───────────────── WEBCAMS EN DIRECTO DE TODO EL MUNDO ─────────────────
# Las webcams que están emitiendo en directo en YouTube (playas, ciudades, volcanes, puertos, aeropuertos,
# estaciones de esquí…). Para un país o cualquier lugar escrito se hacen varias búsquedas a la vez («live webcam»,
# «live cam», «webcam en directo»… en inglés y en español) y se juntan todas las que estén EN DIRECTO, sin
# repetir. Al elegir una, yt-dlp saca su enlace HLS (lista con todas las calidades) y se ve como un canal de TV
# más (con reconexión, grabación, multivista…); se elige la mejor calidad hasta 1080p (720p en la multivista).
WEBCAM_PREFIX = "📷 "
WEBCAM_IDS = {}      # nombre de canal «📷 …» -> id del vídeo en directo
WEBCAM_FAVS = {}     # id -> {"t": título, "c": canal, "r": lugar}: se guardan al cerrar
WEBCAM_LIVE_FILTER = "EgJAAQ%253D%253D"   # filtro «En directo» de la búsqueda de YouTube
WEBCAM_LAST_ERROR = {"msg": ""}           # último error al abrir una webcam (para explicarlo en la ventana)
def webcam_error_hint(msg):
    """Explicación para el usuario de un error de YouTube."""
    m = (msg or "").lower()
    if "not a bot" in m or "sign in to confirm" in m or "429" in m:
        return "YouTube está frenando las peticiones desde tu conexión: espera unos minutos y vuelve a intentarlo"
    if "private" in m or "members" in m or "unavailable" in m or "removed" in m:
        return "esta webcam ya no está disponible"
    return "puede que haya dejado de emitir"
WEBCAM_EXTRA_ES = {
    "Faroe Islands": "Islas Feroe", "Gibraltar": "Gibraltar", "Greenland": "Groenlandia", "Cayman Islands": "Islas Caimán",
    "US Virgin Islands": "Islas Vírgenes de EE. UU.", "Grenada": "Granada (Caribe)", "Dominica": "Dominica",
    "Turks and Caicos": "Islas Turcas y Caicos", "Bermuda": "Bermudas", "Falkland Islands": "Islas Malvinas",
    "Bhutan": "Bután", "Timor-Leste": "Timor Oriental", "Liberia": "Liberia", "Gabon": "Gabón", "Botswana": "Botsuana",
    "Lesotho": "Lesoto", "Eswatini": "Esuatini", "Zambia": "Zambia", "Malawi": "Malaui", "Djibouti": "Yibuti",
    "Seychelles": "Seychelles", "Tonga": "Tonga", "Vanuatu": "Vanuatu", "Solomon Islands": "Islas Salomón",
    "Cook Islands": "Islas Cook", "Hawaii": "Hawái", "Antarctica": "Antártida", "Svalbard": "Svalbard",
}
WEBCAM_POPULAR = [
    ("Islas Canarias", "Canary Islands"), ("Islas Baleares", "Balearic Islands"), ("Madrid", "Madrid"),
    ("Barcelona", "Barcelona"), ("Sierra Nevada", "Sierra Nevada Spain"), ("Pirineos", "Pyrenees"),
    ("Los Alpes", "Alps"), ("París", "Paris"), ("Londres", "London"), ("Roma", "Rome"), ("Venecia", "Venice"),
    ("Ámsterdam", "Amsterdam"), ("Nueva York", "New York"), ("Las Vegas", "Las Vegas"), ("Miami", "Miami"),
    ("Tokio", "Tokyo"), ("Hawái", "Hawaii"), ("Islandia: volcanes", "Iceland volcano"),
    ("Auroras boreales", "northern lights"), ("Playas", "beach"), ("Puertos y barcos", "harbor ships"),
    ("Aeropuertos", "airport"), ("Trenes", "railway train"), ("Animales y naturaleza", "wildlife animals"),
    ("Estaciones de esquí", "ski resort"), ("Volcanes", "volcano"), ("Espacio (ISS)", "ISS earth from space"),
]
# Ciudades del mundo con webcams: (nombre en español, «búsqueda|otros nombres…», país). Se reconocen las
# webcams de la ciudad por su nombre COMPLETO (español y los otros nombres), no por el país de la búsqueda.
WEBCAM_CITIES = [
    # España
    ("Madrid", "Madrid", "España"), ("Barcelona", "Barcelona", "España"), ("Valencia", "Valencia Spain|Valencia", "España"),
    ("Sevilla", "Sevilla", "España"), ("Málaga", "Malaga|Málaga", "España"), ("Bilbao", "Bilbao", "España"),
    ("San Sebastián", "San Sebastian|Donostia|San Sebastián", "España"), ("Santander", "Santander", "España"),
    ("Gijón", "Gijon|Gijón", "España"), ("A Coruña", "A Coruna|Coruña|Coruna", "España"), ("Vigo", "Vigo", "España"),
    ("Santiago de Compostela", "Santiago de Compostela", "España"), ("Zaragoza", "Zaragoza", "España"),
    ("Granada", "Granada Spain|Granada", "España"), ("Córdoba", "Cordoba Spain|Cordoba", "España"), ("Cádiz", "Cadiz|Cádiz", "España"),
    ("Alicante", "Alicante", "España"), ("Benidorm", "Benidorm", "España"), ("Murcia", "Murcia", "España"),
    ("Palma de Mallorca", "Palma de Mallorca", "España"), ("Ibiza", "Ibiza", "España"),
    ("Las Palmas de Gran Canaria", "Las Palmas|Las Palmas", "España"), ("Santa Cruz de Tenerife", "Santa Cruz de Tenerife", "España"),
    ("Salamanca", "Salamanca", "España"), ("Toledo", "Toledo Spain|Toledo", "España"), ("Pamplona", "Pamplona", "España"),
    # Europa
    ("París", "Paris", "Francia"), ("Niza", "Nice France|Nice", "Francia"), ("Marsella", "Marseille", "Francia"),
    ("Lyon", "Lyon", "Francia"), ("Chamonix", "Chamonix", "Francia"), ("Londres", "London", "Reino Unido"),
    ("Edimburgo", "Edinburgh", "Reino Unido"), ("Dublín", "Dublin", "Irlanda"), ("Lisboa", "Lisbon|Lisboa", "Portugal"),
    ("Oporto", "Porto", "Portugal"), ("Roma", "Rome|Roma", "Italia"), ("Venecia", "Venice|Venezia", "Italia"),
    ("Florencia", "Florence|Firenze", "Italia"), ("Milán", "Milan|Milano", "Italia"), ("Nápoles", "Naples|Napoli", "Italia"),
    ("Berlín", "Berlin", "Alemania"), ("Múnich", "Munich|München", "Alemania"), ("Hamburgo", "Hamburg", "Alemania"),
    ("Ámsterdam", "Amsterdam", "Países Bajos"), ("Bruselas", "Brussels", "Bélgica"), ("Zúrich", "Zurich|Zürich", "Suiza"),
    ("Zermatt", "Zermatt", "Suiza"), ("Viena", "Vienna|Wien", "Austria"), ("Praga", "Prague|Praha", "Chequia"),
    ("Budapest", "Budapest", "Hungría"), ("Varsovia", "Warsaw", "Polonia"), ("Cracovia", "Krakow|Kraków|Cracovia", "Polonia"),
    ("Copenhague", "Copenhagen", "Dinamarca"), ("Estocolmo", "Stockholm", "Suecia"), ("Oslo", "Oslo", "Noruega"),
    ("Helsinki", "Helsinki", "Finlandia"), ("Reikiavik", "Reykjavik", "Islandia"), ("Atenas", "Athens", "Grecia"),
    ("Santorini", "Santorini", "Grecia"), ("Dubrovnik", "Dubrovnik", "Croacia"), ("Split", "Split Croatia|Split", "Croacia"),
    ("Estambul", "Istanbul", "Turquía"), ("Moscú", "Moscow", "Rusia"), ("Kiev", "Kyiv|Kiev", "Ucrania"),
    ("Mónaco", "Monaco", "Mónaco"), ("La Valeta", "Valletta Malta|Valletta", "Malta"),
    # América
    ("Nueva York", "New York", "Estados Unidos"), ("Los Ángeles", "Los Angeles", "Estados Unidos"),
    ("Las Vegas", "Las Vegas", "Estados Unidos"), ("Miami", "Miami", "Estados Unidos"), ("Chicago", "Chicago", "Estados Unidos"),
    ("San Francisco", "San Francisco", "Estados Unidos"), ("Washington", "Washington DC|Washington", "Estados Unidos"),
    ("Nueva Orleans", "New Orleans", "Estados Unidos"), ("Orlando", "Orlando", "Estados Unidos"),
    ("Key West", "Key West", "Estados Unidos"), ("Honolulu", "Honolulu|Waikiki", "Estados Unidos"),
    ("Toronto", "Toronto", "Canadá"), ("Vancouver", "Vancouver", "Canadá"), ("Niágara", "Niagara Falls|Niagara", "Canadá"),
    ("Ciudad de México", "Mexico City|Mexico City|CDMX", "México"), ("Cancún", "Cancun|Cancún", "México"), ("Playa del Carmen", "Playa del Carmen", "México"),
    ("La Habana", "Havana|La Habana|Habana", "Cuba"), ("Punta Cana", "Punta Cana", "República Dominicana"), ("San Juan", "San Juan Puerto Rico|San Juan", "Puerto Rico"),
    ("Panamá", "Panama City|Panama City|Ciudad de Panama", "Panamá"), ("Bogotá", "Bogota|Bogotá", "Colombia"), ("Cartagena de Indias", "Cartagena Colombia|Cartagena", "Colombia"),
    ("Medellín", "Medellin|Medellín", "Colombia"), ("Lima", "Lima Peru|Lima", "Perú"), ("Cuzco", "Cusco|Cuzco", "Perú"), ("Quito", "Quito", "Ecuador"),
    ("Río de Janeiro", "Rio de Janeiro", "Brasil"), ("São Paulo", "Sao Paulo|São Paulo", "Brasil"), ("Buenos Aires", "Buenos Aires", "Argentina"),
    ("Mar del Plata", "Mar del Plata", "Argentina"), ("Bariloche", "Bariloche", "Argentina"), ("Santiago de Chile", "Santiago Chile|Santiago de Chile", "Chile"),
    ("Valparaíso", "Valparaiso|Valparaíso", "Chile"), ("Montevideo", "Montevideo", "Uruguay"), ("Punta del Este", "Punta del Este", "Uruguay"),
    # Asia y Oceanía
    ("Tokio", "Tokyo", "Japón"), ("Osaka", "Osaka", "Japón"), ("Kioto", "Kyoto", "Japón"), ("Sapporo", "Sapporo", "Japón"),
    ("Seúl", "Seoul", "Corea del Sur"), ("Pekín", "Beijing|Pekin|Peking", "China"), ("Shanghái", "Shanghai", "China"),
    ("Hong Kong", "Hong Kong", "Hong Kong"), ("Taipéi", "Taipei", "Taiwán"), ("Bangkok", "Bangkok", "Tailandia"),
    ("Phuket", "Phuket", "Tailandia"), ("Singapur", "Singapore", "Singapur"), ("Bali", "Bali", "Indonesia"),
    ("Hanói", "Hanoi", "Vietnam"), ("Manila", "Manila", "Filipinas"), ("Bombay", "Mumbai|Bombay", "India"), ("Delhi", "Delhi", "India"),
    ("Katmandú", "Kathmandu", "Nepal"), ("Dubái", "Dubai", "Emiratos Árabes Unidos"), ("Jerusalén", "Jerusalem", "Israel"),
    ("Tel Aviv", "Tel Aviv", "Israel"), ("La Meca", "Mecca|Makkah", "Arabia Saudí"), ("Sídney", "Sydney", "Australia"),
    ("Melbourne", "Melbourne", "Australia"), ("Gold Coast", "Gold Coast", "Australia"), ("Auckland", "Auckland", "Nueva Zelanda"),
    ("Queenstown", "Queenstown", "Nueva Zelanda"),
    # África
    ("El Cairo", "Cairo|El Cairo", "Egipto"), ("Marrakech", "Marrakech", "Marruecos"), ("Tánger", "Tangier|Tanger|Tánger", "Marruecos"),
    ("Ciudad del Cabo", "Cape Town|Ciudad del Cabo", "Sudáfrica"), ("Nairobi", "Nairobi", "Kenia"), ("Zanzíbar", "Zanzibar", "Tanzania"),
]

WEBCAM_CITIES += [
    # más de España
    ("Tarragona", "Tarragona", "España"), ("Salou", "Salou", "España"), ("Girona", "Girona", "España"),
    ("Lleida", "Lleida", "España"), ("Castellón", "Castellon|Castellón", "España"), ("Marbella", "Marbella", "España"),
    ("Torremolinos", "Torremolinos", "España"), ("Almería", "Almeria|Almería", "España"), ("Huelva", "Huelva", "España"),
    ("Jerez", "Jerez de la Frontera|Jerez", "España"), ("Oviedo", "Oviedo", "España"), ("León", "Leon Spain|León", "España"),
    ("Burgos", "Burgos", "España"), ("Valladolid", "Valladolid", "España"), ("Cáceres", "Caceres|Cáceres", "España"),
    ("Badajoz", "Badajoz", "España"), ("Logroño", "Logroño|Logrono", "España"), ("Vitoria", "Vitoria Gasteiz|Vitoria", "España"),
    ("Segovia", "Segovia", "España"), ("Ávila", "Avila Spain|Ávila", "España"), ("Cuenca", "Cuenca Spain|Cuenca", "España"),
    ("Mahón (Menorca)", "Menorca|Mahon|Mahón", "España"), ("Arrecife (Lanzarote)", "Lanzarote|Arrecife", "España"),
    ("Fuerteventura", "Fuerteventura", "España"), ("Santa Cruz de La Palma", "La Palma Canarias|La Palma", "España"),
    ("Puerto de la Cruz", "Puerto de la Cruz", "España"), ("Sierra Nevada", "Sierra Nevada Granada|Sierra Nevada", "España"),
    ("Baqueira", "Baqueira Beret|Baqueira", "España"), ("Formigal", "Formigal", "España"), ("Ceuta", "Ceuta", "España"),
    ("Melilla", "Melilla", "España"),
    # más de Europa
    ("Burdeos", "Bordeaux|Burdeos", "Francia"), ("Estrasburgo", "Strasbourg|Estrasburgo", "Francia"),
    ("Cannes", "Cannes", "Francia"), ("Biarritz", "Biarritz", "Francia"), ("Mont Saint-Michel", "Mont Saint Michel", "Francia"),
    ("Mánchester", "Manchester", "Reino Unido"), ("Liverpool", "Liverpool", "Reino Unido"), ("Brighton", "Brighton", "Reino Unido"),
    ("Galway", "Galway", "Irlanda"), ("Funchal (Madeira)", "Madeira|Funchal", "Portugal"),
    ("Albufeira (Algarve)", "Algarve|Albufeira", "Portugal"), ("Turín", "Turin Torino|Turin|Torino", "Italia"),
    ("Bolonia", "Bologna|Bolonia", "Italia"), ("Cinque Terre", "Cinque Terre", "Italia"), ("Lago de Como", "Lake Como|Como", "Italia"),
    ("Sorrento", "Sorrento", "Italia"), ("Palermo", "Palermo", "Italia"), ("Catania", "Catania|Etna", "Italia"),
    ("Colonia", "Cologne Köln|Cologne|Köln", "Alemania"), ("Fráncfort", "Frankfurt", "Alemania"), ("Dresde", "Dresden", "Alemania"),
    ("Róterdam", "Rotterdam", "Países Bajos"), ("Brujas", "Bruges Brugge|Bruges|Brugge", "Bélgica"),
    ("Ginebra", "Geneva Genève|Geneva|Genève", "Suiza"), ("Lucerna", "Lucerne Luzern|Lucerne|Luzern", "Suiza"),
    ("Interlaken", "Interlaken", "Suiza"), ("Salzburgo", "Salzburg", "Austria"), ("Innsbruck", "Innsbruck", "Austria"),
    ("Zagreb", "Zagreb", "Croacia"), ("Liubliana", "Ljubljana", "Eslovenia"), ("Bled", "Bled", "Eslovenia"),
    ("Belgrado", "Belgrade Beograd|Belgrade|Beograd", "Serbia"), ("Bucarest", "Bucharest|Bucuresti", "Rumanía"),
    ("Sofía", "Sofia Bulgaria|Sofia", "Bulgaria"), ("Salónica", "Thessaloniki", "Grecia"), ("Mykonos", "Mykonos", "Grecia"),
    ("Bergen", "Bergen Norway|Bergen", "Noruega"), ("Tromsø", "Tromso|Tromsø", "Noruega"), ("Gotemburgo", "Gothenburg Göteborg|Gothenburg|Göteborg", "Suecia"),
    ("Rovaniemi", "Rovaniemi", "Finlandia"), ("Tallin", "Tallinn", "Estonia"), ("Riga", "Riga Latvia|Riga", "Letonia"),
    ("Vilna", "Vilnius", "Lituania"), ("Gdansk", "Gdansk|Gdańsk", "Polonia"), ("Antalya", "Antalya", "Turquía"),
    ("Bodrum", "Bodrum", "Turquía"), ("San Petersburgo", "Saint Petersburg|St Petersburg|Petersburg", "Rusia"),
    # más de América
    ("Boston", "Boston", "Estados Unidos"), ("Seattle", "Seattle", "Estados Unidos"), ("San Diego", "San Diego", "Estados Unidos"),
    ("Denver", "Denver", "Estados Unidos"), ("Nashville", "Nashville", "Estados Unidos"), ("Atlanta", "Atlanta", "Estados Unidos"),
    ("Myrtle Beach", "Myrtle Beach", "Estados Unidos"), ("Clearwater", "Clearwater Beach|Clearwater", "Estados Unidos"),
    ("Daytona Beach", "Daytona Beach|Daytona", "Estados Unidos"), ("Anchorage", "Anchorage Alaska|Anchorage", "Estados Unidos"),
    ("Yellowstone", "Yellowstone", "Estados Unidos"), ("Montreal", "Montreal|Montréal", "Canadá"), ("Quebec", "Quebec City|Québec|Quebec", "Canadá"),
    ("Banff", "Banff", "Canadá"), ("Ottawa", "Ottawa", "Canadá"), ("Guadalajara (México)", "Guadalajara Jalisco|Guadalajara", "México"),
    ("Puerto Vallarta", "Puerto Vallarta", "México"), ("Tulum", "Tulum", "México"), ("Acapulco", "Acapulco", "México"),
    ("Cabo San Lucas", "Cabo San Lucas|Los Cabos", "México"), ("Florianópolis", "Florianopolis|Florianópolis", "Brasil"),
    ("Salvador de Bahía", "Salvador Bahia|Salvador", "Brasil"), ("Balneário Camboriú", "Balneario Camboriu|Camboriú|Camboriu", "Brasil"),
    ("Fortaleza", "Fortaleza", "Brasil"), ("Córdoba (Argentina)", "Cordoba Argentina|Córdoba", "Argentina"),
    ("Mendoza", "Mendoza", "Argentina"), ("Ushuaia", "Ushuaia", "Argentina"), ("Viña del Mar", "Viña del Mar|Vina del Mar", "Chile"),
    ("Arequipa", "Arequipa", "Perú"), ("Santa Marta", "Santa Marta Colombia|Santa Marta", "Colombia"), ("Cali", "Cali Colombia|Cali", "Colombia"),
    ("Caracas", "Caracas", "Venezuela"), ("San José (Costa Rica)", "San Jose Costa Rica|Costa Rica", "Costa Rica"),
    ("Antigua Guatemala", "Antigua Guatemala", "Guatemala"),
    # más de Asia, Oceanía y África
    ("Hiroshima", "Hiroshima", "Japón"), ("Fukuoka", "Fukuoka", "Japón"), ("Nagoya", "Nagoya", "Japón"), ("Yokohama", "Yokohama", "Japón"),
    ("Naha (Okinawa)", "Okinawa|Naha", "Japón"), ("Busan", "Busan", "Corea del Sur"), ("Shenzhen", "Shenzhen", "China"),
    ("Chengdú", "Chengdu", "China"), ("Pattaya", "Pattaya", "Tailandia"), ("Chiang Mai", "Chiang Mai", "Tailandia"),
    ("Ho Chi Minh", "Ho Chi Minh Saigon|Ho Chi Minh|Saigon", "Vietnam"), ("Da Nang", "Da Nang", "Vietnam"),
    ("Kuala Lumpur", "Kuala Lumpur", "Malasia"), ("Yakarta", "Jakarta", "Indonesia"), ("Cebú", "Cebu", "Filipinas"),
    ("Goa", "Goa India|Goa", "India"), ("Malé", "Male Maldives|Maldives", "Maldivas"), ("Abu Dabi", "Abu Dhabi", "Emiratos Árabes Unidos"),
    ("Doha", "Doha", "Catar"), ("Petra", "Petra Jordan|Petra", "Jordania"), ("Brisbane", "Brisbane", "Australia"),
    ("Perth", "Perth", "Australia"), ("Byron Bay", "Byron Bay", "Australia"), ("Cairns", "Cairns", "Australia"),
    ("Wellington", "Wellington", "Nueva Zelanda"), ("Hurghada", "Hurghada", "Egipto"), ("Sharm el-Sheij", "Sharm el Sheikh", "Egipto"),
    ("Casablanca", "Casablanca", "Marruecos"), ("Agadir", "Agadir", "Marruecos"), ("Mombasa", "Mombasa", "Kenia"),
    ("Durban", "Durban", "Sudáfrica"), ("Etosha", "Etosha Namibia|Etosha|Okaukuejo", "Namibia"),
]

WEBCAM_WORLD = [
    ("Europa", "Spain Portugal France Italy Germany|United Kingdom|Ireland Netherlands Belgium Luxembourg Switzerland "
               "Austria Liechtenstein Monaco Andorra|San Marino|Vatican City|Malta Greece Cyprus Croatia Slovenia "
               "Bosnia and Herzegovina|Serbia Montenegro Kosovo|North Macedonia|Albania Bulgaria Romania Moldova Hungary "
               "Slovakia|Czech Republic|Poland Lithuania Latvia Estonia Finland Sweden Norway Denmark Iceland "
               "Faroe Islands|Svalbard|Belarus Ukraine Russia Turkiye Georgia Armenia Azerbaijan Gibraltar"),
    ("Norteamérica y Centroamérica", "United States|Canada Mexico Greenland Guatemala Belize Honduras "
               "El Salvador|Nicaragua|Costa Rica|Panama"),
    ("Caribe", "Cuba Jamaica Haiti|Dominican Republic|Puerto Rico|Bahamas Barbados Aruba Curacao Bonaire|Sint Maarten|"
               "Antigua and Barbuda|Saint Kitts and Nevis|Saint Lucia|Saint Vincent and the Grenadines|"
               "Trinidad and Tobago|Guadeloupe Martinique|British Virgin Islands|US Virgin Islands|Cayman Islands|"
               "Grenada Dominica|Turks and Caicos|Bermuda"),
    ("Sudamérica", "Argentina Bolivia Brazil Chile Colombia Ecuador Guyana Paraguay Peru Suriname Uruguay Venezuela "
               "French Guiana|Falkland Islands"),
    ("Asia", "China Japan|South Korea|North Korea|Taiwan|Hong Kong|Macao Mongolia Vietnam Thailand Cambodia Laos "
               "Myanmar Malaysia Singapore Indonesia Philippines Brunei India Pakistan Bangladesh Nepal Bhutan "
               "Sri Lanka|Maldives Afghanistan Kazakhstan Uzbekistan Kyrgyzstan Tajikistan Turkmenistan Iran Iraq "
               "Syria Lebanon Israel Palestine Jordan|Saudi Arabia|Yemen Oman|United Arab Emirates|Qatar Bahrain "
               "Kuwait Timor-Leste"),
    ("África", "Morocco Algeria Tunisia Libya Egypt Sudan|Western Sahara|Mauritania Senegal Gambia Mali "
               "Burkina Faso|Niger Nigeria Ghana|Ivory Coast|Guinea|Sierra Leone|Liberia Togo Benin Cameroon Chad "
               "Equatorial Guinea|Gabon|Republic of the Congo|Democratic Republic of the Congo|Angola Namibia "
               "Botswana|South Africa|Lesotho Eswatini Zimbabwe Zambia Mozambique Malawi Tanzania Kenya Uganda Rwanda "
               "Burundi Ethiopia Eritrea Somalia Djibouti Madagascar Mauritius Reunion Seychelles Comoros|Cape Verde"),
    ("Oceanía", "Australia|New Zealand|Fiji|Papua New Guinea|Samoa Tonga Vanuatu|Solomon Islands|New Caledonia|"
               "French Polynesia|Guam Hawaii|Cook Islands"),
    ("Antártida", "Antarctica"),
]

def webcam_regions(group):
    """[(nombre en español, nombre en inglés)] de un grupo de WEBCAM_WORLD, ordenados por el nombre en español."""
    spec = dict(WEBCAM_WORLD).get(group, "")
    names = []
    for chunk in spec.split("|"):
        chunk = chunk.strip()
        if not chunk: continue
        # «A B C» son países de una palabra; un trozo con varias palabras que es un país conocido va entero
        if chunk in COUNTRY_ES or chunk in WEBCAM_EXTRA_ES: names.append(chunk); continue
        words = chunk.split(" ")
        i = 0
        while i < len(words):
            for j in range(len(words), i, -1):      # el nombre más largo que sea un país conocido
                cand = " ".join(words[i:j])
                if cand in COUNTRY_ES or cand in WEBCAM_EXTRA_ES or j == i + 1:
                    names.append(cand); i = j; break
    out = [(COUNTRY_ES.get(n) or WEBCAM_EXTRA_ES.get(n) or n, n) for n in names]
    return sorted(out, key=lambda p: _fold(p[0]))

# Zonas de algunas regiones: se busca también en cada una (muchas webcams se titulan por la isla o la ciudad)
WEBCAM_SUBPLACES = {
    "Canary Islands": ["Tenerife", "Gran Canaria", "Lanzarote", "Fuerteventura", "La Palma", "La Gomera", "El Hierro"],
    "Balearic Islands": ["Mallorca", "Menorca", "Ibiza", "Formentera"],
    "Alps": ["Zermatt", "Chamonix", "Tirol", "Dolomiti", "Jungfrau"],
    "Pyrenees": ["Andorra", "Baqueira", "Formigal", "Pirineo"],
    "Hawaii": ["Oahu", "Maui", "Waikiki", "Kilauea"],
    "Spain": ["Madrid", "Barcelona", "Valencia", "Sevilla", "Málaga", "Mallorca", "Tenerife", "Benidorm", "Bilbao"],
    "Italy": ["Venezia", "Roma", "Napoli", "Firenze", "Sicilia", "Etna", "Dolomiti"],
    "France": ["Paris", "Nice", "Marseille", "Chamonix", "Bretagne"],
    "United States": ["New York", "Florida", "California", "Las Vegas", "Hawaii", "Alaska", "Yellowstone"],
    "Japan": ["Tokyo", "Osaka", "Kyoto", "Shibuya", "Hokkaido", "Okinawa", "Fuji"],
}
# Nombre del país en su idioma y su escritura: para reconocer las webcams que no lo nombran en inglés ni en español
WEBCAM_NATIVE = {
    "Germany": ["Deutschland"], "Netherlands": ["Nederland", "Holland"], "Austria": ["Österreich"],
    "Switzerland": ["Schweiz", "Suisse", "Svizzera"], "Norway": ["Norge"], "Sweden": ["Sverige"], "Denmark": ["Danmark"],
    "Finland": ["Suomi"], "Poland": ["Polska"], "Czech Republic": ["Česko", "Czechia"], "Hungary": ["Magyarország"],
    "Croatia": ["Hrvatska"], "Greece": ["Ελλάδα", "Hellas"], "Turkiye": ["Türkiye", "Turkey"], "Brazil": ["Brasil"],
    "Japan": ["日本"], "China": ["中国"], "South Korea": ["한국", "Korea"], "Russia": ["Россия"], "Ukraine": ["Україна"],
    "Iceland": ["Ísland"], "Slovenia": ["Slovenija"], "Slovakia": ["Slovensko"], "Romania": ["România"],
    "Thailand": ["ประเทศไทย"], "Taiwan": ["台灣", "台湾"], "Mexico": ["México"], "Spain": ["España"],
    "United Kingdom": ["England", "Scotland", "Wales", "UK"], "United States": ["USA"],
}
WEBCAM_SCRIPT = {"Japan": r"[぀-ヿ]", "South Korea": r"[가-힯]", "Thailand": r"[฀-๿]",
                 "Greece": r"[Ͱ-Ͽ]", "Israel": r"[֐-׿]"}

def webcam_queries(place_es, place_en):
    """Búsquedas para un lugar (cada una da como mucho unas 100 emisiones en directo: se juntan varias)."""
    qs = [f"{place_en} live webcam", f"{place_en} live cam", f"{place_en} webcam 24/7", f"{place_en} live camera",
          f"live cam {place_en} 4k", f"webcam {place_es} en directo", f"{place_es} cámara en vivo", f"{place_es} webcam"]
    for sub in WEBCAM_SUBPLACES.get(place_en, []):
        qs += [f"{sub} live webcam", f"webcam {sub} en directo"]
    out = []
    for q in qs:
        if q.lower() not in (x.lower() for x in out): out.append(q)
    return out

def _ytdlp_exe_json(args, timeout=90):
    """Plan B si la biblioteca yt-dlp incluida falla (YouTube cambia a menudo): el yt-dlp instalado en el equipo,
    que se puede actualizar aparte con «yt-dlp -U». Devuelve el JSON que da, o None."""
    exe = shutil.which("yt-dlp")
    if not exe: return None
    try:
        r = subprocess.run([exe, "-J", "--no-warnings", *args], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=timeout, creationflags=_NO_WINDOW)
        return json.loads(r.stdout.decode("utf-8", "replace")) if r.returncode == 0 and r.stdout else None
    except Exception as e:
        logging.warning(f"yt-dlp del equipo: {e}")
        return None

# Las búsquedas también devuelven otros directos (noticias, música, misas, partidos…): se quitan los que
# claramente lo son, SALVO que el título diga que es una cámara («Live Cams … Relaxing Music» sí es una webcam).
# No se exige la palabra «cam»: muchas webcams reales no la llevan («Venice Live – Grand Canal», «Panda 24/7»…).
_CAM_RE = re.compile(r"cam\b|cams\b|webcam|kamera|c[áa]mara|c[âa]mera|telecamera|ライブカメラ|カメラ|live ?view|"
                     r"panoram|vista en (directo|vivo)|skyline|street ?view|feeder|aerial|drone|airport|aeropuerto|"
                     r"空港|交差点|道路状況|\bport\b|puerto|harbou?r|beach|playa|\bski\b|volcan", re.I)
_NOT_CAM_RE = re.compile(
    r"\bnews\b|noticias|notizie|nachrichten|nouvelles|actualidad|euronews|jazeera|nhk world|\bcnn\b|sky news|"
    r"\bdw\b|rtve|telemadrid|televisi[oó]n|\btvg\b|\betb\d?\b|\bqvc\b|shop today|"
    r"\bradio\b|lo-?fi|\bbeats\b|deep house|playlist|\bdj\b|\bmusic\b|m[úu]sica\b|musica\b|\bsongs?\b|\bhits?\b|jazz|"
    r"adoration|adoraci[oó]n|adorazione|adoracja|\bmisa\b|\bmass\b|rosario|rosary|sanctuaire|vatican media|ewtn|"
    r"\bvs\.?\b|live score|commentary|gameplay|cartoon|tom and jerry|asmr|white noise|deep sleep|meditation|"
    r"seismo|earthquake monitor|s[ií]smic|monitor s[ií]smico", re.I)
def _is_probably_webcam(cam):
    txt = f"{cam['t']} {cam.get('c', '')}"
    return bool(_CAM_RE.search(txt)) or not _NOT_CAM_RE.search(txt)

def _yt_search_live(query):
    """Webcams en directo que da una búsqueda: [{"id", "t" (título), "c" (canal), "v" (espectadores)}]."""
    import urllib.parse
    url = (f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
           f"&sp={WEBCAM_LIVE_FILTER}")
    entries = None
    try:
        import yt_dlp
        opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True,
                "playlistend": 300, "socket_timeout": 20}
        with yt_dlp.YoutubeDL(opts) as y:
            entries = list((y.extract_info(url, download=False, process=False) or {}).get("entries") or [])
    except Exception as e:
        logging.warning(f"Búsqueda de webcams con yt-dlp ({query}): {e}")
        data = _ytdlp_exe_json(["--flat-playlist", "--playlist-end", "300", url])
        entries = (data or {}).get("entries") or []
    out = []
    for e in entries:
        if not e or not e.get("id") or e.get("live_status") != "is_live": continue
        cam = {"id": e["id"], "t": re.sub(r"\s+", " ", e.get("title") or "").strip() or e["id"],
               "c": e.get("channel") or e.get("uploader") or "", "v": int(e.get("concurrent_view_count") or 0),
               "d": (e.get("description") or "")[:400]}
        if _is_probably_webcam(cam): out.append(cam)
    return out

def resolve_webcam(video_id):
    """Enlace HLS de una webcam en directo (la lista con todas sus calidades). None si ya no emite o falla."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    info = None
    try:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 20}) as y:
            info = y.extract_info(url, download=False)
    except Exception as e:
        logging.warning(f"Webcam {video_id} con yt-dlp: {e}")
        WEBCAM_LAST_ERROR["msg"] = str(e)
        info = _ytdlp_exe_json([url])
    if not info: return None
    WEBCAM_LAST_ERROR["msg"] = ""
    for f in info.get("formats") or []:
        if f.get("manifest_url") and "m3u8" in (f.get("protocol") or ""):
            return f["manifest_url"]
    u = info.get("manifest_url") or info.get("url")
    return u if u and u.startswith("http") else None

_PLACE_STOP = {"islas", "isla", "island", "islands", "the", "del", "las", "los", "and", "der", "die", "des", "live",
               "webcam", "webcams", "beach", "playa", "playas", "harbor", "airport", "aeropuertos", "puertos",
               "barcos", "ships", "railway", "train", "trenes", "animals", "animales", "naturaleza", "wildlife",
               "estaciones", "esqui", "resort", "volcanes", "volcano", "espacio", "earth", "from", "space", "lights",
               "northern", "auroras", "boreales"}
def webcam_place_tokens(place_es, place_en):
    """Palabras (sin tildes, en minúsculas; las largas recortadas a 6 letras para que «Canarias» reconozca
    «Gran Canaria» y «Tenerife» a «Teneriffa») y escrituras con las que reconocer que una webcam es de ese lugar."""
    toks = set()
    extra = WEBCAM_SUBPLACES.get(place_en, []) + WEBCAM_NATIVE.get(place_en, [])
    for txt in extra:   # zonas y nombres propios de varias palabras, enteros («gran canaria», no «gran»)
        f = " ".join(w for w in re.split(r"[^\w]+", _fold(txt)) if w)
        if " " in f: toks.add(" " + f + " ")
    for txt in [place_es, place_en] + [x for x in extra if " " not in x.strip()]:
        for wd in re.split(r"[^\w]+", _fold(txt or "")):
            if (len(wd) >= 4 or not wd.isascii()) and wd not in _PLACE_STOP: toks.add(wd[:6] if wd.isascii() else wd)
            elif wd == "uk" or wd == "usa": toks.add(" " + wd + " ")
    if place_en in WEBCAM_SCRIPT: toks.add(re.compile(WEBCAM_SCRIPT[place_en]))
    return toks

def webcam_city(es, aliases):
    """(búsqueda, palabras para reconocerla) de una ciudad de WEBCAM_CITIES: nombres completos, no sueltos."""
    names = [a for a in aliases.split("|") if a.strip()]
    query = names[0]
    otros = names[1:] or names
    toks = {" " + " ".join(w for w in re.split(r"[^\w]+", _fold(n)) if w) + " " for n in [es] + otros}
    return query, toks

# Estados y provincias que delatan el país de una webcam (para descartar, p. ej., las de «Zaragoza» de México)
_STATE_COUNTRY = {}
for _pais, _lista in (
    ("Estados Unidos", "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Hawaii|Idaho|"
                       "Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|"
                       "Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|"
                       "North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|"
                       "South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Wisconsin|Wyoming|USA|Las Vegas|Miami|"
                       "Los Angeles|San Diego|Chicago|Seattle|Fort Lauderdale"),
    ("México", "Chihuahua|Sonora|Jalisco|Quintana Roo|Yucatan|Yucatán|Sinaloa|Baja California|Nuevo Leon|Nuevo León|"
               "Coahuila|Tamaulipas|Veracruz|Oaxaca|Guerrero|Michoacan|Michoacán|Puebla|Queretaro|Querétaro|"
               "Guanajuato|Zacatecas|Durango|Nayarit|Tabasco|Chiapas|CDMX|Monterrey"),
    ("Canadá", "Ontario|Quebec|Québec|British Columbia|Alberta|Manitoba|Saskatchewan|Nova Scotia|New Brunswick"),
    ("Australia", "New South Wales|Queensland|Victoria Australia|Tasmania|Western Australia"),
    ("Japón", "Tokyo|Osaka|Kyoto|Shibuya|Shinjuku|Hokkaido|Okinawa"),
    ("Reino Unido", "England|Scotland|Wales|London"),
):
    for _n in _lista.split("|"): _STATE_COUNTRY[_n] = _pais
_AMBIGUOS = {"georgia", "jordan", "chad", "niger", "guinea", "turkey", "china", "victoria", "granada", "panama"}

def _country_index():
    """{nombre (sin tildes) -> país en español}: países en inglés y en español, en su idioma y estados."""
    idx = {}
    for en, es in list(COUNTRY_ES.items()) + list(WEBCAM_EXTRA_ES.items()):
        for n in (en, es): idx[n] = es
    for en, natives in WEBCAM_NATIVE.items():
        for n in natives: idx[n] = COUNTRY_ES.get(en, en)
    idx.update(_STATE_COUNTRY)
    out = {}
    for n, es in idx.items():
        f = " ".join(w for w in re.split(r"[^\w]+", _fold(n)) if w)
        if f and f not in _AMBIGUOS and f not in ("international", "internacional", "sin pais", "undefined"):
            out[" " + f + " "] = es
    return out
_COUNTRY_IDX = None

def webcam_countries(cam):
    """Países que nombra una webcam en su título o canal."""
    global _COUNTRY_IDX
    if _COUNTRY_IDX is None: _COUNTRY_IDX = _country_index()
    txt = " " + re.sub(r"[^\w]+", " ", _fold(f"{cam['t']} {cam.get('c', '')}")) + " "
    return {pais for n, pais in _COUNTRY_IDX.items() if n in txt}

def webcam_matches_place(cam, toks, country=None):
    """¿Es una webcam de ese lugar? Se mira el TÍTULO y el CANAL (no la descripción: las webcams «de recopilación»
    nombran ahí decenas de ciudades). Si se sabe el país del lugar y la webcam nombra otro país distinto, no vale."""
    txt = " " + _fold(f"{cam['t']} {cam.get('c', '')}") + " "
    txt_sp = re.sub(r"[^\w]+", " ", txt)
    if not any((t.search(txt) if hasattr(t, "search") else (t in txt or t in txt_sp)) for t in toks):
        return False
    if country:
        otros = webcam_countries(cam)
        if otros and country not in otros: return False
    return True

def webcam_channel_name(cam):
    """Nombre de canal («📷 título») para una webcam; distinto si dos webcams se llaman igual."""
    base = WEBCAM_PREFIX + (cam["t"][:70].strip() or cam["id"])
    name, k = base, 2
    while name in WEBCAM_IDS and WEBCAM_IDS[name] != cam["id"]:
        name = f"{base} ({k})"; k += 1
    return name

def pick_best_video_track(player, max_h=1080):
    """En una emisión con varias calidades (webcams) Qt empieza por la primera, que suele ser la peor (240p):
    se elige la mejor que no pase de max_h."""
    try:
        tracks = player.videoTracks()
        best, best_h = -1, 0
        for i, md in enumerate(tracks):
            r = md.value(QMediaMetaData.Key.Resolution)
            h = r.height() if r is not None else 0
            if best_h < h <= max_h: best, best_h = i, h
        if best >= 0 and best != player.activeVideoTrack():
            player.setActiveVideoTrack(best)
            logging.info(f"Webcam: calidad {best_h}p")
    except Exception as e:
        logging.warning(f"No se pudo elegir la calidad de la webcam: {e}")

class WebcamSearchThread(QThread):
    """Hace a la vez (4 en paralelo) las búsquedas de webcams en directo de un lugar y las va entregando."""
    found = pyqtSignal(list)         # webcams nuevas (sin repetir)
    progress = pyqtSignal(int, int)  # búsquedas terminadas, total
    done = pyqtSignal(int, str)      # total encontradas, error ("" si fue bien)
    def __init__(self, place_es, place_en, parent=None):
        super().__init__(parent)
        self.place_es, self.place_en = place_es, place_en; self.running = True
    def stop(self): self.running = False
    def run(self):
        import concurrent.futures as cf
        qs = webcam_queries(self.place_es, self.place_en)
        seen, errors, k = set(), [], 0
        ex = cf.ThreadPoolExecutor(max_workers=4)
        try:
            futs = [ex.submit(lambda q=q: _yt_search_live(q) if self.running else []) for q in qs]
            for f in cf.as_completed(futs):
                k += 1
                try: res = f.result()
                except Exception as e: errors.append(str(e)); res = []
                new = []
                for cam in res:
                    if cam["id"] not in seen: seen.add(cam["id"]); new.append(cam)
                if not self.running: break
                if new: self.found.emit(new)
                self.progress.emit(k, len(qs))
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        self.done.emit(len(seen), "" if (seen or not errors) else errors[0])

# Donaciones por PayPal a la cuenta del autor
DONATE_EMAIL = "artiet007@hotmail.com"
DONATE_URL = ("https://www.paypal.com/donate/?business=" + DONATE_EMAIL.replace("@", "%40")
              + "&item_name=ReproduZtor&currency_code=EUR")

class LiveRecorderThread(QThread):
    """Graba con FFmpeg, en segundo plano, una emisión en directo o un fragmento de un vídeo del disco, y
    no da la grabación por buena hasta comprobar que se puede reproducir.

    Directo: se graba en MPEG-TS (.ts), que se puede ver aunque FFmpeg se corte de golpe. Al parar se pasa
    a MP4 sin recomprimir (unos segundos) y, si no se puede, a MKV; si tampoco, se deja el .ts. Antes se
    grababa directamente en MP4: si FFmpeg tardaba más de 4 s en cerrar se le mataba y el archivo quedaba
    sin índice ('moov atom not found') y no se podía ver.
    Fragmento (clip=(inicio_ms, fin_ms)): se copia ese trozo sin recomprimir; si el resultado no se puede
    reproducir, se recomprime a H.264/AAC."""
    finished_rec = pyqtSignal(str, bool, str)   # (ruta_archivo, ok, mensaje)
    finalizing = pyqtSignal()                   # se ha parado de grabar y se está guardando el archivo final
    STOP_TIMEOUT = 20                           # segundos que se espera a que FFmpeg cierre al pulsar parar

    def __init__(self, stream_url, out_path, parent=None, clip=None):
        super().__init__(parent)
        self.stream_url = stream_url
        self.out_path = out_path                # ruta deseada (.mp4); la final puede ser .mkv o .ts
        self.clip = clip
        self._stop_flag = False
        self._proc = None

    def stop_recording(self):
        self._stop_flag = True
        p = self._proc
        if p is not None and p.poll() is None:
            try:
                p.stdin.write(b"q\n"); p.stdin.flush()
            except Exception:
                try: p.terminate()
                except Exception: pass

    # ── FFmpeg ──
    def _ffmpeg(self, args, stoppable=False, timeout=None):
        """Ejecuta FFmpeg. Devuelve (código, última línea de error). Si stoppable, se puede parar con
        stop_recording() (se le pide que termine con 'q' y, si no lo hace a tiempo, se le mata)."""
        cmd = [FFMPEG_EXE, "-hide_banner", "-nostats", "-loglevel", "error", "-y"] + args
        # los errores van a un archivo: con stderr=PIPE sin leer, si se llenaba el búfer (emisión con
        # cortes durante horas) FFmpeg se quedaba bloqueado y la grabación se congelaba
        log_fd, log_path = tempfile.mkstemp(prefix="rz_rec_", suffix=".log")
        err, rc = "", -1
        try:
            with os.fdopen(log_fd, "wb") as log:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                        stderr=log, creationflags=_NO_WINDOW)
                if stoppable: self._proc = proc
                t0 = time.monotonic()
                while proc.poll() is None:
                    if stoppable and self._stop_flag:
                        try:
                            proc.stdin.write(b"q\n"); proc.stdin.flush()
                        except Exception: pass
                        try:
                            proc.wait(timeout=self.STOP_TIMEOUT)
                        except subprocess.TimeoutExpired:
                            proc.kill(); proc.wait()
                        break
                    if timeout and time.monotonic() - t0 > timeout:
                        proc.kill(); proc.wait(); break
                    time.sleep(0.2)
                rc = proc.returncode if proc.returncode is not None else -1
            try:
                with open(log_path, "rb") as f:
                    lines = [l.strip() for l in f.read()[-3000:].decode("utf-8", "replace").splitlines() if l.strip()]
                err = lines[-1][:200] if lines else ""
            except Exception: pass
        finally:
            self._proc = None
            try: os.remove(log_path)
            except Exception: pass
        return rc, err

    def _playable(self, path):
        """True si el archivo tiene contenido y FFmpeg puede decodificar su principio y su final."""
        if not (os.path.isfile(path) and os.path.getsize(path) > 1024): return False
        rc, err = self._ffmpeg(["-i", path, "-map", "0:v:0?", "-map", "0:a:0?", "-t", "3", "-f", "null", "-"], timeout=60)
        if rc != 0:
            logging.warning(f"Grabación: {os.path.basename(path)} no se puede reproducir ({err})"); return False
        dur = probe_duration_ms(path)
        if dur and dur > 4000:
            rc, err = self._ffmpeg(["-ss", f"{max(0, dur / 1000 - 3):.3f}", "-i", path, "-map", "0:v:0?", "-map", "0:a:0?",
                                    "-f", "null", "-"], timeout=60)
            if rc != 0:
                logging.warning(f"Grabación: el final de {os.path.basename(path)} está dañado ({err})"); return False
        return True

    def _to_final(self, src_args, base, attempts):
        """Prueba a crear el archivo final con cada (extensión, argumentos) de attempts. Escribe en un temporal
        y solo lo pone con su nombre definitivo cuando se ha comprobado que se reproduce."""
        for ext, args in attempts:
            final = base + ext
            tmp = base + ".guardando" + ext
            remove_partial(tmp)
            fmt = {".mp4": "mp4", ".mkv": "matroska", ".ts": "mpegts"}[ext]
            rc, err = self._ffmpeg(src_args + args + ["-f", fmt, tmp], timeout=3600)
            if rc == 0 and self._playable(tmp):
                try:
                    os.replace(tmp, final); return final, ""
                except OSError as e:
                    err = str(e)
            logging.warning(f"Grabación: no se pudo guardar como {ext} ({err or 'archivo no válido'})")
            remove_partial(tmp)
        return None, "no se pudo crear un archivo que se reproduzca"

    # ── grabar ──
    TS_CODECS = {"h264", "hevc", "mpeg2video", "mpeg1video", "mpeg4", "vc1", "aac", "aac_latm", "ac3", "eac3",
                 "mp2", "mp3", "opus", "dts", "truehd", "pcm_bluray"}

    def _stream_codecs(self):
        """Códecs de vídeo y audio de la emisión (lo que FFmpeg grabaría). Conjunto vacío si no se sabe."""
        try:
            r = subprocess.run([FFMPEG_EXE, "-hide_banner", "-nostdin", "-i", self.stream_url], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20, creationflags=_NO_WINDOW)
            return set(re.findall(r"Stream #\S+.*?: (?:Video|Audio): (\w+)", r.stderr.decode("utf-8", "replace")))
        except Exception:
            return set()

    def _run_live(self):
        base = os.path.splitext(self.out_path)[0]
        ts = base + ".ts"
        codecs = self._stream_codecs()
        if self._stop_flag: return None, "se paró antes de recibir datos"
        if codecs and not codecs <= self.TS_CODECS:
            logging.info(f"Grabación: códecs {sorted(codecs)} no caben en MPEG-TS; se graba en MKV")
            rc, err = 1, "códec no admitido en MPEG-TS"
        else:
            rc, err = self._ffmpeg(["-i", self.stream_url, "-c", "copy", "-sn", "-dn", "-f", "mpegts", ts], stoppable=True)
        if not (os.path.isfile(ts) and os.path.getsize(ts) > 1024):
            remove_partial(ts)
            if self._stop_flag: return None, "se paró antes de recibir datos"
            # algún códec de la cadena no cabe en MPEG-TS: se graba en MKV
            logging.warning(f"Grabación en TS fallida ({err or 'sin datos'}); se graba en MKV")
            mkv_rec = base + ".grabando.mkv"
            rc, err = self._ffmpeg(["-i", self.stream_url, "-c", "copy", "-sn", "-dn", "-f", "matroska", mkv_rec], stoppable=True)
            if not (os.path.isfile(mkv_rec) and os.path.getsize(mkv_rec) > 1024):
                remove_partial(mkv_rec); return None, err or "la emisión no envió datos"
            self.finalizing.emit()
            final, err2 = self._to_final(["-i", mkv_rec], base, [(".mkv", ["-map", "0", "-c", "copy"])])
            if final: remove_partial(mkv_rec); return final, ""
            if self._playable(mkv_rec):
                os.replace(mkv_rec, base + ".mkv"); return base + ".mkv", ""
            remove_partial(mkv_rec); return None, err2
        self.finalizing.emit()
        final, err2 = self._to_final(["-fflags", "+genpts", "-i", ts], base, [
            (".mp4", ["-map", "0", "-c", "copy", "-sn", "-dn", "-movflags", "+faststart"]),
            (".mkv", ["-map", "0", "-c", "copy", "-sn", "-dn"]),
        ])
        if final:
            remove_partial(ts); return final, ""
        if self._playable(ts):   # el .ts se reproduce tal cual: mejor eso que nada
            return ts, ""
        remove_partial(ts); return None, err2 or err

    def _run_clip(self):
        base = os.path.splitext(self.out_path)[0]
        a, b = self.clip
        src = ["-ss", f"{a / 1000:.3f}", "-i", self.stream_url, "-t", f"{max(0.5, (b - a) / 1000):.3f}"]
        maps = ["-map", "0:v:0?", "-map", "0:a?", "-sn", "-dn"]
        self.finalizing.emit()
        return self._to_final(src, base, [
            (".mp4", maps + ["-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart"]),
            (".mkv", maps + ["-c", "copy", "-avoid_negative_ts", "make_zero"]),
            # último recurso: recomprimir (más lento, pero se ve en cualquier sitio)
            (".mp4", maps + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]),
        ])

    def run(self):
        if not FFMPEG_EXE:
            self.finished_rec.emit(self.out_path, False, "FFmpeg no encontrado"); return
        try:
            final, err = self._run_clip() if self.clip else self._run_live()
            if final: self.out_path = final
            self.finished_rec.emit(self.out_path, bool(final), "" if final else (err or "Archivo vacío o interrumpido"))
        except Exception as e:
            logging.error(f"Grabación: {traceback.format_exc()}")
            self.finished_rec.emit(self.out_path, False, str(e))

def fetch_tdt_updates():
    """Enlaces actuales de las cadenas fijas (RTVE) según TDTChannels. Se ejecuta en un hilo aparte."""
    found = {}
    known = set(LIVE_CHANNELS.keys()) | set(EXTRA_LIVE_CHANNELS.keys())
    data = json.loads(http_get_text(TDTCHANNELS_URL, timeout=15))
    for country in data.get("countries", []):
        for ambit in country.get("ambits", []):
            for ch in ambit.get("channels", []):
                name = ch.get("name", "")
                if name in known and name not in found:
                    urls = [o.get("url") for o in ch.get("options", [])
                            if o.get("format") == "m3u8" and str(o.get("url", "")).startswith("https://")]
                    if urls: found[name] = urls
    return found

class ResumeBanner(QWidget):
    """
    Aviso tipo VLC: "▶ Continuar desde 12:34". El vídeo empieza siempre desde el principio; si se
    pulsa el aviso en 5 s, salta a donde se dejó. Es una ventanita flotante sin bordes porque en Qt 6
    cualquier cosa dibujada dentro de la ventana, encima del vídeo, queda tapada por él.
    """
    clicked_resume = pyqtSignal()
    DURATION = 5.0

    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Clic para continuar donde lo dejaste")
        self._font = self.font(); self._font.setFamily("Segoe UI"); self._font.setPointSize(10); self._font.setWeight(self._font.Weight.DemiBold)
        self._text = ""; self._t0 = 0.0
        self._timer = QTimer(self); self._timer.setInterval(50); self._timer.timeout.connect(self._tick)
        self._anchor = None
        self.setFixedHeight(34)

    def offer(self, pos_ms, anchor_widget):
        mn, s = divmod(max(0, int(pos_ms)) // 1000, 60); h, mn = divmod(mn, 60)
        t = f"{mn:02}:{s:02}" if h == 0 else f"{h}:{mn:02}:{s:02}"
        self._text = f"▶  Continuar desde {t}"
        fm = QFontMetrics(self._font)
        self.setFixedWidth(fm.horizontalAdvance(self._text) + fm.horizontalAdvance("  5 s") + 36)
        self._anchor = anchor_widget
        self._t0 = time.monotonic(); self._timer.start()
        self.reposition(); self.show(); self.raise_()

    def reposition(self):
        if self._anchor is None: return
        g = self._anchor.mapToGlobal(QPoint(14, 14))
        self.move(g)

    def cancel(self):
        self._timer.stop(); self.hide()

    def remaining(self):
        return max(0.0, self.DURATION - (time.monotonic() - self._t0))

    def _tick(self):
        if self.remaining() <= 0: self.cancel()
        else: self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.cancel(); self.clicked_resume.emit()

    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1); rad = r.height() / 2
        path = QPainterPath(); path.addRoundedRect(r, rad, rad)
        p.fillPath(path, QColor(25, 14, 6, 215))
        # Barra de cuenta atrás (se vacía en 5 s)
        frac = self.remaining() / self.DURATION
        p.save(); p.setClipPath(path)
        p.fillRect(QRectF(r.left(), r.bottom() - 3, r.width() * frac, 3), QColor("#F27405"))
        p.restore()
        p.setPen(QPen(QColor("#F27405"), 1.2)); p.setBrush(Qt.BrushStyle.NoBrush); p.drawPath(path)
        p.setFont(self._font)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(r.adjusted(16, 0, 0, -2), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._text)
        p.setPen(QColor("#FFB067"))
        p.drawText(r.adjusted(0, 0, -16, -2), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight), f"{int(self.remaining()) + 1} s")
        p.end()

class Toast(QWidget):
    """Aviso breve (p. ej. "Captura guardada") que aparece arriba en el vídeo y se va solo. No bloquea nada."""
    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._text = ""; self._anchor = None; self._error = False
        self._font = self.font(); self._font.setFamily("Segoe UI"); self._font.setPointSize(10); self._font.setWeight(self._font.Weight.DemiBold)
        self._timer = QTimer(self); self._timer.setSingleShot(True); self._timer.timeout.connect(self.hide)
        self.setFixedHeight(34)

    def show_message(self, text, anchor, error=False, ms=1600):
        self._text, self._anchor, self._error = text, anchor, error
        self.setFixedWidth(QFontMetrics(self._font).horizontalAdvance(text) + 36)
        self.reposition(); self.show(); self.raise_(); self.update()
        self._timer.start(ms)

    def reposition(self):
        if self._anchor is None: return
        g = self._anchor.mapToGlobal(QPoint((self._anchor.width() - self.width()) // 2, 14))
        self.move(g)

    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1); rad = r.height() / 2
        path = QPainterPath(); path.addRoundedRect(r, rad, rad)
        p.fillPath(path, QColor(25, 14, 6, 215))
        p.setPen(QPen(QColor("#E53935" if self._error else "#F27405"), 1.2)); p.drawPath(path)
        p.setFont(self._font); p.setPen(QColor("#FFFFFF"))
        p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), self._text)
        p.end()

class SubtitleOverlay(QWidget):
    """
    Subtítulos .srt sobre el vídeo. Igual que el aviso "Continuar", es una ventanita flotante
    transparente: en Qt 6 lo que se dibuja dentro de la ventana queda tapado por el vídeo (por eso
    antes no se veían). No captura el ratón: los clics y el doble clic llegan al vídeo de debajo.
    """
    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._text = ""; self._anchor = None; self._px = 24

    def set_anchor(self, widget): self._anchor = widget

    def text(self): return self._text

    def set_text(self, txt):
        txt = txt or ""
        if txt == self._text: return
        self._text = txt
        if not txt: self.hide(); return
        self.reposition(); self.show(); self.update()

    def reposition(self):
        if self._anchor is None or not self._text: return
        aw, ah = self._anchor.width(), self._anchor.height()
        if aw <= 0 or ah <= 0: return
        self._px = max(16, min(64, int(ah * 0.05)))           # tamaño proporcional al vídeo (crece en pantalla completa)
        n = max(1, self._text.count("\n") + 1)
        h = int(n * self._px * 1.35 + self._px * 0.6)
        g = self._anchor.mapToGlobal(QPoint(0, ah - h - int(ah * 0.05)))
        self.setGeometry(g.x(), g.y(), aw, h)

    def paintEvent(self, e):
        if not self._text: return
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        f = self.font(); f.setFamily("Segoe UI"); f.setPixelSize(self._px); f.setBold(True)
        fm = QFontMetrics(f)
        lines = self._text.split("\n")
        line_h = self._px * 1.35
        y0 = (self.height() - line_h * len(lines)) / 2 + fm.ascent() + (line_h - fm.height()) / 2
        path = QPainterPath()
        for i, line in enumerate(lines):
            x = (self.width() - fm.horizontalAdvance(line)) / 2
            path.addText(QPointF(x, y0 + i * line_h), f, line)
        # Contorno negro + relleno blanco: se lee bien sobre imágenes claras y oscuras
        p.setPen(QPen(QColor(0, 0, 0, 230), max(2.0, self._px / 7), Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush); p.drawPath(path)
        p.fillPath(path, QColor("#FFFFFF"))
        p.end()

# ───────────────── MULTIVISTA (hasta 12 pantallas, cada una independiente) ─────────────────
MV_MAX = 12
MV_SPEEDS = ["0.3x", "0.5x", "1.0x", "1.5x", "2.0x", "3.0x", "5.0x", "7.5x", "10x", "15x"]
_LIVE_UPDATED = {}            # enlaces de TV descargados de TDTChannels (compartidos por todas las pantallas)
_LIVE_REFRESH = {"busy": False, "waiting": []}

def live_candidates(name):
    nuevos = _LIVE_UPDATED.get(name, [])
    base = channel_urls(name)
    return list(nuevos) + [u for u in base if u not in nuevos]

def probe_stream_url(url, timeout=8):
    """Comprobación rápida de un enlace (en un hilo aparte): None si responde, o el motivo si no.
    Qt 6.11 no avisa cuando el servidor rechaza la conexión o da 404/403: se quedaba esperando."""
    if not url.lower().startswith(("http://", "https://")): return None
    import urllib.request, urllib.error
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Lavf/61.7.100", "Range": "bytes=0-1023"})
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as r:
            r.read(1)
        return None
    except urllib.error.HTTPError as e:
        return f"el servidor responde {e.code}" if e.code >= 400 and e.code != 416 else None
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        import ssl
        if isinstance(reason, (TimeoutError, ssl.SSLError)): return None   # lento o problema de certificados ≠ caído
        return f"sin conexión ({reason})"
    except TimeoutError:
        return None
    except Exception as e:
        return None if "timed out" in str(e) else f"sin conexión ({e})"

def request_live_refresh(callback):
    """Pide los enlaces actuales a TDTChannels (una sola descarga compartida por todas las pantallas)."""
    _LIVE_REFRESH["waiting"].append(callback)
    if _LIVE_REFRESH["busy"]: return
    _LIVE_REFRESH["busy"] = True
    def _done(found):
        _LIVE_REFRESH["busy"] = False
        if found: _LIVE_UPDATED.update(found)
        cbs, _LIVE_REFRESH["waiting"] = _LIVE_REFRESH["waiting"], []
        for cb in cbs:
            try: cb()
            except Exception: logging.error(traceback.format_exc())
    run_in_background(fetch_tdt_updates, _done)

class LiveTuner(QObject):
    """Sintoniza una cadena en un QMediaPlayer: cambia de enlace si uno falla y reconecta si se corta.
    Lo usan la pantalla principal y cada pantalla de la multivista (antes la principal tenía su propia copia)."""
    failed = pyqtSignal(str)
    connected = pyqtSignal(str)
    def __init__(self, player, parent=None, on_switch=None):
        super().__init__(parent)
        self.player = player; self.name = None; self.url = None
        self._on_switch = on_switch          # p. ej. FitVideoBox.forget_source al cambiar de enlace
        self._gen = 0                        # invalida los reintentos pendientes de la cadena anterior
        self._attempt = 0                    # cada enlace probado: evita saltar dos veces por el mismo fallo
        self._tried = set(); self._refreshed = False; self._reconnects = 0
        # con Qt 6.11 una conexión rechazada solo emite errorOccurred (el estado no pasa a InvalidMedia) y
        # el sintonizador se quedaba esperando para siempre: se escucha el error y hay un tiempo máximo
        self.player.errorOccurred.connect(self._on_error)
    def start(self, name):
        self._gen += 1
        self.name = name; self.url = None; self._tried = set(); self._refreshed = False; self._reconnects = 0
        self._next()
    def stop(self):
        self._gen += 1
        self.name = None; self.url = None
    def _later(self, ms, fn):
        g = self._gen
        QTimer.singleShot(ms, lambda: self._gen == g and self.name and fn())
    def _next(self):
        if not self.name: return
        pendientes = [u for u in live_candidates(self.name) if u not in self._tried]
        if not pendientes:
            # webcam: su enlace caduca a las pocas horas (o el directo se reinició): se pide uno nuevo una vez
            if not self._refreshed and self.name in WEBCAM_IDS:
                self._refreshed = True; g = self._gen; name = self.name
                def _nuevo(url, g=g, name=name):
                    if url: TEMP_LIVE_CHANNELS[name] = [url]
                    if self._gen == g: self._next()
                run_in_background(lambda vid=WEBCAM_IDS[name]: resolve_webcam(vid), _nuevo)
                return
            # solo las cadenas de RTVE tienen enlaces de repuesto en TDTChannels
            if not self._refreshed and is_rtve_channel(self.name):
                self._refreshed = True; g = self._gen
                request_live_refresh(lambda: self._gen == g and self._next())
            else:
                self._fail()
            return
        self.url = pendientes[0]; self._tried.add(self.url)
        self._attempt += 1; att = self._attempt
        # las webcams tardan más en arrancar (el motor revisa sus 5-7 calidades antes de empezar: 10-15 s)
        espera = self.WEBCAM_CONNECT_TIMEOUT_MS if self.name in WEBCAM_IDS else self.CONNECT_TIMEOUT_MS
        self._later(espera, lambda: self._timeout(att))
        g, url = self._gen, self.url
        run_in_background(lambda: probe_stream_url(url),
                          lambda why: why and self._gen == g and self._skip(att, why))
        logging.info(f"TV en directo: {self.name} -> {self.url}")
        if self._on_switch:
            try: self._on_switch()
            except Exception: pass
        self.player.setSource(QUrl(self.url)); self.player.setPlaybackRate(1.0); self.player.play()
    CONNECT_TIMEOUT_MS = 15000
    WEBCAM_CONNECT_TIMEOUT_MS = 40000
    def _skip(self, att, why):
        """El enlace del intento att no sirve: se prueba el siguiente (una sola vez por intento)."""
        if att != self._attempt or not self.name: return
        self._attempt += 1
        logging.warning(f"TV en directo: falló {self.url} ({why})")
        self._later(300, self._next)
    def _timeout(self, att):
        if att != self._attempt: return
        MS = QMediaPlayer.MediaStatus; st = self.player.mediaStatus()
        # conectado si está reproduciendo o cargado con imagen/sonido (una webcam que acaba de cambiar de calidad
        # pasa un momento por «cargado»/«esperando datos»: antes se daba por caída y se cortaba)
        conectado = st in (MS.BufferedMedia, MS.BufferingMedia) or \
            (st in (MS.LoadedMedia, MS.StalledMedia) and (self.player.hasVideo() or self.player.hasAudio()))
        if not conectado:
            self._skip(att, "no responde")
    def _on_error(self, *_a):
        if self.name: self._skip(self._attempt, self.player.errorString() or "error de red")
    def _fail(self):
        n = self.name
        if n and n.startswith(WORLD_PREFIX): WORLD_FAILED.add(n)
        self.stop(); self.failed.emit(n)
    def on_status(self, st):
        if not self.name: return False
        MS = QMediaPlayer.MediaStatus
        if st == MS.InvalidMedia:
            self._skip(self._attempt, self.player.errorString() or "no se puede abrir")
        elif st == MS.EndOfMedia:
            self._reconnects += 1
            if self._reconnects <= 5 and self.url:
                url = self.url; self._attempt += 1
                self._later(1500, lambda: (self.player.setSource(QUrl(url)), self.player.play()))
            else:
                self._fail()
        elif st == MS.BufferedMedia:
            self._reconnects = 0; self._attempt += 1     # conectado: se anula el tiempo máximo
            if self.name: WORLD_FAILED.discard(self.name)
            self.connected.emit(self.name)
        return True

class TileListModel(QAbstractListModel):
    """
    Lista de vídeos de una pantalla de la multivista, pensada para listas enormes (decenas de miles):
    no crea un elemento por vídeo y el buscador filtra quitando filas del modelo (antes se escondían filas
    de un QListWidget y, con miles escondidas, Qt podía dejar la lista en blanco al bajar hasta el final).
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.paths = []; self.names = []; self.lnames = []
        self.rows = []          # posiciones (en self.paths) de las filas que se ven, en orden
        self.cur = -1; self.txt = ""
        self._bold = QFont(); self._bold.setBold(True)
    def set_paths(self, paths):
        self.beginResetModel()
        self.paths = list(paths)
        self.names = [os.path.basename(x) for x in self.paths]
        self.lnames = [n.lower() for n in self.names]
        self.cur = -1; self._refilter()
        self.endResetModel()
    def _refilter(self):
        t = self.txt
        self.rows = list(range(len(self.paths))) if not t else [i for i, n in enumerate(self.lnames) if t in n]
    def set_filter(self, txt):
        txt = (txt or "").lower().strip()
        if txt == self.txt: return False
        self.beginResetModel(); self.txt = txt; self._refilter(); self.endResetModel()
        return True
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.rows)): return None
        i = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{'▶ ' if i == self.cur else ''}{i + 1}. {self.names[i]}"
        if role == Qt.ItemDataRole.ToolTipRole: return self.paths[i]
        if role == Qt.ItemDataRole.UserRole: return i
        if i == self.cur:
            if role == Qt.ItemDataRole.FontRole: return self._bold
            if role == Qt.ItemDataRole.ForegroundRole: return QColor("#E8590C")
        return None
    def view_row(self, i):
        """Fila en la que se ve el vídeo i de la pantalla (o -1 si el filtro lo oculta)."""
        if i < 0: return -1
        k = bisect.bisect_left(self.rows, i)
        return k if k < len(self.rows) and self.rows[k] == i else -1
    def set_current(self, i):
        old, self.cur = self.cur, i
        for k in (old, i):
            r = self.view_row(k)
            if r >= 0:
                ix = self.index(r); self.dataChanged.emit(ix, ix)

class PlaylistModel(QAbstractListModel):
    """
    Lista principal de vídeos como modelo: el texto de cada fila se calcula solo cuando se ve. Antes era un
    QListWidget que creaba un elemento por vídeo: con 40.000 vídeos tardaba muchísimo y la lista se quedaba en
    blanco mientras tanto. Si la lista nueva solo añade filas al final (carpeta leyéndose), se añaden sin
    rehacerla, para que no salte ni pierda la selección.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []; self.favorites = set(); self.folders_by_path = {}
        self.fav_color = QColor("#C77700")
    def set_items(self, items, favorites, folders_by_path, fav_color):
        self.favorites = favorites; self.folders_by_path = folders_by_path; self.fav_color = fav_color
        old = self.items; n = len(old)
        if n and len(items) >= n and all(a is b for a, b in zip(old, items)):
            if len(items) > n:
                self.beginInsertRows(QModelIndex(), n, len(items) - 1)
                self.items = list(items)
                self.endInsertRows()
            self.dataChanged.emit(self.index(0), self.index(n - 1))   # p. ej. favoritos cambiados
            return
        self.beginResetModel(); self.items = list(items); self.endResetModel()
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        r = index.row()
        if not index.isValid() or not (0 <= r < len(self.items)): return None
        v = self.items[r]
        if role == Qt.ItemDataRole.DisplayRole:
            p = v['path']; prefix = ""
            if p in self.favorites:
                in_f = self.folders_by_path.get(p)
                prefix = f"⭐ [{', '.join(in_f)}] " if in_f else "⭐ "
            return f"{prefix}{v['name']} ({v['size'] / 1048576:.1f} MB)"
        if role == Qt.ItemDataRole.UserRole: return v['path']
        if role == Qt.ItemDataRole.ForegroundRole and v['path'] in self.favorites: return self.fav_color
        return None

class _PlaylistItem:
    """Lo mínimo de un QListWidgetItem que usa el resto del programa (fila y ruta)."""
    __slots__ = ("_row", "_path")
    def __init__(self, row, path): self._row = row; self._path = path
    def data(self, role): return self._path if role == Qt.ItemDataRole.UserRole else None

class PlaylistView(QListView):
    """QListView con las funciones de QListWidget que usa el reproductor (currentRow, itemAt, row...)."""
    itemDoubleClicked = pyqtSignal(object)
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Playlist")
        self.pl_model = PlaylistModel(self); self.setModel(self.pl_model)
        self.setUniformItemSizes(True)            # imprescindible para que decenas de miles de filas vayan fluidas
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.doubleClicked.connect(lambda ix: self.itemDoubleClicked.emit(self._item(ix.row())))
    def _item(self, r):
        return _PlaylistItem(r, self.pl_model.items[r]['path']) if 0 <= r < len(self.pl_model.items) else None
    def count(self): return self.pl_model.rowCount()
    def currentRow(self):
        ix = self.currentIndex()
        return ix.row() if ix.isValid() else -1
    def setCurrentRow(self, r):
        if 0 <= r < self.pl_model.rowCount(): self.setCurrentIndex(self.pl_model.index(r))
        else: self.setCurrentIndex(QModelIndex())
    def itemAt(self, pos):
        ix = self.indexAt(pos)
        return self._item(ix.row()) if ix.isValid() else None
    def row(self, item):
        return item._row if item is not None else -1

# ── Formato de la imagen ──
FIT_MODES = ("original", "fill", "stretch")
FIT_LABELS = {"original": "Proporción original (sin deformar)",
              "fill": "Rellenar la pantalla (recorta bordes)",
              "stretch": "Estirar a la pantalla (puede deformar)"}
FIT_SHORT = {"original": "original", "fill": "rellenar", "stretch": "estirada"}

class FitVideoBox(QWidget):
    """
    Marco negro con el vídeo dentro, según el formato elegido:
      original -> sin deformar, con bandas negras;  fill -> sin deformar, recortando lo que sobra;
      stretch  -> ocupa todo el hueco aunque se deforme.
    Sin zoom, el vídeo ocupa todo el marco y Qt encaja la imagen (el marco no se mueve al cambiar de vídeo);
    con zoom, se coloca a mano para poder ampliarlo y desplazarlo.
    Además soporta Zoom interactivo (1.0x a 6.0x) con desplazamiento (Pan), giro extra de 90° y espejo en capturas.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("FitVideoBox"); self.setStyleSheet("#FitVideoBox { background: #000; }")
        self.video = QVideoWidget(self); self.video.setStyleSheet("background: #000;")
        self.video.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        self.fit_mode = "original"
        self.zoom_level = 1.0
        self.pan_x = 0.0   # desplazamiento en píxeles
        self.pan_y = 0.0
        self.extra_rotation = 0   # 0, 90, 180, 270
        self.mirror_h = False
        self._src = None          # (ancho, alto) tal y como se ve, con el giro del archivo aplicado
        self._checks = 0; self._n = 0; self.frames_ok = 0
        self._raw_own = 0         # giro propio de la última imagen, antes de ponerle el giro extra
        self.on_frames = None   # se llama al llegar la primera imagen (para soltar el sonido retenido)
        # El reproductor NO pinta directamente en el QVideoWidget: entrega las imágenes a `self.sink` y aquí se
        # pasan al widget. Así se mide cada imagen (tamaño y giro reales) y el «Girar 90°» gira de verdad la
        # imagen (antes solo cambiaba la forma del recuadro y la imagen salía aplastada).
        self.sink = QVideoSink(self)
        self._out = self.video.videoSink()
        self.sink.videoFrameChanged.connect(self._frame)
        self.sink.subtitleTextChanged.connect(self._out.setSubtitleText)

    def _frame(self, frame, repush=False):
        self._n += 1
        ok = frame.isValid() and frame.width() > 0 and frame.height() > 0
        if ok:
            w, h = frame.width(), frame.height()
            # Qt pinta con el giro del archivo (formato, p. ej. vídeos de móvil) MÁS el giro propio de la imagen
            try: f_rot = frame.surfaceFormat().rotation().value
            except Exception: f_rot = 0
            if repush:
                own = self._raw_own   # (esta imagen puede llevar ya el giro extra puesto: se usa el original)
            else:
                try: own = frame.rotation().value
                except Exception: own = 0
                self._raw_own = own
            rot = (f_rot + own + self.extra_rotation) % 360
            if self.extra_rotation or repush:
                # OJO: las copias de QVideoFrame comparten el giro; por eso se guarda el original (_raw_own)
                try: frame.setRotation(QtVideo.Rotation((own + self.extra_rotation) % 360))
                except Exception: pass
            # Tamaño real de la imagen (con su giro): se mira en CADA imagen (son dos comparaciones). Primero se
            # coloca el recuadro (solo cambia con zoom) y después se pinta la imagen.
            src = (h, w) if rot in (90, 270) else (w, h)
            if src != self._src:
                self._src = src; self.relayout()
        if repush:
            # es la MISMA imagen (p. ej. en pausa al girar): Qt no repinta una imagen que ya tiene, así que primero
            # se le quita y luego se le vuelve a dar ya girada (se pinta una sola vez, sin parpadeo)
            self._out.setVideoFrame(QVideoFrame())
        self._out.setVideoFrame(frame)
        if not ok or repush: return
        if self.frames_ok < 3:
            self.frames_ok += 1
            if self.frames_ok == 1 and self.on_frames is not None: self.on_frames()
    def forget_source(self):
        """Al cambiar de vídeo o de canal. No toca el recuadro (sin zoom ocupa siempre todo el hueco)."""
        self._src = None; self._checks = 5; self.frames_ok = 0

    def clear_image(self):
        """Deja el recuadro en negro (al detener: que no se quede la última imagen del vídeo)."""
        self._out.setVideoFrame(QVideoFrame())

    def raw_image(self):
        """Imagen actual tal cual viene del vídeo (sin el giro extra), para las capturas. None si no hay."""
        f = self.sink.videoFrame()
        if not f.isValid(): return None
        cur = None
        try:
            if f.rotation().value != self._raw_own:
                cur = f.rotation(); f.setRotation(QtVideo.Rotation(self._raw_own))
        except Exception:
            cur = None
        try:
            return f.toImage()
        finally:
            if cur is not None:
                try: f.setRotation(cur)
                except Exception: pass

    def set_fit_mode(self, mode):
        self.fit_mode = mode if mode in FIT_MODES else "original"
        self.relayout(); return self.fit_mode

    def set_zoom(self, z):
        self.zoom_level = max(1.0, min(6.0, float(z)))
        if self.zoom_level <= 1.001:
            self.zoom_level = 1.0; self.pan_x = 0.0; self.pan_y = 0.0
        self.relayout()
        return self.zoom_level

    def add_zoom(self, delta):
        return self.set_zoom(self.zoom_level + delta)

    def reset_zoom(self):
        had_rot = self.extra_rotation
        self.extra_rotation = 0; self.mirror_h = False
        if had_rot and self._src is not None:   # (tras forget_source no: esa imagen es del vídeo anterior)
            f = self.sink.videoFrame()
            if f.isValid(): self._frame(f, repush=True)
        return self.set_zoom(1.0)

    def pan_by(self, dx, dy):
        if self.zoom_level <= 1.0: return
        self.pan_x += dx; self.pan_y += dy
        self.relayout()

    def rotate_90(self):
        self.extra_rotation = (self.extra_rotation + 90) % 360
        f = self.sink.videoFrame()
        if f.isValid():
            self._frame(f, repush=True)   # vuelve a pintar la imagen actual ya girada (también en pausa)
        else:
            if self._src: self._src = (self._src[1], self._src[0])
            self.relayout()
        return self.extra_rotation

    def toggle_mirror(self):
        self.mirror_h = not self.mirror_h
        return self.mirror_h

    def resizeEvent(self, e):
        super().resizeEvent(e); self.relayout()
    def relayout(self):
        W, H = self.width(), self.height()
        if W <= 0 or H <= 0: return
        AR = Qt.AspectRatioMode
        qt_mode = {"fill": AR.KeepAspectRatioByExpanding, "stretch": AR.IgnoreAspectRatio}.get(self.fit_mode,
                                                                                            AR.KeepAspectRatio)
        known = bool(self._src) and self._src[0] > 0 and self._src[1] > 0
        if self.zoom_level <= 1.0:
            # SIN ZOOM el vídeo ocupa siempre todo el recuadro y es Qt quien encaja cada imagen con su proporción
            # (bandas negras, recorte o estirado según el formato elegido). Así el recuadro no se mueve NUNCA al
            # cambiar de vídeo o de canal. Antes se colocaba a mano: al cargar cada vídeo se ponía un instante a
            # todo el hueco y la imagen se pintaba pegada arriba (el vídeo daba un saltito hacia arriba).
            self.pan_x = 0.0; self.pan_y = 0.0
            mode, x, y, iw, ih = qt_mode, 0, 0, W, H
        else:
            # CON ZOOM la imagen es más grande que el recuadro y se puede desplazar: se coloca a mano
            if known and self.fit_mode != "stretch":
                sw, sh = self._src
                s = max(W / sw, H / sh) if self.fit_mode == "fill" else min(W / sw, H / sh)
                base_w, base_h = max(1, round(sw * s)), max(1, round(sh * s))
                mode = AR.IgnoreAspectRatio
            else:
                base_w, base_h, mode = W, H, qt_mode
            iw = max(1, round(base_w * self.zoom_level))
            ih = max(1, round(base_h * self.zoom_level))
            max_px = max(0, (iw - W) // 2)
            max_py = max(0, (ih - H) // 2)
            self.pan_x = max(-max_px, min(max_px, self.pan_x))
            self.pan_y = max(-max_py, min(max_py, self.pan_y))
            x = (W - iw) // 2 + int(self.pan_x)
            y = (H - ih) // 2 + int(self.pan_y)
        if self.video.aspectRatioMode() != mode: self.video.setAspectRatioMode(mode)
        if self.video.geometry() != QRect(x, y, iw, ih): self.video.setGeometry(x, y, iw, ih)

class ElideLabel(QLabel):
    """Etiqueta de una línea que se recorta con «…» cuando no cabe, en vez de obligar a ensanchar la ventana."""
    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())
    def paintEvent(self, e):
        p = QPainter(self); p.setFont(self.font())
        p.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        r = self.contentsRect()
        p.drawText(r, int(self.alignment()), self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, r.width()))
        p.end()

class MultiTile(QFrame):
    """
    Una pantalla de la multivista. Tiene su propio reproductor y recuerda sus propias opciones
    (velocidad, aleatorio, repetición, sonido, origen: un vídeo, varios, una carpeta, la lista o la TV),
    pero NO tiene botones propios: la barra de controles del reproductor actúa sobre la pantalla resaltada.
    Debajo del vídeo solo hay una línea de texto con lo que reproduce y sus opciones.
    """
    def __init__(self, idx, panel):
        super().__init__()
        self.idx = idx; self.panel = panel
        self.playlist = []; self.index = -1; self.live = None; self.source_name = ""
        self.loop_mode = 0; self.shuffle = False; self.rate = 1.0; self.active = False
        self.ab_a = None; self.ab_b = None
        self._invalid = 0
        self.setObjectName("MvTile")
        lay = QVBoxLayout(self); lay.setContentsMargins(3, 3, 3, 3); lay.setSpacing(2)

        self.stack = QStackedWidget()
        # hueco vacío: elegir qué poner en esta pantalla
        self.empty = QWidget(); el = QVBoxLayout(self.empty); el.setSpacing(5); el.addStretch()
        t = QLabel(f"Pantalla {idx + 1}"); t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setStyleSheet("color: #B8672A; font-weight: 700;"); el.addWidget(t)
        r1 = QHBoxLayout(); r1.addStretch()
        # (texto largo, texto corto): con muchas pantallas en una pantalla pequeña se usan los cortos
        self._pick_btns = []
        for txt, short, kind in (("Un vídeo…", "▶", "one"), ("Varios…", "▶▶", "many"),
                                 ("Carpeta…", "📁", "folder"), ("Lista", "☰", "list")):
            b = _role(QPushButton(txt), "tilebig"); b.setToolTip(txt.rstrip("…"))
            b.clicked.connect(lambda _c=False, k=kind: self.pick(k)); r1.addWidget(b)
            self._pick_btns.append((b, txt, short))
        r1.addStretch(); el.addLayout(r1)
        r2 = QHBoxLayout(); r2.addStretch()
        self._live_btns = []   # también con texto corto: con 9-12 pantallas salían cortados («La», «24l», «Mur»)
        for ch in LIVE_CHANNELS:
            b = _role(QPushButton(f"● {ch}"), "live"); b.setToolTip(f"Ver {ch} en directo en esta pantalla")
            b.clicked.connect(lambda _c=False, n=ch: self.panel.show_live(n, self)); r2.addWidget(b)
            self._live_btns.append((b, f"● {ch}", ch.replace(" ", "")))
        b = _role(QPushButton("🌍 Mundo"), "live"); b.setToolTip("Buscar cadenas en abierto de todo el mundo para esta pantalla")
        b.clicked.connect(lambda _c=False: self.panel.main.open_world_tv(tile=self)); r2.addWidget(b)
        self._live_btns.append((b, "🌍 Mundo", "🌍"))
        b = _role(QPushButton("📷 Webcams"), "live"); b.setToolTip("Webcams en directo de todo el mundo para esta pantalla")
        b.clicked.connect(lambda _c=False: (self.panel.activate(self), self.panel.main.open_webcams(tile=self))); r2.addWidget(b)
        self._live_btns.append((b, "📷 Webcams", "📷"))
        r2.addStretch(); el.addLayout(r2); el.addStretch()
        self.vbox = FitVideoBox(); self.video = self.vbox.video
        self.vbox.set_fit_mode(panel.main._fit_mode)
        self.stack.addWidget(self.empty); self.stack.addWidget(self.vbox)
        # Que la pantalla pueda encoger (con 9-12 pantallas en un portátil los botones del hueco vacío
        # obligaban a la multivista a ser más ancha que la ventana)
        self.stack.setMinimumSize(1, 1)
        lay.addWidget(self.stack, 1)

        # línea de información, botón ⛶ (ampliar/restaurar esta pantalla) y una ✕ para vaciarla
        self.info_row = QWidget(); ir = QHBoxLayout(self.info_row); ir.setContentsMargins(0, 0, 0, 0); ir.setSpacing(2)
        self.info = QLabel(""); self.info.setStyleSheet("color: #5A3B26; font-size: 11px; padding: 0 4px;")
        self.info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.btn_solo = QPushButton("⛶"); self.btn_solo.setFixedSize(20, 18)
        self.btn_solo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_solo.setToolTip(f"Ampliar / restaurar la pantalla {idx + 1} (tecla Z)")
        self.btn_solo.setStyleSheet("QPushButton { border: none; background: transparent; color: #B8672A;"
                                    " font-size: 12px; font-weight: 700; border-radius: 4px; padding: 0; }"
                                    "QPushButton:hover { background: #FDE3CF; color: #E2620A; }")
        self.btn_solo.clicked.connect(lambda: (self.panel.activate(self), self.panel.toggle_solo(self)))
        self.btn_clear = QPushButton("✕"); self.btn_clear.setFixedSize(20, 18)
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setToolTip(f"Quitar lo que se ve en la pantalla {idx + 1}")
        self.btn_clear.setStyleSheet("QPushButton { border: none; background: transparent; color: #B8672A;"
                                     " font-size: 12px; font-weight: 700; border-radius: 4px; padding: 0; }"
                                     "QPushButton:hover { background: #FDE3CF; color: #C62828; }")
        self.btn_clear.clicked.connect(self._clear_clicked)
        ir.addWidget(self.info, 1); ir.addWidget(self.btn_solo); ir.addWidget(self.btn_clear)
        lay.addWidget(self.info_row)

        # reproductor propio
        self.player = QMediaPlayer(self); self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio); self.player.setVideoOutput(self.vbox.sink)
        self.audio.setMuted(True)
        self.tuner = LiveTuner(self.player, self, on_switch=self.vbox.forget_source); self.tuner.failed.connect(self._live_failed)
        self.player.mediaStatusChanged.connect(self._status)
        # webcams: la mejor calidad hasta 720p (con muchas pantallas a la vez, 1080p en todas sería demasiado)
        self.player.tracksChanged.connect(lambda: self.live in WEBCAM_IDS and pick_best_video_track(self.player, 720))
        # si esta es la pantalla resaltada, la barra de controles del reproductor la sigue
        self.player.positionChanged.connect(lambda ms: self.panel.tile_position(self, ms))
        self.player.durationChanged.connect(lambda d: self.panel.tile_changed(self))
        self.player.playbackStateChanged.connect(lambda _s: self.panel.tile_changed(self))
        # Vídeos que Qt no sabe decodificar aquí (AV1...): igual que el reproductor principal, se vigila si llega
        # imagen y, si no, se ve mientras se prepara una copia compatible (conversión compartida, ver CompatManager)
        self._cj = None; self._cj_pct = 0; self._hls = False; self._known_dur = 0; self._failed = set()
        self._seek_once = None; self._seek_armed = False
        self._cw_path = None; self._cw_ticks = 0; self._cw_novideo = 0; self._cw_t = 0
        self._cw = QTimer(self); self._cw.setInterval(400); self._cw.timeout.connect(self._compat_check)
        self._gated = False; self._gate_vol = None; self._probe = None
        self.vbox.on_frames = lambda: self._gate(False)
        self._show_state(); self._style()

    def _gate(self, on):
        """
        Sonido retenido hasta la primera imagen: volumen a 0 SIN tocar la salida de audio (ver _gate_audio del
        reproductor principal: quitar o cambiar la salida dejaba algunos vídeos sin sonido).
        """
        if on == self._gated: return
        self._gated = on
        if on:
            self._gate_vol = self.audio.volume(); self.audio.setVolume(0.0)
        else:
            self.audio.setVolume(self._gate_vol if self._gate_vol is not None else self.audio.volume())
    def set_volume(self, v):
        """Volumen de esta pantalla (si el sonido está retenido, se aplica al soltarlo)."""
        if self._gated: self._gate_vol = v
        else: self.audio.setVolume(v)
    def volume(self):
        return self._gate_vol if (self._gated and self._gate_vol is not None) else self.audio.volume()

    def _probe_codec(self, path):
        cache = self.panel.main._codec_of
        if path in cache: self._codec_known(path, cache[path]); return
        if not FFMPEG_EXE: return
        t = CodecProbeThread(path, self); self._probe = t
        t.result.connect(self._codec_known); t.finished.connect(t.deleteLater); t.start()

    def _codec_known(self, path, codec):
        self.panel.main._codec_of[path] = codec
        if codec_needs_compat(codec) and path == self.current_path() and self._cw_path == path and not self.live:
            self._cw.stop(); self._cw_path = None
            self._compat_start(path)

    # ── vídeos no compatibles con este equipo (AV1...) ──
    def duration(self):
        """Duración del vídeo (mientras se ve la conversión en trozos, la real del vídeo)."""
        return self._known_dur if (self._hls and self._known_dur > 0) else self.player.duration()

    def _compat_release(self):
        self._cw.stop(); self._cw_path = None; self._gate(False)
        if self._cj is not None: COMPAT.release(self._cj, self)
        self._cj = None; self._hls = False; self._seek_once = None

    def _compat_check(self):
        p = self._cw_path
        if not p or p != self.current_path() or self.live:
            self._cw.stop(); self._gate(False); return
        self._cw_ticks += 1
        if self.vbox.frames_ok >= 2 or self._cw_ticks > 100:
            self._cw.stop(); self._gate(False); return
        MS = QMediaPlayer.MediaStatus
        if self.player.mediaStatus() not in (MS.LoadedMedia, MS.BufferingMedia, MS.BufferedMedia): return
        if not self.player.hasVideo():
            self._gate(False)
            self._cw_novideo += 1
            if self._cw_novideo >= 5: self._cw.stop()
            return
        if not self._cw_t: self._cw_t = time.monotonic()
        if not self.is_playing(): self._cw_t = time.monotonic()   # en pausa no cuenta
        if time.monotonic() - self._cw_t >= 1.5 and self.vbox.frames_ok < 2:
            self._cw.stop()
            logging.warning(f"Multivista {self.idx + 1}: sin imagen (códec no soportado por Qt aquí): {p}")
            remember_bad_codec(self.panel.main._codec_of.get(p) or probe_video_codec(p))
            self._compat_start(p)

    def _compat_start(self, path):
        if not FFMPEG_EXE: return
        self.player.pause()
        if self._cj is not None and self._cj.src != path: self._compat_release()
        try:
            t = COMPAT.acquire(path, self.player.duration(), self, self._compat_progress, self._compat_ready, self._compat_done)
        except Exception as e:
            logging.error(f"Multivista {self.idx + 1}: copia compatible: {e}"); self._gate(False); return
        if self._cj is not t: self._cj_pct = 0
        self._cj = t; self._known_dur = self.player.duration() or t.dur_us // 1000
        if t.playlist_ready: self._compat_ready(t, t.playlist)
        else: self._changed()

    def _compat_progress(self, th, pct):
        if th is not self._cj: return
        if pct >= 0: self._cj_pct = pct
        self.update_info()

    def _kick_play(self, src, seek_ms=None, tries=4):
        """Como en el reproductor principal: tras cambiar de origen, asegurarse de que de verdad reproduce."""
        MS = QMediaPlayer.MediaStatus
        def go(n):
            if self.current_path() != src or self.live: return
            if self.player.mediaStatus() in (MS.LoadedMedia, MS.BufferedMedia):
                if seek_ms and self.player.position() + 1500 < seek_ms: self.player.setPosition(int(seek_ms))
                if not self.is_playing(): self.player.play()
            if n > 0: QTimer.singleShot(500, lambda: go(n - 1))
        QTimer.singleShot(400, lambda: go(tries))

    def _compat_ready(self, th, playlist):
        if th is not self._cj or self.current_path() != th.src or self.live: return
        if self._known_dur <= 0 and th.dur_us > 1000: self._known_dur = th.dur_us // 1000
        self._hls = True
        self._seek_once = 1; self._seek_armed = False   # la lista «en directo» se coloca al principio
        self.vbox.forget_source()
        self.player.setSource(QUrl.fromLocalFile(playlist)); self.player.setPlaybackRate(self.rate); self.player.play()
        self._kick_play(th.src)
        self._changed()

    def _compat_done(self, th, src, out, err):
        if th is not self._cj: return
        self._cj = None
        if err:
            if err != "Cancelado":
                logging.error(f"Multivista {self.idx + 1}: no se pudo preparar {src}: {err}")
                self._failed.add(src); self._gate(False)
                if self.current_path() == src and not self._hls and len(self.playlist) > 1:
                    QTimer.singleShot(800, lambda: self.step(1))
            self._changed(); return
        if self.current_path() == src and not self.live:
            pos = self.player.position()
            playing = self.is_playing() or not self._hls
            self._hls = False
            self._seek_once = pos if pos > 1500 else None; self._seek_armed = False
            self.vbox.forget_source()
            self.player.setSource(QUrl.fromLocalFile(out)); self.player.setPlaybackRate(self.rate)
            if playing: self.player.play(); self._kick_play(src, self._seek_once)
        self._changed()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # Si los botones con texto largo no caben a lo ancho, se usan los cortos (con su ayuda al pasar el ratón)
        for grupo in (self._pick_btns, self._live_btns):
            fm = grupo[0][0].fontMetrics()
            necesario = sum(fm.horizontalAdvance(t) + 30 for _b, t, _s in grupo)
            corto = self.width() < necesario + 20
            for b, largo, short in grupo:
                txt = short if corto else largo
                if b.text() != txt:
                    b.setText(txt)
                    if grupo is self._live_btns:   # con muchas pantallas: menos margen para que el texto quepa
                        b.setStyleSheet("padding: 4px 2px; min-width: 30px;" if corto else "")

    # ── estado ──
    def current_path(self):
        return self.playlist[self.index] if 0 <= self.index < len(self.playlist) else None
    def is_busy(self):
        return bool(self.live) or self.current_path() is not None
    def is_playing(self):
        return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
    def _show_state(self):
        busy = self.is_busy()
        self.stack.setCurrentWidget(self.vbox if busy else self.empty)
        self.info_row.setVisible(busy)
        self.update_info()
    def update_info(self):
        if self.live:
            self.info.setText(f"{self.idx + 1} · {self.live}   ● EN DIRECTO"
                              + ("" if self.audio.isMuted() else "  · 🔊"))
            self.info.setStyleSheet("color: #E53935; font-size: 11px; font-weight: 600; padding: 0 4px;")
            return
        txt_col = "#D4B499" if DARK_MODE_ACTIVE else "#5A3B26"
        self.info.setStyleSheet(f"color: {txt_col}; font-size: 11px; padding: 0 4px;")
        p = self.current_path()
        if not p: self.info.setText(""); return
        parts = [f"{self.idx + 1} · {os.path.basename(p)}"]
        n = len(self.playlist)
        if n > 1: parts.append(f"{(self.source_name + ' ') if self.source_name else ''}{self.index + 1}/{n}")
        if abs(self.rate - 1.0) > 1e-3: parts.append(f"{self.rate:g}x")
        if self.shuffle: parts.append("aleatorio")
        if self.loop_mode == 1: parts.append("repite lista")
        elif self.loop_mode == 2: parts.append("repite vídeo")
        if self.ab_a is not None and self.ab_b is not None: parts.append("A⇄B")
        if self.vbox.fit_mode != "original": parts.append(FIT_SHORT[self.vbox.fit_mode])
        if self.vbox.zoom_level > 1.01: parts.append(f"zoom {int(self.vbox.zoom_level*100)}%")
        if not self.audio.isMuted(): parts.append("🔊")
        if self._cj is not None and self._cj.src == p:
            if self._cj.queued: parts.insert(1, "⏳ formato no compatible: esperando turno para convertir")
            elif not self._hls: parts.insert(1, f"🔄 formato no compatible: preparando… {self._cj_pct} %")
            else: parts.insert(1, f"🔄 copia compatible {self._cj_pct} %")
        self.info.setText("  ·  ".join(parts)); self.info.setToolTip(p)
    def _style(self):
        c = "#F27405" if self.active else ("#5C4330" if DARK_MODE_ACTIVE else "#F3C9A0")
        w = 3 if self.active else 1
        bg = "#231B16" if DARK_MODE_ACTIVE else "#FFFFFF"
        self.setStyleSheet(f"#MvTile {{ border: {w}px solid {c}; border-radius: 8px; background: {bg}; }}")
    def set_active(self, on):
        self.active = on; self._style()
    def _changed(self):
        self.update_info(); self.panel.tile_changed(self)

    # ── acciones (las llama la barra de controles cuando esta pantalla está resaltada) ──
    def toggle_play(self):
        if not self.is_busy(): return
        if self.is_playing(): self.player.pause()
        else: self.player.play()
    def set_rate(self, rate):
        if self.live: return   # la TV va siempre a velocidad normal
        self.rate = float(rate); self.player.setPlaybackRate(self.rate); self._changed()
    def set_fit(self, mode):
        self.vbox.set_fit_mode(mode); self._changed()
    def toggle_shuffle(self):
        self.shuffle = not self.shuffle; self._changed()
    def cycle_loop(self):
        self.loop_mode = (self.loop_mode + 1) % 3; self._changed()
    def set_muted(self, muted):
        self.audio.setMuted(muted); self._changed()
    def toggle_mute(self):
        self.set_muted(not self.audio.isMuted())
    def seek_to(self, ms):
        if not self.live and self.current_path(): self.player.setPosition(max(0, int(ms)))
    def seek_rel(self, ms):
        self.seek_to(self.player.position() + ms)
    def seek_pct(self, pct):
        if not self.live and self.duration() > 0: self.player.setPosition(int(self.duration() * pct / 100))

    # ── origen ──
    def pick(self, kind):
        main = self.panel.main
        exts = VIDEO_FILTER
        paths, name = [], ""
        if kind == "one":
            f, _ = QFileDialog.getOpenFileName(self, f"Vídeo para la pantalla {self.idx + 1}", "", exts); paths = [f] if f else []
        elif kind == "many":
            paths, _ = QFileDialog.getOpenFileNames(self, f"Vídeos para la pantalla {self.idx + 1}", "", exts)
        elif kind == "folder":
            d = QFileDialog.getExistingDirectory(self, f"Carpeta para la pantalla {self.idx + 1}")
            if d:   # en segundo plano y con progreso (con carpetas enormes la ventana se quedaba congelada)
                main._start_scan(folders=[d], target=(self, os.path.basename(os.path.normpath(d)), True))
            return
        elif kind == "list":
            paths = [v['path'] for v in main.filtered_list]; name = "Lista"
            if not paths: main.toast.show_message("La lista de reproducción está vacía", main.video_stack); return
        elif kind == "selected":
            row = main.list_widget.currentRow()
            if 0 <= row < len(main.filtered_list):   # con la lista entera, empezando por el vídeo elegido
                main._mv_play_from_general(main.filtered_list[row]['path'], tile=self); return
            else: main.toast.show_message("Selecciona un vídeo en la lista", main.video_stack); return
        if paths:
            self.set_files(paths, name)
            self.panel.prepare_audio(self)
            self.panel.activate(self)

    def set_files(self, paths, name="", start=0, keep_start=False):
        """keep_start: empieza exactamente por `start` aunque esta pantalla esté en aleatorio."""
        if self.live: self.panel.main.rec_source_changed(self)
        self.playlist = list(paths); self.source_name = name
        i = random.randrange(len(self.playlist)) if (self.shuffle and len(self.playlist) > 1 and start == 0
                                                     and not keep_start) else start
        self._play_index(i)

    def set_list_only(self, paths, name=""):
        """Da a esta pantalla una lista de vídeos SIN cambiar lo que se ve (p. ej. una cadena de TV): la lista
        sale en el panel lateral y con doble clic se pone cualquiera de sus vídeos."""
        self.playlist = list(paths); self.source_name = name; self.index = -1
        self._changed()

    def _play_index(self, i):
        was_live = bool(self.live)
        self._end_live()
        if not (0 <= i < len(self.playlist)): return
        self.index = i
        self.ab_a = None; self.ab_b = None
        self.vbox.forget_source(); self.vbox.reset_zoom()
        if self.panel.sound_off and not self.audio.isMuted(): self.set_muted(True)
        path = self.playlist[i]
        if self._cj is not None and self._cj.src != path: self._compat_release()
        self._hls = False; self._seek_once = None
        # si el vídeo ya se convirtió antes para este equipo (AV1...), se usa la copia compatible;
        # si se está convirtiendo ahora (aquí, en otra pantalla o en el reproductor), se ve lo ya convertido
        cached = compat_cached(path); job = COMPAT.get(path)
        if cached:
            self._gate(False); self._cw.stop(); self.player.setSource(QUrl.fromLocalFile(cached))
        elif job is not None and job.playlist_ready:
            self._gate(True); self._compat_start(path)
        else:
            self._gate(True)   # sin sonido hasta que haya imagen
            if known_bad_before_open(path):   # códec que este equipo no muestra: ni se intenta con Qt
                self.player.setSource(QUrl()); self._compat_start(path)
            else:
                self.player.setSource(QUrl.fromLocalFile(path))
                self._cw_path = path; self._cw_ticks = 0; self._cw_novideo = 0; self._cw_t = 0; self._cw.start()
                self._probe_codec(path)
        self.player.setPlaybackRate(self.rate); self.player.play()
        self._show_state(); self._changed()
        if was_live: self.panel.main._sync_live_buttons()

    def step(self, d, auto=False):
        """Anterior/siguiente en la lista de esta pantalla (respeta su aleatorio y su repetición)."""
        if self.live or not self.playlist: return
        n = len(self.playlist)
        if self.shuffle and n > 1:
            i = random.choice([k for k in range(n) if k != self.index])
        else:
            i = self.index + d
            if i >= n:
                if auto and self.loop_mode != 1: return   # sin repetición: se queda al final
                i = 0
            elif i < 0:
                i = n - 1
        self._play_index(i)

    def _status(self, st):
        if self.live:
            self.tuner.on_status(st); return
        MS = QMediaPlayer.MediaStatus
        if st == MS.LoadingMedia:
            self._seek_armed = True
        if st == MS.EndOfMedia:
            if self.loop_mode == 2: self.player.setPosition(0); self.player.play()
            else: self.step(1, auto=True)
        elif st == MS.InvalidMedia and self.playlist:
            p = self.current_path()
            # formato que Qt no abre: se intenta con una copia compatible antes de pasar al siguiente
            if (p and not self._hls and FFMPEG_EXE and os.path.isfile(p) and p not in self._failed
                    and not compat_cached(p) and not (self._cj is not None and self._cj.src == p)):
                self._cw.stop(); self._compat_start(p); return
            if self._cj is not None and self._cj.src == p: return   # ya se está preparando
            self._invalid += 1
            if self._invalid < len(self.playlist): QTimer.singleShot(500, lambda: self.step(1))
        elif st in (MS.BufferedMedia, MS.LoadedMedia):
            self._invalid = 0
            if st == MS.BufferedMedia and self._seek_once and self._seek_armed:
                pos = self._seek_once; self._seek_once = None
                self.player.setPosition(int(pos))

    # ── TV en directo ──
    def load_live(self, name):
        if name != self.live: self.panel.main.rec_source_changed(self)
        self._compat_release()
        self.tuner.stop()
        # La lista de vídeos de la pantalla se CONSERVA al poner la TV (antes se borraba): sigue en el panel
        # lateral y con doble clic se vuelve a cualquiera de sus vídeos.
        self.live = name; self.index = -1
        self._show_state()
        self.tuner.start(name)
        self._changed()
    def _end_live(self):
        if not self.live: return
        self.tuner.stop(); self.live = None
    def _live_failed(self, name):
        if self.playlist:
            # la TV no conecta, pero la pantalla CONSERVA su lista de vídeos (antes se vaciaba entera)
            self.panel.main.rec_source_changed(self)
            self._end_live(); self.player.stop(); self.player.setSource(QUrl())
            self.index = -1; self._show_state(); self._changed()
            self.panel.main._sync_live_buttons()
        else:
            self.clear()
        m = self.panel.main
        m.toast.show_message(f"⚠  Pantalla {self.idx + 1}: no se pudo conectar con {name}", m.video_stack, error=True, ms=4000)

    def stop_and_exit(self):
        """⏹ Parar y salir de lo que se ve en esta pantalla (vídeo, TV o webcam). Conserva su lista de vídeos."""
        if not self.is_busy(): return
        if self.live: self.panel.main.rec_source_changed(self)
        self._compat_release(); self._cw.stop(); self._gate(False)
        self._end_live()
        self.player.stop(); self.player.setSource(QUrl())
        self.vbox.forget_source(); self.vbox.clear_image()
        self.index = -1; self.ab_a = None; self.ab_b = None
        self._show_state(); self._changed()
        self.panel.main._sync_live_buttons()

    def _clear_clicked(self):
        self.panel.activate(self); self.clear()

    def clear(self):
        was_live = bool(self.live)
        if was_live: self.panel.main.rec_source_changed(self)
        self._compat_release()
        self._end_live()
        self.player.stop(); self.player.setSource(QUrl())
        self.playlist = []; self.index = -1; self.source_name = ""
        self.ab_a = None; self.ab_b = None; self.vbox.reset_zoom()
        if self.panel.solo_tile is self: self.panel.solo_tile = None; self.panel._cols = 0; self.panel._relayout()
        self._show_state(); self._changed()
        if was_live: self.panel.main._sync_live_buttons()

    def release_path(self, path):
        """Antes de borrar un archivo: si esta pantalla lo usa, pasa al siguiente (o se vacía)."""
        if path not in self.playlist: return
        playing_it = self.current_path() == path
        i = self.playlist.index(path)
        self.playlist.remove(path)
        if playing_it:
            self.player.stop(); self.player.setSource(QUrl())
            if self.playlist: self._play_index(min(i, len(self.playlist) - 1))
            else: self.clear()
        elif i < self.index:
            self.index -= 1

    def mousePressEvent(self, e):
        self.panel.activate(self); super().mousePressEvent(e)


class MultiViewPanel(QWidget):
    """Multivista: de 1 a 12 pantallas a la vez, cada una con su vídeo, carpeta, lista o TV y sus controles."""
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.tiles = [MultiTile(i, self) for i in range(MV_MAX)]
        self.count = 4; self.active = self.tiles[0]; self._cols = 0
        self.solo_tile = None
        self.sound_off = False
        root = QVBoxLayout(self); root.setContentsMargins(6, 6, 6, 6); root.setSpacing(6)
        top = QHBoxLayout(); top.setSpacing(6)
        t = QLabel("MULTIVISTA"); t.setStyleSheet("color: #E2620A; font-weight: 800; letter-spacing: 1px;")
        top.addWidget(t); top.addSpacing(8)
        top.addWidget(QLabel("Pantallas:"))
        self.combo_count = QComboBox(); self.combo_count.addItems([str(i) for i in range(1, MV_MAX + 1)])
        self.combo_count.setFixedWidth(60); self.combo_count.currentIndexChanged.connect(lambda i: self.set_count(i + 1))
        top.addWidget(self.combo_count)
        def btn(txt, tip, fn, role="info"):
            b = _role(QPushButton(txt), role); b.setToolTip(tip); b.clicked.connect(fn); top.addWidget(b); return b
        # Origen de la pantalla resaltada
        self.btn_src = _role(QPushButton("📁 Origen ▾"), "violet")
        self.btn_src.setToolTip("Qué reproduce la pantalla resaltada: vídeo, varios, carpeta, lista o TV")
        self.src_menu = QMenu(self)
        self.src_menu.aboutToShow.connect(self._populate_src_menu)
        self.btn_src.setMenu(self.src_menu); top.addWidget(self.btn_src)

        self.btn_solo_top = btn("⛶ Zoom 1", "Ampliar la pantalla resaltada a tamaño completo sin cerrar las demás (tecla Z)",
                                lambda: self.toggle_solo(self.active), "teal")

        self.btn_profiles = _role(QPushButton("💾 Perfiles ▾"), "info")
        self.btn_profiles.setToolTip("Guardar o cargar configuraciones completas de Multivista (mosaicos)")
        self.prof_menu = QMenu(self)
        self.prof_menu.aboutToShow.connect(self._populate_profiles_menu)
        self.btn_profiles.setMenu(self.prof_menu); top.addWidget(self.btn_profiles)

        btn("▶ Todas", "Reproducir todas las pantallas", self.play_all, "success")
        btn("⏸ Todas", "Pausar todas las pantallas", self.pause_all, "info")
        btn("🔇 Todas", "Silenciar todas las pantallas (siguen mudas hasta que actives el sonido con 🔊)",
            lambda: self.set_sound_off(True), "info")
        hint = ElideLabel("Clic en una pantalla para resaltarla (Z: ampliar 1 pantalla)")
        hint.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hint.setToolTip(hint.text())
        hint.setStyleSheet("color: #9A7458; font-size: 11px;"); top.addWidget(hint, 1); top.addSpacing(8)
        btn("✕ Salir", "Volver al reproductor normal (Ctrl+Shift+M)", self.main.toggle_multiview, "danger")
        root.addLayout(top)
        self.grid_host = QWidget(); self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0); self.grid.setSpacing(6)
        root.addWidget(self.grid_host, 1)
        self.activate(self.tiles[0])

    def _populate_src_menu(self):
        m = self.src_menu; m.clear()
        m.addAction("Un vídeo…", lambda: self.active.pick("one"))
        m.addAction("Varios vídeos…", lambda: self.active.pick("many"))
        m.addAction("Una carpeta…", lambda: self.active.pick("folder"))
        m.addAction("Una copia de la lista general", lambda: self.active.pick("list"))
        tv = m.addMenu("TV en directo")
        for ch in all_live_channels():
            tv.addAction(f"● {ch}", lambda _c=False, n=ch: self.show_live(n))
        if WORLD_FAVS:
            tv.addSection("⭐ Favoritos del mundo")
            for ch in sorted(WORLD_FAVS, key=str.casefold)[:40]:
                tv.addAction(ch, lambda _c=False, n=ch: self.show_live(n))
        tv.addSeparator()
        tv.addAction("🌍 Canales de todo el mundo…", lambda: self.main.open_world_tv(tile=self.active))
        tv.addAction("📷 Webcams en directo de todo el mundo…", lambda: self.main.open_webcams(tile=self.active))
        tv.addAction("🔗 Abrir enlace M3U8 / Stream…", lambda: self.main.prompt_custom_live_stream(tile=self.active))
        m.addSeparator()
        act_solo = m.addAction(
            f"⛶ Restaurar cuadrícula" if self.solo_tile is self.active else f"⛶ Ampliar solo pantalla {self.active.idx + 1} (Z)",
            lambda: self.toggle_solo(self.active)
        )
        act_solo.setEnabled(self.active.is_busy() or self.solo_tile is not None)
        act_clear = m.addAction(f"Vaciar la pantalla {self.active.idx + 1}", lambda: self.active.clear())
        act_clear.setEnabled(self.active.is_busy())
        m.addAction("Vaciar todas las pantallas", self.clear_all)

    def _populate_profiles_menu(self):
        m = self.prof_menu; m.clear()
        m.addAction("➕ Guardar mosaico actual como perfil…", self.save_profile_dialog)
        profs = getattr(self.main, "mv_profiles", {})
        if profs:
            m.addSeparator()
            m.addSection("Cargar perfil:")
            for name in list(profs.keys()):
                m.addAction(f"▦ {name}", lambda _c=False, n=name: self.load_profile(n))
            m.addSeparator()
            del_m = m.addMenu("🗑 Eliminar perfil")
            for name in list(profs.keys()):
                del_m.addAction(f"❌ {name}", lambda _c=False, n=name: self.delete_profile(n))

    def serialize_state(self):
        return {
            "count": self.count,
            "tiles": [
                {
                    "playlist": list(t.playlist[:500]),
                    "index": t.index,
                    "live": t.live,
                    "source_name": t.source_name,
                    "loop_mode": t.loop_mode,
                    "shuffle": t.shuffle,
                    "rate": t.rate,
                    "fit_mode": t.vbox.fit_mode,
                }
                for t in self.tiles[:self.count]
            ]
        }

    def apply_serialized_state(self, data):
        if not isinstance(data, dict): return
        self.solo_tile = None
        cnt = max(1, min(MV_MAX, int(data.get("count", 4))))
        self.set_count(cnt)
        tiles_data = data.get("tiles", [])
        for i, td in enumerate(tiles_data[:cnt]):
            if not isinstance(td, dict): continue
            t = self.tiles[i]
            t.loop_mode = int(td.get("loop_mode", 0))
            t.shuffle = bool(td.get("shuffle", False))
            t.rate = float(td.get("rate", 1.0))
            t.vbox.set_fit_mode(td.get("fit_mode", "original"))
            live = td.get("live")
            pl = [p for p in td.get("playlist", []) if isinstance(p, str) and os.path.exists(p)]
            if live and is_live_channel(live):
                t.playlist = pl; t.source_name = td.get("source_name", "") if pl else ""   # (la TV conserva su lista)
                t.load_live(live); self.prepare_audio(t)
            elif pl:
                idx = max(0, min(len(pl) - 1, int(td.get("index", 0))))
                t.set_files(pl, td.get("source_name", ""), start=idx)
                self.prepare_audio(t)
            else:
                t.clear()
        self.activate(self.tiles[0])

    def save_profile_dialog(self):
        name, ok = QInputDialog.getText(self, "Guardar Perfil de Multivista", "Nombre del perfil:")
        if ok and name.strip():
            name = name.strip()
            self.main.mv_profiles[name] = self.serialize_state()
            self.main.toast.show_message(f"💾  Perfil «{name}» guardado", self.main.video_stage)

    def load_profile(self, name):
        data = self.main.mv_profiles.get(name)
        if data:
            self.apply_serialized_state(data)
            self.main.toast.show_message(f"▦  Perfil «{name}» cargado", self.main.video_stage)

    def delete_profile(self, name):
        if name in self.main.mv_profiles:
            del self.main.mv_profiles[name]
            self.main.toast.show_message(f"🗑  Perfil «{name}» eliminado", self.main.video_stage)

    def toggle_solo(self, tile=None):
        if tile is None: tile = self.active
        if self.solo_tile is tile:
            self.solo_tile = None
            self.main.toast.show_message("▦  Cuadrícula restaurada", self.main.video_stage, ms=1300)
        else:
            self.solo_tile = tile
            self.activate(tile)
            self.main.toast.show_message(f"⛶  Pantalla {tile.idx + 1} ampliada (pulsa Z o ⛶ para volver a la cuadrícula)", self.main.video_stage, ms=2200)
        _set_active(self.btn_solo_top, self.solo_tile is not None)
        for t in self.tiles:
            t.btn_solo.setText("❐" if self.solo_tile is t else "⛶")
        self._cols = 0; self._relayout()

    def visible_tiles(self):
        return self.tiles[:self.count]

    def set_count(self, n):
        n = max(1, min(MV_MAX, int(n)))
        self.count = n
        if self.solo_tile and self.solo_tile.idx >= n:
            self.solo_tile = None
        self.combo_count.blockSignals(True); self.combo_count.setCurrentIndex(n - 1); self.combo_count.blockSignals(False)
        for t in self.tiles[n:]:
            if t.is_busy(): t.player.pause()
        if self.active.idx >= n: self.activate(self.tiles[0])
        self._cols = 0; self._relayout()

    def _best_cols(self):
        n = self.count; W = max(1, self.grid_host.width()); H = max(1, self.grid_host.height())
        best, best_area = 1, -1
        for cols in range(1, n + 1):
            rows = math.ceil(n / cols)
            tw, th = W / cols, H / rows - 24          # 24 px de la línea de información de cada pantalla
            if th <= 0: continue
            vw = min(tw, th * 16 / 9); area = vw * vw * 9 / 16
            if area > best_area: best, best_area = cols, area
        return best

    def _relayout(self):
        if self.solo_tile is not None and self.solo_tile in self.visible_tiles():
            self._cols = -1
            for t in self.tiles:
                self.grid.removeWidget(t)
                if t is not self.solo_tile: t.hide()
            self.grid.addWidget(self.solo_tile, 0, 0); self.solo_tile.show()
            for r in range(MV_MAX): self.grid.setRowStretch(r, 1 if r == 0 else 0)
            for c in range(MV_MAX): self.grid.setColumnStretch(c, 1 if c == 0 else 0)
            return
        cols = self._best_cols()
        if cols == self._cols and all(self.grid.indexOf(t) >= 0 for t in self.visible_tiles()) \
                and not any(self.grid.indexOf(t) >= 0 for t in self.tiles[self.count:]):
            return
        self._cols = cols
        for t in self.tiles:
            self.grid.removeWidget(t); t.hide()
        for i, t in enumerate(self.visible_tiles()):
            self.grid.addWidget(t, i // cols, i % cols); t.show()
        rows = math.ceil(self.count / cols)
        for r in range(MV_MAX): self.grid.setRowStretch(r, 1 if r < rows else 0)
        for c in range(MV_MAX): self.grid.setColumnStretch(c, 1 if c < cols else 0)

    def resizeEvent(self, e):
        super().resizeEvent(e); QTimer.singleShot(0, self._relayout)

    def activate(self, tile):
        self.active = tile
        for t in self.tiles: t.set_active(t is tile)
        # El sonido sigue a la pantalla resaltada: suena esa y el resto se silencian.
        # Con el silencio general puesto, todas siguen mudas. (Si se resalta una pantalla vacía, no cambia nada.)
        if tile.is_busy() or self.sound_off:
            self.apply_sound()
        self.btn_src.setText(f"📁 Origen pantalla {tile.idx + 1} ▾")
        for dlg in (getattr(self.main, "_world_dlg", None), getattr(self.main, "_webcam_dlg", None)):
            # los buscadores de canales y de webcams abiertos apuntan a la pantalla resaltada
            if dlg is not None and dlg.isVisible() and self.main.mv_active(): dlg.set_target(tile)
        if self.main.mv_active(): self.main._mv_refresh_controls()

    def apply_sound(self):
        """Reparte el sonido: con el silencio general, todas mudas; si no, solo suena la resaltada."""
        for t in self.tiles:
            want_muted = self.sound_off or t is not self.active
            if t.audio.isMuted() != want_muted: t.set_muted(want_muted)
    def set_sound_off(self, off):
        self.sound_off = bool(off); self.apply_sound()
        if self.main.mv_active(): self.main._mv_refresh_controls()

    # la barra de controles del reproductor sigue a la pantalla resaltada
    def tile_changed(self, tile):
        if tile is self.active and self.main.mv_active(): self.main._mv_refresh_controls()
    def tile_position(self, tile, ms):
        if tile is self.active and self.main.mv_active(): self.main._mv_position(ms)

    def tile_at(self, gp):
        for t in self.visible_tiles():
            if t.isVisible() and t.rect().contains(t.mapFromGlobal(gp)): return t
        return None

    def tile_video_at(self, gp):
        for t in self.visible_tiles():
            if t.isVisible() and t.is_busy() and t.vbox.rect().contains(t.vbox.mapFromGlobal(gp)): return t
        return None

    def first_free(self, grow=True):
        t = next((x for x in self.visible_tiles() if not x.is_busy()), None)
        if t is None and grow and self.count < MV_MAX:
            self.set_count(self.count + 1); t = self.tiles[self.count - 1]
        return t

    def show_live(self, name, tile=None):
        """Pone una cadena en la pantalla indicada o, si no se indica, en la pantalla resaltada."""
        if not is_live_channel(name): return
        if tile is None:
            tile = self.active if self.active in self.visible_tiles() else self.tiles[0]
        tile.load_live(name)
        self.prepare_audio(tile)
        self.activate(tile)
        self.main._sync_live_buttons()

    def prepare_audio(self, tile):
        """Volumen inicial de una pantalla que empieza a reproducir (el sonido lo reparte activate())."""
        tile.set_volume(self.main.vol.value() / 100)

    def load_into_active(self, path):
        t = self.active if self.active in self.visible_tiles() else self.tiles[0]
        t.set_files([path]); self.prepare_audio(t); self.activate(t)

    def play_all(self):
        for t in self.visible_tiles():
            if t.is_busy(): t.player.play()
    def pause_all(self):
        for t in self.tiles:
            if t.is_busy(): t.player.pause()
    def stop_all(self, for_exit=False):
        """Para todas las pantallas. Al cerrar el programa (for_exit) solo se silencian: el motor de vídeo de
        Qt puede quedarse esperando a una emisión en directo al pararla, y eso colgaba el cierre a veces."""
        for t in self.tiles:
            t.tuner.stop()
            if for_exit: t.audio.setMuted(True)
            else: t.player.stop()
    def clear_all(self):
        for t in self.tiles:
            if t.is_busy(): t.clear()
    def release_path(self, path):
        for t in self.tiles: t.release_path(path)
    def set_volume(self, v):
        """El volumen de la barra se aplica a la pantalla resaltada."""
        self.active.set_volume(v / 100)

def file_info(path):
    try: s = os.stat(path); return {'path': path, 'name': os.path.basename(path), 'size': s.st_size, 'date': s.st_mtime}
    except Exception: return {'path': path, 'name': os.path.basename(path), 'size': 0, 'date': 0}

class MediaScanThread(QThread):
    """
    Busca vídeos en carpetas (y subcarpetas) y lee tamaño y fecha de listas de rutas, sin congelar la ventana.
    - Usa os.scandir: en Windows el tamaño y la fecha llegan con el propio listado de la carpeta. Antes se
      pedían archivo a archivo (os.stat): con decenas de miles, y sobre todo en unidades de red, tardaba muchísimo.
    - Entrega los vídeos por tandas (la lista se va llenando mientras se lee) y avisa del progreso:
      cuántos lleva y el porcentaje estimado (por subcarpetas leídas; -1 mientras aún no se puede estimar).
    """
    batch = pyqtSignal(list)            # vídeos nuevos, como file_info()
    progress = pyqtSignal(int, int)     # vídeos encontrados, porcentaje (-1 = aún no se sabe)
    done = pyqtSignal(int, bool)        # total encontrado, cancelado
    def __init__(self, folders=(), files=(), parent=None):
        super().__init__(parent)
        self.folders = [f for f in folders if f]; self.files = [f for f in files if f]; self.running = True
        self.found = 0; self._pend = []; self._t_batch = 0.0; self._t_prog = 0.0
    def stop(self): self.running = False

    def _add(self, info, pct):
        self._pend.append(info); self.found += 1
        if self.found % 256 == 0: self._tick(pct)
    def _tick(self, pct, force=False):
        now = time.monotonic()
        if self._pend and (force or now - self._t_batch >= 0.6 or len(self._pend) >= 5000):
            self.batch.emit(self._pend); self._pend = []; self._t_batch = now
        if force or now - self._t_prog >= 0.12:
            self.progress.emit(self.found, pct); self._t_prog = now

    def _scan_files(self):
        """Rutas sueltas (lista guardada, archivos arrastrados): se leen agrupadas por carpeta, en su orden."""
        files = self.files; total = len(files)
        if not total: return
        only_files = not self.folders
        groups = {}
        for p in files: groups.setdefault(os.path.dirname(p), []).append(p)
        resolved = {}; k = 0
        for d, plist in groups.items():
            if not self.running: return
            entries = None
            if len(plist) >= 16:   # muchas de la misma carpeta: un solo listado en vez de una consulta por archivo
                try:
                    with os.scandir(d or ".") as it: entries = {e.name: e for e in it}
                except OSError:
                    entries = None
            for p in plist:
                e = entries.get(os.path.basename(p)) if entries is not None else None
                try:
                    st = e.stat() if e is not None else os.stat(p)
                    resolved[p] = {'path': p, 'name': os.path.basename(p), 'size': st.st_size, 'date': st.st_mtime}
                except OSError:
                    resolved[p] = None   # ya no existe: se quita de la lista
            while k < total and files[k] in resolved:   # se entregan en el orden original
                info = resolved.pop(files[k]); k += 1
                if info is not None: self._add(info, int(k * 100 / total) if only_files else -1)
            self._tick(int(k * 100 / total) if only_files else -1)

    def _scan_folders(self):
        folders = self.folders
        if not folders: return
        stack = [(f, 1.0 / len(folders)) for f in reversed(folders)]
        done_w = 0.0
        while stack and self.running:
            d, w = stack.pop()
            pct = min(99, int(done_w * 100)) if done_w > 0 else -1
            subdirs = []
            try:
                with os.scandir(d) as it:
                    for e in it:
                        if not self.running: return
                        try:
                            if e.is_dir():
                                if not e.is_symlink(): subdirs.append(e.path)
                                continue
                        except OSError:
                            continue
                        n = e.name
                        if n.startswith("._") or not n.lower().endswith(EXTENSIONS): continue
                        try:
                            st = e.stat(); size, date = st.st_size, st.st_mtime
                        except OSError:
                            size, date = 0, 0
                        self._add({'path': e.path, 'name': n, 'size': size, 'date': date}, pct)
            except OSError as ex:
                logging.warning(f"No se pudo leer la carpeta {d}: {ex}")
            # Porcentaje: cada carpeta reparte su parte entre sus propios archivos y cada subcarpeta
            if subdirs:
                share = w / (len(subdirs) + 1); done_w += share
                stack.extend((s, share) for s in reversed(subdirs))
            else:
                done_w += w
            self._tick(min(99, int(done_w * 100)))

    def run(self):
        try:
            self._scan_files()
            self._scan_folders()
        except Exception as ex:
            logging.error(f"Error buscando vídeos: {ex}")
        self._tick(100 if self.running else -1, force=True)
        self.done.emit(self.found, not self.running)

# ───────────────── CLASE PRINCIPAL ─────────────────
class CompatConvertThread(QThread):
    """
    Crea la copia compatible (H.264 + AAC) de un vídeo con FFmpeg. Cancelable.
    Se convierte en trozos de 2 s (HLS, como la TV en directo) para poder VERLO MIENTRAS SE CONVIERTE: en cuanto
    hay tres trozos (unos 4-8 s) se avisa con `ready` y el reproductor empieza. Convertir va ~2-3 veces más rápido
    que reproducir, así que la conversión siempre va por delante. Al terminar, los trozos se juntan en un .mp4
    (sin volver a convertir, unos segundos) que es la copia que se guarda para la próxima vez.
    """
    progress = pyqtSignal(int)
    ready = pyqtSignal(str)                   # lista de trozos (.m3u8) que ya se puede reproducir
    finished_ok = pyqtSignal(str, str, str)   # original, copia, error ("" si fue bien)

    def __init__(self, src, out, duration_ms, parent=None):
        super().__init__(parent)
        self.src, self.out, self.dur_us = src, out, max(1, int(duration_ms) * 1000)
        self._cancel = False; self._proc = None
        self.work = os.path.splitext(out)[0] + "_trozos"
        self.playlist = os.path.join(self.work, "ver.m3u8")   # la que lee el reproductor
        self.playlist_ready = False

    def cancel(self):
        self._cancel = True
        p = self._proc
        if p is not None:
            try: p.kill()
            except Exception: pass

    def _sync_playlist(self, ff_pl, last):
        """
        FFmpeg reescribe su lista con «escribir aparte y renombrar», y Windows no deja renombrar encima de un
        archivo que el reproductor tiene abierto (por eso se quedaba en los dos primeros trozos). Así que FFmpeg
        escribe la suya y aquí se copia su contenido DENTRO de la que lee el reproductor, sin reemplazar el archivo.
        """
        try:
            with open(ff_pl, "rb") as f: data = f.read()
        except OSError:
            return last
        if not data or data == last: return last
        try:
            mode = "r+b" if os.path.exists(self.playlist) else "wb"
            with open(self.playlist, mode) as f:
                f.write(data); f.truncate()
        except OSError:
            return last
        if not self.playlist_ready and data.count(b"#EXTINF") >= 3:   # 3 trozos de 2 s = algo de margen
            self.playlist_ready = True; self.ready.emit(self.playlist)
        return data

    def run(self):
        if not FFMPEG_EXE:
            self.finished_ok.emit(self.src, self.out, "No se encontró FFmpeg"); return
        os.makedirs(COMPAT_DIR, exist_ok=True)
        shutil.rmtree(self.work, ignore_errors=True); os.makedirs(self.work, exist_ok=True)
        if self.dur_us <= 1000:   # Qt no llegó a abrirlo: la duración la dice FFmpeg
            d = probe_duration_ms(self.src)
            if d > 0: self.dur_us = d * 1000
        ff_pl = os.path.join(self.work, "ffmpeg.m3u8")
        seg = os.path.join(self.work, "t%05d.ts")
        last_err = ""; converted = False
        for name, enc in COMPAT_ENCODERS:
            if self._cancel: break
            cmd = [FFMPEG_EXE, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", self.src,
                   "-map", "0:v:0", "-map", "0:a:0?",
                   # ancho y alto pares (H.264 lo exige; algunos vídeos antiguos o de móvil los tienen impares)
                   "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2",
                   *enc, "-g", "60", "-force_key_frames", "expr:gte(t,n_forced*2)",
                   "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-progress", "pipe:1", "-nostats",
                   "-f", "hls", "-hls_time", "2", "-hls_list_size", "0", "-hls_playlist_type", "event",
                   "-hls_segment_filename", seg, ff_pl]
            logging.info(f"Copia compatible con {name}: {self.src}")
            with tempfile.TemporaryFile() as errf:
                try:
                    self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errf,
                                                  creationflags=_NO_WINDOW)
                except Exception as e:
                    last_err = str(e); continue
                last_pct = -1; last_pl = b""
                for raw in self._proc.stdout:
                    if self._cancel: break
                    line = raw.decode("utf-8", "replace").strip()
                    if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                        try: us = int(line.split("=", 1)[1])
                        except ValueError: continue
                        pct = max(0, min(99, int(us * 100 / self.dur_us)))
                        if pct != last_pct: last_pct = pct; self.progress.emit(pct)
                    elif line.startswith("progress="):   # FFmpeg informa cada ~0,5 s
                        last_pl = self._sync_playlist(ff_pl, last_pl)
                if self._cancel:
                    try: self._proc.kill()
                    except Exception: pass
                code = self._proc.wait(); self._proc = None
                errf.seek(0); last_err = errf.read().decode("utf-8", "replace").strip()[-400:]
            if self._cancel: break
            self._sync_playlist(ff_pl, last_pl)   # la lista final (con su marca de «fin»)
            if code == 0 and os.path.isfile(ff_pl):
                converted = True; break
            logging.warning(f"Copia compatible: falló {name} ({last_err})")
            if self.playlist_ready: break   # ya se estaba viendo: no se empieza otra vez desde cero
            shutil.rmtree(self.work, ignore_errors=True); os.makedirs(self.work, exist_ok=True)
        if converted and not self._cancel:
            # Juntar los trozos en un único .mp4 (copia directa, sin convertir otra vez)
            part = self.out + ".part"
            ok, err = run_ffmpeg(["-y", "-i", ff_pl, "-c", "copy", "-movflags", "+faststart", "-f", "mp4", part],
                                 should_continue=lambda: not self._cancel)
            if ok and os.path.isfile(part) and os.path.getsize(part) > 0:
                try:
                    os.replace(part, self.out)
                    self.progress.emit(100)
                    self.finished_ok.emit(self.src, self.out, ""); return
                except Exception as e:
                    err = str(e)
            remove_partial(part); last_err = f"al juntar los trozos: {err}"
        if self._cancel or not self.playlist_ready:   # nadie la estaba viendo: se borran los trozos ya
            shutil.rmtree(self.work, ignore_errors=True)
        self.finished_ok.emit(self.src, self.out, "Cancelado" if self._cancel else (last_err or "error desconocido"))


class CompatManager(QObject):
    """
    Lleva todas las conversiones (reproductor principal y pantallas de la multivista):
      · una sola conversión por vídeo, aunque lo pidan varias pantallas a la vez;
      · como mucho MAX_RUNNING a la vez (cada una ocupa mucho procesador); las demás esperan su turno;
      · una conversión se cancela solo cuando ya nadie la quiere.
    """
    MAX_RUNNING = 3

    def __init__(self):
        super().__init__()
        self.jobs = {}; self.queue = []

    def get(self, src):
        return self.jobs.get(src)

    def acquire(self, src, dur_ms, consumer, on_progress, on_ready, on_done):
        t = self.jobs.get(src)
        if t is None:
            free = free_commit_gb()
            if free < LOW_MEMORY_GB:
                raise MemoryError(f"queda poca memoria libre en el sistema ({free:.1f} GB); no se convierte")
            t = CompatConvertThread(src, compat_cache_path(src), dur_ms)
            t.users = set(); t.queued = True; t.connected = set()
            t.finished_ok.connect(lambda s, o, e, th=t: self._done(th, e))
            self.jobs[src] = t; self.queue.append(t); self._pump()
        t.users.add(id(consumer))
        if id(consumer) not in t.connected:   # cada pantalla se conecta una sola vez
            t.connected.add(id(consumer))
            t.progress.connect(lambda p, th=t: on_progress(th, p))
            t.ready.connect(lambda pl, th=t: on_ready(th, pl))
            t.finished_ok.connect(lambda s, o, e, th=t: on_done(th, s, o, e))
        return t

    def release(self, t, consumer):
        if t is None: return
        t.users.discard(id(consumer))
        if t.users: return
        if t in self.queue:   # aún no había empezado
            self.queue.remove(t); self.jobs.pop(t.src, None); t.deleteLater()
        elif self.jobs.get(t.src) is t:
            t.cancel()

    def _pump(self):
        running = sum(1 for t in self.jobs.values() if not t.queued)
        while self.queue and running < self.MAX_RUNNING:
            t = self.queue.pop(0); t.queued = False; running += 1
            t.finished.connect(t.deleteLater); t.start()

    def _done(self, th, err):
        if self.jobs.get(th.src) is th: self.jobs.pop(th.src)
        if not err: QTimer.singleShot(4000, lambda w=th.work: remove_compat_work(w))
        self._pump()

    def cancel_all(self, wait=False):
        self.queue = []
        for t in list(self.jobs.values()):
            t.cancel()
            if wait and t.isRunning(): t.wait(3000)

COMPAT = None   # se crea al arrancar la ventana (necesita QApplication)

def remove_compat_work(path):
    """Borra la carpeta de trozos de una conversión (si el reproductor aún la tiene abierta, se reintenta luego)."""
    try: shutil.rmtree(path)
    except FileNotFoundError: pass
    except Exception: QTimer.singleShot(5000, lambda: shutil.rmtree(path, ignore_errors=True))

def clean_stale_compat_work():
    """Al arrancar: borra carpetas de trozos que quedaran a medias (cierre a la fuerza, apagón...)."""
    try:
        for n in os.listdir(COMPAT_DIR):
            p = os.path.join(COMPAT_DIR, n)
            if n.endswith("_trozos") and os.path.isdir(p) and time.time() - os.path.getmtime(p) > 600:
                shutil.rmtree(p, ignore_errors=True)
            elif n.endswith(".part") and time.time() - os.path.getmtime(p) > 600:
                remove_partial(p)
    except Exception:
        pass


# ───────────────── BUSCADOR DE TV DEL MUNDO ─────────────────
def _fold(txt):
    """Minúsculas y sin tildes, para que buscar «mexico» encuentre «México»."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", txt or "") if not unicodedata.combining(c)).casefold()

class WorldChannelModel(QAbstractListModel):
    """Lista filtrada de cadenas del mundo (miles de filas: un modelo es mucho más rápido que un QListWidget)."""
    def __init__(self, parent=None):
        super().__init__(parent); self.keys = []
    def set_keys(self, keys):
        self.beginResetModel(); self.keys = keys; self.endResetModel()
    def refresh(self):
        if self.keys: self.dataChanged.emit(self.index(0), self.index(len(self.keys) - 1))
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.keys)
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.keys)): return None
        key = self.keys[index.row()]
        e = world_channel_info(key) or {}
        if role == Qt.ItemDataRole.DisplayRole:
            q = f" ({e['q']})" if e.get("q") else ""
            countries = ", ".join(country_es(c) for c in e.get("c", [])[:2])
            cats = ", ".join(category_es(c) for c in e.get("k", [])[:2])
            marks = ("  🔒" if e.get("g") else "") + ("  ⏱" if e.get("p") else "") + ("  ✖" if key in WORLD_FAILED else "")
            fav = "★ " if key in WORLD_FAVS else ""
            return f"{fav}{e.get('n', key)}{q}   —   {countries}{('  ·  ' + cats) if cats else ''}{marks}"
        if role == Qt.ItemDataRole.ToolTipRole:
            extra = []
            if e.get("g"): extra.append("🔒 Puede estar bloqueado fuera de su país")
            if e.get("p"): extra.append("⏱ No emite las 24 horas")
            if key in WORLD_FAILED: extra.append("✖ No ha funcionado en esta sesión")
            return "\n".join([e.get("n", key), e.get("u", "")] + extra)
        if role == Qt.ItemDataRole.ForegroundRole and key in WORLD_FAILED:
            return QColor("#9E9E9E")
        if role == Qt.ItemDataRole.UserRole:
            return key
        return None

class WorldTVDialog(QDialog):
    """Ventana (no modal) para buscar y ver cadenas en abierto de todo el mundo (lista de iptv-org)."""
    def __init__(self, main):
        super().__init__(main)
        self.main = main; self.tile = None; self._hay = {}; self._built = False
        self.setWindowTitle("🌍 TV en abierto de todo el mundo")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(820, 600)
        lay = QVBoxLayout(self)
        r1 = QHBoxLayout()
        self.search = QLineEdit(); self.search.setPlaceholderText("🔎  Buscar canal (nombre, país o categoría)…")
        self.search.setClearButtonEnabled(True)
        self.combo_country = QComboBox(); self.combo_country.setMinimumWidth(190)
        self.combo_cat = QComboBox(); self.combo_cat.setMinimumWidth(150)
        r1.addWidget(self.search, 1); r1.addWidget(self.combo_country); r1.addWidget(self.combo_cat)
        lay.addLayout(r1)
        r2 = QHBoxLayout()
        self.chk_geo = QCheckBox("Ocultar los bloqueados por país 🔒")
        self.chk_247 = QCheckBox("Ocultar los que no emiten 24 h ⏱")
        self.chk_fav = QCheckBox("Solo favoritos ★")
        for c in (self.chk_geo, self.chk_247, self.chk_fav): r2.addWidget(c)
        r2.addStretch(); lay.addLayout(r2)
        self.model = WorldChannelModel(self)
        self.view = QListView(); self.view.setModel(self.model); self.view.setUniformItemSizes(True)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.activated.connect(lambda _i: self.play_selected())
        self.view.customContextMenuRequested.connect(self._context_menu)
        lay.addWidget(self.view, 1)
        legend = QLabel("Doble clic o Intro para ver  ·  🔒 bloqueado fuera de su país  ·  ⏱ no emite 24 h  ·  "
                        "✖ ha fallado ahora  ·  Lista pública de iptv-org: los enlaces cambian a menudo y se actualiza a diario.")
        legend.setWordWrap(True); legend.setStyleSheet("color: #8D6E63; font-size: 11px;")
        lay.addWidget(legend)
        r3 = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.btn_refresh = _role(QPushButton("🔄 Actualizar lista"), "info")
        self.btn_fav = _role(QPushButton("★ Favorito"), "violet")
        self.btn_play = _role(QPushButton("▶ Ver"), "live")
        btn_close = QPushButton("Cerrar")
        r3.addWidget(self.lbl_status, 1)
        for b in (self.btn_refresh, self.btn_fav, self.btn_play, btn_close): r3.addWidget(b)
        lay.addLayout(r3)
        self.btn_refresh.clicked.connect(lambda: self.download(force=True))
        self.btn_fav.clicked.connect(lambda: self.toggle_fav_selected())
        self.btn_play.clicked.connect(lambda: self.play_selected())
        btn_close.clicked.connect(self.close)
        self._timer = QTimer(self); self._timer.setSingleShot(True); self._timer.setInterval(200)
        self._timer.timeout.connect(self.apply_filter)
        self.search.textChanged.connect(lambda _t: self._timer.start())
        self.search.returnPressed.connect(lambda: self.play_selected())
        for c in (self.combo_country, self.combo_cat):
            c.currentIndexChanged.connect(lambda _i: self.apply_filter())
        for c in (self.chk_geo, self.chk_247, self.chk_fav):
            c.toggled.connect(lambda _on: self.apply_filter())

    # ── datos ──
    def set_target(self, tile):
        """Pantalla de la multivista a la que irá el canal (sigue a la pantalla resaltada)."""
        self.tile = tile
        self.setWindowTitle("🌍 TV en abierto de todo el mundo" + (f"  →  pantalla {tile.idx + 1}" if tile is not None else ""))

    def open_for(self, tile=None):
        self.set_target(tile)
        self.show(); self.raise_(); self.activateWindow(); self.search.setFocus()
        if not self._built:
            ensure_world_loaded()
            if WORLD["list"]: self._rebuild()
        if not WORLD["list"]:
            self.download()
        elif world_is_stale():
            self.download(quiet=True)
        else:
            self._update_status()

    def download(self, force=False, quiet=False):
        if WORLD["busy"] and not force: return
        self.btn_refresh.setEnabled(False)
        self.lbl_status.setText("⏳ Actualizando la lista en segundo plano…" if quiet and WORLD["list"]
                                else "⏳ Descargando la lista de canales de iptv-org (unos 6 MB)…")
        request_world_download(self._downloaded)

    def _downloaded(self, ok):
        self.btn_refresh.setEnabled(True)
        if ok:
            self._rebuild()
        else:
            self._update_status("⚠ No se pudo descargar la lista (¿sin internet?)." + (" Se usa la guardada." if WORLD["list"] else ""))

    def _rebuild(self):
        """Rellena los desplegables y el índice de búsqueda con la lista cargada."""
        self._built = True
        self._hay = {}
        countries, cats = {}, {}
        for k in WORLD["list"]:
            e = WORLD_CHANNELS[k]
            for c in e["c"]: countries[c] = countries.get(c, 0) + 1
            for c in e.get("k", []): cats[c] = cats.get(c, 0) + 1
            self._hay[k] = _fold(" ".join([e["n"]] + [country_es(c) + " " + c for c in e["c"]]
                                          + [category_es(c) + " " + c for c in e.get("k", [])]))
        prev_country = self.combo_country.currentData(); prev_cat = self.combo_cat.currentData()
        for combo in (self.combo_country, self.combo_cat): combo.blockSignals(True); combo.clear()
        self.combo_country.addItem(f"🌍 Todos los países ({len(WORLD['list'])})", "")
        for c in sorted(countries, key=lambda x: _fold(country_es(x))):
            self.combo_country.addItem(f"{country_es(c)} ({countries[c]})", c)
        self.combo_cat.addItem("Todas las categorías", "")
        for c in sorted(cats, key=lambda x: _fold(category_es(x))):
            self.combo_cat.addItem(f"{category_es(c)} ({cats[c]})", c)
        if prev_country is None:
            # la primera vez se abre en el país del sistema (p. ej. España)
            try:
                from PyQt6.QtCore import QLocale
                prev_country = QLocale.territoryToString(QLocale.system().territory())
            except Exception:
                prev_country = ""
        i = self.combo_country.findData(prev_country); self.combo_country.setCurrentIndex(max(0, i))
        i = self.combo_cat.findData(prev_cat or ""); self.combo_cat.setCurrentIndex(max(0, i))
        for combo in (self.combo_country, self.combo_cat): combo.blockSignals(False)
        self.apply_filter()

    def apply_filter(self):
        terms = _fold(self.search.text()).split()
        country = self.combo_country.currentData() or ""
        cat = self.combo_cat.currentData() or ""
        hide_geo, hide_part, only_fav = self.chk_geo.isChecked(), self.chk_247.isChecked(), self.chk_fav.isChecked()
        source = WORLD["list"]
        if only_fav:
            source = [k for k in source if k in WORLD_FAVS] + sorted(k for k in WORLD_FAVS if k not in WORLD_CHANNELS)
        out = []
        for k in source:
            e = world_channel_info(k) or {}
            if country and country not in e.get("c", []): continue
            if cat and cat not in e.get("k", []): continue
            if hide_geo and e.get("g"): continue
            if hide_part and e.get("p"): continue
            if terms:
                hay = self._hay.get(k) or _fold(k)
                if not all(t in hay for t in terms): continue
            out.append(k)
        self.model.set_keys(out)
        if out: self.view.setCurrentIndex(self.model.index(0))
        self._update_status()

    def _update_status(self, msg=None):
        if msg: self.lbl_status.setText(msg); return
        if not WORLD["list"] and not WORLD["busy"]:
            self.lbl_status.setText("Sin lista de canales todavía."); return
        age = ""
        if WORLD["ts"]:
            h = int((time.time() - WORLD["ts"]) // 3600)
            age = " · lista de hoy" if h < 1 else (f" · lista de hace {h} h" if h < 48 else f" · lista de hace {h // 24} días")
        busy = " · ⏳ actualizando…" if WORLD["busy"] else ""
        self.lbl_status.setText(f"{len(self.model.keys)} canales{age}{busy}")

    def refresh_marks(self):
        self.model.refresh()

    # ── acciones ──
    def _selected_key(self):
        i = self.view.currentIndex()
        return self.model.data(i, Qt.ItemDataRole.UserRole) if i.isValid() else None

    def play_selected(self, key=None, new_tile=False):
        key = key or self._selected_key()
        if not key: return
        m = self.main
        if m.mv_active():
            if new_tile:
                t = m.mv.first_free() or m.mv.active
            else:
                # SIEMPRE a la pantalla resaltada ahora mismo. Antes iba a la pantalla desde la que se abrió esta
                # ventana: si después se elegía otra pantalla libre, el canal acababa en la de antes (ya ocupada)
                # y el resaltado saltaba a ella.
                t = m.mv.active if m.mv.active in m.mv.visible_tiles() else None
                self.set_target(t)
            m.mv.show_live(key, t)
        else:
            m.play_live(key)

    def toggle_fav_selected(self, key=None):
        key = key or self._selected_key()
        if not key: return
        if key in WORLD_FAVS:
            WORLD_FAVS.pop(key, None)
            self.main.toast.show_message("☆  Quitado de favoritos", self.main.video_stack)
        else:
            e = world_channel_info(key) or {}
            if not e.get("u"): return
            WORLD_FAVS[key] = {"u": e["u"], "n": e.get("n", key), "c": list(e.get("c", []))}
            self.main.toast.show_message("★  Añadido a favoritos (aparece en el botón «+»)", self.main.video_stack)
        if self.chk_fav.isChecked(): self.apply_filter()
        else: self.model.refresh()

    def _context_menu(self, pos):
        i = self.view.indexAt(pos)
        if not i.isValid(): return
        key = self.model.data(i, Qt.ItemDataRole.UserRole); e = world_channel_info(key) or {}
        menu = QMenu(self)
        menu.addAction("▶ Ver", lambda: self.play_selected(key))
        if self.main.mv_active():
            menu.addAction("▦ Ver en otra pantalla de la multivista", lambda: self.play_selected(key, new_tile=True))
        menu.addAction("☆ Quitar de favoritos" if key in WORLD_FAVS else "★ Añadir a favoritos",
                       lambda: self.toggle_fav_selected(key))
        menu.addSeparator()
        menu.addAction("📋 Copiar enlace", lambda: QApplication.clipboard().setText(e.get("u", "")))
        menu.exec(self.view.viewport().mapToGlobal(pos))

    def keyPressEvent(self, e):
        # Intro ya lo gestionan la lista y el buscador: que no cierre la ventana como en un diálogo normal
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter): return
        super().keyPressEvent(e)


class WebcamDialog(QDialog):
    """
    Ventana (no modal) de 📷 webcams en directo de todo el mundo: a la izquierda se elige un lugar (lugares
    populares, los países por continentes o cualquier sitio escrito) y a la derecha salen TODAS las webcams que
    estén emitiendo ahora mismo allí, las más vistas primero. Doble clic (o Intro) para verla en el reproductor
    o, con la multivista, en la pantalla resaltada.
    """
    FAVS = "★ Mis webcams favoritas"
    POPULAR = "⭐ Lugares populares"
    CITIES = "🏙 Ciudades del mundo"

    def __init__(self, main):
        super().__init__(main)
        self.main = main; self.tile = None; self.th = None; self.cams = []; self.place = None
        self._cache = {}; self._play_gen = 0
        self.setWindowTitle("📷 Webcams en directo de todo el mundo")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(980, 640)
        lay = QHBoxLayout(self)
        # ── izquierda: dónde ──
        left = QVBoxLayout()
        self.place_edit = QLineEdit(); self.place_edit.setPlaceholderText("✍  Escribe cualquier lugar (ciudad, isla, playa…)")
        self.place_edit.setClearButtonEnabled(True)
        self.place_edit.returnPressed.connect(self.search_typed)
        b_go = _role(QPushButton("🔎"), "live"); b_go.setFixedWidth(40); b_go.setToolTip("Buscar webcams en ese lugar")
        b_go.clicked.connect(self.search_typed)
        r = QHBoxLayout(); r.addWidget(self.place_edit, 1); r.addWidget(b_go); left.addLayout(r)
        self.combo = QComboBox()
        self.combo.addItems([self.POPULAR, self.CITIES] + [g for g, _s in WEBCAM_WORLD] + [self.FAVS])
        self.combo.currentTextChanged.connect(self._fill_regions)
        left.addWidget(self.combo)
        self.regions = QListWidget()
        self.regions.itemClicked.connect(self._region_chosen)
        self.regions.itemActivated.connect(self._region_chosen)
        left.addWidget(self.regions, 3)
        # continente → país → ciudad: al elegir un país salen debajo sus ciudades
        self.lbl_cities = QLabel(""); self.lbl_cities.setStyleSheet("font-weight: 700;"); self.lbl_cities.setWordWrap(True)
        left.addWidget(self.lbl_cities)
        self.cities = QListWidget()
        self.cities.itemClicked.connect(self._region_chosen)
        self.cities.itemActivated.connect(self._region_chosen)
        left.addWidget(self.cities, 2)
        self.lbl_cities.hide(); self.cities.hide()
        lay.addLayout(left, 1)
        # ── derecha: las webcams encontradas ──
        right = QVBoxLayout()
        self.lbl_title = QLabel("Elige un lugar a la izquierda o escribe uno arriba")
        self.lbl_title.setStyleSheet("font-weight: 700; font-size: 14px;"); self.lbl_title.setWordWrap(True)
        right.addWidget(self.lbl_title)
        self.filter = QLineEdit(); self.filter.setPlaceholderText("🔎  Filtrar las webcams encontradas (playa, puerto, nieve…)")
        self.filter.setClearButtonEnabled(True); self.filter.textChanged.connect(lambda _t: self._refill())
        right.addWidget(self.filter)
        self.list = QListWidget(); self.list.setUniformItemSizes(True)
        self.list.itemActivated.connect(lambda _it: self.play_selected())
        right.addWidget(self.list, 1)
        legend = QLabel("Doble clic o Intro para verla  ·  🔴 en directo ahora  ·  👁 personas viéndola  ·  "
                        "Son webcams públicas emitidas en YouTube: alguna puede cortarse o dejar de emitir.")
        legend.setWordWrap(True); legend.setStyleSheet("color: #8D6E63; font-size: 11px;"); right.addWidget(legend)
        r3 = QHBoxLayout()
        self.lbl_status = QLabel(""); self.lbl_status.setWordWrap(True)
        self.btn_again = _role(QPushButton("🔄 Buscar de nuevo"), "info"); self.btn_again.clicked.connect(lambda: self.search(*self.place, force=True, toks=getattr(self, "_place_toks", None),
                                                           country=getattr(self, "_country", None)) if self.place else None)
        self.btn_fav = _role(QPushButton("★ Favorita"), "violet"); self.btn_fav.clicked.connect(self.toggle_fav)
        self.btn_play = _role(QPushButton("▶ Ver"), "live"); self.btn_play.clicked.connect(lambda: self.play_selected())
        b_close = QPushButton("Cerrar"); b_close.clicked.connect(self.close)
        r3.addWidget(self.lbl_status, 1)
        for b in (self.btn_again, self.btn_fav, self.btn_play, b_close): r3.addWidget(b)
        right.addLayout(r3)
        lay.addLayout(right, 2)
        self._fill_regions(self.combo.currentText())

    # ── destino (pantalla de la multivista) ──
    def set_target(self, tile):
        self.tile = tile
        self.setWindowTitle("📷 Webcams en directo de todo el mundo" + (f"  →  pantalla {tile.idx + 1}" if tile is not None else ""))
    def open_for(self, tile=None):
        self.set_target(tile); self.show(); self.raise_(); self.activateWindow()

    # ── lugares ──
    def _fill_regions(self, group):
        self.regions.clear()
        if hasattr(self, "cities"): self._fill_cities(None)
        if group == self.FAVS:
            self.place = None; self._tokens = set()
            self.lbl_title.setText(f"★ Tus webcams favoritas ({len(WEBCAM_FAVS)})")
            self.cams = [{"id": k, "t": v.get("t", k), "c": v.get("c", ""), "v": 0, "r": v.get("r", "")}
                         for k, v in WEBCAM_FAVS.items()]
            self._refill()
            self.lbl_status.setText("" if WEBCAM_FAVS else "Aún no tienes favoritas: elige una webcam y pulsa «★ Favorita».")
            return
        if group == self.CITIES:   # ciudades por país (España primero), cada una con su país
            orden = {"España": "0"}; antes = None
            for es, aliases, pais in sorted(WEBCAM_CITIES, key=lambda c: (orden.get(c[2], "1") + _fold(c[2]), _fold(c[0]))):
                if antes is not None and pais != antes:   # un hueco en blanco entre un país y el siguiente
                    hueco = QListWidgetItem(""); hueco.setFlags(Qt.ItemFlag.NoItemFlags); self.regions.addItem(hueco)
                antes = pais
                query, toks = webcam_city(es, aliases)
                it = QListWidgetItem(f"{es}  ·  {pais}"); it.setData(Qt.ItemDataRole.UserRole, (es, query, toks, pais))
                self.regions.addItem(it)
            return
        pairs = WEBCAM_POPULAR if group == self.POPULAR else webcam_regions(group)
        for es, en in pairs:
            it = QListWidgetItem(es); it.setData(Qt.ItemDataRole.UserRole, (es, en)); self.regions.addItem(it)
    def _region_chosen(self, it):
        d = it.data(Qt.ItemDataRole.UserRole)
        if not d: return
        pais = d[3] if len(d) > 3 else None
        if it.listWidget() is self.regions:
            grupo = self.combo.currentText()
            if grupo not in (self.POPULAR, self.CITIES, self.FAVS):   # un país
                self._fill_cities(d[0]); pais = d[0]
            elif grupo != self.CITIES:
                self._fill_cities(None)
        self.search(d[0], d[1], toks=d[2] if len(d) > 2 else None, country=pais)

    def _fill_cities(self, country_es):
        """Ciudades del país elegido (debajo de la lista de países)."""
        self.cities.clear()
        if not country_es:
            self.lbl_cities.hide(); self.cities.hide(); return
        cs = sorted((c for c in WEBCAM_CITIES if c[2] == country_es), key=lambda c: _fold(c[0]))
        for es, aliases, _pais in cs:
            query, toks = webcam_city(es, aliases)
            it = QListWidgetItem(f"🏙 {es}"); it.setData(Qt.ItemDataRole.UserRole, (es, query, toks, country_es)); self.cities.addItem(it)
        self.lbl_cities.setText(f"🏙 Ciudades de {country_es}" if cs else
                                f"🏙 Para una ciudad de {country_es}, escríbela arriba ✍")
        self.lbl_cities.show(); self.cities.setVisible(bool(cs))
    def search_typed(self):
        txt = self.place_edit.text().strip()
        if txt: self.search(txt, txt)

    # ── búsqueda ──
    def search(self, es, en, force=False, toks=None, country=None):
        if self.th is not None and self.place == (es, en) and not force: return   # (ya se está buscando ahí)
        if self.th is not None:
            self.th.stop(); self.th = None
        self.place = (es, en); self.filter.clear(); self._country = country
        self._tokens = set(toks) if toks else webcam_place_tokens(es, en); self._place_toks = toks
        cached = self._cache.get(en.lower())
        if cached and not force and time.time() - cached[0] < 600:
            self.cams = list(cached[1]); self._refill()
            self.lbl_title.setText(f"📷 Webcams en directo · {es}")
            n_rel = sum(1 for c in self.cams if self._relevant(c))
            self.lbl_status.setText(f"{n_rel} webcams en directo de {es} (buscadas hace {int((time.time() - cached[0]) // 60)} min)")
            return
        self.cams = []; self._refill()
        self.lbl_title.setText(f"📷 Webcams en directo · {es}")
        self.lbl_status.setText(f"🔎 Buscando todas las webcams en directo de {es}…")
        th = WebcamSearchThread(es, en, self); self.th = th
        th.found.connect(lambda cams, t=th: t is self.th and self._add(cams))
        th.progress.connect(lambda k, n, t=th: t is self.th and self.lbl_status.setText(
            f"🔎 Buscando en {es}… {sum(1 for c in self.cams if self._relevant(c))} en directo ({k}/{n} búsquedas)"))
        th.done.connect(lambda total, err, t=th: t is self.th and self._done(es, en, total, err))
        th.finished.connect(th.deleteLater)
        th.start()
    def _add(self, cams):
        self.cams.extend(cams); self._refill()
    def _done(self, es, en, total, err):
        self.th = None
        if err and not total:
            self.lbl_status.setText(f"⚠ No se pudo buscar: {webcam_error_hint(err)}. ¿Hay internet?")
            return
        self._cache[en.lower()] = (time.time(), list(self.cams))
        n_rel = sum(1 for c in self.cams if self._relevant(c))
        self.lbl_status.setText(f"✔ {n_rel} webcams en directo de {es}" if n_rel else
                                f"Ahora mismo no hay webcams en directo de {es} (prueba con el país o una ciudad cercana)")

    def _relevant(self, cam):
        """¿Menciona el lugar buscado (título, canal o descripción)? YouTube mezcla en los resultados directos
        muy vistos de otros sitios: esos van al final, separados."""
        toks = getattr(self, "_tokens", None)
        return True if not toks else webcam_matches_place(cam, toks, getattr(self, "_country", None))

    def _refill(self):
        txt = _fold(self.filter.text().strip())
        cur = self.list.currentItem(); cur_cam = cur.data(Qt.ItemDataRole.UserRole) if cur else None
        cur_id = cur_cam["id"] if cur_cam else None
        self.list.setUpdatesEnabled(False); self.list.clear()
        shown = [c for c in sorted(self.cams, key=lambda c: -c.get("v", 0))
                 if not txt or txt in _fold(c["t"] + " " + c.get("c", "") + " " + c.get("d", ""))]
        # SOLO las del lugar elegido: las demás que devuelve YouTube (directos muy vistos de cualquier parte del
        # mundo) ya no se enseñan, ni siquiera aparte
        rel = [c for c in shown if self._relevant(c)]; oth = []
        def add(cam):
            fav = "★ " if cam["id"] in WEBCAM_FAVS else ""
            extra = (f"   ·   {cam['c']}" if cam.get("c") else "") + (f"   ·   👁 {cam['v']:,}".replace(",", ".") if cam.get("v") else "")
            it = QListWidgetItem(f"{fav}🔴 {cam['t']}{extra}"); it.setData(Qt.ItemDataRole.UserRole, cam)
            it.setToolTip(f"{cam['t']}\n{cam.get('c', '')}")
            self.list.addItem(it)
            if cam["id"] == cur_id: self.list.setCurrentItem(it)
        for cam in rel: add(cam)
        if oth:
            sep = QListWidgetItem("──  Otras webcams en directo que también salen al buscar (pueden ser de otros lugares)  ──")
            sep.setFlags(Qt.ItemFlag.NoItemFlags); f = sep.font(); f.setItalic(True); sep.setFont(f)
            self.list.addItem(sep)
            for cam in oth: add(cam)
        self.list.setUpdatesEnabled(True)

    # ── ver ──
    def _selected(self):
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None
    def play_selected(self, cam=None):
        cam = cam or self._selected()
        if not cam: return
        m = self.main
        # en la multivista va a la pantalla RESALTADA al elegirla (como el buscador de TV del mundo)
        tile = (m.mv.active if m.mv.active in m.mv.visible_tiles() else None) if m.mv_active() else None
        if m.mv_active(): self.set_target(tile)
        name = webcam_channel_name(cam); WEBCAM_IDS[name] = cam["id"]
        self._play_gen += 1; gen = self._play_gen
        self.lbl_status.setText(f"⏳ Abriendo «{cam['t'][:60]}»…")
        def ready(url):
            if gen != self._play_gen: return   # se eligió otra mientras tanto
            if not url:
                self.lbl_status.setText(f"⚠ No se pudo abrir esta webcam: {webcam_error_hint(WEBCAM_LAST_ERROR['msg'])}"); return
            TEMP_LIVE_CHANNELS[name] = [url]
            if m.mv_active():
                t = tile if (tile is not None and tile in m.mv.visible_tiles()) else m.mv.active
                m.mv.show_live(name, t)
                self.lbl_status.setText(f"▶ En la pantalla {t.idx + 1}: {cam['t'][:60]}")
            else:
                m.play_live(name)
                self.lbl_status.setText(f"▶ Viendo: {cam['t'][:70]}")
        run_in_background(lambda: resolve_webcam(cam["id"]), ready)

    def toggle_fav(self):
        cam = self._selected()
        if not cam: return
        if cam["id"] in WEBCAM_FAVS:
            WEBCAM_FAVS.pop(cam["id"], None)
            if self.combo.currentText() == self.FAVS: self.cams = [c for c in self.cams if c["id"] != cam["id"]]
        else:
            WEBCAM_FAVS[cam["id"]] = {"t": cam["t"], "c": cam.get("c", ""), "r": (self.place or ("", ""))[0]}
        self._refill()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter): return   # (Intro lo gestionan la lista y los buscadores)
        super().keyPressEvent(e)
    def closeEvent(self, e):
        if self.th is not None: self.th.stop(); self.th = None
        super().closeEvent(e)


class UltraPlayerUltimate(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        _scr = QApplication.primaryScreen()
        if _scr is not None:
            _av = _scr.availableGeometry()
            _w, _h = min(1220, _av.width() - 20), min(800, _av.height() - 40)
            self.resize(_w, _h)
            self.move(_av.left() + (_av.width() - _w) // 2, _av.top() + max(0, (_av.height() - _h - 32) // 2))
        else:
            self.resize(1220, 800)
        self.setAcceptDrops(True); self.setMouseTracking(True)

        self.playlist = []; self.filtered_list = []; self.favorites = set(); self.fav_folders = {}
        self.current_index = -1; self.duration = 0; self.video_markers = {}; self.subtitles = []; self.playback_history = {}
        self.marker_names = {}           # {ruta: {ms: "etiqueta"}}
        self.mv_profiles = {}            # {nombre: estado_multivista}
        self.is_random = False; self.loop_mode = 0
        self.ab_a = None; self.ab_b = None
        self.sub_offset_ms = 0; self.subs_enabled = True; self.current_sub_path = None
        self._saved_volume = 70; self._saved_muted = False; self._saved_sort = "Orden normal"
        self._saved_playlist_paths = []; self._saved_last_path = None
        self._dark_mode = False; self._always_on_top = False
        self._pan_dragging = False; self._pan_last_gp = None
        self._live_recorder = None
        self._clip_rec = None        # grabación del vídeo del disco en curso: {"path", "start", "tile"}
        self.size_filter = {'min_val': 0, 'min_unit': 'MB', 'max_val': 0, 'max_unit': 'MB'}
        self.shortcuts_map = {
            "Reproducir/Pausa": "Space", "Pantalla Completa": "F11", "Siguiente": "N", "Anterior": "P",
            "Marcador": "M", "Ocultar Panel": "Tab", "Salir": "Esc",
            "Fotograma Atrás": "Q", "Bucle A-B": "B", "Girar 90°": "R", "Detener": "S"
        }
        
        self.was_playing_before_drag = False
        self.frames_dialog = None
        self.ms_per_frame = 41

        self.current_path = None
        self._pending_seek = None
        self._seek_armed = False
        self._resume_offer = None
        self._tools_collapsed = False
        self._mv_count = 4
        self._fit_mode = "original"
        # TV en directo
        self.live_channel = None
        self._world_dlg = None
        self._webcam_dlg = None
        self.resume_banner = ResumeBanner(self)
        self.resume_banner.clicked_resume.connect(self._resume_playback)
        self._invalid_streak = 0
        self._random_back = []
        self._shortcuts = []
        self._sub_starts = []
        self._subs_geom = None
        self._last_sub_text = None
        self._scan_thread = None
        self._scan_target = None; self._scan_acc = []; self._scan_play_first = False
        self._scan_select = None; self._scan_label_txt = ""; self._restoring = False
        # Pantalla completa
        self._last_fs_toggle = 0.0
        self._was_maximized = False
        self._sidebar_was_visible = True
        self._last_mouse_gp = None
        self._cursor_hidden = False
        self._last_press_t = 0.0
        self._last_press_pos = None
        # Vídeos que Qt no sabe decodificar en este equipo (AV1...)
        self._compat_thread = None
        self._compat_hls = None
        self._compat_known_dur = 0
        self._compat_failed = set()
        self._audio_gated = False; self._gate_vol = None
        self._codec_of = {}
        self._probes = set()
        self._compat_watch_path = None; self._compat_ticks = 0; self._compat_novideo = 0; self._compat_loaded_t = 0
        global COMPAT
        if COMPAT is None: COMPAT = CompatManager()
        clean_stale_compat_work()
        self._compat_timer = QTimer(self); self._compat_timer.setInterval(400)
        self._compat_timer.timeout.connect(self._compat_check)

        self._load_state(); self._setup_ui(); self._setup_player()
        self.video_box.on_frames = lambda: self._gate_audio(False)
        self.subs_overlay = SubtitleOverlay(self); self.subs_overlay.set_anchor(self.video_stack)
        self.toast = Toast(self)
        self.last_snapshot = None
        self.mv.set_count(self._mv_count)
        self.hide_timer = QTimer(self); self.hide_timer.setInterval(3000)
        self.hide_timer.timeout.connect(self.hide_controls_fs); self.controls_hidden = False
        self._apply_shortcuts()
        self._seek_pending_value = None
        self._seek_throttle = QTimer(self); self._seek_throttle.setSingleShot(True); self._seek_throttle.setInterval(80)
        self._seek_throttle.timeout.connect(self._flush_seek)
        self._search_timer = QTimer(self); self._search_timer.setSingleShot(True); self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self.filter_list)
        QApplication.instance().installEventFilter(self)
        self.apply_theme(self._dark_mode)
        if self._always_on_top:
            self.set_always_on_top(True, show_toast=False)
        self.update_fav_folder_combo()
        self._fix_time_label_width()
        self._restore_saved_session()
        logging.info(f"{APP_NAME} listo en {'macOS ' + platform.mac_ver()[0] if IS_MAC else platform.system()}.")

    def _restore_saved_session(self):
        """Restaura volumen, orden, modos y la última lista de reproducción guardada."""
        self.vol.setValue(max(0, min(100, int(self._saved_volume))))
        if self._saved_muted:
            self.audio.setMuted(True); self.btn_mute.setText("🔇"); self.vol.setEnabled(False)
        else:
            self.audio.setVolume(self.vol.value() / 100.0)
        self._refresh_mode_buttons()
        if self.combo_sort.findText(self._saved_sort) != -1:
            self.combo_sort.blockSignals(True)
            self.combo_sort.setCurrentText(self._saved_sort)
            self.combo_sort.blockSignals(False)
        # PRIVACIDAD: la lista de vídeos NO se recupera al abrir (antes se veían los últimos vídeos que había
        # reproducido la persona anterior). Cada vez que se abre, la lista empieza vacía.

    def open_from_args(self, args):
        """Abre archivos o carpetas pasados por línea de comandos ('Abrir con...' en Windows)."""
        if not args: return
        vids, subs, dirs = [], [], []
        for a in args:
            if not a or a.startswith("-"): continue
            if a.startswith(("http://", "https://")) and ".m3u8" in a.lower():
                TEMP_LIVE_CHANNELS["Directo Externo"] = [a]
                self.play_live("Directo Externo")
                return
            if os.path.isdir(a):
                dirs.append(a)
            elif os.path.isfile(a):
                low = a.lower()
                if low.endswith(SUB_EXTENSIONS): subs.append(a)
                elif low.endswith(EXTENSIONS): vids.append(a)
        if dirs:   # carpetas: se leen en segundo plano (con progreso) y se empieza por el primer vídeo
            self._start_scan(folders=dirs, files=vids, play_first=True)
        elif vids:
            self.add_files(vids)
            idx = self._index_of(vids[0])
            if idx != -1: self.load_media(idx)
        if subs and self.current_path:
            self.load_subtitle_file(subs[0])

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dropEvent(self, e: QDropEvent):
        if not e.mimeData().hasUrls():
            super().dropEvent(e); return
        vids, subs, dirs = [], [], []
        for u in e.mimeData().urls():
            if u.isLocalFile():
                p = os.path.normpath(u.toLocalFile())
                if os.path.isdir(p):
                    dirs.append(p)
                elif os.path.isfile(p):
                    low = p.lower()
                    if low.endswith(SUB_EXTENSIONS): subs.append(p)
                    elif low.endswith(EXTENSIONS): vids.append(p)
            else:
                s_url = u.toString()
                if s_url.startswith(("http://", "https://")):
                    TEMP_LIVE_CHANNELS["Stream Arrastrado"] = [s_url]
                    self.play_live("Stream Arrastrado")
                    e.acceptProposedAction(); return
        if subs:
            self.load_subtitle_file(subs[0])
            self.toast.show_message(f"💬  Subtítulos cargados: {os.path.basename(subs[0])}", self.video_stage)
        if dirs:   # carpetas arrastradas: se leen en segundo plano, con progreso
            if self.mv_active():
                gp = self.mapToGlobal(e.position().toPoint())
                tile = self.mv.tile_at(gp) or self._mv_target_tile()
                self._start_scan(folders=dirs, files=vids,
                                 target=(tile, os.path.basename(os.path.normpath(dirs[0]))))
            else:
                self._start_scan(folders=dirs, files=vids, play_first=True)
        elif vids:
            if self.mv_active():
                gp = self.mapToGlobal(e.position().toPoint())
                tile = self.mv.tile_at(gp) or self._mv_target_tile()
                self._mv_add_paths(tile, vids)
            else:
                self.add_files(vids)
                idx = self._index_of(vids[0])
                if idx != -1: self.load_media(idx)
                self.toast.show_message(f"➕  {len(vids)} vídeo(s) añadido(s)", self.video_stage)
        e.acceptProposedAction()

    def apply_theme(self, dark: bool):
        global DARK_MODE_ACTIVE, STYLE_SHEET
        self._dark_mode = bool(dark)
        DARK_MODE_ACTIVE = self._dark_mode
        STYLE_SHEET = get_active_stylesheet()
        app = QApplication.instance()
        if app is not None:
            pal = QPalette()
            if self._dark_mode:
                cols = [(QPalette.ColorRole.Window, "#1E1814"), (QPalette.ColorRole.WindowText, "#F5E6D8"),
                        (QPalette.ColorRole.Base, "#261E18"), (QPalette.ColorRole.AlternateBase, "#2D231C"),
                        (QPalette.ColorRole.Text, "#F5E6D8"), (QPalette.ColorRole.Button, "#2D231C"),
                        (QPalette.ColorRole.ButtonText, "#F5D7B8"), (QPalette.ColorRole.Highlight, "#E2620A"),
                        (QPalette.ColorRole.HighlightedText, "#FFFFFF"), (QPalette.ColorRole.ToolTipBase, "#2A211B"),
                        (QPalette.ColorRole.ToolTipText, "#F5E6D8"), (QPalette.ColorRole.PlaceholderText, "#8A7463")]
            else:
                cols = [(QPalette.ColorRole.Window, "#FFF3E6"), (QPalette.ColorRole.WindowText, "#3B2414"),
                        (QPalette.ColorRole.Base, "#FFFFFF"), (QPalette.ColorRole.AlternateBase, "#FFF6EE"),
                        (QPalette.ColorRole.Text, "#3B2414"), (QPalette.ColorRole.Button, "#FFFFFF"),
                        (QPalette.ColorRole.ButtonText, "#7A3E0C"), (QPalette.ColorRole.Highlight, "#F57C00"),
                        (QPalette.ColorRole.HighlightedText, "#FFFFFF"), (QPalette.ColorRole.ToolTipBase, "#FFFFFF"),
                        (QPalette.ColorRole.ToolTipText, "#3B2414"), (QPalette.ColorRole.PlaceholderText, "#B89A84")]
            for role, col in cols:
                pal.setColor(role, QColor(col))
            app.setPalette(pal)
            app.setStyleSheet(STYLE_SHEET)
        self.setStyleSheet(STYLE_SHEET)
        if hasattr(self, "btn_theme"):
            self.btn_theme.setText("☀" if self._dark_mode else "🌙")
            self.btn_theme.setToolTip("Cambiar a tema claro" if self._dark_mode else "Cambiar a tema oscuro (Modo Noche)")
            _set_active(self.btn_theme, self._dark_mode)
        if hasattr(self, "mv"):
            for t in self.mv.tiles:
                t._style(); t.update_info()
        if hasattr(self, "_time_css") and not self.live_channel:
            self.lbl_time.setStyleSheet(self._time_css + f" color: {'#F5E6D8' if self._dark_mode else '#3B2414'};")

    def toggle_theme(self):
        self.apply_theme(not self._dark_mode)
        self.toast.show_message("🌙  Modo Noche activado" if self._dark_mode else "☀  Modo Claro activado", self.video_stage, ms=1300)

    def set_always_on_top(self, on: bool, show_toast=True):
        self._always_on_top = bool(on)
        was_fs = self.isFullScreen()
        was_max = self.isMaximized()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._always_on_top)
        if was_fs: self.showFullScreen()
        elif was_max: self.showMaximized()
        else: self.show()
        if hasattr(self, "btn_pin"):
            _set_active(self.btn_pin, self._always_on_top)
            self.btn_pin.setToolTip("Siempre encima: ACTIVADO (clic para desactivar)" if self._always_on_top else "Mantener ventana siempre encima de las demás")
        if show_toast:
            self.toast.show_message("📌  Ventana fijada siempre encima" if self._always_on_top else "📌  Ventana normal", self.video_stage, ms=1300)

    def _time_text_color(self):
        return "#F5E6D8" if self._dark_mode else "#3B2414"

    def _fix_time_label_width(self):
        self.lbl_time.ensurePolished()
        fm = self.lbl_time.fontMetrics()
        ancha = max("0123456789", key=fm.horizontalAdvance)
        muestra = "0:00:00 / 0:00:00".replace("0", ancha)
        ancho = fm.horizontalAdvance(muestra) + 8
        self._time_css = f"min-width: {ancho}px; max-width: {ancho}px;"
        self.lbl_time.setStyleSheet(self._time_css + f" color: {self._time_text_color()};")
        self.lbl_time.setFixedWidth(ancho)
        self.lbl_time.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def _setup_ui(self):
        self.central_widget = QWidget(); self.setCentralWidget(self.central_widget); self.central_widget.setMouseTracking(True)
        self.main_layout = QHBoxLayout(self.central_widget); self.main_layout.setContentsMargins(0,0,0,0); self.main_layout.setSpacing(0)

        # ── Zona de vídeo ──
        self.video_container = QWidget(); self.video_container.setMouseTracking(True)
        self.video_layout = QVBoxLayout(self.video_container); self.video_layout.setContentsMargins(0,0,0,0); self.video_layout.setSpacing(0)

        self.video_stack = QWidget(); self.video_stack.setObjectName("VideoStack")
        self.video_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.video_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        stack_l = QVBoxLayout(self.video_stack); stack_l.setContentsMargins(0,0,0,0)
        self.video_box = FitVideoBox(); self.video_box.set_fit_mode(self._fit_mode)
        self.video_widget = self.video_box.video; stack_l.addWidget(self.video_box)
        self.lbl_subs = QLabel(self.video_widget); self.lbl_subs.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_subs.setStyleSheet("color: white; font-size: 24px; font-weight: bold; background: transparent; padding: 5px;")
        self.lbl_subs.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents); self.lbl_subs.hide()
        self.video_stage = QStackedWidget()
        self.video_stage.addWidget(self.video_stack)
        self.mv = MultiViewPanel(self)
        self.video_stage.addWidget(self.mv)
        self.video_layout.addWidget(self.video_stage)

        # ── Barra de controles ──
        self.controls_widget = QFrame(); self.controls_widget.setObjectName("ControlsBar")
        self.controls_widget.setMouseTracking(True); self.controls_widget.setFixedHeight(108)

        ctrl_vbox = QVBoxLayout(self.controls_widget); ctrl_vbox.setContentsMargins(14,8,14,10); ctrl_vbox.setSpacing(6)

        # Fila 1: tiempo + barra de progreso + saltos rápidos 1-4
        row_time = QHBoxLayout(); row_time.setSpacing(10)
        self.lbl_time = QLabel("00:00 / 00:00"); self.lbl_time.setObjectName("TimeLabel")
        self.slider = ClickableSlider(Qt.Orientation.Horizontal)

        self.slider.sliderPressed.connect(self.seek_start)
        self.slider.sliderMoved.connect(self.seek_move)
        self.slider.sliderReleased.connect(self.seek_end)
        self.slider.marker_jump.connect(self._on_marker_jump)
        self.slider.marker_rename.connect(self._on_marker_rename)
        self.slider.marker_delete.connect(self._on_marker_delete)
        self.slider.marker_clear_all.connect(self._on_marker_clear_all)
        self.slider.marker_set_ab.connect(self._on_marker_set_ab)

        row_time.addWidget(self.lbl_time); row_time.addWidget(self.slider, 1)
        self.seg_buttons = []
        for i in range(1, 5):
            b = _role(QPushButton(f"{i}"), "seg"); b.setFixedSize(24, 22); self.seg_buttons.append(b)
            b.setToolTip(f"Saltar al {(i-1)*25}% del vídeo (tecla {i})")
            b.clicked.connect(lambda _, x=i: self.seek_segment(x)); row_time.addWidget(b)
        ctrl_vbox.addLayout(row_time)

        # Fila 2: velocidad | transporte | modos | herramientas | sonido
        row_btns = QHBoxLayout(); row_btns.setSpacing(5)
        self.combo_speed = QComboBox(); self.combo_speed.addItems(["0.3x", "0.5x", "1.0x", "1.5x", "2.0x", "3.0x", "5.0x", "7.5x", "10x", "15x"])
        self.combo_speed.setFixedWidth(76); self.combo_speed.setToolTip("Velocidad de reproducción")
        self.combo_speed.setCurrentIndex(2); self.combo_speed.currentTextChanged.connect(self.set_speed); row_btns.addWidget(self.combo_speed)
        row_btns.addStretch(1)

        btns = [("prev", "⏮", None, self.prev_video, "transport", "Anterior"),
                ("frame_back", "-F", None, self.step_frame_back, "transport", "Retroceder un fotograma (tecla Q)"),
                ("play", "▶", None, self.play_pause, "play", "Reproducir / Pausa"),
                ("stop", "⏹", None, self.stop_video, "transport", "Detener: parar y salir del vídeo o de la TV (tecla S)"),
                ("frame", "F", None, self.step_frame, "transport", "Avanzar un fotograma (tecla E)"),
                ("next", "⏭", None, self.next_video, "transport", "Siguiente"),
                None,
                ("rnd", "", make_icon("shuffle", self.MODE_OFF), self.toggle_random, "toggle", "Aleatorio: desactivado"),
                ("loop", "", make_icon("repeat", self.MODE_OFF), self.toggle_loop, "toggle", "Repetición: desactivada"),
                ("ab", "A⇄B", None, self.cycle_ab_loop, "toggle", "Bucle A-B: repetir tramo entre dos puntos (tecla B)"),
                None,
                ("snap", "", make_icon("camera", "#5E35B1"), self.snapshot, "tool", "Captura de pantalla (se guarda al instante)"),
                ("mark", "", make_icon("marker", "#7E57C2"), self.add_marker, "tool", "Añadir marcador en este punto (clic der en marcador para editar)"),
                ("fav", "", make_icon("star", "#7E57C2"), self.toggle_fav, "tool", "Favorito")]
        self.btn_play_ref, self.btn_fav_ref, self.btn_rnd_ref, self.btn_loop_ref, self.btn_ab_ref = None, None, None, None, None

        for entry in btns:
            if entry is None:
                row_btns.addSpacing(8); continue
            key, txt, icon, func, role, tip = entry
            b = _role(QPushButton(txt), role); b.clicked.connect(func); b.setToolTip(tip)
            if icon is not None: b.setIcon(icon); b.setIconSize(QSize(20, 20))
            if key == "ab": b.setStyleSheet("font-size: 11px; font-weight: 700;")
            if role == "play": b.setFixedSize(46, 46)
            else: b.setFixedSize(36, 36)
            row_btns.addWidget(b)

            if key == "play": self.btn_play_ref = b
            if key == "stop": self.btn_stop_ref = b
            if key == "fav": self.btn_fav_ref = b
            if key == "rnd": self.btn_rnd_ref = b
            if key == "loop": self.btn_loop_ref = b
            if key == "ab": self.btn_ab_ref = b

        row_btns.addStretch(1)
        self.btn_mute = _role(QPushButton("🔊"), "sound"); self.btn_mute.setFixedSize(36, 36); self.btn_mute.setToolTip("Silenciar")
        self.btn_mute.clicked.connect(self.toggle_mute); row_btns.addWidget(self.btn_mute)
        self.vol = QSlider(Qt.Orientation.Horizontal); self.vol.setRange(0,100); self.vol.setValue(70); self.vol.setFixedWidth(84); self.vol.setToolTip("Volumen (o rueda del ratón sobre el vídeo)")
        self.vol.valueChanged.connect(lambda v: self.mv.set_volume(v) if self.mv_active()
                                      else (self.audio.setVolume(v/100) if not self.audio.isMuted() else None))
        row_btns.addWidget(self.vol)

        self.btn_tracks = _role(QPushButton("💬"), "sound"); self.btn_tracks.setFixedSize(36, 36)
        self.btn_tracks.setToolTip("Pistas de audio, subtítulos (.srt/.vtt/internos) y sincronización (G / H)")
        self.tracks_menu = QMenu(self)
        self.tracks_menu.aboutToShow.connect(self._populate_tracks_menu)
        self.btn_tracks.clicked.connect(lambda: self.tracks_menu.exec(
            self.btn_tracks.mapToGlobal(QPoint(0, -self.tracks_menu.sizeHint().height()))))
        row_btns.addWidget(self.btn_tracks)

        self.btn_fit = _role(QPushButton("⧉"), "sound"); self.btn_fit.setFixedSize(36, 36)
        self.btn_fit.setToolTip("Formato del vídeo, Zoom (Ctrl+Rueda), Giro 90° (R) y Espejo")
        self.fit_menu = QMenu(self); self._fit_acts = {}
        for mode in FIT_MODES:
            a = self.fit_menu.addAction(FIT_LABELS[mode], lambda _c=False, md=mode: self.set_fit(md))
            a.setCheckable(True); self._fit_acts[mode] = a
        self.fit_menu.addSeparator()
        self.fit_menu.addAction("🔍 Acercar Zoom +25 % (Ctrl+Rueda arriba)", lambda: self.adjust_zoom(0.25))
        self.fit_menu.addAction("🔍 Alejar Zoom -25 % (Ctrl+Rueda abajo)", lambda: self.adjust_zoom(-0.25))
        self.fit_menu.addAction("🔍 Restablecer Zoom 100 % (Ctrl+0)", lambda: self.reset_video_zoom())
        self.fit_menu.addSeparator()
        self.fit_menu.addAction("🔄 Girar vista / captura 90° (R)", self.rotate_video_90)
        self.act_mirror = self.fit_menu.addAction("🪞 Espejo horizontal (en capturas)", self.toggle_video_mirror)
        self.act_mirror.setCheckable(True)
        self.fit_menu.aboutToShow.connect(self._on_fit_menu_show)
        self.btn_fit.clicked.connect(lambda: self.fit_menu.exec(
            self.btn_fit.mapToGlobal(QPoint(0, -self.fit_menu.sizeHint().height()))))
        row_btns.addWidget(self.btn_fit)
        self.btn_mv = _role(QPushButton("▦"), "sound"); self.btn_mv.setFixedSize(36, 36)
        self.btn_mv.setToolTip("Multivista: hasta 12 pantallas a la vez (Ctrl+Shift+M)")
        self.btn_mv.clicked.connect(self.toggle_multiview); row_btns.addWidget(self.btn_mv)
        self.btn_fs = _role(QPushButton("⛶"), "sound"); self.btn_fs.setFixedSize(36, 36); self.btn_fs.setToolTip("Pantalla completa")
        self.btn_fs.clicked.connect(self.toggle_fullscreen); row_btns.addWidget(self.btn_fs); ctrl_vbox.addLayout(row_btns)

        self.video_layout.addWidget(self.controls_widget)

        # ── Panel lateral ──
        self.sidebar = QWidget(); self.sidebar.setObjectName("Sidebar")
        self.sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.sidebar.setMinimumWidth(300); self.sidebar.setMaximumWidth(380)
        side_layout = QVBoxLayout(self.sidebar); side_layout.setContentsMargins(12,12,12,12); side_layout.setSpacing(6)

        title = QLabel("ReproduZtor"); title.setObjectName("AppTitle")
        title_row = QHBoxLayout(); title_row.setSpacing(5)
        title_row.addWidget(title); title_row.addStretch(1)
        self.btn_pin = _role(QPushButton("📌"), "tile")
        self.btn_pin.setToolTip("Mantener ventana siempre encima de las demás")
        self.btn_pin.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pin.clicked.connect(lambda: self.set_always_on_top(not self._always_on_top))
        title_row.addWidget(self.btn_pin, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_theme = _role(QPushButton("🌙"), "tile")
        self.btn_theme.setToolTip("Cambiar entre modo claro y modo oscuro (Modo Noche)")
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.clicked.connect(self.toggle_theme)
        title_row.addWidget(self.btn_theme, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_donate = _role(QPushButton("♥ Donate"), "donate")
        self.btn_donate.setToolTip("¿Te gusta ReproduZtor? Invítame a un café con una donación por PayPal")
        self.btn_donate.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_donate.clicked.connect(self.open_donation)
        title_row.addWidget(self.btn_donate, 0, Qt.AlignmentFlag.AlignVCenter)
        side_layout.addLayout(title_row)

        def section(text):
            l = QLabel(text.upper()); l.setObjectName("SectionTitle"); side_layout.addWidget(l)

        self.btn_tools_toggle = QPushButton(); self.btn_tools_toggle.setObjectName("SectionToggle")
        self.btn_tools_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_tools_toggle.setToolTip("Mostrar u ocultar las herramientas (deja más sitio a la lista de vídeos)")
        self.btn_tools_toggle.clicked.connect(lambda: self._set_tools_collapsed(not self._tools_collapsed))
        side_layout.addWidget(self.btn_tools_toggle)
        self.tools_box = QWidget()
        tools = QGridLayout(self.tools_box); tools.setSpacing(6); tools.setContentsMargins(0, 0, 0, 0)
        b_eq = _role(QPushButton("🎨 Ecualizador"), "violet"); b_eq.clicked.connect(self.open_eq)
        b_fr = _role(QPushButton("🎞 Frames"), "violet"); b_fr.clicked.connect(self.open_frames)
        b_recorte = _role(QPushButton("✂ Recortar"), "teal"); b_recorte.setToolTip("Recorte videos")
        b_recorte.clicked.connect(self.open_recorte_videos)
        b_exp = _role(QPushButton("🧹 Limpiar"), "teal"); b_exp.setToolTip("Limpiar videos")
        b_exp.clicked.connect(self.open_limpiar_videos)
        b_sc = _role(QPushButton("⌨ Atajos"), "info"); b_sc.clicked.connect(self.open_shortcuts)
        self.btn_log = _role(QPushButton("🐞 Log"), "info"); self.btn_log.clicked.connect(self.open_log_viewer)
        b_last_snap = _role(QPushButton(" Ver captura"), "violet"); b_last_snap.setIcon(make_icon("images", "#5E35B1", px=16)); b_last_snap.setIconSize(QSize(16, 16))
        b_last_snap.setToolTip("Abrir la última captura de pantalla"); b_last_snap.clicked.connect(self.open_last_snapshot)
        b_snap_dir = _role(QPushButton(" Capturas"), "violet"); b_snap_dir.setIcon(make_icon("folder", "#5E35B1", px=16)); b_snap_dir.setIconSize(QSize(16, 16))
        b_snap_dir.setToolTip("Abrir la carpeta de capturas"); b_snap_dir.clicked.connect(self.open_snapshots_folder)
        for i, b in enumerate([b_eq, b_fr, b_recorte, b_exp, b_last_snap, b_snap_dir, b_sc, self.btn_log]):
            tools.addWidget(b, i // 2, i % 2)
        side_layout.addWidget(self.tools_box)
        self._set_tools_collapsed(self._tools_collapsed)

        section("TV en directo")
        live_row = QHBoxLayout(); live_row.setSpacing(5)
        self.live_buttons = {}
        for name in LIVE_CHANNELS:
            b = _role(QPushButton(f"● {name}"), "live")
            b.setToolTip(f"Ver {name} (RTVE) en directo")
            b.clicked.connect(lambda _, n=name: self.play_live(n))
            live_row.addWidget(b, 1); self.live_buttons[name] = b
        self.btn_live_more = _role(QPushButton("+"), "live")
        self.btn_live_more.setFixedWidth(28)
        self.btn_live_more.setToolTip("Más canales en directo: todo el mundo, Teledeporte, Clan y enlaces M3U8 personalizados")
        self.live_more_menu = QMenu(self)
        self.live_more_menu.aboutToShow.connect(self._populate_live_more_menu)
        self.btn_live_more.setMenu(self.live_more_menu)
        live_row.addWidget(self.btn_live_more)
        self.btn_live_rec = _role(QPushButton("⏺"), "live")
        self.btn_live_rec.setFixedWidth(28)
        self.btn_live_rec.setToolTip(REC_TOOLTIP)
        self.btn_live_rec.clicked.connect(self.toggle_live_recording)
        live_row.addWidget(self.btn_live_rec)
        side_layout.addLayout(live_row)
        # 📷 Webcams en directo de todo el mundo (sección propia, debajo de la TV)
        self.btn_webcams = _role(QPushButton("📷  Webcams en directo de todo el mundo"), "live")
        self.btn_webcams.setToolTip("Busca y mira webcams en directo de cualquier país o lugar "
                                    "(en la multivista, en la pantalla resaltada)")
        self.btn_webcams.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_webcams.clicked.connect(lambda: self.open_webcams())
        side_layout.addWidget(self.btn_webcams)

        side_layout.addSpacing(6)
        fh = QHBoxLayout(); fh.setSpacing(5)
        b1 = _role(QPushButton("+ Archivo"), "primary"); b1.clicked.connect(self.open_file)
        b2 = _role(QPushButton("+ Carpeta"), "primary"); b2.clicked.connect(self.open_folder)
        self.btn_export = _role(QPushButton("💾"), "success"); self.btn_export.clicked.connect(self.export_favs)
        self.btn_export.setToolTip("Backup: guardar una copia de tus favoritos")
        self.btn_import = _role(QPushButton("📂"), "success"); self.btn_import.clicked.connect(self.import_favs)
        self.btn_import.setToolTip("Cargar una copia de favoritos")
        b3 = _role(QPushButton("🗑"), "danger"); b3.setToolTip("Vaciar la lista"); b3.clicked.connect(self.clear_playlist)
        self.btn_add_file, self.btn_add_folder, self.btn_clear_list = b1, b2, b3
        for b in (self.btn_export, self.btn_import, b3): b.setFixedWidth(32)
        for b in (b1, b2): b.setStyleSheet("padding: 6px 4px;")
        fh.addWidget(b1, 1); fh.addWidget(b2, 1); fh.addWidget(self.btn_export); fh.addWidget(self.btn_import); fh.addWidget(b3)
        side_layout.addLayout(fh)

        row_search = QHBoxLayout(); row_search.setSpacing(6)
        self.search = QLineEdit(); self.search.setPlaceholderText("🔍  Buscar..."); self.search.textChanged.connect(lambda _: self._search_timer.start())
        self.btn_size_filter = _role(QPushButton("⚖"), "info"); self.btn_size_filter.setFixedWidth(40); self.btn_size_filter.setToolTip("Filtrar por tamaño")
        self.btn_size_filter.clicked.connect(self.open_size_filter)
        row_search.addWidget(self.search); row_search.addWidget(self.btn_size_filter); side_layout.addLayout(row_search)

        fav_row = QHBoxLayout(); fav_row.setSpacing(6)
        self.combo_sort = QComboBox(); self.combo_sort.addItems(["Orden normal", "Nombre A-Z", "Nombre Z-A", "Más reciente", "Más antiguo", "Más grande", "Más pequeño"])
        self.combo_sort.setToolTip("Ordenar la lista")
        self.combo_sort.currentTextChanged.connect(self.sort_playlist); fav_row.addWidget(self.combo_sort, 3)
        self.chk_fav = QCheckBox("★"); self.chk_fav.setToolTip("Mostrar solo favoritos")
        self.chk_fav.stateChanged.connect(self.on_fav_mode_changed); fav_row.addWidget(self.chk_fav)
        self.combo_fav_folder = QComboBox(); self.combo_fav_folder.addItem("Todos"); self.combo_fav_folder.setEnabled(False)
        self.combo_fav_folder.setToolTip("Carpeta de favoritos")
        self.combo_fav_folder.currentTextChanged.connect(self.filter_list); fav_row.addWidget(self.combo_fav_folder, 2)
        side_layout.addLayout(fav_row)

        self.mv_list_bar = QWidget(); mb = QHBoxLayout(self.mv_list_bar); mb.setContentsMargins(0, 0, 0, 0); mb.setSpacing(6)
        self.mv_list_title = QLabel(); self.mv_list_title.setWordWrap(True)
        self.mv_list_title.setStyleSheet("color: #B8672A; font-weight: 700; font-size: 12px;")
        self.mv_list_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.btn_mv_list = _role(QPushButton("Lista general"), "info"); self.btn_mv_list.setStyleSheet("padding: 3px 8px;")
        self.btn_mv_list.clicked.connect(self._mv_toggle_list)
        mb.addWidget(self.mv_list_title, 1); mb.addWidget(self.btn_mv_list)
        side_layout.addWidget(self.mv_list_bar); self.mv_list_bar.hide()
        self.tile_model = TileListModel(self)
        self.tile_list = QListView(); self.tile_list.setObjectName("TileList"); self.tile_list.setModel(self.tile_model)
        self.tile_list.setUniformItemSizes(True)
        self.tile_list.setTextElideMode(Qt.TextElideMode.ElideMiddle); self.tile_list.setWordWrap(False)
        self.tile_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tile_list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tile_list.doubleClicked.connect(self._tile_list_play)
        self.tile_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tile_list.customContextMenuRequested.connect(self._tile_list_menu)
        self._tile_list_user_t = 0.0
        self.tile_list.verticalScrollBar().actionTriggered.connect(
            lambda _a: setattr(self, "_tile_list_user_t", time.monotonic()))
        side_layout.addWidget(self.tile_list, 1); self.tile_list.hide()
        self._mv_general = False; self._mv_sidebar_tile = None; self._tile_list_key = None; self._tile_list_row = -1
        self.search.textChanged.connect(lambda _t: self._apply_tile_filter())

        # Aviso de «leyendo carpeta»: cuántos vídeos lleva, porcentaje y botón para cancelar
        self.scan_box = QFrame(); self.scan_box.setObjectName("ScanBox")
        sbl = QVBoxLayout(self.scan_box); sbl.setContentsMargins(0, 2, 0, 2); sbl.setSpacing(3)
        sb_row = QHBoxLayout(); sb_row.setSpacing(4)
        self.scan_label = QLabel("Leyendo carpeta…"); self.scan_label.setWordWrap(True)
        self.scan_label.setStyleSheet("font-weight: 600; font-size: 12px;")
        self.scan_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.btn_scan_cancel = _role(QPushButton("✕"), "danger"); self.btn_scan_cancel.setFixedSize(26, 22)
        self.btn_scan_cancel.setStyleSheet("padding: 0;")
        self.btn_scan_cancel.setToolTip("Dejar de leer (se quedan los vídeos encontrados hasta ahora)")
        self.btn_scan_cancel.clicked.connect(self._cancel_scan)
        sb_row.addWidget(self.scan_label, 1); sb_row.addWidget(self.btn_scan_cancel, 0, Qt.AlignmentFlag.AlignTop)
        self.scan_bar = QProgressBar(); self.scan_bar.setRange(0, 0); self.scan_bar.setFixedHeight(14)
        self.scan_bar.setTextVisible(False)
        sbl.addLayout(sb_row); sbl.addWidget(self.scan_bar)
        side_layout.addWidget(self.scan_box); self.scan_box.hide()

        self.list_widget = PlaylistView(); self.list_widget.itemDoubleClicked.connect(self.play_item)
        self.list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self.show_context_menu); side_layout.addWidget(self.list_widget, 1)

        trash_row = QHBoxLayout()
        self.btn_trash = _role(QPushButton("🗑 Papelera"), "danger")
        self.btn_trash.setToolTip("Enviar video seleccionado a la papelera de reciclaje")
        self.btn_trash.clicked.connect(self.delete_selected_video)
        self.chk_direct_delete = QCheckBox("Sin confirmar")
        self.chk_direct_delete.setToolTip("Marcado: borra directamente sin preguntar\nDesmarcado: pide confirmación antes de borrar")
        trash_row.addWidget(self.btn_trash)
        trash_row.addWidget(self.chk_direct_delete)
        trash_row.addStretch()
        made = QLabel("hecho por lore"); made.setObjectName("MadePor")
        made.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        trash_row.addWidget(made, 0, Qt.AlignmentFlag.AlignBottom)
        side_layout.addLayout(trash_row)

        self.main_layout.addWidget(self.video_container, 3); self.main_layout.addWidget(self.sidebar, 1)

    def _setup_player(self):
        self.player = QMediaPlayer(); self.audio = QAudioOutput()
        self.player.setAudioOutput(self.audio); self.player.setVideoOutput(self.video_box.sink)
        self.player.positionChanged.connect(self.on_position); self.player.durationChanged.connect(self.on_duration)
        self.player.mediaStatusChanged.connect(self.media_status); self.audio.setVolume(0.7)
        self.player.metaDataChanged.connect(self._update_frame_rate)
        self.player.tracksChanged.connect(self._on_tracks_changed)   # webcams: la mejor calidad (hasta 1080p)
        self.tuner = LiveTuner(self.player, self, on_switch=self.video_box.forget_source)
        self.tuner.failed.connect(self._live_failed)
        self.tuner.connected.connect(lambda _n: self.toast.hide())

    def _make_shortcut(self, key, fn, autorepeat=None):
        if not key: return
        sc = QShortcut(QKeySequence(key), self)
        sc.activated.connect(fn)
        if autorepeat is not None: sc.setAutoRepeat(autorepeat)
        self._shortcuts.append(sc)

    def _apply_shortcuts(self):
        for sc in self._shortcuts:
            try:
                sc.setEnabled(False); sc.setKey(QKeySequence()); sc.deleteLater()
            except Exception: pass
        self._shortcuts = []

        acciones = {
            "Reproducir/Pausa": self.play_pause, "Pantalla Completa": self.toggle_fullscreen,
            "Siguiente": self.next_video, "Anterior": self.prev_video, "Marcador": self.add_marker,
            "Ocultar Panel": lambda: self.sidebar.setVisible(not self.sidebar.isVisible()),
            "Salir": self.on_escape,
            "Fotograma Atrás": self.step_frame_back,
            "Bucle A-B": self.cycle_ab_loop,
            "Girar 90°": self.rotate_video_90,
            "Detener": self.stop_video,
        }
        for k, v in self.shortcuts_map.items():
            fn = acciones.get(k)
            if fn: self._make_shortcut(v, fn, autorepeat=(k == "Fotograma Atrás"))

        for i in range(1, 5):
            self._make_shortcut(str(i), lambda x=i: self.seek_segment(x))
        self._make_shortcut("Ctrl+Left", self.prev_marker)
        self._make_shortcut("Ctrl+Right", self.next_marker)
        self._make_shortcut("Left", lambda: self.seek_relative(-5000), autorepeat=True)
        self._make_shortcut("Right", lambda: self.seek_relative(5000), autorepeat=True)
        self._make_shortcut("Shift+Left", lambda: self.seek_relative(-30000), autorepeat=True)
        self._make_shortcut("Shift+Right", lambda: self.seek_relative(30000), autorepeat=True)
        self._make_shortcut("Up", lambda: self.change_volume(5), autorepeat=True)
        self._make_shortcut("Down", lambda: self.change_volume(-5), autorepeat=True)
        self._make_shortcut("E", self.step_frame, autorepeat=True)
        self._make_shortcut("G", lambda: self.adjust_sub_delay(-500))
        self._make_shortcut("H", lambda: self.adjust_sub_delay(500))
        self._make_shortcut("Z", lambda: self.mv.toggle_solo(self.mv.active) if self.mv_active() else None)
        self._make_shortcut("Ctrl+0", self.reset_video_zoom)
        self._make_shortcut("Ctrl+Shift+M", self.toggle_multiview)
        self._make_shortcut("A", self.cycle_fit)

    # ── formato de la imagen, zoom, rotación y espejo ──
    def _active_vbox(self):
        return self.mv.active.vbox if self.mv_active() else self.video_box
    def _current_fit(self):
        return self._active_vbox().fit_mode
    def _on_fit_menu_show(self):
        vb = self._active_vbox()
        for md, a in self._fit_acts.items(): a.setChecked(md == vb.fit_mode)
        self.act_mirror.setChecked(vb.mirror_h)
    def set_fit(self, mode):
        if self.mv_active():
            t = self.mv.active; t.set_fit(mode)
            msg = f"Pantalla {t.idx + 1}: {FIT_LABELS[mode]}"
        else:
            self.video_box.set_fit_mode(mode); msg = FIT_LABELS[mode]
        self.toast.show_message(f"⧉  {msg}", self.video_stage)
    def cycle_fit(self):
        self.set_fit(FIT_MODES[(FIT_MODES.index(self._current_fit()) + 1) % len(FIT_MODES)])
    def adjust_zoom(self, delta):
        vb = self._active_vbox()
        z = vb.add_zoom(delta)
        if self.mv_active(): self.mv.active.update_info()
        self.toast.show_message(f"🔍  Zoom: {int(round(z * 100))} %", self.video_stage, ms=1100)
    def reset_video_zoom(self):
        vb = self._active_vbox()
        vb.reset_zoom()
        if self.mv_active(): self.mv.active.update_info()
        self.toast.show_message("🔍  Zoom y orientación restablecidos (100 %)", self.video_stage, ms=1200)
    def rotate_video_90(self):
        vb = self._active_vbox()
        deg = vb.rotate_90()
        self.toast.show_message(f"🔄  Orientación: {deg}°", self.video_stage, ms=1200)
    def toggle_video_mirror(self):
        vb = self._active_vbox()
        m = vb.toggle_mirror()
        self.toast.show_message("🪞  Espejo horizontal: ACTIVADO" if m else "🪞  Espejo horizontal: desactivado", self.video_stage, ms=1200)

    def seek_relative(self, delta_ms):
        if self.mv_active():
            self.mv.active.seek_rel(delta_ms); return
        if self.live_channel or not self.current_path: return
        target = max(0, min(self.duration, self.player.position() + delta_ms)) if self.duration > 0 else max(0, self.player.position() + delta_ms)
        self.player.setPosition(int(self._compat_clamp(target)))

    def change_volume(self, delta_pct):
        new_v = max(0, min(100, self.vol.value() + int(delta_pct)))
        if self.mv_active():
            if self.mv.sound_off and delta_pct > 0: self.mv.set_sound_off(False)
        else:
            if self.audio.isMuted() and delta_pct > 0:
                self.audio.setMuted(False); self.btn_mute.setText("🔊"); self.vol.setEnabled(True)
        self.vol.setValue(new_v)
        self.toast.show_message(f"🔊  Volumen: {new_v} %", self.video_stage, ms=1000)

    def on_escape(self):
        if self.isFullScreen(): self.toggle_fullscreen()
        elif self.mv_active() and self.mv.solo_tile is not None: self.mv.toggle_solo(self.mv.solo_tile)
        else: self.close()

    def _update_frame_rate(self):
        try:
            fr = self.player.metaData().value(QMediaMetaData.Key.VideoFrameRate)
            fr = float(fr) if fr is not None else 0.0
            if fr > 0 and fr == fr: self.ms_per_frame = max(1, int(1000 / fr))
        except Exception:
            pass

    def _remember_position(self, path, pos, dur):
        if not path: return
        self.playback_history.pop(path, None)
        margen_final = min(5000, dur * 0.05) if dur > 0 else 0
        if pos > 1000 and not (dur > 0 and pos >= dur - margen_final):
            self.playback_history[path] = int(pos)

    def step_frame(self):
        if self.mv_active():
            t = self.mv.active
            if t.is_busy() and not t.live: t.player.pause(); t.seek_rel(40)
            return
        if self.live_channel: return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            if self.btn_play_ref: self.btn_play_ref.setText("▶")
        new_pos = self.player.position() + self.ms_per_frame
        if self.duration > 0 and new_pos > self.duration:
            new_pos = self.duration
        self.player.setPosition(int(new_pos))

    def step_frame_back(self):
        if self.mv_active():
            t = self.mv.active
            if t.is_busy() and not t.live: t.player.pause(); t.seek_rel(-40)
            return
        if self.live_channel or not self.current_path: return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            if self.btn_play_ref: self.btn_play_ref.setText("▶")
        new_pos = max(0, self.player.position() - self.ms_per_frame)
        self.player.setPosition(int(new_pos))

    def load_subtitle_file(self, sub_path):
        self.current_sub_path = sub_path
        if sub_path and os.path.isfile(sub_path):
            self.subtitles = sorted(SubtitleReader.parse(sub_path), key=lambda s: s[0])
            self._sub_starts = [s[0] for s in self.subtitles]
        else:
            self.subtitles = []; self._sub_starts = []
        self._last_sub_text = None; self.subs_overlay.set_text("")

    def adjust_sub_delay(self, delta_ms):
        self.sub_offset_ms += int(delta_ms)
        self.toast.show_message(f"💬  Sincronización subtítulos: {self.sub_offset_ms / 1000.0:+.1f} s", self.video_stage, ms=1400)

    def _populate_tracks_menu(self):
        m = self.tracks_menu; m.clear()
        p = self._ctl_player()
        # Pistas de audio internas
        try:
            a_tracks = p.audioTracks()
            active_a = p.activeAudioTrack()
        except Exception:
            a_tracks, active_a = [], -1
        m.addSection(f"🎵 Pistas de Audio ({len(a_tracks)})")
        if a_tracks:
            for idx, meta in enumerate(a_tracks):
                lang = meta.stringValue(QMediaMetaData.Key.Language) or ""
                title = meta.stringValue(QMediaMetaData.Key.Title) or ""
                lbl = f"Pista {idx + 1}" + (f" · {title}" if title else "") + (f" [{lang}]" if lang else "")
                act = m.addAction(lbl, lambda _c=False, i=idx: self._select_audio_track(i))
                act.setCheckable(True); act.setChecked(idx == active_a)
        else:
            a_none = m.addAction("Pista única / predeterminada"); a_none.setEnabled(False)

        # Subtítulos internos y externos
        m.addSeparator()
        m.addSection("💬 Subtítulos")
        act_en = m.addAction("Mostrar subtítulos externos (.srt / .vtt)", self._toggle_external_subs)
        act_en.setCheckable(True); act_en.setChecked(self.subs_enabled)
        m.addAction("📂 Cargar archivo de subtítulos externo…", self._browse_subtitle_file)
        if self.subtitles:
            m.addAction(f"⏪ Adelantar subtítulos -0.5 s (G)   [actual: {self.sub_offset_ms/1000:+.1f}s]", lambda: self.adjust_sub_delay(-500))
            m.addAction(f"⏩ Retrasar subtítulos +0.5 s (H)", lambda: self.adjust_sub_delay(500))
            if self.sub_offset_ms != 0:
                m.addAction("↺ Restablecer sincronización (0.0 s)", lambda: (setattr(self, "sub_offset_ms", 0),
                            self.toast.show_message("💬  Sincronización: 0.0 s", self.video_stage)))
        try:
            s_tracks = p.subtitleTracks()
            active_s = p.activeSubtitleTrack()
        except Exception:
            s_tracks, active_s = [], -1
        if s_tracks:
            m.addSeparator()
            m.addSection(f"Subtítulos internos del archivo ({len(s_tracks)})")
            act_off = m.addAction("Desactivar subtítulo interno", lambda: p.setActiveSubtitleTrack(-1))
            act_off.setCheckable(True); act_off.setChecked(active_s < 0)
            for idx, meta in enumerate(s_tracks):
                lang = meta.stringValue(QMediaMetaData.Key.Language) or ""
                title = meta.stringValue(QMediaMetaData.Key.Title) or ""
                lbl = f"Subtítulo {idx + 1}" + (f" · {title}" if title else "") + (f" [{lang}]" if lang else "")
                act = m.addAction(lbl, lambda _c=False, i=idx: p.setActiveSubtitleTrack(i))
                act.setCheckable(True); act.setChecked(idx == active_s)

    def _select_audio_track(self, idx):
        try:
            self._ctl_player().setActiveAudioTrack(idx)
            self.toast.show_message(f"🎵  Pista de audio {idx + 1} activada", self.video_stage)
        except Exception as e:
            logging.error(f"Error cambiando pista de audio: {e}")

    def _toggle_external_subs(self):
        self.subs_enabled = not self.subs_enabled
        if not self.subs_enabled:
            self.subs_overlay.set_text(""); self._last_sub_text = None
        self.toast.show_message("💬  Subtítulos activados" if self.subs_enabled else "💬  Subtítulos ocultos", self.video_stage)

    def _browse_subtitle_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Cargar Subtítulos", "", "Subtítulos (*.srt *.vtt *.ass *.ssa);;Todos (*)")
        if f:
            self.subs_enabled = True
            self.load_subtitle_file(f)
            self.toast.show_message(f"💬  Subtítulos cargados: {os.path.basename(f)}", self.video_stage)

    def load_media(self, idx):
        if not (0 <= idx < len(self.filtered_list)): return
        try:
            if self._clip_rec is not None and self._clip_rec["tile"] is None: self._finish_clip_recording()
            self._exit_live_mode()
            if self.current_path:
                self._remember_position(self.current_path, self.player.position(), self.duration)

            data = self.filtered_list[idx]; path = data['path']
            self.current_index = idx; self.current_path = path
            logging.info(f"Cargando video: {path}")

            self.ms_per_frame = 41
            self.ab_a = None; self.ab_b = None
            self.slider.set_ab_range(None, None)
            self._refresh_ab_button()

            saved_pos = self.playback_history.get(path, 0)
            self._pending_seek = None
            self._seek_armed = False
            self.resume_banner.cancel()
            self._resume_offer = (path, int(saved_pos)) if saved_pos > 0 else None
            self.video_box.forget_source(); self.video_box.reset_zoom()
            if self._compat_thread is not None and self._compat_thread.src != path: self._cancel_compat()
            self._compat_hls = None
            self._gate_audio(False)
            cached = compat_cached(path)
            t = COMPAT.get(path)
            if cached:
                logging.info(f"Se usa la copia compatible: {cached}")
                self.player.setSource(QUrl.fromLocalFile(cached)); self._compat_watch(None)
            elif t is not None and t.playlist_ready:
                self._start_compat(path)
            else:
                self._gate_audio(True)
                if known_bad_before_open(path):
                    self.player.setSource(QUrl()); self._compat_watch(None); self._start_compat(path)
                else:
                    self.player.setSource(QUrl.fromLocalFile(path)); self._compat_watch(path)
                    self._probe_codec(path)
            self.player.play(); self.btn_play_ref.setText("⏸"); self.setWindowTitle(f"▶ {data['name']}")
            if self._resume_offer: self.resume_banner.offer(saved_pos, self.video_stack)
            self._refresh_slider_markers()
            self.sub_offset_ms = 0
            self.load_subtitle_file(SubtitleReader.find_for_video(path))
            self.list_widget.setCurrentRow(self.current_index); self.update_fav_icon()
        except Exception as e: logging.error(f"Error loading media: {e}")

    # ───── Vídeos no compatibles con este equipo (AV1...) ─────
    def _gate_audio(self, on):
        """
        Retiene (on) o suelta el sonido hasta que llega la primera imagen: volumen a 0 mientras tanto, SIN tocar
        la salida de audio del reproductor. Antes se le quitaba la salida (None) y se le devolvía al llegar la
        imagen: el motor de Qt cerraba y volvía a abrir la pista de sonido en plena carga y algunos vídeos se
        quedaban sin audio. (Cambiar a otra salida «muda» tampoco vale: Qt pasa igualmente por «sin salida».)
        El volumen elegido por el usuario no cambia: la barra sigue igual y al soltar se vuelve a él.
        """
        if on == self._audio_gated: return
        self._audio_gated = on
        if on:
            self._gate_vol = self.audio.volume(); self.audio.setVolume(0.0)
        else:
            # sin multivista manda la barra de volumen (por si se movió mientras tanto); con ella, lo guardado
            vol = self._gate_vol if (self.mv_active() and self._gate_vol is not None) else self.vol.value() / 100.0
            self.audio.setVolume(vol)

    def _main_volume(self):
        """Volumen del reproductor principal elegido por el usuario (aunque ahora esté retenido a 0)."""
        return self._gate_vol if (self._audio_gated and self._gate_vol is not None) else self.audio.volume()

    def _probe_codec(self, path):
        if not FFMPEG_EXE: return
        if path in self._codec_of:
            self._codec_known(path, self._codec_of[path]); return
        t = CodecProbeThread(path, self)
        t.result.connect(self._codec_known); t.finished.connect(lambda th=t: (self._probes.discard(th), th.deleteLater()))
        self._probes.add(t); t.start()

    def _codec_known(self, path, codec):
        self._codec_of[path] = codec
        if codec_needs_compat(codec) and path == self.current_path and self._compat_watch_path == path \
                and not self.live_channel and not self.mv_active():
            logging.info(f"Códec {codec} sin imagen en este equipo: se prepara la copia compatible directamente")
            self._compat_watch(None); self._start_compat(path)

    def _compat_watch(self, path):
        self._compat_watch_path = path; self._compat_ticks = 0; self._compat_novideo = 0; self._compat_loaded_t = 0
        if path: self._compat_timer.start()
        else: self._compat_timer.stop()

    def _compat_check(self):
        p = self._compat_watch_path
        if not p or p != self.current_path or self.live_channel or self.mv_active():
            self._compat_timer.stop(); self._gate_audio(False); return
        self._compat_ticks += 1
        if self.video_box.frames_ok >= 2 or self._compat_ticks > 100:
            self._compat_timer.stop(); self._gate_audio(False); return
        MS = QMediaPlayer.MediaStatus
        if self.player.mediaStatus() not in (MS.LoadedMedia, MS.BufferingMedia, MS.BufferedMedia): return
        if not self.player.hasVideo():
            self._gate_audio(False)
            self._compat_novideo += 1
            if self._compat_novideo >= 5: self._compat_timer.stop()
            return
        if not self._compat_loaded_t: self._compat_loaded_t = time.monotonic()
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if not playing: self._compat_loaded_t = time.monotonic()
        if time.monotonic() - self._compat_loaded_t >= 1.5 and self.video_box.frames_ok < 2:
            self._compat_timer.stop()
            logging.warning(f"Sin imagen (códec no soportado por Qt en este equipo): {p}")
            codec = self._codec_of.get(p) or probe_video_codec(p)
            remember_bad_codec(codec)
            self._start_compat(p)

    def _start_compat(self, path):
        if not FFMPEG_EXE:
            self.toast.show_message("⚠  Este equipo no puede mostrar la imagen de este vídeo (falta FFmpeg)",
                                    self.video_stage, error=True, ms=5000)
            return
        self.player.pause(); self.btn_play_ref.setText("▶")
        if self._compat_thread is not None and self._compat_thread.src != path: self._cancel_compat()
        try:
            t = COMPAT.acquire(path, self.duration or self.player.duration(), self,
                               self._compat_progress, self._compat_ready, self._compat_done)
        except Exception as e:
            logging.error(f"Copia compatible: {e}"); self._gate_audio(False)
            if isinstance(e, MemoryError):
                self.toast.show_message("⚠  Poca memoria libre en el equipo: cierra algún programa y vuelve a intentarlo",
                                        self.video_stage, error=True, ms=6000)
            return
        self._compat_known_dur = self.duration or self.player.duration() or t.dur_us // 1000
        if self._compat_thread is not t: self._compat_pct = 0
        self._compat_thread = t
        if t.playlist_ready:
            self._play_compat_stream(t.playlist); return
        msg = ("⏳  Formato no compatible: hay otras conversiones en marcha, empieza en cuanto le toque…" if t.queued else
               "🔄  Formato no compatible con este equipo: preparándolo, empieza en unos segundos…")
        self.toast.show_message(msg, self.video_stage, ms=15000)
        self._compat_progress(t, -1)

    def _compat_progress(self, th, pct):
        t = self._compat_thread
        if t is None or th is not t: return
        if pct >= 0: self._compat_pct = pct
        if self.current_path != t.src or self.live_channel or self.mv_active(): return
        pct = getattr(self, "_compat_pct", 0)
        self.setWindowTitle(f"▶ {os.path.basename(t.src)}   (preparando copia compatible: {pct} %)")

    def _compat_ready(self, th, playlist):
        if th is not self._compat_thread or self.current_path != th.src or self.live_channel: return
        if self._compat_known_dur <= 0 and th.dur_us > 1000: self._compat_known_dur = th.dur_us // 1000
        self._play_compat_stream(playlist, start_ms=self._pending_seek or 0)
        self.toast.show_message("▶  Reproduciendo mientras se prepara la copia compatible", self.video_stage, ms=3500)

    def _play_compat_stream(self, playlist, start_ms=0):
        self._compat_hls = playlist
        self._compat_watch(None)
        self._pending_seek = max(1, int(start_ms)); self._seek_armed = False
        self.video_box.forget_source()
        self.player.setSource(QUrl.fromLocalFile(playlist)); self.player.play(); self.btn_play_ref.setText("⏸")
        if self.current_path: self._kick_play(self.current_path)
        if self._compat_known_dur > 0:
            self.duration = self._compat_known_dur; self.slider.setRange(0, self.duration)

    def _compat_done(self, th, src, out, err):
        if th is self._compat_thread: self._compat_thread = None
        else: return
        playing_stream = bool(self._compat_hls) and self.current_path == src and not self.live_channel
        if err:
            if err == "Cancelado": return
            logging.error(f"No se pudo crear la copia compatible de {src}: {err}")
            self._compat_failed.add(src); self._gate_audio(False)
            if self.current_path == src and not playing_stream and not self.live_channel:
                self.toast.show_message("⚠  Este archivo no se puede reproducir (detalles en 🐞 Log)", self.video_stage, error=True, ms=5000)
                self.setWindowTitle(f"⚠ No se pudo abrir: {os.path.basename(src)}")
                self._invalid_streak += 1
                if self._invalid_streak < len(self.filtered_list): QTimer.singleShot(1200, self.next_video)
            return
        logging.info(f"Copia compatible lista: {out}")
        prune_compat_cache(keep=out)
        if self.current_path == src and not self.live_channel:
            pos = self.player.position()
            playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState or not playing_stream
            self._compat_hls = None
            self._pending_seek = pos if pos > 1500 else None; self._seek_armed = False
            self.video_box.forget_source()
            self.player.setSource(QUrl.fromLocalFile(out))
            if playing: self.player.play(); self.btn_play_ref.setText("⏸"); self._kick_play(src, self._pending_seek)
            else: self.player.pause(); self.btn_play_ref.setText("▶")
            self.setWindowTitle(f"▶ {os.path.basename(src)}")
            self.toast.show_message("✔  Copia compatible lista: la próxima vez se abrirá al instante", self.video_stage, ms=3000)

    def _kick_play(self, src, seek_ms=None, tries=4):
        MS = QMediaPlayer.MediaStatus
        def go(n):
            if self.current_path != src or self.live_channel or self.mv_active(): return
            if self.player.mediaStatus() in (MS.LoadedMedia, MS.BufferedMedia):
                if seek_ms and self.player.position() + 1500 < seek_ms: self.player.setPosition(int(seek_ms))
                if self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self.player.play(); self.btn_play_ref.setText("⏸")
            if n > 0: QTimer.singleShot(500, lambda: go(n - 1))
        QTimer.singleShot(400, lambda: go(tries))

    def _cancel_compat(self):
        t = self._compat_thread; self._compat_thread = None
        self._compat_hls = None
        if t is not None:
            COMPAT.release(t, self)
            self.toast.hide()

    def toggle_fullscreen(self):
        self._last_fs_toggle = time.monotonic()
        if self.isFullScreen():
            self.hide_timer.stop()
            self.controls_hidden = False
            self._set_cursor_hidden(False)
            self.controls_widget.show()
            self.sidebar.setVisible(self._sidebar_was_visible)
            self.video_layout.setStretch(0, 0); self.video_layout.setStretch(1, 0)
            if self._was_maximized: self.showMaximized()
            else: self.showNormal()
        else:
            self._was_maximized = self.isMaximized()
            self._sidebar_was_visible = self.sidebar.isVisible()
            self.sidebar.hide()
            self.controls_hidden = False; self.controls_widget.show()
            self.video_layout.setStretch(0, 1); self.video_layout.setStretch(1, 0)
            self.showFullScreen()
            self._last_mouse_gp = QCursor.pos()
            self.hide_timer.start()
    def _set_tools_collapsed(self, collapsed):
        self._tools_collapsed = bool(collapsed)
        self.tools_box.setVisible(not self._tools_collapsed)
        self.btn_tools_toggle.setText(("▸  HERRAMIENTAS" if self._tools_collapsed else "▾  HERRAMIENTAS"))

    def open_donation(self):
        QDesktopServices.openUrl(QUrl(DONATE_URL))

    # ───── Multivista ─────
    def mv_active(self):
        mv = getattr(self, 'mv', None)
        return mv is not None and self.video_stage.currentWidget() is mv

    def toggle_multiview(self):
        if self._clip_rec is not None: self._finish_clip_recording()
        if not self.mv_active():
            live = self.live_channel
            path, pos = self.current_path, self.player.position()
            if self.current_path: self._remember_position(self.current_path, pos, self.duration)
            self.player.pause()
            if live:
                self.player.stop(); self._exit_live_mode()
            self.resume_banner.cancel(); self.subs_overlay.set_text("")
            self.video_stage.setCurrentWidget(self.mv)
            if self.mv.count < 1: self.mv.set_count(4)
            # La pantalla que sigue con lo que se estaba viendo se queda con la LISTA ENTERA (carpeta, vídeo,
            # vídeos o TV): antes solo recibía el vídeo actual y la lista desaparecía del panel lateral.
            general = [v['path'] for v in self.filtered_list]
            if live:
                t = next((x for x in self.mv.visible_tiles() if x.live == live), None) \
                    or self.mv.first_free(grow=False) or self.mv.active
                if general: t.set_list_only(general, "Lista general")
                if t.live != live: self.mv.show_live(live, tile=t)
                else: self.mv.activate(t)
            elif path and not any(t.current_path() == path for t in self.mv.tiles):
                t = self.mv.first_free(grow=False) or self.mv.active
                start = self.current_index
                if not (0 <= start < len(general) and general[start] == path):
                    general, start = [path], 0   # (el vídeo no está en la lista visible: va él solo)
                t.shuffle = self.is_random; t.loop_mode = self.loop_mode   # sigue igual que en el reproductor
                t.set_files(general, "Lista general", start=start, keep_start=True)
                self.mv.prepare_audio(t); self.mv.activate(t)
                QTimer.singleShot(800, lambda: t.player.setPosition(pos))
            elif not path and general:
                # nada en marcha pero con vídeos en la lista: la pantalla resaltada (si está libre) se queda con ella
                t = self.mv.active if self.mv.active in self.mv.visible_tiles() else self.mv.tiles[0]
                if not t.is_busy() and not t.playlist:
                    t.set_list_only(general, "Lista general"); self.mv.activate(t)
            self.mv._relayout()
            self._mv_refresh_controls()
            self.toast.show_message("▦  Multivista: clic en una pantalla para resaltarla; los controles actúan sobre ella",
                                    self.video_stack, ms=3000)
        else:
            self.mv.pause_all()
            self.video_stage.setCurrentWidget(self.video_stack)
            self._restore_main_controls()
            self._mv_refresh_sidebar()
        _set_active(self.btn_mv, self.mv_active())
        self._sync_live_buttons()

    def _ctl_player(self):
        return self.mv.active.player if self.mv_active() else self.player
    def _ctl_path(self):
        return self.mv.active.current_path() if self.mv_active() else self.current_path
    def _ctl_duration(self):
        return self.mv.active.duration() if self.mv_active() else self.duration

    def _combo_to_rate(self, rate):
        self.combo_speed.blockSignals(True)
        best = min(range(self.combo_speed.count()),
                   key=lambda i: abs(float(self.combo_speed.itemText(i).replace("x", "")) - rate))
        self.combo_speed.setCurrentIndex(best); self.combo_speed.blockSignals(False)

    def _mv_refresh_controls(self):
        if not self.mv_active(): return
        t = self.mv.active; busy, live = t.is_busy(), bool(t.live)
        self.btn_play_ref.setText("⏸" if t.is_playing() else "▶")
        self._combo_to_rate(t.rate); self.combo_speed.setEnabled(busy and not live)
        self._paint_modes(t.shuffle, t.loop_mode)
        muted = t.audio.isMuted()
        self.btn_mute.setText("🔇" if muted else "🔊"); self.vol.setEnabled(not muted)
        self.vol.blockSignals(True); self.vol.setValue(int(round(t.volume() * 100))); self.vol.blockSignals(False)
        self.slider.setEnabled(busy and not live)
        for b in self.seg_buttons: b.setEnabled(busy and not live)
        d = 0 if live else t.duration()
        self.slider.setRange(0, max(0, d))
        p = t.current_path()
        self.slider.set_markers(self.video_markers.get(p, []) if p else [], d, self.marker_names.get(p, {}) if p else {})
        self.slider.set_ab_range(t.ab_a, t.ab_b)
        self._refresh_ab_button()
        if live:
            self.lbl_time.setText("● EN DIRECTO")
            self.lbl_time.setStyleSheet(self._time_css + " color: #E53935; font-weight: 700;")
        else:
            self.lbl_time.setStyleSheet(self._time_css + f" color: {self._time_text_color()};")
            self._mv_position(t.player.position() if busy else 0)
        self.update_fav_icon()
        what = f" · {t.live}" if live else (f" · {os.path.basename(p)}" if p else " · vacía")
        self.setWindowTitle(f"▦ Multivista · pantalla {t.idx + 1}{what}")
        self._mv_refresh_sidebar()

    def _tile_list_mode(self):
        return self.tile_list.isVisible()
    def _mv_refresh_sidebar(self):
        mv_on = self.mv_active()
        t = self.mv.active if mv_on else None
        self._mv_sidebar_tile = t; self._mv_general = False
        has = bool(mv_on and t.playlist)   # (una pantalla con TV también puede conservar su lista de vídeos)
        show_tile = mv_on
        self.mv_list_bar.setVisible(mv_on); self.btn_mv_list.hide()
        self.tile_list.setVisible(show_tile); self.list_widget.setVisible(not show_tile)
        for w in (self.combo_sort, self.chk_fav, self.combo_fav_folder, self.btn_export, self.btn_import):
            w.setEnabled(not mv_on and (w is not self.combo_fav_folder or self.chk_fav.isChecked()))
        n = t.idx + 1 if mv_on else 0
        self.btn_add_file.setToolTip(f"Añadir vídeos a la lista de la pantalla {n}" if mv_on else "Añadir vídeos a la lista")
        self.btn_add_folder.setToolTip(f"Añadir una carpeta a la lista de la pantalla {n}" if mv_on else "Añadir una carpeta a la lista")
        self.btn_clear_list.setToolTip(f"Vaciar la pantalla {n}" if mv_on else "Vaciar la lista")
        if not mv_on:
            self._tile_list_key = None; return
        if not has:
            if self._tile_list_key != ("vacía", t.idx):
                self._tile_list_key = ("vacía", t.idx); self._tile_list_row = -1; self.tile_model.set_paths([])
            what = f"{t.live} en directo" if t.live else "vacía"
            self.mv_list_title.setText(f"▦ Pantalla {t.idx + 1} · {what} · sin vídeos. Usa «+ Archivo» o «+ Carpeta» "
                                       f"para darle su propia lista")
            return
        if show_tile:
            key = (t.idx, id(t.playlist), len(t.playlist))
            if key != self._tile_list_key:
                self._tile_list_key = key; self._tile_list_row = -1
                self.tile_model.set_filter(self.search.text())
                self.tile_model.set_paths(t.playlist)
                self.tile_list.scrollToTop(); self._tile_list_user_t = 0.0
            if t.index != self._tile_list_row:
                self.tile_model.set_current(t.index); self._tile_list_row = t.index
                r = self.tile_model.view_row(t.index)
                if r >= 0:
                    ix = self.tile_model.index(r)
                    self.tile_list.setCurrentIndex(ix)
                    if time.monotonic() - self._tile_list_user_t > 4:
                        self.tile_list.scrollTo(ix, QAbstractItemView.ScrollHint.PositionAtCenter)
            src = f"«{t.source_name}»" if t.source_name else ("vídeos elegidos" if len(t.playlist) > 1 else "1 vídeo")
            filt = (f" · filtro «{self.tile_model.txt}»: {len(self.tile_model.rows)}" if self.tile_model.txt else "")
            if t.live:
                self.mv_list_title.setText(f"▦ Pantalla {t.idx + 1} · ● {t.live} en directo · {src} "
                                           f"({len(t.playlist)}){filt} · doble clic en un vídeo para verlo aquí")
            elif t.index < 0:
                self.mv_list_title.setText(f"▦ Pantalla {t.idx + 1} · {src} ({len(t.playlist)}){filt}"
                                           f" · doble clic en un vídeo para verlo aquí")
            else:
                self.mv_list_title.setText(f"▦ Pantalla {t.idx + 1} · {src} · {t.index + 1}/{len(t.playlist)}{filt}")
    def _mv_toggle_list(self):
        self._mv_general = not self._mv_general; self._mv_refresh_sidebar()
    def _apply_tile_filter(self):
        if self.tile_model.set_filter(self.search.text()):
            self._tile_list_row = -1
            if self.mv_active(): self._mv_refresh_sidebar()
    def _tile_list_path(self, index):
        if not index.isValid(): return None, -1
        i = index.data(Qt.ItemDataRole.UserRole)
        return (self.tile_model.paths[i], i) if i is not None and 0 <= i < len(self.tile_model.paths) else (None, -1)
    def _tile_list_play(self, index):
        t = self.mv.active; path, i = self._tile_list_path(index)
        if path is None: return
        if not (0 <= i < len(t.playlist) and t.playlist[i] == path):
            i = t.playlist.index(path) if path in t.playlist else -1
        if i >= 0: t._play_index(i); self.mv.activate(t)
    def _tile_list_menu(self, pos):
        index = self.tile_list.indexAt(pos); path, _i = self._tile_list_path(index)
        if path is None: return
        t = self.mv.active; menu = QMenu(self)
        menu.addAction(f"▶ Reproducir en la pantalla {t.idx + 1}", lambda: self._tile_list_play(index))
        menu.addAction(f"📂 Mostrar en el {FILE_MANAGER}", lambda: show_in_explorer(path))
        menu.addAction("ℹ Información técnica…", lambda: self.show_media_info_dialog(path))
        menu.addSeparator()
        menu.addAction("✖ Quitar de esta pantalla (no borra el archivo)", lambda: self._tile_list_remove(path))
        menu.exec(self.tile_list.mapToGlobal(pos))
    def _tile_list_remove(self, path):
        t = self.mv.active; t.release_path(path); self._tile_list_key = None; self._mv_refresh_controls()

    def _mv_position(self, ms):
        t = self.mv.active
        if t.live: return
        if t.ab_a is not None and t.ab_b is not None and (ms >= t.ab_b or ms < t.ab_a - 400):
            t.player.setPosition(int(t.ab_a)); return
        if not self.slider.isSliderDown(): self.slider.setValue(ms)
        self.lbl_time.setText(f"{self._fmt_time(ms)} / {self._fmt_time(t.duration() if t.is_busy() else 0)}")

    def _restore_main_controls(self):
        self.btn_play_ref.setText("⏸" if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState else "▶")
        self._combo_to_rate(self.player.playbackRate() or 1.0); self.combo_speed.setEnabled(True)
        self._refresh_mode_buttons()
        muted = self.audio.isMuted()
        self.btn_mute.setText("🔇" if muted else "🔊"); self.vol.setEnabled(not muted)
        self.vol.blockSignals(True); self.vol.setValue(int(round(self._main_volume() * 100))); self.vol.blockSignals(False)
        self.slider.setEnabled(True)
        for b in self.seg_buttons: b.setEnabled(True)
        self.slider.setRange(0, max(0, self.duration))
        self._refresh_slider_markers()
        self.slider.set_ab_range(self.ab_a, self.ab_b)
        self._refresh_ab_button()
        self.lbl_time.setStyleSheet(self._time_css + f" color: {self._time_text_color()};")
        pos = self.player.position() if self.current_path else 0
        self.slider.setValue(pos)
        self.lbl_time.setText(f"{self._fmt_time(pos)} / {self._fmt_time(self.duration)}")
        self.update_fav_icon()
        name = os.path.basename(self.current_path) if self.current_path else None
        self.setWindowTitle(f"▶ {name}" if name else APP_TITLE)

    def _sync_live_buttons(self):
        if self.mv_active():
            on = {t.live for t in self.mv.visible_tiles() if t.live}
        else:
            on = {self.live_channel} if self.live_channel else set()
        for n, b in self.live_buttons.items(): _set_active(b, n in on)
        extra_on = any(c not in LIVE_CHANNELS for c in on if c)
        if hasattr(self, "btn_live_more"): _set_active(self.btn_live_more, extra_on)

    # ───── TV en directo y Grabación (DVR) ─────
    def _populate_live_more_menu(self):
        m = self.live_more_menu; m.clear()
        m.addAction("🌍 Canales de todo el mundo…", lambda: self.open_world_tv())
        m.addAction("📷 Webcams en directo de todo el mundo…", lambda: self.open_webcams())
        if WORLD_FAVS:
            m.addSection("⭐ Favoritos del mundo")
            for ch in sorted(WORLD_FAVS, key=str.casefold)[:40]:
                m.addAction(ch, lambda _c=False, n=ch: self.play_live(n))
        m.addSection("📺 Más canales en abierto")
        for ch in EXTRA_LIVE_CHANNELS:
            m.addAction(f"● {ch}", lambda _c=False, n=ch: self.play_live(n))
        if CUSTOM_LIVE_CHANNELS:
            m.addSeparator()
            m.addSection("📡 Canales personalizados")
            for ch in list(CUSTOM_LIVE_CHANNELS.keys()):
                m.addAction(f"● {ch}", lambda _c=False, n=ch: self.play_live(n))
        m.addSeparator()
        m.addAction("🔗 Abrir enlace M3U8 / URL en directo…", lambda: self.prompt_custom_live_stream())
        m.addAction("➕ Guardar nuevo canal M3U8…", self.add_custom_live_channel_dialog)
        if CUSTOM_LIVE_CHANNELS:
            del_m = m.addMenu("🗑 Eliminar canal personalizado")
            for ch in list(CUSTOM_LIVE_CHANNELS.keys()):
                del_m.addAction(f"❌ {ch}", lambda _c=False, n=ch: self._delete_custom_channel(n))

    def open_world_tv(self, tile=None):
        """Abre (o trae al frente) el buscador de cadenas del mundo."""
        if self._world_dlg is None:
            self._world_dlg = WorldTVDialog(self)
        self._world_dlg.open_for(tile if self.mv_active() else None)

    def open_webcams(self, tile=None):
        """Abre (o trae al frente) las 📷 webcams en directo de todo el mundo."""
        if self._webcam_dlg is None:
            self._webcam_dlg = WebcamDialog(self)
        if self.mv_active() and tile is None:
            tile = self.mv.active if self.mv.active in self.mv.visible_tiles() else None
        self._webcam_dlg.open_for(tile if self.mv_active() else None)

    def _on_tracks_changed(self):
        if self.live_channel in WEBCAM_IDS: pick_best_video_track(self.player, 1080)

    def prompt_custom_live_stream(self, tile=None):
        url, ok = QInputDialog.getText(self, "Abrir Stream en Directo", "Introduce la URL (.m3u8 o stream HTTP):")
        if ok and url.strip():
            url = url.strip()
            name = "Stream Directo"
            TEMP_LIVE_CHANNELS[name] = [url]
            if tile is not None:
                self.mv.show_live(name, tile)
            else:
                self.play_live(name)

    def add_custom_live_channel_dialog(self):
        name, ok1 = QInputDialog.getText(self, "Nuevo Canal en Directo", "Nombre del canal:")
        if not (ok1 and name.strip()): return
        url, ok2 = QInputDialog.getText(self, "Nuevo Canal en Directo", f"URL .m3u8 para «{name.strip()}»:")
        if ok2 and url.strip():
            ch_name = name.strip()
            CUSTOM_LIVE_CHANNELS[ch_name] = [url.strip()]
            self.play_live(ch_name)

    def _delete_custom_channel(self, name):
        if name in CUSTOM_LIVE_CHANNELS:
            del CUSTOM_LIVE_CHANNELS[name]
            self.toast.show_message(f"🗑  Canal «{name}» eliminado", self.video_stage)

    def _active_live_url_and_name(self):
        if self.mv_active():
            t = self.mv.active
            if t.live and t.tuner.url: return t.tuner.url, t.live
            return None, None
        if self.live_channel and self.tuner.url:
            return self.tuner.url, self.live_channel
        return None, None

    @staticmethod
    def _rec_dir():
        vids_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation) or os.path.expanduser("~")
        rec_dir = os.path.join(vids_dir, "Grabaciones ReproduZtor")
        # versiones anteriores escribían mal el nombre: la carpeta antigua se renombra (o se vacía en la nueva)
        old_dir = os.path.join(vids_dir, "Grabaciones " + "ReproZuctor")
        if os.path.isdir(old_dir):
            try:
                if not os.path.exists(rec_dir):
                    os.rename(old_dir, rec_dir)
                else:
                    for f in os.listdir(old_dir):
                        if not os.path.exists(os.path.join(rec_dir, f)):
                            shutil.move(os.path.join(old_dir, f), os.path.join(rec_dir, f))
                    if not os.listdir(old_dir): os.rmdir(old_dir)
            except OSError as e:
                logging.warning(f"No se pudo pasar la carpeta de grabaciones antigua: {e}")
        os.makedirs(rec_dir, exist_ok=True)
        return rec_dir

    def _active_local_video(self):
        """(ruta, posición_ms, pantalla) del vídeo del disco que se está viendo, o (None, 0, None)."""
        if self.mv_active():
            t = self.mv.active
            if t is not None and not t.live and t.current_path():
                return t.current_path(), t.player.position(), t
            return None, 0, None
        if not self.live_channel and self.current_path:
            return self.current_path, self.player.position(), None
        return None, 0, None

    def toggle_live_recording(self):
        """⏺ graba la emisión en directo; con un vídeo del disco, la primera pulsación marca el inicio y la
        segunda guarda ese fragmento. En los dos casos solo se avisa de que está guardado cuando se ha
        comprobado que el archivo se reproduce."""
        rec = self._live_recorder
        if rec is not None and rec.isRunning():
            if rec.clip is None:
                self.toast.show_message("⏹  Parando la grabación…", self.video_stage)
                rec.stop_recording()
            else:
                self.toast.show_message("⏳  Todavía se está guardando el fragmento anterior…", self.video_stage)
            return
        if self._clip_rec is not None:
            self._finish_clip_recording(); return
        if not FFMPEG_EXE:
            self.toast.show_message("⚠  FFmpeg no disponible para grabar", self.video_stage, error=True)
            return
        url, ch_name = self._active_live_url_and_name()
        if url:
            out_path = os.path.join(self._rec_dir(), f"Directo_{safe_file_part(ch_name)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4")
            th = LiveRecorderThread(url, out_path, self)
            th.tile = self.mv.active if self.mv_active() else None
            self._start_recorder(th)
            _set_active(self.btn_live_rec, True)
            self.btn_live_rec.setToolTip(f"Grabando {ch_name}... Clic para detener y guardar")
            self.toast.show_message(f"⏺  Grabando {ch_name} en directo (pulsa ⏺ para detener)", self.video_stage, ms=3000)
            return
        path, pos, tile = self._active_local_video()
        if path:
            self._clip_rec = {"path": path, "start": int(pos), "tile": tile}
            _set_active(self.btn_live_rec, True)
            self.btn_live_rec.setToolTip(f"Grabando el vídeo desde {self._fmt_time(pos)}... Clic para guardar el fragmento")
            self.toast.show_message(f"⏺  Grabando desde {self._fmt_time(pos)}: pulsa ⏺ otra vez para guardar el fragmento",
                                    self.video_stage, ms=3500)
            return
        self.toast.show_message("📺  Sintoniza un canal o reproduce un vídeo para grabarlo", self.video_stage)

    def rec_source_changed(self, tile=None):
        """La pantalla (None = la principal) cambia de canal o de vídeo: si se estaba grabando su directo, se
        para y se guarda. Antes la grabación seguía con el canal anterior sin que se notase."""
        rec = self._live_recorder
        if rec is not None and rec.isRunning() and rec.clip is None and getattr(rec, "tile", None) is tile:
            rec.stop_recording()

    def _start_recorder(self, th):
        self._live_recorder = th
        th.finalizing.connect(self._on_recording_finalizing)
        th.finished_rec.connect(self._on_live_recording_done)
        th.start()

    def _on_recording_finalizing(self):
        rec = self._live_recorder
        if rec is not None and rec.clip is None:
            self.toast.show_message("💾  Guardando la grabación y comprobando que se ve bien…", self.video_stage, ms=4000)

    def _finish_clip_recording(self):
        """Guarda el fragmento del vídeo del disco desde la marca de inicio hasta la posición actual.
        Se llama al pulsar ⏺ y también antes de cambiar de vídeo, de canal o de modo de vista."""
        c, self._clip_rec = self._clip_rec, None
        if c is None: return
        _set_active(self.btn_live_rec, False); self.btn_live_rec.setToolTip(REC_TOOLTIP)
        t = c["tile"]
        try:
            cur = t.current_path() if t is not None else self.current_path
            end = t.player.position() if t is not None else self.player.position()
        except RuntimeError:
            cur, end = None, 0
        if cur != c["path"]:
            self.toast.show_message("⚠  Grabación del vídeo cancelada: se cambió de vídeo", self.video_stage, error=True)
            return
        a, b = sorted((int(c["start"]), int(end)))
        if b - a < 500:
            self.toast.show_message("⚠  Fragmento demasiado corto: deja correr el vídeo antes de pulsar ⏺ otra vez",
                                    self.video_stage, error=True, ms=3500)
            return
        stem = safe_file_part(os.path.splitext(os.path.basename(c["path"]))[0])
        tag = lambda ms: self._fmt_time(ms).replace(":", ".")
        out_path = os.path.join(self._rec_dir(), f"Clip_{stem}_{tag(a)}-{tag(b)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4")
        self._start_recorder(LiveRecorderThread(c["path"], out_path, self, clip=(a, b)))
        self.toast.show_message(f"💾  Guardando el fragmento {self._fmt_time(a)} – {self._fmt_time(b)}…", self.video_stage, ms=3000)

    def _on_live_recording_done(self, out_path, ok, err):
        _set_active(self.btn_live_rec, self._clip_rec is not None)
        if self._clip_rec is None: self.btn_live_rec.setToolTip(REC_TOOLTIP)
        self._live_recorder = None
        if ok:
            logging.info(f"Grabación guardada y comprobada: {out_path}")
            self.toast.show_message(f"✔  Grabación guardada: {os.path.basename(out_path)}", self.video_stage, ms=4000)
            self.add_files([out_path])
        else:
            logging.error(f"Grabación fallida ({err}): {out_path}")
            self.toast.show_message(f"⚠  No se pudo completar la grabación ({err})", self.video_stage, error=True, ms=4500)

    def play_live(self, name):
        """Sintoniza una emisión en directo (RTVE, personalizada, temporal o del mundo)."""
        if not is_live_channel(name): return
        if self.mv_active():
            self.mv.show_live(name); return
        if self._clip_rec is not None: self._finish_clip_recording()
        if name != self.live_channel: self.rec_source_changed(None)
        self._compat_watch(None); self._cancel_compat(); self._gate_audio(False)
        if self.current_path:
            self._remember_position(self.current_path, self.player.position(), self.duration)
        self.current_path = None; self.current_index = -1
        self._pending_seek = None; self._resume_offer = None; self.resume_banner.cancel()
        self.subtitles = []; self._sub_starts = []; self._last_sub_text = None; self.subs_overlay.set_text("")
        self.live_channel = name
        self._enter_live_ui(name)
        self.toast.show_message(f"📺  Conectando con {name}…", self.video_stack, ms=2500)
        self.tuner.start(name)
        self.btn_play_ref.setText("⏸")

    def _live_failed(self, name=None):
        name = name or self.live_channel
        logging.error(f"TV en directo: no se pudo conectar con {name}")
        self.player.stop(); self.btn_play_ref.setText("▶")
        self._exit_live_mode()
        self.setWindowTitle(APP_TITLE)
        why = "¿sin internet o fuera de España?" if is_rtve_channel(name) else "enlace caído o bloqueado en tu país"
        self.toast.show_message(f"⚠  No se pudo conectar con {name} ({why})",
                                self.video_stack, error=True, ms=4500)
        if self._world_dlg is not None: self._world_dlg.refresh_marks()

    def _enter_live_ui(self, name):
        self.setWindowTitle(f"● EN DIRECTO · {name}")
        self.slider.setValue(0); self.slider.set_markers([], 0); self.slider.set_ab_range(None, None); self.slider.setEnabled(False)
        for b in self.seg_buttons: b.setEnabled(False)
        self.combo_speed.blockSignals(True); self.combo_speed.setCurrentIndex(2); self.combo_speed.blockSignals(False)
        self.combo_speed.setEnabled(False)
        self.lbl_time.setText("● EN DIRECTO")
        self.lbl_time.setStyleSheet(self._time_css + " color: #E53935; font-weight: 700;")
        self._sync_live_buttons()
        self.list_widget.clearSelection()
        self.update_fav_icon()

    def _exit_live_mode(self):
        self.tuner.stop()
        if not self.live_channel: return
        if self._live_recorder is not None and self._live_recorder.isRunning():
            self._live_recorder.stop_recording()
        self.live_channel = None
        self.slider.setEnabled(True)
        for b in self.seg_buttons: b.setEnabled(True)
        self.combo_speed.setEnabled(True)
        self.lbl_time.setStyleSheet(self._time_css + f" color: {self._time_text_color()};")
        self.lbl_time.setText("00:00 / 00:00")
        self._sync_live_buttons()

    def _resume_playback(self):
        offer = self._resume_offer; self._resume_offer = None
        if not offer or offer[0] != self.current_path: return
        pos = offer[1]
        MS = QMediaPlayer.MediaStatus
        if self._seek_armed and self.player.mediaStatus() in (MS.BufferedMedia, MS.BufferingMedia, MS.LoadedMedia):
            self.player.setPosition(pos)
        else:
            self._pending_seek = pos
        logging.info(f"Continuando {os.path.basename(offer[0])} desde {pos} ms")
    def _reposition_banner(self):
        b = getattr(self, 'resume_banner', None)
        if b is not None and b.isVisible(): b.reposition()
        s = getattr(self, 'subs_overlay', None)
        if s is not None and s.isVisible(): s.reposition(); s.update()
        t = getattr(self, 'toast', None)
        if t is not None and t.isVisible(): t.reposition()
    def moveEvent(self, e):
        super().moveEvent(e); self._reposition_banner()
    def resizeEvent(self, e):
        super().resizeEvent(e); self._reposition_banner()
    def _set_cursor_hidden(self, hidden):
        if hidden and not self._cursor_hidden:
            QApplication.setOverrideCursor(QCursor(Qt.CursorShape.BlankCursor)); self._cursor_hidden = True
        elif not hidden and self._cursor_hidden:
            QApplication.restoreOverrideCursor(); self._cursor_hidden = False
    def hide_controls_fs(self):
        if self.isFullScreen() and not self.controls_hidden:
            self.controls_widget.hide(); self._set_cursor_hidden(True); self.controls_hidden = True
    def show_controls_fs(self):
        self.controls_widget.show(); self._set_cursor_hidden(False); self.controls_hidden = False
        if self.isFullScreen(): self.hide_timer.start()
    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
    def _is_video_area_event(self, obj, ev):
        try:
            if isinstance(obj, QWidget):
                if obj.window() is not self: return False
            elif isinstance(obj, QWindow):
                top = obj
                while top.parent() is not None: top = top.parent()
                if top != self.windowHandle(): return False
            else:
                return False
            if self.mv_active():
                return self.mv.tile_video_at(ev.globalPosition().toPoint()) is not None
            local = self.video_stack.mapFromGlobal(ev.globalPosition().toPoint())
            return self.video_stack.isVisible() and self.video_stack.rect().contains(local)
        except Exception:
            return False
    def _is_own_window(self, win):
        """¿Es la ventana del reproductor (o una de sus ventanas internas de vídeo), y no un diálogo o un menú?"""
        try:
            top = win
            while top.parent() is not None: top = top.parent()
            return top == self.windowHandle()
        except Exception:
            return False
    def _request_fs_toggle(self):
        now = time.monotonic()
        if now - self._last_fs_toggle > 0.35:
            self._last_fs_toggle = now
            QTimer.singleShot(0, self.toggle_fullscreen)
    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Type.Wheel:
            try:
                dy = ev.angleDelta().y()
                if dy != 0:
                    if obj is getattr(self, "slider", None):
                        self.seek_relative(5000 if dy > 0 else -5000)
                        return True
                    if isinstance(obj, QWindow) and self._is_video_area_event(obj, ev):
                        if ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
                            self.adjust_zoom(0.25 if dy > 0 else -0.25)
                        else:
                            self.change_volume(5 if dy > 0 else -5)
                        return True
            except Exception:
                pass
        if t == QEvent.Type.MouseButtonPress and isinstance(obj, QWindow) and self.mv_active() \
                and self._is_own_window(obj):
            # Solo los clics DENTRO de la ventana del reproductor eligen pantalla. Antes también contaban los clics
            # en otras ventanas que quedan encima de la cuadrícula (el buscador 🌍 de canales, los menús…): se
            # resaltaba la pantalla que había debajo del ratón y el canal elegido acababa en ella.
            try:
                tile = self.mv.tile_at(ev.globalPosition().toPoint())
                if tile is not None and tile is not self.mv.active: self.mv.activate(tile)
            except Exception: pass
        if t == QEvent.Type.MouseButtonPress:
            if isinstance(obj, QWindow) and self._is_video_area_event(obj, ev):
                if ev.button() == Qt.MouseButton.MiddleButton:
                    self.reset_video_zoom()
                    return True
                if ev.button() == Qt.MouseButton.LeftButton:
                    vb = self._active_vbox()
                    if vb.zoom_level > 1.01:
                        self._pan_dragging = True
                        self._pan_last_gp = ev.globalPosition().toPoint()
                    now = time.monotonic(); gp = ev.globalPosition().toPoint()
                    if now - self._last_press_t < 0.02 and gp == self._last_press_pos:
                        return False
                    interval = QApplication.styleHints().mouseDoubleClickInterval() / 1000.0
                    dist = QApplication.styleHints().startDragDistance() * 2
                    if (self._last_press_pos is not None and now - self._last_press_t <= interval
                            and (gp - self._last_press_pos).manhattanLength() <= dist):
                        self._last_press_t = 0.0; self._last_press_pos = None
                        self._pan_dragging = False
                        self._request_fs_toggle()
                    else:
                        self._last_press_t = now; self._last_press_pos = gp
        elif t == QEvent.Type.MouseButtonRelease:
            if self._pan_dragging:
                self._pan_dragging = False; self._pan_last_gp = None
        elif t == QEvent.Type.MouseButtonDblClick:
            if ev.button() == Qt.MouseButton.LeftButton and self._is_video_area_event(obj, ev):
                self._request_fs_toggle()
                return True
        elif t == QEvent.Type.Resize and obj is getattr(self, 'video_stack', None):
            self._reposition_banner()
        elif t == QEvent.Type.MouseMove:
            if self._pan_dragging and self._pan_last_gp is not None:
                gp = ev.globalPosition().toPoint()
                dx, dy = gp.x() - self._pan_last_gp.x(), gp.y() - self._pan_last_gp.y()
                self._pan_last_gp = gp
                self._active_vbox().pan_by(dx, dy)
            if self.isFullScreen():
                gp = ev.globalPosition().toPoint()
                if gp != self._last_mouse_gp:
                    self._last_mouse_gp = gp
                    if self.controls_hidden: self.show_controls_fs()
                    else: self.hide_timer.start()
        return False
    @staticmethod
    def _fmt_time(ms):
        mn, s = divmod(max(0, int(ms)) // 1000, 60); h, mn = divmod(mn, 60)
        return f"{mn:02}:{s:02}" if h == 0 else f"{h}:{mn:02}:{s:02}"
    def on_position(self, ms):
        if self.mv_active(): return
        if self.live_channel: return
        if self.ab_a is not None and self.ab_b is not None and (ms >= self.ab_b or ms < self.ab_a - 400):
            self.player.setPosition(int(self.ab_a)); return
        if not self.slider.isSliderDown(): self.slider.setValue(ms)
        self.lbl_time.setText(f"{self._fmt_time(ms)} / {self._fmt_time(self.duration)}")
        if not self.subtitles or not self.subs_enabled: return
        eff_ms = ms - self.sub_offset_ms
        txt = ""
        i = bisect.bisect_right(self._sub_starts, eff_ms) - 1
        for j in range(max(0, i - 5), i + 1):
            s_start, s_end, s_text = self.subtitles[j]
            if s_start <= eff_ms <= s_end: txt = s_text; break
        if txt != self._last_sub_text:
            self._last_sub_text = txt; self.subs_overlay.set_text(txt)
    def on_duration(self, d):
        if self.live_channel: self.duration = 0; return
        if getattr(self, "_compat_hls", None) and getattr(self, "_compat_known_dur", 0) > 0: return
        self.duration = d
        if not self.mv_active():
            self.slider.setRange(0, d)
            self._refresh_slider_markers()
    
    def play_pause(self):
        if self.mv_active():
            self.mv.active.toggle_play(); return
        if not self.current_path and not self.live_channel:
            # nada cargado (p. ej. tras ⏹): ▶ pone el vídeo seleccionado en la lista (o el primero)
            if self.filtered_list:
                row = self.list_widget.currentRow()
                self.load_media(row if 0 <= row < len(self.filtered_list) else 0)
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState: self.player.pause(); self.btn_play_ref.setText("▶")
        else: self.player.play(); self.btn_play_ref.setText("⏸")

    def stop_video(self):
        """
        ⏹ Detener: para el vídeo (o la TV / webcam) y SALE de él: la pantalla se queda en negro, la barra de
        tiempo a cero y no queda nada cargado (con ⏸ el vídeo solo se pausa). La lista de vídeos no se toca.
        En la multivista actúa sobre la pantalla resaltada (que conserva su lista).
        """
        if self.mv_active():
            self.mv.active.stop_and_exit(); self._mv_refresh_controls(); return
        if self._clip_rec is not None and self._clip_rec["tile"] is None: self._finish_clip_recording()
        if self.current_path:
            self._remember_position(self.current_path, self.player.position(), self.duration)
        if self.live_channel: self.rec_source_changed(None)
        self._compat_watch(None); self._cancel_compat(); self._gate_audio(False)
        self._exit_live_mode()
        self.player.stop(); self.player.setSource(QUrl())
        self.video_box.forget_source(); self.video_box.clear_image()
        self.current_path = None; self.current_index = -1; self.duration = 0
        self._pending_seek = None; self._resume_offer = None; self.resume_banner.cancel()
        self.subtitles = []; self._sub_starts = []; self._last_sub_text = None; self.subs_overlay.set_text("")
        self.ab_a = None; self.ab_b = None; self.slider.set_ab_range(None, None); self._refresh_ab_button()
        self.slider.setRange(0, 0); self.slider.setValue(0); self.slider.set_markers([], 0)
        self.lbl_time.setText("00:00 / 00:00"); self.btn_play_ref.setText("▶")
        self.list_widget.clearSelection(); self.update_fav_icon()
        self.setWindowTitle(APP_TITLE)

    def seek_start(self):
        p = self._ctl_player()
        self.was_playing_before_drag = (p.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
        p.pause()

    def seek_move(self, v):
        self._seek_pending_value = v
        if not self._seek_throttle.isActive(): self._seek_throttle.start()

    def _compat_clamp(self, ms):
        if not self._compat_hls or self.mv_active() or self._compat_thread is None or self._compat_known_dur <= 0:
            return ms
        listo = int(self._compat_known_dur * getattr(self, "_compat_pct", 0) / 100) - 4000
        if ms > listo:
            self.toast.show_message(f"⏳  Esa parte aún se está preparando ({self._compat_pct} %)", self.video_stage, ms=2500)
            return max(0, listo)
        return ms

    def _flush_seek(self):
        if self._seek_pending_value is not None:
            v = self._seek_pending_value; self._seek_pending_value = None
            self._ctl_player().setPosition(int(self._compat_clamp(v)))

    def seek_end(self):
        self._seek_throttle.stop()
        self._seek_pending_value = self.slider.value(); self._flush_seek()
        if self.was_playing_before_drag:
            self._ctl_player().play()

    def seek_segment(self, p):
        if self.mv_active():
            self.mv.active.seek_pct((p - 1) * 25); return
        if self.live_channel: return
        self.player.setPosition(int(self._compat_clamp((p-1)*self.duration/4))) if self.duration > 0 else None
    def set_speed(self, t):
        try: r = float(t.replace("x",""))
        except Exception: return
        if self.mv_active(): self.mv.active.set_rate(r); return
        self.player.setPlaybackRate(r)
    def toggle_mute(self):
        if self.mv_active():
            self.mv.set_sound_off(not self.mv.sound_off)
            return
        if self.audio.isMuted(): self.audio.setMuted(False); self.btn_mute.setText("🔊"); self.vol.setEnabled(True)
        else: self.audio.setMuted(True); self.btn_mute.setText("🔇"); self.vol.setEnabled(False)
    MODE_OFF = "#8FB3AE"
    MODE_ON = "#00897B"
    def toggle_random(self):
        if self.mv_active(): self.mv.active.toggle_shuffle(); return
        self.is_random = not self.is_random; self._refresh_mode_buttons()
    def toggle_loop(self):
        if self.mv_active(): self.mv.active.cycle_loop(); return
        self.loop_mode = (self.loop_mode + 1) % 3; self._refresh_mode_buttons()
    def _refresh_mode_buttons(self):
        self._paint_modes(self.is_random, self.loop_mode)
    def _paint_modes(self, is_random, loop_mode):
        on = is_random
        self.btn_rnd_ref.setIcon(make_icon("shuffle", self.MODE_ON if on else self.MODE_OFF))
        self.btn_rnd_ref.setToolTip("Aleatorio: activado" if on else "Aleatorio: desactivado")
        _set_active(self.btn_rnd_ref, on)
        kind = "repeat_one" if loop_mode == 2 else "repeat"
        self.btn_loop_ref.setIcon(make_icon(kind, self.MODE_ON if loop_mode else self.MODE_OFF))
        self.btn_loop_ref.setToolTip(("Repetición: desactivada", "Repetición: toda la lista", "Repetición: este vídeo")[loop_mode])
        _set_active(self.btn_loop_ref, loop_mode != 0)

    # ── Bucle A-B en vivo ──
    def _get_ab(self):
        if self.mv_active(): return self.mv.active.ab_a, self.mv.active.ab_b
        return self.ab_a, self.ab_b
    def _set_ab(self, a, b):
        if self.mv_active():
            self.mv.active.ab_a, self.mv.active.ab_b = a, b
            self.mv.active.update_info()
        else:
            self.ab_a, self.ab_b = a, b
        self.slider.set_ab_range(a, b)
        self._refresh_ab_button()
    def _refresh_ab_button(self):
        if not self.btn_ab_ref: return
        a, b = self._get_ab()
        if a is None:
            self.btn_ab_ref.setText("A⇄B")
            self.btn_ab_ref.setToolTip("Bucle A-B: desactivado (pulsa para marcar el inicio A)")
            _set_active(self.btn_ab_ref, False)
        elif b is None:
            self.btn_ab_ref.setText("A…")
            self.btn_ab_ref.setToolTip(f"Bucle A-B: Inicio A en {self._fmt_time(a)} (pulsa para marcar el fin B)")
            _set_active(self.btn_ab_ref, True)
        else:
            self.btn_ab_ref.setText("A⇄B")
            self.btn_ab_ref.setToolTip(f"Bucle A-B activo: {self._fmt_time(a)} ⇄ {self._fmt_time(b)} (pulsa para quitar)")
            _set_active(self.btn_ab_ref, True)
    def cycle_ab_loop(self):
        if not self._ctl_path(): return
        pos = self._ctl_player().position()
        a, b = self._get_ab()
        if a is None:
            self._set_ab(pos, None)
            self.toast.show_message(f"🔁  Bucle A-B: Inicio A fijado en {self._fmt_time(pos)}", self.video_stage, ms=1500)
        elif b is None:
            if pos == a: pos += 1000
            a_fin, b_fin = (a, pos) if a < pos else (pos, a)
            self._set_ab(a_fin, b_fin)
            self.toast.show_message(f"🔁  Bucle A-B activo: {self._fmt_time(a_fin)} ⇄ {self._fmt_time(b_fin)}", self.video_stage, ms=1800)
        else:
            self._set_ab(None, None)
            self.toast.show_message("🔁  Bucle A-B desactivado", self.video_stage, ms=1300)

    # ── Gestión de marcadores (añadir, saltar, renombrar, borrar) ──
    def _refresh_slider_markers(self):
        p = self._ctl_path()
        d = self._ctl_duration() or 100
        self.slider.set_markers(self.video_markers.get(p, []) if p else [], d, self.marker_names.get(p, {}) if p else {})

    def add_marker(self):
        p = self._ctl_path()
        if not p: return
        pos = self._ctl_player().position()
        if p not in self.video_markers: self.video_markers[p] = []
        if pos not in self.video_markers[p]:
            self.video_markers[p].append(pos); self.video_markers[p].sort()
        self._refresh_slider_markers()
        self.lbl_time.setStyleSheet(self._time_css + " color: #7E57C2;")
        QTimer.singleShot(500, lambda: self.lbl_time.setStyleSheet(self._time_css + f" color: {self._time_text_color()};"))
        self.toast.show_message(f"📍  Marcador añadido en {self._fmt_time(pos)}", self.video_stage, ms=1200)

    def _on_marker_jump(self, ms):
        if self._ctl_path():
            self._ctl_player().setPosition(int(self._compat_clamp(ms)))
            self.toast.show_message(f"📍  Saltando a marcador {self._fmt_time(ms)}", self.video_stage, ms=1000)

    def _on_marker_rename(self, ms):
        p = self._ctl_path()
        if not p: return
        cur_lbl = self.marker_names.get(p, {}).get(ms, "")
        txt, ok = QInputDialog.getText(self, "Etiqueta del Marcador", f"Nombre para el marcador en {self._fmt_time(ms)}:", text=cur_lbl)
        if ok:
            txt = txt.strip()
            if txt:
                self.marker_names.setdefault(p, {})[ms] = txt
            elif p in self.marker_names:
                self.marker_names[p].pop(ms, None)
            self._refresh_slider_markers()

    def _on_marker_delete(self, ms):
        p = self._ctl_path()
        if not p or p not in self.video_markers: return
        if ms in self.video_markers[p]:
            self.video_markers[p].remove(ms)
        if p in self.marker_names:
            self.marker_names[p].pop(ms, None)
        self._refresh_slider_markers()
        self.toast.show_message(f"🗑  Marcador en {self._fmt_time(ms)} eliminado", self.video_stage, ms=1200)

    def _on_marker_clear_all(self):
        p = self._ctl_path()
        if not p: return
        self.video_markers.pop(p, None)
        self.marker_names.pop(p, None)
        self._refresh_slider_markers()
        self.toast.show_message("🗑  Todos los marcadores del vídeo eliminados", self.video_stage, ms=1400)

    def _on_marker_set_ab(self, ms, point):
        a, b = self._get_ab()
        if point == "A":
            if b is not None and ms > b: a, b = b, ms
            else: a = ms
        else:
            if a is None: a = 0
            if ms < a: a, b = ms, a
            else: b = ms
        self._set_ab(a, b)

    def next_marker(self): self._jump_m(True)
    def prev_marker(self): self._jump_m(False)
    def _jump_m(self, n):
        p = self._ctl_path()
        if not p: return
        m = self.video_markers.get(p, []); cur = self._ctl_player().position(); t = -1
        if n: 
            for x in m: 
                if x > cur + 500: t = x; break
        else:
            for x in reversed(m):
                if x < cur - 500: t = x; break
        if t != -1: self._ctl_player().setPosition(t)
    def get_file_info(self, path): return file_info(path)
    def open_file(self):
        if self.mv_active():
            t = self._mv_target_tile()
            fs, _ = QFileDialog.getOpenFileNames(self, f"Vídeos para la pantalla {t.idx + 1}", "", VIDEO_FILTER)
            self._mv_add_paths(t, fs); return
        fs, _ = QFileDialog.getOpenFileNames(self, "Videos", "", VIDEO_FILTER); self.add_files(fs)
    def open_folder(self):
        mv_tile = self._mv_target_tile() if self.mv_active() else None
        d = QFileDialog.getExistingDirectory(self, f"Carpeta para la pantalla {mv_tile.idx + 1}" if mv_tile else "Carpeta")
        if not d: return
        self._start_scan(folders=[d], target=(mv_tile, os.path.basename(os.path.normpath(d))) if mv_tile else None)

    # ── Lectura de carpetas en segundo plano (con progreso) ──
    def _start_scan(self, folders=(), files=(), target=None, play_first=False, select_path=None,
                    label="Leyendo carpeta…", restoring=False):
        """
        Lee carpetas / rutas en segundo plano. Se ve un aviso encima de la lista con los vídeos encontrados,
        el porcentaje y un botón para cancelar, y la lista se va llenando mientras tanto.
        target=(pantalla, nombre): los vídeos van a esa pantalla de la multivista (al terminar).
        """
        if self._scan_thread is not None and self._scan_thread.isRunning():
            self.toast.show_message("⏳  Todavía se está leyendo otra carpeta: espera a que termine o cancélala (✕)",
                                    self.video_stage, ms=3500)
            return False
        th = MediaScanThread(folders, files, self)
        self._scan_thread = th; self._scan_target = target; self._scan_acc = []
        self._scan_play_first = play_first; self._scan_select = select_path
        self._scan_label_txt = label; self._restoring = restoring
        th.batch.connect(lambda infos, t=th: self._on_scan_batch(t, infos))
        th.progress.connect(lambda n, pct, t=th: self._on_scan_progress(t, n, pct))
        th.done.connect(lambda n, cancelled, t=th: self._on_scan_done(t, n, cancelled))
        th.finished.connect(th.deleteLater)
        self.scan_bar.setRange(0, 0)
        self.scan_label.setText(f"🔍 {label}")
        self.scan_box.show()
        th.start()
        return True

    def _cancel_scan(self):
        if self._scan_thread is not None and self._scan_thread.isRunning():
            self._scan_thread.stop(); self.scan_label.setText("Cancelando…")

    def _on_scan_batch(self, th, infos):
        if th is not self._scan_thread or not infos: return
        if self._scan_target:
            self._scan_acc.extend(infos); return
        self._add_infos(infos)
        if self._scan_play_first and not self.mv_active():
            self._scan_play_first = False
            idx = self._index_of(infos[0]['path'])
            if idx != -1: self.load_media(idx)

    def _on_scan_progress(self, th, n, pct):
        if th is not self._scan_thread: return
        txt = f"🔍 {self._scan_label_txt}  {n:,} vídeo(s)".replace(",", ".")
        if pct >= 0:
            txt += f"  ·  {pct} %"
            if self.scan_bar.maximum() != 100: self.scan_bar.setRange(0, 100)
            self.scan_bar.setValue(pct)
        else:
            if self.scan_bar.maximum() != 0: self.scan_bar.setRange(0, 0)   # barra «ocupado» hasta poder estimar
        self.scan_label.setText(txt)

    def _on_scan_done(self, th, total, cancelled):
        if th is not self._scan_thread: return
        self.scan_box.hide()
        restoring = self._restoring; self._restoring = False
        target = self._scan_target; self._scan_target = None
        acc = self._scan_acc; self._scan_acc = []
        self._scan_play_first = False
        if target:
            t, name = target[0], target[1]
            replace = len(target) > 2 and target[2]   # «Carpeta…» de la propia pantalla: sustituye su lista
            if acc and replace: t.playlist = []
            if acc or not cancelled: self._mv_add_paths(t, [i['path'] for i in acc], name)
        elif not restoring:
            n_txt = f"{total:,}".replace(",", ".")
            if cancelled:
                self.toast.show_message(f"⏹  Lectura cancelada: {n_txt} vídeo(s) añadidos", self.video_stage, ms=3000)
            elif total == 0:
                self.toast.show_message("Esa carpeta no tiene vídeos", self.video_stage)
            else:
                self.toast.show_message(f"✔  {n_txt} vídeo(s) leídos", self.video_stage, ms=2500)
        sel = self._scan_select; self._scan_select = None
        if sel and self.current_path is None:
            idx = self._index_of(sel)
            if idx != -1: self.list_widget.setCurrentRow(idx)
        self._scan_thread = None

    # ── lista propia de cada pantalla de la multivista ──
    def _mv_target_tile(self):
        return self.mv.active if self.mv.active in self.mv.visible_tiles() else self.mv.tiles[0]
    def _mv_add_paths(self, t, paths, name=""):
        paths = [p for p in paths if p and not os.path.basename(p).startswith("._")]
        if not paths:
            if name: self.toast.show_message("Esa carpeta no tiene vídeos", self.video_stage)
            return
        if not t.playlist:
            t.set_files(paths, name); self.mv.prepare_audio(t)
            n = len(paths)
        else:
            known = set(t.playlist); new = [p for p in paths if p not in known]
            start = len(t.playlist)
            t.playlist.extend(new); n = len(new)
            if name and not t.source_name: t.source_name = name
            if new and (t.live or not t.is_busy()):
                # pantalla con TV o sin nada sonando: empieza por lo recién añadido (y conserva el resto de su lista)
                if t.live: self.rec_source_changed(t)
                t._play_index(start); self.mv.prepare_audio(t)
            else:
                t._changed()
        self.mv.activate(t); self._tile_list_key = None; self._mv_refresh_controls()
        self.toast.show_message(f"▦  {n} vídeo(s) en la lista de la pantalla {t.idx + 1}", self.video_stage, ms=2500)
    def add_files(self, paths):
        existing = {x['path'] for x in self.playlist}
        infos = [self.get_file_info(p) for p in paths
                 if not os.path.basename(p).startswith("._") and p not in existing]
        self._add_infos(infos)
    def _add_infos(self, infos):
        existing = {x['path'] for x in self.playlist}
        for info in infos:
            if info['path'] not in existing:
                self.playlist.append(info); existing.add(info['path'])
        self.filter_list()
    def clear_playlist(self):
        if self.mv_active():
            t = self._mv_target_tile(); t.clear(); self._tile_list_key = None; self._mv_refresh_controls(); return
        if self._scan_thread is not None and not self._scan_target:   # que no siga llenando la lista vaciada
            self._cancel_scan(); self._scan_thread = None; self.scan_box.hide(); self._restoring = False
        if self.current_path: self._remember_position(self.current_path, self.player.position(), self.duration)
        self._exit_live_mode()
        self.current_path = None; self.current_index = -1; self.subtitles = []; self._sub_starts = []
        self.ab_a = None; self.ab_b = None; self.slider.set_ab_range(None, None); self._refresh_ab_button()
        self.resume_banner.cancel(); self._resume_offer = None; self.subs_overlay.set_text(""); self._last_sub_text = None
        self.playlist.clear(); self.filter_list(); self.player.stop(); self.lbl_time.setText("00:00 / 00:00"); self.setWindowTitle("Lista Vacía"); self.slider.setValue(0)
        self.slider.set_markers([], 0); self.update_fav_icon()
    def sort_playlist(self, mode):
        mode = mode.lower()
        if "a-z" in mode: self.filtered_list.sort(key=lambda x: x['name'].lower())
        elif "z-a" in mode: self.filtered_list.sort(key=lambda x: x['name'].lower(), reverse=True)
        elif "reciente" in mode: self.filtered_list.sort(key=lambda x: x['date'], reverse=True)
        elif "antiguo" in mode: self.filtered_list.sort(key=lambda x: x['date'])
        elif "grande" in mode: self.filtered_list.sort(key=lambda x: x['size'], reverse=True)
        elif "pequeño" in mode: self.filtered_list.sort(key=lambda x: x['size'])
        self.update_list_visuals()
    def open_size_filter(self):
        d = SizeFilterDialog(self, self.size_filter); 
        if d.exec(): self.size_filter = d.get_data(); self.filter_list()
    def update_list_visuals(self):
        folders_by_path = {}
        for k, val in self.fav_folders.items():
            for fp in val: folders_by_path.setdefault(fp, []).append(k)
        # Modelo: no se crea nada por vídeo, así que 40.000 vídeos se muestran al instante
        self.list_widget.pl_model.set_items(self.filtered_list, self.favorites, folders_by_path,
                                            QColor("#FFB300" if self._dark_mode else "#C77700"))
        self._sync_current_index()
    def _index_of(self, path):
        if not path: return -1
        for i, v in enumerate(self.filtered_list):
            if v['path'] == path: return i
        return -1
    def _sync_current_index(self):
        self.current_index = self._index_of(self.current_path)
        # solo si cambia: así, mientras se lee una carpeta, la lista no salta al vídeo actual en cada tanda
        if self.current_index != -1 and self.list_widget.currentRow() != self.current_index:
            self.list_widget.setCurrentRow(self.current_index)
    def filter_list(self):
        txt = self.search.text().lower(); fav_only = self.chk_fav.isChecked(); f_filter = self.combo_fav_folder.currentText()
        self.filtered_list = []
        def get_bytes(val, unit): return val * 1024 if unit == 'KB' else (val * 1048576 if unit == 'MB' else val * 1073741824)
        min_b = get_bytes(self.size_filter['min_val'], self.size_filter['min_unit'])
        max_b = get_bytes(self.size_filter['max_val'], self.size_filter['max_unit'])
        folder_set = set(self.fav_folders.get(f_filter, [])) if (fav_only and f_filter != "Todos") else None
        for v in self.playlist:
            p = v['path']
            if fav_only and (p not in self.favorites or (folder_set is not None and p not in folder_set)): continue
            if txt and txt not in v['name'].lower(): continue
            if v['size'] < min_b or (max_b > 0 and v['size'] > max_b): continue
            self.filtered_list.append(v)
        self.sort_playlist(self.combo_sort.currentText())

    def show_context_menu(self, pos):
        item = self.list_widget.itemAt(pos)
        if not item: return
        path = item.data(Qt.ItemDataRole.UserRole); menu = QMenu(self)
        menu.addAction("▶ Reproducir", lambda: self.play_item(item))
        mv_menu = menu.addMenu("▦ Enviar a Multivista")
        mv_menu.addAction("Primera pantalla libre", lambda: self._send_path_to_mv(path, None))
        mv_menu.addSeparator()
        for idx_t in range(MV_MAX):
            mv_menu.addAction(f"Pantalla {idx_t + 1}", lambda _c=False, p=path, ti=idx_t: self._send_path_to_mv(p, ti))
        menu.addSeparator()
        menu.addAction(f"📂 Mostrar en el {FILE_MANAGER}", lambda: show_in_explorer(path))
        menu.addAction("✏ Renombrar archivo…", lambda: self.rename_video_file(path))
        menu.addAction("🖼 Generar Hoja de Contacto (Mosaico)…", lambda: self.quick_contact_sheet(path))
        menu.addAction("ℹ Información técnica…", lambda: self.show_media_info_dialog(path))
        menu.addSeparator()
        fav = menu.addMenu("📁 Favoritos")
        fav.addAction("Quitar" if path in self.favorites else "Añadir", lambda: self.toggle_fav_path(path))
        fav.addAction("➕ Nueva Carpeta...", lambda: self.create_fav_folder_dialog(path))
        fav.addAction("🗑 Eliminar Carpeta...", self.delete_fav_folder_dialog)
        if self.fav_folders:
            fav.addSeparator(); fav.addSection("Añadir a:")
            for f in self.fav_folders.keys(): fav.addAction(f"📂 {f}", lambda c=False, p=path, n=f: self.add_to_fav_folder(p, n))
        in_f = [f for f, paths in self.fav_folders.items() if path in paths]
        if in_f:
            fav.addSeparator(); fav.addSection("Quitar de:")
            for f in in_f: fav.addAction(f"❌ {f}", lambda c=False, p=path, n=f: self.remove_from_fav_folder(p, n))
        menu.addSeparator()
        menu.addAction("✖ Quitar de la lista (sin borrar archivo)", lambda: self.remove_from_playlist(path))
        menu.addAction("🗑 Enviar a la papelera", self.delete_selected_video)
        menu.exec(self.list_widget.mapToGlobal(pos))

    def _send_path_to_mv(self, path, tile_idx=None):
        if not self.mv_active():
            self.toggle_multiview()
        if tile_idx is None:
            t = self.mv.first_free(grow=True) or self.mv.active
        else:
            if tile_idx >= self.mv.count: self.mv.set_count(tile_idx + 1)
            t = self.mv.tiles[tile_idx]
        self._mv_play_from_general(path, tile=t)   # con la lista entera, empezando por ese vídeo

    def remove_from_playlist(self, path):
        if path == self.current_path:
            self.player.stop(); self.player.setSource(QUrl())
            self.current_path = None; self.current_index = -1
        self.playlist = [v for v in self.playlist if v['path'] != path]
        self.filter_list()

    def rename_video_file(self, path):
        if not path or not os.path.exists(path): return
        old_name = os.path.basename(path)
        stem, ext = os.path.splitext(old_name)
        new_stem, ok = QInputDialog.getText(self, "Renombrar Archivo", "Nuevo nombre (sin extensión):", text=stem)
        if not (ok and new_stem.strip() and new_stem.strip() != stem): return
        new_name = new_stem.strip() + ext
        new_path = os.path.join(os.path.dirname(path), new_name)
        if os.path.exists(new_path):
            QMessageBox.warning(self, "Ya existe", f"Ya existe un archivo llamado:\n{new_name}")
            return
        was_playing = (path == self.current_path)
        saved_pos = self.player.position() if was_playing else 0
        if was_playing:
            self.player.stop(); self.player.setSource(QUrl())
        self.mv.release_path(path)
        try:
            os.rename(path, new_path)
        except Exception as e:
            QMessageBox.critical(self, "Error al renombrar", f"No se pudo renombrar el archivo:\n{e}")
            if was_playing:
                self.player.setSource(QUrl.fromLocalFile(path)); self.player.setPosition(saved_pos); self.player.play()
            return
        for v in self.playlist:
            if v['path'] == path:
                v['path'] = new_path; v['name'] = new_name
        if path in self.favorites:
            self.favorites.discard(path); self.favorites.add(new_path)
        for flist in self.fav_folders.values():
            for i, fp in enumerate(flist):
                if fp == path: flist[i] = new_path
        if path in self.playback_history:
            self.playback_history[new_path] = self.playback_history.pop(path)
        if path in self.video_markers:
            self.video_markers[new_path] = self.video_markers.pop(path)
        if path in self.marker_names:
            self.marker_names[new_path] = self.marker_names.pop(path)
        if was_playing:
            self.current_path = new_path
        self.filter_list()
        if was_playing:
            idx = self._index_of(new_path)
            if idx != -1:
                self.playback_history[new_path] = saved_pos
                self.load_media(idx)
        self.toast.show_message(f"✏  Renombrado a {new_name}", self.video_stage)

    def show_media_info_dialog(self, path):
        if not path or not os.path.exists(path): return
        info = probe_media_info(path)
        dlg = QDialog(self); dlg.setWindowTitle("Información Técnica del Vídeo"); dlg.resize(520, 340)
        dlg.setStyleSheet(get_active_stylesheet())
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        for k, v in info.items():
            lbl_v = QLineEdit(str(v)); lbl_v.setReadOnly(True)
            form.addRow(f"{k}:", lbl_v)
        gb = QGroupBox("Propiedades del Archivo"); gb.setLayout(form); lay.addWidget(gb)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject); bb.accepted.connect(dlg.accept)
        lay.addWidget(bb)
        dlg.exec()

    def quick_contact_sheet(self, path):
        if not path or not os.path.exists(path): return
        out_dir = self.snapshots_folder()
        out_file = os.path.join(out_dir, f"Mosaico_{Path(path).stem}_4x4.jpg")
        self.toast.show_message("🖼  Generando hoja de contacto 4×4...", self.video_stage, ms=3000)
        QApplication.processEvents()
        ok, res = generate_contact_sheet(path, out_file, rows=4, cols=4)
        if ok:
            self.last_snapshot = out_file
            self.toast.show_message("🖼  Hoja de contacto guardada", self.video_stage)
            open_item_system(out_file)
        else:
            self.toast.show_message(f"⚠  Error al crear mosaico: {res}", self.video_stage, error=True)

    def create_fav_folder_dialog(self, path):
        n, ok = QInputDialog.getText(self, "Nueva Carpeta", "Nombre:"); 
        if ok and n: self.fav_folders.setdefault(n, []); self.update_fav_folder_combo(); self.add_to_fav_folder(path, n)
    def delete_fav_folder_dialog(self):
        if not self.fav_folders: return
        n, ok = QInputDialog.getItem(self, "Eliminar", "Carpeta:", list(self.fav_folders.keys()), 0, False)
        if ok and n: 
            if QMessageBox.question(self, "Confirmar", f"¿Borrar '{n}'?") == QMessageBox.StandardButton.Yes: del self.fav_folders[n]; self.update_fav_folder_combo(); self.filter_list()
    def add_to_fav_folder(self, path, folder):
        self.favorites.add(path); 
        if path not in self.fav_folders[folder]: self.fav_folders[folder].append(path)
        self.filter_list(); self.update_fav_icon()
    def remove_from_fav_folder(self, path, folder):
        if path in self.fav_folders.get(folder, []): self.fav_folders[folder].remove(path); self.filter_list()
    def update_fav_folder_combo(self):
        c = self.combo_fav_folder.currentText(); self.combo_fav_folder.blockSignals(True); self.combo_fav_folder.clear(); self.combo_fav_folder.addItem("Todos")
        for f in self.fav_folders: self.combo_fav_folder.addItem(f)
        if self.combo_fav_folder.findText(c) != -1: self.combo_fav_folder.setCurrentText(c)
        self.combo_fav_folder.blockSignals(False)
    def on_fav_mode_changed(self): self.combo_fav_folder.setEnabled(self.chk_fav.isChecked()); self.filter_list()
    def toggle_fav_path(self, path):
        if path in self.favorites:
            self.favorites.remove(path)
            for f in self.fav_folders: 
                if path in self.fav_folders[f]: self.fav_folders[f].remove(path)
        else: self.favorites.add(path)
        self.filter_list(); self.update_fav_icon()
    def export_favs(self):
        p, _ = QFileDialog.getSaveFileName(self, "Backup", "", "JSON (*.json)")
        if not p: return
        try:
            with open(p, 'w', encoding='utf-8') as f:
                json.dump({"favorites": list(self.favorites), "folders": self.fav_folders}, f, indent=4)
        except Exception as e:
            logging.error(f"Backup favoritos: {e}")
            QMessageBox.critical(self, "Error", f"No se pudo guardar la copia:\n{e}")
    def import_favs(self):
        p, _ = QFileDialog.getOpenFileName(self, "Cargar", "", "JSON (*.json)")
        if not p: return
        try:
            with open(p, 'r', encoding='utf-8') as f:
                d = json.load(f)
            favs = d.get("favorites", []) if isinstance(d, dict) else None
            folders = d.get("folders", {}) if isinstance(d, dict) else None
            if not isinstance(favs, list) or not isinstance(folders, dict):
                raise ValueError("El archivo no tiene el formato de una copia de favoritos.")
            self.favorites = set(x for x in favs if isinstance(x, str))
            self.fav_folders = {str(k): [x for x in v if isinstance(x, str)] for k, v in folders.items() if isinstance(v, list)}
        except Exception as e:
            logging.error(f"Cargar favoritos: {e}")
            QMessageBox.critical(self, "Error", f"No se pudo cargar el archivo:\n{e}")
            return
        self.update_fav_folder_combo(); self.filter_list(); self.update_fav_icon()
    def _general_list_from(self, path):
        """(rutas de la lista general visible, posición de `path` en ella); si no está, solo ese vídeo."""
        paths = [v['path'] for v in self.filtered_list]
        try: return paths, paths.index(path)
        except ValueError: return [path], 0

    def _mv_play_from_general(self, path, tile=None):
        """Pone en una pantalla de la multivista la lista general entera, empezando por `path` (así la pantalla
        conserva la lista y sigue con los vídeos siguientes, como el reproductor normal)."""
        t = tile or (self.mv.active if self.mv.active in self.mv.visible_tiles() else self.mv.tiles[0])
        paths, start = self._general_list_from(path)
        t.set_files(paths, "Lista general" if len(paths) > 1 else "", start=start, keep_start=True)
        self.mv.prepare_audio(t); self.mv.activate(t)
        self._tile_list_key = None; self._mv_refresh_controls()
        return t

    def play_item(self, item):
        if self.mv_active():
            row = self.list_widget.row(item)
            if 0 <= row < len(self.filtered_list): self._mv_play_from_general(self.filtered_list[row]['path'])
            return
        self.load_media(self.list_widget.row(item))
    def next_video(self):
        if self.mv_active():
            self.mv.active.step(1); return
        if not self.filtered_list: return
        if self.is_random:
            n = len(self.filtered_list)
            idx = random.randrange(n)
            if n > 1 and idx == self.current_index:
                idx = (idx + random.randrange(1, n)) % n
            if self.current_path:
                self._random_back.append(self.current_path); del self._random_back[:-200]
            self.load_media(idx); return
        idx = self.current_index + 1
        if idx >= len(self.filtered_list):
            if self.loop_mode == 1: idx = 0
            else: return
        self.load_media(idx)
    def prev_video(self):
        if self.mv_active():
            self.mv.active.step(-1); return
        if self.is_random:
            while self._random_back:
                idx = self._index_of(self._random_back.pop())
                if idx != -1: self.load_media(idx); return
        if self.current_index > 0: self.load_media(self.current_index - 1)
    def media_status(self, st):
        MS = QMediaPlayer.MediaStatus
        if self.live_channel:
            self.tuner.on_status(st); return
        if st == MS.LoadingMedia:
            self._seek_armed = True
        elif st in (MS.LoadedMedia, MS.BufferedMedia):
            self._invalid_streak = 0
            if st == MS.BufferedMedia and self._pending_seek and getattr(self, '_seek_armed', False):
                pos = self._pending_seek; self._pending_seek = None
                self.player.setPosition(int(pos))
            self._update_frame_rate()
        elif st == MS.EndOfMedia:
            if self.current_path: self.playback_history.pop(self.current_path, None)
            self.resume_banner.cancel(); self._resume_offer = None; self.subs_overlay.set_text(""); self._last_sub_text = None
            if self.loop_mode == 2: self.player.setPosition(0); self.player.play()
            else: self.next_video()
        elif st == MS.InvalidMedia:
            p = self.current_path
            if (p and not self._compat_hls and FFMPEG_EXE and os.path.isfile(p) and p not in self._compat_failed
                    and not compat_cached(p) and not (self._compat_thread and self._compat_thread.src == p)):
                logging.warning(f"Qt no puede abrir {p} ({self.player.errorString()}): se prepara una copia compatible")
                self._compat_watch(None); self._start_compat(p); return
            if self._compat_thread is not None and self._compat_thread.src == p: return
            self._pending_seek = None
            self.resume_banner.cancel(); self._resume_offer = None; self.subs_overlay.set_text(""); self._last_sub_text = None
            self._invalid_streak += 1
            name = os.path.basename(self.current_path) if self.current_path else "?"
            logging.error(f"No se pudo reproducir: {self.current_path} ({self.player.errorString()})")
            self.setWindowTitle(f"⚠ No se pudo abrir: {name}")
            self.btn_play_ref.setText("▶")
            if self._invalid_streak < len(self.filtered_list):
                QTimer.singleShot(600, self.next_video)
    def toggle_fav(self):
        p = self._ctl_path()
        if p: self.toggle_fav_path(p)
    def update_fav_icon(self):
        p = self._ctl_path()
        is_fav = bool(p) and p in self.favorites
        self.btn_fav_ref.setIcon(make_icon("star", "#7E57C2", active=is_fav))
        self.btn_fav_ref.setToolTip("Quitar de favoritos" if is_fav else "Añadir a favoritos")
        _set_active(self.btn_fav_ref, is_fav)

    def open_recorte_videos(self):
        dialog = RecorteVideosDialog(self)
        dialog.show()

    def open_limpiar_videos(self):
        dialog = ExperimentalDialog(self)
        dialog.show()

    def open_eq(self):
        p = self._ctl_path()
        if p: VideoEqualizerDialog(self, p, self._ctl_player().position()).exec()
    def open_frames(self):
        p = self._ctl_path()
        if p:
            if self.frames_dialog is not None and self.frames_dialog.is_running():
                self.frames_dialog.show(); self.frames_dialog.raise_(); self.frames_dialog.activateWindow()
                return
            self._ctl_player().pause()
            self.frames_dialog = FramesDialog(self, p)
            self.frames_dialog.show()
        else: QMessageBox.warning(self,"Info","Reproduce un video primero.")
    def open_shortcuts(self): 
        d = ShortcutsEditor(self, self.shortcuts_map); 
        if d.exec(): self.shortcuts_map = d.get_s(); self._apply_shortcuts()
    def open_log_viewer(self): LogViewerDialog(self).exec()

    @staticmethod
    def _transform_snap_img(img: QImage, vb: FitVideoBox) -> QImage:
        if img is None or img.isNull(): return img
        if vb.mirror_h:
            img = img.mirrored(True, False)
        if vb.extra_rotation:
            from PyQt6.QtGui import QTransform
            tr = QTransform(); tr.rotate(vb.extra_rotation)
            img = img.transformed(tr, Qt.TransformationMode.SmoothTransformation)
        return img
    
    def _grab_current_frame(self):
        try:
            img = self.video_box.raw_image()   # tal cual llega del vídeo (el giro/espejo extra se aplica abajo)
            if img is not None and not img.isNull(): return self._transform_snap_img(img, self.video_box)
        except Exception as e:
            logging.warning(f"Captura directa no disponible: {e}")
        return None

    def snapshot(self):
        if self.mv_active():
            t = self.mv.active
            if not t.is_busy(): return
            try:
                raw = t.vbox.raw_image()
                img = self._transform_snap_img(raw, t.vbox) if raw is not None else None
                base = safe_file_part(t.live) if t.live else os.path.splitext(os.path.basename(t.current_path()))[0][:40]
                fp = os.path.join(self.snapshots_folder(), f"Snap_{base}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]}.jpg")
                if img is not None and not img.isNull() and img.save(fp, "JPG", 95):
                    self.last_snapshot = fp
                    self.toast.show_message(f"📷  Captura de la pantalla {t.idx + 1} guardada", self.video_stack)
                else:
                    self.toast.show_message("⚠  No se pudo guardar la captura", self.video_stack, error=True)
            except Exception as e:
                logging.error(f"Snap multivista: {e}")
                self.toast.show_message("⚠  No se pudo guardar la captura", self.video_stack, error=True)
            return
        if not self.current_path and not self.live_channel: return
        try:
            folder = self.snapshots_folder()
            canal = f"_{safe_file_part(self.live_channel)}" if self.live_channel else ""
            fn = f"Snap{canal}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]}.jpg"; fp = os.path.join(folder, fn)
            img = self._grab_current_frame()
            if img is not None:
                ok = img.save(fp, "JPG", 95)
            elif self.live_channel:
                ok = False
            else:
                c = cv2.VideoCapture(self.current_path); c.set(cv2.CAP_PROP_POS_MSEC, self.player.position()); r, f = c.read(); c.release()
                ok = r and imwrite_unicode(fp, f)
            if not ok:
                self.toast.show_message("⚠  No se pudo guardar la captura", self.video_stack, error=True)
                return
            self.last_snapshot = fp
            self.toast.show_message("📷  Captura guardada", self.video_stack)
            logging.info(f"Captura guardada: {fp}")
        except Exception as e:
            logging.error(f"Snap error: {e}")
            self.toast.show_message("⚠  No se pudo guardar la captura", self.video_stack, error=True)

    @staticmethod
    def snapshots_folder():
        pics = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        folder = os.path.join(pics, "Capturas Reprodux")
        try: os.makedirs(folder, exist_ok=True)
        except Exception: folder = pics
        return folder

    def _latest_snapshot(self):
        if self.last_snapshot and os.path.exists(self.last_snapshot): return self.last_snapshot
        candidatos = []
        pics = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        for d in (self.snapshots_folder(), pics):
            try:
                candidatos += [os.path.join(d, f) for f in os.listdir(d)
                               if (f.startswith("Snap") or f.startswith("Mosaico_")) and f.lower().endswith(".jpg")]
            except Exception: pass
        return max(candidatos, key=os.path.getmtime) if candidatos else None

    def open_last_snapshot(self):
        fp = self._latest_snapshot()
        if fp: open_item_system(fp)
        else: self.toast.show_message("Todavía no hay capturas", self.video_stack)

    def open_snapshots_folder(self):
        open_item_system(self.snapshots_folder(), True)

    def delete_selected_video(self):
        tile_mode = self.mv_active() and self._tile_list_mode()
        if tile_mode:
            path, _i = self._tile_list_path(self.tile_list.currentIndex())
            if path is None:
                QMessageBox.warning(self, "Sin selección", "Selecciona un video de la lista primero.")
                return
            name = os.path.basename(path)
            selected_row = self._index_of(path)
        else:
            selected_row = self.list_widget.currentRow()
            if selected_row == -1 or selected_row >= len(self.filtered_list):
                QMessageBox.warning(self, "Sin selección", "Selecciona un video de la lista primero.")
                return
            data = self.filtered_list[selected_row]
            path = data['path']
            name = data['name']

        if not self.chk_direct_delete.isChecked():
            reply = QMessageBox.question(
                self, "Confirmar eliminación",
                f"¿Enviar a la papelera de reciclaje?\n\n📄 {name}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        if not SEND2TRASH_AVAILABLE:
            QMessageBox.critical(
                self, "Módulo no encontrado",
                "El módulo 'send2trash' no está instalado.\n\n"
                "Instálalo con:\n    pip install send2trash"
            )
            return

        try:
            is_current = (path == self.current_path)
            remaining = len(self.filtered_list) - 1
            if not is_current or self.mv_active() or selected_row < 0:
                next_index = -1
            elif remaining <= 0:
                next_index = -1          
            elif selected_row >= remaining:
                next_index = remaining - 1   
            else:
                next_index = selected_row    

            if is_current:
                self.player.stop()
                self.player.setSource(QUrl())
                self.current_index = -1; self.current_path = None; self._pending_seek = None
                self.subtitles = []; self._sub_starts = []
                self.resume_banner.cancel(); self._resume_offer = None; self.subs_overlay.set_text(""); self._last_sub_text = None
                self.slider.set_markers([], 0); self.update_fav_icon()
                self.btn_play_ref.setText("▶")
                self.setWindowTitle(APP_TITLE)
                self.lbl_time.setText("00:00 / 00:00")
                self.slider.setValue(0)

            self.playlist = [v for v in self.playlist if v['path'] != path]
            self.favorites.discard(path)
            for folder_paths in self.fav_folders.values():
                if path in folder_paths:
                    folder_paths.remove(path)
            self.playback_history.pop(path, None)
            self.video_markers.pop(path, None)
            self.marker_names.pop(path, None)

            self.filter_list()
            self.mv.release_path(path)
            self._tile_list_key = None; self._mv_refresh_controls()
            normalized_path = os.path.normpath(path)

            def do_trash(intento=1):
                try:
                    send2trash.send2trash(normalized_path)
                    logging.info(f"Video enviado a la papelera: {normalized_path}")
                except Exception as ex:
                    if is_current and intento < 6 and os.path.exists(normalized_path):
                        QTimer.singleShot(400, lambda: do_trash(intento + 1)); return
                    QMessageBox.critical(self, "Error", f"No se pudo enviar a la papelera:\n{str(ex)}")
                    logging.error(f"Error al borrar {normalized_path}: {ex}")
                    return
                if next_index != -1 and next_index < len(self.filtered_list):
                    self.load_media(next_index)

            if is_current:
                QTimer.singleShot(400, do_trash)
            else:
                do_trash()

        except Exception as e:
            QMessageBox.critical(self, "Error", f"No se pudo enviar a la papelera:\n{str(e)}")
            logging.error(f"Error al borrar {path}: {e}")

    def _stop_background_work(self):
        try:
            if self._clip_rec is not None: self._finish_clip_recording()
            if self._live_recorder is not None and self._live_recorder.isRunning():
                # el .ts del directo se puede ver aunque no dé tiempo a pasarlo a MP4
                self._live_recorder.stop_recording(); self._live_recorder.wait(45000)
        except Exception: pass
        try:
            if self.frames_dialog is not None: self.frames_dialog.close()
        except Exception: pass
        for dlg in self.findChildren(QDialog):
            w = getattr(dlg, 'worker', None)
            try:
                if w is not None and w.isRunning():
                    try: w.done.disconnect()
                    except Exception: pass
                    w.procesando = False; w.wait(15000)
            except Exception: pass
        try:
            if self._scan_thread is not None and self._scan_thread.isRunning():
                self._scan_thread.stop(); self._scan_thread.wait(5000)
        except Exception: pass

    def _prune_state(self):
        deadline = time.monotonic() + 1.0
        dir_ok = {}
        def gone(p):
            if time.monotonic() > deadline: return False
            d = os.path.dirname(p)
            if d not in dir_ok: dir_ok[d] = os.path.isdir(d)
            return dir_ok[d] and not os.path.exists(p)
        try:
            if len(self.playback_history) > 3000:
                self.playback_history = dict(list(self.playback_history.items())[-3000:])
            self.video_markers = {p: v for p, v in self.video_markers.items() if v and not gone(p)}
            self.marker_names = {p: {str(k): str(lbl) for k, lbl in d.items() if lbl}
                                 for p, d in self.marker_names.items() if d and p in self.video_markers}
            self.playback_history = {p: v for p, v in self.playback_history.items() if not gone(p)}
        except Exception as ex:
            logging.error(f"Limpieza de estado: {ex}")

    def closeEvent(self, e):
        logging.info("Cerrando ReproduZtor...")
        self.resume_banner.cancel(); self.subs_overlay.set_text("")
        self._set_cursor_hidden(False)
        self.mv.stop_all(for_exit=True)
        self._stop_background_work()
        self._compat_timer.stop(); COMPAT.cancel_all(wait=True)
        if self._world_dlg is not None: self._world_dlg.close()
        if self._webcam_dlg is not None: self._webcam_dlg.close()
        if self.current_path:
            self._remember_position(self.current_path, self.player.position(), self.duration)
        self._prune_state()
        # PRIVACIDAD: la lista de vídeos y el último vídeo NO se guardan (antes, al abrir, la siguiente persona
        # veía lo que había reproducido la anterior). Tampoco queda ninguna lista antigua en la configuración.
        try:
            atomic_json_dump(STATE_FILE, {
                'favorites': list(self.favorites),
                'shortcuts': self.shortcuts_map,
                'markers': self.video_markers,
                'marker_names': {p: {str(k): v for k, v in d.items()} for p, d in self.marker_names.items()},
                'history': self.playback_history,
                'folders': self.fav_folders,
                'custom_channels': {k: v for k, v in CUSTOM_LIVE_CHANNELS.items() if k not in TEMP_STREAM_NAMES},
                'world_favs': WORLD_FAVS,
                'webcam_favs': WEBCAM_FAVS,
                'mv_profiles': self.mv_profiles,
                'ui': {
                    'tools_collapsed': self._tools_collapsed,
                    'mv_count': self.mv.count,
                    'fit_mode': self.video_box.fit_mode,
                    'dark_mode': self._dark_mode,
                    'always_on_top': self._always_on_top,
                    'volume': self.vol.value(),
                    'muted': self.audio.isMuted(),
                    'is_random': self.is_random,
                    'loop_mode': self.loop_mode,
                    'sort_mode': self.combo_sort.currentText(),
                }
            })
        except Exception as ex:
            logging.error(f"No se pudo guardar la configuración: {ex}")
        try:   # privacidad: que la copia de seguridad tampoco conserve una lista de vídeos de versiones anteriores
            bak = STATE_FILE + ".bak"
            if os.path.isfile(bak) and '"playlist"' in open(bak, encoding="utf-8", errors="replace").read():
                shutil.copy2(STATE_FILE, bak)
        except Exception:
            pass
        e.accept()

    def _load_state(self):
        d = load_json_with_backup(STATE_FILE)
        if not d and os.path.exists(LEGACY_STATE_FILE):
            # Primera ejecución de ReproduZtor: importa favoritos, marcadores e historial de Reprodux sin tocar su archivo
            d = load_json_with_backup(LEGACY_STATE_FILE)
        if not d: return
        try:
            favs = d.get('favorites', [])
            self.favorites = set(x for x in favs if isinstance(x, str)) if isinstance(favs, list) else set()
            markers = d.get('markers', {})
            self.video_markers = {p: sorted(int(x) for x in v) for p, v in markers.items() if isinstance(v, list)} if isinstance(markers, dict) else {}
            mnames = d.get('marker_names', {})
            if isinstance(mnames, dict):
                self.marker_names = {p: {int(k): str(v) for k, v in md.items() if str(k).isdigit()}
                                     for p, md in mnames.items() if isinstance(md, dict)}
            hist = d.get('history', {})
            self.playback_history = {p: int(v) for p, v in hist.items() if isinstance(v, (int, float))} if isinstance(hist, dict) else {}
            folders = d.get('folders', {})
            self.fav_folders = {str(k): [x for x in v if isinstance(x, str)] for k, v in folders.items() if isinstance(v, list)} if isinstance(folders, dict) else {}
            if isinstance(d.get('shortcuts'), dict):
                self.shortcuts_map.update({k: str(v) for k, v in d['shortcuts'].items()})
            cch = d.get('custom_channels', {})
            if isinstance(cch, dict):
                # los enlaces de una sola vez que versiones anteriores guardaban por error se descartan
                CUSTOM_LIVE_CHANNELS.update({str(k): [str(u) for u in v if isinstance(u, str)] for k, v in cch.items()
                                             if isinstance(v, list) and str(k) not in TEMP_STREAM_NAMES})
            cf = d.get('webcam_favs', {})
            if isinstance(cf, dict):
                WEBCAM_FAVS.update({str(k): {"t": str(v.get("t", k)), "c": str(v.get("c", "")), "r": str(v.get("r", ""))}
                                    for k, v in cf.items() if isinstance(v, dict)})
            wf = d.get('world_favs', {})
            if isinstance(wf, dict):
                WORLD_FAVS.update({str(k): {"u": str(v.get("u", "")), "n": str(v.get("n", "")), "c": [str(c) for c in v.get("c", []) if isinstance(c, str)]}
                                   for k, v in wf.items() if isinstance(v, dict) and str(k).startswith(WORLD_PREFIX) and v.get("u")})
            mv_p = d.get('mv_profiles', {})
            if isinstance(mv_p, dict):
                self.mv_profiles = mv_p
            pl = d.get('playlist', [])
            if isinstance(pl, list):
                pass   # (privacidad: una lista guardada por versiones anteriores se ignora y se borra al cerrar)
            ui = d.get('ui', {})
            if isinstance(ui, dict):
                self._tools_collapsed = bool(ui.get('tools_collapsed', False))
                try: self._mv_count = max(1, min(MV_MAX, int(ui.get('mv_count', 4))))
                except (TypeError, ValueError): pass
                if ui.get('fit_mode') in FIT_MODES: self._fit_mode = ui['fit_mode']
                self._dark_mode = bool(ui.get('dark_mode', False))
                self._always_on_top = bool(ui.get('always_on_top', False))
                try: self._saved_volume = max(0, min(100, int(ui.get('volume', 70))))
                except (TypeError, ValueError): pass
                self._saved_muted = bool(ui.get('muted', False))
                self.is_random = bool(ui.get('is_random', False))
                try: self.loop_mode = int(ui.get('loop_mode', 0)) % 3
                except (TypeError, ValueError): pass
                if isinstance(ui.get('sort_mode'), str): self._saved_sort = ui['sort_mode']
        except Exception as ex:
            logging.error(f"Configuración con datos no válidos, se ignoran: {ex}")

def _probar_webcams():
    """Diagnóstico: «ReproduZtor.exe --probar-webcams» busca webcams, saca el enlace de una y lo apunta en el registro."""
    t0 = time.monotonic()
    cams = _yt_search_live("Canary Islands live webcam")
    logging.info(f"PRUEBA WEBCAMS: búsqueda -> {len(cams)} en directo en {time.monotonic() - t0:.1f} s")
    url = resolve_webcam(cams[0]["id"]) if cams else None
    logging.info(f"PRUEBA WEBCAMS: enlace -> {'OK' if url else 'FALLO'} ({WEBCAM_LAST_ERROR['msg'][:200]})")
    return 0 if url else 1

if __name__ == "__main__":
    if "--probar-webcams" in sys.argv:
        _code = _probar_webcams(); logging.shutdown(); os._exit(_code)
    os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    
    app = QApplication(sys.argv)
    app.setApplicationName("ReproduZtor")
    app.setStyle("Fusion")
    _root_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    for _ic in (os.path.join(_root_dir, "reprodux.icns"), os.path.join(_root_dir, "reprodux.ico"), os.path.join(_root_dir, "Reproductor Clásico", "reprodux.ico")):
        if os.path.exists(_ic):
            app.setWindowIcon(QIcon(_ic)); break
    _screen_fitter = ScreenFitter(app); app.installEventFilter(_screen_fitter)
    _file_opener = MacFileOpener(app); app.installEventFilter(_file_opener)
    if IS_MAC:
        # 'Segoe UI' es de Windows: en Mac se usa la letra del sistema sin que Qt la busque cada vez
        for _fam in ("Segoe UI", "Segoe UI Symbol"):
            QFont.insertSubstitution(_fam, "Helvetica Neue")
    p = UltraPlayerUltimate()
    p.show()
    _file_opener.attach(p)
    if len(sys.argv) > 1:
        QTimer.singleShot(100, lambda: p.open_from_args(sys.argv[1:]))
    code = app.exec()
    logging.shutdown()
    os._exit(code)