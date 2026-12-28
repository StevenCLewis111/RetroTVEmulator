"""Core Options: the play-right settings of the consoles whose cores draw with the graphics card (Dreamcast, PS2, GameCube).

Owns: which rows a console's Core Options page shows (GAME_CORE_OPTIONS, in the core's
own words and choices), the Renderer row, the saved choices (retro_config.json
"core_options"), the list of each core's options (read from the running game's core,
else from a copy kept in "core_option_lists", else by loading the core alone on a
background thread), stepping a row, and handing the choices to a core before its game
starts or while it runs.
Does not own: drawing the page (game_deck.render_core_options_ui), its keys and mouse
(the main script), or the core itself (libretro_core.py).
"""
import logging
import os
import sys
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _governor_import_error:
    logging.getLogger(__name__).warning("[CORE OPTIONS] could not import performance_governor, so no console has a Core Options page: %s", _governor_import_error)
    _gov = None

try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Constants
# ============================================================================

RENDERER = "renderer"
RENDERER_LABEL = "Renderer"
DIRECTX_11 = "DirectX 11"
OPENGL = "OpenGL"
SOFTWARE = "Software"
# WARNING: the fallback tables below are empty; they are used only when performance_governor fails to import, and then no console has the page.
OPTIONS = dict(getattr(_gov, "GAME_CORE_OPTIONS", {})) if _gov is not None else {}
RENDERERS = dict(getattr(_gov, "GAME_CORE_RENDERERS", {})) if _gov is not None else {}
RENDERER_OPTION = dict(getattr(_gov, "GAME_CORE_RENDERER_OPTION", {})) if _gov is not None else {}
AUTO_OPTIONS = dict(getattr(_gov, "GAME_CORE_AUTO_OPTIONS", {})) if _gov is not None else {}
HIDDEN_VALUES = dict(getattr(_gov, "GAME_CORE_HIDDEN_VALUES", {})) if _gov is not None else {}
# WARNING: the app's own picture rows (GAME_PICTURE_OPTIONS): saved with the core's choices, never handed to a core.
PICTURE_OPTIONS = dict(getattr(_gov, "GAME_PICTURE_OPTIONS", {})) if _gov is not None else {}
DEDICATED = "dedicated"
ONBOARD = "onboard"

_lists_lock = threading.Lock()
_reading = {}


def consoles():
    """The consoles that have a Core Options page."""
    return tuple(OPTIONS.keys())


def has_page(console):
    """True when this console's menu shows the Core Options button."""
    return console in OPTIONS


def renderer_choices(console, windows=None):
    """The Renderer row's choices for this console, DirectX 11 left out off Windows."""
    windows = (sys.platform == "win32") if windows is None else windows
    return [c for c in RENDERERS.get(console, ()) if windows or c != DIRECTX_11]


# ============================================================================
# SECTION: Saved choices
# ============================================================================

def saved(config, console):
    """The choices saved for this console: {key: value}, the Renderer under "renderer"."""
    return dict((config.get("core_options") or {}).get(console) or {})


def set_choice(config, console, key, value):
    """Saves one choice of this console."""
    config.setdefault("core_options", {}).setdefault(console, {})[key] = str(value)


def reset(config, console):
    """Forgets every choice of this console, so its core's own defaults (and the first Renderer) apply again."""
    (config.get("core_options") or {}).pop(console, None)


def renderer_choice(config, console, windows=None):
    """The Renderer this console uses: the saved one when it is still offered, else the first offered."""
    offered = renderer_choices(console, windows)
    chosen = saved(config, console).get(RENDERER)
    return chosen if chosen in offered else (offered[0] if offered else "")


# ============================================================================
# SECTION: The choice made for this PC
# ============================================================================

def graphics_card(config, adapters):
    """The graphics card the games draw with: {"name", "kind", "class"} for the card picked on the GPU/CPU button (else the one with the most memory of its own), or None for CPU Only or a PC with no real card. adapters: the main script's db._detected_gpu_adapters."""
    real = [a for a in (adapters or ()) if not a.get("is_software") and str(a.get("name", "")).strip()]
    if not real or _gov is None or _gov.cpu_only_in_config(config):
        return None
    chosen = str((config or {}).get("render_mode_override") or "")
    card = next((a for a in real if a["name"] == chosen), None) or max(real, key=lambda a: a.get("dedicated_vram_mb", 0))
    kind = DEDICATED if card.get("dedicated_vram_mb", 0) * 1024 * 1024 >= _gov.GPU_DEDICATED_VRAM_FLOOR_BYTES else ONBOARD
    return {"name": card["name"], "kind": kind, "class": _gov.rate_gpu(card["name"]).get("class")}


def _first_offered(value, values):
    """value itself, or for a tuple of spellings the first one the core offers (the first spelling when values is None)."""
    if isinstance(value, tuple):
        if values is None:
            return value[0]
        return next((v for v in value if v in values), value[0])
    return value


def auto_choices(config, console, adapters, windows=None, info=None):
    """The options this console gets from this PC while the owner has not picked them: [(key, value, why)], in GAME_CORE_AUTO_OPTIONS order; a value given as several spellings is the first one the core declares in info."""
    out = []
    for key, by_card, other in AUTO_OPTIONS.get(console, ()):
        values = ((info or {}).get(key) or {}).get("values") if info is not None else None
        if renderer_choice(config, console, windows) == SOFTWARE:
            out.append((key, _first_offered(other, values), "the Software renderer"))
            continue
        card = graphics_card(config, adapters)
        if card is None:
            out.append((key, _first_offered(other, values), "no graphics card is used (CPU Only or none found)"))
            continue
        value = by_card.get((card["kind"], card["class"]), other)
        out.append((key, _first_offered(value, values), "%s, %s card, class %s" % (card["name"], card["kind"], card["class"] or "?")))
    return out


# ============================================================================
# SECTION: The page's rows
# ============================================================================

def offered_values(key, option):
    """The choices of a core option the page offers: the core's own, less the ones in GAME_CORE_HIDDEN_VALUES (a Vulkan or DirectX 12 renderer the app cannot show)."""
    hidden = HIDDEN_VALUES.get(key, ())
    return [v for v in ((option or {}).get("values") or ()) if v not in hidden]


def rows(config, console, info, windows=None, adapters=None):
    """The page's rows in GAME_CORE_OPTIONS order: {"key", "label", "values", "value", "restart"} each; the Renderer first, then each option the core declared (one it does not declare is left out). info is the core's option_info()."""
    out = []
    choice = saved(config, console)
    auto = {key: value for key, value, _why in auto_choices(config, console, adapters, windows, info)}
    for key in OPTIONS.get(console, ()):
        if key == RENDERER:
            values = renderer_choices(console, windows)
            if values:
                out.append({"key": RENDERER, "label": RENDERER_LABEL, "values": values, "value": renderer_choice(config, console, windows), "restart": True})
            continue
        option = (info or {}).get(key)
        values = offered_values(key, option)
        if not values:
            continue
        value = choice.get(key)
        if value is None and key in auto:
            value = auto[key]
        if value not in values:
            value = option.get("default") if option.get("default") in values else values[0]
        label = option.get("label") or key
        out.append({"key": key, "label": label, "values": values, "value": value, "restart": "restart" in label.lower()})
    for key, (label, values) in PICTURE_OPTIONS.items():
        values = list(values)
        value = choice.get(key)
        out.append({"key": key, "label": label, "values": values, "value": value if value in values else values[0], "restart": False})
    return out


def picture_choice(config, console, key):
    """The app's own picture row key (GAME_PICTURE_OPTIONS) of this console: the saved choice, else its first."""
    label_values = PICTURE_OPTIONS.get(key)
    if not label_values:
        return None
    value = saved(config, console).get(key)
    return value if value in label_values[1] else label_values[1][0]


def step(row, direction):
    """The row's value one choice to the right (direction 1) or left (-1), wrapping at the ends."""
    values = row["values"]
    if not values:
        return row["value"]
    index = values.index(row["value"]) if row["value"] in values else 0
    return values[(index + (1 if direction > 0 else -1)) % len(values)]


# ============================================================================
# SECTION: The lists of each core's options
# ============================================================================

def _list_key(dll_path):
    try:
        return "%s|%d" % (os.path.basename(dll_path), int(os.path.getmtime(dll_path)))
    except OSError as exc:
        _log_swallowed("core_options._list_key: reading the core's date", exc)
        return os.path.basename(dll_path)


def known_list(config, console, dll_path):
    """The kept list of this core's options, when it was read from this same core file; None otherwise."""
    kept = (config.get("core_option_lists") or {}).get(console) or {}
    if kept.get("core") == _list_key(dll_path) and isinstance(kept.get("options"), dict):
        return kept["options"]
    return None


def keep_list(config, console, dll_path, info):
    """Keeps a core's option list, so the page opens at once next time."""
    with _lists_lock:
        config.setdefault("core_option_lists", {})[console] = {"core": _list_key(dll_path), "options": info}


def reading(console):
    """True while a core's options are being read on a background thread."""
    thread = _reading.get(console)
    return thread is not None and thread.is_alive()


def read_list_in_background(config, console, dll_path, system_dir, save_dir, on_done=None):
    """Loads the core alone on its own thread to read its options, keeps the list, then calls on_done(); does nothing while a read of this console runs."""
    if reading(console):
        return
    import libretro_core

    def _run():
        try:
            info = libretro_core.read_core_options(dll_path, system_dir, save_dir)
            if info:
                keep_list(config, console, dll_path, info)
                log.info("[CORE OPTIONS] %s: %d options read from %s", console, len(info), os.path.basename(dll_path))
            else:
                log.warning("[CORE OPTIONS] %s: %s declared no options or could not be loaded", console, os.path.basename(dll_path))
        except Exception as exc:
            log.warning("[CORE OPTIONS] %s: reading the options of %s failed: %s", console, os.path.basename(dll_path), exc)
        if on_done is not None:
            try:
                on_done()
            except Exception as exc:
                _log_swallowed("core_options.read_list_in_background: on_done", exc)

    thread = job_manager.thread("CoreOptionsRead", _run, lane="misc", loop=True)
    _reading[console] = thread
    thread.start()


# ============================================================================
# SECTION: Handing the choices to a core
# ============================================================================

def apply_to_core(core, console, config, windows=None, adapters=None):
    """Before a game starts: hands the saved choices this core declares to it, the choice made for this PC where the owner picked none, and its Renderer (OpenGL only, or the core's own software renderer). A saved value the core no longer offers is left out and logged."""
    if not has_page(console):
        return
    info = core.option_info() if hasattr(core, "option_info") else {}
    given = []
    for key, value in saved(config, console).items():
        if key == RENDERER:
            continue
        option = info.get(key)
        if option is None:
            # WARNING: owner 2026-12-04: a console lists the options of all its cores, so a saved choice of another of its cores is passed over without a warning.
            continue
        if value not in offered_values(key, option):
            log.warning("[CORE OPTIONS] %s: the saved %s = %s is not offered by this core, so its default is used", console, key, value)
            continue
        core.set_variable(key, value)
        given.append("%s=%s" % (key, value))
    for key, value, why in auto_choices(config, console, adapters, windows, info):
        if key in saved(config, console) or key not in info:
            continue
        if value in offered_values(key, info.get(key)):
            core.set_variable(key, value)
            given.append("%s=%s picked for this PC (%s)" % (key, value, why))
        else:
            log.warning("[CORE OPTIONS] %s: %s = %s, picked for this PC (%s), is not offered by this core, so its default is used", console, key, value, why)
    renderer = renderer_choice(config, console, windows)
    software = RENDERER_OPTION.get(console)
    if software is not None and software[0] in info:
        core.set_variable(software[0], software[2] if renderer == SOFTWARE else software[1])
    if hasattr(core, "prefer_opengl"):
        core.prefer_opengl(renderer == OPENGL)
    log.info("[CORE OPTIONS] %s: renderer %s; %s", console, renderer or "none offered", ", ".join(given) if given else "the core's own defaults")


def change_live(core, console, key, value):
    """A choice changed while this console's game runs: an option goes to the core at once (it reads it on its next update); the Renderer waits for the next start. True when it went to the core."""
    if key in PICTURE_OPTIONS:
        # WARNING: the app's own picture rows are read every frame, so the running game shows the change at once and the core is never told.
        return True
    if core is None or key == RENDERER or not hasattr(core, "change_variable"):
        return False
    core.change_variable(key, value)
    return True


__all__ = ["consoles", "has_page", "offered_values", "renderer_choices", "saved", "set_choice", "reset", "renderer_choice", "rows", "step", "graphics_card", "auto_choices",
           "known_list", "keep_list", "reading", "read_list_in_background", "apply_to_core", "change_live", "picture_choice", "PICTURE_OPTIONS",
           "RENDERER", "DIRECTX_11", "OPENGL", "SOFTWARE"]
