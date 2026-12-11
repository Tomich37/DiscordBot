import unittest

from app.modules.rpg_game import new_player
from app.modules.rpg_solo_game import ENEMIES, JOURNEY_KEY, open_journey
from app.modules.rpg_solo_ui import _ART_IDS, _monster_embed, build_solo_panel


class SoloArtTests(unittest.TestCase):
    def test_all_monsters_use_discord_urls_without_expiring_signatures(self):
        self.assertEqual(set(_ART_IDS), set(ENEMIES))
        self.assertEqual(len(set(_ART_IDS.values())), len(ENEMIES))
        for key, attachment_id in _ART_IDS.items():
            with self.subTest(key=key):
                embed = _monster_embed(key)
                self.assertEqual(
                    embed.image.url,
                    f"https://cdn.discordapp.com/attachments/1186903406196047954/{attachment_id}/{key}.png",
                )

    def test_battle_panel_changes_image_and_clears_it_after_the_battle(self):
        player = new_player("Мира", "scout")
        open_journey(player, "normal", now=1000)
        state = player[JOURNEY_KEY]
        state.update(route=["crab", "heron"], enemy_hp=11, enemy_max_hp=11)
        first = build_solo_panel(1, 2, player, "Ваш ход")
        self.assertTrue(first["embed"].image.url.endswith("/crab.png"))
        self.assertNotIn("file", first)
        self.assertNotIn("attachments", first)

        state.update(stage=1, enemy_hp=17, enemy_max_hp=17)
        next_panel = build_solo_panel(1, 2, player, "Следующий враг")
        self.assertTrue(next_panel["embed"].image.url.endswith("/heron.png"))

        del player[JOURNEY_KEY]
        self.assertIsNone(build_solo_panel(1, 2, player, "Поход завершён")["embed"])

    def test_missing_art_leaves_a_text_panel(self):
        self.assertIsNone(_monster_embed("reeds"))
