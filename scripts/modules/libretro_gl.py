"""Graphics-card drawing for the libretro cores that ask for it (RETRO_ENVIRONMENT_SET_HW_RENDER).

Owns: one hidden OpenGL window made through the SDL library pygame already
loaded, an OpenGL context for each game, the off-screen picture the core draws
into (a framebuffer with its colour and depth/stencil buffers), and the copy of
each finished picture back into memory, right side up, as XRGB8888 rows.
Does not own: the libretro environment answers, when a context is made or taken
down, or what is done with a finished picture (libretro_core.py).

WARNING: an OpenGL context is current on one thread at a time. Every use goes
through `using()`, which makes it current on the calling thread and releases it
afterwards, so the core can run on the launch thread, the screen thread or a
save-state thread without two of them holding it at once; the app's own window
is never touched.
"""
import ctypes
import ctypes.util
import glob
import logging
import os
import threading

log = logging.getLogger(__name__)

try:
    import performance_governor as _governor
except Exception as _governor_import_error:
    logging.getLogger(__name__).warning("[GAME GPU] could not import performance_governor, using the fallback values written in libretro_gl.py: %s", _governor_import_error)
    _governor = None

try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Constants
# ============================================================================

RETRO_HW_CONTEXT_NONE = 0
RETRO_HW_CONTEXT_OPENGL = 1
RETRO_HW_CONTEXT_OPENGLES2 = 2
RETRO_HW_CONTEXT_OPENGL_CORE = 3
RETRO_HW_CONTEXT_OPENGLES3 = 4
RETRO_HW_CONTEXT_OPENGLES_VERSION = 5
RETRO_HW_CONTEXT_VULKAN = 6
RETRO_HW_CONTEXT_D3D11 = 7
RETRO_HW_CONTEXT_D3D10 = 8
RETRO_HW_CONTEXT_D3D12 = 9
RETRO_HW_CONTEXT_D3D9 = 10
CONTEXT_NAMES = {0: "none", 1: "OpenGL", 2: "OpenGL ES 2", 3: "OpenGL core", 4: "OpenGL ES 3", 5: "OpenGL ES (versioned)",
                 6: "Vulkan", 7: "Direct3D 11", 8: "Direct3D 10", 9: "Direct3D 12", 10: "Direct3D 9"}
# WARNING: only desktop OpenGL is offered; every graphics-card core the app runs (Flycast, Dolphin, LRPS2) can draw with it, and the others are answered no so the core moves on to OpenGL.
SUPPORTED_CONTEXTS = (RETRO_HW_CONTEXT_OPENGL, RETRO_HW_CONTEXT_OPENGL_CORE)

# WARNING: the fallback values below must match GAME_GPU_GL_MAJOR, GAME_GPU_GL_MINOR and GAME_GPU_MAX_SIDE in performance_governor.py; they are used only when that module fails to import.
GL_MAJOR = int(getattr(_governor, "GAME_GPU_GL_MAJOR", 3)) if _governor is not None else 3
GL_MINOR = int(getattr(_governor, "GAME_GPU_GL_MINOR", 3)) if _governor is not None else 3
# WARNING: the fallback list below must match GAME_GPU_GL_CORE_VERSIONS in performance_governor.py; it is used only when that module fails to import.
GL_CORE_VERSIONS_NEWEST_FIRST = tuple(tuple(v) for v in getattr(_governor, "GAME_GPU_GL_CORE_VERSIONS", ((4, 6), (4, 5), (4, 3), (4, 1), (4, 0)))) if _governor is not None else ((4, 6), (4, 5), (4, 3), (4, 1), (4, 0))
MAX_SIDE = int(getattr(_governor, "GAME_GPU_MAX_SIDE", 4096)) if _governor is not None else 4096

_SDL_INIT_VIDEO = 0x20
_SDL_WINDOW_OPENGL = 0x2
_SDL_WINDOW_HIDDEN = 0x8
_SDL_GL_DEPTH_SIZE = 6
_SDL_GL_STENCIL_SIZE = 7
_SDL_GL_CONTEXT_MAJOR_VERSION = 17
_SDL_GL_CONTEXT_MINOR_VERSION = 18
_SDL_GL_CONTEXT_PROFILE_MASK = 21
_SDL_GL_CONTEXT_PROFILE_CORE = 0x1
_SDL_GL_CONTEXT_PROFILE_COMPATIBILITY = 0x2

_GL_FRAMEBUFFER = 0x8D40
_GL_READ_FRAMEBUFFER = 0x8CA8
_GL_RENDERBUFFER = 0x8D41
_GL_COLOR_ATTACHMENT0 = 0x8CE0
_GL_DEPTH_ATTACHMENT = 0x8D00
_GL_DEPTH_STENCIL_ATTACHMENT = 0x821A
_GL_RGBA8 = 0x8058
_GL_DEPTH24_STENCIL8 = 0x88F0
_GL_DEPTH_COMPONENT24 = 0x81A6
_GL_FRAMEBUFFER_COMPLETE = 0x8CD5
_GL_BGRA = 0x80E1
_GL_UNSIGNED_BYTE = 0x1401
_GL_PACK_ALIGNMENT = 0x0D05
_GL_VENDOR = 0x1F00
_GL_RENDERER = 0x1F01
_GL_VERSION = 0x1F02
_GL_NO_ERROR = 0
# WARNING: the fallback number below must match GAME_GPU_GL_ERRORS_CLEARED_MAX in performance_governor.py; it is used only when that module fails to import.
_GL_ERRORS_CLEARED_MAX = _governor.GAME_GPU_GL_ERRORS_CLEARED_MAX if _governor is not None else 16
_GL_PIXEL_PACK_BUFFER = 0x88EB
_GL_PIXEL_PACK_BUFFER_BINDING = 0x88ED
_GL_STREAM_READ = 0x88E1
_GL_MAP_READ_BIT = 0x0001

GET_PROC_ADDRESS_CB = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_char_p)
GET_CURRENT_FRAMEBUFFER_CB = ctypes.CFUNCTYPE(ctypes.c_size_t)


# ============================================================================
# SECTION: SDL, through the library pygame loaded
# ============================================================================

_sdl_lock = threading.Lock()
_sdl_state = {"lib": None, "window": None, "tried": False, "reason": ""}


def _sdl_library_path():
    """The SDL2 library pygame uses: SDL2.dll in pygame's folder on Windows, pygame.libs/libSDL2-*.so* (pygame_ce.libs for pygame-ce) in a Linux wheel, else the system's."""
    try:
        import pygame
        here = os.path.dirname(os.path.abspath(pygame.__file__))
    except Exception as exc:
        _log_swallowed("_sdl_library_path: finding pygame's folder", exc)
        here = ""
    candidates = [os.path.join(here, "SDL2.dll")] if here else []
    if here:
        for libs in ("pygame.libs", "pygame_ce.libs"):
            candidates += sorted(glob.glob(os.path.join(os.path.dirname(here), libs, "libSDL2-2*.so*")))
        candidates += sorted(glob.glob(os.path.join(here, ".dylibs", "libSDL2*.dylib")))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return ctypes.util.find_library("SDL2")


def _sdl():
    """pygame's SDL2 library with the functions this module calls given their types; None (and the reason saved) when it cannot be loaded."""
    if _sdl_state["lib"] is not None:
        return _sdl_state["lib"]
    path = _sdl_library_path()
    if not path:
        _sdl_state["reason"] = "pygame's SDL2 library was not found"
        return None
    try:
        lib = ctypes.CDLL(path)
    except OSError as exc:
        _sdl_state["reason"] = "pygame's SDL2 library could not be loaded from %s: %s" % (path, exc)
        return None
    lib.SDL_WasInit.argtypes = [ctypes.c_uint32]; lib.SDL_WasInit.restype = ctypes.c_uint32
    lib.SDL_InitSubSystem.argtypes = [ctypes.c_uint32]; lib.SDL_InitSubSystem.restype = ctypes.c_int
    lib.SDL_GetError.argtypes = []; lib.SDL_GetError.restype = ctypes.c_char_p
    lib.SDL_CreateWindow.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
    lib.SDL_CreateWindow.restype = ctypes.c_void_p
    lib.SDL_DestroyWindow.argtypes = [ctypes.c_void_p]; lib.SDL_DestroyWindow.restype = None
    lib.SDL_GL_SetAttribute.argtypes = [ctypes.c_int, ctypes.c_int]; lib.SDL_GL_SetAttribute.restype = ctypes.c_int
    lib.SDL_GL_ResetAttributes.argtypes = []; lib.SDL_GL_ResetAttributes.restype = None
    lib.SDL_GL_CreateContext.argtypes = [ctypes.c_void_p]; lib.SDL_GL_CreateContext.restype = ctypes.c_void_p
    lib.SDL_GL_DeleteContext.argtypes = [ctypes.c_void_p]; lib.SDL_GL_DeleteContext.restype = None
    lib.SDL_GL_MakeCurrent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]; lib.SDL_GL_MakeCurrent.restype = ctypes.c_int
    lib.SDL_GL_GetProcAddress.argtypes = [ctypes.c_char_p]; lib.SDL_GL_GetProcAddress.restype = ctypes.c_void_p
    _sdl_state["lib"] = lib
    return lib


def _sdl_error(lib):
    try:
        return (lib.SDL_GetError() or b"").decode("utf-8", "replace") or "no reason given"
    except Exception as exc:
        _log_swallowed("_sdl_error: reading SDL's reason", exc)
        return "no reason given"


def _hidden_window():
    """The one hidden OpenGL window every game's context draws through, made the first time it is needed and kept until the app quits; None when it cannot be made (the reason is in last_reason())."""
    with _sdl_lock:
        if _sdl_state["window"]:
            return _sdl_state["window"]
        lib = _sdl()
        if lib is None:
            return None
        if not lib.SDL_WasInit(_SDL_INIT_VIDEO) and lib.SDL_InitSubSystem(_SDL_INIT_VIDEO) != 0:
            _sdl_state["reason"] = "SDL's video could not be started: %s" % _sdl_error(lib)
            return None
        window = lib.SDL_CreateWindow(b"Retro TV game drawing", 0, 0, 16, 16, _SDL_WINDOW_OPENGL | _SDL_WINDOW_HIDDEN)
        if not window:
            _sdl_state["reason"] = "the hidden OpenGL window could not be made: %s" % _sdl_error(lib)
            return None
        _sdl_state["window"] = window
        log.info("[GAME GPU] the hidden window the game cores draw through was made")
        return window


def last_reason():
    """Why the last attempt to reach SDL or make the hidden window failed; empty when none did."""
    return _sdl_state["reason"]


# ============================================================================
# SECTION: One game's OpenGL context and the picture its core draws into
# ============================================================================

class GLContext:
    """The OpenGL context one game's core draws with, and the framebuffer it draws into."""

    grows = True

    def __init__(self, context_type, major, minor, depth, stencil, bottom_left_origin):
        self.context_type = int(context_type)
        self.major = int(major or 0)
        self.minor = int(minor or 0)
        self.depth = bool(depth)
        self.stencil = bool(stencil)
        self.bottom_left_origin = bool(bottom_left_origin)
        self.context = None
        self.window = None
        self.fbo = 0
        self.color_rb = 0
        self.depth_rb = 0
        self.size = (0, 0)
        self.info = ""
        self._gl = {}
        self._lock = threading.RLock()
        self._depth = 0
        self._readback = None
        self._pbos = [0, 0]
        self._pbo_bytes = [0, 0]
        self._slot = 1
        self._slot_frames = [None, None]
        # WARNING: these two ctypes callbacks are handed to the core; they must stay referenced for as long as the core can call them.
        self.get_proc_address_cb = GET_PROC_ADDRESS_CB(self._get_proc_address)
        self.get_current_framebuffer_cb = GET_CURRENT_FRAMEBUFFER_CB(self._get_current_framebuffer)

    def describe_request(self):
        """The context the core asked for, in words, for the log."""
        return "%s %d.%d%s%s%s" % (CONTEXT_NAMES.get(self.context_type, "type %d" % self.context_type), self.major, self.minor,
                                   ", depth" if self.depth else "", ", stencil" if self.stencil else "",
                                   ", bottom-left origin" if self.bottom_left_origin else "")

    def _versions_to_try(self):
        """(major, minor, profile) to ask SDL for in turn: for a core profile the newest version first, down to the core's own version (at least GL_MAJOR.GL_MINOR)."""
        # WARNING: owner 2026-12-03, send_logs22: the PS2 core asked for OpenGL core 3.3, the Intel Arc driver gave exactly 3.3, and 18 of the core's shaders failed ("'readonly' : reserved word", a 4.3 word), so it handed over no picture; the newest version is asked for first, as RetroArch's drivers end up with.
        if self.context_type == RETRO_HW_CONTEXT_OPENGL_CORE:
            asked = max((self.major, self.minor), (GL_MAJOR, GL_MINOR))
            tries = [(major, minor, _SDL_GL_CONTEXT_PROFILE_CORE) for major, minor in GL_CORE_VERSIONS_NEWEST_FIRST if (major, minor) > asked]
            tries.append((asked[0], asked[1], _SDL_GL_CONTEXT_PROFILE_CORE))
            return tries
        return [(max(self.major, 2), self.minor if self.major >= 2 else 0, _SDL_GL_CONTEXT_PROFILE_COMPATIBILITY),
                (2, 1, _SDL_GL_CONTEXT_PROFILE_COMPATIBILITY)]

    def create(self):
        """Makes the context on the calling thread; True when it was made (it is then not current anywhere). Each failure is logged."""
        lib = _sdl()
        window = _hidden_window()
        if lib is None or window is None:
            log.warning("[GAME GPU] no OpenGL context for %s: %s", self.describe_request(), last_reason())
            return False
        tried = []
        with _sdl_lock:
            for major, minor, profile in self._versions_to_try():
                lib.SDL_GL_ResetAttributes()
                lib.SDL_GL_SetAttribute(_SDL_GL_CONTEXT_MAJOR_VERSION, major)
                lib.SDL_GL_SetAttribute(_SDL_GL_CONTEXT_MINOR_VERSION, minor)
                lib.SDL_GL_SetAttribute(_SDL_GL_CONTEXT_PROFILE_MASK, profile)
                lib.SDL_GL_SetAttribute(_SDL_GL_DEPTH_SIZE, 0)
                lib.SDL_GL_SetAttribute(_SDL_GL_STENCIL_SIZE, 0)
                context = lib.SDL_GL_CreateContext(window)
                if context:
                    self.context, self.window = context, window
                    break
                tried.append("%d.%d %s: %s" % (major, minor, "core" if profile == _SDL_GL_CONTEXT_PROFILE_CORE else "compatibility", _sdl_error(lib)))
            lib.SDL_GL_ResetAttributes()
        if not self.context:
            log.warning("[GAME GPU] no OpenGL context for %s: the graphics driver refused every version tried (%s)", self.describe_request(), "; ".join(tried))
            return False
        try:
            self._load_gl()
            self.info = "OpenGL %s on %s (%s)" % (self._gl_string(_GL_VERSION), self._gl_string(_GL_RENDERER), self._gl_string(_GL_VENDOR))
        except Exception as exc:
            log.warning("[GAME GPU] the OpenGL context was made but its functions could not be reached: %s", exc)
            self.destroy()
            return False
        finally:
            lib.SDL_GL_MakeCurrent(self.window, None)
        log.info("[GAME GPU] context made for %s: %s", self.describe_request(), self.info)
        return True

    def _load_gl(self):
        """Fetches the OpenGL functions this module calls; the context must be current."""
        types = {
            "glGetString": (ctypes.c_char_p, [ctypes.c_uint]),
            "glGetError": (ctypes.c_uint, []),
            "glGenFramebuffers": (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
            "glDeleteFramebuffers": (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
            "glBindFramebuffer": (None, [ctypes.c_uint, ctypes.c_uint]),
            "glGenRenderbuffers": (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
            "glDeleteRenderbuffers": (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
            "glBindRenderbuffer": (None, [ctypes.c_uint, ctypes.c_uint]),
            "glRenderbufferStorage": (None, [ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_int]),
            "glFramebufferRenderbuffer": (None, [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]),
            "glCheckFramebufferStatus": (ctypes.c_uint, [ctypes.c_uint]),
            "glPixelStorei": (None, [ctypes.c_uint, ctypes.c_int]),
            "glReadPixels": (None, [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]),
        }
        for name, (restype, argtypes) in types.items():
            address = self._get_proc_address(name.encode("ascii"))
            if not address:
                raise OSError("%s is missing" % name)
            self._gl[name] = ctypes.CFUNCTYPE(restype, *argtypes)(address)
        optional = {
            "glGenBuffers": (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
            "glDeleteBuffers": (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
            "glBindBuffer": (None, [ctypes.c_uint, ctypes.c_uint]),
            "glBufferData": (None, [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint]),
            "glMapBufferRange": (ctypes.c_void_p, [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t, ctypes.c_uint]),
            "glUnmapBuffer": (ctypes.c_ubyte, [ctypes.c_uint]),
            "glGetIntegerv": (None, [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]),
            "glFlush": (None, []),
        }
        found = {}
        for name, (restype, argtypes) in optional.items():
            address = self._get_proc_address(name.encode("ascii"))
            if address:
                found[name] = ctypes.CFUNCTYPE(restype, *argtypes)(address)
        if len(found) == len(optional):
            self._gl.update(found)
        else:
            log.warning("[GAME GPU] OpenGL has no pixel buffers (%s missing): each picture is read with the processor waiting for the card",
                        ", ".join(sorted(set(optional) - set(found))))

    def _gl_string(self, which):
        value = self._gl["glGetString"](which)
        return value.decode("utf-8", "replace") if value else "?"

    def _get_proc_address(self, name):
        """The address of an OpenGL function, for the core and for this module; 0 when the driver has none."""
        try:
            return _sdl().SDL_GL_GetProcAddress(name) or 0
        except Exception as exc:
            _log_swallowed("GLContext._get_proc_address: asking SDL for %r" % (name,), exc)
            return 0

    def _get_current_framebuffer(self):
        return int(self.fbo)

    def using(self):
        """A `with` block in which the context is current on the calling thread; it is released when the outermost block ends."""
        return _Current(self)

    def ensure_framebuffer(self, width, height):
        """Makes, or makes again at a new size, the framebuffer the core draws into; the context must be current. True when it is complete."""
        width, height = max(1, min(int(width), MAX_SIDE)), max(1, min(int(height), MAX_SIDE))
        if self.fbo and self.size == (width, height):
            return True
        gl = self._gl
        self._delete_framebuffer()
        fbo, color, depth = ctypes.c_uint(0), ctypes.c_uint(0), ctypes.c_uint(0)
        gl["glGenFramebuffers"](1, ctypes.byref(fbo))
        gl["glBindFramebuffer"](_GL_FRAMEBUFFER, fbo.value)
        gl["glGenRenderbuffers"](1, ctypes.byref(color))
        gl["glBindRenderbuffer"](_GL_RENDERBUFFER, color.value)
        gl["glRenderbufferStorage"](_GL_RENDERBUFFER, _GL_RGBA8, width, height)
        gl["glFramebufferRenderbuffer"](_GL_FRAMEBUFFER, _GL_COLOR_ATTACHMENT0, _GL_RENDERBUFFER, color.value)
        if self.depth or self.stencil:
            gl["glGenRenderbuffers"](1, ctypes.byref(depth))
            gl["glBindRenderbuffer"](_GL_RENDERBUFFER, depth.value)
            if self.stencil:
                gl["glRenderbufferStorage"](_GL_RENDERBUFFER, _GL_DEPTH24_STENCIL8, width, height)
                gl["glFramebufferRenderbuffer"](_GL_FRAMEBUFFER, _GL_DEPTH_STENCIL_ATTACHMENT, _GL_RENDERBUFFER, depth.value)
            else:
                gl["glRenderbufferStorage"](_GL_RENDERBUFFER, _GL_DEPTH_COMPONENT24, width, height)
                gl["glFramebufferRenderbuffer"](_GL_FRAMEBUFFER, _GL_DEPTH_ATTACHMENT, _GL_RENDERBUFFER, depth.value)
        gl["glBindRenderbuffer"](_GL_RENDERBUFFER, 0)
        status = gl["glCheckFramebufferStatus"](_GL_FRAMEBUFFER)
        self.fbo, self.color_rb, self.depth_rb, self.size = fbo.value, color.value, depth.value, (width, height)
        if status != _GL_FRAMEBUFFER_COMPLETE:
            log.warning("[GAME GPU] the %dx%d picture the core draws into is not complete (status 0x%X)", width, height, status)
            self._delete_framebuffer()
            return False
        log.info("[GAME GPU] the picture the core draws into is %dx%d%s", width, height,
                 " with depth and stencil" if self.stencil else (" with depth" if self.depth else ""))
        return True

    def _delete_framebuffer(self):
        gl = self._gl
        if self.fbo:
            gl["glBindFramebuffer"](_GL_FRAMEBUFFER, 0)
            gl["glDeleteFramebuffers"](1, ctypes.byref(ctypes.c_uint(self.fbo)))
        for rb in (self.color_rb, self.depth_rb):
            if rb:
                gl["glDeleteRenderbuffers"](1, ctypes.byref(ctypes.c_uint(rb)))
        self.fbo, self.color_rb, self.depth_rb, self.size = 0, 0, 0, (0, 0)

    @property
    def can_keep(self):
        """True when this OpenGL has pixel buffers, so a picture can be kept on the card and read later."""
        return "glMapBufferRange" in self._gl

    def _read_area(self, width, height):
        """The width, height and first row to read for a picture of width x height; None when there is nothing to read."""
        width, height = min(int(width), self.size[0]), min(int(height), self.size[1])
        if not self.fbo or width <= 0 or height <= 0:
            return None
        # WARNING: the core draws its picture at the framebuffer's bottom-left corner when bottom_left_origin is set (the OpenGL way), so it is read from row 0 and turned right side up; otherwise its top rows are the framebuffer's top rows.
        y = 0 if self.bottom_left_origin else self.size[1] - height
        return width, height, y

    def _clear_core_errors(self):
        """Reads away the error flags the core left (each read gives one and clears it), so the check after a read is about that read; returns how many there were."""
        # WARNING: Wine test 2026-12-18 (Flycast on Mesa, the owner's Dreamcast BIOS): an error the core's own drawing left was read after glReadPixels as the read's, and every picture was thrown away ("glReadPixels into a pixel buffer failed (OpenGL error 0x502)").
        gl = self._gl
        cleared = 0
        while cleared < _GL_ERRORS_CLEARED_MAX and gl["glGetError"]() != _GL_NO_ERROR:
            cleared += 1
        return cleared

    def _read_now(self, width, height):
        """The picture read with glReadPixels into the processor's memory, waiting for the card; for a driver with no pixel buffers."""
        import numpy as np
        area = self._read_area(width, height)
        if area is None:
            return None
        width, height, y = area
        if self._readback is None or self._readback.shape != (height, width, 4):
            self._readback = np.empty((height, width, 4), dtype=np.uint8)
        gl = self._gl
        self._clear_core_errors()
        gl["glBindFramebuffer"](_GL_READ_FRAMEBUFFER, self.fbo)
        gl["glPixelStorei"](_GL_PACK_ALIGNMENT, 1)
        gl["glReadPixels"](0, y, width, height, _GL_BGRA, _GL_UNSIGNED_BYTE, self._readback.ctypes.data_as(ctypes.c_void_p))
        error = gl["glGetError"]()
        if error != _GL_NO_ERROR:
            raise OSError("glReadPixels failed (OpenGL error 0x%X)" % error)
        return np.ascontiguousarray(self._readback[::-1])

    def keep_frame(self, width, height):
        """Starts copying the finished picture into the next of two pixel buffers on the card, without waiting; the slot it went into, or None when there is no picture or no pixel buffers. The context must be current."""
        gl = self._gl
        if "glMapBufferRange" not in gl:
            return None
        area = self._read_area(width, height)
        if area is None:
            return None
        width, height, y = area
        slot = 1 - self._slot
        size = width * height * 4
        self._clear_core_errors()
        held = ctypes.c_int(0)
        gl["glGetIntegerv"](_GL_PIXEL_PACK_BUFFER_BINDING, ctypes.byref(held))
        if not self._pbos[slot]:
            name = ctypes.c_uint(0)
            gl["glGenBuffers"](1, ctypes.byref(name))
            self._pbos[slot] = name.value
        gl["glBindBuffer"](_GL_PIXEL_PACK_BUFFER, self._pbos[slot])
        try:
            if self._pbo_bytes[slot] != size:
                gl["glBufferData"](_GL_PIXEL_PACK_BUFFER, size, None, _GL_STREAM_READ)
                self._pbo_bytes[slot] = size
            gl["glBindFramebuffer"](_GL_READ_FRAMEBUFFER, self.fbo)
            gl["glPixelStorei"](_GL_PACK_ALIGNMENT, 1)
            gl["glReadPixels"](0, y, width, height, _GL_BGRA, _GL_UNSIGNED_BYTE, None)
            error = gl["glGetError"]()
            if error != _GL_NO_ERROR:
                raise OSError("glReadPixels into a pixel buffer failed (OpenGL error 0x%X)" % error)
        finally:
            gl["glBindBuffer"](_GL_PIXEL_PACK_BUFFER, held.value)
        # WARNING: owner 2026-12-03 (the PS2's DirectX 11 read waited for the card until it was flushed, 522el): Flush sends the copy to the card now, so the buffer read a frame later is finished.
        gl["glFlush"]()
        self._slot = slot
        self._slot_frames[slot] = (width, height)
        return slot

    def _map_slot(self, slot):
        """The picture in one pixel buffer as XRGB8888 rows right side up, copied out so the buffer can be used again."""
        import numpy as np
        gl = self._gl
        width, height = self._slot_frames[slot]
        size = width * height * 4
        held = ctypes.c_int(0)
        gl["glGetIntegerv"](_GL_PIXEL_PACK_BUFFER_BINDING, ctypes.byref(held))
        gl["glBindBuffer"](_GL_PIXEL_PACK_BUFFER, self._pbos[slot])
        try:
            address = gl["glMapBufferRange"](_GL_PIXEL_PACK_BUFFER, 0, size, _GL_MAP_READ_BIT)
            if not address:
                raise OSError("a pixel buffer could not be mapped for reading (OpenGL error 0x%X)" % gl["glGetError"]())
            try:
                raw = (ctypes.c_uint8 * size).from_address(address)
                rows = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 4))
                return np.ascontiguousarray(rows[::-1])
            finally:
                gl["glUnmapBuffer"](_GL_PIXEL_PACK_BUFFER)
        finally:
            gl["glBindBuffer"](_GL_PIXEL_PACK_BUFFER, held.value)

    def read_kept(self):
        """The newest picture kept by keep_frame as XRGB8888 rows; None when none was kept."""
        if self._slot_frames[self._slot] is None:
            return None
        return self._map_slot(self._slot)

    def read_frame(self, width, height):
        """The picture to show as XRGB8888 rows right side up (4 bytes a pixel, no padding); the context must be current. Through pixel buffers the one the core just finished is kept first and the one kept before it is read when GAME_GPU_READ_ONE_FRAME_LATE is on, else the new one; with no pixel buffers it is read at once. None when nothing could be read."""
        slot = self.keep_frame(width, height)
        if slot is None:
            if "glMapBufferRange" in self._gl:
                return None
            return self._read_now(width, height)
        late = _governor.GAME_GPU_READ_ONE_FRAME_LATE if _governor is not None else True
        older = 1 - slot
        if late and self._slot_frames[older] is not None:
            return self._map_slot(older)
        return self._map_slot(slot)

    def _delete_pixel_buffers(self):
        gl = self._gl
        for slot, name in enumerate(self._pbos):
            if name and "glDeleteBuffers" in gl:
                gl["glDeleteBuffers"](1, ctypes.byref(ctypes.c_uint(name)))
            self._pbos[slot], self._pbo_bytes[slot] = 0, 0
        self._slot_frames = [None, None]

    def destroy(self):
        """Frees the framebuffer and the context; safe to call twice."""
        if not self.context:
            return
        lib = _sdl()
        try:
            with self.using():
                if self._gl:
                    self._delete_pixel_buffers()
                    self._delete_framebuffer()
        except Exception as exc:
            _log_swallowed("GLContext.destroy: freeing the framebuffer", exc)
        try:
            lib.SDL_GL_DeleteContext(self.context)
        except Exception as exc:
            _log_swallowed("GLContext.destroy: deleting the context", exc)
        self.context = None
        self._gl = {}
        self._readback = None
        log.info("[GAME GPU] context freed")


class _Current:
    """GLContext.using(): makes the context current on entry and releases it when the outermost `with` on this thread ends."""

    def __init__(self, ctx):
        self.ctx = ctx

    def __enter__(self):
        ctx = self.ctx
        ctx._lock.acquire()
        if ctx._depth == 0:
            if not ctx.context or _sdl().SDL_GL_MakeCurrent(ctx.window, ctx.context) != 0:
                ctx._lock.release()
                raise OSError("the game's OpenGL context could not be made current: %s" % (_sdl_error(_sdl()) if ctx.context else "it was freed"))
        ctx._depth += 1
        return ctx

    def __exit__(self, *exc):
        ctx = self.ctx
        ctx._depth -= 1
        try:
            if ctx._depth == 0 and ctx.context:
                _sdl().SDL_GL_MakeCurrent(ctx.window, None)
        finally:
            ctx._lock.release()
        return False


__all__ = ["GLContext", "SUPPORTED_CONTEXTS", "CONTEXT_NAMES", "RETRO_HW_CONTEXT_OPENGL", "RETRO_HW_CONTEXT_OPENGL_CORE",
           "RETRO_HW_CONTEXT_NONE", "last_reason"]
