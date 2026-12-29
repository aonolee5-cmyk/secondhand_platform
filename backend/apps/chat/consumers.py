import json
import re

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.contrib.auth import get_user_model
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken

from .models import Message


class ChatConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.room_name = self.scope['url_route']['kwargs']['room_name']
        self.group = None
        if not re.fullmatch(r'[1-9][0-9]{0,17}_[1-9][0-9]{0,17}', self.room_name):
            return await self.close(code=4403)
        await self.accept()

    async def disconnect(self, close_code):
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)

    @database_sync_to_async
    def authenticate(self, token):
        jwt = JWTAuthentication()
        user = jwt.get_user(jwt.get_validated_token(token))
        first, second = map(int, self.room_name.split('_'))
        if first >= second or user.pk not in (first, second):
            return False
        self.sender_id = user.pk
        self.receiver_id = second if user.pk == first else first
        return get_user_model().objects.filter(pk=self.receiver_id, is_active=True).exists()

    async def receive(self, text_data=None, bytes_data=None):
        try:
            data = json.loads(text_data)
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, TypeError):
            return await self.close(code=4400)

        if self.group is None:
            token = data.get('token')
            try:
                if not isinstance(token, str) or not await self.authenticate(token):
                    return await self.close(code=4403)
            except (InvalidToken, AuthenticationFailed):
                return await self.close(code=4401)
            self.group = f'chat_{self.room_name}'
            await self.channel_layer.group_add(self.group, self.channel_name)
            return await self.send(text_data=json.dumps({'type': 'ready'}))

        message = data.get('message')
        if not isinstance(message, str) or not message.strip() or len(message) > 4000:
            return await self.close(code=4400)
        await database_sync_to_async(Message.objects.create)(
            sender_id=self.sender_id, receiver_id=self.receiver_id,
            content=message, room_name=self.room_name
        )
        await self.channel_layer.group_send(self.group, {
            'type': 'chat_message', 'message': message, 'sender_id': self.sender_id
        })

    async def chat_message(self, event):
        await self.send(text_data=json.dumps(event))
