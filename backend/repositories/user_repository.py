"""Signed-in users. Written once per sign-in (POST /api/auth/sign-in), never on
normal requests, so sign-in adds almost nothing to Datastore usage."""
import threading
from dataclasses import replace

from google.cloud import datastore

from models import USER_KIND, User


class UserRepository:
    def __init__(self, client=None, namespace=None):
        self._client = client
        self._namespace = namespace

    @property
    def client(self):
        if self._client is None:
            self._client = datastore.Client(namespace=self._namespace)
        return self._client

    def record_sign_in(self, user_id, email, name, picture_url, now):
        """Creates the user on first sign-in, otherwise refreshes their details."""
        key = self.client.key(USER_KIND, user_id)
        with self.client.transaction():
            existing = self.client.get(key)
            created_at = existing["created_at"] if existing is not None else now
            display_name = existing.get("display_name") if existing is not None else None
            saved = list(existing.get("saved_event_ids") or []) if existing is not None else []
            interests = list(existing.get("interests") or []) if existing is not None else []
            user = User(id=user_id, email=email, name=name, picture_url=picture_url,
                        created_at=created_at, last_sign_in_at=now, display_name=display_name,
                        saved_event_ids=saved, interests=interests)
            entity = datastore.Entity(key=key)
            entity.update(user.to_entity_properties())
            self.client.put(entity)
        return user

    def get(self, user_id):
        entity = self.client.get(self.client.key(USER_KIND, user_id))
        return User.from_entity(entity) if entity is not None else None

    def set_display_name(self, user_id, display_name, now, email="", name=""):
        """Saves the name chosen in the app. Creates the user if they haven't been saved yet."""
        return self._update(user_id, now, email, name, lambda user: replace(user, display_name=display_name))

    def set_saved(self, user_id, event_id, saved, now, email="", name=""):
        """Adds or removes one saved event (idempotent). Returns the user."""
        return self._update(user_id, now, email, name, lambda user: with_saved(user, event_id, saved))

    def set_interests(self, user_id, interests, now, email="", name=""):
        """Replaces the categories picked in the app's profile. Returns the user."""
        return self._update(user_id, now, email, name, lambda user: replace(user, interests=list(interests)))

    def user_ids_interested_in(self, category, limit):
        """Accounts that picked `category`: one keys-only query on the built-in index for `interests`."""
        query = self.client.query(kind=USER_KIND)
        query.add_filter(filter=datastore.query.PropertyFilter("interests", "=", category))
        query.keys_only()
        return [str(entity.key.id_or_name) for entity in query.fetch(limit=limit)]

    def _update(self, user_id, now, email, name, change):
        key = self.client.key(USER_KIND, user_id)
        with self.client.transaction():
            existing = self.client.get(key)
            user = (User.from_entity(existing) if existing is not None
                    else User(id=user_id, email=email, name=name, picture_url=None, created_at=now, last_sign_in_at=now))
            user = change(user)
            entity = datastore.Entity(key=key)
            entity.update(user.to_entity_properties())
            self.client.put(entity)
        return user


# A list property on one entity; plenty for "saved for later", and well under Datastore's limits.
MAX_SAVED_EVENTS = 500


def with_saved(user, event_id, saved):
    ids = [i for i in user.saved_event_ids if i != event_id]
    if saved:
        ids.append(event_id)
    return replace(user, saved_event_ids=ids[-MAX_SAVED_EVENTS:])


class InMemoryUserRepository:
    """DEVELOPMENT ONLY (EVENT_STORE=memory) and tests."""

    def __init__(self):
        self._users = {}
        self._lock = threading.Lock()

    def record_sign_in(self, user_id, email, name, picture_url, now):
        with self._lock:
            existing = self._users.get(user_id)
            user = (replace(existing, email=email, name=name, picture_url=picture_url, last_sign_in_at=now)
                    if existing else User(user_id, email, name, picture_url, now, now))
            self._users[user_id] = user
        return user

    def get(self, user_id):
        with self._lock:
            return self._users.get(user_id)

    def set_display_name(self, user_id, display_name, now, email="", name=""):
        return self._update(user_id, now, email, name, lambda user: replace(user, display_name=display_name))

    def set_saved(self, user_id, event_id, saved, now, email="", name=""):
        return self._update(user_id, now, email, name, lambda user: with_saved(user, event_id, saved))

    def set_interests(self, user_id, interests, now, email="", name=""):
        return self._update(user_id, now, email, name, lambda user: replace(user, interests=list(interests)))

    def user_ids_interested_in(self, category, limit):
        with self._lock:
            return [u.id for u in self._users.values() if category in u.interests][:limit]

    def _update(self, user_id, now, email, name, change):
        with self._lock:
            user = change(self._users.get(user_id) or User(user_id, email, name, None, now, now))
            self._users[user_id] = user
        return user
