"""Where the tracker's batches go. An uplink takes a batch (a list of ping v1 dicts) and returns True once it's
acknowledged, or raises firmware.Retry (send it again later) or firmware.Rejected (never send it again)."""
import http.client, json, os, urllib.error, urllib.request

from firmware import Rejected, Retry


class FileUplink:
    """Stand-in for the network: every batch is acknowledged and appended to a file, one JSON array per line."""
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path

    def __str__(self):
        return self.path

    def __call__(self, batch):
        append_line(self.path, json.dumps(batch, separators=(',', ':')))
        return True


class HttpUplink:
    """Posts each batch to fleet-stream's ingest API (POST /pings). Ingest replies 200 only once the batch is in
    its event log, so that's when the device may forget the pings. With ack_log, each acknowledged event_id is
    appended to that file, for fleet-stream's verify scripts."""
    PERMANENT = {400, 413, 415}   # the same batch would be refused again

    def __init__(self, url, ack_log=None, timeout=10.0):
        self.url, self.ack_log, self.timeout = url, ack_log, timeout
        if ack_log:
            os.makedirs(os.path.dirname(os.path.abspath(ack_log)), exist_ok=True)

    def __str__(self):
        return self.url

    def __call__(self, batch):
        body = json.dumps(batch, separators=(',', ':')).encode()
        req = urllib.request.Request(self.url, data=body, headers={'Content-Type': 'application/json'}, method='POST')
        try:
            urllib.request.urlopen(req, timeout=self.timeout).close()
        except urllib.error.HTTPError as e:
            with e:
                if e.code in self.PERMANENT:
                    raise Rejected(f'HTTP {e.code}', invalid_ids(e.read(), batch)) from None
                raise Retry(f'HTTP {e.code}', seconds(e.headers.get('Retry-After'))) from None
        except (OSError, http.client.HTTPException) as e:   # refused, reset, timed out
            raise Retry(str(e) or type(e).__name__) from None
        if self.ack_log:
            append_line(self.ack_log, '\n'.join(p['event_id'] for p in batch))
        return True


def invalid_ids(body, batch):
    """The event_ids of the pings a 400 lists as invalid, or None (the whole batch) when it lists none."""
    try:
        indexes = {p['index'] for p in json.loads(body).get('pings') or []}
        return {batch[i]['event_id'] for i in indexes if 0 <= i < len(batch)} or None
    except (ValueError, AttributeError, KeyError, TypeError):
        return None


def seconds(retry_after):
    try:
        return max(0.0, float(retry_after))
    except (TypeError, ValueError):
        return None   # absent, or an HTTP date (ingest sends seconds)


def append_line(path, text):
    with open(path, 'a', encoding='utf-8') as f:
        f.write(text + '\n')
