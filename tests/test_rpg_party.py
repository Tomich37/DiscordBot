import unittest
from copy import deepcopy
from datetime import datetime, timezone

from app.modules.rpg_game import RpgError, new_player
from app.modules.rpg_party import SITUATIONS, resolve_party


class RpgPartyTests(unittest.TestCase):
    def setUp(self):
        self.players = {1: new_player("Мира", "guardian"), 2: new_player("Маяк", "scout")}
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def test_rewards_only_once_within_cooldown(self):
        routes = {1: "signal", 2: "survey"}
        start_coins = {user_id: player["coins"] for user_id, player in self.players.items()}
        result = resolve_party(self.players, routes, SITUATIONS[0], self.now)
        self.assertIn("добрался до тайника", result)
        for user_id, player in self.players.items():
            self.assertEqual(player["coins"], start_coins[user_id] + 14)

        updated = deepcopy(self.players)
        with self.assertRaises(RpgError):
            resolve_party(self.players, routes, SITUATIONS[0], self.now)
        self.assertEqual(self.players, updated)

    def test_unprepared_participant_does_not_change_other_player(self):
        self.players[2]["hp"] = 0
        initial = deepcopy(self.players)
        with self.assertRaises(RpgError):
            resolve_party(self.players, {1: "signal", 2: "survey"}, SITUATIONS[0], self.now)
        self.assertEqual(self.players, initial)

    def test_participant_in_quest_cannot_collect_a_quick_party_reward(self):
        self.players[2]["active_quest_id"] = "boss-quest"
        initial = deepcopy(self.players)
        with self.assertRaises(RpgError):
            resolve_party(self.players, {1: "signal", 2: "survey"}, SITUATIONS[0], self.now)
        self.assertEqual(self.players, initial)

    def test_one_kind_of_task_fails_without_payment(self):
        initial = deepcopy(self.players)
        result = resolve_party(self.players, {1: "signal", 2: "signal"}, SITUATIONS[0], self.now)
        self.assertIn("отступить", result)
        for user_id, player in self.players.items():
            self.assertEqual(player["coins"], initial[user_id]["coins"])
            self.assertLess(player["hp"], initial[user_id]["hp"])
