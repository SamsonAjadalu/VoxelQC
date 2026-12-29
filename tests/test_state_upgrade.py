import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

from PIL import Image

from voxelqc import __main__ as cli
from voxelqc.server import create_app
from voxelqc.state import default_state
from voxelqc.workspace_builder import WorkspaceBuilder


def test_default_state_copies_committed_wal_and_only_migrates_once(tmp_path):
    old_state = tmp_path / ".local/share/neuroqc"
    old_state.mkdir(parents=True)
    with closing(sqlite3.connect(old_state / "reviews.sqlite")) as old:
        old.execute("PRAGMA journal_mode=WAL")
        old.execute("CREATE TABLE reviews (notes TEXT)")
        old.execute("INSERT INTO reviews VALUES ('Saved review')")
        old.commit()

        state = default_state(tmp_path)
        assert state == tmp_path / ".local/share/voxelqc"
        with closing(sqlite3.connect(state / "reviews.sqlite")) as new:
            assert new.execute("SELECT notes FROM reviews").fetchone() == ("Saved review",)
            new.execute("UPDATE reviews SET notes = 'Updated review'")
            new.commit()

        assert old.execute("SELECT notes FROM reviews").fetchone() == ("Saved review",)
        assert default_state(tmp_path) == state
        with closing(sqlite3.connect(state / "reviews.sqlite")) as new:
            assert new.execute("SELECT notes FROM reviews").fetchone() == ("Updated review",)


def test_simultaneous_launches_upgrade_task_history_once(tmp_path, monkeypatch):
    Image.new("RGB", (2, 2)).save(tmp_path / "a.png")
    table = tmp_path / "group.csv"
    table.write_text("subject,image\n001,a.png\n")
    state = tmp_path / "state"
    state.mkdir()
    db = state / "reviews.sqlite"
    connect = sqlite3.connect
    with closing(connect(db)) as con, con:
        con.execute("""CREATE TABLE workspace_task_names
                       (config TEXT, name TEXT, identity TEXT, PRIMARY KEY(config,name))""")
        con.execute("INSERT INTO workspace_task_names VALUES('cfg','original','identity')")

    start, alter = Barrier(2), Barrier(2)

    class RacingConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            # Force the stale schema check if both launches can reach the
            # ALTER without first obtaining the database write lock.
            if sql.startswith("ALTER TABLE workspace_task_names") and not self.in_transaction:
                alter.wait(timeout=5)
            return super().execute(sql, *args, **kwargs)

    def launch(_):
        start.wait(timeout=5)
        app = create_app(table, None, state, tmp_path / "cache")
        return app.test_client().get("/api/workspace").status_code

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=RacingConnection, **kw))
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(launch, range(2))) == [200, 200]
    with closing(connect(db)) as con:
        assert con.execute("SELECT * FROM workspace_task_names").fetchall() == [("cfg", "original", "identity", 1)]


def test_cli_passes_custom_state_without_default_migration(monkeypatch, tmp_path, capsys):
    custom = tmp_path / "custom"
    cache_dir = tmp_path / "cache"
    app = None

    def create_with_warning(config, root, state, cache, *, progress):
        nonlocal app
        assert config == Path("workspace.yaml")
        assert state == custom
        assert cache == cache_dir
        app = create_app(config, root, state, cache, progress=progress)
        app.extensions["catalog"].warnings.append("Missing reference")
        return app

    def make_server(host, port, application, *, threaded):
        assert host == "127.0.0.1" and port == 0 and threaded
        assert isinstance(application, WorkspaceBuilder) and application.active is app
        assert application.state == custom
        assert application.cache == cache_dir
        assert (custom / "reviews.sqlite").is_file()
        return nullcontext(SimpleNamespace(port=49999, serve_forever=lambda: None))

    def unexpected_migration(home):
        raise AssertionError("Explicit --state should skip default migration")

    monkeypatch.setattr(cli, "default_state", unexpected_migration)
    monkeypatch.setattr("voxelqc.server.create_app", create_with_warning)
    monkeypatch.setattr("werkzeug.serving.make_server", make_server)
    monkeypatch.chdir(tmp_path)
    Image.new("L", (8, 8)).save(tmp_path / "001.png")
    (tmp_path / "workspace.yaml").write_text(
        'tasks:\n  Example:\n    figures: [{name: Report, path: "{subject}.png"}]\n'
    )
    monkeypatch.setattr("sys.argv", ["voxelqc", "workspace.yaml", "--state", str(custom),
                                     "--cache", str(cache_dir), "--port", "0"])
    cli.main()
    stdout, stderr = capsys.readouterr()
    assert stdout.splitlines()[:2] == ["Finding workspace files…", "Finding files for Example (1/1)…"]
    assert "Running on http://127.0.0.1:49999" in stderr
    assert "Missing reference" in stderr
