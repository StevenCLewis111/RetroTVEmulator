"""0.12.34: she knows titles already (her offline list), asks you when two could be it, and takes your answer"""
import os, sys, sqlite3
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "organizer")
sys.path[:0] = [HERE, os.path.join(HERE, "core")]
from tools import title_index as TI, lookup as L
import config as C

ROWS = [("tt0091064", "movie", "The Fly", 1986, 96, "Horror,Sci-Fi", 180000), ("tt0051622", "movie", "The Fly", 1958, 94, "Horror,Sci-Fi", 20000),
        ("tt0126029", "movie", "Shrek", 2001, 90, "Animation,Comedy", 750000), ("tt0096697", "show", "The Simpsons", 1989, 22, "Animation,Comedy", 450000),
        ("tt0110357", "movie", "The Lion King", 1994, 88, "Animation,Drama", 1100000), ("tt6105098", "movie", "The Lion King", 2019, 118, "Adventure", 260000)]

def _make():
    con = TI._db(); con.execute("DELETE FROM t")
    for tc, k, title, y, rt, g, v in ROWS:
        n = TI.norm(title)
        con.execute("INSERT INTO t VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (tc, k, title, title, y, None, rt, g, v, n, "", n.split()[0]))
    con.commit()
    con.execute("CREATE TABLE IF NOT EXISTS pad (x BLOB)"); con.execute("INSERT INTO pad VALUES (?)", (b"x" * 1_100_000,)); con.commit(); con.close()


def test_she_knows_and_she_asks(isolated):
    _make()
    v, best = TI.decide(TI.match("Shrek", 2001, "movie"), 2001); assert v == "sure" and best["tconst"] == "tt0126029"
    v, best = TI.decide(TI.match("the.fly", None, "movie")); assert v == "ask" and best[0]["year"] == 1986    # no year: she asks (1986 first)
    v, best = TI.decide(TI.match("The Fly", 1958, "movie"), 1958); assert v == "sure" and best["tconst"] == "tt0051622"
    v, best = TI.decide(TI.match("The Lion King", None, "movie")); assert v == "ask" and {c["year"] for c in best} == {1994, 2019}
    assert TI.decide(TI.match("Shrk", 2001, "movie"), 2001)[0] in ("sure", "ask")                             # a typo is still close


def _lib(home, files):
    for f in files:
        p = home / "lib" / f; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b"x")
    return str(home / "lib")




