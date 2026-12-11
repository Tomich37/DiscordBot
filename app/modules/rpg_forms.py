"""Формы RPG для действий с количеством и участником сделки."""

import disnake

from app.modules import rpg_game as game
from app.modules.interaction_response import defer_interaction
from app.modules.rpg_channel import allow_component
from app.modules.rpg_coin_transfer import MAX_COIN_TRANSFER, launch_coin_transfer
from app.modules.rpg_trade import MAX_TRADE_PRICE, launch_trade


def _select(field, label, options, *, hints=None):
    return disnake.ui.Label(label, disnake.ui.StringSelect(
        custom_id=field, options=[
            disnake.SelectOption(label=name[:100], value=key, description=hints[key] if hints else None)
            for key, name in options.items()
        ],
    ))


def _number(field, label, maximum, *, default=None):
    return disnake.ui.Label(label, disnake.ui.TextInput(
        custom_id=field, value=default, max_length=len(str(maximum)),
    ))


def _amount(values, field, minimum, maximum):
    raw = values.get(field, "")
    if not raw.isascii() or not raw.isdecimal() or len(raw) > len(str(maximum)) or not minimum <= int(raw) <= maximum:
        raise game.RpgError(f"Введите целое число от {minimum} до {maximum}.")
    return int(raw)


class ActionForm(disnake.ui.Modal):
    def __init__(self, dashboard, action, player, offer_group="all", request_group="other"):
        self.dashboard = dashboard
        self.action = action
        self.submitted = False
        if action == "train":
            title = "Распределить очки"
            components = [_select("choice", "Характеристика", game.ATTRIBUTES), _number("amount", "Сколько очков вложить", game.MAX_LEVEL, default="1")]
        elif action == "chest":
            title = "Открыть ларцы"
            components = [_select("choice", "Редкость", {
                key: label for key, label in game.CHEST_TYPES.items() if player["inventory"].get(game.CHEST_ITEMS[key])
            }, hints={key: game.chest_odds(key) for key in game.CHEST_TYPES}),
                _number("amount", "Сколько открыть", game.CHEST_BATCH_LIMIT, default="1")]
        else:
            title = {"transfer": "Перевести монеты", "exchange": "Предложить обмен", "sale": "Предложить продажу"}[action]
            components = [disnake.ui.Label("Получатель", disnake.ui.UserSelect(custom_id="member"))]
            if action == "transfer":
                components.append(_number("amount", "Сумма перевода", MAX_COIN_TRANSFER))
            else:
                components.extend((
                    _select("offer", "Предлагаемый предмет", {
                        key: f"{game.ITEMS[key].name} · в сумке {player['inventory'][key]}"
                        for key in game.action_choices(player, "sell")
                        if offer_group == "all" or game.item_group(key) == offer_group
                    }),
                    _number("offer_quantity", "Сколько отдаёте", 99, default="1"),
                ))
                if action == "sale":
                    components.append(_number("price", "Цена всей партии", MAX_TRADE_PRICE))
                else:
                    components.extend((
                        _select("request", "Предмет, который хотите получить", {
                            key: f"{item.name} · {game.item_rarity(key)}" for key, item in game.ITEMS.items()
                            if game.item_group(key) == request_group
                        }),
                        _number("request_quantity", "Сколько хотите получить", 99, default="1"),
                    ))
        super().__init__(title=title, components=components)

    async def callback(self, inter):
        dashboard = self.dashboard
        if (inter.guild_id, inter.author.id) != dashboard.key:
            await inter.response.send_message("Эта форма открыта для другого игрока.", ephemeral=True)
            return
        if not await allow_component(inter, dashboard.storage):
            return
        if not await defer_interaction(inter, inter.bot.logger, "формы RPG", with_message=True, ephemeral=True):
            return
        if self.submitted:
            await inter.edit_original_response(content="Эта форма уже отправлена. Откройте её заново из профиля.")
            return
        self.submitted = True
        inter.bot._deferred_interactions[inter.id] = True
        try:
            await self._submit(inter, dashboard.storage)
        except game.RpgError as error:
            await inter.edit_original_response(content=str(error))
        finally:
            inter.bot._deferred_interactions.pop(inter.id, None)

    async def _submit(self, inter, storage):
        values = inter.values
        action = self.action
        if action in {"transfer", "exchange", "sale"}:
            members = inter.resolved_values.get("member") or []
            if len(members) != 1 or not isinstance(members[0], disnake.Member):
                raise game.RpgError("Выберите участника сервера.")
            if action == "transfer":
                await launch_coin_transfer(inter, storage, members[0], _amount(values, "amount", 1, MAX_COIN_TRANSFER))
                return
            offers = values.get("offer") or []
            requests = values.get("request") or []
            if len(offers) != 1 or (action == "exchange" and len(requests) != 1):
                raise game.RpgError("Выберите предметы сделки.")
            await launch_trade(
                inter, storage, members[0], offers[0], requests[0] if requests else None,
                _amount(values, "offer_quantity", 1, 99),
                _amount(values, "request_quantity", 1, 99) if action == "exchange" else 1,
                price=_amount(values, "price", 1, MAX_TRADE_PRICE) if action == "sale" else None,
            )
            return

        chosen = values.get("choice") or []
        if len(chosen) != 1:
            raise game.RpgError("Выберите один вариант из списка.")
        maximum = game.CHEST_BATCH_LIMIT if action == "chest" else game.MAX_LEVEL
        quantity = _amount(values, "amount", 1, maximum)
        page = "pack" if action == "chest" else "details"
        result = await self.dashboard._play(lambda player: game.act(player, action, chosen[0], quantity=quantity))
        await self.dashboard._show(inter, page, result)
