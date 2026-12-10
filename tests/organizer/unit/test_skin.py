"""The picture skin: every picture is there and stretches to any size without losing its ends."""
import os, pytest
pytest.importorskip("PIL"); pytest.importorskip("tkinter")
import skin

def test_pictures_and_stretching():
    assert skin.ok()
    for n in ("scroll_track", "scroll_thumb", "scroll_up", "scroll_down", "slider_track", "slider_fill", "slider_knob", "button"):
        assert os.path.isfile(os.path.join(skin.HERE, n + ".png"))
    assert skin.stretch(skin.src("scroll_track"), 500, 22, True, 0.33).size == (22, 500)
    assert skin.stretch(skin.src("scroll_thumb", True), 60, 18, False, 0.3).size == (60, 18)
    assert skin.stretch(skin.src("button"), 140, 34, False, 0.42).size == (140, 34)
    for look in (("go",), ("danger", "hover"), ("button", "off"), ("button", "dim")):
        im = skin._tint(skin.stretch(skin.src("button"), 120, 34, False, 0.42), look); assert im.size == (120, 34) and im.mode == "RGBA"
