"""Startet die gebaute App, macht einen kleinen Echtheitstest und beendet sie:  python check_app.py PFAD"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

app = subprocess.Popen([sys.argv[1], "--no-browser"])
base = "http://127.0.0.1:8000"
try:
    for _ in range(60):
        try:
            page = urllib.request.urlopen(base, timeout=5).read().decode()
            break
        except OSError:
            time.sleep(0.5)
    else:
        sys.exit("Die App antwortet nicht.")
    token = re.search(r'TOKEN = "([^"]+)"', page).group(1)

    def post(path, body):
        request = urllib.request.Request(base + path, json.dumps(body).encode(), {"X-Token": token})
        return json.load(urllib.request.urlopen(request, timeout=30))

    print("Laufwerke:", json.load(urllib.request.urlopen(base + "/api/drives", timeout=30)))
    with tempfile.TemporaryDirectory() as folder:
        post("/api/start", {"path": folder, "test": "real", "whole": False, "sizeGb": 0.3})
        with urllib.request.urlopen(base + "/events", timeout=60) as events:
            for line in events:
                if line.startswith(b"data"):
                    state = json.loads(line[6:])
                    if state["phase"] == "idle":
                        break
        print({k: state[k] for k in ("done", "error", "verified", "bad", "checked", "direct")}, "Rest:", os.listdir(folder))
        print("Schreiben", state["write"]["avg"], "Lesen", state["read"]["avg"])
        assert state["done"] and state["verified"] and not state["bad"] and not os.listdir(folder)
    post("/api/quit", {})
    print("Beendet mit", app.wait(20))
finally:
    if app.poll() is None:
        app.kill()
