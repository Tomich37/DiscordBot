import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import disnake

from app.modules.rpg_coin_transfer import CoinTransferView, launch_coin_transfer, transfer_coins
from app.modules.rpg_game import RpgError


class CoinTransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.players = {1: {"coins": 30}, 2: {"coins": 4}}

    @staticmethod
    def interaction(user_id=1):
        return SimpleNamespace(
            id=3,
            guild_id=7,
            author=SimpleNamespace(id=user_id),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            edit_original_response=AsyncMock(),
            bot=SimpleNamespace(),
            send=AsyncMock(),
        )

    def test_invalid_transfer_leaves_both_wallets_unchanged(self):
        original = deepcopy(self.players)
        for recipient, amount in ((1, 5), (3, 5), (2, 0), (2, 31), (2, 100_001), (2, True)):
            with self.subTest(recipient=recipient, amount=amount):
                with self.assertRaises(RpgError):
                    transfer_coins(self.players, 1, recipient, amount)
                self.assertEqual(self.players, original)

    async def test_confirmation_is_private_and_does_not_transfer_before_click(self):
        storage = SimpleNamespace(
            get=AsyncMock(side_effect=lambda _guild, user: self.players.get(user)),
            mutate_party=AsyncMock(),
        )
        inter = self.interaction()
        recipient = SimpleNamespace(id=2, display_name="@everyone", bot=False)
        await launch_coin_transfer(inter, storage, recipient, 10)

        payload = inter.send.await_args
        self.assertTrue(payload.kwargs["ephemeral"])
        self.assertFalse(payload.kwargs["allowed_mentions"].everyone)
        self.assertIsInstance(payload.kwargs["view"], CoinTransferView)
        storage.mutate_party.assert_not_awaited()

    async def test_two_confirmations_commit_one_transfer(self):
        async def mutate(_guild, ids, operation):
            self.assertEqual(ids, [1, 2])
            await asyncio.sleep(0)
            return operation(self.players)

        storage = SimpleNamespace(mutate_party=AsyncMock(side_effect=mutate))
        view = CoinTransferView(storage, 7, 1, 2, 10)
        first, second = self.interaction(), self.interaction()
        await asyncio.gather(view.confirm.callback(first), view.confirm.callback(second))

        storage.mutate_party.assert_awaited_once()
        self.assertEqual(self.players, {1: {"coins": 20}, 2: {"coins": 14}})

    async def test_wrong_sender_expired_interaction_and_cancel_do_not_spend(self):
        storage = SimpleNamespace(mutate_party=AsyncMock())
        view = CoinTransferView(storage, 7, 1, 2, 10)
        outsider = self.interaction(2)
        self.assertFalse(await view.interaction_check(outsider))
        outsider.response.send_message.assert_awaited_once()

        expired = self.interaction()
        expired.response.defer.side_effect = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        await view.confirm.callback(expired)
        await view.cancel.callback(self.interaction())
        await view.confirm.callback(self.interaction())
        storage.mutate_party.assert_not_awaited()
