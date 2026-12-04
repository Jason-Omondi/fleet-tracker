"""Tests for the HTTP uplink against a stand-in for fleet-stream's ingest API.  Run:  py -m unittest discover -s device"""
import json, os, socket, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from firmware import Rejected, Retry
from uplink import HttpUplink


class Ingest(BaseHTTPRequestHandler):
    """Records each request and answers with server.reply: (status, headers, body)."""
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        self.server.received.append((self.headers['Content-Type'], json.loads(body)))
        code, headers, reply = self.server.reply
        data = json.dumps(reply).encode()
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class HttpUplinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 0), Ingest)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f'http://127.0.0.1:{cls.srv.server_port}/pings'

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.srv.received = []
        self.reply(200, {'accepted': 2})
        self.batch = [{'event_id': 'a'}, {'event_id': 'b'}]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.acks = os.path.join(tmp.name, 'acks.txt')

    def reply(self, code, body, headers=None):
        self.srv.reply = (code, headers or {}, body)

    def send(self, url=None):
        return HttpUplink(url or self.url, ack_log=self.acks, timeout=5)(self.batch)

    def test_acknowledged_batch_is_logged(self):
        self.assertTrue(self.send())
        self.assertEqual(self.srv.received, [('application/json', self.batch)])
        with open(self.acks, encoding='utf-8') as f:
            self.assertEqual(f.read().split(), ['a', 'b'])

    def test_invalid_pings_are_refused_by_index(self):
        self.reply(400, {'error': '1 of 2 pings are invalid', 'pings': [{'index': 1, 'errors': []}]})
        with self.assertRaises(Rejected) as cm:
            self.send()
        self.assertEqual(cm.exception.event_ids, {'b'})

    def test_unusable_batch_is_refused_whole(self):
        for code in (400, 413, 415):
            with self.subTest(code=code):
                self.reply(code, {'error': 'no'})
                with self.assertRaises(Rejected) as cm:
                    self.send()
                self.assertIsNone(cm.exception.event_ids)

    def test_server_errors_are_retried_after_retry_after(self):
        for code, headers, after in ((503, {'Retry-After': '1'}, 1.0), (500, None, None), (429, None, None)):
            with self.subTest(code=code):
                self.reply(code, {'error': 'retry'}, headers)
                with self.assertRaises(Retry) as cm:
                    self.send()
                self.assertEqual(cm.exception.after, after)
        self.assertFalse(os.path.exists(self.acks), 'nothing was acknowledged')

    def test_unreachable_server_is_retried(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]   # closed when the block ends, so connections are refused
        with self.assertRaises(Retry):
            self.send(f'http://127.0.0.1:{port}/pings')


if __name__ == '__main__':
    unittest.main()
