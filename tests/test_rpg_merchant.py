import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import disnake
from disnake.ui.action_row import normalize_components_to_dict

from app.modules.rpg_merchant import MerchantController


class MerchantScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def test_configured_channel_visit_is_restored_and_deleted_at_expiry(self):
        channel = Mock(spec=disnake.TextChannel)
        channel.id = 20
        channel.send = AsyncMock(return_value=SimpleNamespace(id=30))
        channel.permissions_for.return_value = disnake.Permissions(view_channel=True, send_messages=True)
        guild = SimpleNamespace(id=10, me=object(), get_channel=Mock(return_value=channel))
        saved = {}

        def remember(visit):
            saved[visit.guild_id] = visit

        storage = SimpleNamespace(
            get_merchant_visit=AsyncMock(side_effect=saved.get),
            save_merchant_visit=AsyncMock(side_effect=remember),
            get_channel=AsyncMock(return_value=channel.id),
        )
        message = SimpleNamespace(delete=AsyncMock())
        bot = SimpleNamespace(get_partial_messageable=Mock(return_value=SimpleNamespace(
            get_partial_message=Mock(return_value=message),
        )))
        controller = MerchantController(bot, storage)

        with patch("app.modules.rpg_merchant.random.randint", side_effect=[3600, 7200, 900]), patch(
            "app.modules.rpg_merchant.time.time", return_value=100,
        ) as clock:
            await controller._check_guild(guild)
            self.assertEqual(saved[10].next_at, 3700)
            channel.send.assert_not_awaited()

            clock.return_value = 3700
            await controller._check_guild(guild)
            guild.get_channel.assert_called_once_with(20)
            channel.send.assert_awaited_once()
            sent = channel.send.await_args
            self.assertIn("Странствующий торговец", sent.args[0])
            self.assertFalse(sent.kwargs["allowed_mentions"].everyone)
            components, is_v2 = normalize_components_to_dict(sent.kwargs["components"])
            self.assertEqual(len(components[0]["components"]), 3)
            self.assertFalse(is_v2)
            self.assertEqual((saved[10].next_at, saved[10].ends_at, saved[10].message_id), (10900, 4600, 30))

            restarted = MerchantController(bot, storage)
            clock.return_value = 4599
            await restarted._check_guild(guild)
            message.delete.assert_not_awaited()
            clock.return_value = 4600
            await restarted._check_guild(guild)
            message.delete.assert_awaited_once()
            bot.get_partial_messageable.assert_called_once_with(20)
            self.assertIsNone(saved[10].message_id)
            self.assertIsNone(saved[10].channel_id)
            self.assertIsNone(saved[10].ends_at)
            channel.send.assert_awaited_once()

    async def test_unrestricted_visit_only_considers_public_writable_channels(self):
        role, member = object(), object()
        public = Mock(spec=disnake.TextChannel)
        hidden = Mock(spec=disnake.TextChannel)
        read_only = Mock(spec=disnake.TextChannel)
        for channel in (public, hidden, read_only):
            channel.send = AsyncMock(return_value=SimpleNamespace(id=20))
            channel.id = 30
            channel.permissions_for.side_effect = lambda target, current=channel: disnake.Permissions(
                view_channel=target is member or current is not hidden,
                send_messages=target is member and current is not read_only,
            )
        guild = SimpleNamespace(id=10, me=member, default_role=role, text_channels=[hidden, public, read_only])
        visit = SimpleNamespace(next_at=0, message_id=None)
        storage = SimpleNamespace(get_channel=AsyncMock(return_value=None), save_merchant_visit=AsyncMock())
        with patch("app.modules.rpg_merchant.random.shuffle", wraps=lambda rows: None) as shuffle:
            await MerchantController(Mock(), storage)._publish(guild, visit)
        shuffle.assert_called_once_with([public])
        public.send.assert_awaited_once()
        hidden.send.assert_not_awaited()
        read_only.send.assert_not_awaited()
