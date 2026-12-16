"""
/uploads/<file>?download=1 offers save-to-disk (2026-12-01, client link standard).

Origin: owners tap texted media links on iPhones. An inline response only plays; an
attachment response gives iOS Safari's "View / Download" choice. /generated_music/ has
honoured ?download=1 since 2026-06-30; /uploads/ (where 196 texted .mp4 links and every
estimate image live) ignored it, so there was no link form an agent could send that let
an owner save a video.

Contract:
  * safe-inline media (audio/video/image/pdf) WITHOUT the flag: inline, unchanged;
  * the same files WITH ?download=1: attachment with the file's own name, real mime kept,
    nosniff and the media CSP kept;
  * executable types (html/svg) stay text/plain attachments either way (F-5 guard);
  * .m4a / .ogg / .webp carry their real mime (the image's mimetypes table has none for
    them, so they were application/octet-stream + nosniff: unplayable);
  * a dotfile is still 404 with the flag (the flag opens nothing).
"""
import pytest


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import routes.static_files as sf
    files = {
        "song.mp3": b"ID3fake",
        "clip.mp4": b"\x00\x00\x00\x18ftypmp42",
        "estimates/est-1.png": b"\x89PNG\r\n\x1a\n",
        "quote.pdf": b"%PDF-1.4",
        "voice.m4a": b"\x00\x00\x00\x18ftypM4A ",
        "pic.webp": b"RIFF\x00\x00\x00\x00WEBP",
        "note.ogg": b"OggS",
        "evil.html": b"<script>alert(1)</script>",
        ".uploads-index.jsonl": b"{}",
    }
    for name, data in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    monkeypatch.setattr(sf, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", tmp_path / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_REQUIRE_AUTH", False)
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    if "static_files" not in app.blueprints:
        app.register_blueprint(sf.static_files_bp)
    return app.test_client()


MEDIA = [
    ("song.mp3", "audio/mpeg"),
    ("clip.mp4", "video/mp4"),
    ("estimates/est-1.png", "image/png"),
    ("quote.pdf", "application/pdf"),
    ("voice.m4a", "audio/mp4"),
    ("pic.webp", "image/webp"),
    ("note.ogg", "audio/ogg"),
]


@pytest.mark.parametrize("path,mime", MEDIA)
def test_media_without_flag_stays_inline(client, path, mime):
    r = client.get("/uploads/" + path)
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith(mime)
    assert "attachment" not in r.headers.get("Content-Disposition", "")


@pytest.mark.parametrize("path,mime", MEDIA)
def test_media_with_download_flag_is_attachment(client, path, mime):
    r = client.get("/uploads/" + path + "?download=1")
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith(mime)          # real mime kept
    cd = r.headers.get("Content-Disposition", "")
    assert cd.startswith("attachment")
    assert path.rsplit("/", 1)[-1] in cd
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" not in r.headers["Content-Security-Policy"]  # media CSP kept


def test_signed_style_extra_params_do_not_matter(client):
    r = client.get("/uploads/song.mp3?exp=1&sig=x&download=1")
    assert r.status_code == 200
    assert r.headers["Content-Disposition"].startswith("attachment")


def test_executable_types_unchanged_by_flag(client):
    r = client.get("/uploads/evil.html?download=1")
    assert r.headers["Content-Type"].startswith("text/plain")
    assert r.headers["Content-Disposition"].startswith("attachment")
    assert "sandbox" in r.headers["Content-Security-Policy"]


def test_flag_does_not_open_dotfiles(client):
    assert client.get("/uploads/.uploads-index.jsonl?download=1").status_code == 404
