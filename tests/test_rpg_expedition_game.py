import json
import unittest
from copy import deepcopy

from app.modules.rpg_expedition_game import RETURN_COOLDOWN, STEP_LIMIT, expedition_action, expedition_panel
from app.modules.rpg_game import RpgError, new_player


class RpgExpeditionGameTests(unittest.TestCase):
    def setUp(self):
        self.player = new_player("Мира", "scout")
        self.now = 1000

    def act(self, action):
        token = expedition_panel(self.player)["token"]
        return expedition_action(self.player, action, expected_token=token, now=self.now)

    def test_map_reveals_adjacent_tiles_and_reopening_restores_saved_position(self):
        self.assertIsNone(expedition_panel(self.player)["token"])
        self.act("open")
        initial = expedition_panel(self.player)
        self.assertIn("Клетка C3", initial["description"])
        self.assertIn("2 ? ? * ? ?", initial["description"])
        self.assertNotIn("gather", initial["actions"])

        self.act("up")
        saved = expedition_panel(self.player)
        self.assertIn("Клетка C2", saved["description"])
        self.assertIn("2 ? . @ * ?", saved["description"])
        self.assertIn("gather", saved["actions"])
        self.assertNotIn("up", saved["actions"])
        self.assertNotEqual(initial["token"], saved["token"])

        self.player = json.loads(json.dumps(self.player))
        self.act("open")
        self.assertEqual(expedition_panel(self.player), saved)

    def test_gather_and_return_deposit_two_ingredients_exactly_once(self):
        self.act("open")
        self.act("up")
        old_token = expedition_panel(self.player)["token"]
        self.assertIn("Светолист", self.act("inspect"))
        self.assertEqual(expedition_panel(self.player)["token"], old_token)
        self.act("gather")
        self.assertNotIn("glowleaf", self.player["inventory"])
        self.assertNotIn("gather", expedition_panel(self.player)["actions"])
        with self.assertRaises(RpgError):
            expedition_action(self.player, "gather", expected_token=old_token, now=self.now)
        with self.assertRaises(RpgError):
            self.act("gather")

        self.act("right")
        self.act("gather")
        return_token = expedition_panel(self.player)["token"]
        self.assertIn("Светолист ×2", self.act("return"))
        self.assertEqual(self.player["inventory"]["glowleaf"], 2)
        self.assertEqual(self.player["xp"], 4)
        self.assertIsNone(expedition_panel(self.player)["token"])
        with self.assertRaises(RpgError):
            expedition_action(self.player, "return", expected_token=return_token, now=self.now)
        self.assertEqual(self.player["inventory"]["glowleaf"], 2)

    def test_blocked_move_preserves_token_and_turn_limit_still_allows_return(self):
        self.act("open")
        self.act("up")
        before = deepcopy(self.player)
        with self.assertRaises(RpgError):
            self.act("up")
        self.assertEqual(self.player, before)

        for step in range(STEP_LIMIT - 1):
            self.act("down" if step % 2 == 0 else "up")
        panel = expedition_panel(self.player)
        self.assertIn("шагов осталось: **0**", panel["description"])
        self.assertEqual(set(panel["actions"]), {"inspect", "return"})
        with self.assertRaises(RpgError):
            self.act("down")
        self.assertIn("без добычи", self.act("return"))

    def test_empty_return_at_zero_health_allows_new_trip_after_recovery_and_cooldown(self):
        self.act("open")
        self.player["hp"] = 0
        token = expedition_panel(self.player)["token"]
        self.act("return")
        self.now += RETURN_COOLDOWN - 1
        with self.assertRaisesRegex(RpgError, "осталось 1 сек"):
            self.act("open")
        self.now += 1
        with self.assertRaisesRegex(RpgError, "восстановите здоровье"):
            self.act("open")
        self.player["hp"] = 1
        self.act("open")
        with self.assertRaises(RpgError):
            expedition_action(self.player, "return", expected_token=token, now=self.now)
