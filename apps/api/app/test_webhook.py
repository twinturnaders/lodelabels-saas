import hmac, base64, time, uuid, json, os, urllib.request

# Load YOUR real secret (env var, else .env) — not the docs example
raw = os.environ.get("WHATNOT_WEBHOOK_SECRET", "")
if not raw:
    for line in open(".env"):
        if line.startswith("WHATNOT_WEBHOOK_SECRET="):
            raw = line.split("=", 1)[1].strip().strip('"\'')
raw = raw.removeprefix("wn_wh_")
try:
    key = bytes.fromhex(raw)
except ValueError:
    key = base64.b64decode(raw + "=" * (-len(raw) % 4))

payload = {
    "type": "orders.created",
    "timestamp": "2026-11-11T12:00:00.000Z",
    "data": {"id": f"ord_test_{uuid.uuid4().hex[:8]}",
             "buyer": {"username": "twinturnaders"}},
    "version": "v2",
    "seller_id": "seller_123",
}
body = json.dumps(payload, separators=(",", ":")).encode()
wid, ts = str(uuid.uuid4()), str(int(time.time()))
sig = base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + body, "sha256").digest()).decode()

req = urllib.request.Request(
    "https://lodelabels.org/webhooks/whatnot", data=body, method="POST",
    headers={"Content-Type": "application/json", "webhook-id": wid,
             "webhook-timestamp": ts, "webhook-signature": f"v1,{sig}"})
try:
    with urllib.request.urlopen(req) as r:
        print("STATUS:", r.status, "| FINAL URL:", r.geturl())
        print("BODY:", r.read().decode()[:300])
except urllib.error.HTTPError as e:
    print("FAILED:", e.code, e.read().decode()[:300])