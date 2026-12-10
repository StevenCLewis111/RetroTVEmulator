"""
loadbar.py: one load bar, two ways to show it.

    sweep(bar)       no percentage yet (looking through a folder, thinking, waiting): the bar cycles back and forth
    fill(bar, 40)    a real percentage: the bar stops cycling and shows how far along it is
    stop(bar)        nothing is running: empty

The same bar is reused, so "I'm searching" turns into "40% done" in the same place the moment there is something to count.
"""
import tkinter as tk

SPEED_MS = 14                                  # how fast the cycling block moves

def is_sweeping(bar): return bool(getattr(bar, "_sweeping", False))

def sweep(bar):
    if is_sweeping(bar): return
    try:
        bar.configure(mode="indeterminate"); bar.start(SPEED_MS); bar._sweeping = True
    except tk.TclError: pass

def fill(bar, pct):
    try:
        if is_sweeping(bar):
            bar.stop(); bar.configure(mode="determinate"); bar._sweeping = False
        bar.configure(value=max(0, min(100, pct or 0)))
    except tk.TclError: pass

def stop(bar): fill(bar, 0)
