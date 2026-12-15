<div align="center">

# 💡 AmbienZ

### Real-Time Screen & Music Sync for WiZ Smart Bulbs

**A sleek desktop application that captures your screen colors and system audio in real time and syncs them to WiZ smart bulbs over your local network — no cloud, no account, minimal latency.**

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/GUI-PySide6-41cd52?style=flat-square&logo=qt&logoColor=white)](https://doc.qt.io/qtforpython/)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey?style=flat-square)]()

[Features](#-features) · [Demo](#-demo) · [Requirements](#-requirements) · [Installation](#-installation) · [Usage](#-usage) · [Building an EXE](#-building-an-executable) · [Configuration](#-configuration) · [Troubleshooting](#-troubleshooting)

</div>

---

## 📸 Demo

<div align="center">
  <img src="images/AmbienZ_UI.png" width="680" alt="AmbienZ Desktop UI">
</div>

---

## ✨ Features

| Feature | Description |
| :--- | :--- |
| 🎨 **4 Screen Extraction Modes** | **Dominant**, **Vibrant**, **Average**, and **Edge Weighted** color extraction |
| 🎵 **Music & Hybrid Sync** | Real-time **System Audio** (loopback), **Microphone**, and **Hybrid (Screen + Music)** modes with **Spectrum**, **Beat Pulse**, and **Frequency Hue** |
| 🧩 **Per-Bulb Zones & Scaling** | Assign each bulb a screen zone (`Full`, `Left`, `Right`, `Top`, `Bottom`, `Center`), custom label, and individual brightness scale |
| 🔍 **Auto-Discovery & Flash** | Scan your local network to discover WiZ bulbs automatically and flash any bulb to identify it |
| ✂️ **Custom Region Capture** | Capture a full monitor, ignore the taskbar, or drag-select a custom screen region |
| 🎛️ **Built-in & Custom Presets** | Includes **Movie**, **Gaming**, **Ambient**, **Vivid**, and **Music Party** presets, plus save/delete custom presets |
| 🌊 **Color Science & Smoothing** | Linear-RGB gamma correction, saturation boost, native white mode for low-saturation scenes, and temporal smoothing |
| ⚡ **Dynamic Brightness & Blackout** | Automatically scales brightness to scene luminance/audio energy and turns bulbs off during black screens or silence |
| 🔔 **System Tray & Auto-Start** | Minimize to the system tray, start minimized, and auto-start sync on launch |
| 💾 **Persistent Config** | Automatically saves and restores all settings via `ambienz_config.json` |

---

## 📋 Requirements

- **Python** 3.10 or higher
- **WiZ smart bulb(s)** connected to your local Wi-Fi network
- **Windows 10/11** (primary, full system-audio loopback support), macOS, or Linux

---

## 🚀 Installation

### 1. Clone the repository

```bash
git clone https://github.com/ishendrarai/AmbienZ.git
cd AmbienZ
```

### 2. Install dependencies

```bash
pip install PySide6 mss opencv-python numpy soundcard
```

> **Note:** `soundcard` enables **Music (System Audio)**, **Music (Microphone)**, and **Hybrid** modes. Screen sync works even if `soundcard` is omitted.

### 3. Run

```bash
python AmbienZ.py
```

---

## 🖱️ Usage

### Quick Start

1. **Add or Scan for Bulbs** — Click **Scan** to auto-discover WiZ bulbs on your LAN, or enter a bulb IP (e.g. `192.168.0.100`), optional label, zone, and brightness scale, then click **+ Add**. Use **Flash** to verify which physical bulb corresponds to an entry.
2. **Choose Sync Source** — Select **Screen**, **Music (System Audio)**, **Music (Microphone)**, or **Hybrid (Screen + Music)**.
3. **Select Monitor / Region or Audio Device** — Pick your display (and optionally drag-select a **Region**) or choose an audio input/loopback device.
4. **Pick a Preset or Tune Controls** — Start with **Movie**, **Gaming**, **Ambient**, **Vivid**, or **Music Party**, or fine-tune FPS, brightness, saturation, smoothing, gamma, and thresholds.
5. **Click ▶ START SYNC** — Your bulbs will begin syncing immediately.

### Controls Overview

| Control | Description |
| :--- | :--- |
| **Bulbs List** | Manage bulb IPs, optional labels, screen zones (`Full`, `Left`, `Right`, `Top`, `Bottom`, `Center`), and per-bulb brightness scale (`10–100%`) |
| **Sync Source** | Switch between `Screen`, `Music (System Audio)`, `Music (Microphone)`, and `Hybrid (Screen + Music)` |
| **Monitor & Region** | Select capture display or click **Region** to drag-select a custom capture area (`×` clears) |
| **Audio Device** | Select loopback/microphone device for music and hybrid modes |
| **Preset** | Apply built-in presets or save (`+`) / delete (`−`) your own custom presets |
| **FPS** | Target update rate (`10–60` FPS) |
| **Max / Min Brightness** | Clamp bulb dimming range (`10–100%`) |
| **Saturation** | Color saturation multiplier (`1.0–3.0×`) |
| **Smoothing** | Temporal smoothing factor (`0.00–0.99`) to reduce flicker |
| **Gamma** | Perceptual gamma correction exponent (`0.8–2.2`) |
| **Dark Threshold** | Luminance floor (`0–60`) below which pixels are treated as dark |
| **Zone Border** | Border width percentage (`15–50%`) used for edge zones (`Left`, `Right`, `Top`, `Bottom`) |
| **Music Sensitivity** | Audio reactivity gain (`0.5–3.0×`) |
| **Screen / Music Mode** | Choose `Dominant`, `Vibrant`, `Average`, or `Edge Weighted` for screen; `Spectrum`, `Beat Pulse`, or `Frequency Hue` for music |
| **Behavior Toggles** | `Dynamic Brightness`, `Off on Black/Silence`, `Off on Stop/Exit`, `Native White (Low Sat)`, `Ignore Taskbar`, `Auto-Start Sync`, `Start Minimized` |

---

## 📦 Building an Executable

Want a standalone Windows `AmbienZ.exe` that runs without Python installed? See **[README_build.md](README_build.md)** for one-click and manual PyInstaller build instructions.

---

## ⚙️ Configuration

Settings are automatically saved to `ambienz_config.json` alongside `AmbienZ.py` (or next to `AmbienZ.exe`) when closing the app, and loaded on startup.

| Key | Description |
| :--- | :--- |
| `bulbs` | List of bulb objects (`ip`, `zone`, optional `name`, and `scale`) |
| `sync_source` | Active sync source (`Screen`, `Music (System Audio)`, `Music (Microphone)`, `Hybrid (Screen + Music)`) |
| `mode` | Screen extraction mode (`Dominant`, `Vibrant`, `Average`, `Edge Weighted`) |
| `music_mode` | Music reactive mode (`Spectrum`, `Beat Pulse`, `Frequency Hue`) |
| `music_sensitivity` | Audio sensitivity slider value (`5–30`, divided by `10`) |
| `fps` | Target capture/sync rate (`10–60`) |
| `brightness` / `min_brightness` | Max and min bulb brightness (`10–100`) |
| `saturation` | Saturation slider value (`10–30`, divided by `10`) |
| `smoothness` | Smoothing slider value (`0–99`, divided by `100`) |
| `gamma` | Gamma slider value (`8–22`, divided by `10`) |
| `dark_threshold` | Dark pixel threshold (`0–60`) |
| `zone_border_pct` | Edge-zone border width percentage (`15–50`) |
| `monitor_idx` | Display index to capture (`1` = primary) |
| `custom_region` | Saved custom screen capture region (`{left, top, width, height}` or `null`) |
| `audio_device_id` | Selected audio input/loopback device ID (`null` = default) |
| `preset` | Active preset name |
| `user_presets` | Dictionary of user-saved custom presets |
| `dynamic_brightness`, `blackout_off`, `off_on_stop`, `native_white`, `ignore_taskbar`, `auto_start`, `start_minimized` | Behavior and startup toggle flags |

---

## 🧠 How It Works

```text
Screen Frame (mss) / System Audio (soundcard)
      │
      ▼
Zone Slicing & Downscale  (per-bulb zones or custom region)
      │
      ▼
Color / Audio Analysis    (Histogram Dominant/Vibrant, Average, Edge Weighted, or FFT Beat/Spectrum)
      │
      ▼
Linear RGB Pipeline       (sRGB → linear, gamma correction, saturation boost)
      │
      ▼
Exponential Smoothing     (blends current frame with previous + frame-skip threshold)
      │
      ▼
UDP → WiZ Bulb(s)         (setPilot JSON over port 38899 on local LAN)
```

---

## 🔔 System Tray

Minimizing or closing to tray keeps AmbienZ running silently in the background.

- **Double-click** the tray icon to restore the window
- **Right-click** for quick actions (*Show Settings*, *Quit AmbienZ*)

---

## 🛠️ Troubleshooting

| Problem | Solution |
| :--- | :--- |
| Bulb not responding | Confirm the bulb and PC are on the same Wi-Fi/LAN subnet and UDP port `38899` isn't blocked |
| Don't know bulb IP | Click **Scan** in the app, check the WiZ mobile app (*Device → Settings → Device Info*), or run `arp -a` |
| Music sync unavailable | Install `soundcard` (`pip install soundcard`) and verify a playback/loopback device is selected |
| High CPU usage | Switch to **Average** mode or lower the **FPS** slider |
| Colors look washed out | Increase **Saturation** (try `1.8×–2.5×`) or disable **Native White (Low Sat)** |
| Too much flickering | Increase **Smoothing** toward `0.75–0.90` |
| Laggy response | Lower **Smoothing** to `0.15–0.35` or increase **FPS** |

---

## 🤝 Contributing

Contributions are welcome!

1. Fork the repository
2. Create a feature branch: `git checkout -b feature/your-feature-name`
3. Make your changes and test them
4. Commit: `git commit -m "Add your feature"`
5. Push: `git push origin feature/your-feature-name`
6. Open a Pull Request

---

## 📄 License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.

---

## 🙏 Acknowledgements

- [pywizlight](https://github.com/sbidy/pywizlight) — WiZ UDP protocol reference
- [mss](https://github.com/BoboTiG/python-mss) — Fast cross-platform screen capture
- [OpenCV](https://opencv.org/) — Image processing
- [PySide6 / Qt](https://doc.qt.io/qtforpython/) — GUI framework
- [soundcard](https://github.com/bastibe/SoundCard) — Cross-platform audio loopback and capture
