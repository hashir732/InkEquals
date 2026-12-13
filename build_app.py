"""Package InkEquals as a Windows app: dist\\InkEquals\\InkEquals.exe

    python build_app.py

Needs the models first (python download_models.py) and PyInstaller
(pip install pyinstaller). The result is a self-contained folder - Python,
the libraries, the OCR models and a config.json - that runs fully offline and
can be copied to another Windows PC as-is. Run InkEquals.exe to start it.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist" / "InkEquals"
BUILD = ROOT / "build"

#: Model files the app needs. TexTeller's plain decoder is left out when the
#: faster cached decoder exists (the app prefers it; saves ~220 MB).
MODEL_FILES = {
    "texteller": ["encoder_model.onnx", "decoder_model_merged.onnx", "tokenizer.json",
                  "config.json", "generation_config.json"],
    "pix2text-mfr": ["encoder_model.onnx", "decoder_model.onnx", "tokenizer.json",
                     "preprocessor_config.json", "generation_config.json", "config.json"],
}


def make_icon(path: Path) -> None:
    """The green '=' tray badge as a multi-size .ico."""
    sys.path.insert(0, str(ROOT))
    from tray import make_icon_image
    make_icon_image(True, 256).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])


def check_models() -> None:
    missing = []
    for name, files in MODEL_FILES.items():
        folder = ROOT / "models" / name
        wanted = list(files)
        if name == "texteller" and not (folder / "decoder_model_merged.onnx").is_file():
            wanted[wanted.index("decoder_model_merged.onnx")] = "decoder_model.onnx"
        missing += [str(folder / f) for f in wanted if not (folder / f).is_file()]
    if missing:
        sys.exit("Models missing - run: python download_models.py\n  " + "\n  ".join(missing))


def generate_uia_wrappers() -> None:
    """comtypes writes its UI Automation wrappers on first use; make them now
    so they are bundled (the packaged app cannot generate them reliably)."""
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")


def run_pyinstaller(icon: Path) -> None:
    args = [
        sys.executable, "-m", "PyInstaller", str(ROOT / "main.py"),
        "--name", "InkEquals",
        "--windowed",                      # no console window
        "--onedir",                        # a folder: starts fast, unlike --onefile with 500 MB of models
        "--icon", str(icon),
        "--noconfirm", "--clean",
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(BUILD),
        "--specpath", str(BUILD),
        # loaded dynamically, so PyInstaller cannot see them by itself
        "--hidden-import", "pynput.keyboard._win32",
        "--hidden-import", "pynput.mouse._win32",
        "--hidden-import", "pystray._win32",
        "--collect-submodules", "antlr4",                  # sympy's LaTeX parser runtime
        "--collect-submodules", "sympy.parsing.latex",
        "--collect-all", "winotify",
        "--collect-submodules", "comtypes.gen",            # generated UI Automation wrappers
        "--hidden-import", "onenote_tools",                # imported lazily by inserter
        "--hidden-import", "pen_raw",                      # imported lazily by detector
        # development-only packages that must not end up in the app
        "--exclude-module", "pytest",
        "--exclude-module", "vulture",
        "--exclude-module", "matplotlib",
        "--exclude-module", "IPython",
    ]
    subprocess.run(args, check=True, cwd=ROOT)


def copy_payload() -> None:
    for name, files in MODEL_FILES.items():
        source, target = ROOT / "models" / name, DIST / "models" / name
        target.mkdir(parents=True, exist_ok=True)
        for file in files:
            if name == "texteller" and file == "decoder_model_merged.onnx" and not (source / file).is_file():
                file = "decoder_model.onnx"  # no fast decoder: ship the plain one
            shutil.copy2(source / file, target / file)
    shutil.copy2(ROOT / "config.example.json", DIST / "config.example.json")
    if not (DIST / "config.json").exists():
        shutil.copy2(ROOT / "config.example.json", DIST / "config.json")
    shutil.copy2(ROOT / "README.md", DIST / "README.md")
    shutil.copy2(ROOT / "LICENSE", DIST / "LICENSE.txt")


def folder_size(path: Path) -> float:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / 2**20


def main() -> int:
    check_models()
    BUILD.mkdir(exist_ok=True)
    icon = BUILD / "inkequals.ico"
    make_icon(icon)
    generate_uia_wrappers()
    run_pyinstaller(icon)
    copy_payload()
    print(f"\nBuilt {DIST / 'InkEquals.exe'}  ({folder_size(DIST):.0f} MB in total)")
    print("Check it:  dist\\InkEquals\\InkEquals.exe --self-test   (result in dist\\InkEquals\\inkequals.log)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
