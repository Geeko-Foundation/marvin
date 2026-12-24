import json

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.layers import get_channel_layer
from django.conf import settings
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.models import Device

from .models import Message, Room
from .people import MARVIN, person


class ChatConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.user = self.scope["user"]
        self.room_id = self.scope["url_route"]["kwargs"]["room_id"]
        self.group = f"chat_{self.room_id}"

        if not self.user.is_authenticated or not await self.passed_two_step() or not await self.may_join():
            await self.close(code=4403)
            return

        # One group for the room, and one for this person, so leaving the room
        # can disconnect them without touching anyone else.
        self.user_group = f"{self.group}_user_{self.user.pk}"
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.channel_layer.group_add(self.user_group, self.channel_name)
        await self.accept()

        # Send recent history so late joiners see context. Marked as history so
        # the page does not raise a toast for notices people already saw.
        for msg in await self.recent_messages():
            await self.send(text_data=json.dumps({"type": "message", "history": True, **msg}))

    async def disconnect(self, code):
        await self.channel_layer.group_discard(self.group, self.channel_name)
        if hasattr(self, "user_group"):
            await self.channel_layer.group_discard(self.user_group, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        try:
            body = json.loads(text_data).get("body", "").strip()
        except (TypeError, ValueError):
            return
        if not body:
            return

        msg = await self.save_message(body[:4000])  # log first, then broadcast
        if msg is None:  # room was closed meanwhile
            await self.close(code=4410)
            return
        await self.channel_layer.group_send(self.group, {"type": "chat.message", **msg})

    # --- handlers for group events ---------------------------------------
    async def chat_message(self, event):
        event = {k: v for k, v in event.items() if k != "type"}
        await self.send(text_data=json.dumps({"type": "message", **event}))

    async def chat_kick(self, event):
        await self.send(text_data=json.dumps({"type": "left"}))
        await self.close(code=4403)

    async def chat_closed(self, event):
        await self.send(text_data=json.dumps({"type": "closed"}))
        await self.close(code=4410)

    # --- database helpers -------------------------------------------------
    @database_sync_to_async
    def passed_two_step(self):
        """The page is held back by TwoFactorMiddleware, which a socket does not go through."""
        if not settings.TWO_FACTOR_ENFORCED:
            return True
        device_id = self.scope["session"].get(DEVICE_ID_SESSION_KEY)
        device = device_id and Device.from_persistent_id(device_id)
        return bool(device) and device.user_id == self.user.pk

    @database_sync_to_async
    def may_join(self):
        return Room.objects.filter(
            pk=self.room_id, closed_at__isnull=True, members=self.user
        ).exists()

    @database_sync_to_async
    def save_message(self, body):
        if not Room.objects.filter(
            pk=self.room_id, closed_at__isnull=True, members=self.user
        ).exists():
            return None
        m = Message.objects.create(room_id=self.room_id, sender=self.user, body=body)
        return self.serialize(m)

    @database_sync_to_async
    def recent_messages(self, limit=50):
        qs = (
            Message.objects.filter(room_id=self.room_id)
            .select_related("sender__profile")
            .order_by("-created_at")[:limit]
        )
        return [self.serialize(m) for m in reversed(list(qs))]

    @staticmethod
    def serialize(m):
        return {
            "id": m.pk,
            **(MARVIN if m.is_system else person(m.sender)),
            "body": m.body,
            "is_system": m.is_system,
            "level": m.level,
            "created_at": m.created_at.isoformat(),
        }


def close_room(room):
    """Call from a view/admin action: closes the room and kicks everyone out."""
    room.close()
    async_to_sync(get_channel_layer().group_send)(
        f"chat_{room.pk}", {"type": "chat.closed"}
    )


def remove_from_room(room, user):
    """Take someone out of a room and disconnect them if they are in it now."""
    room.members.remove(user)
    async_to_sync(get_channel_layer().group_send)(
        f"chat_{room.pk}_user_{user.pk}", {"type": "chat.kick"}
    )
