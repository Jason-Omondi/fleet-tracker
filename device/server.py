"""Run the virtual tracker and serve the 3D viewer.

    py device\\server.py            then open http://127.0.0.1:8765
    py device\\server.py --vehicle-id KMGY-680B --autostart --ingest-url http://127.0.0.1:8080/pings

By default "uplinked" batches are appended to device/outbox/uplink.ndjson, one JSON array per line, exactly as
fleet-stream's ingest API takes them (POST /pings). With --ingest-url they're posted there (device/uplink.py).

Endpoints (127.0.0.1 only):
  GET  /                  the viewer (viewer/index.html)
  GET  /models/<file>     board.glb (viewer/models) and tracker_parts.glb (enclosure/out)
  GET  /api/state         current device state as JSON
  GET  /api/events        the same state as a Server-Sent Events stream, 5 per second
  POST /api/control       {"action": "power" | "usb" | "coverage" | "esim" | "drain" | "deadzone"}
Any other GET is one of the viewer's own files (viewer/), or 404. Nothing else on disk is served.
"""
import json, os, sys, threading, time, argparse, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from firmware import Tracker
from uplink import FileUplink, HttpUplink

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWER = os.path.join(ROOT, 'viewer')
MODELS = {'board.glb': os.path.join(VIEWER, 'models', 'board.glb'),
          'tracker_parts.glb': os.path.join(ROOT, 'enclosure', 'out', 'tracker_parts.glb')}
OUTBOX = os.path.join(ROOT, 'device', 'outbox')
mimetypes.add_type('model/gltf-binary', '.glb')
mimetypes.add_type('text/javascript', '.js')


def viewer_files():
    """URL path -> file, for everything the viewer loads. Only these are served, so no file path is ever
    built from a request (that let /C:dir/file escape the viewer folder on Windows)."""
    files = {f'/models/{name}': path for name, path in MODELS.items()}
    for folder, _, names in os.walk(VIEWER):
        for name in names:
            path = os.path.join(folder, name)
            files.setdefault('/' + os.path.relpath(path, VIEWER).replace(os.sep, '/'), path)
    files['/'] = files['/index.html']
    return files


def make_handler(tracker):
    files = viewer_files()

    class Handler(BaseHTTPRequestHandler):
        server_version = 'fleet-tracker-sim'

        def log_message(self, fmt, *args):
            pass

        def send_json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def send_file(self, path):
            if not path or not os.path.isfile(path):
                return self.send_json({'error': 'not found'}, 404)
            with open(path, 'rb') as f:
                data = f.read()
            self.send_response(200)
            self.send_header('Content-Type', mimetypes.guess_type(path)[0] or 'application/octet-stream')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split('?')[0]
            if path == '/api/state':
                return self.send_json(tracker.snapshot())
            if path == '/api/events':
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(b'data: ' + json.dumps(tracker.snapshot()).encode() + b'\n\n')
                        self.wfile.flush()
                        time.sleep(0.2)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
            return self.send_file(files.get(path))

        def do_POST(self):
            if self.path != '/api/control':
                return self.send_json({'error': 'not found'}, 404)
            if self.headers.get('Origin') not in (None, f'http://{self.headers.get("Host")}'):
                return self.send_json({'error': 'cross-origin request refused'}, 403)
            n = min(int(self.headers.get('Content-Length') or 0), 1024)
            try:
                action = json.loads(self.rfile.read(n) or b'{}').get('action')
                tracker.control(action)
            except (ValueError, AttributeError) as e:
                return self.send_json({'error': f'bad action: {e}'}, 400)
            return self.send_json({'ok': True})
    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--vehicle-id', default='trk-0001')
    ap.add_argument('--autostart', action='store_true', help='press the power key at start')
    ap.add_argument('--ingest-url', help="post batches to fleet-stream's ingest API, e.g. http://127.0.0.1:8080/pings")
    ap.add_argument('--ack-log', help='with --ingest-url: append each acknowledged event_id to this file')
    args = ap.parse_args()
    if args.ack_log and not args.ingest_url:
        ap.error('--ack-log needs --ingest-url')

    sink = HttpUplink(args.ingest_url, args.ack_log) if args.ingest_url else FileUplink(os.path.join(OUTBOX, 'uplink.ndjson'))
    try:
        tracker = Tracker(args.vehicle_id, sink=sink)
    except ValueError as e:
        ap.error(str(e))
    if args.autostart:
        tracker.control('power')

    def loop():
        last = time.monotonic()
        while True:
            time.sleep(0.1)
            now = time.monotonic()
            tracker.tick(now - last)
            last = now
    threading.Thread(target=loop, daemon=True).start()

    srv = ThreadingHTTPServer(('127.0.0.1', args.port), make_handler(tracker))
    srv.daemon_threads = True
    print(f'virtual tracker {args.vehicle_id}: http://127.0.0.1:{args.port}   (uplink -> {sink})', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
