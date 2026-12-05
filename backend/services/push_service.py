"""Push notifications through Apple's push service (APNs), so a phone hears about a new chat
message or a new event in a category its owner picked, even when the app is closed.

Off unless the server has a push key: APNS_AUTH_KEY (the .p8 key's text; on App Engine it comes from
the `apns-auth-key` secret, see services/api_keys.py) and APNS_KEY_ID. Without them nothing is sent,
and the app works as before. Sending is best effort: a failed push is logged and never fails the
message or event that caused it.
"""
import logging
import os
import threading
import time
from datetime import timezone

log = logging.getLogger(__name__)

TEAM_ID = "M76UVM926F"                      # Apple Developer team that owns the app
DEFAULT_TOPIC = "com.anantkatiyar.Partner"  # the app's bundle ID
HOSTS = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}

SENT, GONE, FAILED = "sent", "gone", "failed"

# The app's category names (ios/Partner/Models/Models.swift, ActivityCategory.title).
CATEGORY_TITLES = {
    "sports": "Club Sports", "outdoors": "Outdoors", "wellness": "Health & Wellness", "cultural": "Cultural",
    "arts": "Arts & Performance", "music": "Music", "academic": "Academic", "career": "Career & Professional",
    "tech": "Tech & Engineering", "service": "Service & Volunteering", "greek": "Greek Life",
    "faith": "Faith & Spiritual", "gaming": "Gaming", "social": "Food & Social",
}

MAX_BODY = 178
# A new event notifies at most this many interested accounts, so one post can't fan out without limit.
MAX_INTEREST_RECIPIENTS = 300


class ApnsSender:
    """Sends one notification to one phone over HTTP/2, with a token-based (JWT) login that's reused
    for 40 minutes (Apple allows up to an hour and refuses refreshing more than every 20)."""

    TOKEN_LIFETIME = 40 * 60

    def __init__(self, auth_key, key_id, team_id=TEAM_ID, topic=DEFAULT_TOPIC, client=None, clock=time.time):
        self._auth_key = auth_key
        self._key_id = key_id
        self._team_id = team_id
        self._topic = topic
        self._client = client
        self._clock = clock
        self._token = None
        self._token_made_at = 0
        self._lock = threading.Lock()

    @classmethod
    def from_environment(cls):
        """None (push off) unless APNS_AUTH_KEY and APNS_KEY_ID are set."""
        key, key_id = os.environ.get("APNS_AUTH_KEY"), os.environ.get("APNS_KEY_ID")
        if not key or not key_id:
            log.info("No APNS_AUTH_KEY / APNS_KEY_ID: push notifications are off.")
            return None
        return cls(key.replace("\\n", "\n"), key_id, team_id=os.environ.get("APNS_TEAM_ID", TEAM_ID),
                   topic=os.environ.get("APNS_TOPIC", DEFAULT_TOPIC))

    @property
    def client(self):
        if self._client is None:
            import httpx  # only needed when push is on
            self._client = httpx.Client(http2=True, timeout=5.0)
        return self._client

    def _provider_token(self):
        with self._lock:
            now = self._clock()
            if self._token is None or now - self._token_made_at > self.TOKEN_LIFETIME:
                import jwt
                self._token = jwt.encode({"iss": self._team_id, "iat": int(now)}, self._auth_key,
                                         algorithm="ES256", headers={"kid": self._key_id})
                self._token_made_at = now
            return self._token

    def send(self, token, environment, payload, collapse_id=None):
        """SENT, GONE (the token is no longer valid: forget it) or FAILED."""
        headers = {
            "authorization": f"bearer {self._provider_token()}",
            "apns-topic": self._topic,
            "apns-push-type": "alert",
            "apns-priority": "10",
        }
        if collapse_id:
            headers["apns-collapse-id"] = collapse_id[:64]
        url = f"{HOSTS.get(environment, HOSTS['production'])}/3/device/{token}"
        try:
            response = self.client.post(url, json=payload, headers=headers)
        except Exception as e:  # noqa: BLE001 - network trouble: log and move on
            log.warning("APNs unreachable (%s)", type(e).__name__)
            return FAILED
        if response.status_code == 200:
            return SENT
        reason = _reason(response)
        if response.status_code == 410 or reason in ("BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"):
            return GONE
        log.warning("APNs refused a push: %s %s", response.status_code, reason)
        return FAILED


def _reason(response):
    try:
        return response.json().get("reason")
    except ValueError:
        return None


def _clip(text, limit=MAX_BODY):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _when(start_time):
    """"Sat, Dec 6 at 7:00 PM" in Davis time (falls back to UTC if the time zone data is missing)."""
    try:
        from zoneinfo import ZoneInfo
        local = start_time.astimezone(ZoneInfo("America/Los_Angeles"))
    except Exception:  # noqa: BLE001
        local = start_time.astimezone(timezone.utc)
    return f"{local:%a, %b} {local.day} at {local:%I:%M %p}".replace(" 0", " ")


def message_payload(event, message):
    first = (message.sender_name.split() or ["Someone"])[0]
    return {
        "aps": {"alert": {"title": _clip(event.title, 60), "body": _clip(f"{first}: {message.text}")},
                "sound": "default", "thread-id": f"event-{event.id}"},
        "type": "message", "event_id": event.id,
    }


def event_payload(event):
    category = CATEGORY_TITLES.get(event.category, event.category.capitalize())
    return {
        "aps": {"alert": {"title": f"New {category} event", "body": _clip(f"{event.title} · {_when(event.start_time)}")},
                "sound": "default", "thread-id": f"category-{event.category}"},
        "type": "event", "event_id": event.id,
    }


class NotificationService:
    """Decides who hears about what. `sender` is None when push is off: then nothing is sent."""

    def __init__(self, devices, users, sender):
        self._devices = devices
        self._users = users
        self._sender = sender

    @property
    def enabled(self):
        return self._sender is not None

    def message_posted(self, event, message, member_ids):
        """Everyone in the plan's chat except whoever wrote it."""
        recipients = [i for i in dict.fromkeys(member_ids) if i and i != message.sender_id]
        self._send(recipients, message_payload(event, message), collapse_id=message.id)

    def event_created(self, event):
        """Accounts that picked the event's category, except the host."""
        if not self.enabled:
            return
        try:
            interested = self._users.user_ids_interested_in(event.category, MAX_INTEREST_RECIPIENTS + 1)
        except Exception:  # noqa: BLE001
            log.exception("Couldn't look up who is interested in %s", event.category)
            return
        recipients = [i for i in interested if i != event.host_id][:MAX_INTEREST_RECIPIENTS]
        self._send(recipients, event_payload(event), collapse_id=f"event-{event.id}")

    def _send(self, user_ids, payload, collapse_id=None):
        if not self.enabled or not user_ids:
            return
        try:
            devices = self._devices.devices_for(user_ids)
        except Exception:  # noqa: BLE001
            log.exception("Couldn't load devices for a push")
            return
        for device in devices:
            if self._sender.send(device.token, device.environment, payload, collapse_id=collapse_id) == GONE:
                try:
                    self._devices.remove(device.token)
                except Exception:  # noqa: BLE001
                    log.exception("Couldn't forget an invalid push token")
