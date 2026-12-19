import io, os
import cover_art


def _png(colour=(10, 20, 30)):
    from PIL import Image
    out = io.BytesIO(); Image.new("RGB", (8, 12), colour).save(out, "PNG"); return out.getvalue()


def _box(tmp_path):
    return str(tmp_path / "assets" / "images" / "boxart")


def test_the_same_picture_is_kept_once_for_every_episode(tmp_path):
    # owner 2026-12-12: "we dont need 100 copies of the same image for a series, just one they all use"
    main = str(tmp_path / "assets")
    poster = _png()
    episodes = [cover_art.video_cover_path(main, "/tv/Monk S01E%02d.mkv" % n) for n in range(1, 6)]
    for path in episodes:
        cover_art.keep_picture(path, poster)
    shared = os.listdir(os.path.join(_box(tmp_path), cover_art.SHARED_FOLDER))
    kept, ext = cover_art.fit_picture(poster)
    assert shared == [cover_art.hashlib.sha1(kept).hexdigest()[:20] + ext], "one picture on disk"
    for path in episodes:
        assert not os.path.exists(path) and os.path.isfile(cover_art._pointer(path)), "each episode a small pointer"
        with open(cover_art.picture_file(path), "rb") as fh:
            assert fh.read() == kept
    other = cover_art.video_cover_path(main, "/tv/Psych S01E01.mkv")
    cover_art.keep_picture(other, _png((200, 0, 0)))
    assert len(os.listdir(os.path.join(_box(tmp_path), cover_art.SHARED_FOLDER))) == 2, "a different picture is its own"


def _photo(w, h, fmt="PNG", see_through=False):
    from PIL import Image
    import random
    rnd = random.Random(w * h)                                     # like a photo: smooth colour with grain, which PNG keeps badly
    im = Image.new("RGB", (w, h))
    im.putdata([(x * 255 // w + rnd.randrange(12), y * 255 // h + rnd.randrange(12), 120 + rnd.randrange(12)) for y in range(h) for x in range(w)])
    if see_through:
        im = im.convert("RGBA"); im.putalpha(128)
    out = io.BytesIO(); im.save(out, fmt); return out.getvalue()


def _size(path):
    from PIL import Image
    with Image.open(cover_art.picture_file(path)) as im:
        return im.size, im.format


def test_a_cover_is_kept_no_larger_than_it_is_drawn(tmp_path):
    # owner 2026-12-12: "fine save at whatever size we need that will reduce the storage size"
    main = str(tmp_path / "assets")
    big, small_jpg = _photo(2000, 1500, "JPEG"), _photo(300, 400, "JPEG")
    a, b = cover_art.cover_path(main, "NES", "Zelda"), cover_art.video_cover_path(main, "/tv/Monk.mkv")
    cover_art.keep_picture(a, big)
    assert _size(a) == ((1000, 750), "JPEG"), "box art over 1000 px is made 1000 px on its longest side"
    cover_art.keep_picture(b, small_jpg)
    with open(cover_art.picture_file(b), "rb") as fh:
        assert fh.read() == small_jpg, "a JPEG already small enough is kept exactly as it came"
    png_photo = _photo(500, 750, "PNG")
    c = cover_art.video_cover_path(main, "/tv/Psych.mkv")
    cover_art.keep_picture(c, png_photo)
    assert _size(c)[1] == "JPEG" and os.path.getsize(cover_art.picture_file(c)) < len(png_photo), "a PNG photo is kept as a smaller JPEG"
    d = cover_art.cover_path(main, "SNES", "Mario")
    cover_art.keep_picture(d, _photo(1200, 900, "PNG", see_through=True))
    assert _size(d) == ((1000, 750), "PNG"), "a picture with see-through parts stays a PNG"
    assert cover_art.has_cover(main, "NES", "Zelda")


def test_the_covers_kept_before_are_made_small_and_shared_once_and_nothing_is_lost(tmp_path):
    main = str(tmp_path / "assets")
    poster, lone = _photo(1600, 2400), _photo(300, 200, "PNG")
    twins = [cover_art.video_cover_path(main, "/tv/Monk S01E%02d.mkv" % n) for n in range(1, 4)]
    game = cover_art.cover_path(main, "NES", "Zelda")
    for path, data in [(p, poster) for p in twins] + [(game, poster), (cover_art.cover_path(main, "NES", "Metroid"), lone)]:
        os.makedirs(os.path.dirname(path), exist_ok=True); open(path, "wb").write(data)
    old = cover_art.video_cover_path(main, "/tv/Psych.mkv")       # a shared picture from before: full size
    cover_art.keep_picture(old, lone)
    big_shared = os.path.join(_box(tmp_path), cover_art.SHARED_FOLDER, "0" * 20 + ".png")
    open(big_shared, "wb").write(poster)
    open(cover_art._pointer(old), "w").write("0" * 20 + ".png")
    pauses = []
    done, before, after = cover_art.keep_all_small(main, pause=lambda: pauses.append(1))
    assert done == 6 and before == 4 * len(poster) + len(lone) and pauses
    shared = os.listdir(os.path.join(_box(tmp_path), cover_art.SHARED_FOLDER))
    assert len(shared) == 2 and "0" * 20 + ".png" not in shared, "the poster once, the small picture once; the old full one gone"
    for path in twins + [game, old]:
        assert _size(path)[0] == (667, 1000)
    assert after < before / 4
    for f in os.listdir(os.path.join(_box(tmp_path), "NES")):
        assert f.endswith(cover_art.POINTER_EXT), "no full copy is left: " + f
    assert cover_art.keep_all_small(main)[0] == 0, "a second pass finds nothing"


def test_a_pass_stopped_part_way_keeps_every_cover(tmp_path):
    main = str(tmp_path / "assets")
    covers = [cover_art.video_cover_path(main, "/tv/Monk S01E%02d.mkv" % n) for n in range(1, 6)]
    for n, path in enumerate(covers):
        os.makedirs(os.path.dirname(path), exist_ok=True); open(path, "wb").write(_photo(1200 + n, 900))
    asked = []
    done, _b, _a = cover_art.keep_all_small(main, should_stop=lambda: asked.append(1) or len(asked) > 2)
    assert done == 2 and all(cover_art.picture_file(p) for p in covers), "every cover is still there"
    cover_art.keep_all_small(main)
    assert all(_size(p)[0][0] == 1000 for p in covers)


def test_a_changed_or_cleared_cover_leaves_no_picture_behind(tmp_path):
    main = str(tmp_path / "assets")
    a, b = cover_art.cover_path(main, "NES", "Zelda"), cover_art.video_cover_path(main, "/tv/Monk.mkv")
    cover_art.keep_picture(a, _png()); cover_art.keep_picture(b, _png((1, 1, 1)))
    cover_art.keep_picture(a, _png((9, 9, 9)))
    cover_art.prune_shared(main)
    assert len(os.listdir(os.path.join(_box(tmp_path), cover_art.SHARED_FOLDER))) == 2, "the old picture of Zelda is gone"
    assert cover_art.clear_all(main) == 1
    assert cover_art.picture_file(b), "Clear Cover Art leaves the videos' covers"
    assert len(os.listdir(os.path.join(_box(tmp_path), cover_art.SHARED_FOLDER))) == 1


def test_a_shared_cover_follows_a_rename_and_the_grid_shows_it_once(tmp_path):
    main = str(tmp_path / "assets")
    old, new = cover_art.video_cover_path(main, "/tv/Monk 1.mkv"), cover_art.video_cover_path(main, "/tv/Monk - S01E01.mkv")
    cover_art.keep_picture(old, _png())
    assert cover_art.move_picture(old, new) and cover_art.picture_file(new) and not cover_art.picture_file(old)
    cover_art.keep_picture(cover_art.video_cover_path(main, "/tv/Monk 2.mkv"), _png())
    import organizer_scrapers as SP
    pics = SP._pictures([os.path.join(_box(tmp_path), "DVDs")])
    assert len(pics) == 1, "two episodes, one picture shown"


def test_a_replaced_cover_picture_is_removed_once_no_cover_uses_it(tmp_path):
    # owner 2026-12-18: "make sure ... its not just clearing them its deleting them if they were downloaded for viewing"
    main = str(tmp_path / "assets")
    shared = os.path.join(_box(tmp_path), cover_art.SHARED_FOLDER)
    a, b = cover_art.cover_path(main, "NES", "Zelda"), cover_art.cover_path(main, "NES", "Metroid")
    cover_art.prune_replaced()
    cover_art.keep_picture(a, _png((1, 2, 3))); cover_art.keep_picture(b, _png((1, 2, 3)))
    assert len(os.listdir(shared)) == 1, "both share one picture"
    cover_art.keep_picture(a, _png((200, 2, 3)))
    assert cover_art.prune_replaced() == 0 and len(os.listdir(shared)) == 2, "Metroid still uses the old one, so it stays"
    cover_art.keep_picture(b, _png((0, 200, 3)))
    assert cover_art.prune_replaced() == 1, "no cover uses it any more"
    with open(cover_art._pointer(a)) as fh_a, open(cover_art._pointer(b)) as fh_b:
        assert sorted(os.listdir(shared)) == sorted([fh_a.read().strip(), fh_b.read().strip()])
    cover_art.keep_picture(b, _png((0, 200, 3)))
    assert cover_art.prune_replaced() == 0, "the same picture again lets nothing go"
