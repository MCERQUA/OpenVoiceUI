"""
Tests for agent-initiated canvas page review (Keep / Throw away / Undo + server history).

Covers:
  - Off by default (CANVAS_AGENT_REVIEW_ENABLED unset -> clients notice nothing)
  - Agent-initiated ("my own idea") stages a waiting version; live page stays untouched
  - Keep and Throw away (with optional reason) recorded on server; Throw away archives, never deletes
  - Asked-for (or omitted initiator) applies at once + synchronous 1-step Undo
  - Agent key can never Keep, Throw away, or Undo (403 + refusal logged)
  - Public and locked pages never expose waiting versions or history to outsiders by any address
  - Edge cases: two quick writes in a row, change while waiting, page trashed meanwhile, owner edit conflict
  - Zero browser storage in injected bar
"""
import pytest


LIVE_V1 = "<!doctype html><html><head><title>Promo</title></head><body><h1>Live V1</h1></body></html>"
AGENT_V2 = "<!doctype html><html><head><title>Promo</title></head><body><h1>Agent Draft V2</h1></body></html>"
AGENT_V3 = "<!doctype html><html><head><title>Promo</title></head><body><h1>Agent Draft V3</h1></body></html>"
ASKED_V2 = "<!doctype html><html><head><title>Promo</title></head><body><h1>Asked Update V2</h1></body></html>"
ASKED_V3 = "<!doctype html><html><head><title>Promo</title></head><body><h1>Asked Update V3</h1></body></html>"
OWNER_EDIT = "<!doctype html><html><head><title>Promo</title></head><body><h1>Owner Hand Edit</h1></body></html>"


@pytest.fixture()
def env_canvas(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import services.canvas_versioning as cv

    (tmp_path / "promo.html").write_text(LIVE_V1, encoding="utf-8")
    (tmp_path / "pub.html").write_text(LIVE_V1, encoding="utf-8")
    (tmp_path / "locked.html").write_text(LIVE_V1, encoding="utf-8")

    manifest_store = {
        "version": 1,
        "categories": {},
        "uncategorized": ["promo", "pub", "locked"],
        "recently_viewed": [],
        "pages": {
            "promo": {"filename": "promo.html", "display_name": "Promo", "is_public": False, "is_locked": False},
            "pub": {"filename": "pub.html", "display_name": "Public Promo", "is_public": True, "is_locked": False},
            "locked": {"filename": "locked.html", "display_name": "Locked Promo", "is_public": False, "is_locked": True},
        },
    }

    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", tmp_path)
    monkeypatch.setattr(cv, "CANVAS_PAGES_DIR", tmp_path)
    monkeypatch.setattr(canvas, "load_canvas_manifest", lambda: manifest_store)
    monkeypatch.setattr(canvas, "save_canvas_manifest", lambda m: True)
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    monkeypatch.setenv("AGENT_API_KEY", "test-agent-key-123")
    monkeypatch.setenv("CANVAS_AGENT_REVIEW_ENABLED", "true")
    return canvas, tmp_path


@pytest.fixture()
def client(env_canvas):
    canvas, _tmp = env_canvas
    from flask import Flask
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(canvas.canvas_bp)
    return app.test_client()


def _as_human(monkeypatch, user_id="user_owner_1"):
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: "tok" if user_id else None)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: user_id)


def _agent_headers():
    return {"X-Agent-Key": "test-agent-key-123"}


# ── 1. Off by default ────────────────────────────────────────────────────────

def test_off_by_default_clients_notice_nothing(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    monkeypatch.delenv("CANVAS_AGENT_REVIEW_ENABLED", raising=False)
    _as_human(monkeypatch, "user_owner_1")

    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V2, "title": "Promo", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    assert r.status_code == 200
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == AGENT_V2
    assert client.get("/api/canvas/pages/promo/pending").status_code == 404
    page = client.get("/pages/promo.html")
    assert page.status_code == 200
    assert b"ovui-agent-review-bar" not in page.data

    # Unknown initiated_by is ignored (200) when flag is off — every answer as before
    r_bogus = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": ASKED_V2, "title": "Promo", "initiated_by": "bogus"},
        headers=_agent_headers(),
    )
    assert r_bogus.status_code == 200
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == ASKED_V2


# ── 2. Agent-initiated waits -> Keep & Throw away + history ──────────────────

def test_agent_idea_waits_and_keep_promotes_with_history(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    # Agent stages its own idea
    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V2, "title": "Promo", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    assert r.status_code == 202
    body = r.get_json()
    assert body["status"] == "pending_review"
    fp = body["fingerprint"]
    assert fp

    # Live page is STILL V1
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == LIVE_V1

    # Signed-in owner sees the bar on the page itself (with zero browser storage)
    _as_human(monkeypatch, "user_owner_1")
    page = client.get("/pages/promo.html")
    assert page.status_code == 200
    assert b"Live V1" in page.data
    assert b"Your agent suggests a change to this page" in page.data
    assert b"Keep" in page.data and b"Throw away" in page.data
    bar_slice = page.data[page.data.index(b"ovui-agent-review-bar"):]
    assert b"localStorage" not in bar_slice
    assert b"sessionStorage" not in bar_slice
    assert b"document.cookie" not in bar_slice

    # Preview returns waiting HTML to signed-in owner with sandbox CSP (no script runs in own tab)
    prev = client.get("/api/canvas/pages/promo/pending/preview")
    assert prev.status_code == 200 and b"Agent Draft V2" in prev.data
    assert prev.headers.get("Content-Security-Policy") == "sandbox"

    # Owner presses Keep with optional reason
    k = client.post(
        "/api/canvas/pages/promo/pending/keep",
        json={"fingerprint": fp, "reason": "Looks sharper"},
    )
    assert k.status_code == 200
    assert k.get_json()["status"] == "kept"
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == AGENT_V2

    # History recorded staged + keep with who/page/fingerprint/when/reason
    hist = client.get("/api/canvas/pages/promo/review-history").get_json()["events"]
    actions = [e["action"] for e in hist]
    assert "keep" in actions and "staged" in actions
    keep_ev = next(e for e in hist if e["action"] == "keep")
    assert keep_ev["who"] == "user_owner_1"
    assert keep_ev["fingerprint"] == fp
    assert keep_ev["reason"] == "Looks sharper"
    assert keep_ev["outcome"] == "ok"


def test_throw_away_sets_aside_never_deletes_and_logs(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)
    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V2, "title": "Promo", "agent_initiated": True},
        headers=_agent_headers(),
    )
    assert r.status_code == 202
    fp = r.get_json()["fingerprint"]

    _as_human(monkeypatch, "user_owner_1")
    d = client.post(
        "/api/canvas/pages/promo/pending/discard",
        json={"fingerprint": fp, "reason": "Wrong tone"},
    )
    assert d.status_code == 200
    assert d.get_json()["status"] == "discarded"
    # Live page untouched
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == LIVE_V1
    # Waiting version file and archived metadata STILL EXIST (never deleted!)
    discarded_files = list((tmp_path / ".pending" / "discarded").glob("promo.*.json"))
    version_files = list((tmp_path / ".pending" / "versions").glob("promo.*.html"))
    assert len(discarded_files) == 1
    assert len(version_files) == 1
    assert version_files[0].read_text(encoding="utf-8") == AGENT_V2

    hist = client.get("/api/canvas/pages/promo/review-history").get_json()["events"]
    disc_ev = next(e for e in hist if e["action"] == "discard")
    assert disc_ev["who"] == "user_owner_1"
    assert disc_ev["fingerprint"] == fp
    assert disc_ev["reason"] == "Wrong tone"


# ── 3. Asked-for change (omitted or "user") applies at once + 1-step Undo ───

def test_asked_for_applies_immediately_with_one_step_undo(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    # Nothing said = asked for
    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": ASKED_V2, "title": "Promo"},
        headers=_agent_headers(),
    )
    assert r.status_code == 200
    body = r.get_json()
    assert body["undo_available"] is True
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == ASKED_V2

    # Signed-in owner sees Undo bar and can step back 1 edit
    _as_human(monkeypatch, "user_owner_1")
    page = client.get("/pages/promo.html")
    assert b"Undo" in page.data and b"Your agent suggests a change to this page" not in page.data

    u = client.post("/api/canvas/pages/promo/undo", json={"fingerprint": body["fingerprint"]})
    assert u.status_code == 200
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == LIVE_V1

    # Second undo has nothing left to undo (1 step back)
    u2 = client.post("/api/canvas/pages/promo/undo", json={})
    assert u2.status_code == 404


# ── 4. Agent key can NEVER Keep / Throw away / Undo ─────────────────────────

@pytest.mark.parametrize("require_auth", [True, False])
def test_agent_cannot_keep_discard_or_undo_and_refusals_logged(client, env_canvas, monkeypatch, require_auth):
    canvas, tmp_path = env_canvas
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", require_auth)
    _as_human(monkeypatch, None)

    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V2, "title": "Promo", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    fp = r.get_json()["fingerprint"]

    for path, payload in (
        ("/api/canvas/pages/promo/pending/keep", {"fingerprint": fp}),
        ("/api/canvas/pages/promo/pending/discard", {"fingerprint": fp}),
        ("/api/canvas/pages/promo/undo", {}),
    ):
        resp = client.post(path, json=payload, headers=_agent_headers())
        assert resp.status_code == 403, path
        assert resp.get_json()["code"] == "agent_forbidden"

    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == LIVE_V1

    # Refusals are recorded in server history
    _as_human(monkeypatch, "user_owner_1")
    hist = client.get("/api/canvas/pages/promo/review-history").get_json()["events"]
    refusals = [e for e in hist if e["outcome"] == "refused" and e["actor_type"] == "agent"]
    assert len(refusals) >= 3


# ── 5. Public & locked pages: outsiders NEVER see waiting versions ───────────

@pytest.mark.parametrize("page_id", ["pub", "locked"])
def test_public_and_locked_pages_hide_waiting_version_from_outsiders(client, env_canvas, monkeypatch, page_id):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    r = client.post(
        "/api/canvas/pages",
        json={"filename": f"{page_id}.html", "html": AGENT_V2, "title": "Test", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    assert r.status_code == 202
    fp = r.get_json()["fingerprint"]

    # Outsider viewing the page never sees waiting HTML or review bar
    p = client.get(f"/pages/{page_id}.html")
    if page_id == "pub":
        assert p.status_code == 200
        assert b"Live V1" in p.data
        assert b"Agent Draft V2" not in p.data
        assert b"ovui-agent-review-bar" not in p.data
    else:
        assert p.status_code == 401

    # Outsider blocked from every review API endpoint and every direct /pages/.pending/... address
    assert client.get(f"/api/canvas/pages/{page_id}/pending").status_code == 401
    assert client.get(f"/api/canvas/pages/{page_id}/pending/preview").status_code == 401
    assert client.get(f"/api/canvas/pages/{page_id}/review-history").status_code == 401
    assert client.post(f"/api/canvas/pages/{page_id}/pending/keep", json={"fingerprint": fp}).status_code == 401
    assert client.get(f"/pages/.pending/{page_id}.json").status_code == 404
    assert client.get("/pages/.review-history/events.jsonl").status_code == 404

    # Signed-in owner viewing their own public page DOES see the bar
    _as_human(monkeypatch, "user_owner_1")
    owner_p = client.get(f"/pages/{page_id}.html")
    assert owner_p.status_code == 200
    assert b"Your agent suggests a change to this page" in owner_p.data


# ── 6. Edge cases ────────────────────────────────────────────────────────────

def test_two_quick_asked_changes_in_a_row_undo_steps_back_one(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    r1 = client.post("/api/canvas/pages", json={"filename": "promo.html", "html": ASKED_V2, "title": "Promo"}, headers=_agent_headers())
    r2 = client.post("/api/canvas/pages", json={"filename": "promo.html", "html": ASKED_V3, "title": "Promo"}, headers=_agent_headers())
    assert r1.status_code == 200 and r2.status_code == 200
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == ASKED_V3

    _as_human(monkeypatch, "user_owner_1")
    u = client.post("/api/canvas/pages/promo/undo", json={})
    assert u.status_code == 200
    # Restores ASKED_V2 (not LIVE_V1 and not lost to 15s watcher!)
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == ASKED_V2


def test_change_while_waiting_supersedes_and_rejects_old_fingerprint(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    r1 = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V2, "title": "Promo", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    fp1 = r1.get_json()["fingerprint"]
    r2 = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V3, "title": "Promo", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    fp2 = r2.get_json()["fingerprint"]
    assert fp1 != fp2

    # First waiting version was archived (never deleted)
    assert len(list((tmp_path / ".pending" / "superseded").glob("promo.*.json"))) == 1

    # Trying to Keep the old fingerprint fails 409 (logged as refusal); new fingerprint succeeds
    _as_human(monkeypatch, "user_owner_1")
    stale = client.post("/api/canvas/pages/promo/pending/keep", json={"fingerprint": fp1})
    assert stale.status_code == 409 and stale.get_json()["code"] == "fingerprint_mismatch"

    ok = client.post("/api/canvas/pages/promo/pending/keep", json={"fingerprint": fp2})
    assert ok.status_code == 200
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == AGENT_V3


def test_page_trashed_meanwhile_clears_waiting_and_refuses_keep(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V2, "title": "Promo", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    fp = r.get_json()["fingerprint"]

    # Owner moves page to the bin
    _as_human(monkeypatch, "user_owner_1")
    d = client.delete("/api/canvas/manifest/page/promo")
    assert d.status_code == 200

    # Stale Keep is refused with 409 page_trashed and does NOT resurrect promo.html
    k = client.post("/api/canvas/pages/promo/pending/keep", json={"fingerprint": fp})
    assert k.status_code == 409 and k.get_json()["code"] == "page_trashed"
    assert not (tmp_path / "promo.html").exists()


def test_owner_edits_same_page_blocks_silent_overwrite_on_keep(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V2, "title": "Promo", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    fp = r.get_json()["fingerprint"]

    # Owner edits the live page meanwhile
    (tmp_path / "promo.html").write_text(OWNER_EDIT, encoding="utf-8")

    _as_human(monkeypatch, "user_owner_1")
    # Pending metadata reports live_changed=True
    p = client.get("/api/canvas/pages/promo/pending").get_json()["pending"]
    assert p["live_changed"] is True

    # Pressing Keep refuses 409 owner_edited_since_staged (logged as refusal) and keeps owner's edit
    k = client.post("/api/canvas/pages/promo/pending/keep", json={"fingerprint": fp})
    assert k.status_code == 409 and k.get_json()["code"] == "owner_edited_since_staged"
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == OWNER_EDIT

    hist = client.get("/api/canvas/pages/promo/review-history").get_json()["events"]
    assert any(e["outcome"] == "refused" and "owner_edited_since_staged" in e["detail"] for e in hist)


# ── 7. New page & Undo bar TTL ───────────────────────────────────────────────

def test_agent_new_page_goes_live_immediately_with_history(client, env_canvas, monkeypatch):
    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    r = client.post(
        "/api/canvas/pages",
        json={"filename": "brand-new.html", "html": AGENT_V2, "title": "Brand New", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    assert r.status_code == 200
    assert (tmp_path / "brand-new.html").read_text(encoding="utf-8") == AGENT_V2

    _as_human(monkeypatch, "user_owner_1")
    page = client.get("/pages/brand-new.html")
    assert page.status_code == 200
    assert b"Agent Draft V2" in page.data
    assert b"ovui-agent-review-bar" not in page.data

    hist = client.get("/api/canvas/pages/brand-new/review-history").get_json()["events"]
    assert any(e["action"] == "created_new" and e["outcome"] == "ok" for e in hist)


def test_undo_bar_hides_after_one_hour_while_undo_api_still_works(client, env_canvas, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import json
    import services.canvas_review as cr

    _canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)

    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": ASKED_V2, "title": "Promo"},
        headers=_agent_headers(),
    )
    assert r.status_code == 200

    # Set a fixed applied_at clock and test before (30 min) and after (61 min) the 1h bar TTL
    base_time = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
    meta_path = tmp_path / ".pending" / "undo" / "promo.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["applied_at"] = base_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    # 30 minutes later: Undo bar IS shown
    bar_30m = cr.review_bar_injection(tmp_path, "promo", viewer_is_human=True, now=base_time + timedelta(minutes=30))
    assert b"ovui-agent-review-bar" in bar_30m and b"Undo" in bar_30m

    # 61 minutes later: Undo bar is GONE
    bar_61m = cr.review_bar_injection(tmp_path, "promo", viewer_is_human=True, now=base_time + timedelta(minutes=61))
    assert bar_61m == b""

    # Yet server-side Undo API still works after the 1-hour bar TTL
    _as_human(monkeypatch, "user_owner_1")
    u = client.post("/api/canvas/pages/promo/undo", json={})
    assert u.status_code == 200
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == LIVE_V1


# ── 8. Concurrency lock & bounded retention ──────────────────────────────────

def test_concurrent_save_during_keep_never_loses_owner_edit(client, env_canvas, monkeypatch):
    import threading
    import services.canvas_review as cr

    canvas, tmp_path = env_canvas
    _as_human(monkeypatch, None)
    r = client.post(
        "/api/canvas/pages",
        json={"filename": "promo.html", "html": AGENT_V2, "title": "Promo", "initiated_by": "agent"},
        headers=_agent_headers(),
    )
    fp = r.get_json()["fingerprint"]

    entered_write = threading.Event()
    release_write = threading.Event()
    real_write = canvas._write_page_replacing

    def slow_keep_write(filepath, html_content):
        entered_write.set()
        release_write.wait(timeout=3.0)
        real_write(filepath, html_content)

    keep_result = {}
    save_result = {}

    def run_keep():
        body, status = cr.keep_pending(
            tmp_path, "promo", fingerprint=fp, who="user_owner_1", write_live_fn=slow_keep_write,
        )
        keep_result["status"] = status
        keep_result["body"] = body

    def run_owner_save():
        # Wait until keep holds the page lock and is between check and write
        entered_write.wait(timeout=3.0)
        with canvas.canvas_bp and client:
            resp = client.post(
                "/api/canvas/pages",
                json={"filename": "promo.html", "html": OWNER_EDIT, "title": "Promo"},
                headers=_agent_headers(),
            )
            save_result["status"] = resp.status_code

    t_keep = threading.Thread(target=run_keep)
    t_save = threading.Thread(target=run_owner_save)
    t_keep.start()
    t_save.start()
    assert entered_write.wait(timeout=3.0)
    # Give save thread a moment to block on page_lock, then release keep's write
    threading.Event().wait(0.1)
    release_write.set()
    t_keep.join(timeout=5.0)
    t_save.join(timeout=5.0)

    assert save_result.get("status") == 200
    # Because POST /api/canvas/pages serialized on page_lock, the owner save ran AFTER keep
    # finished, so OWNER_EDIT won on disk (never lost!) — OR keep would have returned 409.
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == OWNER_EDIT


def test_decided_artifacts_pruned_to_20_while_active_waiting_untouched(env_canvas):
    import services.canvas_review as cr

    _canvas, tmp_path = env_canvas
    for i in range(25):
        html = f"<!doctype html><html><body><h1>Draft {i}</h1></body></html>"
        rec = cr.stage_agent_change(tmp_path, "promo.html", html, "Promo")
        body, status = cr.discard_pending(tmp_path, "promo", rec["fingerprint"], who="user_owner_1")
        assert status == 200

    # Stage one active waiting version after 25 discards
    active_rec = cr.stage_agent_change(tmp_path, "promo.html", AGENT_V3, "Promo")
    assert len(list((tmp_path / ".pending" / "discarded").glob("promo.*.json"))) <= cr.MAX_DECIDED_PER_PAGE
    assert len(list((tmp_path / ".pending" / "versions").glob("promo.*.html"))) <= cr.MAX_DECIDED_PER_PAGE + 1
    # Active waiting version content is untouched and readable
    assert cr.get_pending_html(tmp_path, "promo").decode("utf-8") == AGENT_V3
    assert cr.get_pending(tmp_path, "promo")["fingerprint"] == active_rec["fingerprint"]


def test_review_history_rotates_at_limit_and_keeps_old_files(env_canvas, monkeypatch):
    import services.canvas_review as cr

    _canvas, tmp_path = env_canvas
    monkeypatch.setattr(cr, "MAX_HISTORY_BYTES", 200)
    for i in range(6):
        cr.record_refusal(
            tmp_path,
            page_id="promo",
            action="keep",
            who="agent",
            actor_type="agent",
            detail=f"attempt-{i}-padding-to-cross-rotation-threshold",
        )
    hdir = tmp_path / ".review-history"
    rotated = list(hdir.glob("events.*.jsonl"))
    assert len(rotated) >= 1
    assert (hdir / "events.jsonl").exists()
    assert cr._has_history_archives(tmp_path) is True


def test_pruning_short_and_dotted_sibling_pages_never_cross_deletes(env_canvas):
    import services.canvas_review as cr

    _canvas, tmp_path = env_canvas
    (tmp_path / "promo.v2.html").write_text(LIVE_V1, encoding="utf-8")

    # 1. Put active waiting version AND active undo on long name "promo.v2", then run 25 rounds on "promo"
    v2_undo = cr.record_asked_change(tmp_path, "promo.v2.html", LIVE_V1.encode(), ASKED_V2.encode(), "Promo V2", "u", "human")
    (tmp_path / "promo.v2.html").write_text(ASKED_V2, encoding="utf-8")
    v2_wait = cr.stage_agent_change(tmp_path, "promo.v2.html", AGENT_V2, "Promo V2")

    for i in range(25):
        h = f"<!doctype html><html><body><h1>Short {i}</h1></body></html>"
        rec = cr.stage_agent_change(tmp_path, "promo.html", h, "Promo")
        assert cr.discard_pending(tmp_path, "promo", rec["fingerprint"], who="user_owner_1")[1] == 200
        cr.record_asked_change(tmp_path, "promo.html", LIVE_V1.encode(), h.encode(), "Promo", "u", "human")

    assert cr.get_pending(tmp_path, "promo.v2")["fingerprint"] == v2_wait["fingerprint"]
    assert cr.get_pending_html(tmp_path, "promo.v2").decode("utf-8") == AGENT_V2
    assert cr.get_undo_state(tmp_path, "promo.v2")["after_fingerprint"] == v2_undo["after_fingerprint"]
    assert (tmp_path / v2_undo["prev_content_rel"]).exists()

    # 2. Reverse direction: active waiting + undo on short name "promo", then 25 rounds on "promo.v2"
    short_undo = cr.record_asked_change(tmp_path, "promo.html", LIVE_V1.encode(), ASKED_V3.encode(), "Promo", "u", "human")
    (tmp_path / "promo.html").write_text(ASKED_V3, encoding="utf-8")
    short_wait = cr.stage_agent_change(tmp_path, "promo.html", AGENT_V3, "Promo")

    for i in range(25):
        h = f"<!doctype html><html><body><h1>Long {i}</h1></body></html>"
        rec = cr.stage_agent_change(tmp_path, "promo.v2.html", h, "Promo V2")
        assert cr.discard_pending(tmp_path, "promo.v2", rec["fingerprint"], who="user_owner_1")[1] == 200
        cr.record_asked_change(tmp_path, "promo.v2.html", LIVE_V1.encode(), h.encode(), "Promo V2", "u", "human")

    assert cr.get_pending(tmp_path, "promo")["fingerprint"] == short_wait["fingerprint"]
    assert cr.get_pending_html(tmp_path, "promo").decode("utf-8") == AGENT_V3
    assert cr.get_undo_state(tmp_path, "promo")["after_fingerprint"] == short_undo["after_fingerprint"]
    assert (tmp_path / short_undo["prev_content_rel"]).exists()


def test_restore_version_serializes_with_keep_pending_under_page_lock(env_canvas, monkeypatch):
    import threading
    import services.canvas_review as cr
    import services.canvas_versioning as cv

    _canvas, tmp_path = env_canvas
    vdir = tmp_path / ".versions"
    vdir.mkdir(exist_ok=True)
    ts = 1709510400
    old_html = "<!doctype html><html><body><h1>Restored Old</h1></body></html>"
    (vdir / f"promo.{ts}.html").write_text(old_html, encoding="utf-8")

    rec = cr.stage_agent_change(tmp_path, "promo.html", AGENT_V2, "Promo")
    entered = threading.Event()
    release = threading.Event()
    real_save = cv._save_version

    def slow_save(name, data):
        entered.set()
        release.wait(timeout=3.0)
        return real_save(name, data)

    monkeypatch.setattr(cv, "_save_version", slow_save)
    keep_out = {}

    def run_keep():
        entered.wait(timeout=3.0)
        body, status = cr.keep_pending(tmp_path, "promo", rec["fingerprint"], who="user_owner_1")
        keep_out["status"] = status
        keep_out["body"] = body

    t_restore = threading.Thread(target=cv.restore_version, args=("promo", ts))
    t_keep = threading.Thread(target=run_keep)
    t_restore.start()
    t_keep.start()
    assert entered.wait(timeout=3.0)
    threading.Event().wait(0.1)
    release.set()
    t_restore.join(timeout=5.0)
    t_keep.join(timeout=5.0)

    # Because restore_version held page_lock, keep_pending ran strictly AFTER restore finished,
    # saw that live bytes changed from LIVE_V1 to old_html, and refused 409 instead of clobbering!
    assert keep_out["status"] == 409
    assert keep_out["body"]["code"] == "owner_edited_since_staged"
    assert (tmp_path / "promo.html").read_text(encoding="utf-8") == old_html
