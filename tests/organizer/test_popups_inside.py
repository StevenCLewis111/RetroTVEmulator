"""0.12.34: pop-ups happen inside her window (no title bar): no separate windows or Windows dialogs"""
import os, re, glob
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "organizer")


def test_no_separate_windows_or_system_dialogs_in_her_window():
    bad = re.compile(r"\b(?:Toplevel|messagebox|filedialog|simpledialog|colorchooser)\b")
    for p in glob.glob(os.path.join(HERE, "ui", "*.py")):
        if os.path.basename(p) == "sheet.py": continue
        for n, line in enumerate(open(p, encoding="utf-8"), 1):
            code = line.split("#")[0]
            assert not bad.search(code), f"{os.path.basename(p)}:{n}: {line.strip()}"


def test_sheet_has_every_kind_of_popup():
    src = open(os.path.join(HERE, "ui", "sheet.py"), encoding="utf-8").read()
    for name in ("def confirm(", "def info(", "def ask_text(", "def choose_folder(", "def choose_files("):
        assert name in src
