# PyInstaller runtime hook: runs before PyInstaller's own hooks and before MoodleHomework.py.
# PyInstaller's setuptools hook imports setuptools, which calls platform.system() and, in Python 3.11,
# 'cmd /c ver' with a console of its own: a black window on every start of the built app.
# This applies the same fix as _no_console_windows() in MoodleHomework.py, only earlier.
import platform
import subprocess
import sys


def _mh_release():
    import ctypes

    class OSVERSIONINFOW(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("major", ctypes.c_ulong), ("minor", ctypes.c_ulong),
                    ("build", ctypes.c_ulong), ("platform", ctypes.c_ulong), ("csd", ctypes.c_wchar * 128)]
    try:
        v = OSVERSIONINFOW()
        v.size = ctypes.sizeof(v)
        if ctypes.WinDLL("ntdll").RtlGetVersion(ctypes.byref(v)) == 0:
            return "%d.%d.%d" % (v.major, v.minor, v.build)
    except Exception:
        pass
    w = sys.getwindowsversion()
    return "%d.%d.%d" % (w.major, w.minor, w.build)


if sys.platform == "win32":
    _ver = _mh_release()
    _rel = _ver.split(".")[0]
    platform._syscmd_ver = lambda system="", release="", version="", csd="", ptype="": (
        "Microsoft Windows", _rel, _ver)

    class _EarlyQuietPopen(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            flags = kwargs.get("creationflags", 0) or 0
            if not flags & (0x00000010 | 0x00000008):      # CREATE_NEW_CONSOLE, DETACHED_PROCESS
                kwargs["creationflags"] = flags | 0x08000000   # CREATE_NO_WINDOW
            super().__init__(*args, **kwargs)

    subprocess.Popen = _EarlyQuietPopen
    sys._mh_quiet_early = True
