"""the Organizer has only its Organize and Scrapers tabs (checked in a fresh process: a window of its own can't share pictures with the other tests' windows)"""
import os, sys, subprocess, textwrap

SCRIPT = textwrap.dedent('''
    import sys, os, tempfile, tkinter as tk
    os.environ["RTVE_HOME"] = tempfile.mkdtemp()
    for p in ("ui", "core", "tools", "."): sys.path.insert(0, p)
    for p in ("server", "updater", "modules", "GPU", "pipeline", "profile", "media"): sys.path.append(os.path.join("..", p))
    import app_window as W
    root = tk.Tk(); w = W.AppWindow(root); root.update(); root.update()
    def walk(x):
        for c in x.winfo_children():
            yield c
            yield from walk(c)
    print("PAGES", "|".join(w.pages))
    ws = list(walk(root))
    texts = [c.cget("text") for c in ws if "text" in c.keys()]
    sliders = [c for c in ws if c.winfo_class() == "Canvas" and c.winfo_height() == 22]
    print("TEXTS", "|".join(texts))
    print("SLIDERS", len(sliders), all(s.winfo_width() >= 200 and s.winfo_ismapped() for s in sliders))
''')


def test_there_is_no_settings_tab():
    # owner 2026-12-10: "remove settings tab all together and the several at once, it will be smart throttled by the retro tv app"
    app = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "organizer")
    r = subprocess.run([sys.executable, "-I", "-c", SCRIPT], cwd=app, capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    if "no display" in out or "couldn't connect to display" in out: import pytest; pytest.skip("no screen")
    lines = {l.split(" ", 1)[0]: l.split(" ", 1)[1] for l in r.stdout.splitlines() if " " in l}
    assert lines["PAGES"].split("|") == ["Organize", "Scrapers"]
    texts = lines["TEXTS"].split("|")
    for gone in ("Settings", "Several at once", "Decide for this computer", "One at a time", "Theme", "Frame color", "Background color", "Retro TV folder:"):
        assert gone not in texts, gone
