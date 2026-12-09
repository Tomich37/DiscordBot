import json
import unittest
from copy import deepcopy

from app.modules.rpg_expedition_game import (
    EXPEDITION_ROUTES,
    RETURN_COOLDOWN,
    STEP_LIMIT,
    expedition_action,
    expedition_panel,
)
from app.modules.rpg_game import RpgError, new_player, rest_action


class RpgExpeditionGameTests(unittest.TestCase):
    def setUp(self):
        self.player = new_player("Мира", "scout")
        self.now = 1000

    def act(self, action, *, route=None):
        token = expedition_panel(self.player)["token"]
        return expedition_action(self.player, action, expected_token=token, now=self.now, route=route)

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

    def test_legacy_lowland_is_not_replaced_by_requested_shoal(self):
        self.act("open")
        self.player["expedition"].pop("route")
        self.player = json.loads(json.dumps(self.player))
        before = deepcopy(self.player)

        self.assertIn("после возвращения", self.act("open", route="shoal"))
        self.assertEqual(self.player, before)
        self.assertEqual(expedition_panel(self.player)["title"], EXPEDITION_ROUTES["lowland"])
        self.act("up")
        self.assertIn("Светолист", self.act("gather"))

    def test_shoal_telegraphs_risk_and_banks_unique_material(self):
        self.act("open", route="shoal")
        panel = expedition_panel(self.player)
        self.assertEqual(panel["title"], EXPEDITION_ROUTES["shoal"])
        self.assertIn("3 ? ~ @ . ?", panel["description"])
        self.assertIn("вход стоит два шага", panel["description"])

        self.assertIn("потрачено два шага", self.act("left"))
        self.assertIn("Течение", self.act("inspect"))
        self.assertIn("осталось: **10**", expedition_panel(self.player)["description"])
        self.act("left")
        self.assertIn("Медный осколок", self.act("gather"))
        for direction in ("right", "right", "down", "down", "left"):
            self.act(direction)
        self.assertIn("Осколок маяка", self.act("gather"))
        self.assertNotIn("beacon_shard", self.player["inventory"])
        self.act("return")
        self.assertEqual(self.player["inventory"]["beacon_shard"], 1)

        with self.assertRaises(RpgError):
            self.act("open", route="lowland")
        self.now += RETURN_COOLDOWN
        self.act("open", route="lowland")
        self.assertEqual(expedition_panel(self.player)["title"], EXPEDITION_ROUTES["lowland"])

    def test_shoal_cannot_enter_risk_tile_with_one_remaining_step(self):
        self.act("open", route="shoal")
        self.player["expedition"]["steps"] = STEP_LIMIT - 1
        panel = expedition_panel(self.player)
        self.assertNotIn("left", panel["actions"])
        self.assertIn("right", panel["actions"])
        with self.assertRaises(RpgError):
            self.act("left")
        self.assertEqual(expedition_panel(self.player), panel)
        self.act("return")

    def test_map_resumes_while_resting_but_moves_only_after_rest(self):
        self.act("open", route="shoal")
        self.player["hp"] = 0
        rest_action(self.player, now=self.now)
        prior = expedition_panel(self.player)
        self.assertIn("сохранённую", self.act("open"))
        with self.assertRaisesRegex(RpgError, "ещё отдыхаете"):
            self.act("left")
        self.assertEqual(expedition_panel(self.player), prior)

        self.now = self.player["rest"]["ends_at"]
        self.act("left")
        self.assertNotIn("rest", self.player)
        self.assertEqual(self.player["hp"], self.player["max_hp"])
        self.assertIn("Клетка B3", expedition_panel(self.player)["description"])

    def test_finished_rest_can_restore_health_before_opening_new_map(self):
        self.player["hp"] = 0
        rest_action(self.player, now=self.now)
        with self.assertRaisesRegex(RpgError, "ещё отдыхаете"):
            self.act("open")
        self.assertIsNone(expedition_panel(self.player)["token"])

        self.now = self.player["rest"]["ends_at"]
        self.act("open")
        self.assertEqual(self.player["hp"], self.player["max_hp"])
