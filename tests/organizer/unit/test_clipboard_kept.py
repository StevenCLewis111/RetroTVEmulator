"""Steve: 'have her stop clearing my copied text when she comes up'."""
import clip

class Root:
    def __init__(self): self.later = []
    def after(self, ms, fn): self.later.append(fn)
    def run(self): [f() for f in self.later]

def fake(monkeypatch, start):
    board = {"text": start}
    monkeypatch.setattr(clip, "get_text", lambda: board["text"])
    monkeypatch.setattr(clip, "is_empty", lambda: board["text"] in ("", None))
    monkeypatch.setattr(clip, "set_text", lambda t: board.update(text=t) or True)
    return board

def test_emptied_while_she_comes_up_is_put_back(monkeypatch):
    board, root = fake(monkeypatch, "my copied text"), Root()
    clip.keep(root); board["text"] = ""; root.run()
    assert board["text"] == "my copied text"

def test_something_new_you_copy_is_left_alone(monkeypatch):
    board, root = fake(monkeypatch, "old"), Root()
    clip.keep(root); board["text"] = "something new"; root.run()
    assert board["text"] == "something new"

def test_nothing_copied_nothing_done(monkeypatch):
    board, root = fake(monkeypatch, ""), Root()
    clip.keep(root); root.run()
    assert board["text"] == "" and not root.later

def test_off_windows_it_does_nothing():
    assert clip._api() is None and clip.get_text() is None and clip.set_text("x") is False
