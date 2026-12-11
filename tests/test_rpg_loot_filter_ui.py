import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import disnake

from app.modules.rpg_game import ITEMS, new_player
from app.modules.rpg_loot_filter_ui import LootFilterView, open_loot_filter


class RpgLootFilterUiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player = new_player("Мира", "scout")

        async def mutate(_guild_id, _user_id, operation):
            candidate = deepcopy(self.player)
            status = operation(candidate)
            self.player = candidate
            return status

        self.storage = SimpleNamespace(
            get=AsyncMock(side_effect=lambda *_: deepcopy(self.player)),
            mutate=AsyncMock(side_effect=mutate),
        )

    @staticmethod
    def interaction(author_id=22):
        return SimpleNamespace(
            id=90, guild_id=11, author=SimpleNamespace(id=author_id),
            bot=SimpleNamespace(logger=Mock(), _deferred_interactions={}),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            edit_original_response=AsyncMock(), send=AsyncMock(),
        )

    async def test_opens_private_selector_from_inventory_without_writing(self):
        inter = self.interaction()
        await open_loot_filter(inter, self.storage)
        settings = inter.send.await_args.kwargs
        self.assertTrue(settings["ephemeral"])
        view = settings["view"]
        self.assertEqual({option.value for option in view.picker.options + view.gear_picker.options}, set(ITEMS))
        self.assertLessEqual(len(view.picker.options), 25)
        self.assertLessEqual(len(view.gear_picker.options), 25)
        self.assertTrue(view.save.disabled)
        self.storage.mutate.assert_not_awaited()
        view.stop()

    async def test_switching_item_groups_does_not_clear_other_selections(self):
        self.player["loot_filter"] = ["salve"]
        view = LootFilterView(self.storage, 11, 22, ["salve"])
        inter = self.interaction()
        await view._update_selection(inter, {"dawn_scepter"}, group="gear")
        await view._update_selection(inter, {"copper"}, group="other")
        await view.save.callback(inter)
        self.assertEqual(set(self.player["loot_filter"]), {"dawn_scepter", "copper"})

    async def test_selection_is_saved_only_once_and_does_not_sell_bag(self):
        view = LootFilterView(self.storage, 11, 22, [])
        inter = self.interaction()
        await view._update_selection(inter, {"salve"})
        self.storage.mutate.assert_not_awaited()
        self.assertFalse(view.save.disabled)
        await view.save.callback(inter)
        await view.save.callback(inter)
        self.storage.mutate.assert_awaited_once()
        self.assertEqual(self.player["loot_filter"], ["salve"])
        self.assertEqual(self.player["inventory"], {"salve": 1})

    async def test_stale_panel_and_expired_interaction_protect_settings(self):
        view = LootFilterView(self.storage, 11, 22, [])
        view.selected = {"salve"}
        self.player["loot_filter"] = ["copper"]
        inter = self.interaction()
        await view.save.callback(inter)
        self.assertEqual(self.player["loot_filter"], ["copper"])
        self.assertIn("уже изменилась", inter.edit_original_response.await_args.kwargs["content"])

        foreign = self.interaction(23)
        view = LootFilterView(self.storage, 11, 22, ["copper"])
        self.assertFalse(await view.interaction_check(foreign))
        expired = self.interaction()
        error = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        expired.response.defer.side_effect = error
        self.storage.mutate.reset_mock()
        await view.save.callback(expired)
        self.storage.mutate.assert_not_awaited()
        view.stop()

    async def test_clear_requires_save_then_disables_autosale(self):
        self.player["loot_filter"] = ["salve"]
        view = LootFilterView(self.storage, 11, 22, ["salve"])
        inter = self.interaction()
        await view.clear.callback(inter)
        self.assertEqual(self.player["loot_filter"], ["salve"])
        self.assertFalse(view.save.disabled)
        await view.save.callback(inter)
        self.assertEqual(self.player.get("loot_filter", []), [])
