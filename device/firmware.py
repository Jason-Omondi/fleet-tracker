"""Virtual tracker: the firmware logic of the BG95-based board, run on a PC.

What is simulated (and what isn't):
- eSIM: an eUICC with an EID and profile slots. No profile -> it "downloads" one (the step a real IoT eSIM
  does through the operator's eSIM IoT Manager under GSMA SGP.32). Identifiers are fake and marked so.
- Cellular: search -> attach (LTE-M) with a signal level; coverage can be cut (tunnel). No real radio.
- GNSS: cold-start time to first fix, satellites, HDOP. Position comes from a drive route around Nairobi.
- Firmware behaviour: record a ping every few seconds while moving, slower when parked; keep pings in a
  buffer; upload in batches while attached; keep buffering (never drop) while out of coverage; back off
  between failed uploads.
- Power: 600 mAh LiPo with rough average currents; USB charging; brown-out below 3.3 V.

Pings use the fleet-stream ping v1 format (internal/ping/testdata/ping_v1.json): event_id is created once,
at recording time, and reused on every retry.
"""
import math, random, re, threading, time, uuid, datetime, collections

VEHICLE_ID = re.compile(r'[A-Za-z0-9._-]{1,64}')   # what fleet-stream's ingest accepts

# ---------------------------------------------------------------- route (approximate, for the demo)
ROUTE = [  # lat, lon
    (-1.28640, 36.81720),   # CBD, Kenyatta Avenue
    (-1.27900, 36.81530),   # University Way
    (-1.27350, 36.81450),   # Museum Hill
    (-1.26760, 36.81080),   # Westlands
    (-1.26150, 36.81800),   # Parklands
    (-1.26500, 36.82900),   # Limuru Road
    (-1.27000, 36.83500),   # Pangani
    (-1.27600, 36.82700),   # Ngara
    (-1.28200, 36.82300),   # Moi Avenue
]
STOPS = {2: 40, 5: 25}       # waypoint index -> seconds parked there
DEAD_ZONE = (3, 4)           # between these waypoints there is no coverage (an underpass), if enabled


def haversine_m(a, b):
    r = 6371000.0
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def bearing(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


class Vehicle:
    def __init__(self, speed_kph=38.0):
        self.leg, self.pos, self.cruise = 0, ROUTE[0], speed_kph
        self.speed, self.heading, self.parked_until = 0.0, 0.0, 0.0

    def step(self, dt, now):
        if now < self.parked_until:
            self.speed = 0.0
            return
        a, b = ROUTE[self.leg], ROUTE[(self.leg + 1) % len(ROUTE)]
        self.heading = bearing(self.pos, b)
        self.speed = max(5.0, self.cruise + random.uniform(-6, 6))
        move = self.speed / 3.6 * dt
        left = haversine_m(self.pos, b)
        if move >= left:
            self.pos = b
            self.leg = (self.leg + 1) % len(ROUTE)
            if self.leg in STOPS:
                self.parked_until = now + STOPS[self.leg]
            return
        f = move / left
        self.pos = (self.pos[0] + (b[0] - self.pos[0]) * f, self.pos[1] + (b[1] - self.pos[1]) * f)


# ---------------------------------------------------------------- eSIM (eUICC)
class EUICC:
    """Simulated eUICC. Identifiers are fake: EID starts with 89 049 (eUICC range) then SIMULATED digits."""
    def __init__(self, has_profile=False):
        self.eid = '89049032' + ''.join(random.choice('0123456789') for _ in range(24))
        self.profiles = []
        if has_profile:
            self._install()
        self.download_started = None

    def _install(self):
        iccid = '89254' + ''.join(random.choice('0123456789') for _ in range(14))   # 89 = telecom, 254 = Kenya
        self.profiles = [{'iccid': iccid, 'operator': 'Demo IoT operator (simulated)', 'state': 'enabled'}]

    @property
    def enabled(self):
        return next((p for p in self.profiles if p['state'] == 'enabled'), None)

    def set_enabled(self, on):
        for p in self.profiles:
            p['state'] = 'enabled' if on else 'disabled'


# ---------------------------------------------------------------- firmware state machine
STATES = ['OFF', 'BOOT', 'SIM_INIT', 'PROFILE_DOWNLOAD', 'NET_SEARCH', 'ATTACHED', 'NO_SERVICE', 'BROWNOUT']


class Retry(Exception):
    """Raised by a sink when a batch wasn't delivered: send it again later, not before `after` seconds."""
    def __init__(self, reason, after=None):
        super().__init__(reason)
        self.after = after


class Rejected(Exception):
    """Raised by a sink when the server will never accept some pings, so they're dropped instead of resent.
    event_ids None means the whole batch."""
    def __init__(self, reason, event_ids=None):
        super().__init__(reason)
        self.event_ids = event_ids


class Tracker:
    BOOT_S, SIM_S, DOWNLOAD_S, SEARCH_S, TTFF_S = 2.5, 1.5, 8.0, 5.0, 22.0
    PING_MOVING_S, PING_PARKED_S, UPLOAD_EVERY_S, BATCH_MAX = 5.0, 30.0, 15.0, 500
    BACKOFF_MIN_S, BACKOFF_MAX_S = 2.0, 60.0
    CAPACITY_MAH = 600.0

    def __init__(self, vehicle_id='trk-0001', sink=None, dead_zone=True):
        if not VEHICLE_ID.fullmatch(vehicle_id):
            raise ValueError(f"vehicle id must be 1-64 letters, digits, '-', '_' or '.', got {vehicle_id!r}")
        self.vehicle_id = vehicle_id
        self.sink = sink                      # callable(batch) -> True once acknowledged; False or Retry: resend later; Rejected: drop
        self.dead_zone = dead_zone
        self.lock = threading.RLock()
        self.vehicle = Vehicle()
        self.esim = EUICC(has_profile=False)
        self.state, self.state_since = 'OFF', time.monotonic()
        self.powered, self.usb, self.coverage_forced_off = False, False, False
        self.battery_mah = 0.78 * self.CAPACITY_MAH
        self.gnss_on_since, self.fix, self.sats, self.hdop = None, False, 0, 99.0
        self.rsrp = None
        self.buffer = collections.deque()
        self.sent = self.acked = self.recorded = self.rejected = self.failed = 0
        self.last_ping = self.last_upload = 0.0
        self.backoff, self.retry_at = 0.0, 0.0
        self.uplinking_until = 0.0
        self.events = collections.deque(maxlen=60)
        self.track = collections.deque(maxlen=400)   # (lat, lon, delivered?)
        self.log('Tracker built. Press the power key to start.')

    # ---------------------------------------------------------- helpers
    def log(self, msg):
        self.events.appendleft({'t': datetime.datetime.now().strftime('%H:%M:%S'), 'msg': msg})

    def goto(self, state, msg=None):
        if state != self.state:
            self.state, self.state_since = state, time.monotonic()
            self.log(msg or f'-> {state}')

    @property
    def voltage(self):
        soc = self.battery_mah / self.CAPACITY_MAH
        return 3.3 + 0.9 * soc ** 0.8          # rough LiPo curve: 3.3 V empty, 4.2 V full

    @property
    def in_dead_zone(self):
        return self.dead_zone and self.vehicle.leg == DEAD_ZONE[0]

    @property
    def coverage(self):
        return not self.coverage_forced_off and not self.in_dead_zone

    def current_ma(self):
        if not self.powered:
            return 0.002
        ma = 8.0                                  # application core + PSM/eDRX idle average
        if self.gnss_on_since is not None:
            ma += 25.0                            # GNSS tracking
        if self.state in ('NET_SEARCH', 'PROFILE_DOWNLOAD'):
            ma += 60.0
        if time.monotonic() < self.uplinking_until:
            ma += 190.0                           # LTE-M transmit burst
        return ma

    # ---------------------------------------------------------- controls
    def control(self, action):
        with self.lock:
            if action == 'power':
                if self.powered:
                    self.powered = False; self.gnss_on_since = None; self.fix = False; self.rsrp = None
                    self.goto('OFF', 'Power key: shutting down (buffer kept in flash: %d pings)' % len(self.buffer))
                elif self.voltage > 3.45 or self.usb:
                    self.powered = True; self.goto('BOOT', 'Power key: booting BG95 (QuecOpen app)')
                else:
                    self.log('Power key: battery too low to start')
            elif action == 'usb':
                self.usb = not self.usb
                self.log('USB-C ' + ('connected: charging (CHG LED on)' if self.usb else 'disconnected'))
            elif action == 'coverage':
                self.coverage_forced_off = not self.coverage_forced_off
                self.log('Coverage ' + ('lost (entering tunnel)' if self.coverage_forced_off else 'restored'))
            elif action == 'esim':
                if not self.esim.profiles:
                    self.log('eSIM: no profile installed yet')
                else:
                    on = self.esim.enabled is None
                    self.esim.set_enabled(on)
                    self.log('eSIM profile ' + ('enabled' if on else 'disabled: modem loses network'))
            elif action == 'drain':
                self.battery_mah = 0.012 * self.CAPACITY_MAH
                self.log('Battery drained to 1 % (test): watch for brown-out')
            elif action == 'deadzone':
                self.dead_zone = not self.dead_zone
                self.log('Route dead zone ' + ('on' if self.dead_zone else 'off'))
            else:
                raise ValueError(action)

    # ---------------------------------------------------------- main tick
    def tick(self, dt):
        if self.advance(dt):
            self.upload()

    def advance(self, dt):
        """Run the firmware for dt seconds. Returns True when a batch is due for upload."""
        with self.lock:
            now = time.monotonic()
            self.vehicle.step(dt, now)
            # power
            self.battery_mah -= self.current_ma() * dt / 3600.0
            if self.usb:
                self.battery_mah += 450.0 * dt / 3600.0 * (1.0 if self.battery_mah < 0.9 * self.CAPACITY_MAH else 0.3)
            self.battery_mah = min(max(self.battery_mah, 0.0), self.CAPACITY_MAH)
            if self.powered and self.voltage < 3.32 and not self.usb:
                self.powered = False; self.gnss_on_since = None; self.fix = False; self.rsrp = None
                self.goto('BROWNOUT', 'Brown-out: VBAT below 3.3 V, modem off')
            if not self.powered:
                return False
            age = now - self.state_since
            s = self.state
            if s in ('OFF', 'BROWNOUT'):
                self.goto('BOOT')
            elif s == 'BOOT' and age > self.BOOT_S:
                self.gnss_on_since = now
                self.goto('SIM_INIT', 'Boot OK. GNSS on (cold start). Reading eUICC EID %s' % self.esim.eid[:12] + '...')
            elif s == 'SIM_INIT' and age > self.SIM_S:
                if not self.esim.profiles:
                    self.goto('PROFILE_DOWNLOAD', 'eSIM: no operational profile -> requesting one (SGP.32 flow, simulated)')
                else:
                    self.goto('NET_SEARCH', 'eSIM profile %s active -> searching LTE-M' % self.esim.enabled['iccid'] if self.esim.enabled else 'eSIM profile disabled')
            elif s == 'PROFILE_DOWNLOAD' and age > self.DOWNLOAD_S:
                self.esim._install()
                self.goto('NET_SEARCH', 'eSIM: profile ICCID %s downloaded and enabled' % self.esim.enabled['iccid'])
            elif s == 'NET_SEARCH':
                if self.esim.enabled and self.coverage and age > self.SEARCH_S:
                    self.rsrp = random.randint(-105, -85)
                    self.goto('ATTACHED', 'Attached to LTE-M, RSRP %d dBm' % self.rsrp)
            elif s == 'ATTACHED':
                if not self.esim.enabled or not self.coverage:
                    self.rsrp = None
                    self.goto('NO_SERVICE', 'No service (%s): buffering pings' % ('profile disabled' if not self.esim.enabled else 'no coverage'))
                else:
                    self.rsrp = max(-120, min(-70, (self.rsrp or -95) + random.randint(-2, 2)))
            elif s == 'NO_SERVICE':
                if self.esim.enabled and self.coverage:
                    self.goto('NET_SEARCH', 'Coverage back: re-attaching')
            # GNSS
            if self.gnss_on_since is not None:
                t = now - self.gnss_on_since
                self.sats = min(11, int(t / 2.2)) if not self.fix else max(6, min(12, self.sats + random.choice((-1, 0, 0, 1))))
                if not self.fix and t > self.TTFF_S:
                    self.fix = True
                    self.log('GNSS fix after %.0f s (%d satellites)' % (t, self.sats))
                self.hdop = round(0.8 + 6.0 / max(self.sats, 1), 1) if self.fix else 99.0
            # record pings
            interval = self.PING_MOVING_S if self.vehicle.speed > 0 else self.PING_PARKED_S
            if self.fix and now - self.last_ping >= interval:
                self.last_ping = now
                self.record()
            # upload, unless backing off after a failure
            due = (self.state == 'ATTACHED' and len(self.buffer) > 0 and now >= self.retry_at
                   and (now - self.last_upload >= self.UPLOAD_EVERY_S or len(self.buffer) >= 50))
            if due:
                self.last_upload = now
            return due

    def record(self):
        lat, lon = self.vehicle.pos
        jitter = 2.5e-6 * self.hdop
        ping = {
            'v': 1,
            'event_id': str(uuid.uuid7()),
            'vehicle_id': self.vehicle_id,
            'recorded_at': datetime.datetime.now(datetime.UTC).isoformat(timespec='microseconds').replace('+00:00', 'Z'),
            'lat': round(lat + random.uniform(-jitter, jitter), 6),
            'lon': round(lon + random.uniform(-jitter, jitter), 6),
            'speed_kph': round(self.vehicle.speed, 1),
            'heading': round(self.vehicle.heading, 1) % 360,   # 359.96 rounds to 360.0, which isn't a heading
        }
        self.buffer.append(ping)
        self.recorded += 1
        self.track.append([ping['lat'], ping['lon'], False, ping['event_id']])   # lat, lon, delivered, id

    def upload(self):
        """Send the oldest buffered pings. The sink runs outside the lock because it may wait on the network,
        and the viewer must keep reading state. Only the tick thread adds pings, so the batch stays at the
        front of the buffer."""
        with self.lock:
            batch = list(self.buffer)[: self.BATCH_MAX]
            self.uplinking_until = time.monotonic() + 1.2
            self.sent += len(batch)
        ok, after, drop, why = False, None, None, 'not acknowledged'
        try:
            ok = self.sink(batch) if self.sink else True
        except Rejected as e:
            drop, why = e.event_ids or {p['event_id'] for p in batch}, e
        except Exception as e:   # Retry, or a sink bug: either way the pings stay buffered and are resent
            after, why = getattr(e, 'after', None), e
        with self.lock:
            if ok:
                for _ in batch:
                    self.buffer.popleft()
                self.acked += len(batch)
                self.backoff = 0.0
                ids = {p['event_id'] for p in batch}
                for pt in self.track:
                    if pt[3] in ids:
                        pt[2] = True
                self.log('Uplink: %d pings acknowledged%s' % (len(batch), ' (backlog flushed)' if len(batch) > 3 else ''))
            elif drop:
                held = len(self.buffer)
                self.buffer = collections.deque(p for p in self.buffer if p['event_id'] not in drop)
                self.rejected += held - len(self.buffer)
                self.log('Uplink refused %d pings for good (%s): dropped' % (held - len(self.buffer), why))
            else:
                self.failed += 1
                self.backoff = min(self.BACKOFF_MAX_S, max(self.BACKOFF_MIN_S, self.backoff * 2))
                wait = max(self.backoff, after or 0.0)
                self.retry_at = time.monotonic() + wait
                self.log('Uplink failed (%s): retrying the same %d pings in %.0f s' % (why, len(batch), wait))

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            soc = self.battery_mah / self.CAPACITY_MAH
            net_led = {'ATTACHED': 'attached', 'NET_SEARCH': 'searching', 'PROFILE_DOWNLOAD': 'searching',
                       'NO_SERVICE': 'searching'}.get(self.state, 'off')
            if now < self.uplinking_until:
                net_led = 'data'
            lat, lon = self.vehicle.pos
            return {
                'vehicle_id': self.vehicle_id, 'state': self.state, 'powered': self.powered,
                'state_age_s': round(now - self.state_since, 1),
                'battery': {'percent': round(soc * 100, 1), 'voltage': round(self.voltage, 2), 'charging': self.usb,
                            'current_ma': round(self.current_ma(), 1)},
                'esim': {'eid': self.esim.eid, 'profiles': self.esim.profiles,
                         'downloading': self.state == 'PROFILE_DOWNLOAD'},
                'network': {'rat': 'LTE-M' if self.state == 'ATTACHED' else None, 'rsrp_dbm': self.rsrp,
                            'coverage': self.coverage, 'dead_zone_route': self.dead_zone, 'in_dead_zone': self.in_dead_zone},
                'gnss': {'on': self.gnss_on_since is not None, 'fix': self.fix, 'sats': self.sats, 'hdop': self.hdop},
                'position': {'lat': round(lat, 6), 'lon': round(lon, 6), 'speed_kph': round(self.vehicle.speed, 1),
                             'heading': round(self.vehicle.heading, 1)},
                'uplink': {'to': str(self.sink) if self.sink else 'nowhere', 'buffered': len(self.buffer),
                           'recorded': self.recorded, 'sent': self.sent, 'acked': self.acked,
                           'rejected': self.rejected, 'failed': self.failed},
                'leds': {'net': net_led, 'chg': self.usb and soc < 0.995},
                'route': ROUTE, 'track': [t[:3] for t in list(self.track)[-200:]],
                'last_ping': self.buffer[-1] if self.buffer else None,
                'events': list(self.events)[:25],
            }
