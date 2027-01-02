"""The PC's temperature, processor clock and busiest programs, asked from Windows itself (its performance counters, pdh.dll) inside this process."""
# WARNING: owner 2027-01-01 (send_logs126, Trojan:Win32/Bearfoos.A!ml "executes commands from an attacker" on a program that had run 36 hours unchanged): these readings were taken by hidden PowerShell windows, one a minute and one kept running; nothing here starts another program.
import ctypes
import logging
import os
import threading

log = logging.getLogger(__name__)

_FMT_DOUBLE = 0x00000200
_MORE_DATA = 0x800007D2
HEAT = r"\Thermal Zone Information(*)\Temperature"
CLOCK = r"\Processor Information(_Total)\% of Maximum Frequency"
PROGRAMS = r"\Process(*)\% Processor Time"


class _Value(ctypes.Structure):
    _fields_ = [("status", ctypes.c_uint32), ("value", ctypes.c_double)]


class _Item(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("value", _Value)]


class Counters:
    """A set of Windows performance counters read together. read() gives {counter: {instance name: number}}; a counter this Windows does not have is left out."""

    def __init__(self, names, pdh=None):
        self._lock = threading.Lock()
        # WARNING: Wine has no list read (PdhGetFormattedCounterArrayW) and ends the program when it is called.
        self._pdh = pdh if pdh is not None else (ctypes.windll.pdh if os.name == "nt" and not hasattr(ctypes.windll.ntdll, "wine_get_version") else None)
        self._query = ctypes.c_void_p()
        self._held = {}
        self.missing = []
        if self._pdh is None or self._pdh.PdhOpenQueryW(None, 0, ctypes.byref(self._query)) != 0:
            self._pdh = None
            return
        for name in names:
            counter = ctypes.c_void_p()
            # WARNING: the English call; the plain one wants the counter's name in the language Windows is set to.
            if self._pdh.PdhAddEnglishCounterW(self._query, ctypes.c_wchar_p(name), 0, ctypes.byref(counter)) == 0:
                self._held[name] = counter
            else:
                self.missing.append(name)
        self._pdh.PdhCollectQueryData(self._query)

    def read(self):
        """A rate (a program's processor time) is counted since the read before, so its first read has none."""
        if self._pdh is None or not self._held:
            return {}
        with self._lock:
            if self._pdh.PdhCollectQueryData(self._query) != 0:
                return {}
            return {name: found for name, found in ((n, self._values(c)) for n, c in self._held.items()) if found}

    def _values(self, counter):
        size, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
        if self._pdh.PdhGetFormattedCounterArrayW(counter, _FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), None) & 0xFFFFFFFF != _MORE_DATA:
            return {}
        room = ctypes.create_string_buffer(size.value)
        if self._pdh.PdhGetFormattedCounterArrayW(counter, _FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), room) != 0:
            return {}
        out = {}
        for item in ctypes.cast(room, ctypes.POINTER(_Item * count.value)).contents:
            if item.value.status in (0, 1):
                out[item.name] = out.get(item.name, 0.0) + item.value.value
        return out


def hottest(values):
    """The highest temperature in Celsius of a HEAT reading (Windows counts it in kelvin), or None."""
    found = [k - 273.15 for k in (values.get(HEAT) or {}).values() if k and 0 < k - 273.15 < 150]
    return max(found) if found else None


def busiest(values, ours, cores, count=3, at_least=3.0):
    """(percent of the PC the programs not in `ours` used since the last read, 'name 45%, name 20%' of the busiest of them all) from a PROGRAMS reading."""
    used = {}
    for name, percent in (values.get(PROGRAMS) or {}).items():
        plain = str(name).split("#", 1)[0]
        if plain.lower() not in ("_total", "idle"):
            used[plain] = used.get(plain, 0.0) + float(percent) / max(1, int(cores))
    others = sum(p for n, p in used.items() if n.lower() not in ours)
    top = sorted(((p, n) for n, p in used.items() if p >= at_least), reverse=True)[:count]
    return others, ", ".join("%s %.0f%%" % (n, p) for p, n in top)
