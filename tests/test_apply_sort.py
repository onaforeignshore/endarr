"""Tests for apply_sort helper in app.py."""

import os

import pytest
import yaml as pyyaml

from models.downloads import Download
from models.grabs import Grab


@pytest.fixture(autouse=True)
def _fake_config_env(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("appenv") / "config.yaml"
    with open(path, "w") as f:
        pyyaml.dump({"arrs": [], "download_clients": []}, f)
    monkeypatch.setenv("ENDARR_CONFIG_PATH", str(path))


def test_apply_sort_valid_column(db_session):
    from app import apply_sort

    d1 = Download(hash="h1", name="B", added_to_client_at=1.0)
    d2 = Download(hash="h2", name="A", added_to_client_at=2.0)
    db_session.add_all([d1, d2])
    db_session.commit()

    q = db_session.query(Download)
    q = apply_sort(q, Download, "name", "asc")
    assert [d.name for d in q.all()] == ["A", "B"]

    q = db_session.query(Download)
    q = apply_sort(q, Download, "name", "desc")
    assert [d.name for d in q.all()] == ["B", "A"]


def test_apply_sort_unknown_column_returns_query_unchanged(db_session):
    from app import apply_sort

    d1 = Download(hash="h1", name="B", added_to_client_at=1.0)
    db_session.add(d1)
    db_session.commit()

    q = db_session.query(Download)
    before = [d.hash for d in q.all()]
    q2 = apply_sort(q, Download, "nonexistent_column", "asc")
    assert [d.hash for d in q2.all()] == before


def test_apply_sort_invalid_order_defaults_asc(db_session):
    from app import apply_sort

    d1 = Download(hash="h1", name="B", added_to_client_at=1.0)
    d2 = Download(hash="h2", name="A", added_to_client_at=2.0)
    db_session.add_all([d1, d2])
    db_session.commit()

    q = db_session.query(Download)
    q = apply_sort(q, Download, "name", "descending")
    assert [d.name for d in q.all()] == ["A", "B"]


def test_apply_sort_empty_sort_by_returns_query(db_session):
    from app import apply_sort

    q = db_session.query(Download)
    q2 = apply_sort(q, Download, "", "asc")
    assert [d.hash for d in q2.all()] == [d.hash for d in q.all()]


def test_apply_sort_extra_columns(db_session):
    import time
    from app import apply_sort

    g1 = Grab(release_title="Movie A", arr_name="sonarr", grabbed_at=time.time())
    g2 = Grab(release_title="Movie B", arr_name="radarr", grabbed_at=time.time())
    db_session.add_all([g1, g2])
    db_session.commit()
    d1 = Download(hash="h1", name="Movie A", grab_id=g1.id, added_to_client_at=1.0)
    d2 = Download(hash="h2", name="Movie B", grab_id=g2.id, added_to_client_at=2.0)
    db_session.add_all([d1, d2])
    db_session.commit()

    q = db_session.query(Download).outerjoin(Grab, Download.grab_id == Grab.id)
    q = apply_sort(q, Download, "arr_name", "asc", extra_columns={"arr_name": Grab.arr_name})
    grabs = [db_session.query(Grab).filter(Grab.id == d.grab_id).first() for d in q.all()]
    assert [g.arr_name for g in grabs] == ["radarr", "sonarr"]

    q = db_session.query(Download).outerjoin(Grab, Download.grab_id == Grab.id)
    q = apply_sort(q, Download, "arr_name", "desc", extra_columns={"arr_name": Grab.arr_name})
    grabs = [db_session.query(Grab).filter(Grab.id == d.grab_id).first() for d in q.all()]
    assert [g.arr_name for g in grabs] == ["sonarr", "radarr"]
