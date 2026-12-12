"""Builds msix\\layout\\AppxManifest.xml from the template and store_identity.txt."""
import os, re, sys
import xml.dom.minidom
from xml.sax.saxutils import escape

here = os.path.dirname(os.path.abspath(__file__))


def read_identity():
    raw = open(os.path.join(here, "store_identity.txt"), "rb").read()
    for enc in ("utf-8-sig", "utf-16", "cp1255"):        # Notepad may save in any of these
        try:
            text = raw.decode(enc)
            if "Name" in text:
                break
        except UnicodeError:
            continue
    else:
        fail("store_identity.txt could not be read. Save it in Notepad as UTF-8 and try again.")
    ids = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            ids[k.strip()] = v.strip().strip('"').strip()
    return ids


def fail(msg):
    print(msg)
    sys.exit(1)


ids = read_identity()
need = ["Name", "Publisher", "PublisherDisplayName", "DisplayName", "Description"]
bad = [k for k in need if not ids.get(k) or ids[k].startswith("PASTE")]
if bad:
    fail("store_identity.txt is not filled in yet: " + ", ".join(bad) +
         "\nOpen msix\\store_identity.txt in Notepad and copy the values from Partner Center > Product identity.")
if not re.fullmatch(r"[A-Za-z0-9.\-]{3,50}", ids["Name"]):
    fail("Name looks wrong: %s\nCopy Package/Identity/Name exactly (letters, digits and dots, no spaces)." % ids["Name"])
if not ids["Publisher"].startswith("CN="):
    fail("Publisher should start with CN= (copy Package/Identity/Publisher exactly).")
if len(ids["DisplayName"]) > 256 or len(ids["Description"]) > 2048:
    fail("DisplayName or Description is too long.")

src = open(os.path.join(here, "..", "MoodleHomework.py"), encoding="utf-8").read()
m = re.search(r'VERSION = "(\d+(?:\.\d+){0,2})"', src)
if not m:
    fail("Could not find VERSION in MoodleHomework.py.")
parts = (m.group(1).split(".") + ["0", "0", "0"])[:3]
ids["Version"] = ".".join(str(int(p)) for p in parts) + ".0"   # the Store wants the fourth number to be 0

import struct, platform
if platform.machine().lower() in ("arm64", "aarch64"):
    ids["Arch"] = "arm64"
else:
    ids["Arch"] = "x64" if struct.calcsize("P") == 8 else "x86"   # the same Python builds the app
out = open(os.path.join(here, "AppxManifest.template.xml"), encoding="utf-8").read()
for k, v in ids.items():
    out = out.replace("{%s}" % k, escape(v, {'"': "&quot;"}))
left = re.findall(r"\{[A-Za-z]+\}", out)
if left:
    fail("Missing values: " + ", ".join(left))
try:
    xml.dom.minidom.parseString(out.encode("utf-8"))
except Exception as e:
    fail("The manifest is not valid XML: %s" % e)
for f in ("StoreLogo.png", "Square150x150Logo.png", "Square44x44Logo.png", "Wide310x150Logo.png"):
    if not os.path.isfile(os.path.join(here, "Assets", f)):
        fail("Missing msix\\Assets\\" + f)
os.makedirs(os.path.join(here, "layout"), exist_ok=True)
with open(os.path.join(here, "layout", "AppxManifest.xml"), "w", encoding="utf-8") as f:
    f.write(out)
print("Manifest ready: %s, version %s, %s" % (ids["Name"], ids["Version"], ids["Arch"]))
