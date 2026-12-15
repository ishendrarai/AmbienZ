import colorsys
import ipaddress
import json
import os
import socket
import sys
import threading
import time

import cv2
import mss
import numpy as np

try:
    import soundcard as sc
except ImportError:
    sc = None
from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QThread, Signal, Slot
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)


def get_app_dir() -> str:
    """Return the directory where writable config files should live."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_resource_path(filename: str) -> str:
    """Resolve bundled read-only assets for both source and PyInstaller runs."""
    base = getattr(sys, "_MEIPASS", get_app_dir())
    return os.path.join(base, filename)


CONFIG_FILE = os.path.join(get_app_dir(), "ambienz_config.json")
BULB_PORT = 38899
CHANGE_THRESHOLD = 5.0  # min Euclidean RGB distance to trigger a UDP send
ZONES = ("Full", "Left", "Right", "Top", "Bottom", "Center")
SYNC_SOURCES = (
    "Screen",
    "Music (System Audio)",
    "Music (Microphone)",
    "Hybrid (Screen + Music)",
)
MUSIC_MODES = ("Spectrum", "Beat Pulse", "Frequency Hue")

PRESETS = {
    "Movie": {
        "sync_source": "Screen",
        "fps": 30,
        "brightness": 90,
        "min_brightness": 10,
        "saturation": 15,
        "smoothness": 75,
        "gamma": 11,
        "dark_threshold": 20,
        "mode": "Dominant",
        "music_mode": "Spectrum",
        "music_sensitivity": 14,
        "dynamic_brightness": True,
    },
    "Gaming": {
        "sync_source": "Screen",
        "fps": 60,
        "brightness": 100,
        "min_brightness": 15,
        "saturation": 18,
        "smoothness": 30,
        "gamma": 10,
        "dark_threshold": 15,
        "mode": "Edge Weighted",
        "music_mode": "Spectrum",
        "music_sensitivity": 15,
        "dynamic_brightness": False,
    },
    "Ambient": {
        "sync_source": "Screen",
        "fps": 20,
        "brightness": 70,
        "min_brightness": 10,
        "saturation": 13,
        "smoothness": 90,
        "gamma": 12,
        "dark_threshold": 20,
        "mode": "Average",
        "music_mode": "Frequency Hue",
        "music_sensitivity": 12,
        "dynamic_brightness": True,
    },
    "Vivid": {
        "sync_source": "Screen",
        "fps": 45,
        "brightness": 100,
        "min_brightness": 15,
        "saturation": 25,
        "smoothness": 50,
        "gamma": 9,
        "dark_threshold": 15,
        "mode": "Dominant",
        "music_mode": "Spectrum",
        "music_sensitivity": 16,
        "dynamic_brightness": False,
    },
    "Music Party": {
        "sync_source": "Music (System Audio)",
        "fps": 45,
        "brightness": 100,
        "min_brightness": 15,
        "saturation": 20,
        "smoothness": 35,
        "gamma": 10,
        "dark_threshold": 15,
        "mode": "Dominant",
        "music_mode": "Beat Pulse",
        "music_sensitivity": 16,
        "dynamic_brightness": True,
    },
}


# ---------------------------------------------------------------------------
# COLOR SCIENCE & ZONE UTILS
# ---------------------------------------------------------------------------
def to_linear(image: np.ndarray) -> np.ndarray:
    return np.power(np.clip(image / 255.0, 1e-6, 1.0), 2.2)


def to_srgb(linear_color: np.ndarray) -> np.ndarray:
    return np.power(np.clip(linear_color, 0.0, 1.0), 1.0 / 2.2) * 255.0


def slice_zone(img: np.ndarray, zone: str, border_pct: float = 0.25) -> np.ndarray:
    """Return the sub-region of an RGB image corresponding to a named zone."""
    h, w = img.shape[:2]
    if h < 4 or w < 4:
        return img
    bw = max(1, int(w * border_pct))
    bh = max(1, int(h * border_pct))
    if zone == "Left":
        return img[:, :bw]
    if zone == "Right":
        return img[:, w - bw :]
    if zone == "Top":
        return img[:bh, :]
    if zone == "Bottom":
        return img[h - bh :, :]
    if zone == "Center":
        return img[h // 4 : (3 * h) // 4, w // 4 : (3 * w) // 4]
    return img


def histogram_dominant(
    img: np.ndarray, dark_threshold: int = 20, vibrant: bool = False
) -> np.ndarray:
    """
    Quantise pixels into 8x8x8 colour bins weighted by chroma/saturation and
    blend the top bins (within 45% of peak) to avoid bin-flipping.
    """
    pixels = img.reshape(-1, 3).astype(np.float32)

    brightness = pixels.mean(axis=1)
    pixels = pixels[brightness > dark_threshold]
    if len(pixels) < 50:
        return np.array([0.0, 0.0, 0.0], dtype=np.float32)

    # Weight vivid pixels higher than dull gray/beige backgrounds
    chroma = pixels.max(axis=1) - pixels.min(axis=1)
    if vibrant:
        weights = 0.1 + np.square(chroma / 255.0) * 16.0
    else:
        weights = 1.0 + (chroma / 255.0) * 6.0

    p_int = pixels.astype(np.uint16)
    flat_idx = (p_int[:, 0] >> 5) * 64 + (p_int[:, 1] >> 5) * 8 + (p_int[:, 2] >> 5)
    hist = np.bincount(flat_idx, weights=weights, minlength=512)

    # Top-K blending (up to 3 bins within 45% of the top bin weight)
    top_indices = np.argsort(hist)[-3:][::-1]
    top_weight = hist[top_indices[0]]
    if top_weight <= 0:
        return np.array([0.0, 0.0, 0.0], dtype=np.float32)

    blended = np.zeros(3, dtype=np.float32)
    total_w = 0.0
    for idx in top_indices:
        w_bin = float(hist[idx])
        if w_bin < top_weight * 0.45:
            break
        mask = flat_idx == idx
        if not np.any(mask):
            continue
        bin_w = weights[mask]
        bin_mean = np.average(pixels[mask], axis=0, weights=bin_w)
        blended += bin_mean * w_bin
        total_w += w_bin

    return (blended / total_w).astype(np.float32) if total_w > 0 else np.array([0.0, 0.0, 0.0], dtype=np.float32)


def is_valid_ipv4(ip: str) -> bool:
    """Return True if `ip` is a valid IPv4 address string."""
    try:
        ipaddress.IPv4Address(ip)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# BULB DISCOVERY WORKER  (QThread)
# ---------------------------------------------------------------------------
class BulbDiscoveryWorker(QThread):
    """Discovers WiZ bulbs on UDP 38899 via broadcast + unicast /24 subnet sweep."""

    finished_signal = Signal(list)  # list of {"ip": str, "name": str}

    def run(self):
        found = {}
        local_ips = []
        try:
            for ai in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = ai[4][0]
                if not ip.startswith("127.") and ip not in local_ips:
                    local_ips.append(ip)
        except Exception:
            pass
        if not local_ips:
            local_ips = ["0.0.0.0"]

        sockets = []
        cfg_probe = json.dumps({"method": "getSystemConfig", "params": {}}).encode()
        pilot_probe = json.dumps({"method": "getPilot", "params": {}}).encode()

        for local_ip in local_ips:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                if hasattr(socket, "SIO_UDP_CONNRESET"):
                    sock.ioctl(socket.SIO_UDP_CONNRESET, False)
                sock.settimeout(0.15)
                sock.bind((local_ip, 0))
            except Exception:
                sock.close()
                continue

            parts = local_ip.split(".")
            targets = ["255.255.255.255"]
            if len(parts) == 4 and local_ip != "0.0.0.0":
                prefix = ".".join(parts[:3])
                targets.append(f"{prefix}.255")
                # Unicast /24 sweep handles routers that block UDP broadcast
                for host in range(1, 255):
                    ip_target = f"{prefix}.{host}"
                    if ip_target != local_ip:
                        targets.append(ip_target)

            for target in targets:
                try:
                    sock.sendto(cfg_probe, (target, BULB_PORT))
                except Exception:
                    pass
            # Also send getPilot to broadcast in case a bulb ignores getSystemConfig
            try:
                sock.sendto(pilot_probe, ("255.255.255.255", BULB_PORT))
            except Exception:
                pass

            sockets.append(sock)

        deadline = time.monotonic() + 1.6
        try:
            while time.monotonic() < deadline and sockets:
                for sock in sockets:
                    try:
                        data, addr = sock.recvfrom(2048)
                    except (socket.timeout, ConnectionResetError, OSError):
                        continue
                    ip = addr[0]
                    if ip in found:
                        continue
                    name = "WiZ Bulb"
                    try:
                        msg = json.loads(data.decode("utf-8", errors="ignore"))
                        res = msg.get("result", {})
                        module = res.get("moduleName") or ""
                        mac = res.get("mac") or ""
                        if module and mac:
                            name = f"{module} ({mac[-4:]})"
                        elif module:
                            name = module
                        elif mac:
                            name = f"WiZ ({mac[-4:]})"
                    except Exception:
                        pass
                    found[ip] = {"ip": ip, "name": name}
        finally:
            for sock in sockets:
                try:
                    sock.close()
                except Exception:
                    pass

        self.finished_signal.emit(sorted(found.values(), key=lambda b: b["ip"]))


# ---------------------------------------------------------------------------
# REGION SELECTOR OVERLAY
# ---------------------------------------------------------------------------
class RegionSelectorOverlay(QWidget):
    """Translucent fullscreen overlay to drag-select a custom capture rectangle."""

    region_selected = Signal(dict)  # {"left": int, "top": int, "width": int, "height": int}

    def __init__(self, monitor_rect: dict):
        super().__init__()
        self._mon = monitor_rect
        self._origin = QPoint()
        self._current = QPoint()
        self._dragging = False
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(
            monitor_rect["left"],
            monitor_rect["top"],
            monitor_rect["width"],
            monitor_rect["height"],
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.position().toPoint()
            self._current = self._origin
            self._dragging = True
            self.update()
        elif event.button() == Qt.MouseButton.RightButton:
            self.close()

    def mouseMoveEvent(self, event):
        if self._dragging:
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            rect = QRect(self._origin, self._current).normalized()
            if rect.width() >= 40 and rect.height() >= 40:
                self.region_selected.emit(
                    {
                        "left": int(self._mon["left"] + rect.x()),
                        "top": int(self._mon["top"] + rect.y()),
                        "width": int(rect.width()),
                        "height": int(rect.height()),
                    }
                )
            self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 110))
        if self._dragging:
            rect = QRect(self._origin, self._current).normalized()
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.fillRect(rect, Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setPen(QPen(QColor("#0078d4"), 2))
            painter.drawRect(rect)


# ---------------------------------------------------------------------------
# AUDIO CAPTURE & FFT ANALYZER  (QThread)
# ---------------------------------------------------------------------------
def list_audio_devices(use_loopback: bool = True) -> list:
    """Return list of {"id": str|None, "name": str} for available audio devices."""
    devices = [{"id": None, "name": "Default"}]
    if sc is None:
        return devices
    try:
        items = sc.all_speakers() if use_loopback else sc.all_microphones(include_loopback=False)
        for d in items:
            devices.append({"id": str(d.id), "name": d.name})
    except Exception:
        pass
    return devices


class AudioCaptureThread(QThread):
    """Captures WASAPI loopback or microphone audio with stereo + spectral flux."""

    error_signal = Signal(str)

    SAMPLE_RATE = 44100
    BLOCK_SIZE = 1024

    def __init__(self, use_loopback: bool = True, device_id=None):
        super().__init__()
        self.use_loopback = use_loopback
        self.device_id = device_id
        self.running = False
        self._lock = threading.Lock()
        self._window = np.hanning(self.BLOCK_SIZE).astype(np.float32)
        freqs = np.fft.rfftfreq(self.BLOCK_SIZE, 1.0 / self.SAMPLE_RATE)
        self._bass_mask = (freqs >= 20) & (freqs < 160)
        self._mid_mask = (freqs >= 160) & (freqs < 2000)
        self._high_mask = (freqs >= 2000) & (freqs <= 12000)
        self._flux_mask = (freqs >= 30) & (freqs <= 180)
        self._centroid_freqs = freqs[(freqs >= 60) & (freqs <= 6000)]
        self._centroid_mask = (freqs >= 60) & (freqs <= 6000)

        self._agc_peak = 0.05
        self._lr_agc = 0.05
        self._prev_bass_mag = None
        self._flux_avg = 0.05
        self._last_beat_t = 0.0
        self._beat_pulse = 0.0
        self._beat_count = 0
        self._features = {
            "bass": 0.0,
            "mid": 0.0,
            "high": 0.0,
            "energy": 0.0,
            "left_energy": 0.0,
            "right_energy": 0.0,
            "centroid": 0.0,
            "beat_pulse": 0.0,
            "beat_count": 0,
            "silent": True,
        }

    def get_features(self) -> dict:
        with self._lock:
            return dict(self._features)

    def _get_capture_device(self):
        if sc is None:
            raise RuntimeError("soundcard package is not installed")
        if self.use_loopback:
            if self.device_id:
                return sc.get_microphone(id=str(self.device_id), include_loopback=True)
            spk = sc.default_speaker()
            if spk is None:
                raise RuntimeError("No default speaker found for loopback")
            return sc.get_microphone(id=str(spk.id), include_loopback=True)
        if self.device_id:
            return sc.get_microphone(id=str(self.device_id), include_loopback=False)
        mic = sc.default_microphone()
        if mic is None:
            raise RuntimeError("No default microphone found")
        return mic

    def run(self):
        self.running = True
        while self.running:
            try:
                device = self._get_capture_device()
                with device.recorder(
                    samplerate=self.SAMPLE_RATE, channels=2, blocksize=self.BLOCK_SIZE
                ) as rec:
                    while self.running:
                        data = rec.record(numframes=self.BLOCK_SIZE)
                        if data is None or len(data) < self.BLOCK_SIZE:
                            continue

                        if data.ndim > 1 and data.shape[1] >= 2:
                            left_rms = float(np.sqrt(np.mean(data[: self.BLOCK_SIZE, 0] ** 2)))
                            right_rms = float(np.sqrt(np.mean(data[: self.BLOCK_SIZE, 1] ** 2)))
                            mono = data[: self.BLOCK_SIZE, :2].mean(axis=1)
                        else:
                            mono = data[: self.BLOCK_SIZE] if data.ndim == 1 else data[: self.BLOCK_SIZE, 0]
                            left_rms = right_rms = float(np.sqrt(np.mean(mono ** 2)))

                        self._lr_agc = max(left_rms, right_rms, self._lr_agc * 0.992, 0.008)
                        left_energy = float(np.clip(left_rms / self._lr_agc, 0.0, 1.0))
                        right_energy = float(np.clip(right_rms / self._lr_agc, 0.0, 1.0))

                        mag = np.abs(np.fft.rfft(mono * self._window))
                        bass_raw = float(np.sqrt(np.mean(mag[self._bass_mask] ** 2)))
                        mid_raw = float(np.sqrt(np.mean(mag[self._mid_mask] ** 2)))
                        high_raw = float(np.sqrt(np.mean(mag[self._high_mask] ** 2)))
                        total_raw = max(bass_raw, mid_raw, high_raw)

                        # Adaptive Auto-Gain Control (fast attack, slow release)
                        self._agc_peak = max(total_raw, self._agc_peak * 0.992, 0.02)
                        bass = float(np.clip(bass_raw / self._agc_peak, 0.0, 1.0))
                        mid = float(np.clip(mid_raw / self._agc_peak, 0.0, 1.0))
                        high = float(np.clip(high_raw / self._agc_peak, 0.0, 1.0))
                        energy = float(np.clip((0.5 * bass + 0.35 * mid + 0.15 * high), 0.0, 1.0))

                        # Half-wave rectified spectral flux beat detection (30-180 Hz)
                        flux_mag = mag[self._flux_mask]
                        if self._prev_bass_mag is None:
                            flux = 0.0
                        else:
                            flux = float(np.sum(np.maximum(0.0, flux_mag - self._prev_bass_mag)))
                        self._prev_bass_mag = flux_mag

                        now = time.monotonic()
                        self._flux_avg = self._flux_avg * 0.88 + flux * 0.12
                        if (
                            flux > self._flux_avg * 1.6
                            and flux > 0.08
                            and (now - self._last_beat_t) > 0.14
                        ):
                            self._last_beat_t = now
                            self._beat_pulse = 1.0
                            self._beat_count += 1
                        else:
                            self._beat_pulse *= 0.84

                        # Spectral centroid normalized to [0, 1]
                        c_mag = mag[self._centroid_mask]
                        c_sum = float(np.sum(c_mag))
                        if c_sum > 1e-6:
                            centroid_hz = float(np.sum(self._centroid_freqs * c_mag) / c_sum)
                            centroid = float(np.clip((centroid_hz - 100.0) / 4000.0, 0.0, 1.0))
                        else:
                            centroid = 0.0

                        silent = bool(total_raw < 0.008)
                        with self._lock:
                            self._features = {
                                "bass": bass,
                                "mid": mid,
                                "high": high,
                                "energy": energy,
                                "left_energy": left_energy,
                                "right_energy": right_energy,
                                "centroid": centroid,
                                "beat_pulse": float(self._beat_pulse),
                                "beat_count": self._beat_count,
                                "silent": silent,
                            }
            except Exception as exc:
                self.error_signal.emit(f"Audio reconnect: {exc}")
                # Wait briefly before attempting device re-acquisition
                for _ in range(10):
                    if not self.running:
                        return
                    time.sleep(0.1)


# ---------------------------------------------------------------------------
# SYNC WORKER  (QThread)
# ---------------------------------------------------------------------------
class SyncWorker(QThread):
    preview_signal = Signal(dict)  # {"rgb": (r,g,b), "ms": float, "fps": float, "skipped": bool}
    error_signal = Signal(str)

    def __init__(self):
        super().__init__()
        self.running = False
        self._params_lock = threading.Lock()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.params = {
            "bulbs": [{"ip": "192.168.0.100", "zone": "Full"}],
            "sync_source": "Screen",
            "music_mode": "Spectrum",
            "music_sensitivity": 1.4,
            "fps": 40,
            "saturation": 1.4,
            "smoothness": 0.6,
            "brightness": 100,
            "min_brightness": 10,
            "dynamic_brightness": False,
            "blackout_off": False,
            "native_white": True,
            "ignore_taskbar": False,
            "zone_border_pct": 0.25,
            "custom_region": None,
            "audio_device_id": None,
            "mode": "Dominant",
            "dark_threshold": 20,
            "monitor_idx": 1,
            "gamma": 1.0,
        }
        self._zone_prev_rgb = {}
        self._zone_prev_sent = {}
        self._zone_in_white = {}
        self._bulb_blackout = {}
        self._edge_mask_cache = {}
        self._crop_bounds = None
        self._audio_thread = None
        self._beat_hue = 0.0
        self._last_beat_seen = 0

    def update_params(self, new_params: dict):
        with self._params_lock:
            self.params.update(new_params)

    def _snapshot_params(self) -> dict:
        with self._params_lock:
            snap = dict(self.params)
            snap["bulbs"] = [dict(b) for b in self.params.get("bulbs", [])]
            return snap

    def reset_state(self):
        self._zone_prev_rgb.clear()
        self._zone_prev_sent.clear()
        self._zone_in_white.clear()
        self._bulb_blackout.clear()
        self._crop_bounds = None

    def crop_black_bars(self, img: np.ndarray, dark_threshold: int) -> np.ndarray:
        """Scan inward from outer edges to crop letterbox/pillarbox bars with hysteresis."""
        h, w = img.shape[:2]
        if h < 20 or w < 20:
            return img

        gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
        row_mean = gray.mean(axis=1)
        col_mean = gray.mean(axis=0)
        bar_thresh = max(4.0, float(dark_threshold) * 0.75)

        non_dark_rows = np.where(row_mean > bar_thresh)[0]
        non_dark_cols = np.where(col_mean > bar_thresh)[0]
        if len(non_dark_rows) == 0 or len(non_dark_cols) == 0:
            return img

        top, bottom = int(non_dark_rows[0]), int(non_dark_rows[-1]) + 1
        left, right = int(non_dark_cols[0]), int(non_dark_cols[-1]) + 1

        # Enforce minimum 50% bounds so dark scenes never collapse the crop box
        if (bottom - top) < int(h * 0.5) or (right - left) < int(w * 0.5):
            return img

        # Hysteresis: smooth bounds & only snap when edge changes by >= 3 px
        if self._crop_bounds is None:
            self._crop_bounds = [top, bottom, left, right]
        else:
            prev_t, prev_b, prev_l, prev_r = self._crop_bounds
            self._crop_bounds = [
                top if abs(top - prev_t) >= 3 else prev_t,
                bottom if abs(bottom - prev_b) >= 3 else prev_b,
                left if abs(left - prev_l) >= 3 else prev_l,
                right if abs(right - prev_r) >= 3 else prev_r,
            ]
        t, b, l, r = self._crop_bounds
        return img[t:b, l:r]

    def _extract_edge_weighted(self, img: np.ndarray) -> np.ndarray:
        h, w = img.shape[:2]
        mask = self._edge_mask_cache.get((h, w))
        if mask is None:
            mask = np.ones((h, w), dtype=np.float32)
            cv2.rectangle(
                mask,
                (int(w * 0.2), int(h * 0.2)),
                (int(w * 0.8), int(h * 0.8)),
                0.2,
                -1,
            )
            self._edge_mask_cache[(h, w)] = mask
        return np.average(img, axis=(0, 1), weights=mask)

    def _ensure_audio_thread(self, sync_source: str, device_id=None):
        needs_audio = sync_source != "Screen"
        use_loopback = sync_source != "Music (Microphone)"
        if not needs_audio:
            self._stop_audio_thread()
            return
        if (
            self._audio_thread is not None
            and self._audio_thread.isRunning()
            and self._audio_thread.use_loopback == use_loopback
            and self._audio_thread.device_id == device_id
        ):
            return
        self._stop_audio_thread()
        self._audio_thread = AudioCaptureThread(use_loopback=use_loopback, device_id=device_id)
        self._audio_thread.error_signal.connect(self.error_signal.emit)
        self._audio_thread.start()

    def _stop_audio_thread(self):
        if self._audio_thread is not None:
            self._audio_thread.running = False
            if self._audio_thread.isRunning():
                self._audio_thread.wait(1000)
            self._audio_thread = None

    def _apply_color_pipeline(self, rgb: np.ndarray, zone: str, cfg: dict, smooth_override=None):
        # Hue-preserving saturation boost in HSV space before linear gamma/smoothing
        sat_mult = float(cfg.get("saturation", 1.0))
        if sat_mult != 1.0:
            r_n, g_n, b_n = (float(np.clip(v / 255.0, 0.0, 1.0)) for v in rgb)
            h_f, s_f, v_f = colorsys.rgb_to_hsv(r_n, g_n, b_n)
            s_f = min(1.0, s_f * sat_mult)
            r_n, g_n, b_n = colorsys.hsv_to_rgb(h_f, s_f, v_f)
            rgb = np.array([r_n * 255.0, g_n * 255.0, b_n * 255.0], dtype=np.float32)

        lin_rgb = to_linear(rgb)
        gamma = float(cfg.get("gamma", 1.0))
        if gamma != 1.0:
            lin_rgb = np.power(np.clip(lin_rgb, 1e-9, 1.0), gamma)
        lin_rgb = np.clip(lin_rgb, 0.0, 1.0)

        smooth = cfg["smoothness"] if smooth_override is None else smooth_override
        prev = self._zone_prev_rgb.get(zone)
        if prev is None:
            smoothed = lin_rgb
        else:
            smoothed = prev * smooth + lin_rgb * (1.0 - smooth)
        self._zone_prev_rgb[zone] = smoothed
        return to_srgb(smoothed).astype(int)

    def _process_zone_color(self, zone_img: np.ndarray, zone: str, cfg: dict):
        mode = cfg["mode"]
        dark_thresh = cfg["dark_threshold"]
        if mode == "Dominant":
            rgb = histogram_dominant(zone_img, dark_thresh, vibrant=False)
        elif mode == "Vibrant":
            rgb = histogram_dominant(zone_img, dark_thresh, vibrant=True)
        elif mode == "Edge Weighted":
            rgb = self._extract_edge_weighted(zone_img)
        else:
            rgb = np.mean(zone_img, axis=(0, 1))

        # Perceived luminance on extracted color (0..255)
        luma = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        is_blackout = bool(luma <= max(2.0, dark_thresh * 0.5))
        final_rgb = self._apply_color_pipeline(rgb, zone, cfg)

        if cfg.get("dynamic_brightness"):
            min_b = int(cfg.get("min_brightness", 10))
            max_b = int(cfg.get("brightness", 100))
            dimming = int(min_b + (max_b - min_b) * np.clip(luma / 255.0, 0.0, 1.0))
        else:
            dimming = int(cfg.get("brightness", 100))

        return final_rgb, max(10, min(100, dimming)), is_blackout

    def _process_music_zone(self, features: dict, zone: str, cfg: dict):
        sens = float(cfg.get("music_sensitivity", 1.4))
        bass = float(np.clip(features["bass"] * sens, 0.0, 1.0))
        mid = float(np.clip(features["mid"] * sens, 0.0, 1.0))
        high = float(np.clip(features["high"] * sens, 0.0, 1.0))
        energy = float(np.clip(features["energy"] * sens, 0.0, 1.0))
        beat_pulse = float(features.get("beat_pulse", 0.0))
        music_mode = cfg.get("music_mode", "Spectrum")

        if features.get("silent", True):
            rgb = np.array([0.0, 0.0, 0.0], dtype=np.float32)
            energy_lvl = 0.0
        elif music_mode == "Beat Pulse":
            if features["beat_count"] != self._last_beat_seen:
                self._last_beat_seen = features["beat_count"]
                self._beat_hue = (self._beat_hue + 0.17) % 1.0
            zone_offset = 0.33 if zone in ("Right", "Top") else (0.15 if zone == "Center" else 0.0)
            hue = (self._beat_hue + zone_offset) % 1.0
            val = float(np.clip(0.25 + 0.75 * max(energy, beat_pulse), 0.0, 1.0))
            r_f, g_f, b_f = colorsys.hsv_to_rgb(hue, 1.0, val)
            rgb = np.array([r_f * 255.0, g_f * 255.0, b_f * 255.0], dtype=np.float32)
            energy_lvl = max(energy, beat_pulse)
        elif music_mode == "Frequency Hue":
            zone_shift = 0.12 if zone in ("Right", "Top") else (-0.08 if zone in ("Left", "Bottom") else 0.0)
            hue = float(np.clip(features["centroid"] * 0.82 + zone_shift, 0.0, 0.95))
            val = float(np.clip(0.2 + 0.8 * energy, 0.0, 1.0))
            r_f, g_f, b_f = colorsys.hsv_to_rgb(hue, 1.0, val)
            rgb = np.array([r_f * 255.0, g_f * 255.0, b_f * 255.0], dtype=np.float32)
            energy_lvl = energy
        else:
            # Spectrum mode: Bass->Red, Mid->Green, High->Blue with stereo/zone separation
            if zone in ("Left", "Bottom"):
                r_f, g_f, b_f = bass, mid * 0.45, high * 0.2
            elif zone in ("Right", "Top"):
                r_f, g_f, b_f = bass * 0.2, mid * 0.8, high
            else:
                r_f, g_f, b_f = bass, mid, high
            rgb = np.array([r_f * 255.0, g_f * 255.0, b_f * 255.0], dtype=np.float32)
            energy_lvl = energy

        # Stereo L/R modulation for Left/Right zones
        if zone == "Left" and "left_energy" in features:
            stereo_gain = 0.45 + 0.55 * float(np.clip(features["left_energy"] * sens, 0.0, 1.0))
            rgb = rgb * stereo_gain
            energy_lvl = float(np.clip(features["left_energy"] * sens, 0.0, 1.0))
        elif zone == "Right" and "right_energy" in features:
            stereo_gain = 0.45 + 0.55 * float(np.clip(features["right_energy"] * sens, 0.0, 1.0))
            rgb = rgb * stereo_gain
            energy_lvl = float(np.clip(features["right_energy"] * sens, 0.0, 1.0))

        # Asymmetric attack/decay: fast attack on beats, user smoothness on decay
        prev = self._zone_prev_rgb.get(zone)
        cur_luma = float(np.mean(rgb))
        prev_luma = float(np.mean(to_srgb(prev))) if prev is not None else 0.0
        smooth_override = min(cfg["smoothness"], 0.25) if cur_luma > prev_luma else cfg["smoothness"]

        final_rgb = self._apply_color_pipeline(rgb, zone, cfg, smooth_override=smooth_override)

        if cfg.get("dynamic_brightness"):
            min_b = int(cfg.get("min_brightness", 10))
            max_b = int(cfg.get("brightness", 100))
            dimming = int(min_b + (max_b - min_b) * np.clip(max(energy_lvl, beat_pulse * 0.8), 0.0, 1.0))
        else:
            dimming = int(cfg.get("brightness", 100))

        return final_rgb, max(10, min(100, dimming)), bool(features.get("silent", True))

    def _send_udp(self, ip: str, payload: bytes):
        if not ip:
            return
        try:
            self.sock.sendto(payload, (ip, BULB_PORT))
        except Exception:
            pass

    def turn_off_bulbs(self, ips: list):
        payload = json.dumps({"method": "setState", "params": {"state": False}}).encode()
        for ip in ips:
            self._send_udp(ip, payload)

    def flash_bulb(self, ip: str):
        """Flash a single bulb briefly in a background thread to identify it."""
        if not ip:
            return

        def _flash():
            bright = json.dumps(
                {"method": "setPilot", "params": {"r": 0, "g": 220, "b": 255, "dimming": 100}}
            ).encode()
            dim = json.dumps(
                {"method": "setPilot", "params": {"r": 255, "g": 180, "b": 80, "dimming": 30}}
            ).encode()
            for payload in (bright, dim, bright):
                self._send_udp(ip, payload)
                time.sleep(0.25)

        threading.Thread(target=_flash, daemon=True).start()

    def run(self):
        self.running = True
        self.reset_state()
        last_loop_t = time.perf_counter()

        try:
            with mss.mss() as sct:
                while self.running:
                    t0 = time.perf_counter()
                    cfg = self._snapshot_params()
                    sync_source = cfg.get("sync_source", "Screen")
                    self._ensure_audio_thread(sync_source, cfg.get("audio_device_id"))

                    bulbs = cfg.get("bulbs", [])
                    active_zones = {b.get("zone", "Full") for b in bulbs} or {"Full"}
                    zone_outputs = {}

                    if sync_source in ("Music (System Audio)", "Music (Microphone)"):
                        features = (
                            self._audio_thread.get_features()
                            if self._audio_thread is not None
                            else {"bass": 0.0, "mid": 0.0, "high": 0.0, "energy": 0.0, "centroid": 0.0, "beat_pulse": 0.0, "beat_count": 0, "silent": True}
                        )
                        for zone in active_zones:
                            zone_outputs[zone] = self._process_music_zone(features, zone, cfg)
                    else:
                        custom_region = cfg.get("custom_region")
                        if custom_region and custom_region.get("width", 0) >= 20 and custom_region.get("height", 0) >= 20:
                            capture_rect = custom_region
                        else:
                            m_idx = cfg.get("monitor_idx", 1)
                            if m_idx >= len(sct.monitors):
                                m_idx = 1
                            capture_rect = sct.monitors[m_idx]

                        # Resize BGRA first before converting to RGB for a major speedup
                        raw = np.asarray(sct.grab(capture_rect))
                        small_bgra = cv2.resize(raw, (160, 90), interpolation=cv2.INTER_AREA)
                        img_small = cv2.cvtColor(small_bgra, cv2.COLOR_BGRA2RGB)
                        if cfg.get("ignore_taskbar") and not custom_region:
                            trim_h = max(1, int(img_small.shape[0] * 0.05))
                            img_small = img_small[:-trim_h, :]
                        img_small = self.crop_black_bars(img_small, cfg["dark_threshold"])

                        border_pct = float(cfg.get("zone_border_pct", 0.25))
                        for zone in active_zones:
                            z_img = slice_zone(img_small, zone, border_pct=border_pct)
                            zone_outputs[zone] = self._process_zone_color(z_img, zone, cfg)

                        # Hybrid mode: keep screen colors, modulate brightness by music energy + beat
                        if sync_source == "Hybrid (Screen + Music)" and self._audio_thread is not None:
                            features = self._audio_thread.get_features()
                            sens = float(cfg.get("music_sensitivity", 1.4))
                            music_lvl = float(
                                np.clip(max(features["energy"] * sens, features["beat_pulse"] * 0.9), 0.0, 1.0)
                            )
                            min_b = int(cfg.get("min_brightness", 10))
                            max_b = int(cfg.get("brightness", 100))
                            mod_dim = max(10, min(100, int(min_b + (max_b - min_b) * music_lvl)))
                            for zone, (rgb_out, _dim, is_blk) in zone_outputs.items():
                                zone_outputs[zone] = (rgb_out, mod_dim, is_blk)

                    any_sent = False
                    blackout_off = bool(cfg.get("blackout_off", False))
                    use_native_white = bool(cfg.get("native_white", False)) and sync_source in (
                        "Screen",
                        "Hybrid (Screen + Music)",
                    )

                    for zone, (final_rgb, dimming, is_blackout) in zone_outputs.items():
                        r, g, b = (int(np.clip(v, 0, 255)) for v in final_rgb)
                        temp_k = None
                        if use_native_white and not is_blackout:
                            _, s_hsv, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                            in_white = self._zone_in_white.get(zone, False)
                            # Hysteresis: enter white at s < 0.12, exit back to RGB at s > 0.18
                            in_white = (s_hsv <= 0.18) if in_white else (s_hsv < 0.12)
                            self._zone_in_white[zone] = in_white
                            if in_white:
                                warmth = float(np.clip((b - r) / 60.0, -1.0, 1.0))
                                temp_k = int(4500 + warmth * 1800)  # 2700K..6300K
                        else:
                            self._zone_in_white[zone] = False

                        prev_sent = self._zone_prev_sent.get(zone)
                        changed = (
                            prev_sent is None
                            or np.linalg.norm(final_rgb - prev_sent[0]) > CHANGE_THRESHOLD
                            or abs(dimming - prev_sent[1]) >= 3
                            or temp_k != prev_sent[2]
                        )

                        zone_bulbs = [b_cfg for b_cfg in bulbs if b_cfg.get("zone", "Full") == zone]
                        if blackout_off and is_blackout:
                            off_payload = json.dumps(
                                {"method": "setState", "params": {"state": False}}
                            ).encode()
                            for b_cfg in zone_bulbs:
                                ip = b_cfg["ip"]
                                if not self._bulb_blackout.get(ip, False):
                                    self._send_udp(ip, off_payload)
                                    self._bulb_blackout[ip] = True
                                    any_sent = True
                        elif changed or any(self._bulb_blackout.get(b_cfg["ip"], False) for b_cfg in zone_bulbs):
                            for b_cfg in zone_bulbs:
                                ip = b_cfg["ip"]
                                scale = float(b_cfg.get("scale", 100)) / 100.0
                                b_dim = max(10, min(100, int(dimming * scale)))
                                if temp_k is not None:
                                    pilot_params = {"temp": temp_k, "dimming": b_dim}
                                else:
                                    pilot_params = {"r": r, "g": g, "b": b, "dimming": b_dim}
                                pilot_payload = json.dumps(
                                    {"method": "setPilot", "params": pilot_params}
                                ).encode()
                                self._send_udp(ip, pilot_payload)
                                self._bulb_blackout[ip] = False
                            self._zone_prev_sent[zone] = (final_rgb.copy(), dimming, temp_k)
                            any_sent = True

                    # Preview uses Full zone if active, otherwise the first active zone
                    preview_zone = "Full" if "Full" in zone_outputs else next(iter(zone_outputs))
                    preview_rgb = zone_outputs[preview_zone][0]

                    proc_ms = (time.perf_counter() - t0) * 1000.0
                    now = time.perf_counter()
                    dt = now - last_loop_t
                    last_loop_t = now
                    actual_fps = (1.0 / dt) if dt > 0 else 0.0

                    self.preview_signal.emit(
                        {
                            "rgb": tuple(int(v) for v in preview_rgb),
                            "ms": proc_ms,
                            "fps": actual_fps,
                            "skipped": not any_sent,
                        }
                    )

                    wait = (1.0 / max(1, cfg["fps"])) - (time.perf_counter() - t0)
                    if wait > 0:
                        time.sleep(wait)
        finally:
            self._stop_audio_thread()

    def close_socket(self):
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# MAIN UI
# ---------------------------------------------------------------------------
class AmbienZUI(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AmbienZ")
        self.setMinimumSize(560, 620)
        self.resize(620, 720)
        self.worker = SyncWorker()
        self.discovery_worker = None
        self._current_status_state = None
        self._applying_preset = False
        self._user_presets = {}
        self._custom_region = None
        self._region_overlay = None

        central = QWidget()
        self.setCentralWidget(central)
        self._root_layout = QVBoxLayout(central)
        self._root_layout.setContentsMargins(20, 20, 20, 20)
        self._root_layout.setSpacing(10)

        self._setup_ui()
        self._setup_tray()
        self._load_config()

        self.worker.preview_signal.connect(self._update_ui)
        self.worker.error_signal.connect(self._on_worker_error)
        self.setStyleSheet(self._get_theme())

    # -----------------------------------------------------------------------
    # UI CONSTRUCTION
    # -----------------------------------------------------------------------
    def _setup_ui(self):
        # ---- Preview strip ----
        self.preview_frame = QFrame()
        self.preview_frame.setFixedHeight(68)
        self.preview_frame.setObjectName("preview")
        self._root_layout.addWidget(self.preview_frame)

        # ---- Status row ----
        status_row = QHBoxLayout()
        self.status_dot = QLabel("●")
        self.status_dot.setObjectName("dot_idle")
        self.status_dot.setFixedWidth(20)
        self.status_label = QLabel("Ready")
        self.bulb_count_label = QLabel("Bulbs: 0")
        self.fps_readout = QLabel("FPS: –")
        for w in (self.status_dot, self.status_label, self.bulb_count_label, self.fps_readout):
            status_row.addWidget(w)
        status_row.addStretch()
        self._root_layout.addLayout(status_row)

        # ---- Scrollable middle area (Bulbs + Settings) ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll_body = QWidget()
        body_layout = QVBoxLayout(scroll_body)
        body_layout.setContentsMargins(0, 0, 4, 0)
        body_layout.setSpacing(10)
        scroll.setWidget(scroll_body)
        self._root_layout.addWidget(scroll, 1)

        # ---- Bulbs group ----
        bulb_group = QGroupBox("Bulbs")
        bulb_layout = QVBoxLayout(bulb_group)
        bulb_layout.setSpacing(8)

        self.bulb_list = QListWidget()
        self.bulb_list.setMinimumHeight(76)
        self.bulb_list.setMaximumHeight(130)
        self.bulb_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.bulb_list.currentItemChanged.connect(self._on_bulb_selected)
        bulb_layout.addWidget(self.bulb_list)

        bulb_input_row = QHBoxLayout()
        self.bulb_input = QLineEdit()
        self.bulb_input.setPlaceholderText("192.168.x.x")
        self.bulb_input.setMinimumHeight(30)
        self.bulb_input.returnPressed.connect(self._add_bulb)

        self.bulb_name_input = QLineEdit()
        self.bulb_name_input.setPlaceholderText("Label (optional)")
        self.bulb_name_input.setMinimumHeight(30)
        self.bulb_name_input.editingFinished.connect(self._on_bulb_name_edited)

        self.zone_combo = QComboBox()
        self.zone_combo.addItems(ZONES)
        self.zone_combo.setMinimumHeight(30)
        self.zone_combo.setToolTip("Screen zone for new or selected bulb")
        self.zone_combo.currentTextChanged.connect(self._on_zone_changed)

        self.bulb_scale_spin = QSpinBox()
        self.bulb_scale_spin.setRange(50, 100)
        self.bulb_scale_spin.setSingleStep(10)
        self.bulb_scale_spin.setValue(100)
        self.bulb_scale_spin.setSuffix("%")
        self.bulb_scale_spin.setMinimumHeight(30)
        self.bulb_scale_spin.setToolTip("Per-bulb brightness multiplier")
        self.bulb_scale_spin.valueChanged.connect(self._on_bulb_scale_changed)

        for w in (self.bulb_input, self.bulb_name_input, self.zone_combo, self.bulb_scale_spin):
            bulb_input_row.addWidget(w)
        bulb_layout.addLayout(bulb_input_row)

        bulb_btn_row = QHBoxLayout()
        btn_add = QPushButton("+ Add")
        btn_add.setObjectName("smallBtn")
        btn_add.setMinimumHeight(30)
        btn_add.clicked.connect(self._add_bulb)

        btn_remove = QPushButton("− Remove")
        btn_remove.setObjectName("smallBtn")
        btn_remove.setMinimumHeight(30)
        btn_remove.clicked.connect(self._remove_bulb)

        self.btn_flash = QPushButton("Flash")
        self.btn_flash.setObjectName("smallBtn")
        self.btn_flash.setMinimumHeight(30)
        self.btn_flash.setToolTip("Briefly flash the selected bulb to identify it")
        self.btn_flash.clicked.connect(self._flash_selected_bulb)

        self.btn_scan = QPushButton("Scan")
        self.btn_scan.setObjectName("smallBtn")
        self.btn_scan.setMinimumHeight(30)
        self.btn_scan.setToolTip("Discover WiZ bulbs on your local network")
        self.btn_scan.clicked.connect(self._scan_bulbs)

        for w in (btn_add, btn_remove, self.btn_flash, self.btn_scan):
            bulb_btn_row.addWidget(w)
        bulb_layout.addLayout(bulb_btn_row)

        body_layout.addWidget(bulb_group)

        # ---- Settings group ----
        ctrl_group = QGroupBox("Settings")
        ctrl_layout = QVBoxLayout(ctrl_group)
        ctrl_layout.setSpacing(10)

        # Sync Source + Monitor + Preset row
        top_select_row = QHBoxLayout()
        top_select_row.setSpacing(10)

        src_box = QWidget()
        src_col = QVBoxLayout(src_box)
        src_col.setContentsMargins(0, 0, 0, 0)
        src_col.setSpacing(4)
        src_col.addWidget(QLabel("Sync Source:"))
        self.source_combo = QComboBox()
        self.source_combo.addItems(SYNC_SOURCES)
        self.source_combo.setMinimumHeight(30)
        self.source_combo.currentTextChanged.connect(self._on_source_changed)
        src_col.addWidget(self.source_combo)

        self.mon_box = QWidget()
        mon_col = QVBoxLayout(self.mon_box)
        mon_col.setContentsMargins(0, 0, 0, 0)
        mon_col.setSpacing(4)
        mon_col.addWidget(QLabel("Monitor & Region:"))
        mon_row = QHBoxLayout()
        mon_row.setSpacing(6)
        self.monitor_combo = QComboBox()
        self.monitor_combo.setMinimumHeight(30)
        with mss.mss() as sct:
            for i in range(1, len(sct.monitors)):
                m = sct.monitors[i]
                self.monitor_combo.addItem(f"Display {i} ({m['width']}×{m['height']})", i)
        self.monitor_combo.currentIndexChanged.connect(self._sync_params)

        self.btn_region = QPushButton("Region")
        self.btn_region.setObjectName("smallBtn")
        self.btn_region.setMinimumHeight(30)
        self.btn_region.setToolTip("Drag-select a custom screen region to capture")
        self.btn_region.clicked.connect(self._select_region)

        self.btn_clear_region = QPushButton("×")
        self.btn_clear_region.setObjectName("smallBtn")
        self.btn_clear_region.setMinimumHeight(30)
        self.btn_clear_region.setFixedWidth(30)
        self.btn_clear_region.setToolTip("Reset to full monitor")
        self.btn_clear_region.setVisible(False)
        self.btn_clear_region.clicked.connect(self._clear_region)

        mon_row.addWidget(self.monitor_combo, 1)
        mon_row.addWidget(self.btn_region)
        mon_row.addWidget(self.btn_clear_region)
        mon_col.addLayout(mon_row)

        self.audio_dev_box = QWidget()
        audio_dev_col = QVBoxLayout(self.audio_dev_box)
        audio_dev_col.setContentsMargins(0, 0, 0, 0)
        audio_dev_col.setSpacing(4)
        audio_dev_col.addWidget(QLabel("Audio Device:"))
        self.audio_dev_combo = QComboBox()
        self.audio_dev_combo.setMinimumHeight(30)
        self.audio_dev_combo.currentIndexChanged.connect(self._sync_params)
        audio_dev_col.addWidget(self.audio_dev_combo)

        preset_box = QWidget()
        preset_col = QVBoxLayout(preset_box)
        preset_col.setContentsMargins(0, 0, 0, 0)
        preset_col.setSpacing(4)
        preset_col.addWidget(QLabel("Preset:"))
        preset_row = QHBoxLayout()
        preset_row.setSpacing(4)
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(["Custom", *PRESETS.keys()])
        self.preset_combo.setMinimumHeight(30)
        self.preset_combo.currentTextChanged.connect(self._apply_preset)

        btn_save_preset = QPushButton("+")
        btn_save_preset.setObjectName("smallBtn")
        btn_save_preset.setMinimumHeight(30)
        btn_save_preset.setFixedWidth(30)
        btn_save_preset.setToolTip("Save current settings as a custom preset")
        btn_save_preset.clicked.connect(self._save_custom_preset)

        self.btn_del_preset = QPushButton("−")
        self.btn_del_preset.setObjectName("smallBtn")
        self.btn_del_preset.setMinimumHeight(30)
        self.btn_del_preset.setFixedWidth(30)
        self.btn_del_preset.setToolTip("Delete selected custom preset")
        self.btn_del_preset.setEnabled(False)
        self.btn_del_preset.clicked.connect(self._delete_custom_preset)

        preset_row.addWidget(self.preset_combo, 1)
        preset_row.addWidget(btn_save_preset)
        preset_row.addWidget(self.btn_del_preset)
        preset_col.addLayout(preset_row)

        top_select_row.addWidget(src_box, 2)
        top_select_row.addWidget(self.mon_box, 2)
        top_select_row.addWidget(self.audio_dev_box, 2)
        top_select_row.addWidget(preset_box, 2)
        ctrl_layout.addLayout(top_select_row)

        # Sliders in a 2-column adaptive grid
        slider_grid = QGridLayout()
        slider_grid.setHorizontalSpacing(16)
        slider_grid.setVerticalSpacing(6)
        slider_grid.setColumnStretch(0, 1)
        slider_grid.setColumnStretch(1, 1)

        self.fps_slider, _ = self._add_slider(slider_grid, 0, 0, "FPS", 10, 60, 40, divisor=1, suffix="")
        self.bright_slider, _ = self._add_slider(slider_grid, 0, 1, "Max Brightness", 10, 100, 100, divisor=1, suffix="%")
        self.sat_slider, _ = self._add_slider(slider_grid, 1, 0, "Saturation", 10, 30, 14, divisor=10, suffix="×")
        self.smooth_slider, _ = self._add_slider(slider_grid, 1, 1, "Smoothing", 0, 99, 60, divisor=100, suffix="")
        self.gamma_slider, _ = self._add_slider(slider_grid, 2, 0, "Gamma", 8, 22, 10, divisor=10, suffix="")
        self.dark_slider, self.dark_box = self._add_slider(slider_grid, 2, 1, "Dark Threshold", 0, 60, 20, divisor=1, suffix="")
        self.zone_border_slider, self.zone_border_box = self._add_slider(
            slider_grid, 3, 0, "Zone Border", 15, 50, 25, divisor=1, suffix="%"
        )
        self.min_bright_slider, self.min_bright_box = self._add_slider(
            slider_grid, 3, 1, "Min Brightness", 10, 100, 10, divisor=1, suffix="%"
        )
        self.music_sens_slider, self.music_sens_box = self._add_slider(
            slider_grid, 4, 0, "Music Sensitivity", 5, 30, 14, divisor=10, suffix="×"
        )
        ctrl_layout.addLayout(slider_grid)

        # Extraction mode + Music mode row
        mode_row = QHBoxLayout()
        mode_row.setSpacing(10)

        self.screen_mode_box = QWidget()
        screen_mode_col = QVBoxLayout(self.screen_mode_box)
        screen_mode_col.setContentsMargins(0, 0, 0, 0)
        screen_mode_col.setSpacing(4)
        screen_mode_col.addWidget(QLabel("Screen Mode:"))
        self.mode_combo = QComboBox()
        self.mode_combo.setMinimumHeight(30)
        self.mode_combo.addItems(["Dominant", "Vibrant", "Average", "Edge Weighted"])
        self.mode_combo.currentTextChanged.connect(self._on_manual_setting_changed)
        screen_mode_col.addWidget(self.mode_combo)

        self.music_mode_box = QWidget()
        music_mode_col = QVBoxLayout(self.music_mode_box)
        music_mode_col.setContentsMargins(0, 0, 0, 0)
        music_mode_col.setSpacing(4)
        music_mode_col.addWidget(QLabel("Music Mode:"))
        self.music_mode_combo = QComboBox()
        self.music_mode_combo.setMinimumHeight(30)
        self.music_mode_combo.addItems(MUSIC_MODES)
        self.music_mode_combo.currentTextChanged.connect(self._on_manual_setting_changed)
        music_mode_col.addWidget(self.music_mode_combo)

        mode_row.addWidget(self.screen_mode_box, 1)
        mode_row.addWidget(self.music_mode_box, 1)
        ctrl_layout.addLayout(mode_row)

        # Behavior checkboxes (2 clean rows)
        chk_row_1 = QHBoxLayout()
        self.dyn_bright_chk = QCheckBox("Dynamic Brightness")
        self.dyn_bright_chk.toggled.connect(self._on_dynamic_brightness_toggled)

        self.blackout_chk = QCheckBox("Off on Black/Silence")
        self.blackout_chk.toggled.connect(self._sync_params)

        self.off_on_stop_chk = QCheckBox("Off on Stop/Exit")
        self.off_on_stop_chk.toggled.connect(self._sync_params)

        for chk in (self.dyn_bright_chk, self.blackout_chk, self.off_on_stop_chk):
            chk_row_1.addWidget(chk)
        ctrl_layout.addLayout(chk_row_1)

        chk_row_2 = QHBoxLayout()
        self.native_white_chk = QCheckBox("Native White (Low Sat)")
        self.native_white_chk.setChecked(True)
        self.native_white_chk.toggled.connect(self._sync_params)

        self.ignore_taskbar_chk = QCheckBox("Ignore Taskbar")
        self.ignore_taskbar_chk.toggled.connect(self._sync_params)

        self.auto_start_chk = QCheckBox("Auto-Start Sync")
        self.start_min_chk = QCheckBox("Start Minimized")

        chk_row_2.addWidget(self.native_white_chk)
        chk_row_2.addWidget(self.ignore_taskbar_chk)
        chk_row_2.addWidget(self.auto_start_chk)
        chk_row_2.addWidget(self.start_min_chk)
        ctrl_layout.addLayout(chk_row_2)

        self._on_dynamic_brightness_toggled(False)
        self._update_source_controls("Screen")
        body_layout.addWidget(ctrl_group)
        body_layout.addStretch()

        # ---- Toggle button ----
        self.btn_toggle = QPushButton("▶  START SYNC")
        self.btn_toggle.setObjectName("startBtn")
        self.btn_toggle.setCheckable(True)
        self.btn_toggle.clicked.connect(self._toggle_engine)
        self._root_layout.addWidget(self.btn_toggle)

    # -----------------------------------------------------------------------
    # SLIDER HELPER
    # -----------------------------------------------------------------------
    def _add_slider(
        self, grid: QGridLayout, row: int, col: int,
        name: str, mn: int, mx: int, val: int, divisor: int = 1, suffix: str = ""
    ) -> tuple:
        """Create a labeled slider inside a compact widget for grid placement."""

        def fmt(v):
            return f"{v / divisor:.2g}{suffix}" if divisor != 1 else f"{v}{suffix}"

        box = QWidget()
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_layout.setSpacing(2)

        lbl = QLabel(f"{name}: {fmt(val)}")
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(mn, mx)
        slider.setValue(val)

        def on_change(v):
            lbl.setText(f"{name}: {fmt(v)}")
            self._on_manual_setting_changed()

        slider.valueChanged.connect(on_change)
        box_layout.addWidget(lbl)
        box_layout.addWidget(slider)
        grid.addWidget(box, row, col)
        return slider, box

    # -----------------------------------------------------------------------
    # PRESETS & SETTINGS HANDLERS
    # -----------------------------------------------------------------------
    def _on_dynamic_brightness_toggled(self, checked: bool):
        self.min_bright_slider.setEnabled(checked)
        self.min_bright_box.setVisible(checked)
        self._on_manual_setting_changed()

    def _on_manual_setting_changed(self):
        if not self._applying_preset and self.preset_combo.currentText() != "Custom":
            self.preset_combo.blockSignals(True)
            self.preset_combo.setCurrentText("Custom")
            self.preset_combo.blockSignals(False)
        self._sync_params()

    def _on_source_changed(self, source: str):
        self._update_source_controls(source)
        self._on_manual_setting_changed()

    def _update_source_controls(self, source: str):
        uses_screen = source in ("Screen", "Hybrid (Screen + Music)")
        pure_music = source in ("Music (System Audio)", "Music (Microphone)")
        uses_music = source != "Screen"

        self.mon_box.setVisible(uses_screen)
        self.screen_mode_box.setVisible(uses_screen)
        self.dark_box.setVisible(uses_screen)
        self.zone_border_box.setVisible(uses_screen)
        self.native_white_chk.setVisible(uses_screen)
        self.ignore_taskbar_chk.setVisible(uses_screen)

        self.audio_dev_box.setVisible(uses_music)
        if uses_music:
            self._refresh_audio_devices(use_loopback=(source != "Music (Microphone)"))
        self.music_mode_box.setVisible(pure_music)
        self.music_sens_box.setVisible(uses_music)

    def _refresh_audio_devices(self, use_loopback: bool):
        prev_id = self.audio_dev_combo.currentData()
        self.audio_dev_combo.blockSignals(True)
        self.audio_dev_combo.clear()
        for dev in list_audio_devices(use_loopback=use_loopback):
            self.audio_dev_combo.addItem(dev["name"], dev["id"])
        if prev_id is not None:
            idx = self.audio_dev_combo.findData(prev_id)
            if idx >= 0:
                self.audio_dev_combo.setCurrentIndex(idx)
        self.audio_dev_combo.blockSignals(False)

    def _select_region(self):
        m_idx = self.monitor_combo.currentData() or 1
        with mss.mss() as sct:
            if m_idx >= len(sct.monitors):
                m_idx = 1
            mon = dict(sct.monitors[m_idx])
        self._region_overlay = RegionSelectorOverlay(mon)
        self._region_overlay.region_selected.connect(self._on_region_selected)
        self._region_overlay.show()

    @Slot(dict)
    def _on_region_selected(self, rect: dict):
        self._custom_region = rect
        self.btn_region.setText(f"{rect['width']}×{rect['height']}")
        self.btn_clear_region.setVisible(True)
        self._sync_params()

    def _clear_region(self):
        self._custom_region = None
        self.btn_region.setText("Region")
        self.btn_clear_region.setVisible(False)
        self._sync_params()

    def _all_presets(self) -> dict:
        merged = dict(PRESETS)
        merged.update(self._user_presets)
        return merged

    def _refresh_preset_combo(self, select_name: str = None):
        current = select_name or self.preset_combo.currentText()
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItems(["Custom", *PRESETS.keys(), *self._user_presets.keys()])
        idx = self.preset_combo.findText(current)
        self.preset_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.preset_combo.blockSignals(False)
        self.btn_del_preset.setEnabled(self.preset_combo.currentText() in self._user_presets)

    def _save_custom_preset(self):
        name, ok = QInputDialog.getText(self, "Save Preset", "Preset name:")
        name = name.strip()
        if not ok or not name or name == "Custom" or name in PRESETS:
            return
        self._user_presets[name] = {
            "sync_source": self.source_combo.currentText(),
            "fps": self.fps_slider.value(),
            "brightness": self.bright_slider.value(),
            "min_brightness": self.min_bright_slider.value(),
            "saturation": self.sat_slider.value(),
            "smoothness": self.smooth_slider.value(),
            "gamma": self.gamma_slider.value(),
            "dark_threshold": self.dark_slider.value(),
            "zone_border_pct": self.zone_border_slider.value(),
            "mode": self.mode_combo.currentText(),
            "music_mode": self.music_mode_combo.currentText(),
            "music_sensitivity": self.music_sens_slider.value(),
            "dynamic_brightness": self.dyn_bright_chk.isChecked(),
        }
        self._refresh_preset_combo(select_name=name)

    def _delete_custom_preset(self):
        name = self.preset_combo.currentText()
        if name in self._user_presets:
            del self._user_presets[name]
            self._refresh_preset_combo(select_name="Custom")

    def _apply_preset(self, name: str):
        self.btn_del_preset.setEnabled(name in self._user_presets)
        preset = self._all_presets().get(name)
        if not preset:
            return
        self._applying_preset = True
        try:
            if preset.get("sync_source"):
                self.source_combo.setCurrentText(preset["sync_source"])
                self._update_source_controls(preset["sync_source"])
            self.fps_slider.setValue(preset["fps"])
            self.bright_slider.setValue(preset["brightness"])
            self.min_bright_slider.setValue(preset["min_brightness"])
            self.sat_slider.setValue(preset["saturation"])
            self.smooth_slider.setValue(preset["smoothness"])
            self.gamma_slider.setValue(preset["gamma"])
            self.dark_slider.setValue(preset["dark_threshold"])
            if preset.get("zone_border_pct") is not None:
                self.zone_border_slider.setValue(preset["zone_border_pct"])
            self.mode_combo.setCurrentText(preset["mode"])
            if preset.get("music_mode"):
                self.music_mode_combo.setCurrentText(preset["music_mode"])
            if preset.get("music_sensitivity") is not None:
                self.music_sens_slider.setValue(preset["music_sensitivity"])
            self.dyn_bright_chk.setChecked(preset["dynamic_brightness"])
        finally:
            self._applying_preset = False
        self._sync_params()

    # -----------------------------------------------------------------------
    # BULB LIST & DISCOVERY
    # -----------------------------------------------------------------------
    def _format_bulb_text(self, data: dict) -> str:
        ip = data["ip"]
        zone = data.get("zone", "Full")
        scale = int(data.get("scale", 100))
        name = (data.get("name") or "").strip()
        prefix = f"{name} ({ip})" if name else ip
        return f"{prefix}  [{zone} · {scale}%]"

    def _add_bulb_item(self, ip: str, zone: str = "Full", name: str = "", scale: int = 100):
        zone = zone if zone in ZONES else "Full"
        scale = max(50, min(100, int(scale)))
        data = {"ip": ip, "zone": zone, "name": name.strip(), "scale": scale}
        item = QListWidgetItem(self._format_bulb_text(data))
        item.setData(Qt.ItemDataRole.UserRole, data)
        self.bulb_list.addItem(item)

    def _add_bulb(self):
        ip = self.bulb_input.text().strip()
        if not ip:
            return
        if not is_valid_ipv4(ip):
            self._set_status("error", f"Invalid IPv4: {ip}")
            return
        if not self._bulb_exists(ip):
            self._add_bulb_item(
                ip,
                self.zone_combo.currentText(),
                self.bulb_name_input.text(),
                self.bulb_scale_spin.value(),
            )
            self.bulb_input.clear()
            self.bulb_name_input.clear()
            self._sync_params()
            if not self.worker.running:
                self._set_status("idle", f"Added {ip}")

    def _remove_bulb(self):
        row = self.bulb_list.currentRow()
        if row >= 0:
            self.bulb_list.takeItem(row)
            self._sync_params()

    def _on_bulb_selected(self, current: QListWidgetItem, _prev):
        if not current:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        self.zone_combo.blockSignals(True)
        self.zone_combo.setCurrentText(data.get("zone", "Full"))
        self.zone_combo.blockSignals(False)

        self.bulb_name_input.blockSignals(True)
        self.bulb_name_input.setText(data.get("name", ""))
        self.bulb_name_input.blockSignals(False)

        self.bulb_scale_spin.blockSignals(True)
        self.bulb_scale_spin.setValue(int(data.get("scale", 100)))
        self.bulb_scale_spin.blockSignals(False)

    def _on_zone_changed(self, zone: str):
        item = self.bulb_list.currentItem()
        if not item:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        if data.get("ip") and data.get("zone") != zone:
            data["zone"] = zone
            item.setData(Qt.ItemDataRole.UserRole, data)
            item.setText(self._format_bulb_text(data))
            self._sync_params()

    def _on_bulb_name_edited(self):
        item = self.bulb_list.currentItem()
        if not item:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        new_name = self.bulb_name_input.text().strip()
        if data.get("ip") and data.get("name", "") != new_name:
            data["name"] = new_name
            item.setData(Qt.ItemDataRole.UserRole, data)
            item.setText(self._format_bulb_text(data))
            self._sync_params()

    def _on_bulb_scale_changed(self, scale: int):
        item = self.bulb_list.currentItem()
        if not item:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        if data.get("ip") and data.get("scale", 100) != scale:
            data["scale"] = scale
            item.setData(Qt.ItemDataRole.UserRole, data)
            item.setText(self._format_bulb_text(data))
            self._sync_params()

    def _flash_selected_bulb(self):
        item = self.bulb_list.currentItem()
        if not item:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        ip = data.get("ip")
        if ip:
            self.worker.flash_bulb(ip)
            if not self.worker.running:
                self._set_status("idle", f"Flashing {ip}...")

    def _bulb_exists(self, ip: str) -> bool:
        for i in range(self.bulb_list.count()):
            data = self.bulb_list.item(i).data(Qt.ItemDataRole.UserRole) or {}
            if data.get("ip") == ip:
                return True
        return False

    def _get_bulbs(self) -> list:
        bulbs = []
        for i in range(self.bulb_list.count()):
            data = self.bulb_list.item(i).data(Qt.ItemDataRole.UserRole)
            if data and data.get("ip"):
                bulbs.append(
                    {
                        "ip": data["ip"],
                        "zone": data.get("zone", "Full"),
                        "name": data.get("name", ""),
                        "scale": int(data.get("scale", 100)),
                    }
                )
        return bulbs

    def _scan_bulbs(self):
        if self.discovery_worker and self.discovery_worker.isRunning():
            return
        self.btn_scan.setEnabled(False)
        self.btn_scan.setText("Scanning...")
        self.discovery_worker = BulbDiscoveryWorker()
        self.discovery_worker.finished_signal.connect(self._on_scan_finished)
        self.discovery_worker.start()

    @Slot(list)
    def _on_scan_finished(self, bulbs: list):
        self.btn_scan.setEnabled(True)
        self.btn_scan.setText("Scan")
        menu = QMenu(self)
        if not bulbs:
            if not self.worker.running:
                self._set_status("idle", "No WiZ bulbs found on LAN")
            empty_act = QAction("No WiZ bulbs found (check bulb power / Wi-Fi)", menu)
            empty_act.setEnabled(False)
            menu.addAction(empty_act)
            menu.exec(self.btn_scan.mapToGlobal(self.btn_scan.rect().bottomLeft()))
            return

        new_bulbs = [b for b in bulbs if not self._bulb_exists(b["ip"])]
        if len(new_bulbs) > 1:
            add_all = QAction(f"Add all ({len(new_bulbs)} new)", menu)
            add_all.triggered.connect(lambda: self._add_discovered_bulbs(new_bulbs))
            menu.addAction(add_all)
            menu.addSeparator()

        for b in bulbs:
            exists = self._bulb_exists(b["ip"])
            label = f"{b['ip']} — {b['name']}" + (" (added)" if exists else "")
            act = QAction(label, menu)
            act.setEnabled(not exists)
            act.triggered.connect(lambda _chk=False, ip=b["ip"]: self._add_discovered_bulbs([{"ip": ip}]))
            menu.addAction(act)

        menu.exec(self.btn_scan.mapToGlobal(self.btn_scan.rect().bottomLeft()))

    def _add_discovered_bulbs(self, bulbs: list):
        zone = self.zone_combo.currentText()
        for b in bulbs:
            if not self._bulb_exists(b["ip"]):
                self._add_bulb_item(b["ip"], zone)
        self._sync_params()

    # -----------------------------------------------------------------------
    # PARAMS SYNC
    # -----------------------------------------------------------------------
    def _sync_params(self):
        monitor_data = self.monitor_combo.currentData()
        bulbs = self._get_bulbs()
        min_b = min(self.min_bright_slider.value(), self.bright_slider.value())

        self.worker.update_params(
            {
                "bulbs": bulbs,
                "sync_source": self.source_combo.currentText(),
                "music_mode": self.music_mode_combo.currentText(),
                "music_sensitivity": self.music_sens_slider.value() / 10.0,
                "fps": self.fps_slider.value(),
                "brightness": self.bright_slider.value(),
                "min_brightness": min_b,
                "dynamic_brightness": self.dyn_bright_chk.isChecked(),
                "blackout_off": self.blackout_chk.isChecked(),
                "native_white": self.native_white_chk.isChecked(),
                "ignore_taskbar": self.ignore_taskbar_chk.isChecked(),
                "zone_border_pct": self.zone_border_slider.value() / 100.0,
                "custom_region": self._custom_region,
                "audio_device_id": self.audio_dev_combo.currentData(),
                "saturation": self.sat_slider.value() / 10.0,
                "smoothness": self.smooth_slider.value() / 100.0,
                "gamma": self.gamma_slider.value() / 10.0,
                "dark_threshold": self.dark_slider.value(),
                "mode": self.mode_combo.currentText(),
                "monitor_idx": monitor_data if monitor_data is not None else 1,
            }
        )
        self.bulb_count_label.setText(f"Bulbs: {len(bulbs)}")

    # -----------------------------------------------------------------------
    # ENGINE TOGGLE
    # -----------------------------------------------------------------------
    def _set_sync_active(self, active: bool):
        self.btn_toggle.blockSignals(True)
        self.btn_toggle.setChecked(active)
        self.btn_toggle.blockSignals(False)

        if active:
            if not self.worker.isRunning():
                self._sync_params()
                self.worker.start()
            self.btn_toggle.setText("■  STOP SYNC")
            self.tray_toggle_act.setText("Stop Sync")
            self._set_status("syncing")
        else:
            self.worker.running = False
            if self.worker.isRunning():
                self.worker.wait(2000)
            if self.off_on_stop_chk.isChecked():
                self.worker.turn_off_bulbs([b["ip"] for b in self._get_bulbs()])
            self.btn_toggle.setText("▶  START SYNC")
            self.tray_toggle_act.setText("Start Sync")
            self.fps_readout.setText("FPS: –")
            self._set_status("idle", "Stopped.")

    def _toggle_engine(self):
        self._set_sync_active(self.btn_toggle.isChecked())

    # -----------------------------------------------------------------------
    # STATUS INDICATOR
    # -----------------------------------------------------------------------
    def _set_status(self, state: str, msg: str = ""):
        state_cfg = {
            "idle": ("#aaaaaa", "Idle"),
            "syncing": ("#0078d4", "Syncing"),
            "error": ("#d83b01", "Error"),
        }
        color, label = state_cfg.get(state, ("#aaaaaa", state))
        if state != self._current_status_state:
            self._current_status_state = state
            self.status_dot.setStyleSheet(f"color: {color}; font-size: 18px;")
        if msg or state != "syncing":
            self.status_label.setText(msg if msg else label)

    # -----------------------------------------------------------------------
    # UI UPDATE SLOT
    # -----------------------------------------------------------------------
    @Slot(str)
    def _on_worker_error(self, msg: str):
        self._set_status("error", msg)

    @Slot(dict)
    def _update_ui(self, data):
        r, g, b = data["rgb"]
        self.preview_frame.setStyleSheet(
            f"background-color: rgb({r},{g},{b}); border-radius: 8px;"
        )
        self.fps_readout.setText(f"FPS: {data['fps']:.0f}")
        suffix = " (skip)" if data.get("skipped") else ""
        self.status_label.setText(f"RGB ({r}, {g}, {b})  |  {data['ms']:.1f} ms{suffix}")
        self._set_status("syncing")

    # -----------------------------------------------------------------------
    # CONFIG SAVE / LOAD
    # -----------------------------------------------------------------------
    def _load_config(self):
        if not os.path.exists(CONFIG_FILE):
            return
        try:
            with open(CONFIG_FILE) as f:
                cfg = json.load(f)

            # Bulbs (supports new "bulbs", legacy "bulb_ips", and legacy "bulb_ip")
            for entry in cfg.get("bulbs", []):
                if isinstance(entry, dict):
                    ip = entry.get("ip")
                    zone = entry.get("zone", "Full")
                    name = entry.get("name", "")
                    scale = entry.get("scale", 100)
                else:
                    ip, zone, name, scale = str(entry), "Full", "", 100
                if ip and not self._bulb_exists(ip):
                    self._add_bulb_item(ip, zone, name, scale)

            for ip in cfg.get("bulb_ips", []):
                if ip and not self._bulb_exists(ip):
                    self._add_bulb_item(ip, "Full")

            legacy_ip = cfg.get("bulb_ip")
            if legacy_ip and not self._bulb_exists(legacy_ip):
                self._add_bulb_item(legacy_ip, "Full")

            if isinstance(cfg.get("user_presets"), dict):
                self._user_presets = cfg["user_presets"]
                self._refresh_preset_combo()

            if isinstance(cfg.get("custom_region"), dict):
                self._on_region_selected(cfg["custom_region"])

            if cfg.get("monitor_idx") is not None:
                idx = self.monitor_combo.findData(cfg["monitor_idx"])
                if idx >= 0:
                    self.monitor_combo.setCurrentIndex(idx)

            def _set_val(key, slider):
                if cfg.get(key) is not None:
                    slider.setValue(cfg[key])

            _set_val("fps", self.fps_slider)
            _set_val("brightness", self.bright_slider)
            _set_val("min_brightness", self.min_bright_slider)
            _set_val("saturation", self.sat_slider)
            _set_val("smoothness", self.smooth_slider)
            _set_val("gamma", self.gamma_slider)
            _set_val("dark_threshold", self.dark_slider)
            _set_val("zone_border_pct", self.zone_border_slider)
            _set_val("music_sensitivity", self.music_sens_slider)

            if cfg.get("sync_source") and self.source_combo.findText(cfg["sync_source"]) >= 0:
                self.source_combo.setCurrentText(cfg["sync_source"])
                self._update_source_controls(cfg["sync_source"])

            if cfg.get("audio_device_id") is not None:
                idx = self.audio_dev_combo.findData(cfg["audio_device_id"])
                if idx >= 0:
                    self.audio_dev_combo.setCurrentIndex(idx)

            if cfg.get("mode"):
                self.mode_combo.setCurrentText(cfg["mode"])

            if cfg.get("music_mode") and self.music_mode_combo.findText(cfg["music_mode"]) >= 0:
                self.music_mode_combo.setCurrentText(cfg["music_mode"])

            self.dyn_bright_chk.setChecked(bool(cfg.get("dynamic_brightness", False)))
            self.blackout_chk.setChecked(bool(cfg.get("blackout_off", False)))
            self.off_on_stop_chk.setChecked(bool(cfg.get("off_on_stop", False)))
            self.native_white_chk.setChecked(bool(cfg.get("native_white", True)))
            self.ignore_taskbar_chk.setChecked(bool(cfg.get("ignore_taskbar", False)))
            self.auto_start_chk.setChecked(bool(cfg.get("auto_start", False)))
            self.start_min_chk.setChecked(bool(cfg.get("start_minimized", False)))

            preset_name = cfg.get("preset", "Custom")
            if self.preset_combo.findText(preset_name) >= 0:
                self.preset_combo.blockSignals(True)
                self.preset_combo.setCurrentText(preset_name)
                self.preset_combo.blockSignals(False)

            self._sync_params()
        except Exception as e:
            print(f"[Config] load error: {e}")

    def _save_config(self):
        cfg = {
            "bulbs": self._get_bulbs(),
            "fps": self.fps_slider.value(),
            "brightness": self.bright_slider.value(),
            "min_brightness": self.min_bright_slider.value(),
            "dynamic_brightness": self.dyn_bright_chk.isChecked(),
            "blackout_off": self.blackout_chk.isChecked(),
            "off_on_stop": self.off_on_stop_chk.isChecked(),
            "native_white": self.native_white_chk.isChecked(),
            "ignore_taskbar": self.ignore_taskbar_chk.isChecked(),
            "auto_start": self.auto_start_chk.isChecked(),
            "start_minimized": self.start_min_chk.isChecked(),
            "zone_border_pct": self.zone_border_slider.value(),
            "custom_region": self._custom_region,
            "audio_device_id": self.audio_dev_combo.currentData(),
            "user_presets": self._user_presets,
            "saturation": self.sat_slider.value(),
            "smoothness": self.smooth_slider.value(),
            "gamma": self.gamma_slider.value(),
            "dark_threshold": self.dark_slider.value(),
            "sync_source": self.source_combo.currentText(),
            "music_mode": self.music_mode_combo.currentText(),
            "music_sensitivity": self.music_sens_slider.value(),
            "mode": self.mode_combo.currentText(),
            "preset": self.preset_combo.currentText(),
            "monitor_idx": self.monitor_combo.currentData(),
        }
        try:
            with open(CONFIG_FILE, "w") as f:
                json.dump(cfg, f, indent=2)
        except Exception as e:
            print(f"[Config] save error: {e}")

    # -----------------------------------------------------------------------
    # SYSTEM TRAY
    # -----------------------------------------------------------------------
    def _setup_tray(self):
        self.tray_icon = QSystemTrayIcon(self)
        icon = QIcon(get_resource_path("Movie.ico"))
        if icon.isNull():
            icon = self.style().standardIcon(self.style().StandardPixmap.SP_ComputerIcon)
        self.tray_icon.setIcon(icon)

        tray_menu = QMenu()
        self.tray_toggle_act = QAction("Start Sync", self)
        self.tray_toggle_act.triggered.connect(
            lambda: self._set_sync_active(not self.btn_toggle.isChecked())
        )
        tray_menu.addAction(self.tray_toggle_act)

        preset_menu = tray_menu.addMenu("Presets")
        for p_name in PRESETS:
            act = QAction(p_name, preset_menu)
            act.triggered.connect(lambda _chk=False, name=p_name: self.preset_combo.setCurrentText(name))
            preset_menu.addAction(act)

        tray_menu.addSeparator()
        show_act = QAction("Show Settings", self)
        show_act.triggered.connect(self.showNormal)
        quit_act = QAction("Quit AmbienZ", self)
        quit_act.triggered.connect(QApplication.instance().quit)
        tray_menu.addAction(show_act)
        tray_menu.addAction(quit_act)

        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._tray_activated)
        self.tray_icon.show()

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.showNormal()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange:
            if self.windowState() & Qt.WindowState.WindowMinimized:
                event.ignore()
                self.hide()
                self.tray_icon.showMessage(
                    "AmbienZ",
                    "Running in the background.",
                    QSystemTrayIcon.MessageIcon.Information,
                    2000,
                )
                return
        super().changeEvent(event)

    def closeEvent(self, event):
        self._save_config()
        self.worker.running = False
        if self.worker.isRunning():
            self.worker.wait(2000)
        if self.off_on_stop_chk.isChecked():
            self.worker.turn_off_bulbs([b["ip"] for b in self._get_bulbs()])
        self.worker.close_socket()
        if self.discovery_worker and self.discovery_worker.isRunning():
            self.discovery_worker.wait(1000)
        event.accept()

    # -----------------------------------------------------------------------
    # STYLESHEET
    # -----------------------------------------------------------------------
    def _get_theme(self) -> str:
        return """
        QMainWindow, QWidget {
            background-color: #121212;
            font-family: 'Segoe UI', Arial, sans-serif;
        }
        QGroupBox {
            color: #e0e0e0;
            border: 1px solid #2a2a2a;
            margin-top: 14px;
            padding: 12px 10px 10px 10px;
            font-weight: bold;
            border-radius: 6px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 6px;
        }
        QLabel, QCheckBox {
            color: #c8c8c8;
            font-size: 12px;
        }
        QCheckBox::indicator {
            width: 14px;
            height: 14px;
            border: 1px solid #444;
            border-radius: 3px;
            background: #1e1e1e;
        }
        QCheckBox::indicator:checked {
            background: #0078d4;
            border-color: #0078d4;
        }
        QLabel#dot_idle { color: #888; font-size: 18px; }
        QLineEdit, QSpinBox {
            background: #1e1e1e;
            color: #ffffff;
            border: 1px solid #333;
            padding: 5px 8px;
            border-radius: 4px;
        }
        QLineEdit:focus, QSpinBox:focus { border: 1px solid #0078d4; }
        QComboBox {
            background: #1e1e1e;
            color: white;
            border: 1px solid #333;
            padding: 5px 8px;
            border-radius: 4px;
        }
        QComboBox:focus { border: 1px solid #0078d4; }
        QComboBox::drop-down {
            border-left: 1px solid #333;
            width: 22px;
        }
        QComboBox::down-arrow {
            width: 0;
            height: 0;
            border-left: 5px solid transparent;
            border-right: 5px solid transparent;
            border-top: 6px solid #aaaaaa;
        }
        QScrollArea { background: transparent; border: none; }
        QScrollBar:vertical {
            background: #121212;
            width: 8px;
        }
        QScrollBar::handle:vertical {
            background: #333;
            border-radius: 4px;
            min-height: 20px;
        }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
        QComboBox QAbstractItemView {
            background-color: #1e1e1e;
            color: white;
            selection-background-color: #0078d4;
        }
        QListWidget {
            background: #1e1e1e;
            color: #dddddd;
            border: 1px solid #333;
            border-radius: 4px;
            font-size: 12px;
        }
        QListWidget::item:selected { background: #0078d4; color: white; }
        QSlider::groove:horizontal {
            height: 4px;
            background: #3a3a3a;
            border-radius: 2px;
            margin: 8px 0;
        }
        QSlider::sub-page:horizontal {
            background: #0078d4;
            border-radius: 2px;
        }
        QSlider::add-page:horizontal {
            background: #3a3a3a;
            border-radius: 2px;
        }
        QSlider::handle:horizontal {
            background: #1e1e1e;
            border: 2px solid #0078d4;
            width: 12px;
            height: 12px;
            margin: -6px 0;
            border-radius: 7px;
        }
        #preview {
            border: 1px solid #2a2a2a;
            background-color: #000;
            border-radius: 8px;
        }
        #startBtn {
            background-color: #0078d4;
            color: white;
            padding: 11px;
            font-weight: bold;
            font-size: 13px;
            border-radius: 5px;
            border: none;
        }
        #startBtn:hover  { background-color: #1a8ae6; }
        #startBtn:checked { background-color: #d83b01; }
        #smallBtn {
            background-color: #1e1e1e;
            color: #cccccc;
            border: 1px solid #444;
            padding: 5px 10px;
            border-radius: 4px;
            font-size: 11px;
        }
        #smallBtn:hover { background-color: #2a2a2a; border-color: #0078d4; }
        #smallBtn:disabled { color: #555; }
        """


# ---------------------------------------------------------------------------
# ENTRY POINT
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    app = QApplication(sys.argv)

    icon = QIcon(get_resource_path("Movie.ico"))
    if not icon.isNull():
        app.setWindowIcon(icon)

    window = AmbienZUI()
    if not window.start_min_chk.isChecked():
        window.show()
    if window.auto_start_chk.isChecked():
        window._set_sync_active(True)
    sys.exit(app.exec())
