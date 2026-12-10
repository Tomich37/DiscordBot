import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from app.modules.rpg_game import (
    CHEST_BATCH_LIMIT,
    DUEL_MAX_STAKE,
    RpgError,
    act,
    action_choices,
    adventure_reward,
    approach_bonus,
    armor_bonus,
    award,
    companion_status,
    credit_loot,
    ensure_rest_finished,
    hurt,
    inventory,
    new_player,
    profile,
    recipes,
    rest_action,
    sell_price,
    set_loot_filter,
    settle_rest,
    sync_health,
    talent_attribute_power,
)
from app.modules.rpg_talents import TALENTS, TREES, known_talents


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

    def test_existing_character_gets_gear_and_training_health_once(self):
        self.player["skill"] = {"force": 3, "wit": 1, "ward": 0}
        self.player["skill_points"] = 4
        self.player["equipment"]["armor"] = "coat"
        self.player["hp"] = 16
        sync_health(self.player)
        self.assertEqual((self.player["hp"], self.player["max_hp"]), (19, 38))
        act(self.player, "train", "endurance", quantity=4)
        self.assertEqual((self.player["hp"], self.player["max_hp"]), (23, 46))
        self.assertEqual(self.player["skill_points"], 0)
        sync_health(self.player)
        self.assertEqual((self.player["hp"], self.player["max_hp"]), (23, 46))
        act(self.player, "unequip", "armor")
        self.assertEqual((self.player["hp"], self.player["max_hp"]), (20, 40))

    def test_primary_stat_and_lucky_rewards_use_training_and_items(self):
        self.player["skill_points"] = 20
        act(self.player, "train", "force", quantity=5)
        act(self.player, "train", "luck", quantity=15)
        self.player["inventory"]["spear"] = 1
        act(self.player, "equip", "spear")
        self.assertEqual(approach_bonus(self.player, "force"), 11)
        self.assertEqual(talent_attribute_power(self.player), 2)
        reward = adventure_reward(self.player, 12, 20, rng=FirstChoice(1))
        self.assertIn("Удача: +3 монет", reward)
        self.assertIn("Удачная находка", reward)
        self.assertEqual(self.player["coins"], 37)
        self.assertEqual(self.player["inventory"]["driftwood"], 1)

    def test_talents_unlock_automatically_up_to_level_cap_for_existing_hero(self):
        self.player["talents"] = {"guardian": ["bastion"]}
        self.assertEqual(known_talents(self.player), ("rampart",))
        notice = award(self.player, xp=280, coins=0)
        self.assertEqual(self.player["level"], 5)
        self.assertEqual(known_talents(self.player), ("rampart", "endurance"))
        self.assertIn("Стойкость", notice)

        notice = award(self.player, xp=1_000_000, coins=0)
        self.assertEqual(self.player["level"], 100)
        self.assertEqual(known_talents(self.player), tuple(TREES["guardian"]))
        self.assertIn("Несокрушимый бастион", notice)
        cap_health = self.player["max_hp"]
        award(self.player, xp=1_000_000, coins=5)
        self.assertEqual((self.player["level"], self.player["xp"], self.player["max_hp"]), (100, 0, cap_health))
        self.assertIn("Максимальный уровень", profile(self.player))

    def test_active_and_passive_strength_increases_with_character_level(self):
        self.assertEqual([TALENTS["precise"].strength(level) for level in (1, 50, 100)], [7, 21, 35])
        self.assertEqual([TALENTS["mending"].strength(level) for level in (1, 50, 100)], [8, 22, 36])
        self.assertEqual([TALENTS["endurance"].strength(level) for level in (5, 50, 100)], [1, 2, 3])

    def test_adventure_difficulty_changes_success_threshold_and_payout(self):
        helpers = {mode: deepcopy(self.player) for mode in ("easy", "normal", "hard")}
        for mode, player in helpers.items():
            act(player, "adventure", "force", difficulty=mode, now=1000, rng=FirstChoice(16))
        self.assertEqual([hero["xp"] for hero in helpers.values()], [10, 16, 25])
        self.assertEqual([hero["coins"] for hero in helpers.values()], [19, 22, 27])

        easy, hard = deepcopy(self.player), deepcopy(self.player)
        act(easy, "adventure", "force", difficulty="easy", now=1000, rng=FirstChoice(7))
        act(hard, "adventure", "force", difficulty="hard", now=1000, rng=FirstChoice(7))
        self.assertEqual(easy["hp"], easy["max_hp"])
        self.assertEqual(hard["hp"], hard["max_hp"] - 8)

    def test_strong_result_on_hard_adventure_gives_rare_chest(self):
        act(self.player, "adventure", "force", difficulty="hard", now=1000, rng=FirstChoice(16))
        self.assertEqual(self.player["inventory"].get("rare_cache"), 1)
        self.assertNotIn("cache", self.player["inventory"])

    def test_default_adventure_matches_normal_and_unknown_difficulty_does_not_mutate(self):
        explicit, implicit = deepcopy(self.player), deepcopy(self.player)
        self.assertEqual(
            act(explicit, "adventure", "force", difficulty="normal", now=1000, rng=FirstChoice(12)),
            act(implicit, "adventure", "force", now=1000, rng=FirstChoice(12)),
        )
        self.assertEqual(explicit, implicit)
        original = deepcopy(self.player)
        with self.assertRaises(RpgError):
            act(self.player, "adventure", "force", difficulty="extreme", now=1000)
        self.assertEqual(self.player, original)

    def test_duel_pays_win_refunds_draw_and_respects_armor_on_loss(self):
        examples = (
            ((9, 10), "Победа", 19, 38, 8),
            ((8, 10), "Ничья", 14, 38, 0),
            ((1, 10), "Поражение", 4, 36, 0),
        )
        for rolls, message, coins, hp, xp in examples:
            with self.subTest(message=message):
                hero = deepcopy(self.player)
                hero["equipment"]["armor"] = "coat"
                hero["prepared_ability"] = True
                rng = Mock()
                rng.randint.side_effect = rolls
                self.assertIn(message, act(hero, "duel", "force", stake=10, now=1000, rng=rng))
                self.assertEqual((hero["coins"], hero["hp"], hero["xp"]), (coins, hp, xp))
                self.assertTrue(hero["prepared_ability"])
                with self.assertRaisesRegex(RpgError, "Повторить действие"):
                    act(hero, "explore", "shore", now=1034.9, rng=rng)

    def test_duel_validation_does_not_charge_or_draw_before_rejection(self):
        rng = Mock()
        for stake in (None, True, 2, 3.0, 15, DUEL_MAX_STAKE + 1):
            with self.subTest(stake=stake):
                original = deepcopy(self.player)
                with self.assertRaises(RpgError):
                    act(self.player, "duel", "force", stake=stake, now=1000, rng=rng)
                self.assertEqual(self.player, original)

        for condition, state in (
            ("квеста", {"active_quest_id": "квест"}),
            ("Здоровье", {"hp": 0}),
            ("отдыхаете", {"rest": {"id": "отдых", "started_at": 999, "ends_at": 1059, "recovery": 10}}),
            ("Повторить действие", {"cooldowns": {"journey": 1001}}),
        ):
            with self.subTest(condition=condition):
                hero = deepcopy(self.player)
                hero.update(state)
                original = deepcopy(hero)
                with self.assertRaisesRegex(RpgError, condition):
                    act(hero, "duel", "force", stake=10, now=1000, rng=rng)
                self.assertEqual(hero, original)
        rng.randint.assert_not_called()

    def test_duel_maximum_skills_do_not_create_positive_coin_expectation(self):
        total_profit = 0
        hero = deepcopy(self.player)
        hero["skill"]["force"] = 100
        hero["coins"] = DUEL_MAX_STAKE
        for hero_roll in range(1, 13):
            for mirror_roll in range(1, 13):
                current = deepcopy(hero)
                rng = Mock()
                rng.randint.side_effect = (hero_roll, mirror_roll)
                act(current, "duel", "force", stake=DUEL_MAX_STAKE, now=1000, rng=rng)
                total_profit += current["coins"] - hero["coins"]
        self.assertLessEqual(total_profit, 0)

    def test_class_change_preserves_progress_and_does_not_heal(self):
        award(self.player, xp=50, coins=25)
        hurt(self.player, 16)
        self.player["equipment"]["armor"] = "coat"
        act(self.player, "ability", now=999)
        before = deepcopy(self.player)

        act(self.player, "class", "mystic", now=1000)

        self.assertEqual((self.player["role"], self.player["hp"], self.player["max_hp"]), ("mystic", 18, 35))
        self.assertNotIn("prepared_ability", self.player)
        for field in ("xp", "level", "inventory", "equipment", "coins", "skill_points", "skill"):
            self.assertEqual(self.player[field], before[field])
        self.assertEqual(self.player["cooldowns"]["ability"], before["cooldowns"]["ability"])
        with self.assertRaises(RpgError):
            act(self.player, "class", "guardian", now=4599.9)
        act(self.player, "class", "guardian", now=4600)
        self.assertLessEqual(self.player["hp"], before["hp"])

    def test_class_cannot_be_changed_in_active_quest_or_revive_a_fallen_player(self):
        self.player["active_quest_id"] = "quest"
        before = deepcopy(self.player)
        with self.assertRaises(RpgError):
            act(self.player, "class", "mystic", now=1000)
        self.assertEqual(self.player, before)

        self.player.pop("active_quest_id")
        self.player["hp"] = 0
        act(self.player, "class", "mystic", now=1000)
        self.assertEqual(self.player["hp"], 0)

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

    def test_locked_recipe_can_be_studied_and_crafted_from_refined_materials(self):
        bag = self.player["inventory"]
        bag.update(glowleaf=2, copper=2)
        self.assertNotIn("known_recipes", self.player)
        original = deepcopy(self.player)
        self.assertIn("study_ward_tonic", action_choices(self.player, "craft"))
        self.assertNotIn("ward_tonic", action_choices(self.player, "craft"))
        self.assertIn("Для изготовления: Эссенция светолиста ×1", recipes(self.player))
        with self.assertRaisesRegex(RpgError, "Сначала выберите"):
            act(self.player, "craft", "ward_tonic")
        self.assertEqual(self.player, original)

        act(self.player, "craft", "study_ward_tonic")
        self.assertEqual(self.player["known_recipes"], ["ward_tonic"])
        self.assertEqual(bag["copper"], 1)
        self.assertIn("ward_tonic", action_choices(self.player, "craft"))
        self.assertNotIn("study_ward_tonic", action_choices(self.player, "craft"))
        self.assertNotIn("Открыть рецепт: Соляной оберег", recipes(self.player))

        studied = deepcopy(self.player)
        with self.assertRaisesRegex(RpgError, "уже открыт"):
            act(self.player, "craft", "study_ward_tonic")
        with self.assertRaisesRegex(RpgError, "не хватает"):
            act(self.player, "craft", "ward_tonic")
        self.assertEqual(self.player, studied)

        act(self.player, "craft", "glow_essence")
        act(self.player, "craft", "ward_tonic")
        self.assertEqual(bag, {"salve": 1, "ward_tonic": 1})

    def test_cannot_study_without_material_or_use_tactical_item_outside_quest(self):
        original = deepcopy(self.player)
        with self.assertRaisesRegex(RpgError, "Обломок плавника"):
            act(self.player, "craft", "study_field_balm")
        self.assertEqual(self.player, original)
        self.player["inventory"]["field_balm"] = 1
        self.assertNotIn("field_balm", action_choices(self.player, "use"))
        with self.assertRaisesRegex(RpgError, "на панели боя"):
            act(self.player, "use", "field_balm")
        self.assertEqual(self.player["inventory"]["field_balm"], 1)

    def test_two_handed_and_shield_return_conflicting_equipment(self):
        bag = self.player["inventory"]
        equipment = self.player["equipment"]
        bag.update(spear=1, tideblade=1, tide_shield=1, coat=1)
        set_loot_filter(self.player, ["tide_shield", "tideblade"])

        for item in ("spear", "coat", "tide_shield"):
            act(self.player, "equip", item)
        self.assertEqual(armor_bonus(self.player), 4)
        self.assertEqual(hurt(self.player, 9), 5)

        equipped = act(self.player, "equip", "tideblade")
        self.assertIn("Щит берегового дозора", equipped)
        self.assertEqual(equipment, {"weapon": "tideblade", "armor": "coat"})
        self.assertEqual(bag["tide_shield"], 1)
        self.assertEqual(bag["spear"], 1)
        self.assertEqual(approach_bonus(self.player, "force"), 8)
        self.assertEqual(armor_bonus(self.player), 2)

        equipped = act(self.player, "equip", "tide_shield")
        self.assertIn("Клинок прилива", equipped)
        self.assertNotIn("weapon", equipment)
        self.assertEqual(bag["tideblade"], 1)
        self.assertEqual(armor_bonus(self.player), 4)
        self.assertEqual(self.player["coins"], 14)

        act(self.player, "unequip", "offhand")
        self.assertEqual(bag["tide_shield"], 1)

    def test_legacy_two_handed_save_needs_no_new_shield_field(self):
        self.player["equipment"] = {"weapon": "tideblade", "armor": "coat"}
        self.assertEqual(armor_bonus(self.player), 2)
        self.assertIn("Щит — занято двуручным оружием", inventory(self.player))
        self.assertEqual(approach_bonus(self.player, "force"), 8)
        act(self.player, "unequip", "weapon")
        self.assertIn("Щит — пусто", inventory(self.player))
        self.assertEqual(self.player["inventory"]["tideblade"], 1)

    def test_shield_crafting_uses_expedition_materials(self):
        self.player["inventory"].update(driftwood=2, copper=1)
        act(self.player, "craft", "tide_shield")
        self.assertNotIn("driftwood", self.player["inventory"])
        self.assertNotIn("copper", self.player["inventory"])
        self.assertEqual(self.player["inventory"]["tide_shield"], 1)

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
        self.assertEqual(self.player["hp"], 0)
        self.assertEqual(self.player["rest"]["ends_at"], 1120)
        self.assertFalse(settle_rest(self.player, 1119.9))
        self.assertTrue(settle_rest(self.player, 1120))
        self.assertEqual(self.player["hp"], 32)
        self.assertEqual(self.player["cooldowns"]["rest"], 1420)

    def test_rest_resume_and_interrupt_credit_elapsed_recovery_once(self):
        hurt(self.player, 10)
        rest_action(self.player, now=1000)
        self.player = json.loads(json.dumps(self.player))
        rest_id = self.player["rest"]["id"]
        self.assertIn("восстановится 5", rest_action(self.player, now=1020))
        self.assertEqual(self.player["rest"]["id"], rest_id)
        self.assertIn("восстановится 5", profile(self.player, now=1020))
        self.assertEqual(self.player["hp"], 22)
        self.assertIn("Привал прерван", rest_action(self.player, "interrupt", now=1020, expected_id=rest_id))
        self.assertEqual(self.player["hp"], 27)
        self.assertNotIn("rest", self.player)
        for stale_action in ("interrupt", "refresh"):
            with self.assertRaisesRegex(RpgError, "устарела"):
                rest_action(self.player, stale_action, now=1040, expected_id=rest_id)
        self.assertEqual(self.player["hp"], 27)
        self.assertEqual(self.player["cooldowns"]["rest"], 1320)

    def test_rest_refresh_settles_at_deadline_and_does_not_extend_offline_cooldown(self):
        hurt(self.player, 4)
        rest_action(self.player, now=1000)
        rest_id = self.player["rest"]["id"]
        self.assertIn("до <t:1030:R>", rest_action(self.player, "refresh", now=1029, expected_id=rest_id))
        self.assertEqual(self.player["hp"], 28)
        self.assertIn("Привал завершён", rest_action(self.player, "refresh", now=1400, expected_id=rest_id))
        self.assertEqual(self.player["hp"], 32)
        self.assertEqual(self.player["cooldowns"]["rest"], 1330)
        self.assertFalse(settle_rest(self.player, 1400))

    def test_rest_guards_travel_and_active_boss(self):
        hurt(self.player, 8)
        self.player["active_quest_id"] = "boss-quest"
        with self.assertRaisesRegex(RpgError, "квеста с боссом"):
            rest_action(self.player, now=1000)
        self.player.pop("active_quest_id")
        rest_action(self.player, now=1000)
        for action, choice in (("adventure", "force"), ("explore", "shore"), ("use", "salve")):
            with self.assertRaisesRegex(RpgError, "ещё отдыхаете"):
                act(self.player, action, choice, now=1031)
        ensure_rest_finished(self.player, 1032)
        self.assertEqual(self.player["hp"], 32)
        self.assertNotIn("rest", self.player)

    def test_rest_honors_legacy_cooldown_for_healthy_enough_hero(self):
        hurt(self.player, 1)
        self.player["cooldowns"]["rest"] = 1100
        with self.assertRaisesRegex(RpgError, "100 сек"):
            rest_action(self.player, now=1000)
        self.assertNotIn("rest", self.player)
        self.assertIn("Привал начат", rest_action(self.player, now=1100))

    def test_travel_cooldown_applies_to_adventure_and_exploration(self):
        act(self.player, "adventure", "force", now=1000, rng=FirstChoice(16))
        with self.assertRaises(RpgError):
            act(self.player, "explore", "shore", now=1034.9, rng=FirstChoice(16))
        act(self.player, "explore", "shore", now=1035, rng=FirstChoice(16))
        self.assertEqual(self.player["inventory"], {"salve": 1, "cache": 1, "driftwood": 1})
        act(self.player, "chest", rng=FirstChoice(16))
        self.assertNotIn("cache", self.player["inventory"])
        self.assertIn("elixir", self.player["inventory"])

    def test_batch_chests_group_rewards_and_leave_other_rarities(self):
        self.player["inventory"].update(cache=1, rare_cache=CHEST_BATCH_LIMIT, epic_cache=1)
        coins = self.player["coins"]
        result = act(self.player, "chest", "rare", quantity=CHEST_BATCH_LIMIT, rng=FirstChoice(16))
        self.assertIn(f"Походный бальзам ×{CHEST_BATCH_LIMIT}", result)
        self.assertEqual(self.player["coins"], coins + 11 * CHEST_BATCH_LIMIT)
        self.assertEqual(self.player["inventory"], {
            "salve": 1, "cache": 1, "epic_cache": 1, "field_balm": CHEST_BATCH_LIMIT
        })
        act(self.player, "chest", "epic", rng=FirstChoice(16))
        self.assertNotIn("epic_cache", self.player["inventory"])
        self.assertEqual(self.player["inventory"]["tideblade"], 1)

    def test_loot_filter_only_sells_future_drops_at_manual_price(self):
        bag = self.player["inventory"]
        bag["copper"] = 2
        coins = self.player["coins"]
        set_loot_filter(self.player, ["copper", "salve", "copper"])
        self.assertEqual(len(self.player["loot_filter"]), 2)

        result = award(self.player, 0, 3, "copper")
        self.assertIn("Автопродажа: Медный осколок", result)
        self.assertEqual(bag["copper"], 2)
        self.assertEqual(self.player["coins"], coins + 3 + sell_price("copper"))

        act(self.player, "buy", "salve")
        bag["glowleaf"] = 2
        act(self.player, "craft", "salve")
        self.assertEqual(bag["salve"], 3)

        set_loot_filter(self.player, [])
        self.assertNotIn("loot_filter", self.player)
        credit_loot(self.player, "copper", 2)
        self.assertEqual(bag["copper"], 4)

    def test_invalid_filter_leaves_previous_selection_intact(self):
        set_loot_filter(self.player, ["copper"])
        original = deepcopy(self.player)
        with self.assertRaises(RpgError):
            set_loot_filter(self.player, ["salve", "unknown"])
        self.assertEqual(self.player, original)

    def test_batch_separates_autosale_and_kept_items(self):
        class MixedRewards:
            rewards = iter(("elixir", "copper", "copper"))

            def choice(self, options):
                result = next(self.rewards)
                assert result in options
                return result

        self.player["inventory"]["cache"] = 3
        set_loot_filter(self.player, ["copper"])
        coins = self.player["coins"]
        result = act(self.player, "chest", "normal", quantity=3, rng=MixedRewards())
        self.assertIn("Монеты из ларцов: +21", result)
        self.assertIn("В сумку добавлено: Настой зарницы ×1", result)
        self.assertIn("Автопродажа: Медный осколок ×2", result)
        self.assertEqual(self.player["coins"], coins + 21 + 2 * sell_price("copper"))
        self.assertEqual(self.player["inventory"], {"salve": 1, "elixir": 1})

    def test_chest_batch_rejects_bad_rarity_count_and_shortage_before_drawing(self):
        self.player["inventory"]["rare_cache"] = 1
        original = deepcopy(self.player)
        for rarity, quantity in (
            ("missing", 1), ("rare", 2), ("rare", 0), ("rare", True), ("rare", CHEST_BATCH_LIMIT + 1)
        ):
            with self.subTest(rarity=rarity, quantity=quantity):
                with self.assertRaises(RpgError):
                    act(self.player, "chest", rarity, quantity=quantity, rng=None)
                self.assertEqual(self.player, original)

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

    def test_companion_cannot_leave_while_player_is_in_boss_quest(self):
        hero = new_player("Мира", "mystic")
        act(hero, "companion_adopt", "moth", now=1000)
        hero["active_quest_id"] = "boss-quest"
        with self.assertRaises(RpgError):
            act(hero, "companion_send", now=1000)
        self.assertIsNone(hero["companion"]["returns_at"])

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
