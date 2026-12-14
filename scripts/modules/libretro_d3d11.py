"""DirectX 11 drawing for the libretro cores that ask for it (RETRO_HW_CONTEXT_D3D11).

Owns: the DirectX 11 device and immediate context one game's core draws with, the
retro_hw_render_interface_d3d11 handed to the core, and the copy of each finished
picture (the texture the core binds to pixel-shader slot 0 before it hands the frame
over, the way RetroArch reads it) back into memory as XRGB8888 rows.
Does not own: the libretro environment answers, when a device is made or taken down,
or the OpenGL path (libretro_core.py, libretro_gl.py). The COM call helpers and the
DirectX structures come from d3d11_gpu_core.py, the one copy of them.

Windows only: elsewhere `available()` is False and the cores are offered OpenGL.
"""
import ctypes
import logging
import sys
import threading

log = logging.getLogger(__name__)

try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)

try:
    import performance_governor as _gov
except Exception as _caught:
    _log_swallowed("module: import performance_governor as _gov", _caught)
    _gov = None

_core = None
_import_reason = ""
if sys.platform == "win32":
    try:
        import d3d11_gpu_core as _core
    except Exception as _core_import_error:
        _import_reason = "d3d11_gpu_core.py could not be imported: %s" % _core_import_error
else:
    _import_reason = "DirectX 11 is on Windows only"


# ============================================================================
# SECTION: Constants
# ============================================================================

RETRO_HW_CONTEXT_D3D11 = 7
RETRO_HW_RENDER_INTERFACE_D3D11 = 3
RETRO_HW_RENDER_INTERFACE_D3D11_VERSION = 1

_D3D_DRIVER_TYPE_HARDWARE = 1
_D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
_D3D11_SDK_VERSION = 7
# WARNING: owner 2026-12-03 ("next step is fixing directX 11"): a core builds its shaders for the feature level it is handed (the PS2 core: shader model 5.1 at 11.1), and DirectX 11 refuses shader model 5.1, so on an 11.1 device the PS2 core made no device and drew nothing ("GS: no device could be created on the frontend's context (type 7)"). The device goes no higher than 11.0, as RetroArch's own and standalone PCSX2's do; cores still reach the 11.1 interfaces (ID3D11Device1) through it.
_FEATURE_LEVELS = (0xB000, 0xA100, 0xA000)
_D3D11_USAGE_DEFAULT = 0
_D3D11_USAGE_STAGING = 3
_D3D11_CPU_ACCESS_READ = 0x20000
_D3D11_MAP_READ = 1

_DXGI_FORMAT_R8G8B8A8_UNORM = 28
_DXGI_FORMAT_R8G8B8A8_UNORM_SRGB = 29
_DXGI_FORMAT_B8G8R8A8_UNORM = 87
_DXGI_FORMAT_B8G8R8X8_UNORM = 88
_DXGI_FORMAT_B8G8R8A8_UNORM_SRGB = 91
_DXGI_FORMAT_B8G8R8X8_UNORM_SRGB = 93
_BGRA_FORMATS = (_DXGI_FORMAT_B8G8R8A8_UNORM, _DXGI_FORMAT_B8G8R8X8_UNORM, _DXGI_FORMAT_B8G8R8A8_UNORM_SRGB, _DXGI_FORMAT_B8G8R8X8_UNORM_SRGB)
_RGBA_FORMATS = (_DXGI_FORMAT_R8G8B8A8_UNORM, _DXGI_FORMAT_R8G8B8A8_UNORM_SRGB)

# WARNING: a wrong slot number calls a different method and can crash the app; slots follow the d3d11.h / dxgi.h method order (IUnknown 0-2, ID3D11DeviceChild 3-6).
_QUERY_INTERFACE = 0
_DEV_CreateTexture2D = 5
_CTX_Map = 14
_CTX_Unmap = 15
_CTX_CopySubresourceRegion = 46
_CTX_ResolveSubresource = 57
_CTX_PSGetShaderResources = 73
_CTX_ClearState = 110
_CTX_Flush = 111
_VIEW_GetResource = 7
_TEX2D_GetDesc = 10
_DXGIDEVICE_GetAdapter = 7
_ADAPTER_GetDesc = 8

D3DCOMPILE_FN = ctypes.c_void_p


class retro_hw_render_interface_d3d11(ctypes.Structure):
    _fields_ = [
        ("interface_type",    ctypes.c_int),
        ("interface_version", ctypes.c_uint),
        ("handle",            ctypes.c_void_p),
        ("device",            ctypes.c_void_p),
        ("context",           ctypes.c_void_p),
        ("featureLevel",      ctypes.c_int),
        ("D3DCompile",        ctypes.c_void_p),
    ]


class _D3D11_BOX(ctypes.Structure):
    _fields_ = [("left", ctypes.c_uint), ("top", ctypes.c_uint), ("front", ctypes.c_uint),
                ("right", ctypes.c_uint), ("bottom", ctypes.c_uint), ("back", ctypes.c_uint)]


_state = {"failed": ""}


def available():
    """True when this PC can be offered DirectX 11: Windows, the shared DirectX helpers import, and no device has failed to start this session."""
    return _core is not None and not _state["failed"]


def unavailable_reason():
    """Why DirectX 11 is not offered; empty when it is."""
    return _state["failed"] or _import_reason


def mark_failed(reason):
    """A DirectX 11 device failed to start: later games this session are offered OpenGL straight away."""
    _state["failed"] = str(reason or "it failed to start")


# ============================================================================
# SECTION: One game's DirectX 11 device and the copy of its finished pictures
# ============================================================================

class D3D11Context:
    """The DirectX 11 device one game's core draws with; the same calls as libretro_gl.GLContext where libretro_core.py uses them."""

    grows = False

    def __init__(self, context_type, major, minor, depth, stencil, bottom_left_origin):
        self.context_type = int(context_type)
        self.major = int(major or 11)
        self.minor = int(minor or 0)
        self.device = ctypes.c_void_p()
        self.context = ctypes.c_void_p()
        self.feature_level = ctypes.c_int(0)
        self.info = ""
        self.size = (0, 0)
        self.interface = retro_hw_render_interface_d3d11()
        self._compiler = None
        self._stagings = (ctypes.c_void_p(), ctypes.c_void_p())
        self._staging_key_0 = None
        self._staging_key_1 = None
        self._slot = 1
        self._slot_frames = [None, None]
        self._resolve = ctypes.c_void_p()
        self._resolve_key = None
        self._lock = threading.RLock()
        self._readback = None
        self.get_proc_address_cb = None
        self.get_current_framebuffer_cb = None

    def describe_request(self):
        """The context the core asked for, in words, for the log."""
        return "Direct3D 11 %d.%d" % (self.major, self.minor)

    def create(self):
        """Makes the device and immediate context on the default graphics adapter and fills the interface the core asks for; True when made. Each failure is logged and remembered (mark_failed)."""
        if _core is None:
            log.warning("[GAME GPU] no DirectX 11 device: %s", _import_reason)
            return False
        try:
            d3d11 = ctypes.WinDLL("d3d11.dll")
            create = d3d11.D3D11CreateDevice
            create.restype = ctypes.c_long
            create.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                               ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_void_p)]
            arr = (ctypes.c_int * len(_FEATURE_LEVELS))(*_FEATURE_LEVELS)
            hr = create(None, _D3D_DRIVER_TYPE_HARDWARE, None, _D3D11_CREATE_DEVICE_BGRA_SUPPORT, arr, len(_FEATURE_LEVELS), _D3D11_SDK_VERSION,
                        ctypes.byref(self.device), ctypes.byref(self.feature_level), ctypes.byref(self.context))
            if hr is None or hr < 0 or not self.device.value or not self.context.value:
                raise OSError("D3D11CreateDevice failed (%s)" % _core.describe_hr(hr if hr is not None else -1))
            self._compiler = ctypes.WinDLL("d3dcompiler_47.dll")
            compile_address = ctypes.cast(self._compiler.D3DCompile, ctypes.c_void_p).value
            if not compile_address:
                raise OSError("d3dcompiler_47.dll has no D3DCompile")
        except Exception as exc:
            reason = "the DirectX 11 device could not be made: %s" % exc
            log.warning("[GAME GPU] %s", reason)
            mark_failed(reason)
            self.destroy()
            return False
        self.interface.interface_type = RETRO_HW_RENDER_INTERFACE_D3D11
        self.interface.interface_version = RETRO_HW_RENDER_INTERFACE_D3D11_VERSION
        self.interface.handle = None
        self.interface.device = self.device.value
        self.interface.context = self.context.value
        self.interface.featureLevel = self.feature_level.value
        self.interface.D3DCompile = compile_address
        self.info = "Direct3D 11 feature level %d.%d on %s" % ((self.feature_level.value >> 12) & 0xF, (self.feature_level.value >> 8) & 0xF, self._adapter_name())
        log.info("[GAME GPU] device made for %s: %s", self.describe_request(), self.info)
        return True

    def _adapter_name(self):
        """The graphics adapter the device runs on, for the log; "an unnamed adapter" when it cannot be read."""
        dxgi_device, adapter = ctypes.c_void_p(), ctypes.c_void_p()
        try:
            iid = _core._guid(0x54EC77FA, 0x1377, 0x44E6, (0x8C, 0x32, 0x88, 0xFD, 0x5F, 0x44, 0xC8, 0x4C))
            if _core.call(self.device, _QUERY_INTERFACE, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p], ctypes.byref(iid), ctypes.byref(dxgi_device)) < 0:
                return "an unnamed adapter"
            if _core.call(dxgi_device, _DXGIDEVICE_GetAdapter, ctypes.c_long, [ctypes.c_void_p], ctypes.byref(adapter)) < 0:
                return "an unnamed adapter"
            desc = _core.DXGI_ADAPTER_DESC1()
            if _core.call(adapter, _ADAPTER_GetDesc, ctypes.c_long, [ctypes.c_void_p], ctypes.byref(desc)) < 0:
                return "an unnamed adapter"
            return desc.Description or "an unnamed adapter"
        except Exception as exc:
            _log_swallowed("D3D11Context._adapter_name: reading the adapter's name", exc)
            return "an unnamed adapter"
        finally:
            _core.release(adapter)
            _core.release(dxgi_device)

    def interface_address(self):
        """The address of the interface the core reads from RETRO_ENVIRONMENT_GET_HW_RENDER_INTERFACE; 0 before the device is made."""
        return ctypes.addressof(self.interface) if self.device.value else 0

    def using(self):
        """A `with` block in which only the calling thread uses the immediate context (DirectX 11's immediate context is used by one thread at a time)."""
        return self._lock

    def ensure_framebuffer(self, width, height):
        """The core draws into textures of its own, so there is nothing to make; the size is kept for the log."""
        self.size = (int(width), int(height))
        return True

    def _texture_bound_by_core(self):
        """The texture behind the view the core bound to pixel-shader slot 0 (its finished picture), with a reference the caller must release; None when nothing is bound."""
        view, resource = ctypes.c_void_p(), ctypes.c_void_p()
        views = (ctypes.c_void_p * 1)()
        _core.call(self.context, _CTX_PSGetShaderResources, None, [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p], 0, 1, views)
        view.value = views[0]
        if not view.value:
            return None
        try:
            _core.call(view, _VIEW_GetResource, None, [ctypes.c_void_p], ctypes.byref(resource))
        finally:
            _core.release(view)
        return resource if resource.value else None

    def _texture_like(self, holder, key, desc, usage, cpu_access, bind):
        """A texture of the finished picture's size and format made for reading (staging) or resolving (default); kept and reused while the picture's size and format stay the same."""
        if getattr(self, key) == (desc.Width, desc.Height, desc.Format) and holder.value:
            return holder
        _core.release(holder)
        holder.value = None
        made = _core.D3D11_TEXTURE2D_DESC()
        made.Width, made.Height, made.MipLevels, made.ArraySize, made.Format = desc.Width, desc.Height, 1, 1, desc.Format
        made.SampleDesc.Count, made.SampleDesc.Quality = 1, 0
        made.Usage, made.BindFlags, made.CPUAccessFlags, made.MiscFlags = usage, bind, cpu_access, 0
        hr = _core.call(self.device, _DEV_CreateTexture2D, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
                        ctypes.byref(made), None, ctypes.byref(holder))
        if hr < 0 or not holder.value:
            raise OSError("a %dx%d texture to read the picture could not be made (%s)" % (desc.Width, desc.Height, _core.describe_hr(hr)))
        setattr(self, key, (desc.Width, desc.Height, desc.Format))
        return holder

    def keep_frame(self, width, height):
        """Copies the finished picture's top-left width x height into the next of two reading textures on the graphics card, without waiting for the card; the slot it went into, or None when the core bound no picture."""
        texture = self._texture_bound_by_core()
        if texture is None:
            return None
        try:
            desc = _core.D3D11_TEXTURE2D_DESC()
            _core.call(texture, _TEX2D_GetDesc, None, [ctypes.c_void_p], ctypes.byref(desc))
            if desc.Format not in _BGRA_FORMATS + _RGBA_FORMATS:
                raise OSError("the picture's format (DXGI %d) is not one this app can read" % desc.Format)
            width, height = min(int(width), desc.Width), min(int(height), desc.Height)
            source = texture
            if desc.SampleDesc.Count > 1:
                source = self._texture_like(self._resolve, "_resolve_key", desc, _D3D11_USAGE_DEFAULT, 0, 0)
                _core.call(self.context, _CTX_ResolveSubresource, None, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint],
                           source, 0, texture, 0, desc.Format)
            slot = 1 - self._slot
            staging = self._texture_like(self._stagings[slot], "_staging_key_%d" % slot, desc, _D3D11_USAGE_STAGING, _D3D11_CPU_ACCESS_READ, 0)
            box = _D3D11_BOX(0, 0, 0, width, height, 1)
            _core.call(self.context, _CTX_CopySubresourceRegion, None,
                       [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p],
                       staging, 0, 0, 0, 0, source, 0, ctypes.byref(box))
            # WARNING: owner 2026-12-03 (send_logs28, "video still plays with a constant skip", video_cb still about 12 ms a tick): the app never presents, so nothing sent the core's drawing and this copy to the card until the next Map, which then waited for all of it; Flush starts the card on them now, so the picture read a frame later is finished.
            _core.call(self.context, _CTX_Flush, None, [])
            self._slot = slot
            self._slot_frames[slot] = (width, height, desc.Format)
            self.size = (desc.Width, desc.Height)
            return slot
        finally:
            _core.release(texture)

    def _map_slot(self, slot):
        """The picture kept in one reading texture as XRGB8888 rows (4 bytes a pixel, no padding), copied out so the texture can be used again."""
        import numpy as np
        width, height, fmt = self._slot_frames[slot]
        staging = self._stagings[slot]
        mapped = _core.D3D11_MAPPED_SUBRESOURCE()
        hr = _core.call(self.context, _CTX_Map, ctypes.c_long, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p],
                        staging, 0, _D3D11_MAP_READ, 0, ctypes.byref(mapped))
        if hr < 0 or not mapped.pData:
            raise OSError("the picture could not be mapped for reading (%s)" % _core.describe_hr(hr))
        try:
            raw = (ctypes.c_uint8 * (mapped.RowPitch * height)).from_address(mapped.pData)
            rows = np.frombuffer(raw, dtype=np.uint8).reshape((height, mapped.RowPitch))[:, :width * 4].reshape((height, width, 4))
            if fmt in _RGBA_FORMATS:
                return np.ascontiguousarray(rows[:, :, [2, 1, 0, 3]])
            return np.array(rows, copy=True)
        finally:
            _core.call(self.context, _CTX_Unmap, None, [ctypes.c_void_p, ctypes.c_uint], staging, 0)

    def read_kept(self):
        """The newest picture kept by keep_frame as XRGB8888 rows; None when none was kept."""
        if self._slot_frames[self._slot] is None:
            return None
        return self._map_slot(self._slot)

    def read_frame(self, width, height):
        """The picture to show as XRGB8888 rows (4 bytes a pixel, no padding): the one the core just finished is kept first; the one kept before it is read when GAME_GPU_READ_ONE_FRAME_LATE is on and there is one, else the new one. None when the core bound no picture."""
        slot = self.keep_frame(width, height)
        if slot is None:
            return None
        late = _gov.GAME_GPU_READ_ONE_FRAME_LATE if _gov is not None else True
        older = 1 - slot
        if late and self._slot_frames[older] is not None:
            return self._map_slot(older)
        return self._map_slot(slot)

    def destroy(self):
        """Frees the reading textures, the immediate context and the device; safe to call twice."""
        if _core is None:
            return
        for holder in self._stagings + (self._resolve,):
            _core.release(holder)
            holder.value = None
        self._staging_key_0 = self._staging_key_1 = self._resolve_key = None
        self._slot_frames = [None, None]
        if self.context.value:
            try:
                _core.call(self.context, _CTX_ClearState, None, [])
                _core.call(self.context, _CTX_Flush, None, [])
            except Exception as exc:
                _log_swallowed("D3D11Context.destroy: clearing the immediate context", exc)
        had_device = bool(self.device.value)
        _core.release(self.context)
        _core.release(self.device)
        self.context.value = None
        self.device.value = None
        if had_device:
            log.info("[GAME GPU] DirectX 11 device freed")


__all__ = ["D3D11Context", "available", "unavailable_reason", "mark_failed", "RETRO_HW_CONTEXT_D3D11", "retro_hw_render_interface_d3d11"]
