# Building `AmbienZ.exe` (Windows)

Create a standalone Windows executable so AmbienZ can run without a local Python installation.

## Requirements

- **Windows 10 / 11**
- **Python 3.10+** (install from [python.org](https://www.python.org/) and check **Add Python to PATH**)

## Required Project Files

Ensure these files are in the same folder:

- `AmbienZ.py`
- `AmbienZ.spec`
- `build_AmbienZ.bat`
- `Movie.ico`

---

## Option 1 — One-Click Build (Recommended)

1. Double-click **`build_AmbienZ.bat`** (or run it from a terminal).
2. The script will verify Python, install any missing build/runtime dependencies (`pyinstaller`, `PySide6`, `opencv-python-headless`, `numpy`, `mss`, `soundcard`), and package the app.
3. Wait 1–3 minutes for PyInstaller to finish. The executable will be created at:

   ```text
   dist\AmbienZ.exe
   ```

4. Copy `dist\AmbienZ.exe` anywhere you like. On first run, `ambienz_config.json` is automatically created in the same folder as the `.exe`.

---

## Option 2 — Manual Build

Open a terminal in the project root and run:

```bash
pip install pyinstaller PySide6 opencv-python-headless numpy mss soundcard
python -m PyInstaller AmbienZ.spec --clean --noconfirm
```

---

## Troubleshooting

| Problem | Fix |
| :--- | :--- |
| `python` not found | Re-install Python and enable **Add Python to PATH** |
| App crashes on launch | Run `dist\AmbienZ.exe` from Command Prompt or PowerShell to inspect the traceback |
| Antivirus flags `AmbienZ.exe` | Common false positive for PyInstaller one-file executables; add an exclusion if needed |
| Slow startup (2–4 seconds) | Normal for single-file PyInstaller bundles while unpacking into a temporary directory |
