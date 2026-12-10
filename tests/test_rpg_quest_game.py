import json
import unittest
from copy import deepcopy

from app.modules.rpg_game import RpgError, act as player_action, award, new_player
from app.modules.rpg_quest_game import apply_action, describe, new_quest, spell_choices


class RpgQuestGameTests(unittest.TestCase):
    def setUp(self):
        self.players = {1: new_player("Мира", "guardian"), 2: new_player("Север", "scout")}
        self.quest = new_quest(1, 1000)

    def act(self, actor_id, action, now=1010, expected_round=None):
        return apply_action(self.quest, self.players, actor_id, action, now, expected_round=expected_round)

    def start(self):
        self.act(2, "join")
        self.act(1, "start")

    def test_starting_heal_scales_with_level_and_auto_unlocked_passives(self):
        self.players[2] = new_player("Север", "mystic")
        for player in self.players.values():
            award(player, xp=1_000_000, coins=0)
        self.players[1]["hp"] = 40
        self.start()

        choices = {action: hint for action, _, hint in spell_choices(self.quest, 2)}
        self.assertIn("46 здоровья", choices["spell:mending:1"])
        self.assertIn("spell:dawn:1", choices)
        self.act(1, "spell:rampart")
        self.act(2, "spell:mending:1")
        self.assertEqual(self.quest["fighters"]["1"]["hp"], 86)

    def test_mystic_primary_stat_strengthens_ally_healing(self):
        self.players[2] = new_player("Север", "mystic")
        self.players[2]["skill"]["ward"] = 12
        self.players[1]["hp"] = 20
        self.start()
        choices = {action: hint for action, _, hint in spell_choices(self.quest, 2)}
        self.assertIn("11 здоровья", choices["spell:mending:1"])
        self.act(1, "guard")
        self.act(2, "spell:mending:1")
        self.assertEqual(self.quest["fighters"]["1"]["hp"], 29)

    def test_complete_both_encounters_rewards_once_after_reload(self):
        self.start()
        self.assertIn("Соляной дозорный", describe(self.quest))
        encountered_boss = False
        telegraphs = set()
        for _ in range(10):
            if self.quest["phase"] != "combat":
                break
            # Воспроизводим чтение из JSON после перезапуска.
            self.quest = json.loads(json.dumps(self.quest))
            if self.quest["stage"] == 1:
                encountered_boss = True
                telegraphs.add(next(line for line in describe(self.quest).splitlines() if "действие врага" in line))
            current_round = self.quest["round"]
            for key, fighter in self.quest["fighters"].items():
                if fighter["hp"] > 0:
                    self.act(int(key), "attack", expected_round=current_round)
        self.assertTrue(encountered_boss)
        self.assertGreater(len(telegraphs), 1)
        self.assertEqual(self.quest["phase"], "complete")
        for player in self.players.values():
            self.assertEqual(player["coins"], 42)
            self.assertEqual(player["inventory"]["cache"], 1)
            self.assertNotIn("active_quest_id", player)

        updated = deepcopy(self.players)
        self.act(0, "tick", now=9999)
        with self.assertRaises(RpgError):
            self.act(1, "attack")
        self.assertEqual(self.players, updated)

    def test_start_requires_two_players_and_reserves_all_at_once(self):
        with self.assertRaises(RpgError):
            self.act(1, "start")
        self.act(2, "join")
        self.players[2]["active_quest_id"] = "другая вылазка"
        with self.assertRaises(RpgError):
            self.act(1, "start")
        self.assertEqual(self.quest["phase"], "lobby")
        self.assertNotIn("active_quest_id", self.players[1])

    def test_quest_snapshot_uses_shield_or_two_handed_weapon(self):
        hero = self.players[1]
        hero["inventory"].update(coat=1, tide_shield=1, tideblade=1)
        player_action(hero, "equip", "coat")
        player_action(hero, "equip", "tide_shield")
        player_action(hero, "equip", "tideblade")
        self.assertEqual(hero["inventory"]["tide_shield"], 1)
        player_action(hero, "equip", "tide_shield")

        self.start()
        self.assertEqual(self.quest["fighters"]["1"]["armor"], 4)
        self.assertEqual(hero["inventory"]["tideblade"], 1)

    def test_duplicate_and_stale_round_votes_do_not_change_state(self):
        self.start()
        self.act(1, "attack", expected_round=1)
        snapshot = deepcopy(self.quest)
        with self.assertRaises(RpgError):
            self.act(1, "retreat", expected_round=1)
        self.assertEqual(self.quest, snapshot)
        self.act(2, "attack", expected_round=1)
        self.assertEqual(self.quest["round"], 2)
        with self.assertRaises(RpgError):
            self.act(1, "attack", expected_round=1)
        self.assertEqual(self.quest["votes"], {})

    def test_timeouts_can_advance_partial_round_or_end_inactive_quest(self):
        self.start()
        self.act(1, "attack")
        deadline = self.quest["deadline"]
        self.act(0, "tick", now=deadline - 1)
        self.assertEqual(self.quest["round"], 1)
        self.act(0, "tick", now=deadline)
        self.assertEqual(self.quest["round"], 2)
        self.assertGreater(self.quest["deadline"], deadline)
        # Урон экспедиции прибавится к уже полученному в другой игровой активности.
        original_hp = self.players[1]["hp"] - 2
        self.players[1]["hp"] = original_hp
        self.act(0, "tick", now=self.quest["deadline"])
        self.assertEqual(self.quest["phase"], "failed")
        self.assertEqual(self.players[1]["hp"], original_hp - 7)
        self.assertNotIn("active_quest_id", self.players[2])

    def test_guardian_protects_party_and_mystic_heals_wounded_ally(self):
        self.players[1]["hp"] = 20
        self.players[2] = new_player("Заря", "mystic")
        self.start()
        self.act(1, "guard")
        self.act(2, "support")
        # Мистик восстанавливает 5 здоровья, стойка Хранителя ослабляет выпад на 5.
        self.assertEqual(self.quest["fighters"]["1"]["hp"], 20 + 5 - (7 - 5))
        self.assertIn("Восстановлено здоровья: 5", describe(self.quest))

    def test_scout_marks_for_next_round_and_next_enemy_is_not_marked(self):
        self.start()
        self.act(1, "guard")
        self.act(2, "attack")
        self.assertIn("Метка Следопыта: +2", describe(self.quest))
        self.assertEqual(self.quest["enemy_hp"], 10)
        # Даже если Следопыт защищается, ранее нанесённая метка помогает атаке Хранителя.
        self.act(1, "attack")
        self.act(2, "guard")
        self.assertEqual(self.quest["stage"], 1)
        self.assertNotIn("Метка Следопыта", describe(self.quest))

    def test_guardian_and_companions_support_party_across_rounds(self):
        self.players[1]["companion"] = {"kind": "otter", "returns_at": 1010}
        self.players[2]["companion"] = {"kind": "tern", "returns_at": 1100}
        self.start()
        self.assertIn("Речная выдра", describe(self.quest))
        self.assertNotIn("Пёстрая крачка", describe(self.quest))
        self.act(1, "guard")
        self.act(2, "attack")
        self.assertEqual(self.quest["enemy_hp"], 10)
        self.assertEqual(self.quest["fighters"]["1"]["hp"], 31)
        self.assertIn("Прикрытие Хранителя", describe(self.quest))
        # Следующий раунд снимает запас прикрытия даже при переходе к боссу.
        self.act(1, "attack")
        self.act(2, "attack")
        self.assertNotIn("Прикрытие Хранителя", describe(self.quest))

    def test_old_saved_quest_with_no_route_or_effects_uses_strait(self):
        self.start()
        del self.quest["route"]
        self.quest = json.loads(json.dumps(self.quest))
        self.assertIn("Соляной дозорный", describe(self.quest))
        self.act(1, "attack")
        self.act(2, "attack")
        self.assertEqual(self.quest["round"], 2)

    def test_scout_mark_expires_after_two_rounds_without_repeat_attack(self):
        self.start()
        self.act(1, "guard")
        self.act(2, "attack")
        for remaining in (2, 1):
            self.assertIn(f"(раундов: {remaining})", describe(self.quest))
            self.act(1, "guard")
            self.act(2, "guard")
        self.assertNotIn("Метка Следопыта", describe(self.quest))

    def test_moth_increases_mystic_healing(self):
        self.players[1]["hp"] = 20
        self.players[2] = new_player("Заря", "mystic")
        self.players[2]["companion"] = {"kind": "moth", "returns_at": None}
        self.start()
        self.act(1, "guard")
        self.act(2, "support")
        self.assertEqual(self.quest["fighters"]["1"]["hp"], 20 + 6 - (7 - 5))

    def test_ward_is_spent_once_and_protects_team_on_timeout(self):
        self.quest = new_quest(1, 1000, route="reef")
        self.players[1]["inventory"]["ward_tonic"] = 2
        self.players[2]["inventory"]["ward_tonic"] = 1
        self.start()

        self.act(1, "ward", expected_round=1)
        self.assertIn("Припасы в этом раунде: Соляной оберег", describe(self.quest))
        with self.assertRaises(RpgError):
            self.act(1, "ward", expected_round=1)
        with self.assertRaises(RpgError):
            self.act(2, "ward", expected_round=1)
        self.assertEqual(self.players[1]["inventory"]["ward_tonic"], 1)
        self.assertEqual(self.players[2]["inventory"]["ward_tonic"], 1)

        self.quest = json.loads(json.dumps(self.quest))
        self.act(0, "tick", now=self.quest["deadline"])
        self.assertEqual(self.quest["round"], 2)
        self.assertIn("Соляной оберег прикрыл отряд", self.quest["log"])
        for key, fighter in self.quest["fighters"].items():
            self.assertEqual(fighter["hp"], self.players[int(key)]["hp"])
        with self.assertRaises(RpgError):
            self.act(1, "ward", expected_round=1)
        self.assertEqual(self.players[1]["inventory"]["ward_tonic"], 1)

    def test_balm_heals_weakest_active_fighter_without_reviving(self):
        self.players[1]["hp"] = 17
        self.players[2]["inventory"]["field_balm"] = 1
        self.players[3] = new_player("Заря", "mystic")
        self.act(2, "join")
        self.act(3, "join")
        self.act(1, "start")
        self.quest["fighters"]["3"]["hp"] = 0

        self.act(1, "guard", expected_round=1)
        self.act(2, "balm", expected_round=1)

        self.assertNotIn("field_balm", self.players[2]["inventory"])
        self.assertEqual(self.quest["fighters"]["1"]["hp"], 17 + 10 - (7 - 5))
        self.assertEqual(self.quest["fighters"]["3"]["hp"], 0)
        self.assertIn("Походный бальзам восстановил 10 здоровья", self.quest["log"])

    def test_unavailable_supplies_do_not_consume_a_turn_or_item(self):
        self.players[1]["inventory"]["field_balm"] = 1
        self.start()
        with self.assertRaisesRegex(RpgError, "здоровы"):
            self.act(1, "balm")
        with self.assertRaisesRegex(RpgError, "не хватает предмета"):
            self.act(2, "ward")
        self.assertEqual(self.quest["votes"], {})
        self.assertEqual(self.players[1]["inventory"]["field_balm"], 1)

    def test_reef_has_own_enemies_telegraphs_and_loot(self):
        self.quest = new_quest(1, 1000, route="reef")
        self.start()
        self.assertIn("Фонарная стая", describe(self.quest))
        self.assertIn("Рой осколков по всему отряду", describe(self.quest))
        saw_boss = False
        for _ in range(10):
            if self.quest["phase"] != "combat":
                break
            panel = describe(self.quest)
            if "Хрустальная скатница" in panel:
                saw_boss = True
            current_round = self.quest["round"]
            for key, fighter in self.quest["fighters"].items():
                if fighter["hp"] > 0:
                    self.act(int(key), "attack", expected_round=current_round)
        self.assertTrue(saw_boss)
        self.assertEqual(self.quest["phase"], "complete")
        self.assertEqual(self.players[1]["inventory"]["beacon_shard"], 1)
        self.assertNotIn("cache", self.players[1]["inventory"])
        for player in self.players.values():
            self.assertEqual(player["inventory"]["epic_cache"], 1)

        with self.assertRaises(RpgError):
            self.act(1, "attack")
        self.assertEqual(self.players[1]["inventory"]["epic_cache"], 1)

    def test_reef_victory_with_retreat_has_only_regular_route_reward(self):
        self.quest = new_quest(1, 1000, route="reef")
        self.start()
        self.quest.update(stage=1, enemy_hp=1)
        self.act(1, "retreat")
        self.act(2, "attack")

        self.assertEqual(self.quest["phase"], "complete")
        self.assertEqual(self.players[2]["inventory"]["beacon_shard"], 1)
        self.assertNotIn("epic_cache", self.players[2]["inventory"])

    def test_reef_epic_reward_respects_each_personal_loot_filter(self):
        self.quest = new_quest(1, 1000, route="reef")
        self.players[1]["loot_filter"] = ["epic_cache"]
        self.start()
        self.quest.update(stage=1, enemy_hp=1)
        self.act(1, "attack")
        self.act(2, "attack")

        self.assertEqual(self.quest["phase"], "complete")
        self.assertNotIn("epic_cache", self.players[1]["inventory"])
        self.assertEqual(self.players[1]["coins"], 14 + 28 + 14)
        self.assertEqual(self.players[2]["inventory"]["epic_cache"], 1)
        self.assertIn("автопрод", self.quest["log"].casefold())

    def test_retreat_releases_reservation_and_sets_shared_cooldown(self):
        self.start()
        for key in self.quest["member_ids"]:
            self.act(key, "retreat", expected_round=1)
        self.assertEqual(self.quest["phase"], "failed")
        self.assertEqual(self.players[1]["coins"], 14)

        self.quest = new_quest(1, 1010)
        self.act(2, "join")
        with self.assertRaisesRegex(RpgError, "сможет выйти"):
            self.act(1, "start")
        self.assertEqual(self.quest["phase"], "lobby")

    def test_expired_lobby_ends_at_deadline(self):
        with self.assertRaises(RpgError):
            self.act(2, "join", now=self.quest["deadline"])
        self.act(0, "tick", now=self.quest["deadline"])
        self.assertEqual(self.quest["phase"], "cancelled")
        self.assertIsNone(self.quest["deadline"])
