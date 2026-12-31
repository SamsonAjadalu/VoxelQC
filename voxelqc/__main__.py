import argparse
import sqlite3
import subprocess
import sys
from pathlib import Path
from time import monotonic

from .state import default_state


def port_number(value):
    try:
        port = int(value)
    except ValueError:
        port = -1
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be an integer from 0 to 65535")
    return port


def main():
    parser = argparse.ArgumentParser(
        description="Open a VoxelQC review workspace.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("config", nargs="?", type=Path, help="YAML workspace or CSV/TSV table (omit to create a workspace)")
    parser.add_argument("--demo", action="store_true", help="open the bundled MRI reference and synthetic QC cases")
    # Preserve the exact remote spelling when disambiguating legacy review histories.
    parser.add_argument("--root", help="directory for workspace assets (defaults to dataset.root or the input file directory)")
    parser.add_argument("--state", type=Path, help="review state directory (default: ~/.local/share/voxelqc)")
    parser.add_argument("--cache", type=Path, help="Mosaic cache directory (default: ~/.cache/voxelqc)")
    parser.add_argument("--port", type=port_number, help="preferred local port (default: 8842 for local workspaces)")
    docs = Path(__file__).resolve().parent / "docs"
    if not docs.is_dir():
        docs = docs.parent.parent / "docs"
    parser.add_argument(
        "--docs", action="version",
        version=f"Documentation: https://voxelqc.readthedocs.io/\nOffline review guide: {docs / 'review.md'}",
        help="show the documentation URL and offline guide path and exit",
    )
    args = parser.parse_args()
    if args.demo and (args.config is not None or args.root is not None):
        parser.error("--demo uses its bundled workspace and asset directory")
    if args.config is not None and args.config.suffix.lower() in {".yaml", ".yml"}:
        from .catalog import resolve_path
        from .remote_config import remote_settings
        from .workspace_yaml import mapping, yaml_document
        try:
            source = resolve_path(args.config.resolve(strict=True))
            document = mapping(yaml_document(source), "workspace")
            remote = remote_settings(document.get("remote"))
        except (OSError, ValueError) as exc:
            parser.exit(2, f"VoxelQC: {exc}\n")
        if remote is not None:
            if args.state is not None or args.cache is not None:
                parser.error("remote workspaces use remote.work_dir for review state and cache")
            if sys.platform == "win32":
                parser.exit(2, "VoxelQC: Launch remote workspaces from macOS or Linux. "
                               "For local review on Windows, use a workspace with local paths and remote disabled.\n")
            from .remote import RemoteError, launch_remote, recovery_command
            try:
                program = [sys.argv[0]]
                if Path(sys.argv[0]).name == "__main__.py":
                    program = [sys.executable, "-m", "voxelqc"]
                # A shortcut can move while the session runs. Pin the recovery
                # command to the document we read, leaving cluster paths alone.
                command = [*program, *sys.argv[1:]] if args.config == source else recovery_command(
                    source, args.root, args.port, program)
                launch_remote(remote, document, source, root=args.root, port=args.port, command=command)
            except (OSError, ValueError, RemoteError, subprocess.SubprocessError) as exc:
                parser.exit(2, f"VoxelQC: {exc}\n")
            return
    started = monotonic()
    from werkzeug.serving import make_server

    from .server import create_app

    try:
        root = Path(args.root) if args.root is not None else None
        home = Path.home()
        cache_root = home / ".cache/voxelqc"
        if args.demo:
            config = Path(__file__).resolve().parent / "examples" / "demo.yaml"
            state = args.state or home / ".local/share/voxelqc/demo"
            cache = args.cache or cache_root / "demo"
        else:
            config = args.config
            state = args.state or default_state(home)
            cache = args.cache or cache_root
        if config is None:
            from .workspace_builder import WorkspaceBuilder
            print("Starting workspace setup…", flush=True)
            app = WorkspaceBuilder(root, state, cache)
        else:
            print("Finding workspace files…", flush=True)
            app = create_app(config, root, state, cache,
                             progress=lambda message: print(message, flush=True))
            for warning in app.extensions["catalog"].warnings:
                print(f"VoxelQC: {warning}", file=sys.stderr, flush=True)
            if not args.demo and config.suffix.lower() in {".yaml", ".yml"}:
                from .workspace_builder import WorkspaceBuilder
                app = WorkspaceBuilder(app.extensions["catalog"].root, state, cache, active=app)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(2, f"VoxelQC: {exc}\n")
    port = 8842 if args.port is None else args.port
    with make_server("127.0.0.1", port, app, threaded=True) as server:
        print(f"Running on http://127.0.0.1:{server.port} · ready in {monotonic() - started:.1f}s", file=sys.stderr, flush=True)
        print("Press Ctrl+C to stop.", file=sys.stderr, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
