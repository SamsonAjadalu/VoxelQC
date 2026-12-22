import argparse
import sqlite3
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
        description="Open a local VoxelQC review workspace.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("config", nargs="?", type=Path, help="YAML workspace or CSV/TSV table (omit to create a workspace)")
    parser.add_argument("--demo", action="store_true", help="open the bundled MRI reference and synthetic QC cases")
    parser.add_argument("--root", type=Path, help="directory for workspace assets (defaults to dataset.root or the input file directory)")
    parser.add_argument("--state", type=Path, help="review state directory (default: ~/.local/share/voxelqc)")
    parser.add_argument("--cache", type=Path, help="Mosaic cache directory (default: ~/.cache/voxelqc)")
    parser.add_argument("--port", type=port_number, default=8842)
    docs = Path(__file__).resolve().parent / "docs"
    if not docs.is_dir():
        docs = docs.parent.parent / "docs"
    parser.add_argument("--docs", action="version", version=str(docs), help="show the documentation directory and exit")
    args = parser.parse_args()
    if args.demo and (args.config is not None or args.root is not None):
        parser.error("--demo uses its bundled workspace and asset directory")
    started = monotonic()
    from werkzeug.serving import make_server

    from .server import create_app

    try:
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
            app = WorkspaceBuilder(args.root, state, cache)
        else:
            print("Finding workspace files…", flush=True)
            app = create_app(config, args.root, state, cache,
                             progress=lambda message: print(message, flush=True))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(2, f"VoxelQC: {exc}\n")
    if config is not None:
        for warning in app.extensions["catalog"].warnings:
            print(f"VoxelQC: {warning}", file=sys.stderr, flush=True)
    with make_server("127.0.0.1", args.port, app, threaded=True) as server:
        print(f"Running on http://127.0.0.1:{server.port} · ready in {monotonic() - started:.1f}s", file=sys.stderr, flush=True)
        print("Press Ctrl+C to stop.", file=sys.stderr, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
