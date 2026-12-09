import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import disnake

from app.modules.interaction_response import (
    InitialResponseUnavailable,
    acknowledge_slash_command,
    get_interaction_command_name,
    send_interaction_response,
)


class FakeResponse:
    def __init__(self) -> None:
        self.done = False
        self.ephemeral = None

    def is_done(self) -> bool:
        return self.done

    async def defer(self, *, ephemeral: bool) -> None:
        self.done = True
        self.ephemeral = ephemeral


class FakeInteraction:
    def __init__(self, interaction_id: int) -> None:
        self.id = interaction_id
        self.response = FakeResponse()
        self.bot = None
        self.edited_response = None
        self.sent_response = None
        self.calls = []
        self.followup = SimpleNamespace(send=self.send_followup)

    async def edit_original_response(self, *args, **kwargs):
        self.calls.append("edit")
        self.edited_response = (args, kwargs)

    async def send_followup(self, *args, **kwargs):
        self.calls.append("followup")
        self.sent_response = (args, kwargs)

    async def send(self, *args, **kwargs):
        self.sent_response = (args, kwargs)


class FakeCommandOption:
    def __init__(self, name: str, value=None, options=None) -> None:
        self.name = name
        self.value = value
        self.options = options or []


class FakeCommandData:
    def __init__(self, name: str, options=None) -> None:
        self.name = name
        self.options = options or []


class InteractionResponseTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.bot = SimpleNamespace(_deferred_interactions={})

    async def test_regular_command_is_acknowledged_before_callback_work(self) -> None:
        interaction = FakeInteraction(1)

        await acknowledge_slash_command(self.bot, interaction, "leaderboard")

        self.assertTrue(interaction.response.done)
        self.assertFalse(interaction.response.ephemeral)
        self.assertEqual(self.bot._deferred_interactions[interaction.id], False)

    async def test_expired_discord_interaction_aborts_before_callback(self) -> None:
        interaction = FakeInteraction(15)
        error = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10062, "message": "Unknown interaction"},
        )
        interaction.response.defer = AsyncMock(side_effect=error)
        self.bot.logger = Mock()
        with self.assertRaises(InitialResponseUnavailable):
            await acknowledge_slash_command(self.bot, interaction, "rpg quest")
        interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        self.assertNotIn(interaction.id, self.bot._deferred_interactions)
        self.bot.logger.warning.assert_called_once()

    async def test_other_discord_not_found_is_not_treated_as_expired_interaction(self) -> None:
        interaction = FakeInteraction(16)
        error = disnake.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10008, "message": "Unknown message"},
        )
        interaction.response.defer = AsyncMock(side_effect=error)
        with self.assertRaises(disnake.NotFound):
            await acknowledge_slash_command(self.bot, interaction, "rpg quest")

    async def test_command_name_is_built_from_real_discord_option_tree(self) -> None:
        interaction = FakeInteraction(10)
        interaction.application_command = SimpleNamespace(
            name="add",
            qualified_name="add",
        )
        interaction.data = FakeCommandData(
            "sport",
            options=[
                FakeCommandOption(
                    "add",
                    options=[
                        FakeCommandOption("challenge", value="10к шагов"),
                        FakeCommandOption("amount", value=500),
                    ],
                )
            ],
        )

        command_name = get_interaction_command_name(interaction)

        self.assertEqual(command_name, "sport add")

    async def test_real_sport_join_payload_is_acknowledged_ephemerally(self) -> None:
        interaction = FakeInteraction(11)
        interaction.data = FakeCommandData(
            "sport",
            options=[FakeCommandOption("join", options=[])],
        )

        command_name = get_interaction_command_name(interaction)
        await acknowledge_slash_command(self.bot, interaction, command_name)

        self.assertTrue(interaction.response.done)
        self.assertTrue(interaction.response.ephemeral)

    async def test_personal_command_is_acknowledged_ephemerally(self) -> None:
        interaction = FakeInteraction(4)

        await acknowledge_slash_command(self.bot, interaction, "balance")

        self.assertTrue(interaction.response.done)
        self.assertTrue(interaction.response.ephemeral)

    async def test_coin_transfer_and_duel_are_private_from_first_acknowledgement(self) -> None:
        for index, (command, key) in enumerate((("rpg trade", "coins"), ("rpg adventure", "stake")), start=20):
            with self.subTest(command=command):
                interaction = FakeInteraction(index)
                interaction.filled_options = {key: 10}
                await acknowledge_slash_command(self.bot, interaction, command)
                self.assertTrue(interaction.response.ephemeral)
                self.assertTrue(self.bot._deferred_interactions[index])

    async def test_modal_command_is_not_acknowledged_before_modal(self) -> None:
        interaction = FakeInteraction(5)

        await acknowledge_slash_command(self.bot, interaction, "anonimuska")

        self.assertFalse(interaction.response.done)

    async def test_sport_private_subcommand_is_acknowledged_ephemerally(self) -> None:
        interaction = FakeInteraction(7)

        await acknowledge_slash_command(self.bot, interaction, "sport join")

        self.assertTrue(interaction.response.done)
        self.assertTrue(interaction.response.ephemeral)

    async def test_sport_cancel_waits_for_public_or_private_custom_response(self) -> None:
        interaction = FakeInteraction(13)

        await acknowledge_slash_command(self.bot, interaction, "sport cancel")

        self.assertFalse(interaction.response.done)
        self.assertNotIn(interaction.id, self.bot._deferred_interactions)

    async def test_sport_cancel_my_uses_custom_response(self) -> None:
        interaction = FakeInteraction(14)

        await acknowledge_slash_command(self.bot, interaction, "sport cancel_my")

        self.assertFalse(interaction.response.done)
        self.assertNotIn(interaction.id, self.bot._deferred_interactions)

    async def test_sport_private_response_does_not_create_public_placeholder(self) -> None:
        interaction = FakeInteraction(8)
        interaction.bot = self.bot

        await acknowledge_slash_command(self.bot, interaction, "sport add")
        await send_interaction_response(
            interaction,
            "Результат добавлен.",
            ephemeral=True,
        )

        self.assertEqual(interaction.calls, [])
        self.assertEqual(
            interaction.sent_response,
            (("Результат добавлен.",), {"ephemeral": True}),
        )
        self.assertIsNone(interaction.edited_response)

    async def test_sport_add_success_can_be_public(self) -> None:
        interaction = FakeInteraction(12)
        interaction.bot = self.bot

        await acknowledge_slash_command(self.bot, interaction, "sport add")
        await send_interaction_response(interaction, "Публичный результат")

        self.assertFalse(interaction.response.done)
        self.assertEqual(
            interaction.sent_response,
            (("Публичный результат",), {}),
        )

    async def test_sport_status_remains_public(self) -> None:
        interaction = FakeInteraction(9)

        await acknowledge_slash_command(self.bot, interaction, "sport status")

        self.assertTrue(interaction.response.done)
        self.assertFalse(interaction.response.ephemeral)

    async def test_public_deferred_response_edits_original_command(self) -> None:
        interaction = FakeInteraction(2)
        interaction.bot = self.bot

        await acknowledge_slash_command(self.bot, interaction, "leaderboard")
        await send_interaction_response(
            interaction,
            "Лидерборд",
            embed="embed",
        )

        self.assertTrue(interaction.response.done)
        self.assertFalse(interaction.response.ephemeral)
        self.assertEqual(
            interaction.edited_response,
            (("Лидерборд",), {"embed": "embed"}),
        )
        self.assertIsNone(interaction.sent_response)
        self.assertNotIn(interaction.id, self.bot._deferred_interactions)

    async def test_fast_response_keeps_standard_interaction_send(self) -> None:
        interaction = FakeInteraction(3)
        interaction.bot = self.bot

        await send_interaction_response(interaction, "Понг!")

        self.assertEqual(interaction.sent_response, (("Понг!",), {}))
        self.assertIsNone(interaction.edited_response)

    async def test_private_result_after_public_defer_is_sent_privately_after_ack_edit(self) -> None:
        interaction = FakeInteraction(6)
        interaction.bot = self.bot
        await acknowledge_slash_command(self.bot, interaction, "leaderboard")

        await send_interaction_response(interaction, "Личная ошибка", ephemeral=True)

        self.assertEqual(interaction.calls, ["edit", "followup"])
        self.assertEqual(
            interaction.edited_response,
            ((), {
                "content": "Запрос обработан. Подробности доступны только вам.",
                "embed": None,
                "view": None,
            }),
        )
        self.assertEqual(
            interaction.sent_response,
            (("Личная ошибка",), {"ephemeral": True}),
        )


if __name__ == "__main__":
    unittest.main()
