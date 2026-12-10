"""One copy at a time: a second start asks the first to show itself, and can tell when the first one is frozen."""
import os, time, socket, threading
import instance

def test_second_start_talks_to_the_first(monkeypatch):
    monkeypatch.setattr(instance, "PORT", 0)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(4)
    monkeypatch.setattr(instance, "PORT", s.getsockname()[1])
    threading.Thread(target=instance._serve, args=(s,), daemon=True).start()
    instance.beat[0] = time.time(); instance.show_wanted.clear()
    assert instance._ask_running() == (os.getpid(), True, instance.VERSION) and instance.show_wanted.is_set()
    instance.beat[0] = time.time() - 60                                   # the window stopped beating: frozen
    assert instance._ask_running(b"hello") == (os.getpid(), False, instance.VERSION)
    s.close()

def test_nobody_answering(monkeypatch):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    monkeypatch.setattr(instance, "PORT", port)
    assert instance._ask_running() == (None, False, None)

def test_a_newer_version_asks_the_old_one_to_quit(monkeypatch):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(4)
    monkeypatch.setattr(instance, "PORT", s.getsockname()[1])
    threading.Thread(target=instance._serve, args=(s,), daemon=True).start()
    instance.beat[0] = time.time(); instance.quit_wanted.clear()
    instance._ask_running(b"quit"); assert instance.quit_wanted.is_set()
    s.close()
