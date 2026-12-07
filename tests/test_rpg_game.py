import unittest
from copy import deepcopy

from app.modules.rpg_game import (
    RpgError,
    act,
    action_choices,
    approach_bonus,
    award,
    companion_status,
    hurt,
    new_player,
)


class FirstChoice:
    """Убирает случайность из проверок исходов."""

    def __init__(self, roll):
        self.roll = roll

    def choice(self, options):
        return options[0]

    def randint(self, low, high):
        return min(high, max(self.roll, low))


class RpgGameTests(unittest.TestCase):
    def setUp(self):
        self.player = new_player("Чайка", "guardian")

    def test_class_bonus_and_training_cost(self):
        self.assertEqual(approach_bonus(self.player, "force"), 3)
        award(self.player, xp=100, coins=0)
        self.assertEqual(self.player["level"], 3)
        act(self.player, "train", "force")
        self.assertEqual(self.player["skill_points"], 1)
        self.assertEqual(approach_bonus(self.player, "force"), 4)

    def test_invalid_name_and_independent_starting_bags(self):
        with self.assertRaises(RpgError):
            new_player("<@123>", "guardian")
        another_player = new_player("Роса", "mystic")
        self.player["inventory"].clear()
        self.assertEqual(another_player["inventory"], {"salve": 1})

    def test_crafting_shortage_does_not_spend_ingredients(self):
        self.player["inventory"]["glowleaf"] = 2
        before = deepcopy(self.player)
        with self.assertRaises(RpgError):
            act(self.player, "craft", "elixir")
        self.assertEqual(self.player, before)
        self.player["inventory"]["copper"] = 1
        act(self.player, "craft", "elixir")
        self.assertEqual(self.player["inventory"], {"salve": 1, "elixir": 1})

    def test_buy_equip_unequip_and_sell_account_for_single_item(self):
        self.player["coins"] = 32
        act(self.player, "buy", "spear")
        act(self.player, "equip", "spear")
        self.assertEqual(approach_bonus(self.player, "force"), 6)
        self.assertNotIn("spear", action_choices(self.player, "sell"))
        with self.assertRaises(RpgError):
            act(self.player, "sell", "spear")
        act(self.player, "unequip", "weapon")
        act(self.player, "sell", "spear")
        self.assertEqual(self.player["coins"], 16)
        self.assertNotIn("spear", self.player["inventory"])
        self.assertEqual(self.player["equipment"], {})

    def test_rest_can_revive_during_cooldown(self):
        self.assertEqual(hurt(self.player, 100), 32)
        with self.assertRaises(RpgError):
            act(self.player, "adventure", "force", now=1000)
        self.player["cooldowns"]["rest"] = 1100
        act(self.player, "rest", now=1000)
        self.assertEqual(self.player["hp"], 10)
        with self.assertRaises(RpgError):
            act(self.player, "rest", now=1001)

    def test_travel_cooldown_applies_to_adventure_and_exploration(self):
        act(self.player, "adventure", "force", now=1000, rng=FirstChoice(16))
        with self.assertRaises(RpgError):
            act(self.player, "explore", "shore", now=1034.9, rng=FirstChoice(16))
        act(self.player, "explore", "shore", now=1035, rng=FirstChoice(16))
        self.assertEqual(self.player["inventory"], {"salve": 1, "cache": 1, "driftwood": 1})
        act(self.player, "chest", rng=FirstChoice(16))
        self.assertNotIn("cache", self.player["inventory"])
        self.assertIn("elixir", self.player["inventory"])

    def test_salve_requires_missing_health_and_is_consumed_once(self):
        with self.assertRaises(RpgError):
            act(self.player, "use", "salve")
        hurt(self.player, 4)
        act(self.player, "use", "salve")
        self.assertEqual(self.player["hp"], self.player["max_hp"])
        self.assertNotIn("salve", self.player["inventory"])

    def test_prepared_ability_survives_exploration_and_activates_once(self):
        act(self.player, "ability", now=1000)
        act(self.player, "explore", "shore", now=1000, rng=FirstChoice(1))
        with self.assertRaises(RpgError):
            act(self.player, "adventure", "force", now=1001, rng=FirstChoice(1))
        self.assertTrue(self.player["prepared_ability"])
        act(self.player, "adventure", "force", now=1035, rng=FirstChoice(1))
        self.assertEqual(self.player["hp"], 31)
        self.assertFalse(self.player.get("prepared_ability"))
        with self.assertRaises(RpgError):
            act(self.player, "ability", now=1179.9)
        act(self.player, "ability", now=1180)

    def test_class_abilities_have_distinct_effects(self):
        scout = new_player("Роса", "scout")
        act(scout, "ability", now=1000)
        act(scout, "adventure", "wit", now=1000, rng=FirstChoice(10))
        self.assertEqual(scout["coins"], 26)

        mystic = new_player("Роса", "mystic")
        hurt(mystic, 10)
        act(mystic, "ability", now=1000)
        act(mystic, "adventure", "ward", now=1000, rng=FirstChoice(16))
        self.assertEqual(mystic["hp"], mystic["max_hp"] - 4)

    def test_companion_trip_collection_boundary_and_replay(self):
        act(self.player, "companion_adopt", "otter", now=1000)
        act(self.player, "companion_send", now=1000)
        self.assertIn("1 сек.", companion_status(self.player, now=1599.9))
        with self.assertRaises(RpgError):
            act(self.player, "companion_collect", now=1599.9)
        with self.assertRaises(RpgError):
            act(self.player, "companion_send", now=1600)
        self.assertIn("Уже вернулся", companion_status(self.player, now=1600))
        act(self.player, "companion_collect", now=1600)
        self.assertEqual(self.player["inventory"]["copper"], 2)
        with self.assertRaises(RpgError):
            act(self.player, "companion_collect", now=1600)
        act(self.player, "companion_send", now=1600)
