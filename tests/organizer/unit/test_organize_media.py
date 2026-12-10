"""Tidying folders (plan, allow, move, undo, never overwrite or delete) and the movie/TV library (lookups, genres, report)."""
import os, json, time, threading, http.server, urllib.parse
import pytest
import config as C
from tools import organize as O, media as M

OLD = time.time() - 3 * 86400

def make(path, data=b"x", age=OLD):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f: f.write(data if isinstance(data, bytes) else data.encode())
    os.utime(path, (age, age)); return str(path)

@pytest.fixture(autouse=True)
def logs_here(tmp_path, monkeypatch, isolated):
    monkeypatch.setattr(O, "MOVES_LOG", str(tmp_path / "moves.jsonl"))
    monkeypatch.setattr(M, "_cache_path", lambda: str(tmp_path / "media_cache.json")); monkeypatch.setattr(M, "_cache", None)
    monkeypatch.setattr(M, "_last_call", [0.0]); monkeypatch.setenv("HOME", str(isolated)); monkeypatch.setenv("USERPROFILE", str(isolated))
    (isolated / "Videos").mkdir(exist_ok=True)
    C.set("tools.allowed_folders", [str(isolated / "Documents"), str(isolated / "Downloads"), str(isolated / "Videos")])
    O._plans.clear()

def ask(answer, seen=None):
    def confirm(q):
        if seen is not None: seen.append(q)
        return answer
    return confirm

# ---------------------------------------------------------------- tidying









# ---------------------------------------------------------------- movies and TV
TODAY = time.strftime("%Y-%m-%d")
def eps(season, n, past=True): return [{"season": season, "number": i, "name": f"Ep {season}.{i}", "airdate": "2016-01-01" if past else "2099-01-01"} for i in range(1, n + 1)]
SHOWS = {
    "the expanse": {"id": 1825, "name": "The Expanse", "genres": ["Drama", "Science-Fiction", "Thriller"], "status": "Ended",
                    "premiered": "2015-12-14", "ended": "2022-01-14", "_embedded": {"episodes": eps(1, 10) + eps(2, 13) + eps(3, 13)}},
    "breaking bad": {"id": 169, "name": "Breaking Bad", "genres": ["Drama", "Crime", "Thriller"], "status": "Ended", "premiered": "2008-01-20",
                     "_embedded": {"episodes": eps(1, 7)}},
    "severance": {"id": 44933, "name": "Severance", "genres": ["Drama", "Mystery", "Science-Fiction"], "status": "Running", "premiered": "2022-02-18",
                  "_embedded": {"episodes": eps(1, 9) + eps(2, 2) + eps(3, 1, past=False),
                                "nextepisode": {"season": 3, "number": 1, "name": "Ep 3.1", "airdate": "2099-01-01"}}},
}
MOVIES = {"arrival": {"id": 329865, "title": "Arrival", "release_date": "2016-11-10", "genre_ids": [18, 878]},
          "dune part 2": {"id": 693134, "title": "Dune: Part Two", "release_date": "2024-02-27", "genre_ids": [878, 12]},
          "the notebook": {"id": 11036, "title": "The Notebook", "release_date": "2004-06-25", "genre_ids": [10749, 18]}}

class FakeWeb(http.server.BaseHTTPRequestHandler):
    calls = []
    def log_message(self, *a): pass
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(u.query)); FakeWeb.calls.append(u.path)
        body = None
        if u.path == "/tv/singlesearch/shows": body = SHOWS.get(q["q"].lower())
        elif u.path == "/tmdb/genre/movie/list": body = {"genres": [{"id": 18, "name": "Drama"}, {"id": 878, "name": "Science Fiction"},
                                                                    {"id": 12, "name": "Adventure"}, {"id": 10749, "name": "Romance"}]}
        elif u.path == "/tmdb/search/movie":
            m = MOVIES.get(q["query"].lower()); body = {"results": [m] if m else []}
        elif u.path == "/tmdb/movie/693134": body = {"belongs_to_collection": {"id": 726871, "name": "Dune Collection"}}
        elif u.path.startswith("/tmdb/movie/"): body = {"belongs_to_collection": None}
        elif u.path == "/tmdb/collection/726871": body = {"parts": [{"id": 438631, "title": "Dune", "release_date": "2021-09-15"},
                                                                   {"id": 693134, "title": "Dune: Part Two", "release_date": "2024-02-27"}]}
        if body is None: self.send_response(404); self.end_headers(); return
        data = json.dumps(body).encode(); self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

@pytest.fixture
def web(monkeypatch, isolated):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeWeb); threading.Thread(target=s.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{s.server_address[1]}"
    monkeypatch.setattr(M, "TVMAZE", base + "/tv"); monkeypatch.setattr(M, "TMDB", base + "/tmdb"); FakeWeb.calls.clear()
    with open(C.ENV_FILE, "w") as f: f.write("TMDB_API_KEY=abc123\n")
    yield base
    s.shutdown()





def test_genre_choice():
    assert M.nice_genre(["Drama", "Science-Fiction"]) == "Sci-Fi" and M.nice_genre(["Drama"]) == "Drama"
    assert M.nice_genre([]) == "Unsorted" and M.ranges([1, 2, 3, 5, 7, 8]) == "E01–E03, E05, E07–E08"

