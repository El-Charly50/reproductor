# -*- coding: utf-8 -*-
import sys
import subprocess
import importlib
import os
import re
import requests
import vlc
import json
import logging
import time
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed

# Intentar importar pychromecast y zeroconf. Si no están, se informará al usuario.
try:
    import pychromecast
    from pychromecast import CastBrowser, SimpleCastListener
    import zeroconf
    from pychromecast import Chromecast
    PYCHROMECAST_AVAILABLE = True
except ImportError:
    PYCHROMECAST_AVAILABLE = False
    print("Advertencia: pychromecast o zeroconf no están instalados. La funcionalidad de Chromecast no estará disponible.")

from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QMessageBox, QScrollArea, QCheckBox, QGroupBox, QListWidget,
    QTabWidget, QDialog, QTextEdit, QListWidgetItem, QFileDialog, QFrame,
    QSlider, QStyle, QMenu, QProgressBar, QGraphicsOpacityEffect, QTreeWidget, QTreeWidgetItem, QSizePolicy,
    QInputDialog, QAbstractItemView # Importar QAbstractItemView para scrollToItem
)
from PyQt6.QtGui import QIcon, QAction, QKeySequence, QCursor, QFont
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QPropertyAnimation, QEasingCurve, QSize

# Configurar logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# --- Archivos de configuración ---
TRUSTED_DEVICES_FILE = "trusted_cast_devices.json"
CONFIG_FILE = "iptv_config.json"
CACHE_DIR = "m3u_cache"
CACHE_TIMEOUT = 24 * 60 * 60  # 24 horas en segundos

def load_trusted_devices():
    """Carga los dispositivos Chromecast de confianza desde un archivo JSON."""
    if os.path.exists(TRUSTED_DEVICES_FILE):
        try:
            with open(TRUSTED_DEVICES_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except json.JSONDecodeError as e:
            logger.error(f"Error al leer {TRUSTED_DEVICES_FILE}: {e}. Se creará un archivo nuevo.")
            return []
    return []

def save_trusted_devices(devices):
    """Guarda los dispositivos Chromecast de confianza en un archivo JSON."""
    try:
        with open(TRUSTED_DEVICES_FILE, "w", encoding="utf-8") as f:
            json.dump(devices, f, indent=2)
    except IOError as e:
        logger.error(f"Error al guardar {TRUSTED_DEVICES_FILE}: {e}")

def load_config():
    """Carga la configuración de la aplicación desde un archivo JSON."""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except json.JSONDecodeError as e:
            logger.error(f"Error al leer {CONFIG_FILE}: {e}. Se creará una configuración nueva.")
            return {}
    return {}

def save_config(cfg):
    """Guarda la configuración de la aplicación en un archivo JSON."""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except IOError as e:
        logger.error(f"Error al guardar {CONFIG_FILE}: {e}")

# --- Verificación de módulos requeridos (solo informativo, no instala) ---
def check_required_modules():
    """Verifica si los módulos esenciales están instalados y advierte si no."""
    required_modules = ["requests", "PyQt6", "vlc"]
    missing_modules = []
    for module in required_modules:
        try:
            importlib.import_module(module)
        except ImportError:
            missing_modules.append(module)

    if missing_modules:
        msg = (f"Los siguientes módulos de Python no están instalados: {', '.join(missing_modules)}.\n"
               "Por favor, instálalos manualmente usando pip:\n\n"
               f"pip install {' '.join(missing_modules)}\n\n"
               "La aplicación podría no funcionar correctamente sin ellos.")
        QMessageBox.critical(None, "Módulos Faltantes", msg)
        logger.critical(msg)
        # No sys.exit() aquí para permitir que la aplicación se inicie y muestre la GUI,
        # pero las funcionalidades dependientes fallarán.

# --- Singleton para VLC Instance ---
class VLCInstance:
    _instance = None
    _vlc_path = None

    @classmethod
    def set_vlc_path(cls, path):
        cls._vlc_path = path

    def __new__(cls):
        if cls._instance is None:
            if cls._vlc_path:
                # Asegurarse de que la ruta de VLC esté en el PATH del sistema
                # Esto es crucial para que vlc.py encuentre las DLLs/libs de VLC
                if sys.platform == "win32":
                    os.environ["PATH"] = cls._vlc_path + os.pathsep + os.environ.get("PATH", "")
                elif sys.platform.startswith("linux"):
                    # En Linux, se suele necesitar LD_LIBRARY_PATH o que las libs estén en /usr/lib
                    # o que se haya configurado el linker. Añadir a PATH no siempre es suficiente.
                    # Para python-vlc, a veces basta con que la ruta esté en el PATH si se usa ctypes.
                    # Una alternativa más robusta es pasar la ruta a vlc.Instance() directamente:
                    # vlc.Instance(f"--plugin-path={cls._vlc_path}/plugins")
                    # Sin embargo, el constructor de vlc.Instance() no siempre acepta --plugin-path
                    # de forma directa en todas las versiones de python-vlc.
                    # Por ahora, se mantiene la adición a PATH para consistencia.
                    os.environ["PATH"] = cls._vlc_path + os.pathsep + os.environ.get("PATH", "")
                elif sys.platform == "darwin":
                    # En macOS, las libs suelen estar dentro del .app bundle
                    # /Applications/VLC.app/Contents/MacOS/lib
                    # Añadir a PATH puede no ser necesario si python-vlc las encuentra automáticamente.
                    os.environ["PATH"] = cls._vlc_path + os.pathsep + os.environ.get("PATH", "")

                logger.info(f"PATH de VLC configurado a: {cls._vlc_path}")
            else:
                logger.warning("Ruta de VLC no configurada. Intentando inicializar VLC sin ruta explícita.")

            try:
                cls._instance = vlc.Instance()
                if cls._instance is None:
                    raise RuntimeError("No se pudo crear la instancia de VLC. Posiblemente la ruta es incorrecta o VLC no está instalado.")
                logger.info("Instancia de VLC creada exitosamente.")
            except Exception as e:
                logger.error(f"Error al crear la instancia de VLC: {e}")
                raise RuntimeError(f"No se pudo crear la instancia de VLC. Asegúrate de que VLC esté instalado y la ruta sea correcta. Error: {e}")
        return cls._instance

    @classmethod
    def release(cls):
        if cls._instance:
            cls._instance.release()
            cls._instance = None
            logger.info("Instancia de VLC liberada.")

# --- Verificación de la versión de VLC ---
def check_vlc_version():
    """Verifica si VLC está correctamente inicializado y muestra su versión."""
    try:
        instance = VLCInstance()
        version = vlc.libvlc_get_version()
        logger.info(f"VLC Version: {version}")
        return True
    except RuntimeError as e:
        logger.critical(f"Error crítico al verificar la versión de VLC: {e}")
        QMessageBox.critical(None, "Error de VLC", str(e) + "\n\nPor favor, asegúrate de que VLC esté instalado y la ruta configurada sea correcta.")
        return False
    except Exception as e:
        logger.critical(f"Error inesperado al verificar la versión de VLC: {e}")
        QMessageBox.critical(None, "Error de VLC", f"Error inesperado al verificar VLC: {e}\n\nAsegúrate de que VLC esté instalado y la ruta configurada sea correcta.")
        return False

# --- Función para generar hash de URL para caché ---
def get_cache_filename(url):
    """Genera un nombre de archivo único para la caché basado en la URL."""
    if not os.path.exists(CACHE_DIR):
        try:
            os.makedirs(CACHE_DIR)
            logger.info(f"Carpeta m3u_cache creada en: {os.path.abspath(CACHE_DIR)}")
        except OSError as e:
            logger.error(f"Error al crear carpeta m3u_cache: {e}")
            # Si no se puede crear la caché, se continúa sin ella
    return os.path.join(CACHE_DIR, f"{hashlib.md5(url.encode()).hexdigest()}.m3u")

# --- Cargar estilo desde archivo externo ---
def load_stylesheet():
    """Carga el archivo de estilo QSS o usa un estilo predeterminado."""
    try:
        style_path = os.path.join(os.path.dirname(__file__), "style.qss")
        with open(style_path, "r", encoding="utf-8") as f:
            stylesheet = f.read()
            if not stylesheet.strip():
                logger.warning("El archivo style.qss está vacío. Usando estilo predeterminado.")
                return get_default_stylesheet()
            return stylesheet
    except FileNotFoundError:
        logger.warning(f"No se encontró el archivo style.qss en {style_path}. Usando estilo predeterminado.")
        return get_default_stylesheet()
    except Exception as e:
        logger.error(f"Error al leer style.qss: {e}. Usando estilo predeterminado.")
        return get_default_stylesheet()

def get_default_stylesheet():
    """Devuelve el estilo QSS predeterminado."""
    return """
        QWidget {
            background: #1e2a38;
            color: #e0e7ff;
            font-family: 'Segoe UI', Arial, sans-serif;
        }
        QTabWidget::pane {
            border: 1px solid #3b4a5a;
            border-radius: 8px;
            background: #263548;
        }
        QTabBar::tab {
            background: #1e2a38;
            color: #e0e7ff;
            padding: 10px 20px;
            margin-right: 2px;
            border-top-left-radius: 8px;
            border-top-right-radius: 8px;
        }
        QTabBar::tab:selected {
            background: #0288d1;
            color: #ffffff;
        }
        QPushButton {
            background: #0288d1;
            color: #ffffff;
            border: none;
            border-radius: 8px;
            padding: 8px 16px;
            font-size: 14px;
        }
        QPushButton:hover {
            background: #039be5;
        }
        QPushButton:pressed {
            background: #0277bd;
        }
        QLineEdit {
            background: #2e3b4e;
            color: #e0e7ff;
            border: 1px solid #3b4a5a;
            border-radius: 6px;
            padding: 6px;
        }
        QListWidget, QTreeWidget {
            background: #2e3b4e;
            color: #e0e7ff;
            border: 1px solid #3b4a5a;
            border-radius: 6px;
        }
        QScrollArea {
            background: #2e3b4e;
            border: 1px solid #3b4a5a;
            border-radius: 6px;
        }
        QCheckBox {
            color: #e0e7ff;
        }
        QProgressBar {
            background: #2e3b4e;
            border: 1px solid #3b4a5a;
            border-radius: 6px;
            text-align: center;
            color: #e0e7ff;
        }
        QProgressBar::chunk {
            background: #0288d1;
            border-radius: 4px;
        }
        QSlider::groove:horizontal {
            height: 8px;
            background: #2e3b4e;
            border-radius: 4px;
        }
        QSlider::handle:horizontal {
            background: #0288d1;
            width: 16px;
            height: 16px;
            border-radius: 8px;
            margin: -4px 0;
        }
    """

# --- Clase para controles de reproducción ---
class PlayerControls(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background-color: rgba(33, 44, 55, 0.9); border-radius: 12px;")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        # Botones de control
        self.prev_btn = QPushButton(objectName="playback_prev_btn")
        self.prev_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "skip_previous.svg")))
        self.rew_btn = QPushButton(objectName="playback_rew_btn")
        self.rew_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "fast_rewind.svg")))
        self.play_btn = QPushButton(objectName="playback_play_btn")
        self.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "play_arrow.svg")))
        self.stop_btn = QPushButton(objectName="playback_stop_btn")
        self.stop_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "stop.svg")))
        self.fwd_btn = QPushButton(objectName="playback_fwd_btn")
        self.fwd_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "fast_forward.svg")))
        self.next_btn = QPushButton(objectName="playback_next_btn")
        self.next_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "skip_next.svg")))
        self.pip_btn = QPushButton(objectName="playback_pip_btn")
        self.pip_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "picture_in_picture.svg")))
        self.cast_btn = QPushButton(objectName="playback_cast_btn")
        self.cast_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "cast.svg")))
        self.fullscreen_btn = QPushButton(objectName="playback_fullscreen_btn")
        self.fullscreen_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "fullscreen.svg")))

        for btn in [self.prev_btn, self.rew_btn, self.play_btn, self.stop_btn, self.fwd_btn, self.next_btn, self.pip_btn, self.cast_btn, self.fullscreen_btn]:
            btn.setFixedSize(44, 44)
            btn.setIconSize(QSize(28, 28))
            btn.setStyleSheet("QPushButton { }") # Estilo base, el stylesheet principal lo sobrescribe
            layout.addWidget(btn)

        # Slider de tiempo
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.setStyleSheet("""
            QSlider::groove:horizontal {
                height: 8px;
                background: #2e3b4e;
                border-radius: 4px;
            }
            QSlider::handle:horizontal {
                background: #0288d1;
                width: 16px;
                height: 16px;
                border-radius: 8px;
                margin: -4px 0;
            }
        """)
        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setStyleSheet("color: #e0e7ff; font-size: 13px; background: transparent; font-family: 'Segoe UI';")

        # Slider de volumen
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(120)
        self.volume_slider.setToolTip("Volumen")
        self.volume_slider.setStyleSheet("""
            QSlider::groove:horizontal {
                height: 8px;
                background: #2e3b4e;
                border-radius: 4px;
            }
            QSlider::handle:horizontal {
                background: #0288d1;
                width: 16px;
                height: 16px;
                border-radius: 8px;
                margin: -4px 0;
            }
        """)

        layout.addWidget(self.slider)
        layout.addWidget(self.time_label)
        layout.addWidget(QLabel("🔊", styleSheet="color: #e0e7ff; background: transparent;"))
        layout.addWidget(self.volume_slider)
        self.setLayout(layout)

        # Animación de opacidad para los controles
        self.opacity_effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.opacity_effect)
        self.opacity_effect.setOpacity(1.0)
        self.opacity_animation = QPropertyAnimation(self.opacity_effect, b"opacity")
        self.opacity_animation.setDuration(500)
        self.opacity_animation.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self.setVisible(True)

    def show_with_animation(self):
        """Muestra los controles con una animación de opacidad."""
        if not self.isVisible():
            self.setVisible(True)
        self.opacity_animation.stop()
        self.opacity_animation.setStartValue(self.opacity_effect.opacity())
        self.opacity_animation.setEndValue(1.0)
        self.opacity_animation.start()

# --- Clase para ventana PiP ---
class PiPWindow(QWidget):
    closed = pyqtSignal(str, int, int) # Señal para emitir URL, posición y volumen al cerrar

    def __init__(self, media_url, controls_callback, channel_list, current_index, volume=80):
        super().__init__()
        self.setWindowTitle("PiP - IPTV")
        self.setGeometry(100, 100, 400, 225)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint) # Siempre encima
        
        self.vlc_instance = None
        self.player = None
        try:
            self.vlc_instance = VLCInstance()
            self.player = self.vlc_instance.media_player_new()
        except RuntimeError as e:
            logger.error(f"Error al inicializar VLC en PiPWindow: {e}")
            QMessageBox.critical(self, "Error de VLC", f"No se pudo inicializar VLC en PiPWindow:\n{e}\n\nAsegúrate de que VLC esté instalado y sea compatible con Python.")
            self.player = None # Asegurarse de que el reproductor sea None si falla

        self.video_frame = QFrame()
        self.video_frame.setStyleSheet("background-color: black; border-radius: 8px;")
        
        self.controls = PlayerControls(self)
        self.controls.setMaximumHeight(60)
        self.controls.setMinimumHeight(60)
        self.controls.setVisible(True) # Los controles siempre visibles en PiP

        self.channel_list = channel_list
        self.current_index = current_index
        self.media_url = media_url
        self.controls_callback = controls_callback # Callback para prev/next

        video_layout = QVBoxLayout()
        video_layout.setContentsMargins(4, 4, 4, 4)
        video_layout.setSpacing(4)
        video_layout.addWidget(self.video_frame)
        video_layout.addWidget(self.controls)
        self.setLayout(video_layout)

        if self.player:
            self.play_media(media_url)
        
        # Conectar señales de los controles
        self.controls.play_btn.clicked.connect(self.toggle_play_pause)
        self.controls.stop_btn.clicked.connect(self.stop)
        self.controls.slider.sliderMoved.connect(self.seek_position)
        self.controls.prev_btn.clicked.connect(lambda: controls_callback("prev", self))
        self.controls.next_btn.clicked.connect(lambda: controls_callback("next", self))
        self.controls.rew_btn.clicked.connect(lambda: self.skip(-10))
        self.controls.fwd_btn.clicked.connect(lambda: self.skip(10))
        self.controls.volume_slider.valueChanged.connect(self.set_volume)
        self.controls.volume_slider.setValue(volume) # Establecer volumen inicial
        self.set_volume(volume) # Aplicar volumen inicial

        # Timer para actualizar el slider de tiempo
        self.slider_timer = QTimer(self)
        self.slider_timer.timeout.connect(self.update_slider)
        self.slider_timer.start(500) # Actualizar cada 500ms

        self.setMouseTracking(True) # Para detectar movimiento del ratón

    def play_media(self, media_url):
        """Reproduce el medio en la ventana PiP."""
        if not self.player:
            logger.warning("No hay reproductor VLC disponible en PiPWindow.")
            return

        try:
            if self.player.is_playing():
                self.player.stop()
            
            self._media = self.vlc_instance.media_new(media_url)
            self.player.set_media(self._media)

            # Asignar el handle de la ventana al reproductor VLC
            if sys.platform == "win32":
                self.player.set_hwnd(self.video_frame.winId())
            elif sys.platform.startswith("linux"):
                self.player.set_xwindow(self.video_frame.winId())
            elif sys.platform == "darwin":
                self.player.set_nsobject(int(self.video_frame.winId()))
            
            self.player.play()
            self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "pause.svg")))
            QTimer.singleShot(1000, self.show_tracks) # Intentar mostrar pistas después de 1 segundo
        except Exception as e:
            logger.error(f"Error al reproducir en PiPWindow: {e}")
            QMessageBox.critical(self, "Error de Reproducción", f"No se pudo reproducir el canal en PiP:\n{e}")

    def toggle_play_pause(self):
        """Alterna entre reproducir y pausar."""
        if self.player:
            if self.player.is_playing():
                self.player.pause()
                self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "play_arrow.svg")))
            else:
                self.player.play()
                self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "pause.svg")))

    def stop(self):
        """Detiene la reproducción."""
        if self.player:
            self.player.stop()
            self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "play_arrow.svg")))

    def seek_position(self, value):
        """Busca una posición en el medio."""
        if self.player:
            length = self.player.get_length()
            if length > 0:
                self.player.set_time(int(length * value / 1000))

    def skip(self, seconds):
        """Avanza o retrocede en el medio."""
        if self.player:
            self.player.set_time(self.player.get_time() + seconds * 1000)

    def update_slider(self):
        """Actualiza la posición del slider y la etiqueta de tiempo."""
        if not self.player:
            return
        length = self.player.get_length()
        if length > 0:
            pos = self.player.get_time() / length
            self.controls.slider.blockSignals(True) # Evitar bucles de señal
            self.controls.slider.setValue(int(pos * 1000))
            self.controls.slider.blockSignals(False)
            
            current_time = self.player.get_time() // 1000
            total_time = length // 1000
            self.controls.time_label.setText(f"{current_time//60:02d}:{current_time%60:02d} / {total_time//60:02d}:{total_time%60:02d}")
        else:
            self.controls.slider.setValue(0)
            self.controls.time_label.setText("00:00 / 00:00")

    def set_volume(self, value):
        """Establece el volumen del reproductor."""
        if self.player:
            self.player.audio_set_volume(value)

    def show_tracks(self):
        """Muestra menús contextuales para seleccionar pistas de subtítulos y audio."""
        if not self.player:
            return
        try:
            # Subtítulos
            tracks = self.player.video_get_spu_description()
            if tracks and len(tracks) > 1:
                menu = QMenu("Subtítulos", self)
                menu.setStyleSheet("QMenu { background: #2e3b4e; color: #e0e7ff; border-radius: 6px; } QMenu::item:selected { background: #0288d1; }")
                for idx, (track_id, name) in enumerate(tracks):
                    act = QAction(name, self)
                    act.setCheckable(True)
                    act.setChecked(self.player.video_get_spu() == track_id)
                    act.triggered.connect(lambda checked, tid=track_id: self.player.video_set_spu(tid))
                    menu.addAction(act)
                # Mostrar el menú cerca del centro de la ventana PiP
                menu.popup(self.mapToGlobal(self.rect().center()))
            
            # Pistas de audio
            audios = self.player.audio_get_track_description()
            if audios and len(audios) > 1:
                menu = QMenu("Audio", self)
                menu.setStyleSheet("QMenu { background: #2e3b4e; color: #e0e7ff; border-radius: 6px; } QMenu::item:selected { background: #0288d1; }")
                for idx, (track_id, name) in enumerate(audios):
                    act = QAction(name, self)
                    act.setCheckable(True)
                    act.setChecked(self.player.audio_get_track() == track_id)
                    act.triggered.connect(lambda checked, tid=track_id: self.player.audio_set_track(tid))
                    menu.addAction(act)
                # Mostrar el menú cerca del centro de la ventana PiP
                menu.popup(self.mapToGlobal(self.rect().center()))
        except Exception as e:
            logger.warning(f"No se pudieron cargar subtítulos/audio en PiP: {e}")
            # No mostrar QMessageBox para evitar interrupciones en PiP, solo logear.

    def closeEvent(self, event):
        """Maneja el evento de cierre de la ventana PiP."""
        try:
            self.slider_timer.stop()
            url = self.media_url
            pos = self.player.get_time() if self.player else 0
            vol = self.controls.volume_slider.value()
            if self.player:
                self.player.stop()
                self.player.release()
                self.player = None
            self.closed.emit(url, pos, vol) # Emitir señal con estado actual
            event.accept()
        except Exception as e:
            logger.error(f"Error al cerrar PiPWindow: {e}")
            event.accept()

# --- Clase para diálogo de Chromecast mejorado ---
class ChromecastDiscoveryThread(QThread):
    discovered = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.devices = []
        self._stop_flag = False # Bandera para detener el hilo
        self.zc = None # Instancia de Zeroconf
        self.browser = None # Instancia de CastBrowser

    def run(self):
        if not PYCHROMECAST_AVAILABLE:
            self.error.emit("pychromecast o zeroconf no están instalados. La funcionalidad de Chromecast no estará disponible.")
            return

        try:
            logger.info("Iniciando escaneo de dispositivos Chromecast con CastBrowser")
            self.devices = []
            listener = SimpleCastListener(
                add_callback=self.add_device,
                remove_callback=self.remove_device,
                update_callback=self.update_device
            )
            self.zc = zeroconf.Zeroconf()
            self.browser = CastBrowser(listener, self.zc)
            self.browser.start_discovery()
            
            # Esperar un tiempo para el descubrimiento
            for _ in range(20): # 20 segundos de escaneo
                if self._stop_flag:
                    break
                QThread.sleep(1)
            
            if not self._stop_flag:
                logger.info("Escaneo de Chromecast finalizado.")
            
            if not self.devices:
                logger.warning("No se encontraron dispositivos Chromecast en la red.")
            self.discovered.emit(self.devices)
        except Exception as e:
            logger.error(f"Error en descubrimiento de Chromecast: {e}")
            self.error.emit(str(e))
        finally:
            # Asegurarse de que los recursos se liberen correctamente
            try:
                if self.browser:
                    self.browser.stop_discovery()
                    logger.info("Descubrimiento de Chromecast detenido.")
            except Exception as e:
                logger.error(f"Error al detener el descubrimiento de Chromecast: {e}")
                
            try:
                if self.zc:
                    self.zc.close()
                    logger.info("Instancia de Zeroconf cerrada.")
            except Exception as e:
                logger.error(f"Error al cerrar zeroconf: {e}")
            self.zc = None
            self.browser = None

    def stop_discovery(self):
        """Establece la bandera para detener el hilo de descubrimiento."""
        self._stop_flag = True

    def add_device(self, uuid, service):
        """Callback para añadir un dispositivo descubierto."""
        if self._stop_flag: # No añadir si el hilo se está deteniendo
            return

        # Usar la instancia de Zeroconf del hilo principal si está disponible
        # Si no, crear una temporal (menos eficiente pero funcional)
        zc_instance_to_use = self.zc if self.zc else zeroconf.Zeroconf()
        
        try:
            # Aumentar el timeout a 5000ms (5 segundos) para dar más tiempo a dispositivos lentos
            info = zc_instance_to_use.get_service_info('_googlecast._tcp.local.', service, timeout=5000)
            
            if not info:
                logger.warning(f"No se pudo obtener información completa para el servicio: {service}. Intentando extraer datos básicos.")
                parts = service.split('.')
                device_name = parts[0] if parts else 'Unknown'
                
                device_info = {
                    'uuid': str(uuid),
                    'friendly_name': device_name,
                    'model_name': 'Unknown',
                    'host': 'Unknown', # No se adivina la IP
                    'port': 8009 # Puerto por defecto
                }
                self.devices.append(device_info)
                logger.info(f"Dispositivo encontrado (info parcial): {device_info['friendly_name']} (UUID: {device_info['uuid']})")
                return
                
            # Procesamiento normal si se obtuvo información completa
            ip_address = info.parsed_addresses()[0] if info.addresses else 'Unknown'
            properties = {k.decode('utf-8'): v.decode('utf-8') if isinstance(v, bytes) else v for k, v in (info.properties.items() if info.properties else {})}
            
            device_info = {
                'uuid': str(uuid),
                'friendly_name': properties.get('fn', 'Unknown'),
                'model_name': properties.get('md', 'Unknown'),
                'host': ip_address,
                'port': info.port if info.port else 8009
            }
            self.devices.append(device_info)
            logger.info(f"Dispositivo encontrado: {device_info['friendly_name']} ({device_info['host']}:{device_info['port']})")
        except Exception as e:
            logger.error(f"Error al procesar dispositivo {service}: {e}")
        finally:
            if not self.zc and zc_instance_to_use: # Si se creó una instancia temporal, cerrarla
                zc_instance_to_use.close()

    def remove_device(self, uuid, service):
        """Callback para remover un dispositivo."""
        self.devices[:] = [d for d in self.devices if d['uuid'] != str(uuid)]
        logger.info(f"Dispositivo eliminado: {service}")

    def update_device(self, uuid, service):
        """Callback para actualizar un dispositivo (re-añadir para actualizar info)."""
        # Eliminar el dispositivo existente si lo hay
        self.devices[:] = [d for d in self.devices if d['uuid'] != str(uuid)]
        # Volver a añadirlo con la información actualizada
        self.add_device(uuid, service)
        logger.info(f"Dispositivo actualizado: {service}")

class DeviceDialog(QDialog):
    """Diálogo para seleccionar dispositivos Chromecast/Android TV."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Seleccionar Chromecast o Android TV")
        self.setMinimumWidth(400)
        self.chromecasts = []
        self.current_casts = [] # Dispositivos Chromecast actualmente conectados/controlados
        self.thread = None # Hilo de descubrimiento
        self.init_ui()

    def init_ui(self):
        self.layout = QVBoxLayout(self)
        self.layout.setSpacing(8)

        self.label = QLabel("Buscando dispositivos en la red...")
        self.label.setFont(QFont("Segoe UI", 12))
        self.layout.addWidget(self.label)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0) # Modo indeterminado
        self.layout.addWidget(self.progress)

        self.list = QListWidget()
        self.list.setStyleSheet("border-radius: 6px;")
        self.list.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        self.list.itemSelectionChanged.connect(self.enable_buttons) # Conectar a enable_buttons
        self.layout.addWidget(self.list)

        # Controles de reproducción para dispositivos conectados (opcional en este diálogo)
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(50)
        self.volume_slider.setToolTip("Volumen global")
        self.volume_slider.setEnabled(False)
        self.volume_slider.valueChanged.connect(self.set_cast_volume)
        self.layout.addWidget(QLabel("Volumen global:", font=QFont("Segoe UI", 12)))
        self.layout.addWidget(self.volume_slider)

        btn_layout = QHBoxLayout()
        self.refresh_btn = QPushButton("🔄 Refrescar")
        self.play_pause_btn = QPushButton("⏯ Reanudar/Pausar")
        self.play_pause_btn.setEnabled(False)
        self.stop_btn = QPushButton("⏹ Detener")
        self.stop_btn.setEnabled(False)
        self.ok_btn = QPushButton("Conectar")
        self.ok_btn.setEnabled(False)

        btn_layout.addWidget(self.refresh_btn)
        btn_layout.addWidget(self.play_pause_btn)
        btn_layout.addWidget(self.stop_btn)
        btn_layout.addWidget(self.ok_btn)
        self.layout.addLayout(btn_layout)

        self.refresh_btn.clicked.connect(self.refresh)
        self.play_pause_btn.clicked.connect(self.toggle_play_pause_cast)
        self.stop_btn.clicked.connect(self.stop_cast)
        self.ok_btn.clicked.connect(self.accept) # Aceptar el diálogo al hacer clic en Conectar

        self.refresh() # Iniciar el descubrimiento al abrir el diálogo

    def refresh(self):
        """Inicia un nuevo escaneo de dispositivos Chromecast."""
        if self.thread and self.thread.isRunning():
            self.thread.stop_discovery()
            self.thread.wait() # Esperar a que el hilo termine
        
        self.label.setText("Buscando dispositivos en la red...")
        self.progress.setVisible(True)
        self.list.clear()
        self.enable_buttons() # Deshabilitar botones mientras se busca

        self.thread = ChromecastDiscoveryThread()
        self.thread.discovered.connect(self.on_discovery_finished)
        self.thread.error.connect(self.on_discovery_error)
        self.thread.start()

    def on_discovery_finished(self, devices):
        """Maneja los dispositivos descubiertos."""
        self.chromecasts = devices
        self.progress.setVisible(False)

        if not devices:
            self.label.setText("No se encontraron dispositivos. Verifica tu red.")
            logger.warning("No se encontraron dispositivos Chromecast.")
            QMessageBox.warning(self, "Advertencia", "No se encontraron dispositivos Chromecast en la red.")
        else:
            self.label.setText("Selecciona uno o más dispositivos para transmitir:")
            for cc in devices:
                friendly_name = cc.get('friendly_name', 'Dispositivo desconocido')
                model_name = cc.get('model_name', 'Desconocido')
                host = cc.get('host', 'IP desconocida')
                port = cc.get('port', '8009')
                
                display_text = f"{friendly_name} - {model_name} ({host}:{port})"
                item = QListWidgetItem(display_text)
                item.setData(Qt.ItemDataRole.UserRole, cc) # Guardar el diccionario completo
                self.list.addItem(item)
                logger.info(f"Listado: {friendly_name} ({host}:{port})")
        self.enable_buttons()

    def on_discovery_error(self, error_msg):
        """Maneja errores durante el descubrimiento."""
        self.progress.setVisible(False)
        self.label.setText(f"Error en la búsqueda: {error_msg}")
        logger.error(f"Error en descubrimiento de Chromecast: {error_msg}")
        QMessageBox.critical(self, "Error", f"Error al buscar dispositivos:\n{error_msg}")
        self.enable_buttons()

    def enable_buttons(self):
        """Habilita/deshabilita botones según la selección y el estado."""
        selected = bool(self.list.selectedItems())
        self.ok_btn.setEnabled(selected)
        
        # Los botones de control de reproducción solo se habilitan si hay dispositivos conectados
        # y si hay elementos seleccionados en la lista.
        has_current_casts = bool(self.current_casts)
        self.play_pause_btn.setEnabled(selected and has_current_casts)
        self.stop_btn.setEnabled(selected and has_current_casts)
        self.volume_slider.setEnabled(selected and has_current_casts)

    def get_selected(self):
        """Devuelve una lista de objetos Chromecast para los dispositivos seleccionados."""
        if not PYCHROMECAST_AVAILABLE:
            QMessageBox.critical(self, "Error", "pychromecast no está disponible. No se puede conectar.")
            return []

        selected_casts = []
        for item in self.list.selectedItems():
            cast_info = item.data(Qt.ItemDataRole.UserRole)
            logger.debug(f"Intentando conectar a cast_info: {cast_info}")
            try:
                # --- INICIO DE LÍNEAS DE DEPURACIÓN ---
                # Imprime la información que se está usando para el constructor
                logger.info(f"DEBUG: Intentando crear Chromecast con host='{cast_info['host']}' y port={cast_info['port']}")

                # Intenta crear una instancia de prueba para aislar el error
                # Si el error ocurre aquí, sabemos que es el constructor de Chromecast
                test_chromecast = pychromecast.Chromecast(host=cast_info['host'], port=cast_info['port'])
                logger.info("DEBUG: Instancia de Chromecast de prueba creada con éxito.")
                test_chromecast.disconnect() # Desconectar la instancia de prueba inmediatamente
                # --- FIN DE LÍNEAS DE DEPURACIÓN ---

                # Usar Chromecast directamente con host y port como parámetros separados
                # en lugar de get_chromecast_from_host con una tupla
                chromecast = pychromecast.Chromecast(host=cast_info['host'], port=cast_info['port'])
                chromecast.wait(timeout=5) # Esperar a que se conecte
                selected_casts.append(chromecast)
                logger.info(f"Conectado a: {cast_info['friendly_name']}")
            except Exception as e:
                logger.error(f"Error al crear Chromecast para {cast_info['friendly_name']} ({cast_info['host']}:{cast_info['port']}): {e}")
                QMessageBox.warning(self, "Error de Conexión", f"No se pudo conectar a {cast_info['friendly_name']}:\n{e}")
        self.current_casts = selected_casts
        self.enable_buttons() # Actualizar estado de botones
        return selected_casts

    def toggle_play_pause_cast(self):
        """Alterna reproducción/pausa en los Chromecasts seleccionados."""
        for cast in self.current_casts:
            if cast and cast.media_controller:
                mc = cast.media_controller
                mc.update_status()
                if mc.status and mc.status.player_state in ["PLAYING", "BUFFERING"]:
                    mc.pause()
                    self.play_pause_btn.setText("▶ Reanudar")
                elif mc.status and mc.status.player_state == "PAUSED":
                    mc.play()
                    self.play_pause_btn.setText("⏸ Pausar")

    def set_cast_volume(self, value):
        """Ajusta el volumen en los Chromecasts seleccionados."""
        for cast in self.current_casts:
            if cast:
                try:
                    cast.set_volume(value / 100.0)
                    logger.info(f"Volumen ajustado a {value}% en {cast.cast_info.friendly_name}")
                except Exception as e:
                    logger.error(f"Error al ajustar volumen en {cast.cast_info.friendly_name}: {e}")

    def stop_cast(self):
        """Detiene la reproducción en los Chromecasts seleccionados."""
        for cast in self.current_casts:
            if cast and cast.media_controller:
                try:
                    cast.media_controller.stop()
                    logger.info(f"Reproducción detenida en {cast.cast_info.friendly_name}")
                except Exception as e:
                    logger.error(f"Error al detener reproducción en {cast.cast_info.friendly_name}: {e}")
        self.play_pause_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        self.volume_slider.setEnabled(False)

    def closeEvent(self, event):
        """Maneja el cierre del diálogo, asegurando que los hilos se detengan."""
        try:
            # Detener la aplicación en los Chromecasts al cerrar el diálogo
            for cast in self.current_casts:
                if cast:
                    try:
                        cast.quit_app()
                        logger.info(f"Aplicación Chromecast cerrada en {cast.cast_info.friendly_name}")
                    except Exception as e:
                        logger.warning(f"No se pudo cerrar la aplicación en {cast.cast_info.friendly_name}: {e}")
            
            if self.thread and self.thread.isRunning():
                self.thread.stop_discovery()
                self.thread.wait(5000) # Esperar un máximo de 5 segundos
                if self.thread.isRunning():
                    logger.warning("El hilo de descubrimiento no terminó a tiempo.")
            event.accept()
        except Exception as e:
            logger.error(f"Error al cerrar DeviceDialog: {e}")
            event.accept()

# --- Clase para el frame de video ---
class VideoFrame(QFrame):
    """Widget para la reproducción de video con VLC."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setStyleSheet("background-color: black; border-radius: 8px;")
        self.setMouseTracking(True) # Para detectar movimiento del ratón
        
        self.vlc_instance = None
        self.player = None
        self.is_fullscreen = False
        self.controls = None # Referencia a los controles del reproductor
        self.current_media_url = None

        # Referencias para restaurar el layout original
        self.original_parent_widget = parent # El widget que contiene VideoFrame y PlayerControls
        self.original_video_layout = None # El layout donde VideoFrame estaba originalmente
        self.original_controls_layout = None # El layout donde PlayerControls estaba originalmente

        try:
            self.vlc_instance = VLCInstance()
            self.player = self.vlc_instance.media_player_new()
            
            # Asignar el handle de la ventana al reproductor VLC
            if sys.platform == "win32":
                self.player.set_hwnd(self.winId())
            elif sys.platform.startswith("linux"):
                self.player.set_xwindow(self.winId())
            elif sys.platform == "darwin":
                self.player.set_nsobject(int(self.winId()))
            logger.info("Reproductor VLC inicializado y handle de ventana asignado.")
        except RuntimeError as e:
            error_msg = (
                f"No se pudo inicializar VLC:\n{e}\n\n"
                f"Asegúrate de que VLC esté instalado y la ruta configurada sea correcta.\n"
                f"Posibles causas:\n"
                f"- VLC no instalado: Descarga desde https://www.videolan.org/vlc/.\n"
                f"- Arquitectura incompatible: Usa VLC 64-bit para Python 64-bit o VLC 32-bit para Python 32-bit.\n"
                f"- Antivirus: Añade la carpeta de VLC como excepción.\n"
                f"- Módulo python-vlc: Asegúrate de que esté instalado (`pip install python-vlc`)."
            )
            logger.critical(error_msg)
            QMessageBox.critical(self, "Error Crítico de VLC", error_msg)
            self.player = None # Asegurarse de que el reproductor sea None si falla

    def play_media(self, media_url, pos=0):
        """Reproduce un medio dado su URL y una posición inicial."""
        if not self.player:
            logger.warning("No hay reproductor VLC disponible para reproducir.")
            QMessageBox.warning(self, "Advertencia", "El reproductor de video no está disponible. Verifica la instalación de VLC.")
            return

        try:
            if self.player.is_playing():
                self.player.stop()
                # Pequeño retardo para asegurar que el reproductor se detenga completamente
                QTimer.singleShot(100, lambda: self._set_media(media_url, pos))
            else:
                self._set_media(media_url, pos)
        except Exception as e:
            logger.error(f"Error al iniciar la reproducción del canal: {e}")
            QMessageBox.critical(self, "Error de Reproducción", f"No se pudo reproducir el canal:\n{e}")

    def _set_media(self, media_url, pos):
        """Configura y reproduce el medio en el reproductor VLC."""
        try:
            self.current_media_url = media_url
            self._media = self.vlc_instance.media_new(media_url)
            self.player.set_media(self._media)

            # Reasignar el handle de la ventana (importante para fullscreen)
            # Si estamos en fullscreen, el handle es el del contenedor de fullscreen
            # Si no, es el handle de este propio VideoFrame
            target_window_id = self.winId()
            if self.is_fullscreen and hasattr(self, '_fullscreen_window') and self._fullscreen_window:
                target_window_id = self._fullscreen_window.winId()

            self._set_media_handle(target_window_id)
            
            self.player.play()
            if pos > 0:
                # Retardo para asegurar que el medio se cargue antes de buscar posición
                QTimer.singleShot(1000, lambda: self.player.set_time(pos))
            QTimer.singleShot(1500, self.show_tracks) # Intentar mostrar pistas después de 1.5 segundos
        except Exception as e:
            logger.error(f"Error en _set_media: {e}")
            QMessageBox.critical(self, "Error de Configuración de Medio", f"No se pudo configurar el medio:\n{e}")

    def toggle_play_pause(self):
        """Alterna entre reproducir y pausar el video."""
        if self.player:
            try:
                if self.player.is_playing():
                    self.player.pause()
                    if self.controls:
                        self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "play_arrow.svg")))
                else:
                    self.player.play()
                    if self.controls:
                        self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "pause.svg")))
            except Exception as e:
                logger.error(f"No se pudo pausar/reanudar la reproducción: {e}")
                QMessageBox.critical(self, "Error de Reproducción", f"No se pudo pausar/reanudar:\n{e}")

    def stop(self):
        """Detiene la reproducción del video."""
        if self.player:
            try:
                self.player.stop()
                if self.controls:
                    self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "play_arrow.svg")))
            except Exception as e:
                logger.error(f"No se pudo detener la reproducción: {e}")
                QMessageBox.critical(self, "Error de Reproducción", f"No se pudo detener:\n{e}")

    def set_volume(self, value):
        """Establece el volumen del reproductor de video."""
        if self.player:
            try:
                self.player.audio_set_volume(value)
            except Exception as e:
                logger.error(f"No se pudo ajustar el volumen: {e}")
                QMessageBox.critical(self, "Error de Volumen", f"No se pudo ajustar el volumen:\n{e}")

    def seek_position(self, value):
        """Busca una posición en el video."""
        if self.player:
            length = self.player.get_length()
            if length > 0:
                try:
                    self.player.set_time(int(length * value / 1000))
                except Exception as e:
                    logger.error(f"No se pudo buscar posición en el video: {e}")
                    QMessageBox.critical(self, "Error de Búsqueda", f"No se pudo buscar posición:\n{e}")

    def skip(self, seconds):
        """Avanza o retrocede en el video por un número de segundos."""
        if self.player:
            try:
                self.player.set_time(self.player.get_time() + seconds * 1000)
            except Exception as e:
                logger.error(f"No se pudo avanzar/retroceder en el video: {e}")
                QMessageBox.critical(self, "Error de Navegación", f"No se pudo avanzar/retroceder:\n{e}")

    def show_tracks(self):
        """Muestra menús contextuales para seleccionar pistas de subtítulos y audio."""
        if not self.player:
            return
        try:
            tracks = self.player.video_get_spu_description()
            if tracks and len(tracks) > 1:
                menu = QMenu("Subtítulos", self)
                menu.setStyleSheet("QMenu { background: #2e3b4e; color: #e0e7ff; border-radius: 6px; } QMenu::item:selected { background: #0288d1; }")
                for idx, (track_id, name) in enumerate(tracks):
                    act = QAction(name, self)
                    act.setCheckable(True)
                    act.setChecked(self.player.video_get_spu() == track_id)
                    act.triggered.connect(lambda checked, tid=track_id: self.player.video_set_spu(tid))
                    menu.addAction(act)
                menu.popup(QCursor.pos()) # Mostrar en la posición del cursor
            
            audios = self.player.audio_get_track_description()
            if audios and len(audios) > 1:
                menu = QMenu("Audio", self)
                menu.setStyleSheet("QMenu { background: #2e3b4e; color: #e0e7ff; border-radius: 6px; } QMenu::item:selected { background: #0288d1; }")
                for idx, (track_id, name) in enumerate(audios):
                    act = QAction(name, self)
                    act.setCheckable(True)
                    act.setChecked(self.player.audio_get_track() == track_id)
                    act.triggered.connect(lambda checked, tid=track_id: self.player.audio_set_track(tid))
                    menu.addAction(act)
                menu.popup(QCursor.pos()) # Mostrar en la posición del cursor
        except Exception as e:
            logger.warning(f"No se pudieron cargar subtítulos/audio: {e}")
            # No mostrar QMessageBox aquí para evitar interrupciones durante la reproducción.

    def mouseDoubleClickEvent(self, event):
        """Maneja el doble clic para alternar pantalla completa."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_fullscreen()
        super().mouseDoubleClickEvent(event)

    def toggle_fullscreen(self):
        """Alterna el modo de pantalla completa."""
        if not self.player or not self.current_media_url:
            logger.warning("No hay medio reproduciéndose para alternar pantalla completa.")
            return

        try:
            # Obtener el estado actual antes de cualquier cambio
            was_playing = self.player.is_playing()
            current_position = self.player.get_time() if was_playing else 0
            current_volume = self.player.audio_get_volume()
            
            # Pausar la reproducción temporalmente para evitar bloqueos
            if was_playing:
                self.player.pause()
                QApplication.processEvents()

            if not self.controls:
                self.controls = self.original_parent_widget.findChild(PlayerControls)
            if not self.controls:
                raise ValueError("No se encontraron controles de reproducción para el modo de pantalla completa.")

            if not self.is_fullscreen:
                # --- Entrar en pantalla completa ---
                self.is_fullscreen = True
                
                # Crear una nueva ventana sin bordes para el modo de pantalla completa
                class FullscreenWindow(QWidget):
                    def __init__(self, video_frame_ref, parent=None):
                        super().__init__(parent)
                        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
                        self.setStyleSheet("background-color: black;")
                        self.video_frame_ref = video_frame_ref # Referencia al VideoFrame
                        self.setMouseTracking(True)

                    def keyPressEvent(self, event):
                        if event.key() == Qt.Key.Key_Escape and self.video_frame_ref and self.video_frame_ref.is_fullscreen:
                            self.video_frame_ref.toggle_fullscreen()
                        else:
                            super().keyPressEvent(event)
                
                # Crear ventana de pantalla completa
                self._fullscreen_window = FullscreenWindow(video_frame_ref=self)
                fullscreen_layout = QVBoxLayout(self._fullscreen_window)
                fullscreen_layout.setContentsMargins(0, 0, 0, 0)
                fullscreen_layout.setSpacing(0)
                
                # Procesar eventos pendientes antes de manipular widgets
                QApplication.processEvents()

                # Mover VideoFrame y PlayerControls al nuevo layout de la ventana de pantalla completa
                # Primero, removerlos de su layout original
                self.original_video_layout.removeWidget(self)
                self.original_controls_layout.removeWidget(self.controls)
                
                # Procesar eventos pendientes después de remover widgets
                QApplication.processEvents()

                # Luego, añadirlos al layout de la ventana de pantalla completa
                fullscreen_layout.addWidget(self)
                fullscreen_layout.addWidget(self.controls)
                
                # Mostrar ventana de pantalla completa y configurar controles
                self._fullscreen_window.show()  # Primero mostrar normal
                QApplication.processEvents()    # Procesar eventos
                self._fullscreen_window.showFullScreen()  # Luego mostrar en pantalla completa
                
                self.controls.setVisible(True)
                self.controls.raise_() # Asegurar que los controles estén encima
                self.controls.setStyleSheet("background-color: rgba(33, 44, 55, 0.95); border-radius: 12px;")
                self.controls.fullscreen_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "fullscreen_exit.svg")))
                
                # Usar QTimer para retrasar la reasignación del handle de video
                QTimer.singleShot(200, lambda: self._complete_fullscreen_transition(self._fullscreen_window.winId(), was_playing, current_position, current_volume))

            else:
                # --- Salir de pantalla completa ---
                self.is_fullscreen = False
                
                # Remover VideoFrame y PlayerControls del layout de la ventana de pantalla completa
                fullscreen_layout = self._fullscreen_window.layout()
                if fullscreen_layout:
                    fullscreen_layout.removeWidget(self)
                    fullscreen_layout.removeWidget(self.controls)
                
                # Procesar eventos pendientes
                QApplication.processEvents()

                # Ocultar y eliminar la ventana de pantalla completa
                self._fullscreen_window.hide()
                self._fullscreen_window.deleteLater()
                self._fullscreen_window = None # Limpiar la referencia
                
                # Procesar eventos pendientes
                QApplication.processEvents()

                # Añadir VideoFrame y PlayerControls de nuevo a su layout original
                self.original_video_layout.addWidget(self)
                self.original_controls_layout.addWidget(self.controls)
                
                # Asegurar que los widgets sean visibles y tengan el tamaño correcto
                self.setVisible(True)
                self.controls.setVisible(True)
                self.controls.setStyleSheet("background-color: rgba(33, 44, 55, 0.9); border-radius: 12px;")
                self.controls.fullscreen_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "fullscreen.svg")))
                
                # Forzar actualización del layout del padre original
                self.original_parent_widget.layout().update()
                QApplication.processEvents() # Procesar eventos para que el layout se actualice

                # Usar QTimer para retrasar la reasignación del handle de video
                QTimer.singleShot(200, lambda: self._complete_fullscreen_transition(self.winId(), was_playing, current_position, current_volume))

        except Exception as e:
            logger.error(f"Error en toggle_fullscreen: {e}")
            QMessageBox.critical(self, "Error de Pantalla Completa", f"No se pudo cambiar el modo de pantalla completa:\n{e}")
            # Intentar restaurar el estado si es posible
            if self.is_fullscreen: # Si falló al entrar, intentar salir
                self.is_fullscreen = False
                if hasattr(self, '_fullscreen_window') and self._fullscreen_window:
                    self._fullscreen_window.hide()
                    self._fullscreen_window.deleteLater()
                    self._fullscreen_window = None
                # Reparentar de vuelta si es necesario
                if self.parent() != self.original_parent_widget:
                    self.setParent(self.original_parent_widget)
                    self.controls.setParent(self.original_parent_widget)
                    self.original_parent_widget.layout().addWidget(self)
                    self.original_parent_widget.layout().addWidget(self.controls)
                self.controls.fullscreen_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "fullscreen.svg")))
                QTimer.singleShot(200, lambda: self._complete_fullscreen_transition(self.winId(), was_playing, current_position, current_volume))
    
    def _complete_fullscreen_transition(self, window_id, was_playing, position, volume):
        """Completa la transición de pantalla completa después de un breve retraso."""
        try:
            # Reasignar handle de video
            self._set_media_handle(window_id)
            
            # Reiniciar la reproducción para que VLC se enganche al nuevo handle
            self._restart_media_after_handle_change(was_playing, position, volume)
            
            logger.info("Transición de pantalla completa completada correctamente.")
        except Exception as e:
            logger.error(f"Error al completar la transición de pantalla completa: {e}")
            QMessageBox.warning(self, "Advertencia", f"Error al completar la transición de pantalla completa: {e}\nIntenta reproducir nuevamente.")

        except Exception as e:
            logger.error(f"Error en toggle_fullscreen: {e}")
            QMessageBox.critical(self, "Error de Pantalla Completa", f"No se pudo cambiar el modo de pantalla completa:\n{e}")
            # Intentar restaurar el estado si es posible
            if self.is_fullscreen: # Si falló al entrar, intentar salir
                self.is_fullscreen = False
                if hasattr(self, '_fullscreen_window') and self._fullscreen_window:
                    self._fullscreen_window.hide()
                    self._fullscreen_window.deleteLater()
                    self._fullscreen_window = None
                # Reparentar de vuelta si es necesario
                if self.parent() != self.original_parent_widget:
                    self.setParent(self.original_parent_widget)
                    self.controls.setParent(self.original_parent_widget)
                    self.original_parent_widget.layout().addWidget(self)
                    self.original_parent_widget.layout().addWidget(self.controls)
                self.controls.fullscreen_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "fullscreen.svg")))
                self._set_media_handle(self.winId())
                self._restart_media_after_handle_change(was_playing, current_position, current_volume) # Intentar reanudar

    def _set_media_handle(self, window_id):
        """Asigna el handle de la ventana al reproductor VLC."""
        if not self.player:
            return
        try:
            # Procesar eventos pendientes antes de manipular el reproductor
            QApplication.processEvents()
            
            # Detener el reproductor temporalmente para evitar bloqueos
            self.player.stop()
            QApplication.processEvents()
            
            # Asignar el handle según la plataforma
            if sys.platform == "win32":
                self.player.set_hwnd(window_id)
            elif sys.platform.startswith("linux"):
                self.player.set_xwindow(window_id)
            elif sys.platform == "darwin":
                self.player.set_nsobject(int(window_id))
                
            # Procesar eventos después de asignar el handle
            QApplication.processEvents()
            
            logger.debug(f"Handle de VLC reasignado a {window_id}")
        except Exception as e:
            logger.error(f"Error al reasignar handle de video: {e}")
            QMessageBox.warning(self, "Advertencia", f"Error al reasignar el video: {e}\nIntenta reproducir nuevamente.")

    def _restart_media_after_handle_change(self, was_playing, position, volume):
        """Reinicia el medio después de un cambio de handle para asegurar la visualización."""
        if not self.player or not self.current_media_url:
            return
        
        try:
            # Procesar eventos pendientes antes de manipular el reproductor
            QApplication.processEvents()
            
            # Detener y volver a configurar el medio para que VLC se enganche correctamente
            self.player.stop()
            
            # Pequeña pausa para permitir que VLC libere recursos
            QTimer.singleShot(100, lambda: self._complete_media_restart(was_playing, position, volume))
            
            logger.info(f"Iniciando reinicio de medio en {self.current_media_url}")
        except Exception as e:
            logger.error(f"Error al reiniciar medio después de cambio de handle: {e}")
            QMessageBox.warning(self, "Advertencia", f"Error al restaurar la reproducción: {e}\nIntenta reproducir nuevamente.")
    
    def _complete_media_restart(self, was_playing, position, volume):
        """Completa el reinicio del medio después de una pequeña pausa."""
        try:
            # Configurar nuevo medio
            self._media = self.vlc_instance.media_new(self.current_media_url)
            self.player.set_media(self._media)
            
            # Restaurar volumen
            self.player.audio_set_volume(volume)

            # Reproducir
            self.player.play()
            
            # Restaurar posición si estaba reproduciendo
            if was_playing and position > 0:
                QTimer.singleShot(500, lambda: self.player.set_time(position))
            elif not was_playing:
                QTimer.singleShot(200, self.player.pause) # Pausar si no estaba reproduciendo antes

            logger.info(f"Medio reiniciado en {self.current_media_url} con posición {position} y volumen {volume}.")
        except Exception as e:
            logger.error(f"Error al completar reinicio del medio: {e}")
            QMessageBox.warning(self, "Advertencia", f"Error al restaurar la reproducción: {e}\nIntenta reproducir nuevamente.")

    def closeEvent(self, event):
        """Maneja el evento de cierre del VideoFrame."""
        if self.player:
            try:
                self.player.stop()
                self.player.release()
                self.player = None
                logger.info("Reproductor VLC en VideoFrame detenido y liberado.")
            except Exception as e:
                logger.error(f"Error al detener/liberar VLC en VideoFrame: {e}")
        super().closeEvent(event)

# --- Funciones de parseo M3U ---
group_title_pattern = re.compile(r'group-title="([^"]+)"')

def descargar_m3u(url):
    """Descarga un archivo M3U desde una URL, usando caché."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Referer': 'https://micaplay.net', # Referer genérico
        'Connection': 'keep-alive',
        'Accept-Encoding': 'gzip, deflate',
    }
    cache_file = get_cache_filename(url)
    
    if os.path.exists(cache_file):
        cache_time = os.path.getmtime(cache_file)
        if time.time() - cache_time < CACHE_TIMEOUT:
            logger.info(f"Cargando M3U desde caché: {os.path.abspath(cache_file)}")
            try:
                with open(cache_file, "r", encoding="utf-8") as f:
                    return f.read()
            except UnicodeDecodeError:
                logger.warning(f"Error de codificación UTF-8 en caché {cache_file}. Intentando Latin-1.")
                with open(cache_file, "r", encoding="latin-1") as f:
                    return f.read()
            except Exception as e:
                logger.error(f"Error al leer caché {cache_file}: {e}. Se intentará descargar de nuevo.")

    logger.info(f"Descargando M3U desde URL: {url}")
    try:
        resp = requests.get(url, timeout=30, headers=headers)
        resp.raise_for_status() # Lanza HTTPError para códigos de estado 4xx/5xx
        content = resp.text
        
        logger.info(f"Guardando archivo M3U en caché: {os.path.abspath(cache_file)}")
        with open(cache_file, "w", encoding="utf-8") as f:
            f.write(content)
        return content
    except requests.Timeout:
        return "ERROR: La solicitud ha superado el tiempo de espera."
    except requests.HTTPError as e:
        return f"ERROR: Error HTTP {e.response.status_code}: {e.response.reason}"
    except requests.ConnectionError:
        return "ERROR: No se pudo conectar al servidor. Verifica tu conexión a internet o la URL."
    except requests.RequestException as e:
        return f"ERROR: Error en la solicitud: {e}"
    except Exception as e:
        return f"ERROR: Error inesperado al descargar M3U: {e}"

def parsear_m3u_completo(contenido_m3u):
    """Parsea el contenido de un archivo M3U y devuelve una lista de canales."""
    canales = []
    extinf_pattern = re.compile(r'#EXTINF:(-?\d+)\s*(.*?),(.*)')
    attr_pattern = re.compile(r'([\w-]+)="([^"]*)"')
    lines = contenido_m3u.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith('#EXTINF:'):
            match = extinf_pattern.match(line)
            if match:
                duration, attrs_str, name = match.groups()
                canal = {'duration': duration, 'name': name.strip(), 'group': 'Otros', 'attributes': {}}
                
                attrs = dict(attr_pattern.findall(attrs_str))
                canal['group'] = attrs.get('group-title', canal['group'])
                canal['attributes'] = {k: v for k, v in attrs.items() if k != 'group-title'}
                
                # Añadir atributos tvg-id, tvg-name, tvg-logo si existen
                canal['tvg-id'] = attrs.get('tvg-id', '')
                canal['tvg-name'] = attrs.get('tvg-name', '')
                canal['tvg-logo'] = attrs.get('tvg-logo', '')

                i += 1
                # Saltar líneas vacías o comentarios hasta encontrar la URL
                while i < len(lines) and (not lines[i].strip() or lines[i].strip().startswith('#')):
                    i += 1
                
                if i < len(lines) and lines[i].strip():
                    url = lines[i].strip()
                    if url.startswith('http://') or url.startswith('https://'):
                        canal['url'] = url
                        canales.append(canal)
                    else:
                        logger.warning(f"URL inválida o no soportada para canal '{canal['name']}': {url}")
                else:
                    logger.warning(f"No se encontró URL para canal '{canal['name']}' (línea EXTINF: {line})")
            else:
                logger.warning(f"Línea EXTINF mal formada: {line}")
        i += 1
    
    group_counts = {}
    for canal in canales:
        group = canal['group']
        group_counts[group] = group_counts.get(group, 0) + 1
    logger.info(f"Grupos encontrados: {group_counts}")
    return canales

def generar_m3u_filtrado(canales):
    """Genera el contenido de un archivo M3U a partir de una lista de canales."""
    try:
        m3u_content = "#EXTM3U\n"
        for canal in canales:
            name = canal.get('name', 'Unknown')
            group = canal.get('group', '')
            url = canal.get('url', '')
            tvg_id = canal.get('tvg-id', '')
            tvg_name = canal.get('tvg-name', '')
            tvg_logo = canal.get('tvg-logo', '')

            if not url:
                logger.warning(f"Canal sin URL, omitiendo: {group} - {name}")
                continue
            
            # Construir la línea EXTINF con todos los atributos relevantes
            extinf_line = f'#EXTINF:-1'
            if tvg_id: extinf_line += f' tvg-id="{tvg_id}"'
            if tvg_name: extinf_line += f' tvg-name="{tvg_name}"'
            if tvg_logo: extinf_line += f' tvg-logo="{tvg_logo}"'
            if group: extinf_line += f' group-title="{group}"'
            
            extinf_line += f',{name}\n{url}\n'
            m3u_content += extinf_line
            
        if m3u_content == "#EXTM3U\n":
            logger.warning("No se generó contenido M3U: no hay canales válidos.")
        return m3u_content
    except Exception as e:
        logger.error(f"Error en generar_m3u_filtrado: {e}")
        return ""

def generar_txt(canales):
    """Genera el contenido de un archivo TXT a partir de una lista de canales."""
    try:
        txt_content = ""
        for canal in canales:
            name = canal.get('name', 'Unknown')
            group = canal.get('group', '')
            url = canal.get('url', '')
            if not url:
                logger.warning(f"Canal sin URL, omitiendo: {group} - {name}")
                continue
            txt_content += f"Grupo: {group}, Nombre: {name}, URL: {url}\n"
        if not txt_content:
            logger.warning("No se generó contenido TXT: no hay canales válidos.")
        return txt_content
    except Exception as e:
        logger.error(f"Error en generar_txt: {e}")
        return ""

# --- Hilo para descargar M3U ---
class DescargarThread(QThread):
    finished = pyqtSignal(str)
    def __init__(self, url):
        super().__init__()
        self.url = url
    def run(self):
        result = descargar_m3u(self.url)
        self.finished.emit(result)

# --- Hilo para verificar canales ---
class VerificarCanalesThread(QThread):
    finished = pyqtSignal(tuple) # Emitirá (activos, inactivos)
    progress = pyqtSignal(int, int) # Emitirá (actual, total)

    def __init__(self, canales):
        super().__init__()
        self.canales = canales
        self._stop_flag = False

    def run(self):
        activos = []
        inactivos = []
        total_canales = len(self.canales)
        max_workers = 20 # Número de hilos para verificación concurrente
        
        def check_channel(canal):
            if self._stop_flag:
                return canal, False # Si se detiene, marcar como inactivo para no procesar

            try:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                    'Accept': '*/*'
                }
                # Usar GET con stream=True y timeout razonable (5 segundos)
                # HEAD es más eficiente que GET si solo se necesita el estado
                resp = requests.head(canal['url'], timeout=5, headers=headers, allow_redirects=True)
                if resp.status_code in [200, 206, 301, 302, 303, 307, 308]: # 200 OK, 206 Partial Content, 3xx Redirecciones
                    return canal, True
                return canal, False
            except requests.RequestException as e:
                logger.debug(f"Canal inactivo (RequestException) {canal['name']}: {e}")
                return canal, False
            except Exception as e:
                logger.error(f"Error inesperado al verificar canal {canal['name']}: {e}")
                return canal, False

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(check_channel, canal) for canal in self.canales]
            for i, future in enumerate(as_completed(futures)):
                if self._stop_flag:
                    break # Salir si se ha solicitado detener
                canal, is_active = future.result()
                if is_active:
                    activos.append(canal)
                else:
                    inactivos.append(canal)
                self.progress.emit(i + 1, total_canales) # Emitir progreso

        self.finished.emit((activos, inactivos))

    def stop_verification(self):
        """Establece la bandera para detener la verificación."""
        self._stop_flag = True

# --- Diálogo de bienvenida ---
class BienvenidaDialog(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Bienvenido al Laboratorio Python")
        self.setFixedSize(500, 340)
        self.setStyleSheet(get_default_stylesheet()) # Aplicar estilo al diálogo

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        label = QLabel("¡Bienvenido al Laboratorio Python!")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setFont(QFont("Segoe UI", 16, QFont.Weight.Bold))
        layout.addWidget(label)

        texto = (
            "Este script te permite descargar, filtrar y crear listas M3U personalizadas de IPTV.\n\n"
            "Pasos:\n"
            "1. Grupos: Carga una URL M3U y selecciona los grupos de canales.\n"
            "2. Canales: Selecciona los canales específicos dentro de los grupos.\n"
            "3. Verificar: Comprueba cuáles canales están activos.\n"
            "4. Guardar: Guarda tu lista personalizada (M3U o TXT).\n"
            "5. Reproducir: Reproduce tu lista personalizada o transmite a Chromecast/Android TV.\n\n"
            "¡Disfruta la experiencia!"
        )
        textedit = QTextEdit()
        textedit.setReadOnly(True)
        textedit.setHtml(f"<p style='color:#e0e7ff; font-family:\"Segoe UI\";'>{texto.replace('\n', '<br>')}</p>")
        textedit.setStyleSheet("background: #2e3b4e; color: #e0e7ff; border-radius: 6px; padding: 8px;")
        layout.addWidget(textedit)

        founders = QLabel("Fundadores: Percia, Charly, Cesar y Paula")
        founders.setAlignment(Qt.AlignmentFlag.AlignCenter)
        founders.setStyleSheet("color: #0288d1; font-weight: bold; font-size: 14px; background: transparent;")
        layout.addWidget(founders)

        btn = QPushButton("Comenzar")
        btn.setStyleSheet("font-size: 14px; padding: 10px;")
        btn.setToolTip("Iniciar la aplicación")
        btn.clicked.connect(self.accept)
        layout.addWidget(btn)

        self.center()

    def center(self):
        """Centra el diálogo en la pantalla."""
        qr = self.frameGeometry()
        cp = QApplication.primaryScreen().availableGeometry().center()
        qr.moveCenter(cp)
        self.move(qr.topLeft())

# --- Diálogo para configurar la ruta de VLC ---
class VLCPathDialog(QDialog):
    def __init__(self, current_path=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Configurar Ruta de VLC")
        self.setFixedSize(500, 180)
        self.setStyleSheet(get_default_stylesheet())

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        label = QLabel("Por favor, introduce la ruta de instalación de VLC (donde se encuentra vlc.exe o libvlc.so):")
        label.setFont(QFont("Segoe UI", 11))
        layout.addWidget(label)

        path_layout = QHBoxLayout()
        self.path_entry = QLineEdit(current_path if current_path else "")
        self.path_entry.setPlaceholderText("Ej: C:\\Program Files\\VideoLAN\\VLC")
        self.path_entry.setFont(QFont("Segoe UI", 10))
        self.path_entry.setToolTip("Ruta completa a la carpeta donde está instalado VLC")
        path_layout.addWidget(self.path_entry)

        self.browse_btn = QPushButton("Buscar...")
        self.browse_btn.setToolTip("Seleccionar la carpeta de instalación de VLC")
        self.browse_btn.clicked.connect(self.browse_path)
        path_layout.addWidget(self.browse_btn)
        layout.addLayout(path_layout)

        info_label = QLabel("Si VLC no está instalado, descárgalo de <a href='https://www.videolan.org/vlc/'>videolan.org/vlc/</a>.")
        info_label.setOpenExternalLinks(True)
        info_label.setFont(QFont("Segoe UI", 9))
        layout.addWidget(info_label)

        btn_box = QHBoxLayout()
        self.ok_btn = QPushButton("Aceptar")
        self.ok_btn.setToolTip("Guardar la configuración de VLC")
        self.ok_btn.clicked.connect(self.accept)
        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setToolTip("Cancelar la configuración")
        self.cancel_btn.clicked.connect(self.reject)
        btn_box.addWidget(self.ok_btn)
        btn_box.addWidget(self.cancel_btn)
        layout.addLayout(btn_box)

    def browse_path(self):
        """Permite al usuario buscar la carpeta de instalación de VLC."""
        dir_path = QFileDialog.getExistingDirectory(self, "Seleccionar Carpeta de VLC")
        if dir_path:
            self.path_entry.setText(dir_path)

    def get_vlc_path(self):
        """Devuelve la ruta de VLC introducida por el usuario."""
        return self.path_entry.text().strip()

# --- Clase principal de la GUI ---
class M3UGUI(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Laboratorio Python - Lista M3U Personalizada | by Charly")
        self.setMinimumSize(900, 700)
        self.config = load_config()
        self.favorites = set(self.config.get("favorites", [])) # No usado actualmente, pero mantenido
        
        self.canales = []
        self.unique_groups = []
        self.selected_groups = set()
        self.selected_channels_by_group = {}
        self.current_group_showing = None
        self.filtered_canales = []
        self.activos_canales = []
        
        self.m3u_dir = os.path.join(os.getcwd(), "m3u")
        if not os.path.exists(self.m3u_dir):
            os.makedirs(self.m3u_dir)
            logger.info(f"Carpeta 'm3u' creada en: {os.path.abspath(self.m3u_dir)}")

        self.playback_canales = []
        self.current_channel_url = None
        self.current_index = -1
        self.pip_window = None
        self.current_cast = None # Objeto Chromecast conectado
        self.verif_thread = None # Hilo de verificación de canales

        self.init_ui()
        self.load_last_playback_file() # Cargar el último archivo de reproducción al inicio

    def init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(12)
        main_layout.setContentsMargins(12, 12, 12, 12)
        
        self.tabs = QTabWidget()
        self.tabs.setFont(QFont("Segoe UI", 11))
        main_layout.addWidget(self.tabs)

        # --- PESTAÑA 1: Selección de grupos ---
        tab1 = QWidget()
        tab1_layout = QVBoxLayout(tab1)
        tab1_layout.setSpacing(10)

        url_layout = QHBoxLayout()
        url_label = QLabel("URL de la Lista M3U Plus:")
        url_label.setFont(QFont("Segoe UI", 12))
        self.url_entry = QLineEdit()
        self.url_entry.setPlaceholderText("http://tu_lista.m3u")
        self.url_entry.setFont(QFont("Segoe UI", 11))
        self.url_entry.setToolTip("Introduce aquí la URL de la lista M3U que deseas cargar")
        
        self.load_button = QPushButton("Cargar Grupos")
        self.load_button.setFont(QFont("Segoe UI", 12))
        self.load_button.setToolTip("Descarga y carga los grupos de canales desde la URL especificada")
        self.load_button.clicked.connect(self.load_groups)
        
        url_layout.addWidget(url_label)
        url_layout.addWidget(self.url_entry)
        url_layout.addWidget(self.load_button)
        tab1_layout.addLayout(url_layout)

        self.groups_box = QGroupBox("Selecciona los grupos de canales:")
        self.groups_box.setFont(QFont("Segoe UI", 12))
        groups_box_layout = QVBoxLayout(self.groups_box) # Layout directamente en el QGroupBox

        # self.groups_list_widget es ahora un QListWidget desde el inicio
        self.groups_list_widget = QListWidget()
        self.groups_list_widget.setFont(QFont("Segoe UI", 11))
        self.groups_list_widget.setSelectionMode(QListWidget.SelectionMode.NoSelection) # Solo checkboxes
        self.groups_list_widget.setToolTip("Selecciona los grupos de canales que deseas incluir")
        self.groups_list_widget.itemChanged.connect(self.update_selected_groups)
        self.groups_list_widget.setMinimumHeight(200)
        self.groups_list_widget.setMaximumHeight(240)
        groups_box_layout.addWidget(self.groups_list_widget)
        
        tab1_layout.addWidget(self.groups_box)

        self.next1_button = QPushButton("Siguiente")
        self.next1_button.setFont(QFont("Segoe UI", 12))
        self.next1_button.setToolTip("Continuar al siguiente paso: selección de canales")
        self.next1_button.clicked.connect(self.go_to_channels_tab)
        self.next1_button.setEnabled(False) # Deshabilitado hasta que se seleccionen grupos
        tab1_layout.addWidget(self.next1_button)
        self.tabs.addTab(tab1, "1. Grupos")

        # --- PESTAÑA 2: Selección de canales ---
        tab2 = QWidget()
        tab2_layout = QVBoxLayout(tab2)
        tab2_layout.setSpacing(10)

        self.groups_list_channels_tab = QListWidget() # Lista de grupos en la pestaña de canales
        self.groups_list_channels_tab.setToolTip("Haz clic en un grupo para ver sus canales")
        self.groups_list_channels_tab.setFont(QFont("Segoe UI", 11))
        self.groups_list_channels_tab.itemClicked.connect(self.show_group_channels)
        tab2_layout.addWidget(QLabel("Grupos seleccionados:", font=QFont("Segoe UI", 12)))
        tab2_layout.addWidget(self.groups_list_channels_tab)

        tab2_layout.addWidget(QLabel("Canales del grupo seleccionado:", font=QFont("Segoe UI", 12)))
        self.channel_search = QLineEdit()
        self.channel_search.setPlaceholderText("Buscar canal...")
        self.channel_search.setFont(QFont("Segoe UI", 11))
        self.channel_search.setToolTip("Filtra la lista de canales por nombre")
        self.channel_search.textChanged.connect(self.filter_channels_list)
        tab2_layout.addWidget(self.channel_search)

        btns_layout = QHBoxLayout()
        self.btn_sel_all = QPushButton("Seleccionar visibles")
        self.btn_sel_all.setFont(QFont("Segoe UI", 12))
        self.btn_sel_all.setToolTip("Selecciona todos los canales visibles en la lista")
        self.btn_unsel_all = QPushButton("Deseleccionar visibles")
        self.btn_unsel_all.setFont(QFont("Segoe UI", 12))
        self.btn_unsel_all.setToolTip("Deselecciona todos los canales visibles en la lista")
        btns_layout.addWidget(self.btn_sel_all)
        btns_layout.addWidget(self.btn_unsel_all)
        tab2_layout.addLayout(btns_layout)
        self.btn_sel_all.clicked.connect(self.select_all_visible_channels)
        self.btn_unsel_all.clicked.connect(self.unselect_all_visible_channels)

        self.channels_listwidget = QListWidget()
        self.channels_listwidget.setFont(QFont("Segoe UI", 11))
        self.channels_listwidget.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.channels_listwidget.setToolTip("Lista de canales del grupo seleccionado. Marca los que deseas incluir")
        self.channels_listwidget.itemChanged.connect(self.update_channel_selection_from_listwidget)
        tab2_layout.addWidget(self.channels_listwidget)

        self.next2_button = QPushButton("Siguiente")
        self.next2_button.setFont(QFont("Segoe UI", 12))
        self.next2_button.setToolTip("Continuar al siguiente paso: verificación de canales")
        self.next2_button.clicked.connect(self.go_to_verification_tab)
        self.next2_button.setEnabled(False) # Deshabilitado hasta que se seleccionen canales
        tab2_layout.addWidget(self.next2_button)
        self.tabs.addTab(tab2, "2. Canales")

        # --- PESTAÑA 3: Verificación de canales activos ---
        tab3 = QWidget()
        tab3_layout = QVBoxLayout(tab3)
        tab3_layout.setSpacing(10)

        self.verif_label = QLabel("Haz clic en 'Verificar canales activos' para comprobar el estado de los canales seleccionados.")
        self.verif_label.setFont(QFont("Segoe UI", 12))
        tab3_layout.addWidget(self.verif_label)
        
        self.verif_button = QPushButton("Verificar canales activos")
        self.verif_button.setFont(QFont("Segoe UI", 12))
        self.verif_button.setToolTip("Comprueba qué canales están activos y funcionando correctamente")
        self.verif_button.clicked.connect(self.verificar_canales_activos)
        tab3_layout.addWidget(self.verif_button)

        self.verif_progress_bar = QProgressBar()
        self.verif_progress_bar.setTextVisible(True)
        self.verif_progress_bar.setVisible(False) # Oculta por defecto
        tab3_layout.addWidget(self.verif_progress_bar)

        self.verif_list = QListWidget()
        self.verif_list.setFont(QFont("Segoe UI", 11))
        self.verif_list.setToolTip("Lista de canales verificados y su estado")
        tab3_layout.addWidget(self.verif_list)
        
        self.next3_button = QPushButton("Siguiente")
        self.next3_button.setFont(QFont("Segoe UI", 12))
        self.next3_button.setToolTip("Continuar al siguiente paso: guardar canales activos")
        self.next3_button.clicked.connect(self.go_to_save_tab)
        self.next3_button.setEnabled(False) # Deshabilitado hasta que la verificación termine y haya activos
        tab3_layout.addWidget(self.next3_button)
        self.tabs.addTab(tab3, "3. Verificar")

        # --- PESTAÑA 4: Guardar canales activos ---
        tab4 = QWidget()
        tab4_layout = QVBoxLayout(tab4)
        tab4_layout.setSpacing(10)
        tab4_layout.addWidget(QLabel("Canales activos listos para guardar:", font=QFont("Segoe UI", 12)))
        
        self.save_list = QListWidget()
        self.save_list.setFont(QFont("Segoe UI", 11))
        self.save_list.setToolTip("Lista de canales activos que se guardarán")
        tab4_layout.addWidget(self.save_list)
        
        save_layout = QHBoxLayout()
        save_layout.addWidget(QLabel("Nombre de archivo:", font=QFont("Segoe UI", 12)))
        self.save_path_entry = QLineEdit()
        self.save_path_entry.setPlaceholderText("nombre_de_tu_lista")
        self.save_path_entry.setText("mi_lista_personalizada")
        self.save_path_entry.setFont(QFont("Segoe UI", 11))
        self.save_path_entry.setToolTip("Nombre del archivo donde se guardarán los canales activos")
        save_layout.addWidget(self.save_path_entry)
        
        self.save_button_m3u = QPushButton("Guardar M3U")
        self.save_button_m3u.setFont(QFont("Segoe UI", 12))
        self.save_button_m3u.setToolTip("Guarda los canales activos en formato M3U (compatible con reproductores multimedia)")
        self.save_button_m3u.clicked.connect(self.save_filtered_list_m3u)
        save_layout.addWidget(self.save_button_m3u)
        
        self.save_button_txt = QPushButton("Guardar TXT")
        self.save_button_txt.setFont(QFont("Segoe UI", 12))
        self.save_button_txt.setToolTip("Guarda los canales activos en formato TXT (solo URLs)")
        self.save_button_txt.clicked.connect(self.save_filtered_list_txt)
        save_layout.addWidget(self.save_button_txt)
        
        tab4_layout.addLayout(save_layout)
        self.tabs.addTab(tab4, "4. Guardar")
        
        # --- PESTAÑA 5: Reproducir lista M3U ---
        tab5 = QWidget()
        tab5_layout = QHBoxLayout(tab5)
        tab5_layout.setSpacing(12)

        left_panel = QVBoxLayout()
        left_panel.setSpacing(10)
        left_panel.setContentsMargins(0, 0, 0, 0)

        self.playback_file_entry = QLineEdit()
        self.playback_file_entry.setPlaceholderText("Selecciona el archivo M3U a reproducir")
        self.playback_file_entry.setFont(QFont("Segoe UI", 11))
        self.playback_file_entry.setToolTip("Ruta del archivo M3U que deseas reproducir")
        left_panel.addWidget(self.playback_file_entry)

        self.playback_browse_btn = QPushButton("Buscar Archivo")
        self.playback_browse_btn.setFont(QFont("Segoe UI", 12))
        self.playback_browse_btn.setToolTip("Selecciona un archivo M3U desde tu computadora")
        self.playback_browse_btn.clicked.connect(self.playback_browse_file)
        left_panel.addWidget(self.playback_browse_btn)

        self.playback_load_btn = QPushButton("Cargar Lista")
        self.playback_load_btn.setFont(QFont("Segoe UI", 12))
        self.playback_load_btn.setToolTip("Carga la lista M3U seleccionada para reproducción")
        self.playback_load_btn.clicked.connect(self.playback_load_list)
        left_panel.addWidget(self.playback_load_btn)

        self.channel_tree = QTreeWidget()
        self.channel_tree.setHeaderLabels(["Grupo / Canal"])
        self.channel_tree.setColumnCount(1)
        self.channel_tree.setMinimumWidth(250)
        self.channel_tree.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.channel_tree.setFont(QFont("Segoe UI", 11))
        self.channel_tree.setToolTip("Árbol de canales organizados por grupos. Haz clic en un canal para reproducirlo")
        left_panel.addWidget(self.channel_tree)

        tab5_layout.addLayout(left_panel, 1)

        # Panel derecho que contendrá el VideoFrame y los PlayerControls
        self.right_panel_layout = QVBoxLayout() # Este es el layout que se manipulará para fullscreen
        self.right_panel_layout.setSpacing(10)
        self.right_panel_layout.setContentsMargins(0, 0, 0, 0)

        self.video_frame = VideoFrame(self) # Pasar 'self' como parent
        self.video_frame.setMinimumHeight(300)
        self.right_panel_layout.addWidget(self.video_frame)

        self.controls = PlayerControls(self) # Pasar 'self' como parent
        self.controls.setMaximumHeight(60)
        self.controls.setMinimumHeight(60)
        self.controls.play_btn.setToolTip("Reproducir/Pausar")
        self.controls.play_btn.clicked.connect(self.playback_play_channel)
        self.controls.stop_btn.setToolTip("Detener reproducción")
        self.controls.stop_btn.clicked.connect(self.video_frame.stop)
        self.controls.slider.setToolTip("Posición de reproducción")
        self.controls.slider.sliderMoved.connect(self.video_frame.seek_position)
        self.controls.prev_btn.setToolTip("Canal anterior")
        self.controls.prev_btn.clicked.connect(self.playback_previous_channel)
        self.controls.next_btn.setToolTip("Canal siguiente")
        self.controls.next_btn.clicked.connect(self.playback_next_channel)
        self.controls.rew_btn.setToolTip("Retroceder 10 segundos")
        self.controls.rew_btn.clicked.connect(lambda: self.video_frame.skip(-10))
        self.controls.fwd_btn.setToolTip("Avanzar 10 segundos")
        self.controls.fwd_btn.clicked.connect(lambda: self.video_frame.skip(10))
        self.controls.volume_slider.setToolTip("Volumen")
        self.controls.volume_slider.valueChanged.connect(self.video_frame.set_volume)
        self.controls.pip_btn.setToolTip("Modo Picture-in-Picture")
        self.controls.pip_btn.clicked.connect(self.open_pip)
        self.controls.cast_btn.setToolTip("Transmitir a Chromecast")
        self.controls.cast_btn.clicked.connect(self.cast_to_chromecast)
        self.controls.fullscreen_btn.setToolTip("Pantalla completa")
        self.controls.fullscreen_btn.clicked.connect(self.video_frame.toggle_fullscreen)
        self.right_panel_layout.addWidget(self.controls)

        tab5_layout.addLayout(self.right_panel_layout, 3) # Añadir el layout al tab5_layout

        self.tabs.addTab(tab5, "5. Reproducir")

        # Deshabilitar botones de reproducción al inicio
        self.controls.prev_btn.setEnabled(False)
        self.controls.rew_btn.setEnabled(False)
        self.controls.play_btn.setEnabled(False)
        self.controls.stop_btn.setEnabled(False)
        self.controls.fwd_btn.setEnabled(False)
        self.controls.next_btn.setEnabled(False)
        self.controls.pip_btn.setEnabled(False)
        self.controls.cast_btn.setEnabled(False) # Se habilita si PYCHROMECAST_AVAILABLE es True
        self.controls.fullscreen_btn.setEnabled(False)
        self.controls.slider.setEnabled(False)
        self.controls.volume_slider.setEnabled(False)

        # Pasar la referencia del layout principal de video a VideoFrame
        self.video_frame.original_video_layout = self.right_panel_layout
        self.video_frame.original_controls_layout = self.right_panel_layout


    def load_last_playback_file(self):
        """Carga el último archivo M3U reproducido si está en la configuración."""
        last_file = self.config.get("last_file")
        if last_file and os.path.exists(last_file):
            self.playback_file_entry.setText(last_file)
            self.playback_load_list()

    def update_selected_groups(self, item):
        """Actualiza el conjunto de grupos seleccionados."""
        group_name = item.text()
        if item.checkState() == Qt.CheckState.Checked:
            self.selected_groups.add(group_name)
        else:
            self.selected_groups.discard(group_name)
        logger.info(f"Grupos seleccionados: {self.selected_groups}")
        self.next1_button.setEnabled(bool(self.selected_groups))

    def update_channel_selection_from_listwidget(self, item):
        """Actualiza la selección de canales cuando un item de la lista de canales cambia."""
        group = self.current_group_showing
        if not group:
            return
        canal = item.data(Qt.ItemDataRole.UserRole)
        if not canal:
            return
        canal_name = canal['name']
        
        # Asegurarse de que el set para el grupo exista
        if group not in self.selected_channels_by_group:
            self.selected_channels_by_group[group] = set()

        if item.checkState() == Qt.CheckState.Checked:
            self.selected_channels_by_group[group].add(canal_name)
        else:
            self.selected_channels_by_group[group].discard(canal_name)
        
        # Habilitar el botón Siguiente si hay al menos un canal seleccionado en cualquier grupo
        self.next2_button.setEnabled(any(len(self.selected_channels_by_group.get(g, set())) > 0 for g in self.selected_groups))
        logger.debug(f"Selección de canales para '{group}': {self.selected_channels_by_group[group]}")

    def load_groups(self):
        """Descarga la lista M3U y carga los grupos en la primera pestaña."""
        url = self.url_entry.text().strip()
        if not url:
            QMessageBox.warning(self, "Advertencia", "Por favor ingrese una URL válida.")
            return
        
        self.load_button.setEnabled(False)
        progress = QProgressBar(self)
        progress.setRange(0, 0) # Modo indeterminado
        self.load_button.parent().layout().insertWidget(self.load_button.parent().layout().indexOf(self.load_button) + 1, progress)
        
        self.download_thread = DescargarThread(url)
        self.download_thread.finished.connect(lambda result: self.on_load_finished(result, progress))
        self.download_thread.start()

    def on_load_finished(self, result, progress):
        """Callback cuando la descarga de la lista M3U ha terminado."""
        progress.setParent(None) # Eliminar la barra de progreso
        self.load_button.setEnabled(True)

        if result.startswith("ERROR:"):
            QMessageBox.critical(self, "Error de Descarga", f"No se pudo descargar la lista M3U:\n{result}")
            return
        
        if not result.strip().startswith('#EXTM3U'):
            QMessageBox.critical(self, "Error de Formato", "El contenido descargado no es una lista M3U válida (no empieza con #EXTM3U).")
            return

        self.canales = parsear_m3u_completo(result)
        if not self.canales:
            QMessageBox.warning(self, "Advertencia", "No se encontraron canales válidos en la lista M3U.")
            return

        self.groups_list_widget.clear() # Limpiar la lista de grupos existente
        self.selected_groups.clear() # Limpiar la selección de grupos
        self.selected_channels_by_group.clear() # Limpiar la selección de canales por grupo

        grupos = sorted(set(canal.get('group', 'Otros') for canal in self.canales), key=str.lower)
        for group in grupos:
            item = QListWidgetItem(group)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.groups_list_widget.addItem(item)
        
        logger.info(f"Grupos cargados: {len(grupos)}")
        self.next1_button.setEnabled(bool(grupos))

    def go_to_channels_tab(self):
        """Cambia a la pestaña de selección de canales y actualiza las listas."""
        if not self.selected_groups:
            QMessageBox.warning(self, "Advertencia", "Por favor, selecciona al menos un grupo en la pestaña anterior.")
            return

        self.groups_list_channels_tab.clear() # Limpiar la lista de grupos en la pestaña 2
        for group in sorted(list(self.selected_groups), key=str.lower):
            self.groups_list_channels_tab.addItem(group)
            # Asegurarse de que el grupo exista en selected_channels_by_group
            self.selected_channels_by_group.setdefault(group, set())

        self.tabs.setCurrentIndex(1) # Cambiar a la pestaña 2
        
        # Seleccionar el primer grupo en la lista de la pestaña 2 para mostrar sus canales
        if self.groups_list_channels_tab.count() > 0:
            self.groups_list_channels_tab.setCurrentRow(0)
            self.show_group_channels(self.groups_list_channels_tab.item(0))
        else:
            self.channels_listwidget.clear() # Si no hay grupos, limpiar la lista de canales
            self.next2_button.setEnabled(False)

    def go_to_verification_tab(self):
        """Cambia a la pestaña de verificación y prepara la lista de canales a verificar."""
        self.filtered_canales = []
        # Optimización: Convertir selected_groups a un set para búsqueda O(1)
        selected_groups_set = {g.strip().upper() for g in self.selected_groups}

        for group in self.selected_groups: # Iterar sobre los grupos seleccionados
            selected_channels_in_group = self.selected_channels_by_group.get(group, set())
            for canal in self.canales:
                if canal['group'] == group and canal['name'] in selected_channels_in_group:
                    self.filtered_canales.append(canal)
        
        if not self.filtered_canales:
            QMessageBox.warning(self, "Advertencia", "No hay canales seleccionados para verificar. Por favor, selecciona al menos un canal en la pestaña anterior.")
            return
        
        self.verif_list.clear()
        for canal in self.filtered_canales:
            self.verif_list.addItem(f"{canal['group']} - {canal['name']}")
        
        self.verif_label.setText("Haz clic en 'Verificar canales activos' para comprobar el estado de los canales seleccionados.")
        self.verif_progress_bar.setVisible(False)
        self.next3_button.setEnabled(False)
        self.tabs.setCurrentIndex(2)

    def go_to_save_tab(self):
        """Cambia a la pestaña de guardar y muestra los canales activos."""
        self.save_list.clear()
        if not self.activos_canales:
            QMessageBox.warning(self, "Advertencia", "No hay canales activos para guardar. Verifica los canales en la pestaña anterior.")
            return
        
        for canal in self.activos_canales:
            self.save_list.addItem(f"{canal['group']} - {canal['name']}")
        
        self.tabs.setCurrentIndex(3)

    def show_group_channels(self, item):
        """Muestra los canales del grupo seleccionado en la lista de canales."""
        group = item.text()
        self.current_group_showing = group
        self.channels_listwidget.clear()
        self.channel_search.clear() # Limpiar búsqueda al cambiar de grupo

        channels_in_group = [canal for canal in self.canales if canal['group'] == group]
        channels_in_group.sort(key=lambda x: x['name'].lower())

        for canal in channels_in_group:
            list_item = QListWidgetItem(canal['name'])
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            # Marcar como checked si ya estaba seleccionado para este grupo
            if canal['name'] in self.selected_channels_by_group.get(group, set()):
                list_item.setCheckState(Qt.CheckState.Checked)
            else:
                list_item.setCheckState(Qt.CheckState.Unchecked)
            list_item.setData(Qt.ItemDataRole.UserRole, canal) # Almacenar el objeto canal
            self.channels_listwidget.addItem(list_item)
        
        # Actualizar el estado del botón Siguiente
        self.next2_button.setEnabled(any(len(self.selected_channels_by_group.get(g, set())) > 0 for g in self.selected_groups))

    def filter_channels_list(self):
        """Filtra los canales visibles en la lista de canales según el texto de búsqueda."""
        search_text = self.channel_search.text().strip().lower()
        group = self.current_group_showing
        if not group:
            return

        # Desconectar temporalmente la señal para evitar que itemChanged se dispare por cada cambio de visibilidad
        self.channels_listwidget.itemChanged.disconnect(self.update_channel_selection_from_listwidget)

        for i in range(self.channels_listwidget.count()):
            item = self.channels_listwidget.item(i)
            canal = item.data(Qt.ItemDataRole.UserRole)
            if canal and search_text in canal['name'].lower():
                item.setHidden(False)
            else:
                item.setHidden(True)
        
        # Volver a conectar la señal
        self.channels_listwidget.itemChanged.connect(self.update_channel_selection_from_listwidget)

    def select_all_visible_channels(self):
        """Selecciona todos los canales visibles en la lista actual."""
        group = self.current_group_showing
        if not group:
            return
        
        # Asegurarse de que el set para el grupo exista
        if group not in self.selected_channels_by_group:
            self.selected_channels_by_group[group] = set()

        for i in range(self.channels_listwidget.count()):
            item = self.channels_listwidget.item(i)
            if not item.isHidden(): # Solo si es visible
                item.setCheckState(Qt.CheckState.Checked)
                canal = item.data(Qt.ItemDataRole.UserRole)
                self.selected_channels_by_group[group].add(canal['name'])
        self.next2_button.setEnabled(True)

    def unselect_all_visible_channels(self):
        """Deselecciona todos los canales visibles en la lista actual."""
        group = self.current_group_showing
        if not group:
            return
        
        # Asegurarse de que el set para el grupo exista
        if group not in self.selected_channels_by_group:
            self.selected_channels_by_group[group] = set()

        for i in range(self.channels_listwidget.count()):
            item = self.channels_listwidget.item(i)
            if not item.isHidden(): # Solo si es visible
                item.setCheckState(Qt.CheckState.Unchecked)
                canal = item.data(Qt.ItemDataRole.UserRole)
                self.selected_channels_by_group[group].discard(canal['name'])
        
        self.next2_button.setEnabled(any(len(self.selected_channels_by_group.get(g, set())) > 0 for g in self.selected_groups))

    def verificar_canales_activos(self):
        """Inicia la verificación de canales activos."""
        self.filtered_canales = []
        # Optimización: Convertir selected_groups a un set para búsqueda O(1)
        selected_groups_set = {g.strip().upper() for g in self.selected_groups}

        for group in self.selected_groups: # Iterar sobre los grupos seleccionados
            selected_channels_in_group = self.selected_channels_by_group.get(group, set())
            for canal in self.canales:
                if canal['group'] == group and canal['name'] in selected_channels_in_group:
                    self.filtered_canales.append(canal)
        
        if not self.filtered_canales:
            QMessageBox.warning(self, "Advertencia", "No hay canales seleccionados para verificar.")
            return
        
        self.verif_button.setEnabled(False)
        self.next3_button.setEnabled(False)
        self.verif_list.clear()
        self.verif_label.setText("Verificando canales activos, por favor espera...")
        self.verif_progress_bar.setValue(0)
        self.verif_progress_bar.setMaximum(len(self.filtered_canales))
        self.verif_progress_bar.setVisible(True)

        if self.verif_thread and self.verif_thread.isRunning():
            self.verif_thread.stop_verification()
            self.verif_thread.wait(2000) # Esperar un poco a que termine

        self.verif_thread = VerificarCanalesThread(self.filtered_canales)
        self.verif_thread.finished.connect(self.on_verification_finished)
        self.verif_thread.progress.connect(self.update_verification_progress)
        self.verif_thread.start()

    def update_verification_progress(self, current, total):
        """Actualiza la barra de progreso de la verificación."""
        self.verif_progress_bar.setValue(current)
        self.verif_progress_bar.setFormat(f"Verificando: {current}/{total} canales")

    def on_verification_finished(self, result):
        """Callback cuando la verificación de canales ha terminado."""
        activos, inactivos = result
        self.activos_canales = activos
        self.verif_list.clear()
        
        for canal in activos:
            self.verif_list.addItem(f"✓ {canal['group']} - {canal['name']}")
        for canal in inactivos:
            self.verif_list.addItem(f"✗ {canal['group']} - {canal['name']}")
        
        logger.info(f"Verificación completada: {len(activos)} canales activos, {len(inactivos)} inactivos.")
        self.verif_label.setText(f"Verificación completada: {len(activos)} canales activos, {len(inactivos)} inactivos.")
        self.verif_progress_bar.setVisible(False)
        self.verif_button.setEnabled(True)
        self.next3_button.setEnabled(bool(activos))

        if not activos:
            QMessageBox.warning(self, "Advertencia", "No se encontraron canales activos. Considera revisar la URL o la conexión.")

    def save_filtered_list_m3u(self):
        """Guarda la lista de canales activos en formato M3U."""
        if not self.activos_canales:
            QMessageBox.warning(self, "Advertencia", "No hay canales activos para guardar en M3U.")
            return
        
        file_name = self.save_path_entry.text().strip()
        if not file_name:
            file_name = f"lista_personalizada_{int(time.time())}"
        
        # Asegurar extensión .m3u
        if not file_name.lower().endswith(".m3u"):
            file_name += ".m3u"
        
        # Validar caracteres inválidos en el nombre de archivo
        invalid_chars = r'<>:"/\|?*'
        if any(c in file_name for c in invalid_chars):
            QMessageBox.critical(self, "Error", "El nombre del archivo contiene caracteres inválidos.")
            return

        file_path = os.path.join(self.m3u_dir, file_name)
        
        try:
            m3u_content = generar_m3u_filtrado(self.activos_canales)
            if not m3u_content or m3u_content == "#EXTM3U\n":
                QMessageBox.critical(self, "Error", "No se pudo generar el contenido M3U. Verifica los canales activos.")
                return
            
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(m3u_content)
            
            logger.info(f"Lista M3U guardada en: {file_path}")
            QMessageBox.information(self, "Éxito", f"Lista M3U guardada en:\n{file_path}")

            # Cargar la lista guardada en la pestaña de reproducción
            self.playback_file_entry.setText(file_path)
            self.tabs.setCurrentIndex(4) # Cambia a la pestaña 5 (índice 4)
            self.playback_load_list() # Carga la lista en el árbol de canales

        except PermissionError as e:
            logger.error(f"Error de permisos al guardar M3U en {file_path}: {e}")
            QMessageBox.critical(self, "Error de Permisos", f"No se pudo guardar la lista M3U debido a permisos insuficientes:\n{e}")
        except Exception as e:
            logger.error(f"Error al guardar la lista M3U: {e}")
            QMessageBox.critical(self, "Error al Guardar", f"Error al guardar la lista M3U:\n{e}")

    def save_filtered_list_txt(self):
        """Guarda la lista de canales activos en formato TXT."""
        if not self.activos_canales:
            QMessageBox.warning(self, "Advertencia", "No hay canales activos para guardar en TXT.")
            return
        
        file_name = self.save_path_entry.text().strip()
        if not file_name:
            file_name = f"lista_personalizada_{int(time.time())}"
        
        # Asegurar extensión .txt
        if not file_name.lower().endswith(".txt"):
            file_name += ".txt"
        
        # Validar caracteres inválidos en el nombre de archivo
        invalid_chars = r'<>:"/\|?*'
        if any(c in file_name for c in invalid_chars):
            QMessageBox.critical(self, "Error", "El nombre del archivo contiene caracteres inválidos.")
            return

        file_path = os.path.join(self.m3u_dir, file_name)
        
        try:
            txt_content = generar_txt(self.activos_canales)
            if not txt_content:
                QMessageBox.critical(self, "Error", "No se pudo generar el contenido TXT. Verifica los canales activos.")
                return
            
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(txt_content)
            
            logger.info(f"Lista TXT guardada en: {file_path}")
            QMessageBox.information(self, "Éxito", f"Lista TXT guardada en:\n{file_path}")

        except PermissionError as e:
            logger.error(f"Error de permisos al guardar TXT en {file_path}: {e}")
            QMessageBox.critical(self, "Error de Permisos", f"No se pudo guardar la lista TXT debido a permisos insuficientes:\n{e}")
        except Exception as e:
            logger.error(f"Error al guardar la lista TXT: {e}")
            QMessageBox.critical(self, "Error al Guardar", f"Error al guardar la lista TXT:\n{e}")

    def playback_browse_file(self):
        """Abre un diálogo para seleccionar un archivo M3U para reproducción."""
        file_path, _ = QFileDialog.getOpenFileName(self, "Seleccionar archivo M3U", self.m3u_dir, "Listas M3U (*.m3u *.m3u8);;Todos los archivos (*)")
        if file_path:
            self.playback_file_entry.setText(file_path)
            self.config["last_file"] = file_path # Guardar la última ruta
            save_config(self.config)

    def playback_load_list(self):
        """Carga la lista M3U seleccionada en el árbol de canales para reproducción."""
        file_path = self.playback_file_entry.text().strip()
        if not file_path or not os.path.exists(file_path):
            QMessageBox.warning(self, "Advertencia", "Por favor, selecciona un archivo M3U válido o asegúrate de que exista.")
            return
        
        self.playback_load_btn.setEnabled(False)
        progress = QProgressBar(self)
        progress.setRange(0, 0) # Modo indeterminado
        self.playback_load_btn.parent().layout().insertWidget(self.playback_load_btn.parent().layout().indexOf(self.playback_load_btn) + 1, progress)
        
        try:
            m3u_content = ""
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    m3u_content = f.read()
            except UnicodeDecodeError:
                logger.warning(f"Error de codificación UTF-8 al leer {file_path}. Intentando con latin-1.")
                with open(file_path, "r", encoding="latin-1") as f:
                    m3u_content = f.read()
            
            self.playback_canales = parsear_m3u_completo(m3u_content)
            if not self.playback_canales:
                QMessageBox.warning(self, "Advertencia", "El archivo M3U no contiene canales válidos o está vacío.")
                return
            
            # Organizar canales por grupo y ordenar
            grupos = {}
            for canal in self.playback_canales:
                grupo = canal.get('group', 'Otros')
                grupos.setdefault(grupo, []).append(canal)
            for canales in grupos.values():
                canales.sort(key=lambda x: x['name'].lower())
            
            self.grupos_ordenados = dict(sorted(grupos.items(), key=lambda x: x[0].lower()))
            self.channel_tree.clear()
            self.flat_channel_list = [] # Lista plana para navegación secuencial

            for grupo, canales in self.grupos_ordenados.items():
                grupo_item = QTreeWidgetItem([grupo])
                grupo_item.setFlags(grupo_item.flags() & ~Qt.ItemFlag.ItemIsSelectable) # Grupo no seleccionable
                for canal in canales:
                    canal_item = QTreeWidgetItem([canal['name']])
                    canal_item.setData(0, Qt.ItemDataRole.UserRole, canal) # Almacenar el objeto canal
                    grupo_item.addChild(canal_item)
                    self.flat_channel_list.append((grupo, canal)) # Añadir a la lista plana
                self.channel_tree.addTopLevelItem(grupo_item)
                grupo_item.setExpanded(True) # Expandir todos los grupos por defecto
            
            self.channel_tree.expandAll() # Asegurar que todos los nodos estén expandidos
            self.channel_tree.repaint() # Forzar repintado
            QApplication.processEvents() # Procesar eventos para que la GUI se actualice

            logger.info(f"Árbol de canales actualizado: {len(self.grupos_ordenados)} grupos, {len(self.flat_channel_list)} canales.")
            self.channel_tree.itemDoubleClicked.connect(self.on_channel_tree_double_clicked)

            # Habilitar controles de reproducción
            self.controls.prev_btn.setEnabled(True)
            self.controls.rew_btn.setEnabled(True)
            self.controls.play_btn.setEnabled(True)
            self.controls.stop_btn.setEnabled(True)
            self.controls.fwd_btn.setEnabled(True)
            self.controls.next_btn.setEnabled(True)
            self.controls.pip_btn.setEnabled(True)
            self.controls.cast_btn.setEnabled(PYCHROMECAST_AVAILABLE) # Solo si pychromecast está disponible
            self.controls.fullscreen_btn.setEnabled(True)
            self.controls.slider.setEnabled(True)
            self.controls.volume_slider.setEnabled(True)

        except Exception as e:
            logger.error(f"Error al cargar archivo M3U para reproducción: {e}")
            QMessageBox.critical(self, "Error de Carga", f"No se pudo cargar el archivo M3U:\n{e}")
        finally:
            progress.setParent(None)
            self.playback_load_btn.setEnabled(True)

    def on_channel_tree_double_clicked(self, item, column):
        """Maneja el doble clic en un canal del árbol para reproducirlo."""
        canal = item.data(0, Qt.ItemDataRole.UserRole)
        if canal:
            self.current_channel_url = canal['url']
            # Encontrar el índice en la lista plana para navegación secuencial
            try:
                self.current_index = self.flat_channel_list.index((canal['group'], canal))
            except ValueError:
                self.current_index = -1 # No encontrado, lo que no debería pasar si se carga correctamente
            
            self.video_frame.play_media(self.current_channel_url)
            self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "pause.svg")))

    def playback_play_channel(self):
        """Reproduce el canal seleccionado o alterna play/pause."""
        selected_items = self.channel_tree.selectedItems()
        if not selected_items:
            # Si no hay nada seleccionado, pero ya hay un canal cargado, alternar play/pause
            if self.current_channel_url:
                self.video_frame.toggle_play_pause()
            else:
                QMessageBox.warning(self, "Advertencia", "Por favor, selecciona un canal para reproducir.")
            return
        
        item = selected_items[0]
        canal = item.data(0, Qt.ItemDataRole.UserRole)
        if canal:
            idx = self.flat_channel_list.index((canal['group'], canal))
            if self.current_index == idx and self.current_channel_url == canal['url']:
                # Si es el mismo canal, solo alternar play/pause
                self.video_frame.toggle_play_pause()
            else:
                # Si es un canal diferente, reproducirlo
                self.current_index = idx
                self.current_channel_url = canal['url']
                self.video_frame.play_media(self.current_channel_url)
                self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "pause.svg")))

    def playback_previous_channel(self):
        """Reproduce el canal anterior en la lista plana."""
        if not hasattr(self, "flat_channel_list") or not self.flat_channel_list:
            return
        if self.current_index is None or self.current_index <= 0:
            QMessageBox.information(self, "Navegación", "Ya estás en el primer canal.")
            return
        
        self.current_index -= 1
        grupo, canal = self.flat_channel_list[self.current_index]
        self.current_channel_url = canal['url']
        
        # Seleccionar el canal en el árbol
        self._select_channel_in_tree(grupo, canal['name'])
        
        self.video_frame.play_media(self.current_channel_url)
        self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "pause.svg")))

    def playback_next_channel(self):
        """Reproduce el canal siguiente en la lista plana."""
        if not hasattr(self, "flat_channel_list") or not self.flat_channel_list:
            return
        if self.current_index is None or self.current_index >= len(self.flat_channel_list) - 1:
            QMessageBox.information(self, "Navegación", "Ya estás en el último canal.")
            return
        
        self.current_index += 1
        grupo, canal = self.flat_channel_list[self.current_index]
        self.current_channel_url = canal['url']
        
        # Seleccionar el canal en el árbol
        self._select_channel_in_tree(grupo, canal['name'])
        
        self.video_frame.play_media(self.current_channel_url)
        self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "pause.svg")))

    def _select_channel_in_tree(self, group_name, channel_name):
        """Selecciona un canal específico en el QTreeWidget."""
        # Buscar el grupo
        group_items = self.channel_tree.findItems(group_name, Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)
        if group_items:
            group_item = group_items[0]
            # Buscar el canal dentro del grupo
            for i in range(group_item.childCount()):
                child_item = group_item.child(i)
                if child_item.text(0) == channel_name:
                    self.channel_tree.setCurrentItem(child_item)
                    self.channel_tree.scrollToItem(child_item, QAbstractItemView.ScrollHint.EnsureVisible)
                    break

    def open_pip(self):
        """Abre la ventana Picture-in-Picture."""
        if not self.current_channel_url or not hasattr(self, "flat_channel_list") or not self.flat_channel_list:
            QMessageBox.warning(self, "Advertencia", "Por favor, selecciona un canal para abrir en modo PiP.")
            return
        
        try:
            if self.pip_window:
                self.pip_window.close() # Cerrar cualquier ventana PiP existente
                self.pip_window = None
            
            # Obtener la posición y volumen actuales del reproductor principal
            current_position = self.video_frame.player.get_time() if self.video_frame.player and self.video_frame.player.is_playing() else 0
            volume = self.controls.volume_slider.value()
            
            self.video_frame.stop() # Detener la reproducción en la ventana principal
            
            self.pip_window = PiPWindow(self.current_channel_url, self.pip_controls_callback, self.flat_channel_list, self.current_index, volume)
            self.pip_window.closed.connect(self.on_pip_closed) # Conectar señal de cierre
            self.pip_window.show()
        except Exception as e:
            logger.error(f"Error al abrir PiP: {e}")
            QMessageBox.critical(self, "Error de PiP", f"Error al abrir la ventana PiP:\n{e}")

    def pip_controls_callback(self, action, pip_window):
        """Callback para manejar los controles de navegación de la ventana PiP."""
        try:
            if action == "prev":
                if self.current_index is None or self.current_index <= 0:
                    QMessageBox.information(pip_window, "Navegación", "Ya estás en el primer canal.")
                    return
                self.current_index -= 1
            elif action == "next":
                if self.current_index is None or self.current_index >= len(self.flat_channel_list) - 1:
                    QMessageBox.information(pip_window, "Navegación", "Ya estás en el último canal.")
                    return
                self.current_index += 1
            
            grupo, canal = self.flat_channel_list[self.current_index]
            self.current_channel_url = canal['url']
            
            pip_window.media_url = self.current_channel_url # Actualizar URL en PiP
            pip_window.current_index = self.current_index # Actualizar índice en PiP
            pip_window.play_media(self.current_channel_url) # Reproducir nuevo canal en PiP

            # Actualizar selección en el árbol de la ventana principal
            self._select_channel_in_tree(grupo, canal['name'])

        except Exception as e:
            logger.error(f"Error en pip_controls_callback: {e}")
            QMessageBox.critical(pip_window, "Error de Control PiP", f"Error en el control de PiP:\n{e}")

    def on_pip_closed(self, url, pos, vol):
        """Callback cuando la ventana PiP se cierra."""
        try:
            self.pip_window = None # Limpiar referencia
            if url and url == self.current_channel_url:
                # Reanudar reproducción en la ventana principal si era el mismo canal
                self.video_frame.play_media(url, pos)
                self.video_frame.player.audio_set_volume(vol)
                self.controls.volume_slider.setValue(vol)
                self.controls.play_btn.setIcon(QIcon(os.path.join(os.path.dirname(__file__), "icons", "pause.svg")))
        except Exception as e:
            logger.error(f"Error al cerrar PiP: {e}")
            QMessageBox.critical(self, "Error al Cerrar PiP", f"Error al cerrar la ventana PiP:\n{e}")

    def cast_to_chromecast(self):
        """Inicia el proceso de transmisión a Chromecast/Android TV."""
        if not PYCHROMECAST_AVAILABLE:
            QMessageBox.critical(self, "Error", "pychromecast o zeroconf no están instalados. La funcionalidad de Chromecast no está disponible.")
            return

        if not self.current_channel_url:
            QMessageBox.warning(self, "Advertencia", "Por favor, selecciona un canal para transmitir.")
            return
        
        # Mostrar el diálogo de selección de dispositivos
        dialog = DeviceDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected_devices = dialog.get_selected() # Obtiene objetos Chromecast conectados
            if not selected_devices:
                QMessageBox.warning(self, "Advertencia", "No seleccionaste ningún dispositivo para transmitir.")
                return
            
            # Detener la reproducción local si está activa
            self.video_frame.stop()

            # Iniciar la transmisión a cada dispositivo seleccionado
            for device_obj in selected_devices:
                self.cast_with_pychromecast(self.current_channel_url, device_obj)
            
            # Guardar los dispositivos seleccionados como "de confianza"
            trusted = load_trusted_devices()
            for device_obj in selected_devices:
                cast_info = device_obj.cast_info # Obtener la información del dispositivo
                device_data = {
                    'uuid': cast_info.uuid,
                    'friendly_name': cast_info.friendly_name,
                    'model_name': cast_info.model_name,
                    'host': cast_info.host,
                    'port': cast_info.port
                }
                # Añadir solo si no existe ya (por host y puerto)
                if not any(d.get('host') == device_data['host'] and d.get('port') == device_data['port'] for d in trusted):
                    trusted.append(device_data)
                    logger.info(f"Añadido a dispositivos de confianza: {device_data['friendly_name']}")
            save_trusted_devices(trusted)

    def cast_with_pychromecast(self, url, cast_device_obj):
        """Realiza la transmisión de la URL a un objeto Chromecast dado."""
        if not PYCHROMECAST_AVAILABLE:
            logger.error("pychromecast no está disponible para la transmisión.")
            return

        try:
            cast = cast_device_obj # Ya es un objeto Chromecast conectado
            logger.info(f"Iniciando transmisión a: {cast.cast_info.friendly_name} ({cast.cast_info.host}:{cast.cast_info.port})")
            
            mc = cast.media_controller
            
            # Intentar reproducir con diferentes formatos si es necesario
            try:
                logger.info(f"Intentando reproducir URL con 'video/mp4': {url}")
                mc.play_media(url, "video/mp4")
                mc.block_until_active(timeout=15) # Aumentar timeout para la activación
                mc.play()
            except Exception as media_err_mp4:
                logger.warning(f"Error con formato video/mp4 para {cast.cast_info.friendly_name}, intentando con 'application/x-mpegURL': {media_err_mp4}")
                try:
                    mc.play_media(url, "application/x-mpegURL") # HLS
                    mc.block_until_active(timeout=15)
                    mc.play()
                except Exception as media_err_hls:
                    logger.error(f"Error con formato application/x-mpegURL para {cast.cast_info.friendly_name}: {media_err_hls}")
                    QMessageBox.critical(self, "Error de Transmisión", f"No se pudo transmitir a {cast.cast_info.friendly_name}:\n{media_err_hls}\n\nIntenta con otro canal o verifica la compatibilidad del dispositivo.")
                    return
            
            QMessageBox.information(self, "Éxito", f"Transmisión iniciada en {cast.cast_info.friendly_name}.")
            
        except Exception as e:
            logger.error(f"Error general al transmitir con pychromecast a {cast_device_obj.cast_info.friendly_name}: {e}")
            QMessageBox.critical(self, "Error de Transmisión", f"Error al transmitir con pychromecast a {cast_device_obj.cast_info.friendly_name}:\n{e}")

    def closeEvent(self, event):
        """Maneja el evento de cierre de la aplicación principal."""
        try:
            # Detener hilos en ejecución
            if self.verif_thread and self.verif_thread.isRunning():
                self.verif_thread.stop_verification()
                self.verif_thread.wait(2000) # Esperar un poco
            
            # Cerrar ventana PiP si está abierta
            if self.pip_window:
                self.pip_window.close()
            
            # Detener y liberar el reproductor VLC principal
            if self.video_frame:
                self.video_frame.closeEvent(event) # Llama al closeEvent del VideoFrame
            
            # Liberar la instancia global de VLC
            VLCInstance.release()

            # Guardar configuración (último archivo, favoritos, etc.)
            self.config["favorites"] = list(self.favorites) # Si se implementan favoritos
            save_config(self.config)
            
            logger.info("Aplicación cerrada correctamente.")
            event.accept()
        except Exception as e:
            logger.error(f"Error al cerrar la aplicación: {e}")
            event.accept() # Permitir el cierre a pesar del error

# --- Ejecución de la aplicación ---
if __name__ == '__main__':
    # 1. Verificar módulos requeridos (solo informativo)
    check_required_modules()

    app = QApplication(sys.argv)
    app.setStyleSheet(load_stylesheet())

    # 2. Mostrar diálogo de bienvenida
    bienvenida = BienvenidaDialog()
    if not bienvenida.exec():
        sys.exit(0) # Salir si el usuario cierra el diálogo de bienvenida

    # 3. Configurar ruta de VLC
    config = load_config()
    vlc_path_from_config = config.get("vlc_path")

    # Intentar encontrar VLC automáticamente si no está en la configuración
    if not vlc_path_from_config:
        logger.info("Buscando VLC en rutas predeterminadas...")
        # Rutas comunes en Windows
        if sys.platform == "win32":
            default_paths = [
                r"C:\Program Files\VideoLAN\VLC",
                r"C:\Program Files (x86)\VideoLAN\VLC"
            ]
            for p in default_paths:
                if os.path.exists(p) and os.path.exists(os.path.join(p, "vlc.exe")):
                    vlc_path_from_config = p
                    logger.info(f"VLC encontrado automáticamente en: {vlc_path_from_config}")
                    break
        # Rutas comunes en Linux (ej. /usr/lib/vlc, /usr/local/lib/vlc)
        elif sys.platform.startswith("linux"):
            default_paths = [
                "/usr/lib/vlc",
                "/usr/local/lib/vlc",
                "/usr/lib64/vlc",
                "/usr/local/lib64/vlc",
                # Añadir rutas para sistemas basados en Debian/Ubuntu
                "/usr/lib/x86_64-linux-gnu/vlc",
                "/usr/lib/i386-linux-gnu/vlc"
            ]
            for p in default_paths:
                # Buscar libvlc.so o libvlc.so.5
                if os.path.exists(p) and (os.path.exists(os.path.join(p, "libvlc.so")) or os.path.exists(os.path.join(p, "libvlc.so.5"))):
                    vlc_path_from_config = p
                    logger.info(f"VLC encontrado automáticamente en: {vlc_path_from_config}")
                    break
        # macOS (generalmente no necesita PATH explícito si está en /Applications)
        elif sys.platform == "darwin":
            # VLC en macOS suele funcionar sin PATH explícito si está en /Applications
            # Pero si se necesita, se podría buscar en /Applications/VLC.app/Contents/MacOS/lib
            pass

    # Si aún no se encontró o la ruta guardada no existe, pedir al usuario
    if not vlc_path_from_config or not os.path.exists(vlc_path_from_config):
        vlc_dialog = VLCPathDialog(current_path=vlc_path_from_config)
        if vlc_dialog.exec():
            vlc_path_from_config = vlc_dialog.get_vlc_path()
            if not os.path.exists(vlc_path_from_config):
                QMessageBox.critical(None, "Ruta de VLC Inválida", "La ruta de VLC especificada no existe. La aplicación podría no funcionar correctamente.")
                logger.error(f"Ruta de VLC inválida proporcionada por el usuario: {vlc_path_from_config}")
                # No salir, pero la reproducción fallará
            else:
                config["vlc_path"] = vlc_path_from_config
                save_config(config)
        else:
            QMessageBox.warning(None, "Ruta de VLC No Configurada", "La ruta de VLC no fue configurada. La reproducción de video no funcionará.")
            logger.warning("Ruta de VLC no configurada por el usuario.")
            # No salir, pero la reproducción fallará

    VLCInstance.set_vlc_path(vlc_path_from_config)

    # 4. Verificar la inicialización de VLC (ahora con la ruta configurada)
    if not check_vlc_version():
        # Si check_vlc_version ya mostró un error crítico, no es necesario otro QMessageBox aquí.
        # La aplicación continuará, pero la funcionalidad de video estará rota.
        pass

    # 5. Iniciar la GUI principal
    window = M3UGUI()
    window.show()
    sys.exit(app.exec())
