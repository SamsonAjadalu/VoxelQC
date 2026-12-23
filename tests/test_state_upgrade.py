import sqlite3
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace

from voxelqc import __main__ as cli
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


def test_cli_passes_custom_state_without_default_migration(monkeypatch, tmp_path, capsys):
    custom = tmp_path / "custom"
    app = SimpleNamespace(config={}, extensions={"catalog": SimpleNamespace(root=tmp_path, warnings=["Missing reference"])})

    def create_app(config, root, state, cache, *, progress):
        assert config == Path("workspace.yaml")
        assert state == custom
        progress("Finding files for Example (1/1)…")
        return app

    def make_server(host, port, application, *, threaded):
        assert host == "127.0.0.1" and port == 0 and threaded
        assert isinstance(application, WorkspaceBuilder) and application.active is app
        assert application.state == custom
        return nullcontext(SimpleNamespace(port=49999, serve_forever=lambda: None))

    def unexpected_migration(home):
        raise AssertionError("Explicit --state should skip default migration")

    monkeypatch.setattr(cli, "default_state", unexpected_migration)
    monkeypatch.setattr("voxelqc.server.create_app", create_app)
    monkeypatch.setattr("werkzeug.serving.make_server", make_server)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "workspace.yaml").write_text("tasks: {}\n")
    monkeypatch.setattr("sys.argv", ["voxelqc", "workspace.yaml", "--state", str(custom), "--port", "0"])
    cli.main()
    stdout, stderr = capsys.readouterr()
    assert stdout.splitlines()[:2] == ["Finding workspace files…", "Finding files for Example (1/1)…"]
    assert "Running on http://127.0.0.1:49999" in stderr
    assert "Missing reference" in stderr
