"""Tests for the viewer server: it serves the viewer and the API, and nothing else from disk.  Run:  py -m unittest discover -s device"""
import http.client, json, os, sys, threading, unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from firmware import Tracker
import server


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 0), server.make_handler(Tracker('test-veh')))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path):
        conn = http.client.HTTPConnection('127.0.0.1', self.srv.server_address[1], timeout=5)
        try:
            conn.request('GET', path)
            r = conn.getresponse()
            return r.status, r.getheader('Content-Type'), r.read()
        finally:
            conn.close()

    def test_serves_the_viewer_and_its_files(self):
        for path, kind in [('/', 'text/html'), ('/index.html', 'text/html'), ('/?x=1', 'text/html'),
                           ('/models/board.glb', 'model/gltf-binary'),
                           ('/vendor/three/three.module.js', 'text/javascript')]:
            status, content_type, body = self.get(path)
            self.assertEqual((status, content_type), (200, kind), path)
            self.assertTrue(body, path)

    def test_serves_device_state(self):
        status, _, body = self.get('/api/state')
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(body), dict)

    def test_nothing_outside_the_viewer(self):
        for path in ['/../device/server.py', '/..%2fdevice/server.py', '/models/../../device/server.py',
                     '/C:Windows/win.ini', '/C:/Windows/win.ini', '//etc/passwd', '/\\..\\device\\server.py',
                     '/device/server.py', '/models/missing.glb', '/missing.html']:
            status, content_type, _ = self.get(path)
            self.assertEqual((status, content_type), (404, 'application/json'), path)


if __name__ == '__main__':
    unittest.main()
