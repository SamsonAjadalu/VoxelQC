"""Serve the actual viewer over the local equivalent of the remote TLS relay."""
import asyncio
import sys
from pathlib import Path
from threading import Thread

from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voxelqc.remote_transport import TLSRelay, client_tls, make_credentials
from voxelqc.remote_worker import private_responses, server_tls
from voxelqc.server import create_app
from scripts.make_demo import generate

root = Path(sys.argv[1])
if not (root / "data").exists():
    generate(root / "data")
config = root / "workspace.yaml"
config.write_text('''dataset:
  root: data
metadata:
  Participants: {file: qc/participants.csv, subject_column: id}
tasks:
  Anatomy:
    images:
      raw: {name: T1, path: "{subject}/{session}/anat.nii.gz"}
      mask: {name: Mask, path: "{subject}/{session}/mask.nii.gz"}
    default_underlay: raw
    ratings: {coverage: {name: Coverage, choices: [Complete, Partial]}}
    default_overlays: [mask]
    default_mode: interactive
    n_slices: 4
    dpi: 50
''')
credentials = root / "credentials"
make_credentials(credentials)
app = create_app(config, None, root / "state", root / "cache")
worker = make_server("127.0.0.1", 0, private_responses(app), threaded=True, ssl_context=server_tls(credentials))
Thread(target=worker.serve_forever, daemon=True).start()


async def main():
    relay = TLSRelay(worker.port, client_tls(credentials))
    async with await asyncio.start_server(relay.handle, "127.0.0.1", int(sys.argv[2]) if len(sys.argv) > 2 else 0) as server:
        print(f"Running on http://127.0.0.1:{server.sockets[0].getsockname()[1]}", file=sys.stderr, flush=True)
        await server.serve_forever()


try:
    asyncio.run(main())
finally:
    worker.shutdown()
    worker.server_close()
