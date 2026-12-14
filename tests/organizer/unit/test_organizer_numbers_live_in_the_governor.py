"""Every tunable number of the Media Organizer is read from performance_governor.py, with the same number kept as its fallback."""
import ast
import os
import re

import performance_governor as G

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "scripts", "organizer")
FACT_NAMES = {"SCALE", "VERSION", "PORT"}


def _module_numbers():
    for folder, _dirs, files in os.walk(ROOT):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(folder, name)
            tree = ast.parse(open(path, encoding="utf-8").read())
            for node in tree.body:
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    target = node.targets[0].id
                    if re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", target):
                        yield path, target, node.value


def test_no_organizer_number_is_kept_only_in_its_script():
    bare = []
    for path, target, value in _module_numbers():
        if target in FACT_NAMES:
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, (int, float)) and not isinstance(value.value, bool):
            bare.append("%s: %s" % (os.path.relpath(path, ROOT), target))
        if isinstance(value, ast.BinOp) and all(isinstance(n, ast.Constant) for n in (value.left, value.right)):
            bare.append("%s: %s" % (os.path.relpath(path, ROOT), target))
    assert not bare, "numbers that belong in performance_governor.py: %s" % bare


def test_every_fallback_matches_the_governors_value():
    wrong = []
    for path, target, value in _module_numbers():
        if not isinstance(value, ast.IfExp):
            continue
        call = value.body
        if not (isinstance(call, ast.Call) and getattr(call.func, "id", "") == "getattr" and len(call.args) == 3):
            continue
        name = call.args[1].value
        first, second = ast.literal_eval(call.args[2]), ast.literal_eval(value.orelse)
        if not hasattr(G, name):
            wrong.append("%s is missing from performance_governor.py" % name)
        elif not (first == second == getattr(G, name)):
            wrong.append("%s: governor %r, fallbacks %r and %r" % (name, getattr(G, name), first, second))
    assert not wrong, wrong
