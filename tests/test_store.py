import pytest

from devexai.stages import InvalidTransition, Stage
from devexai.store import Store


@pytest.fixture
def store():
    return Store(":memory:")


def test_move_follows_state_machine(store):
    idea = store.ideas.create("carol", "an idea", "#ai-ideas")
    assert idea.stage is Stage.RECEIVED
    store.ideas.move(idea.id, Stage.SAFETY_CHECK)
    with pytest.raises(InvalidTransition):
        store.ideas.move(idea.id, Stage.PUBLISHED)
    with pytest.raises(InvalidTransition):
        store.ideas.move(idea.id, Stage.RESEARCHING, expect=Stage.RECEIVED)


def test_waiting_since_set_only_while_waiting(store):
    idea = store.ideas.create("carol", "x", "#ai-ideas")
    for dst in (Stage.SAFETY_CHECK, Stage.SAFETY_UNSURE):
        idea = store.ideas.move(idea.id, dst)
    assert idea.waiting_since and store.ideas.waiting_on_maintainer()[0].id == idea.id
    idea = store.ideas.move(idea.id, Stage.RESEARCHING)
    assert idea.waiting_since is None


def test_terminal_stages_cannot_stop(store):
    idea = store.ideas.create("carol", "x", "#ai-ideas")
    store.ideas.move(idea.id, Stage.STOPPED)
    with pytest.raises(InvalidTransition):
        store.ideas.move(idea.id, Stage.STOPPED)


def test_update_json_fields_and_thread_lookup(store):
    idea = store.ideas.create("carol", "x", "#ai-ideas")
    store.ideas.update(idea.id, thread_ref="t9", plan={"steps": [1]}, title="Tool")
    found = store.ideas.find_by_thread("t9")
    assert found.plan == {"steps": [1]} and found.label == f"#{idea.id} Tool"
    with pytest.raises(ValueError):
        store.ideas.update(idea.id, stage="published")


def test_projects_crud(store):
    assert store.projects.upsert("app", "Kotlin app", "alice") is True
    assert store.projects.upsert("app", "Kotlin + Compose", "bob") is False
    assert store.projects.get("app").summary == "Kotlin + Compose"
    assert store.projects.remove("app") and not store.projects.remove("app")


def test_people_seed_once_and_check_passwords():
    from devexai.config import Maintainer
    from devexai.store.people import PeopleError

    store = Store(":memory:")
    store.people.seed((Maintainer("raghav", ("ai",)), Maintainer("priya", ("android",), "Priya@Example.com")))
    store.people.seed((Maintainer("someone-else"),))  # second start: settings no longer matter
    assert [p.name for p in store.people.list()] == ["raghav", "priya"]
    assert store.people.get("raghav").is_admin and store.people.get("priya").email == "priya@example.com"
    assert not store.people.anyone_can_sign_in()
    with pytest.raises(PeopleError):
        store.people.set_password("raghav", "long enough pw")  # no email yet
    store.people.update("raghav", email="raghav@example.com")
    store.people.set_password("raghav", "long enough pw")
    assert store.people.anyone_can_sign_in()
    assert store.people.check_login("RAGHAV@example.com", "long enough pw").name == "raghav"
    assert store.people.check_login("raghav@example.com", "wrong") is None
    assert store.people.check_login("nobody@example.com", "long enough pw") is None
    with pytest.raises(PeopleError, match="already used"):
        store.people.update("priya", email="raghav@example.com")


def test_live_column_is_added_to_an_old_database(tmp_path):
    import sqlite3

    from devexai.store.db import MAGIC

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:  # an ideas table from before the live column existed
        c.execute("CREATE TABLE ideas (id INTEGER PRIMARY KEY AUTOINCREMENT, poster TEXT NOT NULL, text TEXT NOT NULL,"
                  " channel TEXT NOT NULL, thread_ref TEXT, stage TEXT NOT NULL, maintainer TEXT, topic TEXT,"
                  " title TEXT, gate_json TEXT, plan_json TEXT, blog_url TEXT, stop_reason TEXT, waiting_since TEXT,"
                  " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
        c.execute("INSERT INTO ideas (poster, text, channel, stage, created_at, updated_at) "
                  "VALUES ('alice', 'legacy plaintext idea', '#ai-ideas', 'received', '2026-10-01T00:00:00+00:00', "
                  "'2026-10-01T00:00:00+00:00')")
    assert path.read_bytes().startswith(b"SQLite format 3\x00")
    store = Store(path)
    migrated = store.ideas.get(1)
    assert migrated.poster == "alice" and migrated.text == "legacy plaintext idea"
    idea = store.ideas.create("carol", "x", "#ai-ideas")
    assert store.ideas.update(idea.id, live="yes").live == "yes"
    raw = path.read_bytes()
    assert raw.startswith(MAGIC) and b"SQLite format 3" not in raw and b"legacy plaintext idea" not in raw


def test_database_is_encrypted_at_rest_and_rejects_wrong_key(tmp_path):
    import sqlite3

    from devexai.config import Maintainer
    from devexai.store.db import MAGIC

    path = tmp_path / "encrypted.db"
    store = Store(path)
    store.people.seed((Maintainer("alice", ("ai",), "alice@example.com", admin=True),))
    store.people.set_password("alice", "correct horse battery")
    idea = store.ideas.create("carol", "top-secret internal tool idea", "#ai-ideas")
    store.audit.add(idea.id, "alice", "signed_in", "192.168.10.42")
    store.meta.set("cfg:public_channel", "#eng-tools")

    raw = path.read_bytes()
    assert raw.startswith(MAGIC)
    for secret in (b"SQLite format 3", b"alice@example.com", b"top-secret", b"192.168.10.42", b"scrypt$", b"#eng-tools"):
        assert secret not in raw

    reopened = Store(path)
    assert reopened.ideas.get(idea.id).text == "top-secret internal tool idea"
    assert reopened.people.check_login("alice@example.com", "correct horse battery").name == "alice"
    assert reopened.meta.get("cfg:public_channel") == "#eng-tools"

    with pytest.raises(sqlite3.DatabaseError):
        Store(path, key=b"\x99" * 32)


def test_windows_dpapi_keystore_roundtrip(tmp_path, monkeypatch):
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows DPAPI test")
    from devexai.store import keystore

    monkeypatch.setattr(keystore, "_test_key_provider", None)
    path = tmp_path / "dpapi_vault.db"
    store = Store(path)
    idea = store.ideas.create("bob", "dpapi-protected payload", "#ai-ideas")
    blob_path = tmp_path / "dpapi_vault.db.dpapi"
    assert blob_path.is_file()
    key = keystore.database_key(path)
    assert len(key) == 32 and key not in blob_path.read_bytes()
    assert b"dpapi-protected payload" not in path.read_bytes()
    assert Store(path).ideas.get(idea.id).text == "dpapi-protected payload"


def test_two_admins_demoting_each_other_at_once_leave_one_admin(tmp_path):
    import threading

    from devexai.config import Maintainer
    from devexai.store.people import PeopleError

    for _ in range(10):
        store = Store(tmp_path / f"{_}.db")
        store.people.seed((Maintainer("a", admin=True), Maintainer("b", admin=True)))
        start = threading.Barrier(2)

        def demote(name):
            other = Store(store.db.path)  # separate Database, as a second process would have
            start.wait()
            try:
                other.people.update(name, role="maintainer")
            except PeopleError:
                pass

        threads = [threading.Thread(target=demote, args=(n,)) for n in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sum(p.is_admin and p.active for p in store.people.list()) == 1
