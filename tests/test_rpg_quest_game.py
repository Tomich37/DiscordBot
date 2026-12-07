import json
import unittest
from copy import deepcopy

from app.modules.rpg_game import RpgError, new_player
from app.modules.rpg_quest_game import apply_action, describe, new_quest


class RpgQuestGameTests(unittest.TestCase):
    def setUp(self):
        self.players = {1: new_player("Мира", "guardian"), 2: new_player("Север", "scout")}
        self.quest = new_quest(1, 1000)

    def act(self, actor_id, action, now=1010, expected_round=None):
        return apply_action(self.quest, self.players, actor_id, action, now, expected_round=expected_round)

    def start(self):
        self.act(2, "join")
        self.act(1, "start")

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
