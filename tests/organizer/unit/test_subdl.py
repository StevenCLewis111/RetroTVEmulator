import io
import urllib.error
import pytest
from tools import scrapers as S


def _refused(code, body):
    return urllib.error.HTTPError("https://api.subdl.com/x", code, "Forbidden", {}, io.BytesIO(body.encode()))


def test_subdl_is_asked_as_a_browser_and_finds_episodes_by_its_own_numbers(monkeypatch):
    # WARNING: owner 2026-12-20: "captions scraper never worked. i put in the key but it always shows up 0" (SubDL said 403 to every search).
    asked = []
    monkeypatch.setattr(S.C, "env", lambda name, default="": "k" if name == "SUBDL_API_KEY" else default)
    monkeypatch.setattr(S, "_wait", lambda: None)
    monkeypatch.setattr(S, "_get", lambda url, headers=None, raw=False: asked.append((url, headers)) or {"status": True, "subtitles": [
        {"name": "x", "release_name": "Show Season 1 WEB", "url": "/subtitle/1-2.zip", "season": 1, "episode": 3}]})
    found = S.search_captions("Show", "episode", 1, 3)
    assert asked[0][1]["User-Agent"].startswith("Mozilla/") and "client=custom_integration" in asked[0][0]
    assert found[0]["url"] == "https://dl.subdl.com/subtitle/1-2.zip"
    monkeypatch.setattr(S, "what_video", lambda path: ("episode", "Show", None, 1, 3))
    assert S.sure_caption(found, "Show S01E03.mp4") is found[0]


@pytest.mark.parametrize("body, said", [('{"status": false, "error": "invalid api key"}', "SubDL said 403: invalid api key"),
                                        ("<html>Cloudflare Attention Required</html>", "SubDL's site guard turned the request away (403)")])
def test_a_refused_subdl_request_says_why(monkeypatch, body, said):
    def refuse(url, headers=None, raw=False):
        raise _refused(403, body)
    monkeypatch.setattr(S, "_get", refuse)
    with pytest.raises(S.Limit) as e:
        S._subdl_get("https://api.subdl.com/x")
    assert str(e.value) == said
