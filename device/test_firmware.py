"""Tests for the virtual tracker.  Run:  py -m unittest discover -s device

The contract test reads fleet-stream's golden ping file (read-only) when it's next to this repo, so the
tracker can't drift from the format the ingest API will accept. It's skipped without the file, except in CI.
"""
import datetime, json, os, sys, time, unittest, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import firmware
from firmware import Tracker

GOLDEN = os.environ.get('PING_GOLDEN') or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'fleet-stream', 'internal', 'ping', 'testdata', 'ping_v1.json')


REAL_MONOTONIC = time.monotonic
SIM_CLOCK = [REAL_MONOTONIC() + 10_000.0]   # one simulated clock that only moves forward, ahead of real time


def run(tracker, seconds, dt=0.1):
    """Drive the firmware with simulated time instead of waiting in real time."""
    time.monotonic = lambda: SIM_CLOCK[0]
    try:
        for _ in range(int(seconds / dt)):
            SIM_CLOCK[0] += dt
            tracker.tick(dt)
    finally:
        time.monotonic = REAL_MONOTONIC


class FirmwareTest(unittest.TestCase):
    def setUp(self):
        self.batches = []
        self.t = Tracker(sink=lambda b: self.batches.append(b) or True, dead_zone=False)

    def test_boot_downloads_profile_attaches_and_uploads(self):
        self.t.control('power')
        run(self.t, 120)
        self.assertIsNotNone(self.t.esim.enabled, 'profile should have been downloaded')
        self.assertEqual(self.t.state, 'ATTACHED')
        self.assertTrue(self.t.fix)
        self.assertGreater(sum(map(len, self.batches)), 5)

    def test_no_coverage_buffers_then_flushes_without_loss(self):
        self.t.control('power')
        run(self.t, 60)
        self.t.control('coverage')            # tunnel
        run(self.t, 60)
        self.assertEqual(self.t.state, 'NO_SERVICE')
        held = len(self.t.buffer)
        self.assertGreater(held, 5)
        self.t.control('coverage')            # out of the tunnel
        run(self.t, 40)
        self.assertEqual(len(self.t.buffer), 0)
        ids = [p['event_id'] for b in self.batches for p in b]
        self.assertEqual(len(ids), len(set(ids)), 'no ping uploaded twice')
        self.assertEqual(self.t.recorded, len(ids) + len(self.t.buffer))

    def test_failed_uploads_back_off(self):
        attempts = []
        self.t.sink = lambda b: attempts.append(SIM_CLOCK[0]) or False
        self.t.control('power')
        run(self.t, 40)
        self.t.buffer.extend([self.t.buffer[-1]] * 60)   # a backlog big enough to upload on every tick
        attempts.clear()
        run(self.t, 120)
        gaps = [b - a for a, b in zip(attempts, attempts[1:])]
        self.assertTrue(3 <= len(attempts) <= 8, attempts)
        self.assertEqual(gaps, sorted(gaps), 'the wait between attempts should grow')
        self.assertGreaterEqual(self.t.failed, len(attempts))

    def test_refused_pings_are_dropped_and_the_rest_kept(self):
        self.t.sink = lambda b: False
        self.t.control('power')
        run(self.t, 45)
        held, bad = len(self.t.buffer), self.t.buffer[1]['event_id']

        def refuse(batch):
            raise firmware.Rejected('HTTP 400', {bad})
        self.t.sink = refuse
        self.t.upload()
        self.assertEqual(self.t.rejected, 1)
        self.assertEqual(len(self.t.buffer), held - 1)
        self.assertNotIn(bad, [p['event_id'] for p in self.t.buffer])

    def test_heading_stays_below_360(self):
        self.t.vehicle.heading = 359.97
        self.t.record()
        self.assertEqual(self.t.buffer[-1]['heading'], 0.0)

    def test_vehicle_id_follows_ingest_rule(self):
        Tracker('KMGY-680B')
        with self.assertRaises(ValueError):
            Tracker('KMGY 680B')

    def test_failed_upload_retries_same_event_ids(self):
        attempts = []
        self.t.sink = lambda b: attempts.append([p['event_id'] for p in b]) or len(attempts) > 1
        self.t.control('power')
        run(self.t, 70)
        self.assertGreaterEqual(len(attempts), 2)
        self.assertEqual(attempts[1][:len(attempts[0])], attempts[0], 'retry must resend the same event_ids first')

    def test_brownout(self):
        self.t.control('power')
        run(self.t, 30)
        self.t.control('drain')
        run(self.t, 600)
        self.assertEqual(self.t.state, 'BROWNOUT')
        self.assertFalse(self.t.powered)

    def test_ping_shape(self):
        self.t.control('power')
        run(self.t, 60)
        p = self.t.buffer[-1] if self.t.buffer else self.batches[-1][-1]
        self.assertEqual(uuid.UUID(p['event_id']).version, 7)
        self.assertTrue(p['recorded_at'].endswith('Z'))
        self.assertTrue(-90 <= p['lat'] <= 90 and -180 <= p['lon'] <= 180)


@unittest.skipUnless(os.path.isfile(GOLDEN) or os.environ.get('CI'), f'fleet-stream golden file not found at {GOLDEN}')
class ContractTest(unittest.TestCase):
    """Every ping from 15 minutes of driving must match the golden ping and pass ingest's rules
    (fleet-stream internal/ping/validate.go)."""
    @classmethod
    def setUpClass(cls):
        with open(GOLDEN, encoding='utf-8') as f:
            cls.golden = json.load(f)
        batches = []
        t = Tracker(sink=lambda b: batches.append(b) or True, dead_zone=False)
        t.control('power')
        run(t, 900)
        cls.pings = [p for b in batches for p in b] + list(t.buffer)

    def test_same_fields_and_types_as_fleet_stream_golden_ping(self):
        for ping in self.pings:
            self.assertEqual(set(ping), set(self.golden))
            for k, v in self.golden.items():
                self.assertIsInstance(ping[k], (int, float) if isinstance(v, (int, float)) else type(v), k)

    def test_values_pass_ingest_validation(self):
        latest = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=5)   # ingest's clock-skew limit
        self.assertGreater(len(self.pings), 100)
        for p in self.pings:
            event_id = uuid.UUID(p['event_id'])
            self.assertEqual(p['v'], 1)
            self.assertEqual((event_id.version, event_id.variant), (7, uuid.RFC_4122))
            self.assertTrue(firmware.VEHICLE_ID.fullmatch(p['vehicle_id']))
            self.assertLessEqual(datetime.datetime.fromisoformat(p['recorded_at']), latest)
            self.assertTrue(-90 <= p['lat'] <= 90 and -180 <= p['lon'] <= 180, p)
            self.assertTrue(0 <= p['speed_kph'] <= 300 and 0 <= p['heading'] < 360, p)


if __name__ == '__main__':
    unittest.main()
