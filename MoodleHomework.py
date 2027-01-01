# -*- coding: utf-8 -*-
"""
Moodle Homework (BGU) - a small desktop app.

It signs in to moodle.bgu.ac.il with your own username and password, finds the
homework and worksheets in every course you are enrolled in, and shows them in a
window: for submission or practice, due date, status, and a "done" tick.
Done items go to the bottom of the list.

Optional: it can also send the list to a Google Sheet that has the matching
Apps Script (Code.gs) deployed as a web app.

Run with no arguments to open the window. "--sync" syncs without a window
(used by the automatic sync every 3 hours). "--widget" opens the small desktop
widget with the nearest tasks.

Opening a task: the app signs in to Moodle the normal way (the web sign-in
form) and hands that session to a Chrome window kept just for this app, so the
task page opens already signed in.

Your password and the sheet's connection key are kept in Windows Credential
Manager (keyring). Everything else is in %APPDATA%\\MoodleHomework.
"""
import time as _time
_T0 = _time.time()                  # process start, for the widget startup timings (--debug-widget)
import argparse
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


# ---------- no console windows, ever ----------
CREATE_NO_WINDOW = 0x08000000


def _windows_version():
    """The real Windows version as 'major.minor.build', read from the kernel without starting any program."""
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


def _no_console_windows():
    """This app has no console, so any console program it starts gets a new black window of its own.
    1. Python 3.11's platform.win32_ver() runs 'cmd /c ver' to learn the Windows version, and keyring,
       jaraco and pywebview all call it: a black window on every sync and every widget start.
       It now reads the version from the kernel instead.
    2. Every other child process is started with CREATE_NO_WINDOW, unless it asks for a console itself."""
    if os.name != "nt":
        return
    import platform
    ver = _windows_version()
    platform._syscmd_ver = lambda system="", release="", version="", *a, **k: ("Microsoft Windows", release, ver)

    class QuietPopen(subprocess.Popen):
        def __init__(self, *args, **kw):
            flags = kw.get("creationflags") or 0
            if not flags & 0x18:                    # CREATE_NEW_CONSOLE (0x10) or DETACHED_PROCESS (0x08)
                kw["creationflags"] = flags | CREATE_NO_WINDOW
            super().__init__(*args, **kw)
    subprocess.Popen = QuietPopen


_no_console_windows()


def _import_requests():
    import requests     # a plain import statement, so PyInstaller still packs requests
    return requests


class _LazyModule:
    """Imports a module the first time it is used. The widget never needs requests or keyring to start,
    and importing them costs a few hundred ms (and holds the GIL while it runs)."""
    def __init__(self, load):
        self._load, self._mod = load, None

    def __getattr__(self, attr):
        if self._mod is None:
            self._mod = self._load()
        return getattr(self._mod, attr)


requests = _LazyModule(_import_requests)
_KEYRING = {"mod": None, "tried": False}


def _keyring():
    """The keyring module, imported on first use, or None when it is missing."""
    if not _KEYRING["tried"]:
        _KEYRING["tried"] = True
        try:
            import keyring
            _KEYRING["mod"] = keyring
        except ImportError:
            _KEYRING["mod"] = None
    return _KEYRING["mod"]


ROLE = {"widget": False}    # True in the desktop widget's process

APP = "MoodleHomework"
VERSION = "2.1.22"
BASE_URL = "https://moodle.bgu.ac.il/moodle"
KEYRING_SERVICE = "moodle-homework-app"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) moodle-homework-app"
TIMEOUT = 40
DATA_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP)


def package_family():
    """The package family name when the app runs from its Microsoft Store (MSIX) package, otherwise ''."""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        n = ctypes.c_uint32(0)
        if k.GetCurrentPackageFamilyName(ctypes.byref(n), None) != 122:     # 122: buffer too small, so we are packaged
            return ""
        buf = ctypes.create_unicode_buffer(n.value + 1)
        if k.GetCurrentPackageFamilyName(ctypes.byref(n), buf) != 0:
            return ""
        return buf.value
    except Exception:
        return ""


def package_from_path(exe=None, localappdata=None):
    """The package family name read from the install folder, for a copy of the Store app that Windows
    started without its package identity. Task Scheduler does that to the 3-hour sync and the reminder task:
    without this they wrote to %APPDATA%, and the window and the widget, which read LocalCache, never saw them.
    The folder is ...\\WindowsApps\\<Name>_<Version>_<Arch>_<ResourceId>_<PublisherId>\\..."""
    if exe is None:
        if os.name != "nt" or not getattr(sys, "frozen", False):
            return ""
        exe = sys.executable
    localappdata = localappdata or os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    parts = re.split(r"[\\/]", os.path.abspath(exe) if os.name == "nt" else exe)
    for i, p in enumerate(parts[:-2]):
        if p.lower() != "windowsapps":
            continue
        bits = parts[i + 1].split("_")
        if len(bits) == 5 and bits[0] and bits[4]:
            fam = bits[0] + "_" + bits[4]
            if os.path.isdir(os.path.join(localappdata, "Packages", fam)):
                return fam
    return ""


PACKAGE = package_family()
DATA_PACKAGE = PACKAGE or package_from_path()     # only for the data folder: the rest needs the real identity
if DATA_PACKAGE:
    # Inside a package, new files under AppData are redirected to a private copy that Chrome (started by us,
    # outside the package) would not see. The package's own LocalCache folder is the same for everyone.
    DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Packages", DATA_PACKAGE,
                            "LocalCache", APP)
if os.environ.get("MH_DATA_DIR"):   # development only: run from source against a separate data folder
    DATA_DIR = os.environ["MH_DATA_DIR"]
TASK_NAME = "Moodle Homework sync"

# ---------- homework detection (same rules as the sheet) ----------
HW_KEYWORDS = ['שיעורי בית', 'שעורי בית', 'ש"ב', 'ש.ב', 'תרגיל בית', 'תרגילי בית', 'תרגיל', 'גיליון', 'גליון',
               'דף עבודה', 'דפי עבודה', 'דף תרגיל', 'מטלה', 'מטלת', 'homework', 'hw', 'worksheet', 'assignment',
               'problem set', 'exercise', 'ex.', 'sheet', 'תרגול עצמי', 'תרגיל עצמי', 'בוחן', 'בחן', 'quiz']
# Moodle activities that are always a task for the student (an online quiz, a submission, ...)
ACTIVITY_TYPES = {"assign", "quiz", "workshop", "lesson", "h5pactivity", "hvp", "scorm"}
FILE_TYPES = {"resource", "folder", "url", "page"}
HW_MODTYPES = ACTIVITY_TYPES | FILE_TYPES
SUBMIT_TYPES = {"assign", "quiz", "workshop"}
SOLUTION_WORDS = ['פתרון', 'פתרונות', 'solution', 'solutions']
NOT_HW_WORDS = ['תרגול', 'הרצאה', 'סילבוס', 'מבחן', 'בחינה', 'lecture', 'syllabus']
STRONG_HW_WORDS = ['שיעורי בית', 'תרגיל בית', 'homework', 'hw', 'תרגול עצמי', 'תרגיל עצמי', 'בוחן', 'quiz']
MODTYPE_HE = {"assign": "מטלת הגשה", "quiz": "בוחן ממוחשב", "workshop": "הערכת עמיתים", "lesson": "שיעור אינטראקטיבי",
              "h5pactivity": "פעילות אינטראקטיבית", "hvp": "פעילות אינטראקטיבית", "scorm": "יחידת לימוד",
              "resource": "קובץ", "folder": "תיקייה", "url": "קישור", "page": "דף"}


def has_word(text, words):
    t = " " + str(text or "").lower() + " "
    for w in words:
        w = w.lower()
        if re.fullmatch(r"[a-z.]+", w):
            if re.search(r"(^|[^a-z])" + re.escape(w) + r"(?![a-z])", t):
                return True
        elif w in t:
            return True
    return False


def is_homework(it):
    if it["modname"] not in HW_MODTYPES:
        return False
    if it["modname"] in ACTIVITY_TYPES:
        return True
    if has_word(it["name"], SOLUTION_WORDS):
        return False
    if has_word(it["name"], NOT_HW_WORDS) and not has_word(it["name"], STRONG_HW_WORDS):
        return False
    return has_word(it["name"], HW_KEYWORDS) or has_word(it.get("section"), HW_KEYWORDS)


def is_submit(it, course_modes):
    mode = course_modes.get(it["course"], "auto")
    if mode == "submit":
        return True
    if mode == "practice":
        return False
    return it["modname"] in SUBMIT_TYPES  # auto: an activity done or handed in on Moodle


# ---------- files ----------
def path(name):
    os.makedirs(DATA_DIR, exist_ok=True)
    return os.path.join(DATA_DIR, name)


BUSY_HE = "קובץ הנתונים תפוס כרגע. כדאי לנסות שוב בעוד רגע."


class DataBusy(OSError):
    """A data file exists but could not be read. The change is refused: saving over it would erase it."""


def read_json(name, default, strict=False):
    """strict is for the user's own data (state.json, settings.json): only a missing file counts as empty.
    A locked file is waited for and then raises DataBusy; a damaged one is set aside, not overwritten."""
    if strict:
        return _read_data(name, default)
    for i in range(4):
        try:
            with open(path(name), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            time.sleep(0.05)        # another process may be writing it this very moment
    return default


def _read_data(name, default):
    end, damaged = time.time() + 4, 0
    while True:
        try:
            with open(path(name), encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                raise ValueError("not an object")
            return d
        except FileNotFoundError:
            return default
        except OSError as e:
            err = e
        except ValueError as e:
            err, damaged = e, damaged + 1
            if damaged >= 20:           # a second and a half of the same: not a write in progress
                aside = "%s.damaged-%s.json" % (name, time.strftime("%Y%m%d-%H%M%S"))
                try:
                    os.replace(path(name), path(aside))
                    log("%s was damaged (%s), kept as %s" % (name, e, aside))
                    return default
                except OSError:
                    pass
        if time.time() >= end:
            raise DataBusy("%s could not be read (%s)" % (name, err.__class__.__name__))
        time.sleep(0.075)


WRITE_LOCK = threading.RLock()      # load + change + save of settings.json. Taken before STATE_LOCK, never after it
FILE_LOCK = threading.Lock()        # only inside write_json
WRITE_N = [0]


def write_json(name, obj):
    """Writes a data file safely. On Windows another process (the widget, the window, an antivirus scan,
    OneDrive) can hold the file for a moment, and replacing it then fails with 'Access is denied'.
    So: a unique temp file, retries for a few seconds, and as a last resort a direct write."""
    data = json.dumps(obj, ensure_ascii=False, indent=1)
    target = path(name)
    with FILE_LOCK:
        WRITE_N[0] += 1
        tmp = path("%s.%d-%d-%d.tmp" % (name, os.getpid(), threading.get_ident() % 100000, WRITE_N[0]))
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(data)
            for i in range(30):
                try:
                    if os.path.exists(target) and not os.access(target, os.W_OK):
                        os.chmod(target, 0o666)     # a read-only flag on the file blocks replacing it
                    os.replace(tmp, target)
                    return
                except PermissionError:
                    time.sleep(0.05 + i * 0.01)
            with open(target, "w", encoding="utf-8") as f:   # last resort: overwrite in place
                f.write(data)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass


def clean_temp_files():
    try:
        for f in os.listdir(DATA_DIR):
            if f.endswith(".tmp") and time.time() - os.path.getmtime(os.path.join(DATA_DIR, f)) > 60:
                os.remove(os.path.join(DATA_DIR, f))
    except OSError:
        pass


_SECRET_RE = re.compile(r"((?:sesskey|wstoken|token|key)=)[^&\s'\"]+|(/macros/s/)[\w-]+", re.I)


def redact(text):
    """Hide session keys, tokens and private sheet script ids in text that is logged or shown."""
    return _SECRET_RE.sub(lambda m: (m.group(1) or m.group(2)) + "***", str(text))


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + redact(msg)
    try:
        with open(path("app.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    if sys.stdout:
        try:
            print(line, flush=True)
        except Exception:
            pass


# ---------- widget diagnostics (--debug-widget) ----------
DEBUG = {"on": False, "probes": 0, "max": 0.0, "stalls": [], "marks": {}}


def dlog(msg):
    if DEBUG["on"]:
        log("[dbg +%.3fs] %s" % (time.time() - _T0, msg))


def dmark(name):
    """Startup milestone, logged once with the time since the process started."""
    if DEBUG["on"] and name not in DEBUG["marks"]:
        DEBUG["marks"][name] = round(time.time() - _T0, 3)
        dlog("startup: %s" % name)


def timed(label):
    """Logs how long each call takes when --debug-widget is on."""
    import functools

    def deco(fn):
        @functools.wraps(fn)            # keeps the signature: pywebview reads it to build the JS functions
        def wrapper(*a, **k):
            if not DEBUG["on"]:
                return fn(*a, **k)
            t = time.perf_counter()
            try:
                return fn(*a, **k)
            finally:
                dlog("%s %.1f ms [%s]" % (label, (time.perf_counter() - t) * 1000, threading.current_thread().name))
        return wrapper
    return deco


def thread_stacks():
    names = {t.ident: t.name for t in threading.enumerate()}
    return "\n".join("--- thread %s (%s)\n%s" % (names.get(tid, "?"), tid, "".join(traceback.format_stack(fr)))
                     for tid, fr in sys._current_frames().items())


def ui_watchdog(form):
    """Every 500 ms asks the widget's UI thread to run an empty Python function and times the whole cycle.
    Two kinds of stall are caught: the UI thread busy in native code (the probe waits in its queue), and
    another Python thread holding the GIL (then nothing Python runs: not the probe, not this thread, and
    not the UI thread's next event handler). A cycle more than 1 s late is a stall. faulthandler's C
    timer stays armed across the whole cycle, so it dumps every thread's stack to widget-stacks.txt even
    while the GIL is held."""
    import faulthandler
    from System import Action       # pythonnet
    stacks = open(path("widget-stacks.txt"), "a", encoding="utf-8")
    period = 0.5
    try:
        while WIDGET["window"] is not None:
            t_cycle = time.perf_counter()
            faulthandler.dump_traceback_later(period + 1.0, repeat=False, file=stacks)
            time.sleep(period)
            done = threading.Event()
            try:
                form.BeginInvoke(Action(done.set))
            except Exception as e:
                faulthandler.cancel_dump_traceback_later()
                if WIDGET["window"] is not None:      # not just the window closing
                    dlog("watchdog stopped: %s" % str(e).splitlines()[0])
                return
            late = None
            t_post = time.perf_counter()
            while not done.wait(0.25):
                if WIDGET["window"] is None:
                    faulthandler.cancel_dump_traceback_later()
                    return
                if late is None and time.perf_counter() - t_post > 1.0:
                    late = thread_stacks()          # UI thread stuck while the GIL is free
            faulthandler.cancel_dump_traceback_later()
            d = time.perf_counter() - t_cycle - period  # how late this cycle finished
            DEBUG["probes"] += 1
            DEBUG["max"] = max(DEBUG["max"], d)
            DEBUG["step_max"] = max(DEBUG.get("step_max", 0.0), d)
            if d > 0.25:
                DEBUG["stalls"].append(round(d, 3))
            if d > 1.0:
                log("[dbg] UI STALL %.2f s (stacks: widget-stacks.txt%s)" % (d, "" if not late else ", and below")
                    + ("\n" + late if late else ""))
            elif d > 0.1:
                dlog("UI delay %.0f ms" % (d * 1000))
    finally:
        stacks.close()


def watchdog_summary():
    s = DEBUG["stalls"]
    return "probes=%d max=%.0f ms  >250ms=%d  >1s=%d" % (DEBUG["probes"], DEBUG["max"] * 1000,
                                                       len(s), len([x for x in s if x > 1.0]))


WIDGET_DEFAULTS = {"count": 6, "scale": 100, "width": 330, "on_top": False, "only_submit": False,
                   "autostart": False, "fill": True, "courses": [], "simple": False, "group_course": False}


STARTUP_OPENS = ("widget", "window", "quiet")     # what opens at Windows sign-in
THEMES = ("clean", "glass", "bold")               # designs; the first is the default


def default_settings():
    return {"username": "", "course_modes": {}, "sheet_url": "", "auto_sync": False,
            "mode": "auto", "theme": THEMES[0], "chrome_login": True,
            "startup": {"on": False, "open": "widget"}, "hidden_courses": [], "table_view": False,
            "widget": dict(WIDGET_DEFAULTS), "widget_geom": {}}


def start_settings():
    """The settings for starting up: with the file locked the app still opens. Never save what this returns."""
    try:
        return load_settings()
    except DataBusy as e:
        log("starting with default settings: %s" % e)
        return default_settings()


def load_settings():
    s = default_settings()
    saved = read_json("settings.json", {}, strict=True)
    s.update(saved)
    w = dict(WIDGET_DEFAULTS)
    w.update(s.get("widget") or {})
    s["widget"] = w
    st = {"on": False, "open": "widget"}
    if "startup" not in saved:              # 2.1.4 and older: only "open the widget at sign-in" existed
        st["on"] = bool(w.get("autostart"))
    st.update(saved.get("startup") if isinstance(saved.get("startup"), dict) else {})
    if st.get("open") not in STARTUP_OPENS:
        st["open"] = "widget"
    st["on"] = bool(st.get("on"))
    s["startup"] = st
    if s.get("theme") not in THEMES:        # "clean" is the 2.1.5 design; the older styles can still be chosen
        s["theme"] = THEMES[0]
    return s


def load_state():
    st = read_json("state.json", {}, strict=True)
    for k, v in (("items", {}), ("courses", []), ("last_sync", 0), ("last_result", ""), ("last_ok", None),
                 ("pending_done", {}), ("manual", {}), ("widget_pins", {}), ("widget_order", [])):
        st.setdefault(k, v)
    return st


class StateLock:
    """Load + change + save of state.json, one at a time: between threads, and between the app's processes
    (the window, the widget and the sync helper all change the file)."""
    def __init__(self):
        self._t, self._depth, self._m, self._held = threading.RLock(), 0, None, False

    def _mutex(self):
        if self._m is None:
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateMutexW.argtypes, k.CreateMutexW.restype = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE
            k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD
            k.ReleaseMutex.argtypes = [wintypes.HANDLE]
            where = hashlib.sha256(os.path.normcase(os.path.abspath(DATA_DIR)).encode("utf-8")).hexdigest()[:16]
            self._k, self._m = k, k.CreateMutexW(None, False, "Local\\MoodleHomeworkState-" + where) or 0
        return self._m

    def __enter__(self):
        self._t.acquire()
        self._depth += 1
        if self._depth == 1 and os.name == "nt":
            try:
                m = self._mutex()
                # 0 = ours, 0x80 = ours, its last owner was killed. After 15 s go on without it, as before 2.1.16.
                self._held = bool(m) and self._k.WaitForSingleObject(m, 15000) in (0, 0x80)
            except Exception:
                self._held = False
        return self

    def __exit__(self, *a):
        self._depth -= 1
        if self._depth == 0 and self._held:
            self._held = False
            self._k.ReleaseMutex(self._m)
        self._t.release()


STATE_LOCK = StateLock()


# ---------- secrets ----------
def secret_get(name):
    if _keyring() is None:
        return None
    try:
        return _keyring().get_password(KEYRING_SERVICE, name)
    except Exception:
        return None


def secret_set(name, value):
    if _keyring() is None:
        raise RuntimeError("keyring is not available")
    if value:
        _keyring().set_password(KEYRING_SERVICE, name, value)
    else:
        try:
            _keyring().delete_password(KEYRING_SERVICE, name)
        except Exception:
            pass


# ---------- Moodle ----------
class LoginError(Exception):
    pass


class AuthError(LoginError):
    """Moodle answered and said no: the username or password is wrong."""


AUTH_FAILED_HE = "שם המשתמש או הסיסמה של המודל שגויים. אפשר לתקן אותם בהגדרות ולנסות שוב."


class Moodle:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.token = self.sesskey = self.mode = None

    def login(self, user, pw):
        try:
            self._login_token(user, pw)
            self.mode = "token"
            return
        except LoginError:
            pass
        self._login_form(user, pw)
        self.mode = "web"

    def _login_token(self, user, pw):
        r = self.s.post(self.base + "/login/token.php",
                        data={"username": user, "password": pw, "service": "moodle_mobile_app"}, timeout=TIMEOUT,
                        allow_redirects=False)
        if r.is_redirect:
            raise LoginError("HTTP %s" % r.status_code)
        try:
            j = r.json()
        except ValueError:
            raise LoginError("HTTP %s" % r.status_code)
        if "token" in j:
            self.token = j["token"]
            return
        raise LoginError(str(j.get("errorcode")))

    def _login_form(self, user, pw):
        r = self.s.get(self.base + "/login/index.php", timeout=TIMEOUT)
        if r.status_code >= 400:
            raise RuntimeError("Moodle is not available right now (HTTP %s)" % r.status_code)
        m = re.search(r'name="logintoken"\s+value="([^"]+)"', r.text)
        data = {"username": user, "password": pw, "anchor": ""}
        if m:
            data["logintoken"] = m.group(1)
        r = self.s.post(self.base + "/login/index.php", data=data, timeout=TIMEOUT, allow_redirects=False)
        if r.is_redirect:                           # follow it as a GET, so the password is not sent again
            nxt = requests.compat.urljoin(r.url, r.headers.get("Location", ""))
            if not nxt.startswith(self.base + "/"):
                raise RuntimeError("Moodle sent the sign-in to another address")
            r = self.s.get(nxt, timeout=TIMEOUT)
        if r.status_code >= 400:
            raise RuntimeError("Moodle is not available right now (HTTP %s)" % r.status_code)
        m = re.search(r'"sesskey":"([^"]+)"', r.text)
        if "/login/index.php" in r.url:     # Moodle sent us back to its sign-in form: it did not accept them
            raise AuthError("wrong Moodle username or password")
        if not m:
            raise LoginError("Moodle did not finish the sign-in (unexpected page)")
        self.sesskey = m.group(1)

    def call(self, fn, **args):
        if self.mode == "token":
            params = {"wstoken": self.token, "wsfunction": fn, "moodlewsrestformat": "json"}
            params.update(flatten(args))
            j = self.s.post(self.base + "/webservice/rest/server.php", data=params, timeout=TIMEOUT).json()
            if isinstance(j, dict) and j.get("exception"):
                raise RuntimeError("%s" % j.get("errorcode"))
            return j
        j = self.s.post(self.base + "/lib/ajax/service.php", params={"sesskey": self.sesskey, "info": fn},
                        json=[{"index": 0, "methodname": fn, "args": args}], timeout=TIMEOUT).json()
        if isinstance(j, dict):
            raise RuntimeError("Moodle error")
        if j[0].get("error"):
            raise RuntimeError("%s" % (j[0].get("exception") or {}).get("errorcode"))
        return j[0]["data"]

    def page(self, p):
        r = self.s.get(self.base + p, timeout=TIMEOUT)
        if not r.encoding or r.encoding.lower() == "iso-8859-1":
            r.encoding = "utf-8"
        return r.text


def flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = "%s[%s]" % (prefix, k) if prefix else str(k)
        if isinstance(v, dict):
            out.update(flatten(v, key))
        elif isinstance(v, (list, tuple)):
            out.update(flatten({str(i): x for i, x in enumerate(v)}, key))
        elif isinstance(v, bool):
            out[key] = int(v)
        elif v is not None:
            out[key] = v
    return out


def text(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def get_courses(m):
    """Courses in progress, plus courses whose dates Moodle got wrong (no end date, ended in the last
    3 weeks, or starting within 2 weeks), so a current course is not left out."""
    d = m.call("core_course_get_enrolled_courses_by_timeline_classification",
               classification="inprogress", limit=0, offset=0)
    found = list(d.get("courses", []))
    try:
        now = int(time.time())
        extra = m.call("core_course_get_enrolled_courses_by_timeline_classification",
                       classification="all", limit=0, offset=0).get("courses", [])
        for c in extra:
            start, end = int(c.get("startdate") or 0), int(c.get("enddate") or 0)
            if start <= now + 14 * 86400 and (not end or end >= now - 21 * 86400):
                found.append(c)
    except Exception:
        pass
    out, seen = [], set()
    for c in found:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        out.append({"id": c["id"], "name": text(c.get("fullname") or c.get("shortname") or str(c["id"]))})
    return out


def get_events(m):
    """Open to-do events from the Moodle timeline (assignments, quizzes, ...): {cmid: event}."""
    now = int(time.time())
    out, after = {}, 0
    for _ in range(10):
        args = dict(timesortfrom=now - 30 * 86400, timesortto=now + 180 * 86400, limitnum=50)
        if after:
            args["aftereventid"] = after
        evs = m.call("core_calendar_get_action_events_by_timesort", **args).get("events", [])
        for e in evs:
            cm = re.search(r"[?&]id=(\d+)", e.get("url") or "")
            if cm and e.get("modulename") in ACTIVITY_TYPES and cm.group(1) not in out:
                out[cm.group(1)] = {"overdue": bool(e.get("overdue")), "timesort": int(e.get("timesort") or 0),
                                    "modname": e.get("modulename"), "name": text(e.get("activityname") or e.get("name")),
                                    "course": text((e.get("course") or {}).get("fullname")),
                                    "url": e.get("url") or ""}
        if len(evs) < 50:
            break
        after = evs[-1].get("id") or 0
        if not after:
            break
    return out


def get_assign_due(m, courses):
    """Returns ({cmid: due}, {cmid: opens}) for assignments (token sign-in only)."""
    if m.mode != "token" or not courses:
        return {}, {}
    try:
        d = m.call("mod_assign_get_assignments", courseids=[c["id"] for c in courses])
    except Exception:
        d = {}
    due, opens = {}, {}
    for c in d.get("courses", []):
        for a in c.get("assignments", []):
            due[str(a["cmid"])] = int(a.get("duedate") or 0)
            opens[str(a["cmid"])] = int(a.get("allowsubmissionsfromdate") or 0)
    try:
        q = m.call("mod_quiz_get_quizzes_by_courses", courseids=[c["id"] for c in courses])
        for a in q.get("quizzes", []):
            due[str(a["coursemodule"])] = int(a.get("timeclose") or 0)
            opens[str(a["coursemodule"])] = int(a.get("timeopen") or 0)
    except Exception:
        pass
    return due, opens


MONTHS = {}
for i, names in enumerate([("january", "jan", "ינואר"), ("february", "feb", "פברואר"), ("march", "mar", "מרץ", "מרס"),
                           ("april", "apr", "אפריל"), ("may", "מאי"), ("june", "jun", "יוני"), ("july", "jul", "יולי"),
                           ("august", "aug", "אוגוסט"), ("september", "sep", "sept", "ספטמבר"),
                           ("october", "oct", "אוקטובר"), ("november", "nov", "נובמבר"), ("december", "dec", "דצמבר")], 1):
    for n in names:
        MONTHS[n] = i
OPEN_WORDS = r"(?:opens?|opened|available from|from|on or after|allow submissions from|נפתח|נפתחת|ייפתח|תיפתח|פתיחה|זמין מ|זמינה מ|החל מ|מתאריך|אחרי)"
DATE_RE = re.compile(r"(\d{1,2})\s+(?:ב)?([A-Za-z]+|[\u0590-\u05FF]+)\s+(\d{4})(?:[,\s]+(?:בשעה\s+)?(\d{1,2}):(\d{2})(?:\s*([AaPp][Mm]))?)?")
NUM_DATE_RE = re.compile(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})(?:[,\s]+(\d{1,2}):(\d{2})(?:\s*([AaPp][Mm]))?)?")


def parse_open_date(txt):
    """Finds an opening date in a line like 'Opens: Monday, 14 December 2026, 10:00' or
    'ניתן לגשת רק אם: התאריך 14 דצמבר 2026, 10:00 או מאוחר יותר'. Local time. 0 if none."""
    t = text(txt)
    if not t:
        return 0
    low = t.lower()
    if not re.search(OPEN_WORDS, low) and "או מאוחר יותר" not in t and "or later" not in low:
        return 0
    if re.search(r"(until|before|עד|לפני)\s", low) and not re.search(OPEN_WORDS, low):
        return 0
    return first_date(t)


DUE_WORDS = r"(?:due|closes?|closed|deadline|cut-?off|תאריך הגשה|מועד הגשה|יש להגיש|להגיש עד|נסגר|נסגרת|ייסגר|תיסגר|סגירה|מועד סיום|עד)"


def parse_due_date(txt):
    """Finds a closing / due date in a line like 'Closes: Monday, 14 December 2026, 23:59' or
    'תאריך הגשה: 14 דצמבר 2026, 23:59'. Local time. 0 if none."""
    t = text(txt)
    if not t or re.search(OPEN_WORDS, t.lower()):
        return 0
    if not re.search(DUE_WORDS, t.lower()):
        return 0
    return first_date(t)


def first_date(t):
    for rx, named in ((DATE_RE, True), (NUM_DATE_RE, False)):
        for mm in rx.finditer(t):
            try:
                day, mon, year = int(mm.group(1)), mm.group(2), int(mm.group(3))
                mon = MONTHS.get(mon.lower()) if named else int(mon)
                if not mon:
                    continue
                hh, mi = int(mm.group(4) or 0), int(mm.group(5) or 0)
                ap = (mm.group(6) or "").lower()
                if ap == "pm" and hh < 12:
                    hh += 12
                elif ap == "am" and hh == 12:
                    hh = 0
                return int(time.mktime((year, mon, day, hh, mi, 0, 0, 0, -1)))
            except (ValueError, OverflowError):
                continue
    return 0


def module_opens(mod):
    """Opening time of a module from core_course_get_contents (dates, availability, availabilityinfo)."""
    best = 0
    for dt in mod.get("dates") or []:
        if dt.get("dataid") in ("allowsubmissionsfromdate", "timeopen", "opendate", "timeavailablefrom"):
            best = max(best, int(dt.get("timestamp") or 0))
    try:
        av = json.loads(mod.get("availability") or "null")
    except ValueError:
        av = None
    def walk(node):
        out = 0
        if isinstance(node, dict):
            if node.get("type") == "date" and node.get("d") == ">=":
                out = int(node.get("t") or 0)
            for c in node.get("c") or []:
                out = max(out, walk(c))
        return out
    if av:
        best = max(best, walk(av))
    if not best and mod.get("availabilityinfo"):
        best = parse_open_date(mod["availabilityinfo"])
    return best


def module_due(mod):
    """Due / closing time of a module from core_course_get_contents dates."""
    best = 0
    for dt in mod.get("dates") or []:
        if dt.get("dataid") in ("duedate", "timeclose", "deadline", "submissionend", "closingdate"):
            best = max(best, int(dt.get("timestamp") or 0))
    return best


def parse_activity_block(block):
    """(opens, due) from the dates and access lines under one activity on a course page."""
    opens = due = 0
    for bm in re.finditer(r'<div[^>]*(?:availabilityinfo|data-region="activity-dates"|activity-dates)[^>]*>([\s\S]*?)</div>\s*</div>|'
                          r'<div[^>]*(?:availabilityinfo|data-region="activity-dates"|activity-dates)[^>]*>([\s\S]*?)</div>', block):
        for line in re.split(r"<br\s*/?>|</(?:li|p|div)>", bm.group(1) or bm.group(2) or ""):
            opens = max(opens, parse_open_date(line))
            due = max(due, parse_due_date(line))
    return opens, due


ACT_HEAD_RE = re.compile(r'<li[^>]*class="[^"]*\bactivity\b[^"]*\bmodtype_(\w+)[^"]*"[^>]*id="module-(\d+)"')
ACT_NAME_RE = re.compile(r'<span class="instancename">([^<]*)<')


def parse_course_page(m, course, page, items, seen):
    t_start = time.perf_counter()
    tm = {"split": 0.0, "section": 0.0, "acts": 0.0, "blocks": 0.0, "worst_step": 0.0}
    t = time.perf_counter()
    parts = re.split(r'(?=<li[^>]*\bid="section-\d+")', page)
    tm["split"] = time.perf_counter() - t
    for part in parts:
        t = time.perf_counter()
        sec = (re.match(r'<li[^>]*(?:data-sectionname|aria-label)="([^"]*)"', part) or
               re.search(r'class="[^"]*sectionname[^"]*"[^>]*>([\s\S]*?)</h3>', part))
        tm["section"] += time.perf_counter() - t
        section = text(sec.group(1)) if sec else ""
        # Find each activity's opening tag, then look for its name only up to the next activity. (2.1.2 let
        # one pattern run on to the next activity's name: a label without a name swallowed the item after
        # it, and each such label meant another scan of the rest of the section.)
        acts, last = [], time.perf_counter()
        t_acts = last
        for mm in ACT_HEAD_RE.finditer(part):
            now_ = time.perf_counter()
            tm["worst_step"] = max(tm["worst_step"], now_ - last)   # one search step = GIL held without a break
            last = now_
            acts.append(mm)
        end_ = time.perf_counter()
        tm["worst_step"] = max(tm["worst_step"], end_ - last)        # the last, failing search
        tm["acts"] += end_ - t_acts
        for j, mm in enumerate(acts):
            if mm.group(2) in seen:
                continue
            region = part[mm.end():acts[j + 1].start() if j + 1 < len(acts) else len(part)]
            nm = ACT_NAME_RE.search(region)
            if not nm:              # a label or other activity with no name: not a task
                continue
            seen.add(mm.group(2))
            block = region[nm.end():]
            t = time.perf_counter()
            opens, due = parse_activity_block(block)
            tm["blocks"] += time.perf_counter() - t
            items.append({"cmid": mm.group(2), "modname": mm.group(1), "course": course["name"],
                          "section": section, "name": text(nm.group(1)), "opens": opens, "due": due,
                          "url": "%s/mod/%s/view.php?id=%s" % (m.base, mm.group(1), mm.group(2))})
    if os.environ.get("MH_SAVE_PAGES"):     # development only: keep pages to time the parser offline
        try:
            os.makedirs(os.environ["MH_SAVE_PAGES"], exist_ok=True)
            fn = os.path.join(os.environ["MH_SAVE_PAGES"], "c%s-%d.html" % (course.get("id"), len(page)))
            with open(fn, "w", encoding="utf-8") as f:
                f.write(page)
        except OSError:
            pass
    dlog("parse %s: %d KB, %d sections, %.0f ms (split %.0f, section %.0f, activities %.0f, dates %.0f; "
         "longest single regex step %.0f ms)" % (course.get("id"), len(page) // 1024, len(parts),
                                                (time.perf_counter() - t_start) * 1000, tm["split"] * 1000,
                                                tm["section"] * 1000, tm["acts"] * 1000, tm["blocks"] * 1000,
                                                tm["worst_step"] * 1000))


def section_links(page, course_id):
    """Links to sections that the course page shows on their own page (one section per page)."""
    out = []
    for mm in re.finditer(r'href="[^"]*?(/course/(?:view\.php\?id=%s(?:&amp;|&)section=\d+|section\.php\?id=\d+))"'
                          % course_id, page):
        u = html.unescape(mm.group(1))
        if u not in out:
            out.append(u)
    return out[:60]


def get_contents(m, course):
    items = []
    if m.mode == "token":
        for s in m.call("core_course_get_contents", courseid=course["id"]):
            for mod in s.get("modules", []):
                items.append({"cmid": str(mod["id"]), "modname": mod.get("modname", ""), "course": course["name"],
                              "section": text(s.get("name")), "name": text(mod.get("name")), "opens": module_opens(mod),
                              "due": module_due(mod),
                              "url": mod.get("url") or "%s/mod/%s/view.php?id=%s" % (m.base, mod.get("modname"), mod["id"])})
        return items
    seen = set()
    page = m.page("/course/view.php?id=%s" % course["id"])
    parse_course_page(m, course, page, items, seen)
    # Moodle 4 keeps the full list of activities in the course state, also for sections that the page
    # folds away or shows on their own page.
    missing, state_ok = [], False
    try:
        state = m.call("core_courseformat_get_state", courseid=course["id"])
        state = json.loads(state) if isinstance(state, str) else state
        sections = {str(x.get("id")): x for x in state.get("section", [])}
        state_ok = True
        for cm in state.get("cm", []):
            cid = str(cm.get("id"))
            mod = cm.get("module") or cm.get("modname") or ""
            if cid in seen or not mod or cm.get("uservisible") is False:
                continue
            sec = sections.get(str(cm.get("sectionid")), {})
            missing.append((cid, mod, cm, sec))
    except Exception:
        pass
    if state_ok:
        # read the section pages that hold missing activities, to get their dates
        want = {str(sec.get("number", sec.get("section", ""))) for _, _, _, sec in missing}
        for sid in sorted(want - {""})[:30]:
            try:
                parse_course_page(m, course, m.page("/course/view.php?id=%s&section=%s" % (course["id"], sid)),
                                  items, seen)
            except Exception:
                pass
        for cid, mod, cm, sec in missing:
            if cid in seen:
                continue
            seen.add(cid)
            items.append({"cmid": cid, "modname": mod, "course": course["name"],
                          "section": text(sec.get("title") or sec.get("name")), "name": text(cm.get("name")),
                          "opens": 0, "due": 0, "url": cm.get("url") or "%s/mod/%s/view.php?id=%s" % (m.base, mod, cid)})
    else:
        for link in section_links(page, course["id"]):
            try:
                parse_course_page(m, course, m.page(link), items, seen)
            except Exception:
                pass
    return items


def status_of(it, now):
    if it["modname"] not in ACTIVITY_TYPES:
        return ""
    ev = it.get("event")
    if ev:
        return "עבר המועד" if ev["overdue"] else "פתוח"
    if it.get("due") and it["due"] < now:
        return "נסגר"
    return "הוגש או לא דורש פעולה" if it["modname"] == "assign" else "הושלם או לא דורש פעולה"


# ---------- Google Sheet (optional) ----------
SHEET_ERRORS = {"קוד חיבור שגוי": "wrong connection key"}


def sheet_post(url, key, payload):
    r = requests.post(url, data=json.dumps(dict(payload, key=key)).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, timeout=120)
    try:
        j = r.json()
    except ValueError:
        raise RuntimeError("the sheet did not answer (HTTP %s); check the web app access is Anyone" % r.status_code)
    if not j.get("ok"):
        raise RuntimeError("the sheet rejected the data: %s" % SHEET_ERRORS.get(j.get("error"), "error"))
    return j


def sheet_id(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def sheet_known(st, url):
    """The tasks that were in this sheet after the last sync. For them the sheet decides what is done. Any other
    task (a new sheet, a course that could not be read last time) is new to it, so our ticks must be sent."""
    k = st.get("sheet_known")
    if isinstance(k, dict):
        return set(k.get("keys") or []) if k.get("sheet") == sheet_id(url) else set()
    last = st.get("last_result") or ""      # 2.1.15 and older did not keep this list
    return set(st.get("items", {})) if "sheet updated" in last and "could not read" not in last else set()


# ---------- sync ----------
SYNC = {"running": False, "step": "", "changed": 0}
SYNC_CHILD = {"p": None}
SYNC_MARK = "sync.running"      # exists while any process of this app syncs (the window, the widget's helper, the 3-hour task)


def sync_running():
    """True while this process, the widget's sync helper, or another process of the app is syncing."""
    if SYNC["running"]:
        return True
    p = SYNC_CHILD["p"]
    if p is not None and p.poll() is None:
        return True
    try:
        return time.time() - os.path.getmtime(path(SYNC_MARK)) < 300     # a crashed sync leaves it behind
    except OSError:
        return False


def start_sync_process():
    """The widget never syncs in its own process: signing in and reading every course is a lot of Python
    work, and the widget's window thread needs the same interpreter for every event. A separate
    'MoodleHomework.exe --sync' does it and writes state.json, which the widget then reads."""
    if sync_running():
        return
    try:
        SYNC_CHILD["p"] = spawn(launch_args("--sync"), creationflags=0x08000000 if os.name == "nt" else 0,
                                close_fds=True)
        dlog("sync helper started (pid %s)" % SYNC_CHILD["p"].pid)
    except OSError as e:
        log("could not start the sync helper: %s" % e)


@timed("sync()")
def sync(base_url=None):
    """Signs in, reads every course, updates state.json. Returns a short result line."""
    with STATE_LOCK:
        if SYNC["running"]:
            return "already syncing"
        SYNC["running"] = True
    try:
        with open(path(SYNC_MARK), "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    try:
        return _sync(base_url or BASE_URL)
    except AuthError:
        log("Sync failed: Moodle did not accept the username or password")
        with STATE_LOCK:
            st = load_state()
            st["last_result"], st["last_ok"], st["last_try"] = AUTH_FAILED_HE, False, int(time.time())
            st["last_error"] = "auth"
            write_json("state.json", st)
        return AUTH_FAILED_HE
    except Exception as e:
        msg = redact("Sync failed: %s" % e)
        log(msg + "\n" + traceback.format_exc())
        with STATE_LOCK:
            st = load_state()
            st["last_result"], st["last_ok"], st["last_try"] = msg, False, int(time.time())
            st["last_error"] = "other"
            write_json("state.json", st)
        return msg
    finally:
        SYNC["running"], SYNC["step"] = False, ""
        try:
            os.remove(path(SYNC_MARK))
        except OSError:
            pass


def drop_opening_as_due(it, own_due, open_before):
    """A quiz with an opening time and no closing time is on Moodle's timeline at its opening time. That is not
    a due date: without this the task shows as late from the moment it opens.
    own_due: the due date from the task itself, 0 when only the timeline had one. open_before: the opening time
    found by an earlier sync, for a time when the course page, where it is written, cannot be read."""
    if not it["opens"] and not own_due:
        it["opens"] = open_before
    it["open_only"] = bool(it["opens"] and it["due"] and abs(it["due"] - it["opens"]) <= 60 and
                           (not own_due or it["modname"] == "quiz"))
    if it["open_only"]:
        it["due"] = 0
        if it["event"]:
            it["event"] = dict(it["event"], overdue=False)


def item_changes(old, new):
    """What changed in Moodle for a task the app already knew: Hebrew phrases, [] when nothing did.
    A task that is new since the last sync counts as a change too."""
    if not old:
        return ["משימה חדשה"]
    what = []
    od, nd = int(old.get("due") or 0), int(new.get("due") or 0)
    if od != nd and abs(od - nd) > 60:
        what.append("נוסף מועד הגשה" if not od else "מועד ההגשה בוטל" if not nd else "מועד ההגשה השתנה")
    if (old.get("name") or "") != (new.get("name") or "") and old.get("name"):
        what.append("השם השתנה")
    oo, no = int(old.get("opens") or 0), int(new.get("opens") or 0)
    if oo and no and abs(oo - no) > 60:
        what.append("מועד הפתיחה השתנה")
    return what


def mark_seen(keys):
    """The user saw the changes: keys is a list, or None for all of them."""
    with STATE_LOCK:
        st = load_state()
        for k, v in st["items"].items():
            if v.get("changed") and (keys is None or k in keys):
                v.pop("changed", None)
        write_json("state.json", st)
    return {"ok": True}


def notify(title, body):
    """A Windows notification. Returns True when it was shown."""
    if os.name != "nt":
        return False
    try:
        from winrt.windows.ui.notifications import ToastNotificationManager, ToastNotification
        from winrt.windows.data.xml.dom import XmlDocument
        doc = XmlDocument()
        doc.load_xml('<toast><visual><binding template="ToastGeneric"><text>%s</text><text>%s</text></binding>'
                     '</visual></toast>' % (html.escape(title), html.escape(body)))
        if PACKAGE:
            notifier = ToastNotificationManager.create_toast_notifier()
        else:       # outside a package Windows needs a registered app id: this one is PowerShell's
            notifier = ToastNotificationManager.create_toast_notifier(
                "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe")
        notifier.show(ToastNotification(doc))
        return True
    except Exception as e:
        log("notification failed: %s" % e)
        return False


# ---------- reminders for tasks added by hand ----------
REMIND_TASK = "Moodle Homework reminders"


def today_str():
    return time.strftime("%Y-%m-%d")


def due_reminders(st):
    """Tasks added by hand whose reminder day has come and that were not reminded yet."""
    t = today_str()
    return [v for v in st.get("manual", {}).values()
            if v.get("remind") and v["remind"] <= t and not v.get("reminded") and not v.get("done")]


def check_reminders():
    """Shows the reminders that are due. Runs at sign-in, at 9:00, and whenever the app or widget starts,
    so a reminder comes at the earlier of 'the computer was turned on' and 9:00 on its day."""
    with STATE_LOCK:
        st = load_state()
        due = due_reminders(st)
        if not due:
            return 0
        for v in due:
            st["manual"][v["key"]]["reminded"] = True
        write_json("state.json", st)
    for v in due:
        when = ""
        if v.get("due"):
            when = " · להגשה עד " + time.strftime("%d/%m", time.localtime(v["due"]))
        notify("תזכורת: " + v["name"], (v.get("course") or "") + when)
        log("reminder shown: %s" % v["key"])
    update_reminder_task()
    return len(due)


def schtasks_exe():
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "schtasks.exe")


def update_reminder_task():
    """The Windows task that wakes the app for reminders exists only while a reminder is waiting:
    at every sign-in (30 s after) and every day at 9:00, and as soon as possible if 9:00 was missed."""
    if os.name != "nt":
        return
    with STATE_LOCK:
        waiting = [v for v in load_state().get("manual", {}).values()
                   if v.get("remind") and not v.get("reminded") and not v.get("done")]
    if not waiting:
        subprocess.run([schtasks_exe(), "/Delete", "/TN", REMIND_TASK, "/F"], capture_output=True)
        return
    args = launch_args("--remind")
    user = "%s\\%s" % (os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", ""))
    esc = lambda s: html.escape(s, quote=False)
    xml = ('<?xml version="1.0" encoding="UTF-16"?>\n'
           '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
           '<RegistrationInfo><Description>לוח שיעורי בית: תזכורות</Description></RegistrationInfo>'
           '<Triggers><LogonTrigger><Enabled>true</Enabled><UserId>%s</UserId><Delay>PT30S</Delay></LogonTrigger>'
           '<CalendarTrigger><StartBoundary>2026-01-01T09:00:00</StartBoundary><Enabled>true</Enabled>'
           '<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger></Triggers>'
           '<Principals><Principal id="Author"><UserId>%s</UserId><LogonType>InteractiveToken</LogonType>'
           '<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>'
           '<Settings><StartWhenAvailable>true</StartWhenAvailable><DisallowStartIfOnBatteries>false'
           '</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>'
           '<ExecutionTimeLimit>PT5M</ExecutionTimeLimit><MultipleInstancesPolicy>IgnoreNew'
           '</MultipleInstancesPolicy></Settings>'
           '<Actions Context="Author"><Exec><Command>%s</Command><Arguments>%s</Arguments></Exec></Actions></Task>'
           % (esc(user), esc(user), esc(args[0]), esc(" ".join('"%s"' % a if " " in a else a for a in args[1:]))))
    f = path("remind-task.xml")
    try:
        with open(f, "w", encoding="utf-16") as fh:
            fh.write(xml)
        r = subprocess.run([schtasks_exe(), "/Create", "/TN", REMIND_TASK, "/XML", f, "/F"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            log("reminder task: %s" % (r.stderr or r.stdout).strip())
    finally:
        try:
            os.remove(f)
        except OSError:
            pass


def _sync(base_url):
    settings = load_settings()
    user, pw = settings.get("username"), secret_get("moodle_password")
    if not (user and pw):
        raise RuntimeError("Moodle username or password is not set (open Settings)")
    SYNC["step"] = "signing in"
    m = Moodle(base_url)
    try:
        m.login(user, pw)
    except requests.RequestException as e:
        raise RuntimeError("no connection to Moodle (%s)" % e.__class__.__name__)
    SYNC["step"] = "reading courses"
    dlog("sync: signed in, mode=%s" % m.mode)
    courses = get_courses(m)
    try:
        events = get_events(m)
    except Exception:
        events = {}
    due, assign_opens = get_assign_due(m, courses)
    items, failed = [], []
    for i, c in enumerate(courses):
        SYNC["step"] = "reading course %d of %d" % (i + 1, len(courses))
        try:
            items += get_contents(m, c)
        except Exception:
            failed.append(c["name"])
    now = int(time.time())
    modes = settings.get("course_modes", {})
    # anything that Moodle's own timeline lists as a to-do is included, even if its course page was not read
    have = {it["cmid"] for it in items}
    for cmid, ev in events.items():
        if cmid not in have and ev.get("modname"):
            items.append({"cmid": cmid, "modname": ev["modname"], "course": ev.get("course") or "",
                          "section": "", "name": ev.get("name") or "", "opens": 0, "due": 0,
                          "url": ev.get("url") or "%s/mod/%s/view.php?id=%s" % (m.base, ev["modname"], cmid)})
    with STATE_LOCK:
        prev = load_state()
    open_at = {k: int(v.get("open_at") or 0) for d in (prev.get("gone") or {}, prev["items"]) for k, v in d.items()}
    for it in items:
        ev = events.get(it["cmid"])
        it["event"] = ev
        it_due = it.get("due")
        it["due"] = due.get(it["cmid"]) or int(it.get("due") or 0) or (ev["timesort"] if ev else 0)
        it["opens"] = max(int(it.get("opens") or 0), assign_opens.get(it["cmid"], 0))
        drop_opening_as_due(it, due.get(it["cmid"]) or int(it_due or 0), open_at.get("cm:" + it["cmid"], 0))
        it["hw"] = is_homework(it)
        it["submit"] = is_submit(it, modes)

    hidden = set(settings.get("hidden_courses") or [])
    url, key = settings.get("sheet_url"), secret_get("sheet_key")
    with STATE_LOCK:
        st = load_state()
        known = sheet_known(st, url) if url and key else set()
        old = st.get("items", {})
        first_sync = not old
        # tasks that dropped out of a sync for a while (a timeline-only quiz, a hidden section, a keyword change)
        # come back with their tick and without a "new task" badge
        gone = st.get("gone") if isinstance(st.get("gone"), dict) else {}
        new, n_changed = {}, 0
        for it in items:
            if not it["hw"]:
                continue
            k = "cm:" + it["cmid"]
            o = old.get(k) or gone.get(k) or {}
            new[k] = {"key": k, "course": it["course"], "name": it["name"], "modname": it["modname"],
                      "type": MODTYPE_HE.get(it["modname"], it["modname"]), "submit": it["submit"],
                      "due": it["due"], "opens": it["opens"] if it["opens"] > now else 0,
                      "status": "ייפתח" if it["opens"] > now else status_of(it, now), "url": it["url"],
                      "section": it["section"], "first_seen": o.get("first_seen") or now,
                      "done": bool(o.get("done"))}
            if it["open_only"]:
                new[k]["open_at"] = it["opens"]
            if it["open_only"] and abs(int(o.get("due") or 0) - it["opens"]) <= 60:
                o = dict(o, due=0)      # saved by 2.1.15 or older: not a due date that was cancelled in Moodle
            what = [] if first_sync else item_changes(o, new[k])
            if what:
                new[k]["changed"] = {"t": now, "what": what, "old_due": int(o.get("due") or 0)}
                if not new[k]["done"] and it["course"] not in hidden:
                    n_changed += 1
            elif o.get("changed"):
                new[k]["changed"] = o["changed"]        # shown until the user marks it as seen
        failed_set = set(failed)
        for k, o in old.items():             # a course that could not be read this time keeps its tasks as they were
            if k not in new and o.get("course") in failed_set:
                new[k] = o
        for k, o in old.items():
            if k not in new:
                gone[k] = dict(o, gone_t=now)
        gone = {k: v for k, v in gone.items() if k not in new and now - int(v.get("gone_t") or 0) < 200 * 86400}
        st["gone"] = dict(sorted(gone.items(), key=lambda kv: -int(kv[1].get("gone_t") or 0))[:500])
        st["items"] = new
        SYNC["changed"] = n_changed
        st["courses"] = [c["name"] for c in courses]
        sent = {"cm:" + it["cmid"] for it in items if it["hw"]}
        unread = {k for k, v in new.items() if v.get("course") in failed_set}
        ticks = {k: True for k in (sent | unread) - known if new[k]["done"]}
        ticks.update(st.get("pending_done", {}))
        before = {k: v["done"] for k, v in new.items()}
        # written before the request: if its answer is lost, tasks it left out are not taken for known ones
        st["sheet_known"] = {"sheet": sheet_id(url), "keys": sorted(known & sent)} if url and key else {}
        write_json("state.json", st)

    sheet_note = ""
    if url and key:
        SYNC["step"] = "sending to the sheet"
        try:
            j = sheet_post(url, key, {"mode": m.mode, "courses": [c["name"] for c in courses], "items": items,
                                      "failed": failed, "set_done": ticks})
            done = set(j.get("done") or [])
            # the new Code.gs also keeps (and answers for) the rows of courses that could not be read
            in_sheet = sent | {k for k in j.get("keys") or [] if isinstance(k, str)}
            with STATE_LOCK:
                st = load_state()
                waiting = st.get("pending_done", {})
                for k, v in st["items"].items():
                    if k not in in_sheet:
                        continue            # its course was not read, so the sheet's answer says nothing about it
                    if v["done"] != before.get(k, v["done"]) or (k in waiting and waiting[k] != ticks.get(k)):
                        continue            # ticked or unticked while the sheet was answering
                    v["done"] = k in done
                st["pending_done"] = {k: x for k, x in waiting.items() if ticks.get(k) != x}
                st["sheet_known"] = {"sheet": sheet_id(url), "keys": sorted(in_sheet)}
                write_json("state.json", st)
                SYNC["changed"] = sum(1 for v in st["items"].values()
                                      if (v.get("changed") or {}).get("t") == now and not v.get("done")
                                      and v.get("course") not in hidden)
            sheet_note = ", sheet updated"
        except Exception as e:
            sheet_note = ", sheet not updated (%s)" % redact(e)

    with STATE_LOCK:
        st = load_state()
        n_open = sum(1 for v in st["items"].values() if not v["done"])
        msg = "Synced %d courses: %d homework items, %d not done%s%s%s." % (
            len(courses), len(st["items"]), n_open,
            (", %d changed in Moodle" % SYNC["changed"]) if SYNC["changed"] else "",
            (", could not read %d course(s)" % len(failed)) if failed else "", sheet_note)
        st["last_sync"] = st["last_try"] = int(time.time())
        st["last_result"], st["last_ok"], st["last_error"] = msg, True, ""
        write_json("state.json", st)
    log(msg)
    return msg


def set_done(key, done):
    with STATE_LOCK:
        st = load_state()
        if key in st["manual"]:
            st["manual"][key]["done"] = bool(done)
            write_json("state.json", st)
            return True
        if key not in st["items"]:
            return False
        st["items"][key]["done"] = bool(done)
        st.setdefault("pending_done", {})[key] = bool(done)
        write_json("state.json", st)
    settings = load_settings()
    url, skey = settings.get("sheet_url"), secret_get("sheet_key")
    if url and skey:
        def push():
            try:
                with STATE_LOCK:
                    pend = dict(load_state().get("pending_done", {}))
                if not pend:
                    return
                sheet_post(url, skey, {"action": "set_done", "done": pend})
                with STATE_LOCK:
                    st2 = load_state()
                    for k, v in pend.items():
                        if st2.get("pending_done", {}).get(k) == v:
                            st2["pending_done"].pop(k, None)
                    write_json("state.json", st2)
            except Exception as e:
                log("Could not update the sheet: %s" % e)
        threading.Thread(target=push, daemon=True).start()
    else:
        with STATE_LOCK:
            st = load_state()
            st["pending_done"], st["sheet_known"] = {}, {}      # a sheet connected later gets all the ticks
            write_json("state.json", st)
    return True


# ---------- tasks added by hand, and the widget's chosen tasks ----------
def clean_text(v, n):
    return "".join(ch for ch in str(v or "") if ch.isprintable()).strip()[:n]


def course_names(names, most):
    """Course names exactly as Moodle gave them: they are compared with the tasks' course names."""
    return [c[:1000] for c in names if isinstance(c, str) and c.strip()][:most]


def safe_link(link):
    """A plain http(s) address, rebuilt from its parts, or '' if it is anything else."""
    from urllib.parse import urlsplit, urlunsplit
    if re.search(r'[\s"<>\\^`|{}]', link):
        return ""
    try:
        u = urlsplit(link)
    except ValueError:
        return ""
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        return ""
    return urlunsplit((u.scheme.lower(), u.netloc, u.path, u.query, u.fragment))


def save_manual(body):
    name = clean_text(body.get("name"), 200)
    if not name:
        return {"ok": False, "error": "צריך לכתוב שם למטלה."}
    link = clean_text(body.get("link"), 1000)
    if link:
        link = safe_link(link)
        if not link:
            return {"ok": False, "error": "הקישור צריך להיות כתובת אינטרנט מלאה שמתחילה ב-http:// או https://"}
    try:
        due = int(body.get("due") or 0)
    except (TypeError, ValueError):
        due = 0
    remind = str(body.get("remind") or "")
    if remind and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", remind):
        return {"ok": False, "error": "תאריך התזכורת לא תקין."}
    with STATE_LOCK:
        st = load_state()
        key = str(body.get("key") or "")
        if key not in st["manual"]:
            key = "m:" + secrets.token_hex(5)
            st["manual"][key] = {"key": key, "first_seen": int(time.time()), "done": False}
        it = st["manual"][key]
        it.update({"name": name, "course": clean_text(body.get("course"), 120) or "אישי",
                   "due": max(0, due), "submit": bool(body.get("submit")), "url": link,
                   "note": clean_text(body.get("note"), 300)})
        if remind != it.get("remind", ""):
            it["reminded"] = False          # a new day: remind again
        it["remind"] = remind
        write_json("state.json", st)
    threading.Thread(target=update_reminder_task, daemon=True).start()
    return {"ok": True, "key": key}


def delete_manual(key):
    with STATE_LOCK:
        st = load_state()
        ok = st["manual"].pop(key, None) is not None
        st["widget_pins"].pop(key, None)
        write_json("state.json", st)
    threading.Thread(target=update_reminder_task, daemon=True).start()
    return {"ok": ok}


def set_pin(key, on):
    log("star %s: %s" % ("on" if on else "off", key))
    with STATE_LOCK:
        st = load_state()
        if key not in st["items"] and key not in st["manual"]:
            return {"ok": False}
        if on:
            st["widget_pins"][key] = True
        else:
            st["widget_pins"].pop(key, None)
        write_json("state.json", st)
    return {"ok": True}


WIDGET_ORDER_MAX = 300


def set_widget_order(keys):
    """The order the user dragged the widget's tasks into: a list of task keys, first = top. Keys of tasks
    that no longer exist are dropped. An empty list goes back to the automatic order (by due date)."""
    with STATE_LOCK:
        st = load_state()
        known = set(st["items"]) | set(st["manual"])
        out, seen = [], set()
        for k in keys[:WIDGET_ORDER_MAX]:
            if k in known and k not in seen:
                seen.add(k)
                out.append(k)
        if st.get("widget_order") != out:
            st["widget_order"] = out
            write_json("state.json", st)
    return {"ok": True, "order": out}


def manual_items(st, now):
    out = []
    for v in st.get("manual", {}).values():
        it = dict(v)
        it.update({"manual": True, "modname": "manual", "type": "ידני", "opens": 0, "section": "",
                   "status": "הושלם" if it.get("done") else ("באיחור" if it.get("due") and it["due"] < now else "פתוח")})
        out.append(it)
    return out


# ---------- automatic sync (Windows Task Scheduler + sign-in) ----------
def detach_from_bundle():
    """The one-file exe unpacks itself into a temporary _MEI folder and deletes it on exit. Programs this
    process starts (the widget, Chrome) must not keep using that folder, or Windows shows
    'Failed to remove temporary directory'. So the widget gets its own copy, and nothing runs from there."""
    if not getattr(sys, "frozen", False):
        return
    for k in list(os.environ):
        if k.startswith("_PYI_") or k == "_MEIPASS2":   # these tell a new copy to reuse this one's folder
            os.environ.pop(k, None)
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"    # PyInstaller 6.9+: start the next copy fresh
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        os.chdir(DATA_DIR)          # never keep the temporary folder as the working folder
    except OSError:
        pass


def child_env():
    """Environment for programs this process starts, without the temporary folder on PATH."""
    env = dict(os.environ)
    mei = getattr(sys, "_MEIPASS", None)
    if mei and env.get("PATH"):
        env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep)
                                      if not os.path.normcase(p).startswith(os.path.normcase(mei)))
    return env


def spawn(args, **kw):
    kw.setdefault("cwd", DATA_DIR)
    kw.setdefault("env", child_env())
    return subprocess.Popen(args, **kw)


def clean_old_bundles():
    """Removes temporary folders that earlier runs of this app could not delete. A folder still in use
    cannot be renamed on Windows, so only folders nobody uses any more are removed."""
    mei = getattr(sys, "_MEIPASS", None)
    if not mei or not os.path.basename(mei).startswith("_MEI"):     # only the one-file exe unpacks to Temp
        return
    tmp = os.path.dirname(mei)
    try:
        names = os.listdir(tmp)
    except OSError:
        return
    for n in names:
        d = os.path.join(tmp, n)
        if not n.startswith("_MEI") or os.path.normcase(d) == os.path.normcase(mei):
            continue
        try:
            if not (os.path.isfile(os.path.join(d, "widget.html")) and os.path.isfile(os.path.join(d, "guide.html"))):
                continue            # not ours
            if time.time() - os.path.getmtime(d) < 600:
                continue
            gone = d + "-old"
            os.rename(d, gone)      # fails while any program still uses the folder
            shutil.rmtree(gone, ignore_errors=True)
        except OSError:
            pass


def store_alias():
    """The Store package registers MoodleHomework.exe as a command, so Task Scheduler can start it."""
    return os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps", "MoodleHomework.exe")


def launch_args(arg):
    if PACKAGE and os.path.isfile(store_alias()):
        return [store_alias(), arg]
    if getattr(sys, "frozen", False):
        return [sys.executable, arg]
    pyw = sys.executable.replace("python.exe", "pythonw.exe")
    return [pyw if os.path.isfile(pyw) else sys.executable, os.path.abspath(__file__), arg]


def launch_command(arg="--sync"):
    return " ".join('"%s"' % a if not a.startswith("--") else a for a in launch_args(arg))


def startup_vbs(kind="sync"):
    return os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup",
                        "MoodleHomework-%s.vbs" % kind)


def remove_old_startup_files():
    """2.1.4 and older started things at sign-in with .vbs files in the Startup folder. Start with Windows
    is now one entry (the package's startup task, or the Run key), so those files go."""
    for kind in ("widget", "sync"):
        try:
            os.remove(startup_vbs(kind))
        except OSError:
            pass


# Start with Windows. The Store version uses the package's startup task (Settings > Apps > Startup and
# Task Manager show it, and the user can turn it off there too). Outside a package: the HKCU Run key.
STARTUP_TASK_ID = "MoodleHomeworkStartup"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _startup_task(action):
    """'state' or 'enable' or 'disable' on the package's StartupTask. Returns its state afterwards:
    'enabled', 'disabled', 'off_by_user' (turned off in Windows Settings), 'by_policy', or 'unavailable'."""
    import asyncio
    from winrt.windows.applicationmodel import StartupTask, StartupTaskState

    async def run():
        task = await StartupTask.get_async(STARTUP_TASK_ID)
        if action == "enable" and task.state == StartupTaskState.DISABLED:
            await task.request_enable_async()
        elif action == "disable" and task.state == StartupTaskState.ENABLED:
            task.disable()
        return task.state
    state = asyncio.run(run())
    return {StartupTaskState.ENABLED: "enabled", StartupTaskState.ENABLED_BY_POLICY: "enabled",
            StartupTaskState.DISABLED: "disabled",
            StartupTaskState.DISABLED_BY_USER: "off_by_user"}.get(state, "by_policy")


def _run_key(action):
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
        if action == "enable":
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, launch_command("--startup"))
        elif action == "disable":
            try:
                winreg.DeleteValue(k, APP)
            except FileNotFoundError:
                pass
        try:
            winreg.QueryValueEx(k, APP)
            return "enabled"
        except FileNotFoundError:
            return "disabled"


def startup_entry(action="state"):
    """The Windows side of 'start with Windows'. Never raises: 'unavailable' when it cannot be read."""
    if os.name != "nt":
        return "unavailable"
    try:
        return _startup_task(action) if PACKAGE else _run_key(action)
    except Exception as e:
        log("start with Windows (%s): %s" % (action, e))
        return "unavailable"


def set_start_with_windows(on):
    """Turns the Windows entry on or off. Returns '' or a message for the user."""
    remove_old_startup_files()
    state = startup_entry("enable" if on else "disable")
    log("start with Windows: %s -> %s" % ("on" if on else "off", state))
    if not on:
        if state in ("enabled", "unavailable"):
            return "לא הצלחתי לכבות את ההפעלה עם Windows. אפשר לכבות אותה בהגדרות של Windows > אפליקציות > אתחול."
        return ""
    if state == "enabled":
        return ""
    if state == "off_by_user":
        return ("Windows חוסם את ההפעלה כי היא כובתה בהגדרות של Windows. "
                "כדי להפעיל: הגדרות > אפליקציות > אתחול, ולהדליק את 'לוח שיעורי בית'.")
    if state == "by_policy":
        return "ההפעלה עם Windows חסומה במחשב הזה על ידי מדיניות של הארגון."
    return "לא הצלחתי להפעיל את האפליקציה עם Windows."


def sync_startup_entry():
    """Keeps the Windows entry in line with the setting, once per start of the app window: an entry left
    on by an older version is turned off when the setting is off, and a lost one is put back."""
    s = load_settings()
    want = s["startup"]["on"]
    state = startup_entry()
    if state == "unavailable" or state in ("off_by_user", "by_policy") and want:
        return
    if (state == "enabled") != want:
        set_start_with_windows(want)
    elif not PACKAGE and want:
        startup_entry("enable")              # the exe may have moved: point the Run key at this copy
    remove_old_startup_files()


def set_auto_sync(on):
    if os.name != "nt":
        return "auto sync is only for Windows"
    if on:
        r = subprocess.run([schtasks_exe(), "/Create", "/TN", TASK_NAME, "/TR", launch_command(), "/SC", "HOURLY",
                            "/MO", "3", "/F"], capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        return "" if r.returncode == 0 else (r.stderr or r.stdout or "schtasks failed").strip()
    subprocess.run([schtasks_exe(), "/Delete", "/TN", TASK_NAME, "/F"], capture_output=True, creationflags=CREATE_NO_WINDOW)
    return ""


# ---------- window (local web page) ----------
TOKEN = secrets.token_urlsafe(24)
# The app's own pages are served only with this in their address (?key=...). The pages carry TOKEN, and
# 127.0.0.1 is shared by every account on the computer: without it another account could read TOKEN.
PAGE_KEY = secrets.token_urlsafe(24)
STARTUP_STATE = {"v": "unavailable"}     # the Windows entry for 'start with Windows', read when the window opens
LAST_PING = {"t": None}
PING_LIMIT = 180        # Chrome lets a page that was minimised for 5 minutes run its timers only once a minute
EXIT = {"on": False, "event": threading.Event(), "sent": threading.Event()}
MODES = ("auto", "light", "dark")
# the list view (filters, sort, list/table) is kept in settings.json: the page's own storage is lost on every start,
# because the window's address gets a new port each time
VIEW_CHOICES = {"layout": ("list", "table"), "kind": ("all", "sub", "pr"), "sort": ("smart", "course", "new"),
                "tsort": ("name", "course", "kind", "due")}


def clean_view(v):
    out = {}
    if not isinstance(v, dict):
        return out
    for k, ok in VIEW_CHOICES.items():
        if v.get(k) in ok:
            out[k] = v[k]
    if v.get("tdir") in (1, -1) and not isinstance(v.get("tdir"), bool):
        out["tdir"] = v["tdir"]
    if "course" in v:
        out["course"] = clean_text(v.get("course"), 120)
    return out


def resource(name):
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(base, name), encoding="utf-8") as f:
        return f.read()


def resource_bytes(name):
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(base, name), "rb") as f:
        return f.read()


def public_state():
    with STATE_LOCK:
        st = load_state()
    s = load_settings()
    now = int(time.time())
    hidden = set(s.get("hidden_courses") or [])
    items = [it for it in list(st.get("items", {}).values()) + manual_items(st, now) if it.get("course") not in hidden]
    pins = st.get("widget_pins", {})
    for it in items:
        it["pinned"] = bool(pins.get(it["key"]))
    if ROLE["widget"]:
        n = sum(1 for it in items if it["pinned"] and not it.get("done"))
        if WIDGET.get("stars") != n:
            log("widget: %d starred task(s) to show" % n)
            WIDGET["stars"] = n
        look = "theme %s, mode %s" % (s["theme"], s.get("mode", "auto"))
        if WIDGET.get("look") != look:
            log("widget: " + look)
            WIDGET["look"] = look
        for it in items:
            if it.get("opens") and it["opens"] <= now:
                it["opens"] = 0
    return {
        "items": items,
        "courses": st.get("courses", []),
        "last_sync": st.get("last_sync", 0), "last_result": st.get("last_result", ""),
        "last_ok": st.get("last_ok"), "syncing": sync_running(), "step": SYNC["step"],
        "settings": {"mode": s.get("mode", "auto"), "theme": s["theme"], "widget": s["widget"]},
        "widget_order": list(st.get("widget_order") or []),
        "version": VERSION,
    } if ROLE["widget"] else {
        "items": items,
        "courses": [c for c in st.get("courses", []) if c not in hidden],
        "all_courses": st.get("courses", []),
        "last_sync": st.get("last_sync", 0), "last_result": st.get("last_result", ""),
        "last_ok": st.get("last_ok"), "syncing": sync_running(), "step": SYNC["step"],
        "last_error": st.get("last_error", ""), "last_try": st.get("last_try", 0),
        "settings": {"username": s.get("username", ""), "course_modes": s.get("course_modes", {}),
                     "sheet_url": s.get("sheet_url", ""), "auto_sync": bool(s.get("auto_sync")),
                     "mode": s.get("mode", "auto"), "theme": s["theme"], "startup": s["startup"],
                     "view": dict(clean_view(s.get("view")), layout=(clean_view(s.get("view")).get("layout")
                                  or ("table" if s.get("table_view") else "list"))),
                     "hidden_courses": sorted(hidden), "table_view": bool(s.get("table_view")),
                     "chrome_login": bool(s.get("chrome_login", True)), "widget": s["widget"],
                     "has_password": bool(secret_get("moodle_password")),
                     "has_sheet_key": bool(secret_get("sheet_key"))},
        "keyring_ok": _keyring() is not None, "version": VERSION, "chrome": bool(find_chrome()),
        "startup_state": STARTUP_STATE["v"], "store": bool(PACKAGE),
    }


def save_settings(body):
    with WRITE_LOCK:               # one change at a time, so two saves never undo each other
        return _save_settings(body)


def _save_settings(body):
    s = load_settings()
    old_sheet = s.get("sheet_url")
    msgs = []
    if "username" in body:
        s["username"] = str(body["username"]).strip()
    if body.get("password"):
        secret_set("moodle_password", "".join(ch for ch in body["password"] if ch.isprintable()))
        CHROME.forget()
    if isinstance(body.get("course_modes"), dict):
        s["course_modes"] = {k: v for k, v in body["course_modes"].items() if v in ("auto", "submit", "practice")}
    if "sheet_url" in body:
        u = str(body["sheet_url"]).strip()
        if u and not u.startswith("https://script.google.com/"):
            return {"ok": False, "error": "כתובת הגיליון צריכה להתחיל ב-https://script.google.com/"}
        s["sheet_url"] = u
    if body.get("sheet_key"):
        secret_set("sheet_key", "".join(ch for ch in body["sheet_key"] if ch.isalnum()))
    if body.get("remove_sheet"):
        s["sheet_url"] = ""
        secret_set("sheet_key", "")
    if body.get("mode") in MODES:
        s["mode"] = body["mode"]
    if body.get("theme") in THEMES:
        s["theme"] = body["theme"]
    if isinstance(body.get("view"), dict):
        s["view"] = dict(clean_view(s.get("view")), **clean_view(body["view"]))
        if "layout" in s["view"]:
            s["table_view"] = s["view"]["layout"] == "table"
    if "chrome_login" in body:
        s["chrome_login"] = bool(body["chrome_login"])
    if "table_view" in body:
        s["table_view"] = bool(body["table_view"])
    if isinstance(body.get("hidden_courses"), list):
        s["hidden_courses"] = course_names(body["hidden_courses"], 100)
    if isinstance(body.get("widget"), dict):
        w, b = s["widget"], body["widget"]
        for k, lo, hi in (("count", 3, 15), ("scale", 80, 140), ("width", 260, 520)):
            if isinstance(b.get(k), (int, float)) and not isinstance(b.get(k), bool):
                w[k] = int(min(hi, max(lo, b[k])))
        for k in ("on_top", "only_submit", "fill", "group_course"):
            if k in b:
                w[k] = bool(b[k])
        if isinstance(b.get("courses"), list):
            w["courses"] = course_names(b["courses"], 50)
        w.pop("opacity", None)
        if "on_top" in b:
            threading.Thread(target=widget_level, daemon=True).start()
    if isinstance(body.get("startup"), dict):
        b, st = body["startup"], s["startup"]
        if b.get("open") in STARTUP_OPENS:
            st["open"] = b["open"]
        if "on" in b:
            err = set_start_with_windows(bool(b["on"]))
            STARTUP_STATE["v"] = startup_entry()
            st["on"] = bool(b["on"]) and not err
            if err:
                msgs.append(err)
        s["widget"]["autostart"] = st["on"]     # read by 2.1.4 and older, if the user ever goes back
    if "auto_sync" in body and bool(body["auto_sync"]) != bool(s.get("auto_sync")):
        err = set_auto_sync(bool(body["auto_sync"]))
        if err:
            msgs.append("סנכרון אוטומטי: " + err)
        else:
            s["auto_sync"] = bool(body["auto_sync"])
    write_json("settings.json", s)
    # re-tag items with the new course settings right away
    with STATE_LOCK:
        st = load_state()
        if s.get("sheet_url") != old_sheet:
            st["sheet_known"] = {}              # another sheet: it gets all our ticks at the next sync
        for v in st.get("items", {}).values():
            v["submit"] = is_submit({"course": v["course"], "modname": v["modname"]}, s["course_modes"])
        write_json("state.json", st)
    return {"ok": True, "note": " ".join(msgs)}


def forget_all():
    secret_set("moodle_password", "")
    secret_set("sheet_key", "")
    set_auto_sync(False)
    set_start_with_windows(False)
    STARTUP_STATE["v"] = startup_entry()
    CHROME.forget()
    names = [n for n in os.listdir(path("")) if re.match(r"(state|settings)\.json(\.damaged-.*)?$", n)]
    for n in names:
        try:
            os.remove(path(n))
        except OSError:
            pass
    shutil.rmtree(path("chrome-moodle"), ignore_errors=True)


# ---------- Chrome: open a task already signed in ----------
def find_chrome():
    cands = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ] if os.name == "nt" else []
    for c in cands:
        if c and "%" not in c and os.path.isfile(c):
            return c
    return shutil.which("chrome") or shutil.which("google-chrome")


def find_edge():
    if os.name != "nt":
        return shutil.which("msedge")
    for c in (r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
              r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"):
        c = os.path.expandvars(c)
        if "%" not in c and os.path.isfile(c):
            return c
    return None


# The app's own window is a Chrome or Edge window with a profile only the app uses. The browser's own popups
# (save password, "sign in to Chrome", translate, site notifications, "restore pages") are turned off there.
QUIET_FLAGS = ["--no-first-run", "--no-default-browser-check", "--hide-crash-restore-bubble", "--disable-notifications",
               "--disable-sync", "--disable-features=Translate"]
QUIET_PREFS = {
    "credentials_enable_service": False,
    "credentials_enable_autosignin": False,
    "translate": {"enabled": False},
    "autofill": {"profile_enabled": False, "credit_card_enabled": False},
    "signin": {"allowed": False, "allowed_on_next_startup": False},
    "profile": {"password_manager_leak_detection": False, "exit_type": "Normal",
                "default_content_setting_values": {"notifications": 2, "geolocation": 2, "popups": 2}},
}


def profile_in_use(profile):
    """True while a browser window of this profile is open (the browser holds its lockfile)."""
    f = os.path.join(profile, "lockfile")
    if not os.path.exists(f):
        return False
    try:
        os.remove(f)
        return False
    except OSError:
        return True


def quiet_profile(profile):
    """Writes QUIET_PREFS into the app's own browser profile, only while no window uses it (the browser would
    overwrite the file). Never touches the user's everyday profile. A failure never stops the window."""
    tmp = None
    try:
        if profile_in_use(profile):
            return False
        d = os.path.join(profile, "Default")
        f = os.path.join(d, "Preferences")
        os.makedirs(d, exist_ok=True)
        prefs = {}
        if os.path.exists(f):
            with open(f, encoding="utf-8") as h:
                prefs = json.load(h)
        if not isinstance(prefs, dict):
            return False
        before = json.dumps(prefs, sort_keys=True)

        def merge(into, new):
            for k, v in new.items():
                if isinstance(v, dict):
                    if not isinstance(into.get(k), dict):
                        into[k] = {}
                    merge(into[k], v)
                else:
                    into[k] = v
        merge(prefs, QUIET_PREFS)
        if json.dumps(prefs, sort_keys=True) == before:
            return True
        tmp = "%s.%d.mh-tmp" % (f, os.getpid())
        with open(tmp, "w", encoding="utf-8") as h:
            json.dump(prefs, h, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, f)
        return True
    except (OSError, ValueError) as e:
        log("browser profile settings: %s" % e)
        try:
            if tmp:
                os.remove(tmp)
        except OSError:
            pass
        return False


class ChromeOpener:
    """Keeps a Chrome profile just for this app (Chrome does not allow this on your everyday profile).
    The app signs in to Moodle with the normal web form and puts that session's cookies into this
    profile. Chrome's debugging connection is needed for that, and it would let any program on the
    computer read the profile's cookies, so it is only ever opened in a hidden Chrome that runs for a
    few seconds and closes. The Chrome window you see never has it."""
    FRESH = 15 * 60
    KEEP = 8 * 3600             # how long the sign-in cookies stay in the profile

    def __init__(self):
        self.lock = threading.Lock()
        self.signed_at = 0

    def profile(self):
        return path("chrome-moodle")

    def forget(self):
        self.signed_at = 0

    def _local(self):
        s = requests.Session()
        s.trust_env = False         # never through a proxy: this is 127.0.0.1
        return s

    def _in_use(self):
        return profile_in_use(self.profile())

    def _devtools(self):
        """The browser websocket URL of the hidden Chrome, once it is listening."""
        try:
            with open(os.path.join(self.profile(), "DevToolsActivePort"), encoding="utf-8") as f:
                port, ws_path = f.read().split("\n")[:2]
            self._local().get("http://127.0.0.1:%s/json/version" % port.strip(), timeout=2)
            return "ws://127.0.0.1:%s%s" % (port.strip(), ws_path.strip())
        except Exception:
            return None

    def _launch(self, exe, url):
        flags = 0x08000000 if os.name == "nt" else 0
        spawn([exe, "--user-data-dir=" + self.profile(), "--no-first-run", "--no-default-browser-check", url],
              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)

    def _cdp(self, ws_url, method, params=None, wait=True):
        from websocket import create_connection     # websocket-client
        ws = create_connection(ws_url, timeout=10, suppress_origin=True)
        try:
            ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            if not wait:
                return None
            for _ in range(50):
                msg = json.loads(ws.recv())
                if msg.get("id") == 1:
                    if msg.get("error"):
                        raise RuntimeError(msg["error"].get("message", method + " failed"))
                    return msg.get("result")
        finally:
            ws.close()

    def _cookies(self, jar):
        until = time.time() + self.KEEP          # session cookies must outlive the hidden Chrome
        cookies = []
        for c in jar:
            ck = {"name": c.name, "value": c.value, "url": BASE_URL + "/", "path": c.path or "/",
                  "secure": bool(c.secure), "httpOnly": c.has_nonstandard_attr("HttpOnly"),
                  "expires": min(c.expires, until) if c.expires else until}
            if c.domain_initial_dot:
                ck["domain"] = c.domain
            cookies.append(ck)
        return cookies

    def _sign_in(self, exe):
        """Signs in to Moodle and stores the session in the profile through a short-lived hidden Chrome."""
        user, pw = load_settings().get("username"), secret_get("moodle_password")
        if not (user and pw):
            raise RuntimeError("שם המשתמש או הסיסמה של המודל לא הוגדרו")
        m = Moodle(BASE_URL)
        m._login_form(user, pw)                     # the same sign-in form a browser uses
        try:
            os.remove(os.path.join(self.profile(), "DevToolsActivePort"))
        except OSError:
            pass
        flags = 0x08000000 if os.name == "nt" else 0
        proc = spawn([exe, "--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + self.profile(),
                      "--no-first-run", "--no-default-browser-check", "about:blank"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        try:
            ws = None
            for _ in range(60):
                time.sleep(0.25)
                ws = self._devtools()
                if ws:
                    break
            if not ws:
                raise RuntimeError("Chrome did not open its local connection")
            self._cdp(ws, "Storage.setCookies", {"cookies": self._cookies(m.s.cookies)})
            self._cdp(ws, "Browser.close", wait=False)      # writes the cookies to the profile and quits
            proc.wait(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
            try:
                os.remove(os.path.join(self.profile(), "DevToolsActivePort"))
            except OSError:
                pass
        self.signed_at = time.time()

    def open(self, url, go_url, go):
        """go_url: a local 'signing in…' page that moves on to url once go['state'] is 'ready'."""
        exe = find_chrome()
        with self.lock:
            if self._in_use():
                # A window is already open, signed in a short while ago: it just opens a tab there.
                go["state"] = "ready"
                self._launch(exe, go_url)
                return
            try:
                if time.time() - self.signed_at > self.FRESH:
                    self._sign_in(exe)
            except AuthError:
                log("Opening signed in failed: Moodle did not accept the username or password")
                go["note"] = "שם המשתמש או הסיסמה של המודל שגויים. אפשר לתקן אותם בהגדרות של האפליקציה."
            except Exception as e:
                log("Opening signed in failed: %s" % e)
                go["note"] = "לא הצלחתי לחבר אותך אוטומטית. אפשר להתחבר בדף שנפתח."
            go["state"] = "ready"
            self._launch(exe, go_url)
            # Hold the lock until the new window holds the profile, so a quick second click becomes a
            # tab in it (Chrome forwards the URL to the running window) and never starts the hidden
            # sign-in Chrome against a profile that is already open.
            for _ in range(40):
                time.sleep(0.25)
                if self._in_use():
                    break


CHROME = ChromeOpener()
GO = {}


def item_url(key):
    with STATE_LOCK:
        st = load_state()
        it = st.get("items", {}).get(key) or st.get("manual", {}).get(key)
    u = (it or {}).get("url") or ""
    if u.startswith(BASE_URL + "/"):
        return u
    if key.startswith("m:") and safe_link(u):
        return safe_link(u)
    return None


def open_default(url):
    """Opens url in the default browser of Windows. False: nothing could open it."""
    if os.name == "nt" and hasattr(os, "startfile"):
        try:
            os.startfile(url)
            return True
        except OSError:
            pass
    try:
        return bool(webbrowser.open(url))
    except (OSError, webbrowser.Error):
        return False


def open_item(key, server_port):
    fail = {"ok": False, "note": "לא הצלחתי לפתוח את הדפדפן. בודקים ב-Windows איזה דפדפן מוגדר כברירת מחדל."}
    url = item_url(key)
    if not url:
        if key.startswith("m:"):
            return {"ok": False, "note": "למטלה הזו אין קישור. אפשר להוסיף אחד בעריכה."}
        return {"ok": False, "note": "לא מצאתי את הקישור למשימה הזו."}
    if not url.startswith(BASE_URL + "/"):
        return {"ok": True} if open_default(url) else fail  # a link the user added that is not Moodle: their default browser
    s = load_settings()
    if s.get("chrome_login", True) and find_chrome() and s.get("username") and secret_get("moodle_password"):
        nonce = secrets.token_urlsafe(16)
        for k in [k for k, v in list(GO.items()) if time.time() - v.get("t", 0) > 120]:
            GO.pop(k, None)
        GO[nonce] = {"state": "wait", "url": url, "t": time.time()}
        go_url = "http://127.0.0.1:%d/go?n=%s" % (server_port, nonce)
        threading.Thread(target=CHROME.open, args=(url, go_url, GO[nonce]), daemon=True).start()
        return {"ok": True}
    exe = find_chrome() if s.get("chrome_login", True) else None
    if exe:
        try:
            spawn([exe, url])
            return {"ok": True}
        except OSError:
            pass
    return {"ok": True} if open_default(url) else fail


GO_PAGE = """<!doctype html><html lang="he" dir="rtl"><meta charset="utf-8"><title>פותח את המשימה...</title>
<style>body{font:17px "Segoe UI",Arial,sans-serif;display:grid;place-items:center;height:100vh;margin:0;background:#f5f6f8;color:#14171c}
@media(prefers-color-scheme:dark){body{background:#0f1115;color:#eceef2}}
.s{width:26px;height:26px;border:3px solid #2f6bff;border-top-color:transparent;border-radius:50%;animation:r 1s linear infinite;margin:0 auto 14px}
@keyframes r{to{transform:rotate(360deg)}}</style>
<div><div class="s"></div><div id="t">מתחבר למודל ופותח את המשימה...</div></div>
<script>
const n = new URLSearchParams(location.search).get("n"); let tries = 0;
async function tick() {
  tries++;
  try {
    const r = await (await fetch("/go/status?n=" + encodeURIComponent(n))).json();
    if (r.state === "ready" && r.url) { if (r.note) { document.getElementById("t").textContent = r.note; await new Promise(x => setTimeout(x, 1500)); } location.replace(r.url); return; }
    if (r.state === "gone") { document.getElementById("t").textContent = "הקישור הזה כבר נוצל. אפשר לסגור את הלשונית."; return; }
  } catch (e) {}
  if (tries < 75) setTimeout(tick, 400); else document.getElementById("t").textContent = "זה לוקח יותר מדי זמן. אפשר לנסות שוב מהאפליקציה.";
}
tick();
</script></html>"""


# ---------- widget ----------
WIDGET = {"window": None}


def widget_info():
    return read_json("widget.json", {})


def _widget_post(info, p, timeout=2):
    """POST to the running widget's own server. Plain urllib: no proxy lookup, nothing to import."""
    import urllib.request
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (info["port"], p), data=b"{}", method="POST",
                                 headers={"X-Token": info.get("token", ""), "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def widget_alive():
    """The running widget, if there is one that the user can see, after asking it to come to the front.
    A widget that answers but has no visible window (closing, stuck, or left over from another version)
    is asked to quit, so a fresh one can open: 'already open' must mean the user sees it."""
    info = widget_info()
    if not info.get("port"):
        return None
    try:
        j = _widget_post(info, "/api/front")
    except Exception:
        return None             # nothing answers there: widget.json is left over
    if j.get("widget") and j.get("visible") and j.get("version") == VERSION:
        return info
    log("widget: pid %s answers but is not usable (visible=%s, version=%s), asking it to quit"
        % (info.get("pid"), j.get("visible"), j.get("version")))
    try:
        _widget_post(info, "/api/quit")
    except Exception:
        pass
    for _ in range(30):         # up to 3 s for it to go
        if widget_info().get("pid") != info.get("pid"):
            break
        time.sleep(0.1)
    return None


def start_widget():
    if widget_alive():
        log("widget: already open, brought to the front")
        return {"ok": True, "note": "הווידג'ט כבר פתוח, הבאתי אותו קדימה."}
    try:
        flags = 0x08000000 if os.name == "nt" else 0
        p = spawn(launch_args("--widget") + ["--front"], creationflags=flags, close_fds=True)
        log("widget: started (pid %s)" % p.pid)
    except OSError as e:
        return {"ok": False, "note": "לא הצלחתי לפתוח את הווידג'ט: %s" % e}
    return {"ok": True, "note": "הווידג'ט נפתח על שולחן העבודה."}


_APP_WINDOW_OPEN = {"lock": threading.Lock(), "t": None, "pid": None}


def _find_app_window():
    """Handle of the visible main app window (Chrome/Edge --app), or 0."""
    if os.name != "nt":
        return 0
    try:
        import ctypes
        from ctypes import wintypes
        u = _user32()
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        found = [0]
        target = WINDOW_TITLES[0]

        @enum_proc
        def each(hwnd, _):
            if u.IsWindowVisible(hwnd):
                cls = ctypes.create_unicode_buffer(64)
                u.GetClassNameW(hwnd, cls, 64)
                if cls.value == "Chrome_WidgetWin_1":
                    title = ctypes.create_unicode_buffer(256)
                    u.GetWindowTextW(hwnd, title, 256)
                    if title.value == target:
                        found[0] = int(hwnd)
                        return False
            return True

        u.EnumWindows(each, 0)
        return found[0]
    except Exception as e:
        log("window find: %s" % e)
        return 0


def _raise_app_window(hwnd):
    """Restore if minimised and bring the main app window forward (also via z-order, since the widget
    is WS_EX_NOACTIVATE and Windows may refuse SetForegroundWindow)."""
    import ctypes
    from ctypes import wintypes
    u = _user32()
    u.IsIconic.argtypes = [wintypes.HWND]
    u.IsIconic.restype = wintypes.BOOL
    u.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    u.ShowWindowAsync.restype = wintypes.BOOL
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.restype = wintypes.BOOL
    if u.IsIconic(hwnd):
        u.ShowWindowAsync(hwnd, 9)                  # SW_RESTORE
    u.SetForegroundWindow(hwnd)
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
    u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
    u.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags)


def open_app_window():
    """The widget's button: the open app window comes forward; if there is none, a new one starts."""
    info = window_info()
    live, seen = False, False
    if isinstance(info, dict) and info.get("port"):
        try:
            j = _widget_post(info, "/api/alive", timeout=1)
            live = isinstance(j, dict) and j.get("ok") is True
            seen = live and bool(j.get("seen"))
        except Exception:
            live = False
    if live:
        hwnd = _find_app_window()
        if hwnd:
            try:
                _raise_app_window(hwnd)
            except Exception as e:
                log("window raise: %s" % e)
            log("window: already open, brought to the front")
            return {"ok": True, "note": "האפליקציה כבר פתוחה, הבאתי אותה קדימה."}
    cur_pid = info.get("pid") if isinstance(info, dict) else None
    with _APP_WINDOW_OPEN["lock"]:
        if live and not seen:
            try:
                if time.time() - os.path.getmtime(path("window.json")) < 15:
                    log("window: still starting, skipped duplicate launch")
                    return {"ok": True, "note": "האפליקציה כבר נפתחת."}
            except OSError:
                pass
        now = time.monotonic()
        # seen + no window means the user closed it; allow immediate reopen once per old pid
        reopen = live and seen and cur_pid is not None and cur_pid != _APP_WINDOW_OPEN["pid"]
        if not reopen and _APP_WINDOW_OPEN["t"] is not None and now - _APP_WINDOW_OPEN["t"] < 6.0:
            log("window: already starting, skipped duplicate launch")
            return {"ok": True, "note": "האפליקציה כבר נפתחת."}
        try:
            flags = 0x08000000 if os.name == "nt" else 0
            p = spawn(launch_args("--window"), creationflags=flags, close_fds=True)
            _APP_WINDOW_OPEN["t"] = time.monotonic()
            _APP_WINDOW_OPEN["pid"] = cur_pid
            log("window: started (pid %s)" % p.pid)
        except OSError as e:
            log("window: could not start: %s" % e)
            return {"ok": False, "note": "לא הצלחתי לפתוח את האפליקציה: %s" % e}
    return {"ok": True, "note": "האפליקציה נפתחת."}


def widget_visible():
    hwnd = widget_hwnd()
    try:
        return bool(hwnd) and bool(_user32().IsWindowVisible(hwnd)) and not _user32().IsIconic(hwnd)
    except Exception:
        return False


def widget_closing():
    """The widget is going away: from now on it does not claim to be open, so the app opens a new one."""
    WIDGET["closing"] = True
    _tray_signal_stop()
    try:
        if widget_info().get("pid") == os.getpid():
            os.remove(path("widget.json"))
    except OSError:
        pass


# The widget's window belongs to its UI thread. Rules here:
#  - WinForms and WebView2 objects are touched only on that thread (form.BeginInvoke / form.Invoke).
#  - Other threads use plain Win32 calls on the window handle, which is read once on the UI thread.
#  - No call here makes the UI thread wait for another thread; window moves from other threads are
#    asynchronous (SWP_ASYNCWINDOWPOS), so a worker never waits for the UI thread either.
def _user32():
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_uint]
    u.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.GetDpiForWindow.argtypes = [wintypes.HWND]
    return u


def widget_hwnd():
    """The widget window's handle, read once on the UI thread when the window is shown."""
    return WIDGET.get("hwnd") or 0


def widget_hwnd_cached():
    return widget_hwnd()


def _read_hwnd_on_ui_thread(form):
    from System import Func, Int64      # pythonnet
    try:
        return int(form.Invoke(Func[Int64](lambda: form.Handle.ToInt64())))
    except Exception as e:
        log("widget handle: %s" % e)
        return 0


def _per_monitor_dpi():
    """Turns on per-monitor DPI awareness v2 so the widget stays sharp on every monitor."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if not u.SetProcessDpiAwarenessContext(-4):
            log("widget dpi: SetProcessDpiAwarenessContext failed")
    except Exception as e:
        log("widget dpi: %s" % e)


def _system_scale():
    if os.name != "nt":
        return 1.0
    try:
        import ctypes
        u = ctypes.windll.user32
        u.GetDpiForSystem.restype = ctypes.c_uint
        return (u.GetDpiForSystem() or 96) / 96.0
    except Exception:
        return 1.0


def widget_scale():
    hwnd = widget_hwnd()
    try:
        return (_user32().GetDpiForWindow(hwnd) or 96) / 96.0 if hwnd else 1.0
    except Exception:
        return 1.0


def widget_rect():
    """(left, top, right, bottom) in physical pixels, or None."""
    import ctypes
    from ctypes import wintypes
    hwnd = widget_hwnd()
    if not hwnd:
        return None
    r = wintypes.RECT()
    if not _user32().GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return r.left, r.top, r.right, r.bottom


SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x1, 0x2, 0x4, 0x10, 0x20
SWP_ASYNCWINDOWPOS = 0x4000
HWND_TOPMOST, HWND_NOTOPMOST, HWND_BOTTOM = -1, -2, 1
_LEVEL_RECHECK = {"pending": False}    # at most one "cursor still on the widget" re-check timer
_FRONT = {"active": False, "until": 0.0, "visited": False}  # temporary raise after front=True
_LEVEL_LOCK = threading.Lock()


def _cursor_on_widget(u, hwnd):
    """True when the mouse cursor is inside the widget window. Any failure counts as outside."""
    try:
        import ctypes
        from ctypes import wintypes
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        pt, r = wintypes.POINT(), wintypes.RECT()
        if not u.GetCursorPos(ctypes.byref(pt)) or not u.GetWindowRect(hwnd, ctypes.byref(r)):
            return False
        return r.left <= pt.x < r.right and r.top <= pt.y < r.bottom
    except Exception:
        return False


def _level_recheck():
    with _LEVEL_LOCK:
        _LEVEL_RECHECK["pending"] = False
    widget_level()


def _schedule_level_recheck():
    """Start one 1 s daemon re-check timer if none is pending. Caller holds _LEVEL_LOCK."""
    if not _LEVEL_RECHECK["pending"]:
        _LEVEL_RECHECK["pending"] = True
        t = threading.Timer(1.0, _level_recheck)
        t.daemon = True
        t.start()


def widget_level(front=False):
    """Pinned: above other windows. Otherwise: down at desktop level, under every app window."""
    hwnd = widget_hwnd()
    if os.name != "nt" or not hwnd:
        return
    try:
        u = _user32()
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
        on_top = load_settings()["widget"].get("on_top")
        if on_top:
            with _LEVEL_LOCK:
                _FRONT["active"] = False
                u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
        elif front:
            with _LEVEL_LOCK:
                _FRONT["active"] = True
                _FRONT["until"] = time.time() + 20.0
                _FRONT["visited"] = False
                u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
                _schedule_level_recheck()
        else:
            inside = _cursor_on_widget(u, hwnd)
            with _LEVEL_LOCK:
                if _FRONT["active"]:
                    if inside:
                        _FRONT["visited"] = True
                        _schedule_level_recheck()
                        return
                    if not _FRONT["visited"] and time.time() < _FRONT["until"]:
                        _schedule_level_recheck()
                        return
                    _FRONT["active"] = False
                elif inside:      # in use: do not drop it, look again in a second
                    _schedule_level_recheck()
                    return
                u.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags)
                u.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0, flags)
    except Exception as e:
        log("widget level: %s" % e)


def widget_native_setup():
    """Off the taskbar and Alt+Tab, rounded corners, desktop level. Runs once, when the window is shown."""
    hwnd = widget_hwnd()
    if os.name != "nt" or not hwnd:
        return
    try:
        import ctypes
        u = _user32()
        GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = -20, 0x80, 0x40000, 0x8000000
        ex = u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        ex = (ex | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
        u.ShowWindowAsync(hwnd, 0)                  # hide, change the style, show again so the taskbar notices
        u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex)
        u.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE |
                       SWP_FRAMECHANGED | SWP_ASYNCWINDOWPOS)
        u.ShowWindowAsync(hwnd, 4)                  # SW_SHOWNOACTIVATE
        try:                                        # Windows 11 rounded corners
            pref = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 33, ctypes.byref(pref), 4)
        except Exception:
            pass
    except Exception as e:
        log("widget setup: %s" % e)
    widget_level()


def widget_webview_setup(win):
    """On the UI thread (WebView2 objects work only there): lets the page's header move the window natively
    (CSS app-region: drag, no Python per mouse move), and watches for WebView2 process failures.
    Asynchronous: the calling thread does not wait."""
    from System import Action       # pythonnet, part of pywebview on Windows
    form = win.native

    def on_ui():
        t = time.perf_counter()
        try:
            core = form.webview.CoreWebView2
            if core is None:
                log("native drag not available: WebView2 is not ready")
                return
            try:
                core.ProcessFailed += widget_process_failed
            except Exception as e:
                log("widget: cannot watch WebView2 processes: %s" % e)
            try:        # nothing dropped on the widget (a link, a file, text) may take it away from its page
                form.webview.AllowExternalDrop = False
            except Exception as e:
                log("widget: cannot turn off external drops: %s" % e)
            try:
                core.NavigationStarting += widget_navigation_starting
            except Exception as e:
                log("widget: cannot watch navigations: %s" % e)
            try:        # no browser popups: pywebview's own handler would open them in a browser or in the widget
                core.NewWindowRequested += widget_new_window
                core.NewWindowRequested -= form.browser.on_new_window_request
            except Exception as e:
                log("widget: cannot take over new windows: %s" % e)
            try:        # no "allow notifications / location / camera" questions
                core.PermissionRequested += widget_permission_requested
            except Exception as e:
                log("widget: cannot watch permission requests: %s" % e)
            settings = core.Settings
            # (AreDefaultScriptDialogsEnabled stays on: turning it off freezes the page at alert(); widget.html blocks those)
            for name in ("AreDefaultContextMenusEnabled", "IsStatusBarEnabled",
                         "IsPasswordAutosaveEnabled", "IsGeneralAutofillEnabled"):      # the browser's own popups
                try:
                    if hasattr(settings, name):
                        setattr(settings, name, False)
                except Exception as e:
                    log("widget: cannot turn off %s: %s" % (name, e))
            try:
                settings.IsZoomControlEnabled = False
            except Exception as e:
                log("widget: cannot turn off zoom control: %s" % e)
            try:
                if hasattr(settings, "IsPinchZoomEnabled"):
                    settings.IsPinchZoomEnabled = False
            except Exception as e:
                log("widget: cannot turn off pinch zoom: %s" % e)
            try:
                form.webview.ZoomFactor = 1.0
            except Exception as e:
                log("widget: cannot reset zoom factor: %s" % e)
            if not hasattr(settings, "IsNonClientRegionSupportEnabled"):
                log("native drag: not supported by this WebView2 SDK, the page moves the window instead")
                return
            if not settings.IsNonClientRegionSupportEnabled:
                settings.IsNonClientRegionSupportEnabled = True
                core.Reload()           # the setting applies from the next page load
            WIDGET["native_drag"] = bool(settings.IsNonClientRegionSupportEnabled)
            log("native drag: %s" % ("on" if WIDGET["native_drag"] else "could not turn on"))
        except Exception as e:
            log("native drag not available: %s" % e)
        finally:
            dlog("webview setup on the UI thread %.1f ms" % ((time.perf_counter() - t) * 1000))
    try:
        form.BeginInvoke(Action(on_ui))
    except Exception as e:
        log("widget webview setup: %s" % e)


def widget_navigation_starting(sender, args):
    """UI thread. The widget shows only its own page: any other address (a dropped link, a link in a task
    name) is cancelled, so the window never turns into a blank or foreign page."""
    try:
        uri = str(args.Uri)
        if not uri.startswith("http://127.0.0.1:%d/" % WIDGET.get("port", 0)):
            args.Cancel = True
            log("widget: blocked a navigation away from the widget page")
    except Exception as e:
        log("widget navigation check: %s" % e)


def widget_new_window(sender, args):
    """UI thread. The widget opens no browser popups. The app's own links (tasks, the full app) go through
    /api/open and /api/window."""
    args.Handled = True
    log("widget: blocked a popup window")


def widget_permission_requested(sender, args):
    """UI thread. The widget needs no browser permission, so the browser never asks for one."""
    try:
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState
        args.State = CoreWebView2PermissionState.Deny
    except Exception as e:
        log("widget permission check: %s" % e)


def widget_process_failed(sender, args):
    """WebView2 calls this on the UI thread when one of its processes fails (for example after sleep,
    or a graphics driver reset). A renderer problem: reload the page. The browser process gone: start a
    fresh widget, since this WebView2 cannot recover. A renderer that keeps failing: a fresh widget too,
    instead of a reload loop."""
    try:
        kind = str(args.ProcessFailedKind)
    except Exception:
        kind = "?"
    log("widget: WebView2 process failed: %s" % kind)
    fails = [t for t in WIDGET.get("fails", []) if time.time() - t < 60] + [time.time()]
    WIDGET["fails"] = fails
    try:
        if "BrowserProcessExited" in kind or len(fails) >= 3:
            WIDGET["restart"] = True
            win = WIDGET["window"]
            if win:
                threading.Thread(target=win.destroy, daemon=True).start()
        else:
            sender.Reload()
    except Exception as e:
        log("widget: recovery after WebView2 failure: %s" % e)


class WidgetApi:
    """Called from the widget page (pywebview js_api). pywebview runs each call on a new thread."""
    @timed("api.fit")
    def fit(self, w, h, want=None):
        """Sets the window to the size of the page content (CSS pixels), keeping its top-left corner.
        want: the height the content would take with enough room below, for widget_keep_on_screen."""
        hwnd = widget_hwnd()
        if os.name != "nt" or not hwnd:
            return
        try:
            scale = widget_scale()
            w = int(max(220, min(900, float(w))) * scale)
            WIDGET["want_h"] = int(max(90, min(1400, float(want or h))) * scale)
            h = int(max(90, min(1400, float(h))) * scale)
            _user32().SetWindowPos(hwnd, 0, 0, 0, w, h, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)
        except Exception as e:
            log("widget fit: %s" % e)

    @timed("api.move")
    def move(self, x, y):
        """Moves the window in CSS pixels on its current monitor. Kept for the bench; fallback drag uses drag()."""
        hwnd = widget_hwnd()
        if os.name != "nt" or not hwnd:
            return
        try:
            scale = widget_scale()
            _user32().SetWindowPos(hwnd, 0, int(float(x) * scale), int(float(y) * scale), 0, 0,
                                   SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)
        except Exception as e:
            log("widget move: %s" % e)

    @timed("api.drag")
    def drag(self, start):
        """Fallback window drag in real pixels (used only when native drag is off)."""
        hwnd = widget_hwnd()
        if os.name != "nt" or not hwnd:
            return
        try:
            import ctypes
            from ctypes import wintypes
            u = _user32()
            u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            u.GetCursorPos.restype = wintypes.BOOL
            pt = wintypes.POINT()
            if not u.GetCursorPos(ctypes.byref(pt)):
                if start:
                    WIDGET["drag"] = None
                return
            if start:
                r = widget_rect()
                WIDGET["drag"] = (pt.x, pt.y, r[0], r[1]) if r else None
            else:
                d = WIDGET.get("drag")
                if not d:
                    return
                u.SetWindowPos(hwnd, 0, d[2] + pt.x - d[0], d[3] + pt.y - d[1], 0, 0,
                               SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)
        except Exception as e:
            log("widget drag: %s" % e)

    @timed("api.set_on_top")
    def set_on_top(self, on):
        with WRITE_LOCK:
            s = load_settings()
            if s["widget"].get("on_top") != bool(on):
                s["widget"]["on_top"] = bool(on)
                write_json("settings.json", s)
        widget_level()

    @timed("api.hold")
    def hold(self):
        """Raises the widget while it is used (a drag); it drops back once the cursor has left it."""
        if load_settings()["widget"].get("on_top"):
            return
        widget_level(front=True)

    @timed("api.close")
    def close(self):
        win = WIDGET["window"]
        if win:
            try:
                save_widget_geom()
            except OSError as e:            # the button must close the widget in any case
                log("widget position not saved: %s" % e)
            widget_closing()
            win.destroy()


def _work_areas():
    """The usable area (without the taskbar) of every monitor Windows shows now, in physical pixels."""
    import ctypes
    from ctypes import wintypes

    class INFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]
    out = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                               wintypes.LPARAM)

    def cb(h, dc, r, l):
        i = INFO(cbSize=ctypes.sizeof(INFO))
        if ctypes.windll.user32.GetMonitorInfoW(wintypes.HMONITOR(h), ctypes.byref(i)):
            w = i.rcWork
            out.append((w.left, w.top, w.right, w.bottom))
        return 1
    ctypes.windll.user32.EnumDisplayMonitors(0, 0, proto(cb), 0)
    return out


def _header_reachable(r, areas, scale):
    """True when enough of the widget's header is on some monitor to see it and to drag the widget by it."""
    need_w, header = 80 * scale, 36 * scale
    return any(min(r[2], a[2]) - max(r[0], a[0]) >= need_w and
               min(r[1] + header, a[3]) - max(r[1], a[1]) >= header / 2 for a in areas)


def _place_in(r, a):
    """The top-left corner inside a that shows the whole widget (or its top, if it is too big)."""
    return (max(a[0], min(r[0], a[2] - (r[2] - r[0]))), max(a[1], min(r[1], a[3] - (r[3] - r[1]))))


def _nearest_area(r, areas):
    """The monitor work area with the closest valid corner for r."""
    def dist(a):
        q = _place_in(r, a)
        return (q[0] - r[0]) ** 2 + (q[1] - r[1]) ** 2
    return min(areas, key=dist)


_SCREEN_LOCK = threading.Lock()


def widget_keep_on_screen():
    """Brings the widget back when it is where no monitor shows it (its monitor was unplugged, or was missing
    when the widget opened). Until the user moves it, its own place is remembered in WIDGET["away"] and it
    returns there when that monitor is back."""
    if os.name != "nt":
        return
    try:
        with _SCREEN_LOCK:
            r, areas = widget_rect(), _work_areas()
            if not r or not areas:      # no monitor at all for a moment (sleep, docking): nothing to decide
                return
            here, scale, away = r[:2], widget_scale(), WIDGET.get("away")
            if away and here not in (away["home"], away["at"]):
                away = WIDGET["away"] = None        # the user moved it
                WIDGET["old_geom"] = None
            if away and WIDGET.get("old_geom"):
                conv = _convert_old_place(WIDGET["old_geom"])
                if conv is not None:
                    away["home"] = conv
                    WIDGET["old_geom"] = None
            home = away["home"] if away else here
            # judge home and nearest monitor at the scale the widget had when it left home, not its current one
            s = away.get("scale", scale) if away else scale
            k = s / scale
            w, h, want_h = r[2] - r[0], r[3] - r[1], WIDGET.get("want_h", 0)
            own = (home[0], home[1], home[0] + round(w * k), home[1] + round(h * k))
            if _header_reachable(own, areas, s):
                if away:
                    WIDGET["away"] = None
                    log("widget: its monitor is back, returning to %d,%d" % home)
                    _move_widget(home)
                WIDGET["old_geom"] = None
                return
            # again on every check: the page may have resized the widget. Room for its full height, or a list
            # shortened to fit a low place could never grow back.
            full = (home[0], home[1], own[2], max(own[3], home[1] + round(want_h * k)))
            # keep the chosen monitor while away: want_h depends on its height, so re-picking can alternate
            area = None
            if away:
                x, y = away["at"]
                area = next((a for a in areas if a[0] <= x < a[2] and a[1] <= y < a[3]), None)
            if area is None:
                area = _nearest_area(full, areas)
            if area[0] <= here[0] < area[2] and area[1] <= here[1] < area[3]:
                to = _place_in((home[0], home[1], home[0] + w, home[1] + max(h, want_h)), area)
            else:
                to = _place_in(full, area)
            if to != here:
                log("widget: %d,%d is on no monitor, moved to %d,%d" % (home + to))
                WIDGET["away"] = {"home": home, "at": to, "scale": s}
                _move_widget(to)
    except Exception as e:
        log("widget screen check: %s" % e)


def _move_widget(to, wait=0.5):
    """Moves the window and gives the asynchronous move up to wait seconds to happen. Never on the UI thread."""
    _user32().SetWindowPos(widget_hwnd(), 0, to[0], to[1], 0, 0,
                           SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)
    end = time.monotonic() + wait
    while (widget_rect() or to)[:2] != to and time.monotonic() < end:
        time.sleep(0.02)


def _mouse_down():
    import ctypes
    return any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (1, 2))


def save_widget_geom():
    """Remembers where the widget is, in real (physical) pixels."""
    with _SCREEN_LOCK:                  # not while widget_keep_on_screen is moving it
        r, away = widget_rect(), WIDGET.get("away")
    if not r:
        return
    if away and r[:2] in (away["home"], away["at"]):    # only visiting this monitor: keep its own place saved
        return
    g = {"x": int(r[0]), "y": int(r[1]), "real": True}
    with WRITE_LOCK:
        s = load_settings()
        if s.get("widget_geom") != g:
            s["widget_geom"] = g
            write_json("settings.json", s)
            dlog("position saved %s" % g)


def _convert_old_place(g):
    """Converts a system-DPI saved position to real pixels using the monitor that holds its header, or None."""
    if os.name != "nt" or not isinstance(g, dict) or g.get("real"):
        return None
    x, y = g.get("x"), g.get("y")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (x, y)):
        return None
    scale = _system_scale()
    vx, vy = x * scale, y * scale
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32

        class INFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        proto = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                   wintypes.LPARAM)

        def rects():
            out = {}

            def cb(h, dc, r, l):
                i = INFO(cbSize=ctypes.sizeof(INFO))
                if u.GetMonitorInfoW(wintypes.HMONITOR(h), ctypes.byref(i)):
                    m = i.rcMonitor
                    out[int(h)] = (m.left, m.top, m.right, m.bottom)
                return 1
            u.EnumDisplayMonitors(0, 0, proto(cb), 0)
            return out

        real = rects()
        u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        prev = u.SetThreadDpiAwarenessContext(-2)
        if not prev:
            return None
        try:
            seen = rects()
        finally:
            u.SetThreadDpiAwarenessContext(prev)
        hx1, hy1 = vx + 330 * scale, vy + 36 * scale
        need_w, need_h = 80 * scale, 18 * scale
        best = None
        # pick the monitor with the largest reachable header overlap; on a tie, prefer an unscaled match
        for h, sr in seen.items():
            rr = real.get(h)
            if not rr or sr[2] <= sr[0]:
                continue
            ow = min(hx1, sr[2]) - max(vx, sr[0])
            oh = min(hy1, sr[3]) - max(vy, sr[1])
            if ow >= need_w and oh >= need_h:
                key = (ow * oh, sr == rr)
                if best is None or key > best[0]:
                    best = (key, sr, rr)
        if best is not None:
            _, sr, rr = best
            k = (rr[2] - rr[0]) / (sr[2] - sr[0])
            return int(round(rr[0] + (vx - sr[0]) * k)), int(round(rr[1] + (vy - sr[1]) * k))
    except Exception as e:
        log("widget saved place: %s" % e)
    return None


def _saved_place(g):
    """Saved widget corner (x, y) in real pixels, or None when none is saved.
    Converts positions saved under system-DPI awareness to real pixels."""
    if not isinstance(g, dict):
        return None
    x, y = g.get("x"), g.get("y")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (x, y)):
        return None
    if g.get("real"):
        return int(round(x)), int(round(y))
    conv = _convert_old_place(g)
    if conv is not None:
        return conv
    scale = _system_scale()
    return int(round(x * scale)), int(round(y * scale))


def geom_saver():
    """Saves the position once the window has stayed in a new place for a second. It reads the position
    itself (a plain Win32 call), so moving the window costs no Python on the UI thread."""
    last, since = None, 0.0
    while WIDGET["window"] is not None:
        time.sleep(1)
        r = widget_rect()
        if r is None:
            continue
        if r != last:
            last, since = r, time.time()
            continue
        if not _mouse_down():           # not in the middle of a drag
            widget_keep_on_screen()
        if since and time.time() - since >= 1:
            since = 0.0
            try:
                save_widget_geom()
            except OSError as e:
                log("widget position not saved: %s" % e)


def windows_dark():
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def _monitors():
    import ctypes
    from ctypes import wintypes
    out = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                               wintypes.LPARAM)

    def cb(h, dc, r, l):
        out.append((r.contents.left, r.contents.top, r.contents.right, r.contents.bottom))
        return 1
    ctypes.windll.user32.EnumDisplayMonitors(0, 0, proto(cb), 0)
    return out


def widget_bench(win):
    """--debug-bench (development): scripted actions while the watchdog runs, so the stalls can be
    measured without a person at the computer. Logs the worst UI delay of each step."""
    import ctypes
    from ctypes import wintypes
    results = []

    def step(name, fn):
        DEBUG["step_max"] = 0.0
        n0 = len(DEBUG["stalls"])
        t = time.perf_counter()
        dlog("BENCH >>> %s" % name)
        note = ""
        try:
            note = fn() or ""
        except Exception as e:
            note = "error: %s" % e
        new = DEBUG["stalls"][n0:]
        r = "%s: %.1f s, worst UI delay %.0f ms, delays>250ms %d, stalls>1s %d %s" % (
            name, time.perf_counter() - t, DEBUG["step_max"] * 1000, len(new), len([x for x in new if x > 1]), note)
        results.append(r)
        log("[dbg] BENCH " + r)

    def idle():
        time.sleep(6)

    def drag_fallback():
        # exactly what widget.html 2.1.2 does when native drag is off: one api.move at a time, for 4 s
        win.evaluate_js("""(async () => { const x0 = window.screenX, y0 = window.screenY, t = Date.now(); let i = 0;
            while (Date.now() - t < 4000) { const a = i / 8;
              try { await window.pywebview.api.move(x0 + Math.round(60 * Math.sin(a)), y0 + Math.round(30 * Math.cos(a))); } catch (e) {}
              i++; }
            try { await window.pywebview.api.move(x0, y0); } catch (e) {}
            window.__benchMoves = i; })()""")
        time.sleep(6)
        return "(%s bridge moves)" % win.evaluate_js("window.__benchMoves || 0")

    def other_monitor():
        hwnd = widget_hwnd_cached()
        u = _user32()
        r = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        mons = _monitors()
        other = [m for m in mons if not (m[0] <= cx < m[2] and m[1] <= cy < m[3])]
        if not other:
            return "(only one monitor)"
        m = other[0]
        flags = SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        u.SetWindowPos(hwnd, 0, (m[0] + m[2]) // 2 - 150, (m[1] + m[3]) // 2 - 200, 0, 0, flags)
        time.sleep(4)
        u.SetWindowPos(hwnd, 0, r.left, r.top, 0, 0, flags)
        time.sleep(4)
        return "(%d monitors)" % len(mons)

    def refresh():
        st = path("state.json")
        m0 = os.path.getmtime(st) if os.path.exists(st) else 0
        win.evaluate_js("document.getElementById('refresh').click()")
        t = time.time()
        while time.time() - t < 300 and (os.path.getmtime(st) if os.path.exists(st) else 0) == m0:
            time.sleep(0.5)
        last, quiet = os.path.getmtime(st), time.time()
        while time.time() - t < 300 and time.time() - quiet < 6:
            time.sleep(0.5)
            if os.path.getmtime(st) != last:
                last, quiet = os.path.getmtime(st), time.time()
        res = read_json("state.json", {})
        return "(sync %.0f s: %s)" % (last - t, res.get("last_result", ""))

    def pin_toggle():
        for _ in range(2):
            win.evaluate_js("document.getElementById('pin').click()")
            time.sleep(1.5)

    def tick():
        r = win.evaluate_js("(() => { const b = document.querySelector('#list .ck'); if (!b) return 'no task'; b.click(); return 'ticked'; })()")
        time.sleep(3)
        return "(%s, test data only)" % r

    def gil_hog():
        # watchdog check: one regex search holds the GIL for seconds, like a slow parser would
        t = time.perf_counter()
        th = threading.Thread(target=lambda: re.match(r"(a+)+b", "a" * 27), name="gil-hog")
        th.start()
        th.join()
        time.sleep(1)
        return "(regex held the GIL %.1f s)" % (time.perf_counter() - t - 1)

    steps = [("idle", idle)]
    if os.environ.get("MH_BENCH_GILHOG"):
        steps.append(("deliberate GIL hog (watchdog check)", gil_hog))
    time.sleep(3)
    steps += [("drag through the bridge", drag_fallback), ("move to the other monitor and back", other_monitor),
              ("pin on and off", pin_toggle), ("tick a task", tick), ("refresh (sync)", refresh),
              ("idle after", idle)]
    for name, fn in steps:
        if os.environ.get("MH_BENCH_SKIP") and name.split()[0] in os.environ["MH_BENCH_SKIP"].split(","):
            continue
        step(name, fn)
    log("[dbg] BENCH summary\n  " + "\n  ".join(results) + "\n  total: " + watchdog_summary())
    dlog("BENCH >>> close with the page's close button")
    DEBUG["close_t"] = time.time()
    win.evaluate_js("document.getElementById('close').click()")


def run_widget(port=0, front=False):
    _per_monitor_dpi()
    ROLE["widget"] = True
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if widget_alive():
        log("widget: another widget (pid %s) is open, brought it to the front instead" % widget_info().get("pid"))
        srv.shutdown()
        return
    write_json("widget.json", {"port": port, "token": TOKEN, "pid": os.getpid()})
    WIDGET["port"] = port
    start_tray()
    log("widget: opening (pid %d, %s)" % (os.getpid(), VERSION))
    url = "http://127.0.0.1:%d/widget?key=%s" % (port, PAGE_KEY)
    s = start_settings()
    g = s.get("widget_geom") or {}
    try:
        import webview      # pywebview
    except ImportError:
        webview = None
    if webview is None:
        # no pywebview: a small app window in Chrome or Edge instead
        exe = find_chrome() or find_edge()
        if exe:
            quiet_profile(path("widget-profile"))
            spawn([exe, "--app=" + url, "--window-size=%d,%d" % (s["widget"].get("width", 330), 480),
                   "--user-data-dir=" + path("widget-profile")] + QUIET_FLAGS)
        else:
            webbrowser.open(url)
        wait_for_window(srv)
        stop_tray()
        return
    mode = s.get("mode", "auto")
    dark = mode == "dark" or (mode == "auto" and windows_dark())
    w0 = int(s["widget"].get("width", 330) * s["widget"].get("scale", 100) / 100)
    old = os.name == "nt" and isinstance(g, dict) and not g.get("real")
    conv = _convert_old_place(g) if old else None
    place = conv if conv is not None else _saved_place(g)
    WIDGET["old_geom"] = dict(g) if (old and place is not None and conv is None) else None
    sys_scale = _system_scale()
    # A solid, frameless, non-resizable window. No transparency hack, no JS drag through the bridge:
    # Windows moves it from the header (app-region: drag), and the page sizes it to its content.
    win = webview.create_window("משימות קרובות", url, width=w0, height=420,
                                x=int(round(place[0] / sys_scale)) if place else None,
                                y=int(round(place[1] / sys_scale)) if place else None,
                                frameless=True, easy_drag=False, resizable=False, shadow=True, focus=False,
                                on_top=bool(s["widget"].get("on_top")),
                                background_color="#161b2b" if dark else "#eef1f8",
                                # pywebview fixes min_size at first-monitor DPI; fit() enforces 220x90 CSS px
                                js_api=WidgetApi(), min_size=(40, 18))
    WIDGET["window"] = win
    ready = {"setup": False, "drag": False}

    @timed("event shown")
    def on_shown(*_):                       # pywebview runs this on a worker thread
        dmark("window shown")
        if not ready["setup"]:
            ready["setup"] = True
            hwnd = _read_hwnd_on_ui_thread(win.native)
            with _SCREEN_LOCK:
                WIDGET["hwnd"] = hwnd
                r = widget_rect()
                if place and r and r[:2] != place:
                    _move_widget(place, wait=3)
            widget_native_setup()
            widget_keep_on_screen()
            if front:                       # opened from the app: show it above other windows for a moment
                widget_level(front=True)
            threading.Thread(target=geom_saver, name="geom", daemon=True).start()
            if DEBUG["on"]:
                threading.Thread(target=ui_watchdog, args=(win.native,), name="watchdog", daemon=True).start()

    @timed("event loaded")
    def on_loaded(*_):
        dmark("page loaded")
        if not ready["drag"]:
            ready["drag"] = True
            widget_webview_setup(win)
            if DEBUG.get("bench"):
                threading.Thread(target=widget_bench, args=(win,), name="bench", daemon=True).start()

    def on_closing(*_):                     # any way of closing (X, Alt+F4, quit)
        widget_closing()

    def startup_guard():
        """A widget whose window never appears would block every later open: give up after 30 s."""
        time.sleep(30)
        if not ready["setup"] and WIDGET["window"] is not None:
            log("widget: the window did not appear within 30 s, quitting")
            widget_closing()
            stop_tray()
            os._exit(1)

    # No 'moved' handler: pywebview starts a thread for every move event. geom_saver reads the position.
    win.events.shown += on_shown
    win.events.loaded += on_loaded
    win.events.closing += on_closing
    threading.Thread(target=startup_guard, name="startup-guard", daemon=True).start()
    dmark("webview.start")
    # Popups are blocked in widget_new_window. If that could not be set up, this keeps pywebview from sending them
    # to the default browser: they load in the widget, where widget_navigation_starting stops them.
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    webview.start(private_mode=False, storage_path=path("widget-webview"))
    if DEBUG.get("close_t"):
        log("[dbg] BENCH close: window loop ended %.2f s after the close click" % (time.time() - DEBUG["close_t"]))
    if DEBUG["on"]:
        log("[dbg] widget closed. startup marks (s since process start): %s. watchdog: %s"
            % (json.dumps(DEBUG["marks"]), watchdog_summary()))
    widget_closing()
    WIDGET["window"] = None
    srv.shutdown()
    stop_tray()
    log("widget: closed (pid %d)" % os.getpid())
    if WIDGET.get("restart"):           # WebView2's browser process died: a fresh widget
        log("widget: starting a fresh widget after the WebView2 failure")
        try:
            spawn(launch_args("--widget"), creationflags=0x08000000 if os.name == "nt" else 0, close_fds=True)
        except OSError as e:
            log("widget restart failed: %s" % e)


# ---------- local web server ----------
def page(name):
    return resource(name).replace("__TOKEN__", TOKEN).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        return secrets.compare_digest(self.headers.get("X-Token", "").encode("utf-8", "replace"),
                                      TOKEN.encode("utf-8"))

    def _answer(self, fn):
        try:
            return fn()
        except DataBusy as e:
            log("busy: %s" % e)
            return self._send(503, {"ok": False, "error": BUSY_HE})

    def _timed(self, fn):
        if not DEBUG["on"]:
            return self._answer(fn)
        t = time.perf_counter()
        try:
            return self._answer(fn)
        finally:
            p = self.path.partition("?")[0]
            if p == "/api/state":
                dmark("page asked for its data (/api/state)")
            dlog("http %s %s %.1f ms" % (self.command, p, (time.perf_counter() - t) * 1000))

    def _local_host(self):
        # Blocks DNS rebinding: a page on another site that resolves to
        # 127.0.0.1 still sends its own name in Host and Origin.
        port = self.server.server_address[1]
        ok = ("127.0.0.1:%d" % port, "localhost:%d" % port)
        if (self.headers.get("Host") or "").lower() not in ok:
            return False
        origin = (self.headers.get("Origin") or "").lower()
        return not origin or origin == "null" or origin in ["http://" + h for h in ok]

    def do_GET(self):
        if not self._local_host():
            return self._send(403, {"ok": False})
        return self._timed(self._do_get)

    def do_POST(self):
        if not self._local_host():
            return self._send(403, {"ok": False})
        return self._timed(self._do_post)

    def _page_key_ok(self, q):
        k = dict(x.split("=", 1) for x in q.split("&") if "=" in x).get("key", "")
        return secrets.compare_digest(k.encode("utf-8", "replace"), PAGE_KEY.encode("utf-8"))

    def _do_get(self):
        p, _, q = self.path.partition("?")
        if p in ("/", "/widget") and not self._page_key_ok(q):
            return self._send(403, b"forbidden", "text/plain")
        try:
            if p == "/":
                return self._send(200, page("ui.html"), "text/html; charset=utf-8")
            if p == "/widget":
                return self._send(200, page("widget.html"), "text/html; charset=utf-8")
            if p == "/guide":
                return self._send(200, resource("guide.html").encode("utf-8"), "text/html; charset=utf-8")
            # The app's logo: Chrome shows the page icon on the taskbar button of the app window.
            if p == "/favicon.ico":
                return self._send(200, resource_bytes("app.ico"), "image/x-icon")
            if p == "/icon.png":
                return self._send(200, resource_bytes("icon.png"), "image/png")
        except OSError:
            return self._send(500, b"missing file", "text/plain")
        if p == "/go":
            return self._send(200, GO_PAGE.encode("utf-8"), "text/html; charset=utf-8")
        if p == "/go/status":
            n = dict(x.split("=", 1) for x in q.split("&") if "=" in x).get("n", "")
            g = GO.get(n)
            if not g or time.time() - g["t"] > 120:
                return self._send(200, {"state": "gone"})
            if g["state"] == "ready":
                GO.pop(n, None)         # one use only
                return self._send(200, {"state": "ready", "url": g["url"], "note": g.get("note", "")})
            return self._send(200, {"state": "wait"})
        if p == "/api/state" and self._authed():
            return self._send(200, public_state())
        self._send(404, {"ok": False})

    def _do_post(self):
        if not self._authed():
            return self._send(403, {"ok": False})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 1_000_000:
                return self._send(413, {"ok": False})
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"ok": False})
        if not isinstance(body, dict):
            return self._send(400, {"ok": False})
        p = self.path
        if p == "/api/alive":       # liveness probe without resetting LAST_PING or touching EXIT
            return self._send(200, {"ok": True, "seen": LAST_PING["t"] is not None})
        if p == "/api/ping":
            LAST_PING["t"] = time.time()
            v = ""                                          # the widget reloads when this changes:
            for n in ("state.json", "settings.json"):       # tasks, stars, theme, widget options
                try:
                    fs = os.stat(path(n))
                    v += "%d-%d;" % (fs.st_mtime_ns, fs.st_size)
                except OSError:
                    v += "-;"
            resp = {"ok": True, "v": v, "syncing": sync_running()}
            if not ROLE["widget"] and EXIT["on"]:
                resp["exit"] = True
                EXIT["sent"].set()
            return self._send(200, resp)
        if p == "/api/bye":         # the page is closing (or reloading, and then it pings again at once)
            LAST_PING["t"] = time.time() - PING_LIMIT + 8
            return self._send(200, {"ok": True})
        if p == "/api/sync":
            if ROLE["widget"]:
                start_sync_process()
            elif not sync_running():
                threading.Thread(target=sync, daemon=True).start()
                time.sleep(0.2)
            return self._send(200, {"ok": True})
        if p == "/api/done":
            return self._send(200, {"ok": set_done(str(body.get("key")), bool(body.get("done")))})
        if p == "/api/open":
            return self._send(200, open_item(str(body.get("key")), self.server.server_address[1]))
        if p == "/api/widget":
            return self._send(200, start_widget())
        if p == "/api/window":
            return self._send(200, open_app_window())
        if p == "/api/front":
            if not ROLE["widget"] or not WIDGET["window"] or WIDGET.get("closing"):
                return self._send(409, {"ok": False})
            visible = widget_visible()
            if visible:
                widget_keep_on_screen()     # "open" must mean the user can see it
                threading.Thread(target=widget_level, args=(True,), daemon=True).start()
            return self._send(200, {"ok": True, "widget": True, "visible": visible, "pid": os.getpid(),
                                    "version": VERSION})
        if p == "/api/quit":
            win = WIDGET["window"]
            if not ROLE["widget"] or not win:
                return self._send(409, {"ok": False})
            log("widget: asked to quit by a newer start")
            widget_closing()
            threading.Thread(target=win.destroy, daemon=True).start()
            return self._send(200, {"ok": True})
        if p == "/api/exit":
            if ROLE["widget"]:
                return self._send(409, {"ok": False})
            log("window: asked to exit from the tray")
            EXIT["on"] = True
            EXIT["event"].set()
            _tray_signal_stop()
            return self._send(200, {"ok": True})
        if p == "/api/manual":
            return self._send(200, save_manual(body))
        if p == "/api/manual/delete":
            return self._send(200, delete_manual(str(body.get("key"))))
        if p == "/api/pin":
            return self._send(200, set_pin(str(body.get("key")), bool(body.get("on"))))
        if p == "/api/order":           # the widget's tasks in the order the user dragged them
            keys = body.get("keys")
            if not isinstance(keys, list) or len(keys) > WIDGET_ORDER_MAX or \
                    not all(isinstance(k, str) and 0 < len(k) <= 200 for k in keys):
                return self._send(400, {"ok": False})
            return self._send(200, set_widget_order(keys))
        if p == "/api/settings":
            try:
                return self._send(200, save_settings(body))
            except DataBusy as e:
                log("busy: %s" % e)
                return self._send(200, {"ok": False, "error": BUSY_HE})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})
        if p == "/api/seen":
            keys = body.get("keys")
            if "keys" in body and not isinstance(keys, list):
                return self._send(400, {"ok": False})
            return self._send(200, mark_seen([str(k) for k in keys] if isinstance(keys, list) else None))
        if p == "/api/forget":
            forget_all()
            return self._send(200, {"ok": True})
        self._send(404, {"ok": False})


WINDOW_TITLES = ("לוח שיעורי בית", "מדריך: לוח שיעורי בית")
_TASKBAR = {"lock": threading.Lock(), "running": False, "until": 0.0}


def _set_window_aumid(hwnd, aumid):
    """Sets the taskbar ID (System.AppUserModel.ID) of a window. Returns the ID it had before, or None."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                    ("r3", ctypes.c_ushort), ("p", ctypes.c_void_p), ("p2", ctypes.c_void_p)]

    def guid(d1, d2, d3, d4):
        return GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))

    iid = guid(0x886D8EEB, 0x8CF2, 0x4446, (0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99))   # IPropertyStore
    key = PROPERTYKEY(guid(0x9F4C2855, 0x9F79, 0x4B39, (0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3)), 5)
    shell32 = ctypes.windll.shell32
    shell32.SHGetPropertyStoreForWindow.argtypes = [wintypes.HWND, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    store = ctypes.c_void_p()
    if shell32.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(iid), ctypes.byref(store)) < 0 or not store:
        return None
    vtbl = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    get_value, set_value = proto(vtbl[5]), proto(vtbl[6])
    try:
        old = PROPVARIANT()
        before = ""
        if get_value(store, ctypes.byref(key), ctypes.byref(old)) >= 0 and old.vt == 31 and old.p:   # VT_LPWSTR
            before = ctypes.wstring_at(old.p)
            ctypes.windll.ole32.CoTaskMemFree(ctypes.c_void_p(old.p))
        if before != aumid:
            buf = ctypes.create_unicode_buffer(aumid)
            new = PROPVARIANT(31, 0, 0, 0, ctypes.cast(buf, ctypes.c_void_p).value, None)
            if set_value(store, ctypes.byref(key), ctypes.byref(new)) < 0:
                return None
        return before
    finally:
        release(store)


def _fix_taskbar_once(aumid):
    """Gives our Chrome app windows the package's taskbar ID, so the taskbar shows the app's logo
    and groups them with the app (Chrome would otherwise show its own icon). True if one was found."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if u.IsWindowVisible(hwnd):
            cls = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(hwnd, cls, 64)
            if cls.value == "Chrome_WidgetWin_1":
                title = ctypes.create_unicode_buffer(256)
                u.GetWindowTextW(hwnd, title, 256)
                if title.value in WINDOW_TITLES:
                    found.append(hwnd)
        return True

    u.EnumWindows(each, 0)
    for hwnd in found:
        try:
            before = _set_window_aumid(hwnd, aumid)
            if before is not None and before != aumid:
                log("taskbar: window now uses the app's ID (was %s)" % (before or "none"))
        except Exception as e:
            log("taskbar: could not set the window ID: %s" % e)
    return bool(found)


def fix_taskbar_icon(seconds=45):
    """Keeps our app windows on the app's taskbar button for a while after a window opens."""
    fam = package_family() if os.name == "nt" else ""
    if not fam:
        return
    aumid = fam + "!MoodleHomework"
    with _TASKBAR["lock"]:
        _TASKBAR["until"] = max(_TASKBAR["until"], time.time() + seconds)
        if _TASKBAR["running"]:
            return
        _TASKBAR["running"] = True

    def run():
        try:
            while True:
                with _TASKBAR["lock"]:
                    if time.time() > _TASKBAR["until"]:
                        _TASKBAR["running"] = False
                        return
                try:
                    if _fix_taskbar_once(aumid):
                        with _TASKBAR["lock"]:      # while a window is open, keep checking (Chrome may reset it)
                            _TASKBAR["until"] = max(_TASKBAR["until"], time.time() + 10)
                except Exception as e:
                    log("taskbar: %s" % e)
                time.sleep(1)
        except Exception:
            with _TASKBAR["lock"]:
                _TASKBAR["running"] = False

    threading.Thread(target=run, daemon=True).start()


def open_window(url):
    exe = find_chrome() or find_edge()
    if exe:
        try:
            quiet_profile(path("window-profile"))
            spawn([exe, "--app=" + url, "--window-size=1150,820",
                   "--user-data-dir=" + path("window-profile")] + QUIET_FLAGS)
            fix_taskbar_icon()
            return
        except OSError:
            pass
    webbrowser.open(url)


# ---------- system tray icon ----------
TRAY_MUTEX = r"Local\MoodleHomeworkTray"
TRAY_CLASS = "MoodleHomeworkTrayWindow"
TRAY_TIP = "לוח שיעורי בית"
_TRAY_LOCK = threading.Lock()
_TRAY_STOP = threading.Event()
_TRAY = {
    "started": False, "owned": False, "added": False, "exiting": False,
    "thread": None, "hwnd": 0, "mutex": 0, "icon": 0, "icon_owned": False,
    "wndproc": None, "u": None, "k": None, "s": None, "nid_cls": None,
    "wndcls_cls": None, "wndproc_t": None, "menu_open": False, "skip_ctx": 0.0,
}
_TRAY_CMD_OPEN_WINDOW = 101
_TRAY_CMD_OPEN_WIDGET = 102
_TRAY_CMD_SYNC = 103
_TRAY_CMD_EXIT = 104
_TRAY_WM_APP = 0x8000
_TRAY_WM_CALLBACK = _TRAY_WM_APP + 1
_TRAY_WM_STOP = _TRAY_WM_APP + 2
_TRAY_NIM_ADD, _TRAY_NIM_DELETE, _TRAY_NIM_SETVERSION = 0, 2, 4
_TRAY_NIF_MESSAGE, _TRAY_NIF_ICON, _TRAY_NIF_TIP, _TRAY_NIF_SHOWTIP = 0x1, 0x2, 0x4, 0x80
_TRAY_NOTIFYICON_VERSION_4 = 4
_TRAY_WAIT_OBJECT_0, _TRAY_WAIT_ABANDONED = 0x0, 0x80


def window_info():
    return read_json("window.json", {})


def remove_window_json():
    try:
        if window_info().get("pid") == os.getpid():
            os.remove(path("window.json"))
    except OSError:
        pass


def _tray_init_win32():
    import ctypes
    from ctypes import wintypes
    lresult = ctypes.c_ssize_t
    wparam = ctypes.c_size_t
    lparam = ctypes.c_ssize_t

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                    ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD),
                    ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
                    ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
                    ("dwInfoFlags", wintypes.DWORD), ("guidItem", GUID),
                    ("hBalloonIcon", wintypes.HICON)]

    wndproc_t = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT, wparam, lparam)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT),
                    ("lpfnWndProc", wndproc_t), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.ReleaseMutex.argtypes = [wintypes.HANDLE]
    k.ReleaseMutex.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k.GetModuleHandleW.restype = wintypes.HMODULE

    s = ctypes.WinDLL("shell32", use_last_error=True)
    s.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    s.Shell_NotifyIconW.restype = wintypes.BOOL
    s.ExtractIconExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON),
                                 ctypes.POINTER(wintypes.HICON), wintypes.UINT]
    s.ExtractIconExW.restype = wintypes.UINT

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    u.RegisterClassExW.restype = wintypes.ATOM
    u.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    u.UnregisterClassW.restype = wintypes.BOOL
    u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    u.CreateWindowExW.restype = wintypes.HWND
    u.DestroyWindow.argtypes = [wintypes.HWND]
    u.DestroyWindow.restype = wintypes.BOOL
    u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wparam, lparam]
    u.DefWindowProcW.restype = lresult
    u.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    u.RegisterWindowMessageW.restype = wintypes.UINT
    u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    u.GetMessageW.restype = wintypes.BOOL
    u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u.TranslateMessage.restype = wintypes.BOOL
    u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u.DispatchMessageW.restype = lresult
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wparam, lparam]
    u.PostMessageW.restype = wintypes.BOOL
    u.PostQuitMessage.argtypes = [ctypes.c_int]
    u.PostQuitMessage.restype = None
    u.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    u.LoadIconW.restype = wintypes.HICON
    u.DestroyIcon.argtypes = [wintypes.HICON]
    u.DestroyIcon.restype = wintypes.BOOL
    u.CreatePopupMenu.argtypes = []
    u.CreatePopupMenu.restype = wintypes.HMENU
    u.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    u.AppendMenuW.restype = wintypes.BOOL
    u.DestroyMenu.argtypes = [wintypes.HMENU]
    u.DestroyMenu.restype = wintypes.BOOL
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.restype = wintypes.BOOL
    u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u.GetCursorPos.restype = wintypes.BOOL
    u.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, wintypes.HWND, wintypes.LPVOID]
    u.TrackPopupMenu.restype = wintypes.UINT

    _TRAY["k"], _TRAY["s"], _TRAY["u"] = k, s, u
    _TRAY["nid_cls"], _TRAY["wndcls_cls"], _TRAY["wndproc_t"] = NOTIFYICONDATAW, WNDCLASSEXW, wndproc_t


def _tray_nid(hwnd=None):
    import ctypes
    cls = _TRAY["nid_cls"]
    h = _TRAY["hwnd"] if hwnd is None else hwnd
    if not cls or not h:
        return None
    nid = cls()
    nid.cbSize = ctypes.sizeof(cls)
    nid.hWnd = h
    nid.uID = 1
    return nid


def _tray_load_icon():
    import ctypes
    from ctypes import wintypes
    s, u = _TRAY["s"], _TRAY["u"]
    try:
        hlarge, hsmall = wintypes.HICON(), wintypes.HICON()
        n = s.ExtractIconExW(sys.executable, 0, ctypes.byref(hlarge), ctypes.byref(hsmall), 1)
        if 0 < n < 0xFFFFFFFF and hsmall.value:
            if hlarge.value:
                try:
                    u.DestroyIcon(hlarge)
                except Exception:
                    pass
            return hsmall.value, True
        if 0 < n < 0xFFFFFFFF and hlarge.value:
            return hlarge.value, True
    except Exception as e:
        log("tray: ExtractIconExW failed: %s" % e)
    try:
        return (u.LoadIconW(None, wintypes.LPCWSTR(32512)) or 0), False   # IDI_APPLICATION
    except Exception as e:
        log("tray: LoadIconW failed: %s" % e)
        return 0, False


def _tray_add_icon(hwnd=None):
    import ctypes
    with _TRAY_LOCK:
        if _TRAY_STOP.is_set() or _TRAY["exiting"]:
            return False
        s = _TRAY["s"]
        icon = _TRAY["icon"]
        nid = _tray_nid(hwnd)
    if not s or not nid:
        return False
    try:
        nid.uFlags = _TRAY_NIF_MESSAGE | _TRAY_NIF_ICON | _TRAY_NIF_TIP | _TRAY_NIF_SHOWTIP
        nid.uCallbackMessage = _TRAY_WM_CALLBACK
        nid.hIcon = icon
        nid.szTip = TRAY_TIP
        if not s.Shell_NotifyIconW(_TRAY_NIM_ADD, ctypes.byref(nid)):
            log("tray: NIM_ADD failed (err %d)" % ctypes.get_last_error())
            return False
        with _TRAY_LOCK:
            _TRAY["added"] = True
            stop_now = _TRAY_STOP.is_set() or _TRAY["exiting"]
        if stop_now:
            _tray_delete_icon()
            return False
        try:
            nid.uVersion = _TRAY_NOTIFYICON_VERSION_4
            if not s.Shell_NotifyIconW(_TRAY_NIM_SETVERSION, ctypes.byref(nid)):
                log("tray: NIM_SETVERSION failed (err %d)" % ctypes.get_last_error())
        except Exception as e:
            log("tray: NIM_SETVERSION: %s" % e)
        return True
    except Exception as e:
        log("tray: add icon: %s" % e)
        return False


def _tray_delete_icon():
    import ctypes
    with _TRAY_LOCK:
        if not _TRAY["added"]:
            return
        s = _TRAY["s"]
        nid = _tray_nid()
        _TRAY["added"] = False
    if not s or not nid:
        return
    try:
        s.Shell_NotifyIconW(_TRAY_NIM_DELETE, ctypes.byref(nid))
    except Exception as e:
        log("tray: NIM_DELETE: %s" % e)


def _tray_release_mutex():
    with _TRAY_LOCK:
        h, owned, k = _TRAY["mutex"], _TRAY["owned"], _TRAY["k"]
        _TRAY["mutex"], _TRAY["owned"] = 0, False
    if not h or not k:
        return
    if owned:
        try:
            k.ReleaseMutex(h)
        except Exception as e:
            log("tray: ReleaseMutex: %s" % e)
    try:
        k.CloseHandle(h)
    except Exception as e:
        log("tray: CloseHandle: %s" % e)


def _tray_spawn(arg):
    try:
        spawn(launch_args(arg), close_fds=True)
    except OSError as e:
        log("tray: could not start %s: %s" % (arg, e))


def _tray_open_widget():
    try:
        start_widget()
    except Exception as e:
        log("tray: could not open widget: %s" % e)


def _tray_sync():
    try:
        if not sync_running():
            spawn(launch_args("--sync"), close_fds=True)
    except Exception as e:
        log("tray: could not start sync: %s" % e)


def _tray_exit():
    with _TRAY_LOCK:
        if _TRAY["exiting"]:
            return
        _TRAY["exiting"] = True
    # Keep the mutex held until os._exit(0) so the other process cannot flash an icon while shutting down.
    _tray_signal_stop(keep_mutex=True)
    _tray_delete_icon()
    if ROLE["widget"]:
        try:
            widget_closing()
        except Exception as e:
            log("tray exit (widget_closing): %s" % e)
        try:
            winfo = window_info()
            if winfo.get("port"):
                _widget_post(winfo, "/api/exit")
        except Exception as e:
            log("tray exit (window): %s" % e)
        time.sleep(0.3)
    else:
        try:
            winfo = widget_info()
            if winfo.get("port"):
                _widget_post(winfo, "/api/quit")
        except Exception as e:
            log("tray exit (widget): %s" % e)
        EXIT["on"] = True
        EXIT["event"].set()
        if LAST_PING["t"] is not None and time.time() - LAST_PING["t"] < 15:
            EXIT["sent"].wait(6)
            time.sleep(0.5)
        else:
            time.sleep(0.3)
        remove_window_json()
    _tray_delete_icon()
    os._exit(0)


def _tray_command(cmd):
    if _TRAY_STOP.is_set() or _TRAY["exiting"]:
        return
    if cmd == _TRAY_CMD_OPEN_WINDOW:
        threading.Thread(target=_tray_spawn, args=("--window",), daemon=True).start()
    elif cmd == _TRAY_CMD_OPEN_WIDGET:
        threading.Thread(target=_tray_open_widget, daemon=True).start()
    elif cmd == _TRAY_CMD_SYNC:
        threading.Thread(target=_tray_sync, daemon=True).start()
    elif cmd == _TRAY_CMD_EXIT:
        threading.Thread(target=_tray_exit, daemon=True).start()


def _tray_show_menu(hwnd):
    import ctypes
    from ctypes import wintypes
    if _TRAY["menu_open"] or _TRAY_STOP.is_set() or _TRAY["exiting"]:
        return
    _TRAY["menu_open"] = True
    menu = None
    u = _TRAY["u"]
    try:
        menu = u.CreatePopupMenu()
        if not menu:
            log("tray: CreatePopupMenu failed (err %d)" % ctypes.get_last_error())
            return
        u.AppendMenuW(menu, 0x0000, _TRAY_CMD_OPEN_WINDOW, "פתיחת החלון")
        u.AppendMenuW(menu, 0x0000, _TRAY_CMD_OPEN_WIDGET, "פתיחת הווידג'ט")
        u.AppendMenuW(menu, 0x0000, _TRAY_CMD_SYNC, "סנכרון עכשיו")
        u.AppendMenuW(menu, 0x0800, 0, None)                        # MF_SEPARATOR
        u.AppendMenuW(menu, 0x0000, _TRAY_CMD_EXIT, "יציאה")
        pt = wintypes.POINT()
        if not u.GetCursorPos(ctypes.byref(pt)):
            log("tray: GetCursorPos failed (err %d)" % ctypes.get_last_error())
            return
        u.SetForegroundWindow(hwnd)
        # TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_NONOTIFY | TPM_RETURNCMD
        cmd = u.TrackPopupMenu(menu, 0x01A2, pt.x, pt.y, 0, hwnd, None)
        u.PostMessageW(hwnd, 0, 0, 0)                               # WM_NULL
        if cmd:
            _tray_command(cmd)
    except Exception as e:
        log("tray menu: %s" % e)
    finally:
        if menu:
            try:
                u.DestroyMenu(menu)
            except Exception:
                pass
        _TRAY["menu_open"] = False


def _tray_thread():
    import ctypes
    from ctypes import wintypes
    try:
        _tray_init_win32()
    except Exception as e:
        log("tray init failed: %s" % e)
        return
    k, u = _TRAY["k"], _TRAY["u"]
    hmutex = 0
    while not _TRAY_STOP.is_set() and not EXIT["on"]:
        try:
            if not hmutex:
                hmutex = k.CreateMutexW(None, False, TRAY_MUTEX) or 0
                if not hmutex:
                    log("tray: CreateMutexW failed (err %d)" % ctypes.get_last_error())
            if hmutex:
                r = k.WaitForSingleObject(hmutex, 0)
                if r in (_TRAY_WAIT_OBJECT_0, _TRAY_WAIT_ABANDONED):
                    with _TRAY_LOCK:
                        _TRAY["mutex"], _TRAY["owned"] = hmutex, True
                    break
        except Exception as e:
            log("tray mutex: %s" % e)
        if _TRAY_STOP.wait(3.0):
            break
    if not _TRAY["owned"]:
        if hmutex:
            try:
                k.CloseHandle(hmutex)
            except Exception:
                pass
        return
    hinst = 0
    registered = False
    hwnd = 0
    try:
        hinst = k.GetModuleHandleW(None) or 0
        taskbar_msg = 0
        try:
            taskbar_msg = u.RegisterWindowMessageW("TaskbarCreated")
        except Exception as e:
            log("tray: RegisterWindowMessageW failed: %s" % e)

        def wndproc(h, msg, wp, lp):
            try:
                if taskbar_msg and msg == taskbar_msg:
                    _tray_add_icon(h)
                    return 0
                if msg == _TRAY_WM_CALLBACK:
                    ev = lp & 0xFFFF
                    if ev == 0x0203:            # WM_LBUTTONDBLCLK (double-click only)
                        _tray_command(_TRAY_CMD_OPEN_WINDOW)
                        return 0
                    if ev == 0x0205:            # WM_RBUTTONUP
                        _tray_show_menu(h)
                        _TRAY["skip_ctx"] = time.monotonic() + 0.3
                        return 0
                    if ev == 0x007B:            # WM_CONTEXTMENU (NOTIFYICON_VERSION_4)
                        if time.monotonic() >= _TRAY["skip_ctx"]:
                            _tray_show_menu(h)
                        _TRAY["skip_ctx"] = 0.0
                        return 0
                    return 0
                if msg == _TRAY_WM_STOP:
                    _tray_delete_icon()
                    u.DestroyWindow(h)
                    return 0
                if msg == 0x0002:               # WM_DESTROY
                    _tray_delete_icon()
                    with _TRAY_LOCK:
                        _TRAY["hwnd"] = 0
                    u.PostQuitMessage(0)
                    return 0
            except Exception as e:
                log("tray wndproc: %s" % e)
            try:
                return u.DefWindowProcW(h, msg, wp, lp)
            except Exception:
                return 0

        wndproc_cb = _TRAY["wndproc_t"](wndproc)
        _TRAY["wndproc"] = wndproc_cb           # keep alive so ctypes does not GC the callback
        wc = _TRAY["wndcls_cls"]()
        wc.cbSize = ctypes.sizeof(wc)
        wc.lpfnWndProc = wndproc_cb
        wc.hInstance = hinst
        wc.lpszClassName = TRAY_CLASS
        if not u.RegisterClassExW(ctypes.byref(wc)):
            err = ctypes.get_last_error()
            if err != 1410:                     # ERROR_CLASS_ALREADY_EXISTS
                log("tray: RegisterClassExW failed (err %d)" % err)
                return
        else:
            registered = True
        # Hidden top-level window (never shown, WS_EX_TOOLWINDOW) instead of HWND_MESSAGE,
        # because Windows does not deliver HWND_BROADCAST ("TaskbarCreated") to message-only windows.
        hwnd = u.CreateWindowExW(0x80, TRAY_CLASS, TRAY_TIP, 0, 0, 0, 0, 0, None, None, hinst, None) or 0
        if not hwnd:
            log("tray: CreateWindowExW failed (err %d)" % ctypes.get_last_error())
            return
        with _TRAY_LOCK:
            stop = _TRAY_STOP.is_set() or _TRAY["exiting"]
            if not stop:
                _TRAY["hwnd"] = hwnd
        if stop:                # outside the lock: WM_DESTROY is handled during DestroyWindow and takes it too
            u.DestroyWindow(hwnd)
            hwnd = 0
            return
        _TRAY["icon"], _TRAY["icon_owned"] = _tray_load_icon()
        if not _tray_add_icon(hwnd):
            return
        msg = wintypes.MSG()
        while True:
            res = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if res <= 0:
                if res == -1:
                    log("tray: GetMessageW failed (err %d)" % ctypes.get_last_error())
                break
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
    except Exception as e:
        log("tray thread: %s" % e)
    finally:
        _tray_delete_icon()
        with _TRAY_LOCK:
            rem_hwnd = _TRAY["hwnd"]
            _TRAY["hwnd"] = 0
            icon, icon_owned = _TRAY["icon"], _TRAY["icon_owned"]
            _TRAY["icon"], _TRAY["icon_owned"] = 0, False
            exiting = _TRAY["exiting"]
        if rem_hwnd:
            try:
                u.DestroyWindow(rem_hwnd)
            except Exception:
                pass
        if registered:
            try:
                u.UnregisterClassW(TRAY_CLASS, hinst)
            except Exception:
                pass
        if icon and icon_owned:
            try:
                u.DestroyIcon(icon)
            except Exception:
                pass
        if not exiting:
            _tray_release_mutex()


def _tray_signal_stop(keep_mutex=False):
    """Non-blocking: safe to call from the widget's WinForms UI thread."""
    with _TRAY_LOCK:
        if keep_mutex:
            _TRAY["exiting"] = True
        if not _TRAY["started"]:
            return
        _TRAY_STOP.set()
        hwnd, u = _TRAY["hwnd"], _TRAY["u"]
    if hwnd and u:
        try:
            u.PostMessageW(hwnd, _TRAY_WM_STOP, 0, 0)
        except Exception:
            pass


def start_tray():
    if os.name != "nt":
        return
    with _TRAY_LOCK:
        if _TRAY["started"]:
            return
        _TRAY["started"] = True
    try:
        import atexit
        atexit.register(_tray_delete_icon)
    except Exception:
        pass
    t = threading.Thread(target=_tray_thread, name="tray", daemon=True)
    _TRAY["thread"] = t
    t.start()


def stop_tray():
    if os.name != "nt":
        return
    _tray_signal_stop()
    t = _TRAY["thread"]
    if t is not None and t is not threading.current_thread():
        try:
            t.join(timeout=1.0)
        except Exception:
            pass
    _tray_delete_icon()


def wait_for_window(srv):
    """Stops when the page has stopped pinging for a while, or Exit was chosen."""
    start = last = time.time()
    while True:
        if time.time() - last > 20 and LAST_PING["t"] is not None:
            LAST_PING["t"] = time.time()        # the computer was asleep: give the page time to ping again
        last = time.time()
        if EXIT["event"].wait(3):
            if LAST_PING["t"] is not None and time.time() - LAST_PING["t"] < 15:
                EXIT["sent"].wait(6)
                time.sleep(0.3)
            break
        t = LAST_PING["t"]
        if t is None and time.time() - start > 120:
            break
        if t is not None and time.time() - t > PING_LIMIT and not SYNC["running"]:
            break
    srv.shutdown()


def run_window(port=0, open_ui=True):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    port = srv.server_address[1]
    url = "http://127.0.0.1:%d/?key=%s" % (port, PAGE_KEY)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    write_json("window.json", {"pid": os.getpid(), "port": port, "token": TOKEN})
    start_tray()
    try:
        log("Window at " + url)
        try:
            sync_startup_entry()
            STARTUP_STATE["v"] = startup_entry()
        except Exception as e:
            log("start with Windows: %s" % e)
        threading.Thread(target=check_reminders, daemon=True).start()
        if open_ui:
            open_window(url)
        wait_for_window(srv)
    finally:
        remove_window_json()
        stop_tray()


def selftest(out_file):
    """Checks a built copy of the app: its pages, its libraries and its data folder. Writes OK or the problems."""
    problems = []
    for n in ("ui.html", "widget.html", "guide.html"):
        try:
            if len(resource(n)) < 1000:
                problems.append("%s is empty" % n)
        except Exception as e:
            problems.append("%s missing (%s)" % (n, e))
    if _keyring() is None:
        problems.append("keyring missing")
    else:
        try:
            name = type(_keyring().get_keyring()).__name__
            if "fail" in name.lower() or "null" in name.lower():
                problems.append("no password store (%s)" % name)
        except Exception as e:
            problems.append("keyring: %s" % e)
    try:
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, "Packages", "Pub.App_abc123"))
            got = package_from_path(r"C:\Program Files\WindowsApps\Pub.App_2.1.7.0_x64__abc123\MoodleHomework"
                                    r"\MoodleHomework.exe", t)
            if got != "Pub.App_abc123" or package_from_path(r"C:\Tools\MoodleHomework.exe", t):
                problems.append("the data folder of a sync started by Task Scheduler is wrong (%r)" % got)
    except Exception as e:
        problems.append("package_from_path: %s" % e)
    import platform
    if os.name == "nt" and platform._syscmd_ver()[0] != "Microsoft Windows":
        problems.append("the Windows version is read by a console program")
    if os.name == "nt" and subprocess.Popen.__name__ != "QuietPopen":
        problems.append("child processes may open a console")
    if os.name == "nt" and getattr(sys, "frozen", False) and not getattr(sys, "_mh_quiet_early", False):
        problems.append("the early no-console hook (rth_noconsole.py) did not run")
    for mod in ("requests", "websocket", "webview", "winrt.windows.applicationmodel",
                "winrt.windows.ui.notifications", "winrt.windows.data.xml.dom"):
        try:
            __import__(mod)
        except Exception as e:
            problems.append("%s: %s" % (mod, e))
    if os.name == "nt":
        try:
            import clr  # noqa: F401  (pythonnet, which the desktop widget needs)
        except Exception as e:
            problems.append("pythonnet: %s" % e)
    try:
        write_json("selftest.json", {"t": int(time.time())})
        os.remove(path("selftest.json"))
    except Exception as e:
        problems.append("data folder: %s" % e)
    text = "OK" if not problems else "PROBLEMS:\n" + "\n".join(problems)
    with open(out_file, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    return 0 if not problems else 1


def at_sign_in():
    """Windows starts the app at sign-in (the package's MoodleHomeworkStartup.exe, or the Run key with
    --startup). It syncs in the background and opens what the user chose: the widget, the window, or nothing."""
    s = start_settings()
    if not s["startup"]["on"]:
        log("sign-in: start with Windows is off, nothing to do")
        return
    check_reminders()
    what = s["startup"]["open"]
    log("sign-in: opening %s, then syncing" % what)
    if what == "widget":
        start_widget()
    elif what == "window":
        try:
            spawn(launch_args("--window"), close_fds=True)
        except OSError as e:
            log("sign-in window failed: %s" % e)
    if not (s.get("username") and secret_get("moodle_password")):
        return
    import socket
    host = re.sub(r"^https?://([^/]+).*$", r"\1", BASE_URL)
    for _ in range(24):                     # right after sign-in the network is often not up yet: up to 2 min
        try:
            socket.create_connection((host, 443), timeout=4).close()
            break
        except OSError:
            time.sleep(5)
    if not sync_running():
        try:
            spawn(launch_args("--sync"), close_fds=True)
        except OSError as e:
            log("sign-in sync failed: %s" % e)


def main():
    if sys.stdout is None:          # windowed exe: no console
        sys.stdout = sys.stderr = open(os.devnull, "w")
    ap = argparse.ArgumentParser()
    ap.add_argument("--sync", action="store_true", help="sync without a window")
    ap.add_argument("--widget", action="store_true", help="open the desktop widget")
    ap.add_argument("--startup", action="store_true", help="what to do at Windows sign-in")
    ap.add_argument("--window", action="store_true", help="open the app window (the default)")
    ap.add_argument("--remind", action="store_true", help="show the reminders that are due (Task Scheduler)")
    ap.add_argument("--selftest", metavar="FILE", help="check a built copy and write the result to FILE")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--front", action="store_true", help=argparse.SUPPRESS)   # widget opened from the app
    ap.add_argument("--debug-widget", action="store_true", help="widget: log UI-thread stalls and timings to app.log")
    ap.add_argument("--debug-bench", action="store_true", help=argparse.SUPPRESS)   # development
    a = ap.parse_args()
    if a.debug_widget or a.debug_bench:
        DEBUG["on"], DEBUG["bench"] = True, a.debug_bench
        dmark("imports done, arguments read")
    if a.selftest:
        sys.exit(selftest(a.selftest))
    detach_from_bundle()
    clean_temp_files()
    threading.Thread(target=clean_old_bundles, daemon=True).start()
    if a.startup or os.path.basename(sys.executable).lower().startswith("moodlehomeworkstartup"):
        at_sign_in()
        return
    if a.remind:
        check_reminders()
        return
    if (a.sync or a.remind) and DATA_PACKAGE and not PACKAGE:
        log("%s: started without the package identity (Task Scheduler), using the package's data folder"
            % ("sync" if a.sync else "remind"))
    if a.sync:
        sync()
        if SYNC["changed"]:             # a background sync: tell the user, nobody is looking at the app
            n = SYNC["changed"]
            notify("לוח שיעורי בית", "משימה אחת השתנתה במודל" if n == 1 else "%d משימות השתנו במודל" % n)
        check_reminders()
        return
    if a.widget:
        try:
            run_widget(a.port, a.front)
        finally:
            stop_tray()
        os._exit(0)     # the window is gone and the files are written: leave no thread keeping the process alive
    run_window(a.port, not a.no_open)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        log("crash: " + " ".join(sys.argv[1:]) + "\n" + traceback.format_exc())   # app.log in the data folder
        raise
