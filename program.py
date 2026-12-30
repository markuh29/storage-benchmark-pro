"""Storage Benchmark Pro – Speicherkarten und Laufwerke testen.

Zeigt die Bedienung in einem eigenen Fenster (Paket pywebview). Fehlt das Paket, öffnet sie sich im Browser.
Fenster und Messung sprechen über einen kleinen Server, der nur auf diesem Computer (127.0.0.1) erreichbar ist.
Gleiche Tests und Kennzahlen wie der Speicherkarten-Tester auf smotographers.com, aber ohne die
Grenzen des Browsers: Schreiben wird mit fsync erzwungen, Lesen umgeht den Arbeitsspeicher.

  Dauertempo  so schnell wie möglich schreiben
  Aufnahme    mit fester Datenrate schreiben und den Rückstand messen
  Lesetempo   schreiben, dann von der Karte zurücklesen
  Echtheit    schreiben, zurücklesen und jedes Byte vergleichen

1 MB = 1'000'000 Byte, wie auf der Karte. (Bis Juni 2026 zeigte das Programm MiB/s als MB/s an,
alte Werte sind darum rund 5 % tiefer.) Ohne Fenster genügt die Standardbibliothek, ab Python 3.9.
"""

import errno
import json
import mmap
import os
import platform
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

SYSTEM = platform.system()
MB = 1_000_000
GB = 1_000_000_000
BLOCK = 4 * 1024 * 1024
SECTOR = 512
PART_BLOCKS = 256  # rund 1 GB pro Datei, FAT32 erlaubt höchstens 4 GB
SYNC_BLOCKS = 16  # im Dauertempo alle 64 MB fsync
WINDOW = 5.0  # Sekunden für das Dauertempo
MAX_LAG = 1.0  # Sekunden Rückstand, die bei einer Aufnahme noch als gehalten gelten
PLOT_POINTS = 600
FOLDER = "smotographers-kartentest"
OWN_FILE = re.compile(r"^(\._)?test-\d{5}\.dat$|^(\._)?\.DS_Store$")
TESTS = ("max", "cap", "read", "real")


class Stopped(Exception):
    pass


# ---------------------------------------------------------------- Laufwerke


def command(args, timeout=5):
    try:
        return subprocess.run(args, capture_output=True, timeout=timeout, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return b""


def on_system_disk(path):
    """Liegt der Pfad auf demselben Volume wie der Benutzerordner oder das System?"""
    dev = os.stat(path).st_dev
    root = os.environ.get("SystemDrive", "C:") + "\\" if SYSTEM == "Windows" else "/"
    return dev in {os.stat(Path.home()).st_dev, os.stat(root).st_dev}


def usage(path):
    total, _, free = shutil.disk_usage(path)
    return {"free": free, "total": total, "full": 1 - free / total if total else 0}


def drives():
    """Lokale, beschreibbare Laufwerke; Netzlaufwerke gehen über den Ordnerdialog."""
    found = []
    if SYSTEM == "Darwin":
        for line in command(["/sbin/mount"]).decode("utf-8", "replace").splitlines():
            match = re.match(r"^/dev/\S+ on (/Volumes/.+) \(([^)]*)\)$", line)
            if match and "local" in match.group(2) and "read-only" not in match.group(2) and "nobrowse" not in match.group(2):
                found.append(match.group(1))
    elif SYSTEM == "Linux":
        for line in Path("/proc/mounts").read_text().splitlines():
            dev, mount = line.split()[:2]
            mount = mount.replace("\\040", " ")
            if dev.startswith("/dev/") and mount.startswith(("/media/", "/mnt/", "/run/media/")):
                found.append(mount)
    elif SYSTEM == "Windows":
        found = [f"{c}:\\" for c in "DEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")]
    result = []
    for path in sorted(found, key=str.lower):
        try:
            if os.access(path, os.W_OK):
                result.append({"name": os.path.basename(path.rstrip("/\\")) or path, "path": path, **usage(path)})
        except OSError:
            continue
    return result


def smart_device(path):
    """Physisches Laufwerk hinter einem Pfad, für smartctl"""
    if SYSTEM == "Darwin":
        lines = command(["/bin/df", path]).decode("utf-8", "replace").splitlines()
        match = re.match(r"/dev/(disk\d+)", lines[-1]) if len(lines) > 1 else None
        if not match:
            return None
        disk = match.group(1)
        try:
            # APFS liegt auf einem virtuellen Laufwerk, SMART-Daten hat nur das physische
            info = plistlib.loads(command(["/usr/sbin/diskutil", "info", "-plist", disk]))
            stores = info.get("APFSPhysicalStores") or []
            if stores:
                disk = re.match(r"disk\d+", stores[0]["APFSPhysicalStore"]).group(0)
        except (plistlib.InvalidFileException, ValueError, KeyError, AttributeError):
            pass
        return f"/dev/{disk}"
    if SYSTEM == "Linux":
        lines = command(["df", "--output=source", path]).decode().split()
        if lines and lines[-1].startswith("/dev/"):
            return re.sub(r"(?<=\d)p\d+$|(?<=[a-z])\d+$", "", lines[-1])
    return None


def read_temperature(tool, device):
    text = command([tool, "-A", device]).decode("utf-8", "replace")
    for pattern in (
        r"Temperature(?:_Celsius)?\s+\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+(\d+)",
        r"Current Drive Temperature:\s+(\d+)",
        r"Temperature:\s+(\d+)\s+Celsius",
        r"Temperature Sensor \d+:\s+(\d+)",
        r"Airflow_Temperature_Cel\s+.*?\s(\d+)(?:\s|$)",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match and 0 < int(match.group(1)) < 130:
            return int(match.group(1))
    return None


def open_unbuffered(path):
    """Windows: Datei so zum Lesen öffnen, dass nichts aus dem Arbeitsspeicher kommt"""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_FLAG_NO_BUFFERING
    handle = create(path, 0x80000000, 1, None, 3, 0x20000000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)


def pick_directory():
    if VIEW:
        chosen = VIEW.create_file_dialog(20)  # Ordner
        return chosen[0] if chosen else ""
    if SYSTEM == "Darwin":
        script = 'POSIX path of (choose folder with prompt "Speicherkarte oder Ordner wählen")'
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=300, check=False)
        return proc.stdout.strip()  # leer = abgebrochen
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askdirectory(title="Speicherkarte oder Ordner wählen")
    root.destroy()
    return path or ""


def save_text(name, text):
    """Speichern-Dialog im eigenen Fenster; im Browser lädt die Seite die Datei selbst herunter"""
    chosen = VIEW.create_file_dialog(30, save_filename=re.sub(r"[^\w.-]+", "-", name)) if VIEW else None
    if chosen:
        Path(chosen if isinstance(chosen, str) else chosen[0]).write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- Kennzahlen


def average(samples):
    seconds = sum(s[1] for s in samples)
    return sum(s[2] for s in samples) / seconds if seconds else None


def lowest(samples):
    """Tiefster Schnitt über WINDOW Sekunden; bei kürzeren Tests der ganze Schnitt"""
    low, mb, seconds, first = None, 0.0, 0.0, 0
    for _, dt, size in samples:
        mb += size
        seconds += dt
        while seconds - samples[first][1] >= WINDOW:
            seconds -= samples[first][1]
            mb -= samples[first][2]
            first += 1
        if seconds >= WINDOW:
            low = mb / seconds if low is None else min(low, mb / seconds)
    return average(samples) if low is None else low


def peak(samples):
    return max((s[2] / s[1] for s in samples), default=None)


def plot(samples):
    size = max(1, -(-len(samples) // PLOT_POINTS))
    parts = [samples[i : i + size] for i in range(0, len(samples), size)]
    return [[round(p[-1][0], 2), round(average(p), 1)] for p in parts]


# ---------------------------------------------------------------- Messung


class Meter:
    """Messpunkte (Zeit, Dauer, MB) von mindestens einer Sekunde. Gezählt wird nur die übergebene Zeit."""

    def __init__(self, samples):
        self.samples = samples
        self.clock = self.last = 0.0
        self.pending = 0

    def add(self, seconds, size):
        self.clock += seconds
        self.pending += size
        if self.clock - self.last >= 1:
            self.flush()

    def flush(self):
        """Rest am Schluss: nur als Messpunkt, wenn er lang genug ist oder der einzige"""
        span = self.clock - self.last
        if self.pending and span > 0 and (span >= 0.5 or not self.samples):
            self.samples.append((self.clock, span, self.pending / MB))
        self.last, self.pending = self.clock, 0


class Pattern:
    """Zufallsblock, in dem jeder 512-Byte-Sektor die Blocknummer trägt. So fällt auf, wenn eine
    gefälschte Karte alte Bereiche überschreibt, statt mehr Platz zu haben."""

    def __init__(self):
        self.data = bytearray(os.urandom(BLOCK))

    def block(self, number):
        for i, value in enumerate(number.to_bytes(4, "little")):
            self.data[i::SECTOR] = bytes([value]) * (BLOCK // SECTOR)
        return self.data

    def bad_bytes(self, got, number):
        want = self.block(number)
        a, b = memoryview(got), memoryview(want)
        if a == b:
            return 0
        return SECTOR * sum(a[i : i + SECTOR] != b[i : i + SECTOR] for i in range(0, BLOCK, SECTOR))


class Benchmark:
    def __init__(self):
        self.lock = threading.RLock()
        self.halt = threading.Event()
        self.number = 0  # Nummer des Laufs, damit die Seite jeden genau einmal notiert
        self.reset()

    def reset(self):
        self.phase = "idle"  # idle | write | read
        self.done = self.stopped = self.verified = self.full = False
        self.error = None
        self.test = "max"
        self.path = self.name = ""
        self.target = 0  # Byte, 0 = bis die Karte voll ist
        self.rate = 0.0
        self.written = self.checked = self.bad = 0
        self.lag = 0.0
        self.fill = 0.0
        self.temperature = None
        self.write_samples = []
        self.read_samples = []
        self.direct = SYSTEM in ("Darwin", "Linux", "Windows")

    def start(self, path, test, size_gb, whole, rate, minutes):
        path = os.path.abspath(os.path.expanduser(path))
        if not path or not os.path.isdir(path):
            raise ValueError("Dieser Ordner ist nicht erreichbar.")
        if test not in TESTS:
            raise ValueError("Unbekannter Test.")
        whole = bool(whole) and test == "real"
        system = on_system_disk(path)
        if whole:
            if system:
                raise ValueError("Der Test der ganzen Karte füllt den freien Platz und ist auf der Systemplatte gesperrt.")
            target = 0
        elif test == "cap":
            if not (1 <= rate <= 10000 and 0 < minutes <= 240):
                raise ValueError("Tempo oder Dauer ist ungültig.")
            target = int(rate * MB * minutes * 60)
        else:
            if not 0.1 <= size_gb <= 8000:
                raise ValueError("Die Testmenge ist ungültig.")
            target = int(size_gb * GB)
        disk = usage(path)
        # Auf der Systemplatte bleiben 10 GB frei, sonst gerät der Computer in Schwierigkeiten
        if target and target > disk["free"] - (10 * GB if system else 50 * MB):
            raise ValueError(f"Zu wenig Platz: frei sind {disk['free'] / GB:.1f} GB.")

        with self.lock:
            if self.phase != "idle":
                raise RuntimeError("Es läuft bereits ein Test.")
            self.reset()
            self.halt.clear()
            self.phase = "write"
            self.number += 1
            self.path, self.test, self.target = path, test, target
            self.name = os.path.basename(path.rstrip("/\\")) or path
            self.rate = float(rate) if test == "cap" else 0.0
            self.fill = disk["full"]
        threading.Thread(target=self.run, daemon=True).start()

    def stop(self):
        self.halt.set()

    # -- Dateien

    @property
    def folder(self):
        return os.path.join(self.path, FOLDER)

    def cleanup(self):
        """Nur eigene Testdateien löschen; fremde Dateien im Ordner bleiben liegen"""
        try:
            for name in sorted(os.listdir(self.folder), reverse=True):
                if OWN_FILE.match(name):
                    try:
                        os.remove(os.path.join(self.folder, name))
                    except FileNotFoundError:
                        pass  # «._»-Dateien verschwinden mit ihrer Hauptdatei
            os.rmdir(self.folder)
        except OSError:
            pass

    def open(self, name, flags):
        path = os.path.join(self.folder, name)
        if SYSTEM == "Windows" and flags == os.O_RDONLY:
            return open_unbuffered(path)
        fd = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)
        if SYSTEM == "Darwin":
            fcntl.fcntl(fd, fcntl.F_NOCACHE, 1)
        return fd

    @staticmethod
    def write_block(fd, data):
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]

    # -- Ablauf

    def run(self):
        awake = None
        if SYSTEM == "Darwin":
            try:
                awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
            except OSError:
                pass
        threading.Thread(target=self.watch_temperature, daemon=True).start()
        error = None
        try:
            self.cleanup()
            os.makedirs(self.folder, exist_ok=True)
            pattern = Pattern()
            parts = self.write(pattern)
            if self.test in ("read", "real"):
                if not parts:
                    raise OSError(errno.ENOSPC, "")
                self.phase = "read"
                self.read(pattern, parts)
                self.verified = True
        except Stopped:
            self.stopped = True
        except OSError as exc:
            error = {
                errno.ENOSPC: "Auf dem Laufwerk ist zu wenig Platz.",
                errno.EROFS: "Die Karte ist schreibgeschützt. Prüfe den Schieber an der Seite.",
                errno.EACCES: "Keine Berechtigung, hier zu schreiben.",
                errno.EPERM: "Keine Berechtigung, hier zu schreiben.",
                errno.ENOENT: "Das Laufwerk ist nicht mehr erreichbar.",
                errno.EIO: "Das Laufwerk antwortet nicht mehr. Ist es noch eingesteckt?",
                errno.ENXIO: "Das Laufwerk ist nicht mehr erreichbar.",
            }.get(exc.errno, f"Fehler beim Zugriff: {exc.strerror or exc}")
        except Exception as exc:  # noqa: BLE001 – jede Panne gehört in die Anzeige
            error = f"Fehler: {exc}"
        finally:
            self.cleanup()
            if awake:
                awake.terminate()
                awake.wait()
            with self.lock:
                self.error = error
                self.done = error is None and not self.stopped
                self.phase = "idle"

    def write(self, pattern):
        """Schreibt die Testdateien. → Liste (Name, erster Block, Anzahl Blöcke)"""
        meter = Meter(self.write_samples)
        parts, number, limit = [], 0, PART_BLOCKS
        started = time.perf_counter()
        synced = started
        while not self.full and (not self.target or self.written < self.target):
            name = f"test-{len(parts) + 1:05d}.dat"
            fd = self.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            count = 0
            try:
                while count < limit and (not self.target or self.written < self.target):
                    if self.halt.is_set():
                        raise Stopped
                    data = pattern.block(number)
                    if self.rate:
                        # Wie die Kamera: Der Block ist erst da, wenn er aufgenommen wurde
                        early = started + (self.written + BLOCK) / MB / self.rate - time.perf_counter()
                        if early > 0 and self.halt.wait(early):
                            raise Stopped
                    begin = time.perf_counter()
                    try:
                        self.write_block(fd, data)
                        now = time.perf_counter()
                        if (now - synced >= 1) if self.rate else (number + 1) % SYNC_BLOCKS == 0:
                            os.fsync(fd)
                            now = synced = time.perf_counter()
                    except OSError as exc:
                        if exc.errno != errno.ENOSPC or self.target:
                            raise
                        # Karte voll: angefangenen Block verwerfen, Rest bleibt als letzte Datei
                        os.ftruncate(fd, count * BLOCK)
                        self.full = True
                        break
                    number += 1
                    count += 1
                    self.written += BLOCK
                    if self.rate:
                        self.lag = max(self.lag, now - started - self.written / MB / self.rate)
                        meter.add(now - started - meter.clock, BLOCK)
                    else:
                        meter.add(now - begin, BLOCK)
                begin = time.perf_counter()
                os.fsync(fd)
                now = synced = time.perf_counter()
                meter.add(now - started - meter.clock if self.rate else now - begin, 0)
                if SYSTEM == "Linux":
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
            if count:
                parts.append((name, number - count, count))
            else:
                os.remove(os.path.join(self.folder, name))
        meter.flush()
        return parts

    def read(self, pattern, parts):
        meter = Meter(self.read_samples)
        buffer = mmap.mmap(-1, BLOCK)  # an Speicherseiten ausgerichtet, das verlangt Windows
        view = memoryview(buffer)
        for name, first, count in parts:
            try:
                fd = self.open(name, os.O_RDONLY)
            except FileNotFoundError:
                os.stat(self.folder)  # ganze Karte weg? Dann bricht der Test hier ab
                self.checked += count * BLOCK
                self.bad += count * BLOCK
                continue
            with os.fdopen(fd, "rb", buffering=0) as file:
                for i in range(count):
                    if self.halt.is_set():
                        raise Stopped
                    begin = time.perf_counter()
                    try:
                        file.seek(i * BLOCK)
                        done = 0
                        while done < BLOCK:
                            got = file.readinto(view[done:])
                            if not got:
                                break
                            done += got
                    except OSError:
                        os.stat(self.folder)
                        done = 0  # Lesefehler zählt als defekter Block
                    meter.add(time.perf_counter() - begin, BLOCK)
                    self.bad += pattern.bad_bytes(buffer, first + i) if done == BLOCK else BLOCK
                    self.checked += BLOCK
        meter.flush()

    def watch_temperature(self):
        tool = shutil.which("smartctl", path=os.environ.get("PATH", "") + ":/opt/homebrew/sbin:/opt/homebrew/bin:/usr/local/sbin:/usr/local/bin")
        device = smart_device(self.path) if tool else None
        while device and self.phase != "idle":
            self.temperature = read_temperature(tool, device)
            if self.temperature is None:
                return
            time.sleep(5)

    # -- Anzeige

    def snapshot(self):
        with self.lock:
            writes, reads = list(self.write_samples), list(self.read_samples)
            low = lowest(writes)
            sustained = None
            if self.done and writes:
                if self.test == "max":
                    sustained = low
                elif self.test == "cap":
                    sustained = self.rate if self.lag <= MAX_LAG else min(self.rate, low)
            return {
                "run": self.number,
                "phase": self.phase,
                "test": self.test,
                "done": self.done,
                "stopped": self.stopped,
                "verified": self.verified,
                "full": self.full,
                "error": self.error,
                "name": self.name,
                "target": self.target,
                "rate": self.rate,
                "written": self.written,
                "checked": self.checked,
                "bad": self.bad,
                "lag": max(0.0, self.lag),
                "held": self.lag <= MAX_LAG,
                "fill": self.fill,
                "direct": self.direct,
                "temperature": self.temperature,
                "sustained": sustained,
                "write": {"low": low, "avg": average(writes), "peak": peak(writes), "seconds": sum(s[1] for s in writes), "plot": plot(writes)},
                "read": {"low": lowest(reads), "avg": average(reads), "peak": peak(reads), "seconds": sum(s[1] for s in reads), "plot": plot(reads)},
            }


# ---------------------------------------------------------------- Server

INDEX_HTML = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Storage Benchmark Pro</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='100 100 824 824'%3E%3Cdefs%3E%3CclipPath id='c'%3E%3Cpath d='M312 196H610a40 40 0 0 1 28.300 11.700L740.300 309.700A40 40 0 0 1 752 338V788a40 40 0 0 1-40 40H312a40 40 0 0 1-40-40V236a40 40 0 0 1 40-40Z'/%3E%3C/clipPath%3E%3C/defs%3E%3Crect x='100' y='100' width='824' height='824' rx='186' fill='%23303236'/%3E%3Crect x='104' y='104' width='816' height='816' rx='182' fill='none' stroke='%23fff' stroke-opacity='.16' stroke-width='8'/%3E%3Cg transform='translate(512 512) scale(1.15) translate(-512 -512)'%3E%3Cpath d='M312 196H610a40 40 0 0 1 28.300 11.700L740.300 309.700A40 40 0 0 1 752 338V788a40 40 0 0 1-40 40H312a40 40 0 0 1-40-40V236a40 40 0 0 1 40-40Z' fill='%23fff'/%3E%3Cg clip-path='url(%23c)' fill='%231f2124'%3E%3Cpath d='M340 186h76l-76 136h-76Z'/%3E%3Cpath d='M492 186h76l-76 136h-76Z'/%3E%3Cpath d='M644 186h76l-76 136h-76Z'/%3E%3Cpath d='M796 186h76l-76 136h-76Z'/%3E%3Crect x='272' y='320' width='480' height='24'/%3E%3C/g%3E%3Cpath d='M357.9 720.1A164 164 0 1 1 666.1 720.1' fill='none' stroke='%23d4d6da' stroke-width='68' stroke-linecap='round'/%3E%3Cpath d='M357.9 720.1A164 164 0 0 1 613.0 534.8' fill='none' stroke='%23e5322d' stroke-width='68' stroke-linecap='round'/%3E%3Cpath d='M512 664L582.2 574.2' stroke='%231f2124' stroke-width='42' stroke-linecap='round'/%3E%3Ccircle cx='512' cy='664' r='46' fill='%231f2124'/%3E%3C/g%3E%3C/svg%3E">
<style>
  :root { color-scheme: light dark; --bg:#f4f4f2; --surface:#fff; --sunk:#fafaf9; --ink:#131313; --muted:#5f5f5f; --line:rgba(17,17,17,.14); --accent:#24508f; --soft:rgba(36,80,143,.08); --r:10px; --pad:clamp(1rem,2.4vw,1.6rem); }
  @media (prefers-color-scheme: dark) { :root { --bg:#0c0c0c; --surface:#141414; --sunk:#1a1a19; --ink:#f4f4f0; --muted:#a9a9a3; --line:rgba(255,255,255,.16); --accent:#8db4ec; --soft:rgba(141,180,236,.12); } }
  * { box-sizing:border-box; }
  [hidden] { display:none !important; }
  body { margin:0; padding:clamp(.75rem,3vw,2rem); background:var(--bg); color:var(--ink); font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif; }
  button,input { font:inherit; color:inherit; }
  h1,h2,p,dl,dd,ul,fieldset { margin:0; padding:0; border:0; }
  ul { list-style:none; }
  svg.i { width:1em; height:1em; flex:none; fill:none; stroke:currentColor; stroke-width:2; stroke-linecap:round; stroke-linejoin:round; }
  .app { max-width:1080px; margin:0 auto; border:1px solid var(--line); border-radius:16px; background:var(--surface); overflow:clip; }
  header { display:flex; align-items:center; justify-content:space-between; gap:1rem; padding:1rem var(--pad); border-bottom:1px solid var(--line); }
  h1 { font-size:1rem; font-weight:600; line-height:1.3; }
  small,.hint { color:var(--muted); font-size:.8rem; line-height:1.4; }
  .cols { display:grid; grid-template-columns:minmax(0,1fr); }
  .col { display:flex; flex-direction:column; gap:1.5rem; min-width:0; padding:var(--pad); }
  .col + .col { border-top:1px solid var(--line); background:var(--sunk); }
  @media (min-width:860px) { .cols { grid-template-columns:minmax(0,1fr) minmax(0,1.1fr); } .col + .col { border-top:0; border-left:1px solid var(--line); } }
  .panel { padding:var(--pad); border-top:1px solid var(--line); }
  .head { display:flex; align-items:center; justify-content:space-between; gap:1rem; min-height:2.25rem; margin-bottom:.6rem; }
  h2,.label { font-size:.9rem; font-weight:600; line-height:1.3; margin-bottom:.6rem; }
  .eyebrow { color:var(--muted); font-size:.75rem; font-weight:600; letter-spacing:.06em; text-transform:uppercase; }
  fieldset { min-width:0; } fieldset[disabled] { opacity:.5; }
  .sub + .sub { margin-top:1rem; }
  .tiles { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:.5rem; }
  .chips { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:.4rem; }
  .chips.c4 { grid-template-columns:repeat(4,minmax(0,1fr)); }
  .opt { position:relative; display:block; min-width:0; cursor:pointer; }
  .opt input { position:absolute; opacity:0; width:1px; height:1px; }
  .opt span { display:flex; flex-direction:column; justify-content:center; height:100%; min-height:3.8rem; padding:.55rem .8rem; border:1px solid var(--line); border-radius:var(--r); font-size:.9rem; line-height:1.3; overflow-wrap:anywhere; }
  .opt strong { font-weight:600; } .opt small { font-size:.76rem; margin-top:.1rem; }
  .chips .opt span { min-height:2.75rem; padding:0 .3rem; align-items:center; font-weight:600; white-space:nowrap; font-size:.85rem; }
  .opt:hover span { border-color:var(--muted); }
  .opt input:checked + span { border-color:var(--accent); background:var(--soft); box-shadow:inset 0 0 0 1px var(--accent); }
  :focus-visible, .opt input:focus-visible + span { outline:2px solid var(--accent); outline-offset:2px; }
  .field { display:flex; align-items:center; height:2.75rem; padding:0 .85rem; border:1px solid var(--line); border-radius:var(--r); background:var(--surface); }
  .field:focus-within { border-color:var(--accent); box-shadow:0 0 0 3px var(--soft); }
  .field[data-bad] { border-color:#c2410c; }
  .field input { flex:1; min-width:0; height:100%; padding:0; border:0; background:none; outline:none; font-weight:600; }
  .field span { color:var(--muted); font-size:.9rem; margin-left:.4rem; }
  .sub .hint { margin-top:.4rem; }
  .btn { display:inline-flex; align-items:center; justify-content:center; gap:.5rem; height:2.75rem; padding:0 1.1rem; border:1px solid var(--ink); border-radius:var(--r); background:var(--ink); color:var(--surface); font-size:.9rem; font-weight:600; cursor:pointer; white-space:nowrap; }
  .btn.ghost { background:none; color:var(--ink); } .btn.wide { width:100%; margin-top:.5rem; border-color:var(--line); }
  .btn:hover { opacity:.85; } button[disabled],.btn[disabled]:hover { opacity:.4; cursor:default; }
  .icon { display:grid; place-items:center; width:2.25rem; height:2.25rem; flex:none; border:1px solid var(--line); border-radius:50%; background:none; cursor:pointer; }
  .icon:hover:not([disabled]) { border-color:var(--accent); color:var(--accent); }
  .row { display:flex; gap:.5rem; } .status { min-height:3.6rem; font-weight:600; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; } .status small { display:block; font-weight:500; }
  .bar { height:4px; margin:.9rem 0; border-radius:2px; background:var(--line); overflow:hidden; } .bar i { display:block; height:100%; width:0; background:var(--accent); }
  .stats { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); margin-top:.6rem; border:solid var(--line); border-width:1px 0; }
  .stats div { padding:.85rem .6rem .85rem 0; min-width:0; } .stats div + div { padding-left:.8rem; border-left:1px solid var(--line); }
  dt { color:var(--muted); font-size:.75rem; } dd { font-weight:600; font-variant-numeric:tabular-nums; white-space:nowrap; }
  .stats dd { font-size:clamp(1.05rem,2.4vw,1.35rem); font-weight:700; }
  .kv div { display:flex; justify-content:space-between; gap:1rem; padding:.4rem 0; border-bottom:1px solid var(--line); font-size:.85rem; } .kv div:last-child { border:0; } .kv dt { font-size:inherit; }
  .classes { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:.5rem; margin-top:.6rem; }
  .classes li { display:flex; align-items:center; gap:.45rem; min-height:2.6rem; padding:0 .6rem; border:1px solid var(--line); border-radius:var(--r); font-size:.8rem; font-weight:600; white-space:nowrap; }
  .classes svg { color:var(--muted); } .classes .ok { border-color:var(--accent); } .classes .ok svg { color:var(--accent); } .classes .no { color:var(--muted); }
  .note { display:flex; gap:.6rem; min-height:3.8rem; color:var(--muted); font-size:.8rem; } .note svg { margin-top:.2rem; color:var(--accent); }
  .chart { position:relative; height:220px; } .chart svg { display:block; } .chart text { fill:var(--muted); font-size:11.5px; font-variant-numeric:tabular-nums; }
  .empty { display:grid; place-items:center; height:100%; border:1px dashed var(--line); border-radius:var(--r); color:var(--muted); font-size:.85rem; }
  .tip { position:absolute; top:0; padding:.25rem .55rem; border:1px solid var(--line); border-radius:6px; background:var(--surface); font-size:.78rem; white-space:nowrap; pointer-events:none; }
  .scroll { overflow-x:auto; } table { width:100%; border-collapse:collapse; font-size:.85rem; font-variant-numeric:tabular-nums; }
  th,td { padding:.5rem; border-bottom:1px solid var(--line); text-align:right; white-space:nowrap; } th { color:var(--muted); font-size:.72rem; letter-spacing:.04em; text-transform:uppercase; } th:first-child,td:first-child { padding-left:0; text-align:left; } th:last-child,td:last-child { padding-right:0; } tbody tr:last-child td { border:0; }
  .sr { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); }
  .window { padding:0; cursor:default; -webkit-user-select:none; user-select:none; } .window .app { max-width:none; min-height:100vh; border:0; border-radius:0; } .window header { display:none; }
  @media (max-width:520px) { .chips { gap:.3rem; } .chips .opt span { font-size:.78rem; padding:0 .1rem; } .classes,.chips.c4 { grid-template-columns:repeat(2,minmax(0,1fr)); } .stats { grid-template-columns:repeat(2,minmax(0,1fr)); } .stats div:nth-child(3) { grid-column:1/-1; padding-left:0; border-left:0; border-top:1px solid var(--line); } .row { flex-wrap:wrap; } }
</style>
</head>
<body class="__MODE__">
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <symbol id="i-play" viewBox="0 0 24 24"><path d="M7 4l13 8-13 8z" fill="currentColor"/></symbol>
  <symbol id="i-stop" viewBox="0 0 24 24"><rect x="5" y="5" width="14" height="14" rx="1.5" fill="currentColor"/></symbol>
  <symbol id="i-folder" viewBox="0 0 24 24"><path d="M3 6a1 1 0 011-1h5l2 2h9a1 1 0 011 1v10a1 1 0 01-1 1H4a1 1 0 01-1-1z"/></symbol>
  <symbol id="i-refresh" viewBox="0 0 24 24"><path d="M20 11a8 8 0 10-2.3 6.3M20 4v7h-7"/></symbol>
  <symbol id="i-power" viewBox="0 0 24 24"><path d="M12 3v9M6.3 6.8a8 8 0 1011.4 0"/></symbol>
  <symbol id="i-save" viewBox="0 0 24 24"><path d="M12 4v11M7 10l5 5 5-5M4 20h16"/></symbol>
  <symbol id="i-trash" viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></symbol>
  <symbol id="i-info" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.01"/></symbol>
  <symbol id="i-yes" viewBox="0 0 24 24"><path d="M5 12l5 5 9-10"/></symbol>
  <symbol id="i-no" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></symbol>
  <symbol id="i-open" viewBox="0 0 24 24"><path d="M6 12h12"/></symbol>
</svg>
<main class="app">
  <header>
    <div><h1>Storage Benchmark Pro</h1><small>Speichertest für Foto- und Videoprofis</small></div>
    <button class="icon" id="quit" title="Programm beenden" aria-label="Programm beenden"><svg class="i"><use href="#i-power"/></svg></button>
  </header>
  <div class="cols">
    <div class="col">
      <fieldset data-lock><h2>Test</h2><div class="tiles" id="tests"></div></fieldset>
      <fieldset data-lock><h2>Umfang</h2>
        <div class="sub" data-for="real"><div class="tiles" id="scope"></div></div>
        <div class="sub" data-for="cap"><p class="label">Tempo der Aufnahme</p><div class="chips c4" id="rates"></div></div>
        <div class="sub" data-for="cap"><label class="label" for="rate" style="display:block">Eigenes Tempo</label><div class="field"><input id="rate" inputmode="decimal" autocomplete="off"><span>MB/s</span></div><p class="hint">Mbit/s durch 8 ergibt MB/s. 600 Mbit/s sind also 75 MB/s.</p></div>
        <div class="sub" data-for="cap"><p class="label">Dauer</p><div class="chips" id="minutes"></div></div>
        <div class="sub" data-for="amount"><p class="label">Testmenge</p><div class="chips" id="amounts"></div></div>
        <div class="sub" data-for="amount"><label class="label" for="gb" style="display:block">Eigene Menge</label><div class="field"><input id="gb" inputmode="decimal" autocomplete="off"><span>GB</span></div></div>
      </fieldset>
      <fieldset data-lock>
        <div class="head" style="margin:0"><h2 style="margin:0">Laufwerk</h2><button class="icon" id="refresh" title="Laufwerke neu suchen" aria-label="Laufwerke neu suchen"><svg class="i"><use href="#i-refresh"/></svg></button></div>
        <div class="tiles" id="drives" style="margin-top:.6rem"></div>
        <p class="hint" id="nodrive" hidden style="margin-top:.6rem">Kein externes Laufwerk gefunden. Steck die Karte ein und suche neu.</p>
        <button class="btn ghost wide" id="pick"><svg class="i"><use href="#i-folder"/></svg>Anderen Ordner wählen</button>
        <p class="hint" style="margin-top:.9rem">Sichere die Karte vor dem Test. Eigene Dateien werden nicht gelöscht, aber auf gefälschten Karten kann jedes Schreiben alte Daten zerstören.</p>
      </fieldset>
    </div>
    <div class="col">
      <div><p class="status" id="status" role="status"></p><div class="bar" role="progressbar" aria-label="Fortschritt" aria-valuemin="0" aria-valuemax="100"><i></i></div>
        <div class="row"><button class="btn" id="start"><svg class="i"><use href="#i-play"/></svg>Test starten</button><button class="btn ghost" id="stop"><svg class="i"><use href="#i-stop"/></svg>Abbrechen</button></div></div>
      <div><p class="eyebrow">Ergebnis</p><dl class="stats" id="stats"></dl></div>
      <dl class="kv" id="kv"></dl>
      <div><p class="eyebrow">Reicht das Tempo für</p><ul class="classes" id="classes"></ul></div>
      <p class="note"><svg class="i"><use href="#i-info"/></svg><span id="note"></span></p>
    </div>
  </div>
  <section class="panel"><div class="head"><p class="eyebrow" id="charttitle"></p><button class="icon" id="csv" title="Messwerte als CSV laden" aria-label="Messwerte als CSV laden"><svg class="i"><use href="#i-save"/></svg></button></div><div class="chart" id="chart"></div></section>
  <section class="panel"><div class="head"><p class="eyebrow">Deine Messungen</p><button class="icon" id="clear" title="Alle Messungen löschen" aria-label="Alle Messungen löschen"><svg class="i"><use href="#i-trash"/></svg></button></div><p class="hint" id="nolog">Noch keine Messung.</p><div class="scroll" id="log"><table><thead><tr><th>Laufwerk</th><th>Test</th><th>Ergebnis</th><th>Menge</th><th>Datum</th></tr></thead><tbody></tbody></table></div></section>
</main>
<script>
const TOKEN = "__TOKEN__", WINDOW = document.body.classList.contains("window");
const $ = (s) => document.querySelector(s);
const TESTS = { max: ["Dauertempo", "Wie schnell schreibt sie auf Dauer?"], cap: ["Aufnahme", "Hält sie die Datenrate der Kamera?"], read: ["Lesetempo", "Wie schnell kopierst du Dateien?"], real: ["Echtheit", "Hat sie wirklich so viel Platz?"] };
const CLASSES = [["V10", 10], ["V30", 30], ["V60", 60], ["V90", 90], ["VPG 200", 200], ["VPG 400", 400], ["VPG 800", 800], ["VPG 1600", 1600]];
const NB = "\u00a0";
const fmt = (n, d = 1) => { let s = n.toFixed(d); if (s.includes(".")) s = s.replace(/\.?0+$/, ""); const [a, b] = s.split("."); return a.replace(/\B(?=(\d{3})+$)/g, "'") + (b ? "." + b : ""); };
const mbs = (v) => (v == null ? "–" : fmt(v, v < 100 ? 1 : 0) + NB + "MB/s");
const size = (b) => (b > 0 && b < 1e6 ? fmt(b / 1e3, 0) + NB + "KB" : b > 0 && b < 1e8 ? fmt(b / 1e6, 0) + NB + "MB" : b < 1e12 ? fmt(b / 1e9, b < 1e11 ? 1 : 0) + NB + "GB" : fmt(b / 1e12, 1) + NB + "TB");
const time = (s) => { s = Math.round(s); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return h ? `${h}${NB}h ${m}${NB}min` : m ? `${m}${NB}min ${s % 60}${NB}s` : `${s}${NB}s`; };
const num = (v) => { const s = v.trim().replace(/['’\s]/g, "").replace(",", "."); return /^\d+(\.\d+)?$/.test(s) ? parseFloat(s) : NaN; };
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const icon = (id) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"); s.setAttribute("class", "i"); s.setAttribute("aria-hidden", "true"); const u = document.createElementNS(s.namespaceURI, "use"); u.setAttribute("href", "#i-" + id); s.append(u); return s; };
const store = { get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } }, set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} } };
const form = { test: "max", scope: "all", rate: 90, minutes: 5, gb: 10, path: "", ...store.get("sbp-form", {}) };
let list = [], data = null, shown = null, message = "", gone = false;

const options = (box, name, items, get, set) => { box.setAttribute("role", "radiogroup"); box.replaceChildren(...items.map(([value, title, sub]) => { const l = el("label", "opt"), i = el("input"), s = el("span"); i.type = "radio"; i.name = name; i.value = value; i.checked = String(get()) === String(value); i.onchange = () => { set(value); sync(); }; s.append(el("strong", null, title)); if (sub) s.append(el("small", null, sub)); l.append(i, s); return l; })); };
const mark = (name, v) => document.querySelectorAll(`input[name="${name}"]`).forEach((i) => (i.checked = i.value === String(v)));
const post = async (url, body = {}) => { const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-Token": TOKEN }, body: JSON.stringify(body) }); const d = await r.json(); if (!d.ok) throw new Error(d.error || "Unbekannter Fehler"); return d; };

const whole = () => form.test === "real" && form.scope === "all";
const valid = () => form.path && (whole() || (form.test === "cap" ? form.rate >= 1 && form.rate <= 10000 : form.gb >= 0.1 && form.gb <= 8000));
const busy = () => data && data.phase !== "idle";
function sync() {
  const show = { real: form.test === "real", cap: form.test === "cap", amount: form.test !== "cap" && !whole() };
  document.querySelectorAll("[data-for]").forEach((x) => (x.hidden = !show[x.dataset.for]));
  mark("rate", form.rate); mark("gb", form.gb); mark("path", form.path);
  document.querySelectorAll("[data-lock]").forEach((x) => (x.disabled = busy() || gone));
  $("#start").disabled = busy() || gone || !valid();
  $("#stop").disabled = !busy() || gone;
  store.set("sbp-form", form);
  render();
}
const field = (id) => { const i = $("#" + id); i.value = fmt(form[id], 1); i.oninput = () => { form[id] = num(i.value); i.parentNode.toggleAttribute("data-bad", !(form[id] > 0)); sync(); }; return (v) => { form[id] = v; i.value = fmt(v, 1); i.parentNode.removeAttribute("data-bad"); }; };

async function loadDrives() {
  try { list = (await (await fetch("/api/drives")).json()).drives; } catch { return; }
  if (form.path && !list.some((d) => d.path === form.path)) { if (form.custom && form.custom.path === form.path) list.push(form.custom); else form.path = ""; }
  options($("#drives"), "path", list.map((d) => [d.path, d.name, d.total ? `${size(d.free)} frei von ${size(d.total)}` : d.path]), () => form.path, (v) => { form.path = v; message = ""; });
  $("#nodrive").hidden = list.length > 0;
  sync();
}

function verdict(d) {
  if (!d.done && !(d.stopped && d.test === "cap" && !d.held)) return null;
  if (d.test === "cap") return d.held ? "Hält" : "Zu langsam";
  if (d.test === "real") return d.bad ? "Fehler" : "In Ordnung";
  return null;
}
function note(d) {
  const n = [];
  if (d.stopped) n.push("Der Test wurde abgebrochen. Die Werte gelten nur für den gemessenen Teil.");
  if (d.done && d.test === "cap") n.push(d.held ? "Die Karte hielt das Tempo über die ganze Dauer. Der Rückstand blieb unter einer Sekunde Aufnahme." : "Die Karte kam mehr als eine Sekunde in Rückstand. Eine Kamera würde die Aufnahme vermutlich stoppen.");
  if (d.done && d.test === "real") n.push(d.bad ? "Ein Teil der Daten kam falsch zurück. Die Karte ist gefälscht oder defekt. Benutze sie nicht mehr." : d.full ? "Alle geschriebenen Daten kamen unverändert zurück. Bereits belegter Platz wurde nicht geprüft." : "Kein Fehler auf dem geprüften Teil. Für einen Beweis brauchst du den Test der ganzen Karte.");
  if (d.done && !d.direct && d.verified) n.push("Auf diesem System kann das Lesen aus dem Arbeitsspeicher stammen.");
  if (d.done && d.test === "max" && d.write.seconds < 30) n.push("Der Test war kurz. Miss mindestens 30 Sekunden, damit der Zwischenspeicher des Laufwerks voll wird.");
  if (d.name && d.fill > 0.9) n.push(`Das Laufwerk war zu ${Math.floor(d.fill * 100)} % voll. Volle SSDs schreiben oft viel langsamer.`);
  return n.join(" ") || "Der Test misst Karte, Kartenleser und Kabel zusammen. Das langsamste Teil bestimmt das Ergebnis.";
}
function statusText(d) {
  if (gone) return [WINDOW ? "Das Programm wird beendet." : "Das Programm ist beendet. Du kannst diesen Tab schliessen."];
  if (message) return [message];
  if (d.phase === "write" && !d.written) return ["Test wird vorbereitet …"];
  if (d.phase !== "idle") {
    const w = d.phase === "write", done = w ? d.written : d.checked, total = w ? d.target : d.written, avg = d[d.phase].avg;
    const left = total && avg ? `noch etwa ${time(Math.max(0, total - done) / 1e6 / avg)}` : "";
    return [w ? (total ? `Schreibt ${size(done)} von ${size(total)}` : `Schreibt, bis die Karte voll ist: ${size(done)}`) : `Liest und vergleicht ${size(done)} von ${size(total)}`, `${d.name}${left ? ", " + left : ""}`];
  }
  if (d.error) return [d.error, "Die Testdateien sind gelöscht, sofern das Laufwerk erreichbar ist."];
  if (current(d) && (d.done || d.stopped)) return [d.stopped ? "Abgebrochen. Die Testdateien sind gelöscht." : "Fertig. Die Testdateien sind gelöscht.", d.name];
  return [form.path ? "Bereit." : "Wähle ein Laufwerk und starte den Test."];
}
/** Kennzahlen nur zeigen, solange der gewählte Test zum letzten Lauf passt */
const current = (d) => d.name && (d.phase !== "idle" || d.test === form.test);

function render() {
  if (!data) return;
  const d = current(data) ? data : { ...data, test: form.test, name: "", phase: "idle", done: false, stopped: false, verified: false, sustained: null, written: 0, checked: 0, bad: 0, temperature: null, write: { plot: [] }, read: { plot: [] } };
  const [text, extra] = statusText(data);
  $("#status").replaceChildren(text, ...(extra ? [el("small", null, extra)] : []));
  const share = d.phase === "write" ? (d.target ? d.written / d.target : 0) : d.phase === "read" ? d.checked / d.written : d.done ? 1 : 0;
  $(".bar i").style.width = Math.min(100, share * 100) + "%"; $(".bar").setAttribute("aria-valuenow", Math.round(share * 100));
  const w = d.write, r = d.read, has = w.plot.length > 0;
  const stats = { max: [["Dauertempo", mbs(w.low)], ["Durchschnitt", mbs(w.avg)], ["Spitze", mbs(w.peak)]], cap: [["Urteil", verdict(d) || "–"], ["Dauertempo", mbs(w.low)], ["Grösster Rückstand", has ? d.lag.toFixed(1) + NB + "s" : "–"]], read: [["Lesen", mbs(r.avg)], ["Tiefster Wert", mbs(r.low)], ["Schreiben", mbs(w.avg)]], real: [["Urteil", verdict(d) || "–"], ["Geprüft", d.checked ? size(d.checked) : "–"], ["Fehlerhaft", d.checked ? size(d.bad) : "–"]] }[d.test];
  const pairs = (box, rows) => box.replaceChildren(...rows.map(([k, v]) => { const x = el("div"); x.append(el("dt", null, k), el("dd", null, v)); return x; }));
  pairs($("#stats"), stats);
  pairs($("#kv"), [["Geschrieben", has ? size(d.written) : "–"], ["Messdauer", has ? time((w.seconds || 0) + (r.seconds || 0)) : "–"], ["RAW-Fotos zu 50 MB pro Sekunde", d.test === "max" && d.sustained != null ? fmt(d.sustained / 50) : "–"], ...(d.temperature != null ? [["Temperatur", d.temperature + NB + "°C"]] : [])]);
  $("#classes").replaceChildren(...CLASSES.map(([name, v]) => { const known = d.sustained != null, ok = known && d.sustained >= v, li = el("li", known ? (ok ? "ok" : "no") : ""); li.append(icon(known ? (ok ? "yes" : "no") : "open"), name, el("span", "sr", known ? (ok ? "reicht" : "reicht nicht") : "noch nicht gemessen")); return li; }));
  $("#note").textContent = note(d);
  $("#csv").disabled = !has || d.phase !== "idle";
  draw(d);
}

let plotted = null;
function draw(d) {
  const reading = d.read.plot.length > 0, pts = reading ? d.read.plot : d.write.plot, box = $("#chart"), W = box.clientWidth, H = 220;
  $("#charttitle").textContent = reading ? "Lesetempo in MB/s" : "Schreibtempo in MB/s";
  const key = JSON.stringify([W, reading, pts.length, pts.at(-1), d.name, d.test]); if (key === plotted) return; plotted = key;
  if (!pts.length) { box.replaceChildren(el("div", "empty", "Hier erscheint der Verlauf, sobald der Test läuft.")); return; }
  const P = { l: 46, r: 14, t: 12, b: 26 }, target = d.test === "cap" ? d.rate : 0, max = Math.max(target, ...pts.map((p) => p[1])) * 1.03 || 1;
  const p10 = 10 ** Math.floor(Math.log10(max / 4)), step = [1, 2, 2.5, 5, 10].map((k) => k * p10).find((k) => k >= max / 4), top = Math.ceil(max / step) * step, end = Math.max(1, pts.at(-1)[0]);
  const x = (t) => P.l + (t / end) * (W - P.l - P.r), y = (v) => H - P.b - (v / top) * (H - P.t - P.b);
  const node = (tag, a, text) => { const n = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const k in a) n.setAttribute(k, a[k]); if (text != null) n.textContent = text; return n; };
  const s = node("svg", { width: W, height: H, role: "img", "aria-label": $("#charttitle").textContent });
  for (let v = 0; v <= top + step / 2; v += step) s.append(node("line", { x1: P.l, x2: W - P.r, y1: y(v), y2: y(v), stroke: "var(--line)" }), node("text", { x: P.l - 8, y: y(v) + 4, "text-anchor": "end" }, fmt(v, step < 1 ? 1 : 0)));
  const ts = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400].find((k) => end / k <= 6) || 28800;
  for (let k = 0; k <= end; k += ts) { const last = x(k) > W - P.r - 28; s.append(node("text", { x: last ? W - P.r : x(k), y: H - 6, "text-anchor": last ? "end" : k ? "middle" : "start" }, !k ? "0" : k < 60 ? `${k} s` : k < 3600 ? `${fmt(k / 60)} min` : `${fmt(k / 3600)} h`)); }
  if (target) s.append(node("line", { x1: P.l, x2: W - P.r, y1: y(target), y2: y(target), stroke: "var(--ink)", "stroke-width": 1.5, "stroke-dasharray": "5 5" }), node("text", { x: W - P.r, y: y(target) + 16, "text-anchor": "end" }, "Aufnahme " + mbs(target)));
  s.append(pts.length > 1 ? node("path", { d: pts.map((p, i) => (i ? "L" : "M") + x(p[0]).toFixed(1) + " " + y(p[1]).toFixed(1)).join(""), fill: "none", stroke: "var(--accent)", "stroke-width": 2, "stroke-linejoin": "round" }) : node("circle", { cx: x(pts[0][0]), cy: y(pts[0][1]), r: 4, fill: "var(--accent)" }));
  const hair = node("line", { y1: P.t, y2: H - P.b, stroke: "var(--muted)", visibility: "hidden" }), dot = node("circle", { r: 4.5, fill: "var(--accent)", stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" }), tip = el("div", "tip"); tip.hidden = true;
  s.append(hair, dot); box.replaceChildren(s, tip);
  s.onpointermove = (e) => { const px = e.clientX - box.getBoundingClientRect().left, p = pts.reduce((a, b) => (Math.abs(x(b[0]) - px) < Math.abs(x(a[0]) - px) ? b : a)), cx = x(p[0]); hair.setAttribute("x1", cx); hair.setAttribute("x2", cx); dot.setAttribute("cx", cx); dot.setAttribute("cy", y(p[1])); hair.setAttribute("visibility", "visible"); dot.setAttribute("visibility", "visible"); tip.hidden = false; tip.textContent = `${mbs(p[1])} nach ${time(p[0])}`; tip.style.left = Math.min(Math.max(cx - tip.offsetWidth / 2, 0), W - tip.offsetWidth) + "px"; };
  s.onpointerleave = () => { hair.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true; };
}

function drawLog() {
  const log = store.get("sbp-log", []);
  $("#log").hidden = !log.length; $("#nolog").hidden = log.length > 0; $("#clear").disabled = !log.length;
  $("#log tbody").replaceChildren(...log.map((r) => { const tr = el("tr"); r.forEach((c) => tr.append(el("td", null, c))); return tr; }));
}
function remember(d) {
  const v = verdict(d), result = d.test === "max" ? mbs(d.write.low) : d.test === "read" ? mbs(d.read.avg) : d.test === "cap" ? `${mbs(d.rate)}: ${v}` : d.bad ? `${v}: ${size(d.bad)}` : v;
  const n = new Date(), p = (x) => String(x).padStart(2, "0");
  store.set("sbp-log", [[d.name, TESTS[d.test][0], result, size(d.test === "real" ? d.checked : d.written), `${p(n.getDate())}.${p(n.getMonth() + 1)}.${n.getFullYear()}`], ...store.get("sbp-log", [])].slice(0, 100)); drawLog();
}

$("#start").onclick = async () => { message = ""; try { await post("/api/start", { path: form.path, test: form.test, sizeGb: form.gb, whole: whole(), rate: form.rate, minutes: form.minutes }); } catch (e) { message = e.message; } render(); };
$("#stop").onclick = () => post("/api/stop").catch(() => {});
$("#refresh").onclick = loadDrives;
$("#pick").onclick = async () => { try { const d = await post("/api/pick"); if (d.drive) { form.custom = d.drive; form.path = d.drive.path; message = ""; await loadDrives(); } } catch (e) { message = e.message; render(); } };
$("#quit").onclick = async () => { if (busy() && !confirm("Es läuft ein Test. Trotzdem beenden?")) return; await post("/api/quit").catch(() => {}); gone = true; events.close(); sync(); };
$("#clear").onclick = () => { store.set("sbp-log", []); drawLog(); };
$("#csv").onclick = () => { const rows = ["phase,seconds,mb_per_s"]; for (const k of ["write", "read"]) data[k].plot.forEach((p) => rows.push([k, ...p].join(","))); const text = rows.join("\n") + "\n", name = `${data.name.replace(/[^\w-]+/g, "-")}-${data.test}.csv`; if (WINDOW) { post("/api/save", { name, text }).catch((e) => { message = e.message; render(); }); return; } const a = el("a"); a.href = URL.createObjectURL(new Blob([text], { type: "text/csv" })); a.download = name; a.click(); };
addEventListener("resize", () => render());

const setRate = field("rate"), setGb = field("gb");
options($("#tests"), "test", Object.entries(TESTS).map(([k, v]) => [k, ...v]), () => form.test, (v) => { form.test = v; message = ""; });
options($("#scope"), "scope", [["all", "Ganze Karte", "Füllt den freien Platz"], ["part", "Nur ein Teil", "Schneller, aber kein Beweis"]], () => form.scope, (v) => (form.scope = v));
options($("#rates"), "rate", CLASSES.map(([n, v]) => [v, n]), () => form.rate, setRate);
options($("#minutes"), "minutes", [1, 2, 5, 10, 30].map((v) => [v, v + " min"]), () => form.minutes, (v) => (form.minutes = v));
options($("#amounts"), "gb", [5, 10, 25, 50, 100].map((v) => [v, v + " GB"]), () => form.gb, setGb);
drawLog(); loadDrives();
const events = new EventSource("/events");
events.onmessage = (e) => { const was = data && data.phase; data = JSON.parse(e.data); gone = false; const run = TOKEN + data.run; if (data.done && store.get("sbp-last") !== run) { store.set("sbp-last", run); remember(data); } if (was !== data.phase) { sync(); if (was) loadDrives(); } else render(); };
events.onerror = () => { gone = true; sync(); };
</script>
</body>
</html>
"""

APP = Benchmark()
TOKEN = secrets.token_urlsafe(24)
IDLE_EXIT = 20  # Sekunden ohne offenen Tab, dann beendet sich das Programm
VIEW = None  # eigenes Fenster, sonst läuft die Bedienung im Browser


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def allowed(self):
        """Nur die eigene Seite darf zugreifen, keine fremde Website im selben Browser"""
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        path = urlparse(self.path).path
        if not self.allowed():
            self.send_error(HTTPStatus.FORBIDDEN)
        elif path == "/":
            self.reply(INDEX_HTML.replace("__TOKEN__", TOKEN).replace("__MODE__", "window" if VIEW else "").encode(), "text/html; charset=utf-8")
        elif path == "/events":
            self.stream()
        elif path == "/api/drives":
            self.json({"drives": drives()})
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        path = urlparse(self.path).path
        if not self.allowed() or not secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN):
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if path == "/api/start":
                APP.start(
                    str(body.get("path") or ""),
                    body.get("test"),
                    float(body.get("sizeGb") or 0),
                    body.get("whole"),
                    float(body.get("rate") or 0),
                    float(body.get("minutes") or 0),
                )
                self.json({"ok": True})
            elif path == "/api/stop":
                APP.stop()
                self.json({"ok": True})
            elif path == "/api/pick":
                chosen = pick_directory()
                name = os.path.basename(chosen.rstrip("/\\")) or chosen
                self.json({"ok": True, "drive": {"name": name, "path": chosen, **usage(chosen)} if chosen else None})
            elif path == "/api/save":
                save_text(str(body.get("name") or "messung.csv"), str(body.get("text") or ""))
                self.json({"ok": True})
            elif path == "/api/quit":
                self.json({"ok": True})
                self.server.quit()
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except Exception as exc:  # noqa: BLE001 – Fehler gehen als Text an die Seite
            self.json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def reply(self, body, kind, status=HTTPStatus.OK):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def json(self, data, status=HTTPStatus.OK):
        self.reply(json.dumps(data).encode(), "application/json", status)

    def stream(self):
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.server.viewers(1)
        last, sent = None, 0.0
        try:
            while not self.server.closing.is_set():
                data = json.dumps(APP.snapshot())
                # Auch ohne Änderung ab und zu senden, sonst bleibt ein geschlossener Tab unbemerkt
                if data != last or time.monotonic() - sent > 3:
                    self.wfile.write(f"data: {data}\n\n".encode())
                    self.wfile.flush()
                    last, sent = data, time.monotonic()
                self.server.closing.wait(0.4)
        except OSError:
            pass
        finally:
            self.server.viewers(-1)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = SYSTEM != "Windows"  # dort könnten sonst zwei Programme denselben Port belegen

    def __init__(self, address):
        super().__init__(address, Handler)
        self.closing = threading.Event()
        self.count_lock = threading.Lock()
        self.count = 0
        self.empty_since = time.monotonic() + 60  # Zeit für den ersten Aufruf

    def viewers(self, change):
        with self.count_lock:
            self.count += change
            self.empty_since = time.monotonic()

    def quit(self):
        """Laufenden Test anhalten, Testdateien löschen, dann beenden"""

        def close():
            APP.stop()
            while APP.phase != "idle":
                time.sleep(0.1)
            self.closing.set()
            self.shutdown()
            if VIEW:
                VIEW.destroy()

        threading.Thread(target=close, daemon=True).start()

    def service_actions(self):
        if not VIEW and self.count == 0 and APP.phase == "idle" and time.monotonic() - self.empty_since > IDLE_EXIT:
            self.empty_since = float("inf")
            self.quit()


def load_webview():
    """Paket für das eigene Fenster, oder None"""
    try:
        import webview

        if SYSTEM == "Windows":
            from webview.platforms import winforms

            if winforms.renderer != "edgechromium":  # ohne WebView2 bliebe nur der Internet Explorer
                return None
        return webview
    except Exception:  # noqa: BLE001 – dann eben im Browser
        return None


def show_window(webview, url):
    """Zeigt das Fenster, bis es geschlossen wird. → False, wenn hier keines möglich ist"""
    global VIEW
    text = {
        "global.ok": "OK", "global.cancel": "Abbrechen", "global.quit": "Beenden", "global.saveFile": "Messwerte speichern",
        "cocoa.menu.about": "Über", "cocoa.menu.services": "Dienste", "cocoa.menu.view": "Darstellung", "cocoa.menu.edit": "Bearbeiten",
        "cocoa.menu.hide": "Ausblenden:", "cocoa.menu.hideOthers": "Andere ausblenden", "cocoa.menu.showAll": "Alle einblenden", "cocoa.menu.quit": "Beenden:",
        "cocoa.menu.fullscreen": "Vollbild", "cocoa.menu.cut": "Ausschneiden", "cocoa.menu.copy": "Kopieren", "cocoa.menu.paste": "Einsetzen", "cocoa.menu.selectAll": "Alles auswählen",
    }  # fmt: skip

    def closing():
        if APP.phase == "idle":
            return True
        # Erst nachfragen und aufräumen, dann schliesst /api/quit das Fenster
        threading.Thread(target=VIEW.run_js, args=('document.querySelector("#quit").onclick()',), daemon=True).start()
        return False

    try:
        VIEW = webview.create_window("Storage Benchmark Pro", url, width=1120, height=860, min_size=(400, 560))
        VIEW.events.closing += closing
        storage = Path(os.environ["LOCALAPPDATA"], "Storage Benchmark Pro") if SYSTEM == "Windows" else None
        webview.start(localization=text, private_mode=False, storage_path=str(storage) if storage else None)
        return True
    except Exception:  # noqa: BLE001 – etwa Linux ohne GTK und Qt
        VIEW = None
        return False


def main():
    server = None
    for port in range(8000, 8050):
        try:
            server = Server(("127.0.0.1", port))
            break
        except OSError:
            continue
    if server is None:
        sys.exit("Kein freier Port gefunden.")
    url = f"http://127.0.0.1:{server.server_address[1]}"
    webview = load_webview() if not {"--browser", "--no-browser"} & set(sys.argv) else None
    if webview:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        if show_window(webview, url):
            return
        server.shutdown()
        server.empty_since = time.monotonic() + 60
    print(f"Storage Benchmark Pro läuft auf {url}\nZum Beenden den Tab schliessen oder Ctrl+C drücken.", flush=True)
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        APP.stop()
        while APP.phase != "idle":
            time.sleep(0.1)


if __name__ == "__main__":
    main()
