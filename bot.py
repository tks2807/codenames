# -*- coding: utf-8 -*-
"""Telegram-бот «Кодовые имена» для групповых чатов.

Запуск:
    export TELEGRAM_TOKEN="123:ABC..."
    python bot.py

Краткий сценарий партии в группе:
    /newgame  -> выбрать набор слов и собрать команды кнопками
    /startgame-> бот раздаёт капитанам ключ в личку и выкладывает поле
    /clue слово число  -> капитан активной команды даёт намёк
    агенты жмут на слова, чтобы угадывать; «🏁 Закончить ход» — остановиться
"""

import asyncio
import logging
import os

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ChatType, ParseMode
from telegram.error import BadRequest, Forbidden
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from game import EMOJI, TEAM_NAME, CardType, Game, Phase, other_team
from words import PACKS, get_words, pack_title

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("codenames")

# chat_id -> Game
GAMES: dict[int, Game] = {}


# ============================ ВСПОМОГАТЕЛЬНОЕ ============================

def display_name(update: Update) -> str:
    u = update.effective_user
    name = u.first_name or u.username or str(u.id)
    return name[:24]


def remember(game: Game, update: Update):
    u = update.effective_user
    game.names[u.id] = (u.first_name or u.username or str(u.id))[:24]


def name_of(game: Game, user_id: int) -> str:
    return game.names.get(user_id, "Игрок")


# ----------------------------- ЛОББИ -----------------------------

def lobby_text(game: Game) -> str:
    def members(team: CardType) -> str:
        master = game.master_of(team)
        people = []
        for uid in game.team_set(team):
            mark = " 🕵️" if uid == master else ""
            people.append(f"{name_of(game, uid)}{mark}")
        return ", ".join(people) if people else "—"

    return (
        "🎯 <b>Кодовые имена</b> — лобби\n"
        f"Набор слов: <b>{pack_title(game.pack)}</b>\n\n"
        f"🔴 <b>Красные:</b> {members(CardType.RED)}\n"
        f"🔵 <b>Синие:</b> {members(CardType.BLUE)}\n\n"
        "🕵️ — капитан (видит ключ в личке)\n"
        "Жмите кнопки, чтобы войти в команду или стать капитаном.\n"
        "Когда готовы — «▶️ Начать игру»."
    )


def lobby_keyboard(game: Game) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🔴 В красные", callback_data="join:red"),
            InlineKeyboardButton("🔵 В синие", callback_data="join:blue"),
        ],
        [
            InlineKeyboardButton("🕵️ Капитан 🔴", callback_data="master:red"),
            InlineKeyboardButton("🕵️ Капитан 🔵", callback_data="master:blue"),
        ],
    ]
    # Кнопки выбора набора слов (по 3 в ряд), выбранный помечен ✅.
    pack_order = ["classic", "cinema", "anime", "football", "history",
                  "celebrity", "mix"]
    line = []
    for key in pack_order:
        title, _ = PACKS[key]
        mark = "✅ " if key == game.pack else ""
        line.append(InlineKeyboardButton(mark + title, callback_data=f"pack:{key}"))
        if len(line) == 3:
            rows.append(line)
            line = []
    if line:
        rows.append(line)
    rows.append([
        InlineKeyboardButton("🚪 Выйти", callback_data="leave"),
        InlineKeyboardButton("▶️ Начать игру", callback_data="start"),
    ])
    rows.append([InlineKeyboardButton("❌ Отменить", callback_data="cancel")])
    return InlineKeyboardMarkup(rows)


# ----------------------------- ПОЛЕ -----------------------------

def status_text(game: Game) -> str:
    if game.phase == Phase.FINISHED:
        win = game.winner
        if game.end_reason == "assassin":
            head = f"💀 Команда наткнулась на убийцу!\n🏆 Победа: {TEAM_NAME[win]}"
        else:
            head = f"🏆 {TEAM_NAME[win]} нашли всех агентов и победили!"
        return head + "\n\nВся раскладка открыта ниже. /newgame — сыграть ещё."

    red = game.remaining(CardType.RED)
    blue = game.remaining(CardType.BLUE)
    head = f"🔴 осталось {red}   |   🔵 осталось {blue}"
    turn = TEAM_NAME[game.current]

    if game.phase == Phase.CLUE:
        master = name_of(game, game.master_of(game.current))
        body = (f"Ход: {turn}\n"
                f"Капитан <b>{master}</b>, дайте намёк командой:\n"
                f"<code>/clue слово число</code>")
    else:  # GUESS
        num = "∞" if game.clue_number == 0 else str(game.clue_number)
        word = (game.clue_word or "").upper()
        body = (f"Ход: {turn}\n"
                f"💡 Намёк: <b>{word}</b> {num}\n"
                f"Осталось догадок: <b>{game.guesses_left}</b>\n"
                f"Жмите на слова. Минимум одна догадка.")
    return f"{head}\n\n{body}"


def board_keyboard(game: Game, reveal_all: bool = False,
                   interactive: bool = True) -> InlineKeyboardMarkup:
    """Сетка 5×5. interactive=False делает кнопки неактивными (для старого поля)."""
    rows = []
    for r in range(5):
        row = []
        for c in range(5):
            i = r * 5 + c
            card = game.board[i]
            if card.revealed or reveal_all:
                label = f"{EMOJI[card.type]}{card.word}"
                row.append(InlineKeyboardButton(label, callback_data="noop"))
            elif not interactive:
                row.append(InlineKeyboardButton(card.word, callback_data="noop"))
            else:
                row.append(InlineKeyboardButton(card.word, callback_data=f"g:{i}"))
        rows.append(row)

    if interactive and game.phase == Phase.GUESS:
        rows.append([InlineKeyboardButton("🏁 Закончить ход", callback_data="endturn")])
    return InlineKeyboardMarkup(rows)


def key_text(game: Game) -> str:
    """Ключ для капитана (личное сообщение): сетка 5×5 с цветами."""
    lines = [
        "🔑 <b>Твой ключ</b>",
        f"Первой ходит {TEAM_NAME[game.starting]} "
        f"(их {9 if game.starting == game.current else 8} агентов).",
        "",
    ]
    for r in range(5):
        cells = []
        for c in range(5):
            card = game.board[r * 5 + c]
            cells.append(f"{EMOJI[card.type]}{card.word}")
        lines.append("  ".join(cells))
    lines.append("")
    lines.append("🟥 красные  🟦 синие  ⬜️ мирные  💀 убийца")
    return "\n".join(lines)


async def edit_board(context: ContextTypes.DEFAULT_TYPE, game: Game,
                     reveal_all: bool = False):
    """Обновляет текущее (активное) поле на месте — для догадок внутри хода."""
    if game.board_msg_id is None:
        return
    try:
        await context.bot.edit_message_text(
            chat_id=game.chat_id,
            message_id=game.board_msg_id,
            text=status_text(game),
            reply_markup=board_keyboard(game, reveal_all=reveal_all),
            parse_mode=ParseMode.HTML,
        )
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            log.warning("edit_board: %s", e)


async def retire_board(context: ContextTypes.DEFAULT_TYPE, game: Game):
    """«Замораживает» старое поле: оставляет видимым, но кнопки делает неактивными."""
    if game.board_msg_id is None:
        return
    try:
        await context.bot.edit_message_reply_markup(
            chat_id=game.chat_id,
            message_id=game.board_msg_id,
            reply_markup=board_keyboard(game, interactive=False),
        )
    except BadRequest:
        pass


async def post_board(context: ContextTypes.DEFAULT_TYPE, game: Game):
    """Публикует НОВОЕ сообщение с полем внизу чата, заморозив предыдущее."""
    await retire_board(context, game)
    msg = await context.bot.send_message(
        chat_id=game.chat_id,
        text=status_text(game),
        reply_markup=board_keyboard(game),
        parse_mode=ParseMode.HTML,
    )
    game.board_msg_id = msg.message_id


async def send_keys(context: ContextTypes.DEFAULT_TYPE, game: Game) -> list[CardType]:
    """Рассылает ключи капитанам в личку. Возвращает команды, до кого не дошло."""
    failed = []
    for team in (CardType.RED, CardType.BLUE):
        uid = game.master_of(team)
        try:
            await context.bot.send_message(
                chat_id=uid, text=key_text(game), parse_mode=ParseMode.HTML
            )
        except Forbidden:
            failed.append(team)
        except BadRequest as e:
            log.warning("send_keys: %s", e)
            failed.append(team)
    return failed


# ============================ КОМАНДЫ ============================

HELP = (
    "🎯 <b>Кодовые имена</b> — бот для групп\n\n"
    "<b>Как играть:</b>\n"
    "1) В групповом чате: /newgame\n"
    "2) Выберите набор слов и соберите две команды кнопками. "
    "В каждой команде выберите капитана (🕵️).\n"
    "3) /startgame — бот пришлёт капитанам ключ в личку и выложит поле.\n"
    "4) Капитан активной команды даёт намёк: <code>/clue слово число</code>\n"
    "5) Агенты жмут на слова. Верно — продолжаете, ошибка — ход переходит. "
    "Натолкнётесь на 💀 убийцу — мгновенный проигрыш.\n\n"
    "<b>Важно:</b> чтобы получить ключ, капитан должен заранее написать боту "
    "в личку (нажать /start у бота). Если ключ не пришёл — /mykey в группе.\n\n"
    "<b>Команды:</b> /newgame /startgame /clue /mykey /status /endgame"
)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_html(HELP)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_html(HELP)


async def cmd_newgame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await update.message.reply_text("Эта команда работает только в групповом чате.")
        return

    existing = GAMES.get(chat.id)
    if existing and existing.phase != Phase.FINISHED:
        await update.message.reply_text(
            "В этом чате уже идёт партия. Завершите её: /endgame"
        )
        return

    game = Game(chat_id=chat.id)
    GAMES[chat.id] = game
    remember(game, update)
    msg = await update.message.reply_html(
        lobby_text(game), reply_markup=lobby_keyboard(game)
    )
    game.lobby_msg_id = msg.message_id


async def cmd_startgame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    game = GAMES.get(chat.id)
    if not game or game.phase != Phase.LOBBY:
        await update.message.reply_text("Нет лобби. Создайте партию: /newgame")
        return
    await do_start(update, context, game)


async def do_start(update_or_query, context, game: Game):
    ok, reason = game.can_start()
    if not ok:
        await context.bot.send_message(game.chat_id, "⚠️ " + reason)
        return

    game.setup_board(get_words(game.pack))

    failed = await send_keys(context, game)

    # Убираем кнопки из лобби.
    try:
        await context.bot.edit_message_reply_markup(
            chat_id=game.chat_id, message_id=game.lobby_msg_id, reply_markup=None
        )
    except BadRequest:
        pass

    intro = (
        f"🚀 Игра началась! Набор: <b>{pack_title(game.pack)}</b>\n"
        f"Первыми ходят {TEAM_NAME[game.starting]}."
    )
    if failed:
        me = await context.bot.get_me()
        names = ", ".join(
            name_of(game, game.master_of(t)) + f" ({TEAM_NAME[t]})" for t in failed
        )
        intro += (
            f"\n\n⚠️ Не удалось отправить ключ: {names}.\n"
            f"Капитан, напишите боту @{me.username} в личку (/start), "
            f"затем в группе — /mykey."
        )
    await context.bot.send_message(game.chat_id, intro, parse_mode=ParseMode.HTML)

    await post_board(context, game)


async def cmd_clue(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    game = GAMES.get(chat.id)
    user = update.effective_user
    if not game or game.phase == Phase.LOBBY:
        await update.message.reply_text("Партия не идёт. /newgame")
        return
    if game.phase == Phase.FINISHED:
        await update.message.reply_text("Игра окончена. /newgame")
        return
    if game.phase != Phase.CLUE:
        await update.message.reply_text("Сейчас команда угадывает, намёк не нужен.")
        return
    if user.id != game.master_of(game.current):
        await update.message.reply_text(
            f"Намёк даёт только капитан активной команды ({TEAM_NAME[game.current]})."
        )
        return

    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "Формат: /clue слово число\nНапример: /clue африка 2  (0 = без лимита)"
        )
        return

    *word_parts, num_raw = args
    word = " ".join(word_parts)
    try:
        number = int(num_raw)
        if number < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Число должно быть целым ≥ 0 (0 — без лимита).")
        return

    game.set_clue(word, number)
    num_disp = "∞" if number == 0 else str(number)
    await context.bot.send_message(
        game.chat_id,
        f"💡 {TEAM_NAME[game.current]} — намёк: <b>{word.upper()}</b> {num_disp}",
        parse_mode=ParseMode.HTML,
    )
    # Новое поле внизу чата — на этот ход команды.
    await post_board(context, game)


async def cmd_mykey(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await update.message.reply_text(
            "Используйте /mykey в групповом чате, где идёт партия."
        )
        return
    game = GAMES.get(chat.id)
    user = update.effective_user
    if not game or not game.board:
        await update.message.reply_text("Партия ещё не началась.")
        return
    team = None
    if user.id == game.red_master:
        team = CardType.RED
    elif user.id == game.blue_master:
        team = CardType.BLUE
    if team is None:
        await update.message.reply_text("Ключ доступен только капитанам.")
        return
    try:
        await context.bot.send_message(
            chat_id=user.id, text=key_text(game), parse_mode=ParseMode.HTML
        )
        await update.message.reply_text("🔑 Отправил ключ в личку.")
    except Forbidden:
        me = await context.bot.get_me()
        await update.message.reply_text(
            f"Не могу написать в личку. Сначала откройте @{me.username} и нажмите /start."
        )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    game = GAMES.get(update.effective_chat.id)
    if not game:
        await update.message.reply_text("Партии нет. /newgame")
        return
    if game.phase == Phase.LOBBY:
        await update.message.reply_html(lobby_text(game))
    else:
        await update.message.reply_html(status_text(game))


async def cmd_endgame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if GAMES.pop(chat.id, None):
        await update.message.reply_text("Партия завершена. /newgame — начать заново.")
    else:
        await update.message.reply_text("Активной партии нет.")


# ============================ КНОПКИ ============================

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    chat_id = query.message.chat.id
    user = query.from_user
    game = GAMES.get(chat_id)

    if data == "noop":
        await query.answer()
        return

    if not game:
        await query.answer("Партия не найдена. /newgame", show_alert=True)
        return

    # ----- лобби -----
    if data.startswith(("join:", "master:", "pack:")) or data in ("leave", "start", "cancel"):
        if game.phase != Phase.LOBBY:
            await query.answer("Игра уже идёт.")
            return
        game.names[user.id] = (user.first_name or user.username or str(user.id))[:24]

        if data == "join:red":
            game.join(CardType.RED, user.id)
        elif data == "join:blue":
            game.join(CardType.BLUE, user.id)
        elif data == "master:red":
            game.set_master(CardType.RED, user.id)
        elif data == "master:blue":
            game.set_master(CardType.BLUE, user.id)
        elif data == "leave":
            game.leave(user.id)
        elif data.startswith("pack:"):
            game.pack = data.split(":", 1)[1]
        elif data == "cancel":
            GAMES.pop(chat_id, None)
            await query.edit_message_text("❌ Лобби отменено. /newgame — заново.")
            await query.answer()
            return
        elif data == "start":
            await query.answer()
            await do_start(query, context, game)
            return

        try:
            await query.edit_message_text(
                lobby_text(game), reply_markup=lobby_keyboard(game),
                parse_mode=ParseMode.HTML,
            )
        except BadRequest:
            pass
        await query.answer()
        return

    # ----- завершить ход -----
    if data == "endturn":
        if game.phase != Phase.GUESS:
            await query.answer("Сейчас не ваш ход.")
            return
        if game.team_of(user.id) != game.current:
            await query.answer("Это не ваш ход.")
            return
        if user.id == game.master_of(game.current):
            await query.answer("Капитан не угадывает.")
            return
        if not game.can_end_turn():
            await query.answer("Сначала сделайте хотя бы одну догадку.", show_alert=True)
            return
        prev = game.current
        game.end_turn()
        await query.answer("Ход завершён.")
        await retire_board(context, game)
        await context.bot.send_message(
            chat_id,
            f"⏭️ {TEAM_NAME[prev]} закончили ход. Теперь {TEAM_NAME[game.current]}.\n"
            f"Капитан, дайте намёк: /clue слово число",
        )
        return

    # ----- догадка -----
    if data.startswith("g:"):
        if game.phase != Phase.GUESS:
            await query.answer("Сейчас капитан даёт намёк.")
            return
        team = game.team_of(user.id)
        if team is None:
            await query.answer("Вы не в игре.")
            return
        if team != game.current:
            await query.answer("Не ваш ход.")
            return
        if user.id == game.master_of(game.current):
            await query.answer("Капитан не угадывает 🙂")
            return

        index = int(data.split(":", 1)[1])
        res = game.apply_guess(index)
        outcome = res["outcome"]

        if outcome == "already":
            await query.answer("Уже открыто.")
            return

        card = res["card"]
        guesser = (user.first_name or "Игрок")[:24]

        if outcome == "assassin":
            await query.answer("💀 Убийца!", show_alert=True)
            await edit_board(context, game, reveal_all=True)
            await context.bot.send_message(
                chat_id,
                f"💀 <b>{guesser}</b> открыл «{card.word}» — это УБИЙЦА!\n"
                f"🏆 Побеждают {TEAM_NAME[res['winner']]}.",
                parse_mode=ParseMode.HTML,
            )
            GAMES[chat_id] = game
            return

        if outcome == "win":
            await query.answer("🏆 Победа!")
            await edit_board(context, game, reveal_all=True)
            await context.bot.send_message(
                chat_id,
                f"🏆 {TEAM_NAME[res['winner']]} нашли всех агентов и победили!\n"
                f"/newgame — сыграть ещё.",
                parse_mode=ParseMode.HTML,
            )
            return

        # обычное открытие
        emoji = EMOJI[card.type]
        if outcome in ("correct", "correct_end"):
            await query.answer(f"{emoji} {card.word} — верно!")
        else:  # wrong
            kind = "мирный житель" if card.type == CardType.CIVILIAN else "чужой агент"
            await query.answer(f"{emoji} {card.word} — {kind}. Ход переходит.")

        if outcome == "correct":
            # Ход продолжается — обновляем то же поле на месте.
            await edit_board(context, game)
        else:
            # Ход перешёл — замораживаем поле, новое появится после намёка.
            await retire_board(context, game)
            await context.bot.send_message(
                chat_id,
                f"⏭️ Ход переходит к {TEAM_NAME[game.current]}.\n"
                f"Капитан, дайте намёк: /clue слово число",
            )
        return

    await query.answer()


# ============================ ЗАПУСК ============================

def main():
    # Подхватываем токен из файла .env, если он есть.
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    token = (os.environ.get("TELEGRAM_TOKEN") or "").strip()
    if not token:
        raise SystemExit(
            "Не задан TELEGRAM_TOKEN. Получите токен у @BotFather и впишите его\n"
            "в файл .env:  TELEGRAM_TOKEN=123:ABC...\n"
            'или задайте переменную окружения: export TELEGRAM_TOKEN="123:ABC..."'
        )

    # Python 3.14: asyncio.get_event_loop() больше не создаёт цикл сам,
    # а run_polling() в PTB 21.x на это рассчитывает. Создаём цикл явно.
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("newgame", cmd_newgame))
    app.add_handler(CommandHandler("startgame", cmd_startgame))
    app.add_handler(CommandHandler("clue", cmd_clue))
    app.add_handler(CommandHandler("mykey", cmd_mykey))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("endgame", cmd_endgame))
    app.add_handler(CallbackQueryHandler(on_callback))

    log.info("Бот запущен. Ctrl+C для остановки.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()