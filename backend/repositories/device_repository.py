"""Phones that get push notifications, one entity per APNs device token.

The token is the key, so a phone that signs in to another account moves to that account instead of
being listed twice. Looking up an account's phones is a query on `user_id` (built-in index).
"""
import threading

from google.cloud import datastore

from models import DEVICE_KIND, Device

# An account rarely has more than a phone or two; this caps a runaway list.
MAX_DEVICES_PER_USER = 10


class DeviceRepository:
    def __init__(self, client=None, namespace=None):
        self._client = client
        self._namespace = namespace

    @property
    def client(self):
        if self._client is None:
            self._client = datastore.Client(namespace=self._namespace)
        return self._client

    def register(self, device):
        entity = datastore.Entity(key=self.client.key(DEVICE_KIND, device.token))
        entity.update(device.to_entity_properties())
        self.client.put(entity)
        return device

    def unregister(self, token, user_id):
        """Removes the phone if it belongs to `user_id` (signing out). Returns whether it was there."""
        key = self.client.key(DEVICE_KIND, token)
        with self.client.transaction():
            entity = self.client.get(key)
            if entity is None or entity.get("user_id") != user_id:
                return False
            self.client.delete(key)
        return True

    def remove(self, token):
        """Forgets a token APNs said is no longer valid (the app was deleted, for example)."""
        self.client.delete(self.client.key(DEVICE_KIND, token))

    def devices_for(self, user_ids):
        devices = []
        for user_id in dict.fromkeys(user_ids):
            query = self.client.query(kind=DEVICE_KIND)
            query.add_filter(filter=datastore.query.PropertyFilter("user_id", "=", user_id))
            devices.extend(Device.from_entity(e) for e in query.fetch(limit=MAX_DEVICES_PER_USER))
        return devices


class InMemoryDeviceRepository:
    """DEVELOPMENT ONLY (EVENT_STORE=memory) and tests."""

    def __init__(self):
        self.devices = {}
        self._lock = threading.Lock()

    def register(self, device):
        with self._lock:
            self.devices[device.token] = device
        return device

    def unregister(self, token, user_id):
        with self._lock:
            device = self.devices.get(token)
            if device is None or device.user_id != user_id:
                return False
            del self.devices[token]
        return True

    def remove(self, token):
        with self._lock:
            self.devices.pop(token, None)

    def devices_for(self, user_ids):
        wanted = set(user_ids)
        with self._lock:
            return [d for d in self.devices.values() if d.user_id in wanted]
