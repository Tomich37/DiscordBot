import json
import unittest

from app.modules.rpg_game import APPROACHES, RpgError, act, new_player, rest_action
from app.modules.rpg_solo_game import ENEMIES, JOURNEY_KEY, ROUTES, journey_action, journey_actions, journey_panel, open_journey


class FixedRoll:
    def __init__(self, roll=8, route=0):
        self.roll = roll
        self.route = route

    def choice(self, values):
        return values[self.route]

    def randint(self, _low, _high):
        return self.roll


class SoloGameTests(unittest.TestCase):
    def setUp(self):
        self.hero = new_player("Мира", "scout")

    def turn(self, action, roll=8, now=11):
        token = self.hero[JOURNEY_KEY]["token"]
        return journey_action(self.hero, action, token, now=now, rng=FixedRoll(roll))

    def test_preview_precedes_choice_and_aimed_attack_interrupts_windup(self):
        open_journey(self.hero, "easy", now=10, rng=FixedRoll(route=2))
        token = self.hero[JOURNEY_KEY]["token"]
        self.assertIn("Камышовый краб", journey_panel(self.hero))
        self.assertIn("слабость: **Смекалка**", journey_panel(self.hero))
        self.assertIn("Замахивается", journey_panel(self.hero))
        self.assertEqual(self.hero["hp"], self.hero["max_hp"])
        self.hero = json.loads(json.dumps(self.hero))
        open_journey(self.hero, "hard", now=12, rng=FixedRoll())
        self.assertEqual(token, self.hero[JOURNEY_KEY]["token"])
        self.assertIn("Удар сбил замах", self.turn("wit"))
        self.assertGreater(self.hero[JOURNEY_KEY]["enemy_hp"], 0)
        self.assertLess(self.hero[JOURNEY_KEY]["enemy_hp"], ENEMIES["crab"].hp)
        self.assertIn("Отдыхает", journey_panel(self.hero))
        self.assertIn("breathe", journey_actions(self.hero[JOURNEY_KEY]))
        self.assertEqual(self.hero["hp"], self.hero["max_hp"])
        with self.assertRaises(RpgError):
            journey_action(self.hero, "wit", token, now=12, rng=FixedRoll())

        self.turn("wit")
        self.assertNotIn(JOURNEY_KEY, self.hero)
        self.assertEqual(self.hero["inventory"]["cache"], 1)

    def test_dodge_guard_and_breathing_change_health_and_focus(self):
        open_journey(self.hero, "easy", now=10, rng=FixedRoll(route=2))
        self.assertIn("Уклонение", self.turn("dodge"))
        self.assertTrue(self.hero[JOURNEY_KEY]["focus"])
        self.hero["hp"] -= 5
        self.assertIn("Здоровье +3", self.turn("breathe"))
        self.assertEqual(self.hero["hp"], self.hero["max_hp"] - 2)
        self.assertIn("прикрылись", self.turn("guard"))
        self.assertEqual(self.hero["hp"], self.hero["max_hp"] - 2)

    def test_resource_only_route_can_finish_without_fighting(self):
        open_journey(self.hero, "easy", now=10, rng=FixedRoll())
        self.assertIn("Найти светолист", journey_panel(self.hero))
        self.assertEqual(journey_actions(self.hero[JOURNEY_KEY]), ("force", "wit", "ward", "retreat"))
        self.assertIn("Проверка пройдена", self.turn("wit"))
        self.assertNotIn(JOURNEY_KEY, self.hero)
        self.assertEqual(self.hero["inventory"]["glowleaf"], 1)
        self.assertEqual(self.hero["hp"], self.hero["max_hp"])

    def test_battle_talent_cooldown_survives_reload_and_passive_adds_damage(self):
        self.hero["level"] = 15
        open_journey(self.hero, "normal", now=10, rng=FixedRoll(route=2))
        state = self.hero[JOURNEY_KEY]
        self.assertEqual(state["enemy_hp"], ENEMIES["shade"].hp + 6)
        self.assertIn("Точный выстрел", self.turn("precise"))
        self.hero = json.loads(json.dumps(self.hero))
        state = self.hero[JOURNEY_KEY]
        token = state["token"]
        with self.assertRaisesRegex(RpgError, "перезаряжается"):
            self.turn("precise")
        self.assertEqual(state["token"], token)
        self.assertIn("Урон врагу: 10", self.turn("ward"))
        self.assertEqual(state["enemy_hp"], 1)
        self.turn("breathe")
        self.assertIn("Точный выстрел", self.turn("precise"))

    def test_skill_cannot_replace_resource_check(self):
        self.hero["level"] = 5
        open_journey(self.hero, "easy", now=10, rng=FixedRoll())
        with self.assertRaises(RpgError):
            self.turn("precise")

    def test_scout_primary_stat_strengthens_a_spell_and_gives_evasion(self):
        self.hero["skill"]["wit"] = 15
        open_journey(self.hero, "normal", now=10, rng=FixedRoll(route=2))
        self.assertIn("Урон врагу: 11", self.turn("precise", roll=1))
        self.assertEqual(self.hero[JOURNEY_KEY]["enemy_hp"], 5)
        self.assertEqual(self.hero["hp"], self.hero["max_hp"])
        self.assertIn("Смекалка помогла уклониться", self.hero[JOURNEY_KEY]["last_event"])

    def test_hard_route_requires_search_then_monster_then_boss(self):
        self.hero["equipment"] = {"armor": "coat", "offhand": "tide_shield"}
        self.hero["skill"]["wit"] = 3
        open_journey(self.hero, "hard", now=10, rng=FixedRoll())
        self.assertIn("знаки", journey_panel(self.hero))
        self.turn("ward")
        self.assertIn("Штормовой волк", journey_panel(self.hero))
        for _ in range(10):
            if self.hero[JOURNEY_KEY]["stage"] == 2:
                break
            self.turn("wit")
        self.assertIn("Хранитель ржавого колокола", journey_panel(self.hero))
        for _ in range(12):
            if JOURNEY_KEY not in self.hero:
                break
            self.turn("wit")
        self.assertNotIn(JOURNEY_KEY, self.hero)
        self.assertEqual(self.hero["inventory"]["rare_cache"], 1)

    def test_all_difficulties_have_disjoint_enemy_pools(self):
        previous = set()
        for routes in ROUTES.values():
            pool = {step for route in routes for step in route if step in ENEMIES}
            self.assertTrue(pool)
            self.assertFalse(pool & previous)
            previous |= pool
        self.assertEqual(previous, set(ENEMIES))
        self.assertTrue(all(len(set(enemy.defense)) == len(APPROACHES) for enemy in ENEMIES.values()))

    def test_rest_and_other_journeys_require_resolving_active_solo_run(self):
        open_journey(self.hero, "easy", now=10, rng=FixedRoll())
        with self.assertRaises(RpgError):
            rest_action(self.hero, now=11)
        with self.assertRaises(RpgError):
            act(self.hero, "explore", "shore", now=11)
        self.turn("retreat")
        self.assertNotIn(JOURNEY_KEY, self.hero)
        with self.assertRaises(RpgError):
            open_journey(self.hero, "easy", now=12)
