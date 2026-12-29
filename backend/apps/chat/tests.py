import json
from unittest.mock import AsyncMock

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework_simplejwt.tokens import AccessToken

from .consumers import ChatConsumer
from .models import Message


class ChatPermissionsTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.sender = users.create(username='sender', mobile='13800000003')
        self.receiver = users.create(username='receiver', mobile='13800000004')
        self.other = users.create(username='other', mobile='13800000002')
        self.consumer = ChatConsumer()
        self.consumer.channel_layer = AsyncMock()
        self.consumer.channel_name = 'test'
        self.consumer.scope = {'url_route': {'kwargs': {
            'room_name': f'{self.sender.pk}_{self.receiver.pk}'
        }}}
        self.consumer.accept = AsyncMock()
        self.consumer.close = AsyncMock()
        self.consumer.send = AsyncMock()
        async_to_sync(self.consumer.connect)()

    def send(self, **payload):
        async_to_sync(self.consumer.receive)(json.dumps(payload))

    def test_outsider_cannot_join(self):
        self.send(token=str(AccessToken.for_user(self.other)))
        self.consumer.channel_layer.group_add.assert_not_called()
        self.consumer.close.assert_called_once()

    def test_identity_comes_from_token_and_room(self):
        self.send(token=str(AccessToken.for_user(self.sender)))
        self.send(message='你好', sender_id=self.other.pk, receiver_id=self.other.pk)
        message = Message.objects.get()
        self.assertEqual(message.sender, self.sender)
        self.assertEqual(message.receiver, self.receiver)
