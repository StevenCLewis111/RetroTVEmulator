"""the Settings page shows what it should, and every control has real size on screen (checked in a fresh process:
a window of its own can't share pictures with the other tests' windows)"""
import os, sys, subprocess, textwrap

SCRIPT = textwrap.dedent('''
    import sys, os, tempfile, tkinter as tk
    os.environ["RTVE_HOME"] = tempfile.mkdtemp()
    for p in ("ui", "core", "tools", "."): sys.path.insert(0, p)
    for p in ("server", "updater", "assets", "GPU", "pipeline", "profile", "media"): sys.path.append(os.path.join("..", p))
    import app_window as W
    root = tk.Tk(); w = W.AppWindow(root); w.show_page("Settings"); root.update(); root.update()
    def walk(x):
        for c in x.winfo_children():
            yield c
            yield from walk(c)
    ws = list(walk(w.pages["Settings"]))
    texts = [c.cget("text") for c in ws if "text" in c.keys()]
    sliders = [c for c in ws if c.winfo_class() == "Canvas" and c.winfo_height() == 22]
    print("TEXTS", "|".join(texts))
    print("SLIDERS", len(sliders), all(s.winfo_width() >= 200 and s.winfo_ismapped() for s in sliders))
''')


def test_settings_shows_the_color_sliders_and_the_choices():
    app = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "organizer")
    r = subprocess.run([sys.executable, "-I", "-c", SCRIPT], cwd=app, capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    if "no display" in out or "couldn't connect to display" in out: import pytest; pytest.skip("no screen")
    lines = {l.split(" ", 1)[0]: l.split(" ", 1)[1] for l in r.stdout.splitlines() if " " in l}
    texts = lines["TEXTS"].split("|")
    for t in ("Several at once", "Theme", "Frame color", "Background color", "Decide for this computer"):
        assert t in texts, t
    assert lines["SLIDERS"] == "2 True"                                  # both color sliders are really on screen
    for gone in ("Updates", "Always on top", "Panel strength", "Reset colors", "Speed", "Graphics card", "Save"):
        assert gone not in texts, gone
