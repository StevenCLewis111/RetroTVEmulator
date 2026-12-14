"""
context_menu.py: right-click menus for every text box in the window (and Ctrl+A to select everything).

    the box you type in     Undo, Redo | Cut, Copy, Paste, Delete | Select all
    settings boxes          Cut, Copy, Paste, Delete | Select all   (password boxes never copy)
    read-only text (log)    Copy | Select all

install(root) once covers every Text and Entry made after it, so new boxes get the menu too.
A widget can have its own paste (e.g. pasting a picture attaches it): set widget.menu_paste = fn returning "break" when done.
A widget can add its own items: widget.menu_extra = fn(menu, event).
"""
import tkinter as tk
# WARNING: logs.failed: a failure carried past is written down once
import logs

def _palette():
    try:
        import theme as T; return T.PALETTE, T.f(10)
    except Exception as _failed: logs.failed("context_menu._palette", _failed); return {}, None

def _editable(w):
    try: return str(w.cget("state")) not in ("disabled", "readonly")
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        return False

def _secret(w):
    try: return bool(w.cget("show"))
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        return False

def _has_selection(w):
    try:
        if isinstance(w, tk.Text): return bool(w.tag_ranges("sel"))
        return w.selection_present()
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        return False

def _clipboard(w):
    try: return w.clipboard_get()
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        return ""

def select_all(w):
    try:
        if isinstance(w, tk.Text):
            w.tag_add("sel", "1.0", "end-1c"); w.mark_set("insert", "end-1c")
        else:
            w.selection_range(0, "end"); w.icursor("end")
        w.focus_set()
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        pass
    return "break"


def _paste(w):
    own = getattr(w, "menu_paste", None)
    if own and own() == "break": return
    w.event_generate("<<Paste>>")

def _delete(w):
    try:
        if isinstance(w, tk.Text): w.delete("sel.first", "sel.last")
        else: w.delete("sel.first", "sel.last")
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        pass

def _undo(w, redo=False):
    try: w.edit_redo() if redo else w.edit_undo()
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        pass

def build(w, event=None):
    """the menu for this widget, right now (what's greyed out depends on the selection and the clipboard)"""
    P, font = _palette()
    m = tk.Menu(w, tearoff=0, bg=P.get("panel", None) or None, fg=P.get("text", None) or None,
                activebackground=P.get("button_hi", None) or None, activeforeground=P.get("text", None) or None,
                disabledforeground=P.get("muted", None) or None, bd=1, relief="solid", font=font)
    edit, sel, secret = _editable(w), _has_selection(w), _secret(w)
    on = lambda ok: "normal" if ok else "disabled"
    # WARNING: e.g. spelling fixes for the word under the mouse
    first = getattr(w, "menu_first", None)
    if first:
        try:
            if first(m, event): m.add_separator()
        except Exception as _failed: logs.failed("context_menu.build", _failed)
    if edit and isinstance(w, tk.Text) and bool(w.cget("undo")):
        m.add_command(label="Undo", accelerator="Ctrl+Z", command=lambda: _undo(w))
        m.add_command(label="Redo", accelerator="Ctrl+Y", command=lambda: _undo(w, True))
        m.add_separator()
    if edit: m.add_command(label="Cut", accelerator="Ctrl+X", state=on(sel and not secret), command=lambda: w.event_generate("<<Cut>>"))
    m.add_command(label="Copy", accelerator="Ctrl+C", state=on(sel and not secret), command=lambda: w.event_generate("<<Copy>>"))
    if edit:
        m.add_command(label="Paste", accelerator="Ctrl+V", state=on(bool(_clipboard(w)) or hasattr(w, "menu_paste")),
                      command=lambda: _paste(w))
        m.add_command(label="Delete", state=on(sel), command=lambda: _delete(w))
    extra = getattr(w, "menu_extra", None)
    if extra:
        try: extra(m, event)
        except Exception as _failed: logs.failed("context_menu.build", _failed)
    m.add_separator()
    m.add_command(label="Select all", accelerator="Ctrl+A", command=lambda: select_all(w))
    return m

def show(event):
    w = event.widget
    try: w.focus_set()
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        pass
    m = build(w, event)
    try: m.tk_popup(event.x_root, event.y_root)
    finally: m.grab_release()
    return "break"

def install(root):
    """never stops the window opening: a key this system doesn't have is just skipped"""
    def bind(cls, seq, fn):
        try: root.bind_class(cls, seq, fn, add="+")
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass
    for cls in ("Text", "Entry", "TEntry", "Spinbox", "TCombobox"):
        bind(cls, "<Button-3>", show)
        bind(cls, "<Control-a>", lambda e: select_all(e.widget))
        bind(cls, "<Control-A>", lambda e: select_all(e.widget))
    # WARNING: the keyboard's menu key, too
    bind("Text", "<Shift-F10>", lambda e: show_at_cursor(e.widget))
    # WARNING: Windows only
    bind("Text", "<App>", lambda e: show_at_cursor(e.widget))

def show_at_cursor(w):
    class E: pass
    e = E(); e.widget = w
    try:
        x, y, *_ = w.bbox("insert") or (10, 10)
        e.x, e.y = x, y; e.x_root, e.y_root = w.winfo_rootx() + x, w.winfo_rooty() + y
    except (tk.TclError, TypeError):
        e.x = e.y = 10; e.x_root, e.y_root = w.winfo_rootx() + 10, w.winfo_rooty() + 10
    return show(e)

