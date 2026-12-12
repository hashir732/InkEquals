"""Download the free offline math-OCR models InkEquals can use.

    python download_models.py              # both models + the fast TexTeller decoder
    python download_models.py texteller    # just one
    python download_models.py --no-fast    # skip the optional 867 MB speed-up download

Files go to models/<name>/ (git-ignored). Downloads resume if interrupted, and
files that are already complete are skipped. After this, recognition runs fully
offline - no image ever leaves the machine.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
MODELS_DIR = ROOT / "models"
HF = "https://huggingface.co"

#: name -> (Hugging Face repo, {remote path: local file name})
MODELS: dict[str, tuple[str, dict[str, str]]] = {
    # TexTeller (OleehyO), ONNX export by onnx-community, 8-bit quantized (~300 MB).
    "texteller": ("onnx-community/TexTeller-ONNX", {
        "onnx/encoder_model_int8.onnx": "encoder_model.onnx",
        "onnx/decoder_model_int8.onnx": "decoder_model.onnx",
        "tokenizer.json": "tokenizer.json",
        "config.json": "config.json",
        "generation_config.json": "generation_config.json",
    }),
    # Pix2Text MFR 1.5 (breezedeus), MIT licence (~115 MB).
    "pix2text-mfr": ("breezedeus/pix2text-mfr-1.5", {
        "encoder_model.onnx": "encoder_model.onnx",
        "decoder_model.onnx": "decoder_model.onnx",
        "tokenizer.json": "tokenizer.json",
        "preprocessor_config.json": "preprocessor_config.json",
        "generation_config.json": "generation_config.json",
        "config.json": "config.json",
    }),
}


def _remote_size(url: str) -> int | None:
    response = requests.head(url, allow_redirects=True, timeout=60)
    response.raise_for_status()
    size = response.headers.get("Content-Length")
    return int(size) if size else None


def download(url: str, target: Path) -> None:
    """Stream *url* into *target*, resuming a partial .part file if present."""
    total = _remote_size(url)
    if target.exists() and (total is None or target.stat().st_size == total):
        print(f"  [skip] {target.name} already downloaded")
        return
    part = target.with_suffix(target.suffix + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    with requests.get(url, headers=headers, stream=True, allow_redirects=True, timeout=60) as response:
        if have and response.status_code != 206:  # server ignored the range: start over
            have = 0
        response.raise_for_status()
        mode = "ab" if have else "wb"
        started = time.monotonic()
        done = have
        last_report = 0.0
        with open(part, mode) as handle:
            for chunk in response.iter_content(chunk_size=1 << 16):
                handle.write(chunk)
                done += len(chunk)
                now = time.monotonic()
                if now - last_report > 5:
                    last_report = now
                    rate = (done - have) / max(now - started, 1e-6) / 1024
                    pct = f"{done / total:6.1%}" if total else "   ?  "
                    print(f"  {target.name}: {pct}  {done / 1e6:7.1f} MB  {rate:6.0f} KB/s", flush=True)
    part.replace(target)
    print(f"  [ok]   {target.name} ({target.stat().st_size / 1e6:.1f} MB)", flush=True)


#: TexTeller's decoder with a key/value cache, full precision (867 MB download).
#: Compressed here to 8-bit (~220 MB) it makes TexTeller ~2.5x faster.
CACHED_DECODER_URL = f"{HF}/OleehyO/TexTeller/resolve/main/decoder_model_merged.onnx"


def build_cached_decoder() -> bool:
    """Download TexTeller's cached decoder and compress it to models/texteller/.

    Optional: if it fails, TexTeller still works with the plain decoder, only
    slower. The 867 MB original is deleted once the 8-bit copy is written.
    """
    target = MODELS_DIR / "texteller" / "decoder_model_merged.onnx"
    if target.is_file():
        print("  [skip] fast TexTeller decoder already built")
        return True
    try:
        from onnxruntime.quantization import QuantType, quantize_dynamic
    except ImportError:
        print("  [!] onnxruntime.quantization needs the 'onnx' package (pip install onnx); "
              "skipping the fast decoder - TexTeller will still work, just slower.")
        return False
    source = MODELS_DIR / "_source" / "decoder_model_merged.onnx"
    source.parent.mkdir(parents=True, exist_ok=True)
    print("== fast TexTeller decoder  (OleehyO/TexTeller, 867 MB, compressed to ~220 MB)", flush=True)
    download(CACHED_DECODER_URL, source)
    print("  compressing to 8-bit (about a minute)...", flush=True)
    partial = target.with_suffix(".onnx.part")
    quantize_dynamic(str(source), str(partial), weight_type=QuantType.QInt8,
                     per_channel=False, reduce_range=False,
                     extra_options={"EnableSubgraph": True})  # the layers sit inside If-subgraphs
    partial.replace(target)
    source.unlink()
    print(f"  [ok]   {target.name} ({target.stat().st_size / 1e6:.1f} MB)", flush=True)
    return True


def fetch(name: str) -> None:
    repo, files = MODELS[name]
    folder = MODELS_DIR / name
    folder.mkdir(parents=True, exist_ok=True)
    print(f"== {name}  ({repo})", flush=True)
    for remote, local in files.items():
        download(f"{HF}/{repo}/resolve/main/{remote}", folder / local)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help=f"models to fetch: {', '.join(MODELS)} (default: all)")
    parser.add_argument("--no-fast", action="store_true",
                        help="skip the optional 867 MB download that makes TexTeller ~2.5x faster")
    args = parser.parse_args(argv)
    names = args.names or list(MODELS)
    unknown = [n for n in names if n not in MODELS]
    if unknown:
        parser.error(f"unknown model(s): {', '.join(unknown)}; choose from {', '.join(MODELS)}")
    failed = []
    for name in names:
        for attempt in range(1, 6):
            try:
                fetch(name)
                break
            except (requests.RequestException, OSError) as exc:
                print(f"  attempt {attempt} failed: {exc}; retrying in 10 s", flush=True)
                time.sleep(10)
        else:
            failed.append(name)
    if failed:
        print(f"Could not download: {', '.join(failed)}. Run this script again to resume.")
        return 1
    if "texteller" in names and not args.no_fast:
        for attempt in range(1, 6):
            try:
                build_cached_decoder()
                break
            except (requests.RequestException, OSError) as exc:
                print(f"  attempt {attempt} failed: {exc}; retrying in 10 s", flush=True)
                time.sleep(10)
        else:
            print("  [!] Fast decoder not built (TexTeller still works, slower). "
                  "Run this script again to resume the download.")
    print("All models ready in", MODELS_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
