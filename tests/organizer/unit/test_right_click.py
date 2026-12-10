"""Right-click menus: Cut / Copy / Paste / Select all in every box, Copy this message in the chat, no copying passwords."""
import os, sys
import pytest
tk = pytest.importorskip("tkinter")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "scripts", "organizer", "ui"))
import context_menu as CM

@pytest.fixture
def root():
    try: r = tk.Tk()
    except tk.TclError: pytest.skip("no screen")
    CM.install(r); yield r; r.destroy()

def items(m): return {m.entrycget(i, "label"): m.entrycget(i, "state") for i in range(m.index("end") + 1) if m.type(i) == "command"}

def test_typing_box_has_the_editing_items(root):
    e = tk.Text(root, undo=True); e.pack(); e.insert("end", "hello"); CM.select_all(e)
    assert {"Undo", "Cut", "Copy", "Paste", "Delete", "Select all"} <= set(items(CM.build(e)))
    e.event_generate("<<Cut>>"); CM._paste(e); CM._paste(e)
    assert e.get("1.0", "end-1c") == "hellohello"


def test_passwords_never_copy(root):
    p = tk.Entry(root, show="•"); p.pack(); p.insert(0, "secret"); p.selection_range(0, "end")
    got = items(CM.build(p))
    assert got["Copy"] == "disabled" and got["Cut"] == "disabled" and got["Paste"] == "normal"
