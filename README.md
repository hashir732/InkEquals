# InkEquals

**Write `3 × 47 + 18 =` with your stylus in OneNote. Lift the pen. The answer appears next to the `=`.**

InkEquals is a small Windows app that watches for an `=` sign drawn with a pen in **OneNote** (the Microsoft 365 desktop app or OneNote for Windows 10), reads the equation off the screen with **free offline handwriting-recognition models** (TexTeller, with Pix2Text-MFR as a fallback), solves it **locally with SymPy**, and pastes the answer back onto the page. It works fully offline: no API key, no account, and no screenshot ever leaves your machine or touches the disk. A small on-screen switch over OneNote (and the tray icon, and **`Ctrl` + `8`**) arms or pauses it.

```
 ┌──────────────────────────────────────────────────────────────────┐
 │  Ctrl+8  ──►  armed (green tray icon)                            │
 │  ✎ "="  ──►  stroke detector  ──►  crop left of cursor           │
 │          ──►  offline OCR (TexTeller → Pix2Text), in memory      │
 │          ──►  SymPy: evaluate / assign / solve                   │
 │          ──►  clipboard  ──►  Ctrl+V                             │
 └──────────────────────────────────────────────────────────────────┘
```

It also remembers variables you define, so a page of physics working builds on itself:

| You write | InkEquals pastes | Why |
|---|---|---|
| `3 × 47 + 18 =` | `159` | plain evaluation |
| `v = 12 =` | `12` | stores `v` for the rest of the session |
| `0.5 * 10 * v^2 =` | `720` | substitutes `v = 12` automatically |
| `2x + 6 = 14 =` | `x = 4` | solves for the single unknown |
| `x^2 - 5x + 6 = 0 =` | `x = 2, 3` | both roots |
| `x^2 - 5x + 6 =` | `(x - 2)(x - 3)` | no value for `x`: factorised |
| `1520 ÷ 3 =` | `506.667` | decimal (`math.answer_style`: `"exact"` gives `1520/3`, `"both"` gives `1520/3 ≈ 506.667`) |

---

## Install

**You need:** a Windows 10 or 11 PC with a pen (Surface or similar), **OneNote**, and an internet connection for the one-time setup. After that, InkEquals works fully offline.

1. **Install Python 3.13** (free) from <https://www.python.org/downloads/windows/>.
   On the first installer screen, tick **"Add python.exe to PATH"**, then click **Install Now**.
2. **Download InkEquals**: on this GitHub page click the green **Code** button → **Download ZIP**, then right-click the ZIP → **Extract All…** and put the folder somewhere permanent (e.g. `Documents\InkEquals`).
   Or, if you use Git: `git clone https://github.com/hashir732/inkEquals.git`
3. **Run the installer**: open the folder, right-click **`setup.ps1`** → **Run with PowerShell**.
   If Windows says *running scripts is disabled*, open PowerShell in that folder (in File Explorer: click the address bar, type `powershell`, press Enter) and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File setup.ps1
   ```
   This applies to this one run only and changes no settings.
4. **Wait.** The installer sets up Python packages, downloads the handwriting-recognition models (about 1.3 GB, once), builds `InkEquals.exe` and checks it works. On a typical connection this takes 10–30 minutes; if the internet drops, run `setup.ps1` again — it carries on where it stopped.
5. **Start it** with the new **InkEquals** shortcut on your Desktop (also in the Start menu).

**Using it:** open OneNote, pick a pen, write an equation ending in `=` (for example `7 × 8 =` or `2x + 6 = 14 =`) and lift the pen. The answer appears next to the `=` after 2–3 seconds and your pen stays selected. The small **ON/OFF** switch shown over OneNote (or `Ctrl+8`) pauses it while you take ordinary notes.

**To update:** download the new version, put it in the same folder, and run `setup.ps1` again.
**To uninstall:** delete the InkEquals folder and its Desktop and Start-menu shortcuts. Nothing else is installed (Python can be uninstalled separately from Windows Settings → Apps).

---

## Why screen capture instead of a OneNote add-in?

OneNote comes in two very different flavours:

| | OneNote 2016 / Microsoft 365 (desktop) | **OneNote for Windows 10 (UWP / Store)** |
|---|---|---|
| COM interop / VSTO add-ins | yes | **no** |
| Office.js add-ins | yes | no |
| Ink-stroke API for third parties | limited | **none** |
| Microsoft Graph ink access | no | no |

The UWP app runs inside an App Container with no local automation surface: no API hands a third-party process your ink strokes, and Microsoft Graph exposes page content but not live ink. So InkEquals deliberately takes the only route that works — the same one a human uses:

1. **Window detection** – is OneNote actually in front? (`ApplicationFrameWindow` + a title containing `OneNote`)
2. **Stroke listening** – Windows maps pen input to mouse events for global hooks, so pen-down/pen-up strokes are visible to `pynput`.
3. **Screen capture** – grab the strip of pixels to the left of the pen with `mss`.
4. **Recognition** – an offline formula model turns the crop into LaTeX on your CPU.
5. **Solving** – SymPy parses the LaTeX and does the maths locally; no equation ever leaves your machine in solved form.
6. **Input injection** – switch OneNote to its Select tool (through UI Automation), click to place the cursor, `Ctrl+V`, then switch back to the pen you were using.

Nothing is installed into OneNote, no notebook files are touched, and with the default offline OCR nothing leaves the machine at all.

---

## Features

- **Global arm/pause hotkey** – `Ctrl+8` works even in fullscreen or tablet mode. When OFF, the stylus listener short-circuits on its very first line: no stroke math, no screenshots, no OCR requests.
- **On/off at a glance** – the Desktop shortcut starts it switched ON (`--enabled`); started any other way it follows `"start_enabled"` (default `false`). The ON/OFF switch over OneNote shows and changes the state.
- **Clear state feedback** – the tray badge turns **green** when armed and **grey with a red ring** when paused, plus a toast (or a 1-second corner overlay) saying `InkEquals: ON` / `InkEquals: OFF`.
- **Active-window guard** – even when armed, nothing triggers unless OneNote owns the foreground window.
- **Two trigger modes** – automatic `=` stroke detection, or a single hotkey you can map to your Surface Pen button.
- **Smart left-of-cursor crop** – a 750 × 240 px strip reaching back from the pen, clamped to the monitor the pen is on.
- **Confidence gate** – OCR below `min_confidence` (default `0.75`), or text that does not end in `=`, is discarded silently. Writing prose never triggers a paste.
- **Local solving** – evaluation, variable assignment and equation solving all run in-process through SymPy. Decimal answers by default (`0.666667`, `x = 2.5`); exact on request.
- **Session variable memory** – define `v = 12 =` once and every later expression substitutes it. Clear it from the tray.
- **Text or ink-image output** – paste typed text, or a transparent PNG rendered in a handwriting font so it blends with your notes.
- **Rate limited** – a 2-second cooldown after every solve means an accidental double-tap can never spam the API.

---

## For developers

The [Install](#install) steps are all most people need. The rest of this section is for working on the code. Requires **Python 3.10+** (3.13 recommended).

### Build the Windows app

```powershell
pip install pyinstaller
python build_app.py
```

This makes `dist\InkEquals\` — a self-contained folder with **`InkEquals.exe`**, the OCR models and a `config.json`. Double-click `InkEquals.exe` to start it: no console window, just the on/off switch over OneNote and the tray icon. It needs no Python and no internet, so the whole folder can be copied to another Windows PC (about 1 GB). `InkEquals.exe --self-test` reads and solves a built-in test equation and writes the result to `inkequals.log` in that folder. Only one copy runs at a time.

### Run from source

`setup.ps1` (see [Install](#install)) does all of this and also builds the app. **By hand:**

```powershell
git clone https://github.com/hashir732/inkEquals.git
cd inkEquals

python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt

copy config.example.json config.json
python download_models.py      # ~420 MB + optional 867 MB speed-up, once; resumes if interrupted
```

> On Windows, if `python` opens the Microsoft Store, use `py -3.13` instead (or turn off the
> `python.exe` alias in Settings → Apps → Advanced app settings → App execution aliases).

### OCR engines (free, offline — the default)

| Engine | Size | Speed on a 4-core laptop CPU | Handwriting |
|---|---|---|---|
| **TexTeller** (int8 ONNX) | ~520 MB | ~1.5–2 s (3–6 s without the fast decoder) | best; trained with handwritten formulas |
| **Pix2Text-MFR 1.5** (MIT) | ~115 MB | ~0.5 s | weaker; used only when TexTeller's reading is rejected |

Both run through `onnxruntime` on the CPU — no PyTorch, no GPU, no network after the download.
`download_models.py` also fetches TexTeller's decoder with a key/value cache (867 MB) and
compresses it to 8-bit (~220 MB), which makes TexTeller about 2.5× faster with the same
accuracy. It is optional (`--no-fast` skips it); without it TexTeller still works, just slower.

Before either model sees the crop, `ink_cleanup.py` turns it into one clean equation: any theme
and ink colour (dark mode, white/red/pink/green pens) becomes dark ink on white, ruled lines and
the margin line are removed, and only the equation ending at your `=` is kept — the lines above
and below, answer boxes, and anything further left past a wide gap are dropped, while fractions
written over two rows stay whole. On real dark-mode notes this took TexTeller from 0 to 11 of 15
equations read exactly right (`ocr.local.cleanup`, on by default).
These models do not report a confidence score, so InkEquals uses the mean probability of the
tokens they chose (`ocr.local.min_confidence`, default `0.7`). They also tend to drop a final
`=`; since a solve only fires after the `=` stroke or `F9`, InkEquals puts it back for readings
that contain digits or operators (`ocr.local.restore_trailing_equals`).

Set `ocr.local.engines` to `["texteller"]`, `["pix2text-mfr"]` or both (tried in order).

### Check the environment before you ink

```powershell
python main.py --diagnose      # DPI mode, window guard, crop box, OCR models, LaTeX parser
python main.py --capture-test  # saves ONE test crop to captures\ so you can see what the OCR sees (delete it after)
```

The `LaTeX parser` line matters as much as the DPI line: it actually parses `2x + 6` and tells you if the ANTLR runtime is mismatched.

### Run it

```powershell
python main.py            # console attached (useful first time, shows the log)
python main.py --enabled  # start already armed
```

Or start it without a console window: `pythonw main.py`.

---

## Controls

| Action | Default | Notes |
|---|---|---|
| **Arm / pause InkEquals** | `Ctrl` + `8` | Global; also the default tray-icon click action |
| **Solve now (manual)** | `F9` | Works in either trigger mode; map it to your pen button |
| **Automatic solve** | write `=` | Mode A only, armed, OneNote in front |
| **Switch output style** | tray menu | Typed text ⟷ transparent ink-image PNG |
| **Clear variable memory** | tray menu | Shows how many variables are stored |
| **Quit** | tray menu | |

**Tray menu**

```
Status: ON (Ctrl+8)              ← click to toggle
Trigger Solve Now
Switch Output (now: Text)
Clear Variable Memory (2 vars)
Quit
```

### Mapping the Surface Pen button to `F9`

The pen's shortcut button cannot send arbitrary keys by itself, so pair it with a small remapper:

1. **Settings → Bluetooth & devices → Pen & Windows Ink** – confirm the pen is paired and note which click (single / double / press-and-hold) is free.
2. Map the pen's barrel button to `F9` with [PowerToys → Keyboard Manager](https://learn.microsoft.com/windows/powertoys/keyboard-manager) or AutoHotkey:

   ```autohotkey
   ; AutoHotkey v2 - send F9 when the pen's assigned key arrives
   F13::Send("{F9}")
   ```
3. Set `"trigger_mode": "solve_hotkey"` in `config.json` if you want the pen button to be the *only* trigger (no stroke detection, zero false positives).

---

## How the maths works

The OCR hands back LaTeX such as `2x + 6 = 14 =`. InkEquals strips **only the final trailing `=`**, then splits what remains on `=` signs that are not nested inside braces (so `\frac{a=b}{c}` stays in one piece) and picks one of three jobs:

**No inner `=` → evaluate.** Session variables are substituted, `doit()` runs any sums or integrals, and the result is simplified. Whole numbers stay whole (`720.0` pastes as `720`); anything else is shown as a decimal to `math.float_precision` significant digits (`2/3` → `0.666667`, `2π` → `6.28319`). Set `math.answer_style` to `"exact"` to keep fractions and surds (`2/3`, `2*pi`) or `"both"` for `2/3 ≈ 0.666667`. Complex roots always keep their exact form.

**Inner `=` with a bare symbol on the left that is absent on the right → assignment.** `v = 12 =` and `a = 9.8 * 2 =` both store a value (`12`, `19.6`) and paste it. Reassignment overwrites. Definitions chain, so `a = 2 =` then `b = a + 1 =` makes `a * b =` paste `6`. `pi`, `E` and `I` stay mathematical constants unless you explicitly assign them, so `2 * pi =` is never ruined by a stray variable.

**Any other inner `=` → solve.** Both sides are parsed, session variables substituted, and the remaining free symbols inspected. Exactly one unknown is solved with `sympy.solve` and pasted as `x = 4`, or `x = 2, 3` for multiple roots (real roots first, capped at `math.max_solutions`). Zero unknowns or more than one, and InkEquals pastes nothing rather than guessing.

**Letters with no value anywhere → algebra.** `x^2 - 5x + 6 =` pastes `(x - 2)(x - 3)`, `(x + 1)^2 =` pastes `x^2 + 2x + 1`, `5x + 5x =` pastes `10x` (factorised if possible, else simplified, else expanded; `math.algebra`). To get the roots instead, write `x^2 - 5x + 6 = 0 =`.

**Values written further up the page are found automatically.** If `1/2 m v^2 =` has letters with no stored value, InkEquals reads the lines above it (nearest first, up to `capture.look_above_px`) for definitions such as `v = 12` and `m = 3` — written with or without a final `=` — uses them, and remembers them. Each line read adds about 1.5 s; it stops as soon as every letter has a value (`math.read_definitions_above`).

Handwritten `c k o p s u v w x z` look the same in upper and lower case, so OCR often swaps them. A stored `v` therefore also answers to `V` — unless you have defined `V` yourself, in which case the two stay separate.

Clearing the variable memory from the tray resets every definition; constants are unaffected.

---

## How `=` detection works (Mode A)

Each pen-down → pen-up stroke is reduced to a bounding box. An `=` fires only when **all** of the following hold:

- both strokes are short (`8–170 px` wide), flat (`≤ 26 px` tall, height/width `≤ 0.45`) and drawn quickly (`≤ 700 ms` each);
- they are **stacked vertically**: centre-to-centre gap of `3–70 px`, horizontal drift `≤ 55 px`, and the boxes overlap horizontally;
- the second stroke lands within `900 ms` of the first;
- then **500 ms of pen silence** passes. Starting another stroke cancels the pending solve, so continuing to write never triggers a capture.

Every threshold is in `config.json` → `detector`. If you write small, lower `max_stroke_px` and `max_vertical_gap_px`; if `=` is missed, raise them and watch `inkequals.log` with `"level": "DEBUG"`.

---

## `config.json` reference

Copy `config.example.json` to `config.json` (git-ignored) and edit. Anything you omit falls back to the built-in default.

| Key | Default | What it does |
|---|---|---|
| `start_enabled` | `false` | Arm on launch. Keep `false` so it never fires unexpectedly. |
| `toggle_hotkey` | `"<ctrl>+8"` | Global arm/pause hotkey ([pynput syntax](https://pynput.readthedocs.io/en/latest/keyboard.html#global-hotkeys)). |
| `solve_hotkey` | `"<f9>"` | Manual solve hotkey / Surface Pen button target. |
| `trigger_mode` | `"auto_pen_up"` | `auto_pen_up` = detect `=` strokes; `solve_hotkey` = hotkey only. |
| `output_mode` | `"text"` | `text` pastes characters; `ink_image` pastes a transparent handwriting-font PNG. |
| `cooldown_seconds` | `2.0` | Minimum gap between solves (rate limiter). |
| **`notifications`** | | |
| `.toast` / `.overlay` | `true` / `true` | Native toast; corner overlay used when no toast backend is present. |
| `.overlay_ms` | `1000` | Overlay lifetime. |
| `.corner` | `"bottom_right"` | `bottom_right`, `bottom_left`, `top_right`, `top_left`. |
| `.announce_results` | `true` | Also announce stored variables and hard errors. |
| **`window_guard`** | | |
| `.enabled` | `true` | Set `false` only for testing in Notepad/Paint. |
| `.class_names` | `["ApplicationFrameWindow", "Windows.UI.Core.CoreWindow"]` | Window classes that may trigger. |
| `.title_contains` | `["OneNote"]` | Required substring in the window title. |
| **`detector`** | | See the thresholds above. |
| **`capture`** | | |
| `.pad_left` | `750` | Pixels captured to the left of the pen. |
| `.pad_right` | `0` | Extra pixels to the right (raise to `30`–`40` if the `=` is clipped). |
| `.pad_vertical` | `120` | Pixels above and below the pen. |
| `.debug_dir` | `"captures"` | Where `--capture-test` writes its one crop. Solving never saves screenshots. |
| **`ocr`** | | |
| `.local.engines` | `["texteller", "pix2text-mfr"]` | Offline engines, tried in order; later ones are fallbacks. |
| `.local.min_confidence` | `0.7` | Mean token probability needed to accept a reading. |
| `.local.restore_trailing_equals` | `true` | Re-add a final `=` the model dropped (maths-like readings only). |
| `.local.cleanup` | `true` | Clean the crop first (theme, ruled lines, neighbouring lines). |
| `.local.max_tokens` | `160` | Longest reading; running out counts as a misread. |
| `.local.threads` | `0` | CPU threads for `onnxruntime` (`0` = automatic). |
| `.local.models_dir` | `"models"` | Where `download_models.py` puts the models. |
| **`math`** | | |
| `.session_variables` | `true` | Remember and substitute user-defined variables. |
| `.answer_style` | `"decimal"` | `decimal` (506.667), `exact` (1520/3) or `both` (1520/3 ≈ 506.667). |
| `.float_precision` | `6` | Significant digits for decimal answers. |
| `.max_solutions` | `4` | Roots pasted for a solved equation. |
| `.protected_symbols` | `["pi", "e", "E", "I"]` | Stay constants unless explicitly assigned (`e` and `E` are both 2.71828…). |
| `.angle_unit` | `"degrees"` | `degrees`: `sin(30) = 0.5`, `sin⁻¹(0.5) = 30`, like a school calculator. `radians` otherwise. Angles written with π, and limits/integrals, are always radians. `30°` always means degrees. |
| `.latex_backend` | `"auto"` | `auto` tries ANTLR then Lark; or force `antlr` / `lark`. |
| **`inserter`** | | |
| `.font_size_pt` | `"auto"` | `auto` = answer digits as tall as your handwriting; or a fixed size in points. |
| `.size_scale` | `1.0` | Multiply the auto size (`1.2` = 20% bigger). |
| `.min_font_pt` / `.max_font_pt` / `.fallback_font_pt` | `11` / `48` / `20` | Size limits, and the size when the writing can't be measured. |
| `.font_family` | `"Calibri"` | Font of the pasted answer. |
| `.page_zoom` | `1.0` | OneNote zoom (`1.5` = 150%), so sizes stay true when zoomed in. |
| `.gap_em` | `0.35` | Space between the `=` and the answer, in font sizes. |
| `.offset_x` / `.offset_y` | `0` / `0` | Extra nudge in pixels after the automatic alignment (negative `offset_y` = up). |
| `.click_to_place_caret` | `true` | Disable if you prefer to place the caret yourself. |
| `.post_click_delay_ms` | `90` | Pause after the click (raise if OneNote is slow to focus). |
| `.pre_paste_delay_ms` | `120` | Pause before `Ctrl+V`. |
| `.restore_cursor` | `true` | Put the pointer back where it was. |
| `.ink_image.font_path` | `C:/Windows/Fonts/segoesc.ttf` | Handwriting font (Segoe Script; try `ink free.ttf`). |
| `.ink_image.font_size` | `44` | Match your handwriting size. |
| **`logging`** | | |
| `.level` / `.file` | `"INFO"` / `"inkequals.log"` | Set `"DEBUG"` while tuning the detector. |

---

## Windows High-DPI scaling

This is the single most common cause of a crop that captures the wrong area.

On a Surface-class display at 150% or 200% scaling, a DPI-unaware process is lied to by Windows: `GetCursorPos` returns *virtualised logical* pixels while `mss` captures *real physical* pixels. At 200% every captured box is offset by half, and the equation lands outside the crop.

InkEquals calls DPI awareness **before any capture or cursor read**, at startup in `main.py`:

```python
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
# falls back to shcore.SetProcessDpiAwareness(2), then user32.SetProcessDPIAware()
```

### Troubleshooting

| Symptom | Fix |
|---|---|
| Crop is offset or half-sized | Run `python main.py --diagnose` — the first line must **not** say `unavailable`. Launch InkEquals directly, not through a wrapper that pre-sets DPI compatibility. |
| Right edge clips the `=` | Raise `capture.pad_right` to `30`–`40`. |
| Crop misses the start of a long equation | Raise `capture.pad_left` (e.g. `1100`). |
| Wrong monitor captured | Mixed-DPI setups need Per-Monitor-V2; check `--diagnose`, and make sure the pen is on the OneNote monitor. |
| `LaTeX parser: NOT WORKING` mentioning antlr4 | SymPy pins a specific ANTLR runtime: `pip install "antlr4-python3-runtime==4.11.*"`. Or set `math.latex_backend` to `"lark"` on SymPy 1.13+. |
| Nothing pastes, log says `low_confidence` | The OCR was unsure. Write larger, raise `capture.pad_vertical`, or lower `ocr.local.min_confidence` — more false positives. |
| `model ... MISSING` in `--diagnose` | Run `python download_models.py` (it resumes interrupted downloads). |
| Solving feels slow | Check `--diagnose` says `ready (fast decoder)` for TexTeller; if not, rerun `python download_models.py`. For more speed, set `ocr.local.engines` to `["pix2text-mfr"]` (~0.5 s, but noticeably less accurate on handwriting). |
| Nothing pastes, log says `no_trailing_equals` | The `=` fell outside the crop — raise `capture.pad_right`. |
| Log says `too_many_unknowns` | Assign the other variables first (`m = 10 =`), then rewrite the equation. |
| Log says `chained_equals` | `a = b = c =` is ambiguous and never solved. Write one `=` plus the final `=`. |
| `=` never detected | Set `logging.level` to `DEBUG`, write a few `=` signs, and compare the logged bar sizes with your `detector` thresholds. |
| No strokes in the log at all | Your pen isn't reaching the global hook. Use `"trigger_mode": "solve_hotkey"` with the pen button instead. |
| Answer pastes in the wrong place | Increase `inserter.post_click_delay_ms`, or set `click_to_place_caret: false` and tap where you want it. |
| Ink-image paste looks boxed/white | OneNote fell back to the legacy `CF_DIB` clipboard format, which cannot carry transparency. Use `"output_mode": "text"`. |
| Hotkey does nothing | Another app owns `Ctrl+8`; change `toggle_hotkey`. Some elevated windows need InkEquals run as administrator to receive global hooks. |

---

## Project layout

```
InkEquals/
├── main.py              # startup, hotkeys, solve pipeline, --diagnose / --capture-test
├── state.py             # config loading/merging, thread-safe AppState, app folder, logging
├── detector.py          # stroke bounding boxes, '=' geometry, debounce, pointer listener
├── capture.py           # DPI awareness, window guard, monitor clamp, mss crop
├── ink_cleanup.py       # crop -> one clean equation (theme, ruled lines, neighbouring lines)
├── ocr_local.py         # free offline OCR: TexTeller / Pix2Text-MFR via onnxruntime
├── download_models.py   # fetches the offline models into models\ (resumable)
├── page_context.py      # lines above the equation, for definitions such as v = 12
├── math_solver.py       # LaTeX splitting, SymPy evaluate/assign/solve, session vars
├── solver.py            # pipeline orchestrator (OCR -> solver), result shape
├── inserter.py          # sized and aligned paste next to the '='
├── tray.py              # pystray icon, colours, menu, variable count
├── status_switch.py     # on-screen ON/OFF switch, shown only over OneNote
├── notify.py            # toast with Tk corner-overlay fallback
├── tests/               # detector, cleanup, OCR, solver, paste layout, switch
├── setup.ps1            # one-shot Windows setup: venv, deps, config, models
├── build_app.py         # packages dist\InkEquals\InkEquals.exe with PyInstaller
├── config.example.json
├── requirements.txt
├── LICENSE              # MIT
└── README.md
```

```powershell
python -m pytest tests    # SymPy-backed tests skip automatically if sympy is absent
```

---

## Privacy & safety notes

- While **OFF**, nothing is captured, processed or sent — the listener returns on its first line.
- While **ON**, a cropped screenshot (750 × 240 px by default) is taken **only** when a solve is triggered — never the whole screen, never the notebook file.
- **Screenshots are never saved.** The crop exists only in memory, is read, and is dropped. The only command that writes one to disk is `--capture-test`, and only when you run it.
- Nothing is sent anywhere: recognition and solving both happen on your machine, and it works with no internet connection once the models are downloaded.
- `config.json`, `models/` and `captures/` are git-ignored so local settings and screenshots cannot be committed by accident.
- OCR can misread handwriting. The confidence gate helps, but check anything that matters.

## License

MIT — see [LICENSE](LICENSE).
