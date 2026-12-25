"""Private Slurm job entry point staged beside the pinned VoxelQC installation."""

import argparse
import ipaddress
import json
import os
import socket
import ssl
from pathlib import Path


def private_responses(app):
    """Apply the remote cache policy even when the pinned viewer is older."""
    def serve(environ, start_response):
        def start(status, headers, exc_info=None):
            headers = [(key, value) for key, value in headers if key.lower() != "cache-control"]
            headers.append(("Cache-Control", "private, no-store"))
            return start_response(status, headers, exc_info)

        return app(environ, start)

    return serve


def server_tls(directory):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(directory / "server.pem", directory / "server.key")
    context.load_verify_locations(cafile=directory / "ca.pem")
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def node_address(node):
    for name in dict.fromkeys((node, socket.gethostname())):
        try:
            addresses = socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_STREAM)
        except socket.gaierror:
            continue
        for info in addresses:
            address = info[4][0]
            ip = ipaddress.ip_address(address)
            if not (ip.is_loopback or ip.is_unspecified or ip.is_link_local):
                return address
    raise ValueError(f"No compute-node network address was found for {node}")


def main():
    parser = argparse.ArgumentParser()
    for name in ("config", "state", "cache", "session"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    node, job_id = os.environ.get("SLURMD_NODENAME"), os.environ.get("SLURM_JOB_ID")
    if not node or not job_id:
        parser.error("A Slurm allocation is required")
    os.umask(0o077)
    address = node_address(node)
    context = server_tls(args.session)
    from werkzeug.serving import make_server
    from voxelqc.server import create_app

    print("Finding workspace files…", flush=True)
    app = create_app(args.config, None, args.state, args.cache, progress=lambda message: print(message, flush=True))
    for warning in app.extensions["catalog"].warnings:
        print(f"VoxelQC: {warning}", flush=True)
    # The compute-node endpoint requires the session's client certificate.
    # The reviewer reaches it through the login node's SSH forward.
    with make_server(address, 0, private_responses(app), threaded=True, ssl_context=context) as server:
        ready = {"job_id":job_id, "node":node, "address":address, "port":server.port}
        temp = args.session / "ready.tmp"
        temp.write_text(json.dumps(ready), encoding="utf-8")
        temp.replace(args.session / "ready.json")
        print(f"VoxelQC ready on {node}:{server.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
