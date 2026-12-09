"""Push notifications: phones and interests on the account (PUT/DELETE /api/me/devices, PUT /api/me/interests),
who gets a push for a chat message or a new event, and the APNs sender itself."""
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from conftest import FIXED_NOW, as_user, signed_in, user_id
from main import create_app
from models import Device
from repositories.device_repository import InMemoryDeviceRepository
from repositories.user_repository import InMemoryUserRepository
from services.auth_service import AuthService
from services.event_service import EventService
from services.push_service import GONE, SENT, ApnsSender, NotificationService, event_payload
from test_attendees_api import create, join

TOKEN = {name: f"{i:x}" * 64 for i, name in enumerate(["avery", "maya", "sam", "jo", "kai"], start=1)}


class FakeSender:
    """Records pushes instead of calling Apple. Tokens in `gone` answer GONE, like an uninstalled app."""

    def __init__(self):
        self.sent = []
        self.gone = set()

    def send(self, token, environment, payload, collapse_id=None):
        self.sent.append((token, environment, payload))
        return GONE if token in self.gone else SENT

    def recipients(self):
        return sorted(token for token, _, _ in self.sent)


@pytest.fixture
def push(repository):
    """(client signed in as the host Avery, fake sender, device repository)."""
    devices, users, sender = InMemoryDeviceRepository(), InMemoryUserRepository(), FakeSender()
    notifications = NotificationService(devices, users, sender)
    ticks = iter(range(10_000))
    service = EventService(repository, clock=lambda: FIXED_NOW + timedelta(seconds=next(ticks)), notifier=notifications)
    app = create_app(service, auth_service=AuthService(client_ids=[], dev_mode=True), user_repository=users,
                     device_repository=devices, push_sender=sender)
    return signed_in(app), sender, devices


def register(client, name, environment="production", interests=None):
    headers = as_user(name.capitalize())
    response = client.put(f"/api/me/devices/{TOKEN[name]}", json={"environment": environment}, headers=headers)
    assert response.status_code == 200
    if interests is not None:
        assert client.put("/api/me/interests", json={"interests": interests}, headers=headers).status_code == 200


def message(client, event_id, text, name=None):
    headers = as_user(name) if name else None
    response = client.post(f"/api/events/{event_id}/messages", json={"text": text}, headers=headers)
    assert response.status_code in (200, 201)
    return response


# MARK: Chat messages

def test_a_message_reaches_everyone_in_the_plan_but_the_sender(push):
    client, sender, _ = push
    for name in ("avery", "maya", "sam", "jo"):
        register(client, name)
    plan = create(client)
    join(client, plan["id"], name="Maya")
    join(client, plan["id"], name="Sam")

    message(client, plan["id"], "Running 5 min late", name="Maya")

    # Avery hosts, Sam joined; Maya wrote it; Jo isn't in the plan.
    assert sender.recipients() == sorted([TOKEN["avery"], TOKEN["sam"]])
    payload = sender.sent[0][2]
    assert payload["aps"]["alert"] == {"title": plan["title"], "body": "Maya: Running 5 min late"}
    assert payload["type"] == "message" and payload["event_id"] == plan["id"]
    assert payload["aps"]["thread-id"] == f"event-{plan['id']}"


def test_pending_requests_dont_get_chat_pushes(push):
    client, sender, _ = push
    register(client, "maya")
    plan = create(client, requires_approval=True)
    join(client, plan["id"], name="Maya")  # asked, not approved

    message(client, plan["id"], "Bring water")

    assert sender.sent == []


def test_resending_the_same_message_doesnt_push_twice(push):
    client, sender, _ = push
    register(client, "maya")
    plan = create(client)
    join(client, plan["id"], name="Maya")
    for _ in range(2):
        client.post(f"/api/events/{plan['id']}/messages", json={"text": "Hi", "client_id": "abc-1"})

    assert len(sender.sent) == 1


def test_join_lines_dont_push(push):
    client, sender, _ = push
    register(client, "avery")
    plan = create(client)
    join(client, plan["id"], name="Maya")  # adds "Maya joined the plan" to the chat

    assert sender.sent == []


# MARK: New events in a category you picked

def test_a_new_event_reaches_people_interested_in_its_category(push):
    client, sender, _ = push
    register(client, "maya", interests=["sports", "music"])
    register(client, "sam", interests=["tech"])
    register(client, "avery", interests=["sports"])  # the host isn't told about their own event

    event = create(client, category="sports", title="Pickup soccer")

    assert sender.recipients() == [TOKEN["maya"]]
    alert = sender.sent[0][2]["aps"]["alert"]
    assert alert["title"] == "New Club Sports event"
    assert alert["body"].startswith("Pickup soccer · ")
    assert sender.sent[0][2] == {**sender.sent[0][2], "type": "event", "event_id": event["id"]}


def test_event_time_is_shown_in_davis_time():
    event = type("E", (), {"category": "tech", "title": "Hack night", "id": "e1",
                           "start_time": datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc)})()
    assert event_payload(event)["aps"]["alert"]["body"] == "Hack night · Sat, Dec 5 at 7:00 PM"


def test_interests_survive_signing_in_again(push):
    client, sender, _ = push
    register(client, "maya", interests=["tech"])
    assert client.post("/api/auth/sign-in", headers=as_user("Maya")).status_code == 200

    create(client, category="tech")

    assert sender.recipients() == [TOKEN["maya"]]


# MARK: Devices

def test_each_phone_uses_its_own_apns_environment(push):
    client, sender, _ = push
    register(client, "maya", environment="sandbox", interests=["arts"])
    create(client, category="arts")
    assert sender.sent[0][1] == "sandbox"


def test_tokens_apple_rejects_are_forgotten(push):
    client, sender, devices = push
    register(client, "maya", interests=["arts"])
    sender.gone.add(TOKEN["maya"])

    create(client, category="arts")

    assert TOKEN["maya"] not in devices.devices


def test_signing_out_stops_pushes_and_only_your_own_phone_can_be_removed(push):
    client, sender, devices = push
    register(client, "maya", interests=["arts"])

    assert client.delete(f"/api/me/devices/{TOKEN['maya']}", headers=as_user("Sam")).get_json() == {"removed": False}
    assert client.delete(f"/api/me/devices/{TOKEN['maya']}", headers=as_user("Maya")).get_json() == {"removed": True}
    create(client, category="arts")
    assert sender.sent == []


def test_a_phone_moves_to_the_account_that_signed_in_last(push):
    client, _, devices = push
    register(client, "maya")
    client.put(f"/api/me/devices/{TOKEN['maya']}", json={}, headers=as_user("Sam"))
    assert devices.devices[TOKEN["maya"]].user_id == user_id("Sam")


@pytest.mark.parametrize("token, body", [
    ("not-hex", {}), ("ab", {}), (TOKEN["maya"], {"environment": "staging"}),
])
def test_bad_device_registrations_are_refused(push, token, body):
    client, _, _ = push
    assert client.put(f"/api/me/devices/{token}", json=body).status_code == 400


@pytest.mark.parametrize("body", [{}, {"interests": "sports"}, {"interests": ["Sports"]}, {"interests": [1]},
                                  {"interests": ["sports"] * 21}])
def test_bad_interests_are_refused(push, body):
    client, _, _ = push
    assert client.put("/api/me/interests", json=body).status_code == 400


def test_push_off_without_a_key_still_saves_settings(repository, monkeypatch):
    monkeypatch.delenv("APNS_AUTH_KEY", raising=False)
    app = create_app(EventService(repository, clock=lambda: FIXED_NOW),
                     auth_service=AuthService(client_ids=[], dev_mode=True), user_repository=InMemoryUserRepository(),
                     device_repository=InMemoryDeviceRepository())
    response = signed_in(app).put(f"/api/me/devices/{TOKEN['maya']}", json={"environment": "production"})
    assert response.status_code == 200 and response.get_json()["push_enabled"] is False


def test_a_failing_push_never_fails_the_message(push):
    client, sender, _ = push

    def broken(*args, **kwargs):
        raise RuntimeError("APNs is down")
    sender.send = broken
    register(client, "maya")
    plan = create(client)
    join(client, plan["id"], name="Maya")

    assert message(client, plan["id"], "Still works").status_code == 201


# MARK: The APNs sender

@pytest.fixture
def p8_key():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return key, pem.decode()


def apns(handler, pem, clock=lambda: 1_700_000_000):
    return ApnsSender(pem, "KEY123", team_id="TEAM456", topic="com.example.app",
                      client=httpx.Client(transport=httpx.MockTransport(handler)), clock=clock)


def test_sender_signs_in_to_apns_and_posts_to_the_right_host(p8_key):
    key, pem = p8_key
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200)

    result = apns(handler, pem).send("ab" * 32, "sandbox", {"aps": {"alert": "hi"}}, collapse_id="m1")

    assert result == SENT
    request = seen[0]
    assert str(request.url) == f"https://api.sandbox.push.apple.com/3/device/{'ab' * 32}"
    assert request.headers["apns-topic"] == "com.example.app"
    assert request.headers["apns-push-type"] == "alert"
    assert request.headers["apns-collapse-id"] == "m1"
    token = request.headers["authorization"].removeprefix("bearer ")
    assert jwt.get_unverified_header(token)["kid"] == "KEY123"
    claims = jwt.decode(token, key.public_key(), algorithms=["ES256"])
    assert claims == {"iss": "TEAM456", "iat": 1_700_000_000}


def test_sender_reuses_its_login_for_40_minutes(p8_key):
    _, pem = p8_key
    now = [1_700_000_000]
    tokens = []

    def handler(request):
        tokens.append(request.headers["authorization"])
        return httpx.Response(200)
    sender = apns(handler, pem, clock=lambda: now[0])
    sender.send("ab" * 32, "production", {})
    now[0] += 30 * 60
    sender.send("ab" * 32, "production", {})
    now[0] += 15 * 60
    sender.send("ab" * 32, "production", {})

    assert tokens[0] == tokens[1] != tokens[2]


@pytest.mark.parametrize("status, reason, expected", [
    (410, "Unregistered", GONE), (400, "BadDeviceToken", GONE), (403, "InvalidProviderToken", "failed"),
    (429, "TooManyRequests", "failed"),
])
def test_sender_reports_what_apns_said(p8_key, status, reason, expected):
    _, pem = p8_key
    sender = apns(lambda request: httpx.Response(status, json={"reason": reason}), pem)
    assert sender.send("ab" * 32, "production", {}) == expected


def test_push_is_off_without_a_key(monkeypatch):
    monkeypatch.delenv("APNS_AUTH_KEY", raising=False)
    monkeypatch.setenv("APNS_KEY_ID", "KEY123")
    assert ApnsSender.from_environment() is None


def test_devices_are_kept_per_token():
    devices = InMemoryDeviceRepository()
    devices.register(Device("aa" * 32, "u1", "production", FIXED_NOW))
    devices.register(Device("bb" * 32, "u1", "sandbox", FIXED_NOW))
    devices.register(Device("cc" * 32, "u2", "production", FIXED_NOW))
    assert sorted(d.token for d in devices.devices_for(["u1"])) == ["aa" * 32, "bb" * 32]
