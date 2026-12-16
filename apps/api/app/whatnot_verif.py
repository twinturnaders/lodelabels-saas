import base64
import hmac
import hashlib
import json


class VerificationError(Exception):
    pass


def candidate_keys(secret: str) -> list[bytes]:
    """Derive candidate signing keys from the dashboard secret.

    Whatnot secrets appear in two formats: base64 (docs format) and hex.
    A hex-looking string is also valid base64, so we derive both and let
    the signature check decide. Padding is tolerated if it got stripped.
    """
    raw = secret.strip().strip('"\'')
    if raw.startswith("wn_wh_"):
        raw = raw[6:]
    keys = []
    padded = raw + "=" * (-len(raw) % 4)      # tolerate missing base64 padding
    try:
        keys.append(base64.b64decode(padded, validate=True))
    except Exception:
        pass
    try:
        keys.append(bytes.fromhex(raw))
    except ValueError:
        pass
    out = []
    for k in keys:                            # dedupe, preserve order
        if k and k not in out:
            out.append(k)
    if not out:
        raise VerificationError(
            "WHATNOT_WEBHOOK_SECRET is neither valid base64 nor hex — "
            "check .env for truncation, quotes, or an inline comment."
        )
    return out


def verify(raw_body: bytes, headers: dict, keys: list[bytes], now: float) -> dict:
    """Standard Webhooks verification: HMAC-SHA256 over
    '{webhook-id}.{webhook-timestamp}.{raw body}', base64-encoded,
    compared in constant time against any 'v1,' entry in the header.
    Returns the parsed payload on success, raises VerificationError otherwise.
    """
    msg_id = headers.get("webhook-id")
    ts = headers.get("webhook-timestamp")
    sigs = headers.get("webhook-signature")
    if not (msg_id and ts and sigs):
        raise VerificationError("missing webhook headers")
    try:
        ts_int = int(ts)
    except ValueError:
        raise VerificationError("bad timestamp")
    if abs(now - ts_int) > 300:
        raise VerificationError("timestamp outside 5-minute tolerance")

    signed = f"{msg_id}.{ts}.".encode() + raw_body
    entries = [e[3:] for e in sigs.split(" ") if e.startswith("v1,")]
    for key in keys:
        expected = base64.b64encode(hmac.digest(key, signed, hashlib.sha256)).decode()
        if any(hmac.compare_digest(e, expected) for e in entries):
            return json.loads(raw_body)
    raise VerificationError("no matching signature")