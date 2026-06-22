# -*- coding: utf-8 -*-
"""Логика игры «Кодовые имена» (без привязки к Telegram).

Правила реализованы по PDF:
- поле 5×5 (25 карт);
- начинающая команда ищет 9 агентов, вторая — 8;
- 7 мирных жителей, 1 убийца;
- верная догадка — ход продолжается, неверная — ход переходит;
- контакт с убийцей — мгновенное поражение;
- победа — когда команда нашла всех своих агентов;
- догадок можно сделать не больше, чем «число намёка + 1», но минимум 1.
"""

import random
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class CardType(str, Enum):
    RED = "red"
    BLUE = "blue"
    CIVILIAN = "civilian"
    ASSASSIN = "assassin"


class Phase(str, Enum):
    LOBBY = "lobby"      # сбор игроков
    CLUE = "clue"        # ждём намёк капитана
    GUESS = "guess"      # команда угадывает
    FINISHED = "finished"


EMOJI = {
    CardType.RED: "🟥",
    CardType.BLUE: "🟦",
    CardType.CIVILIAN: "⬜️",
    CardType.ASSASSIN: "💀",
}

TEAM_NAME = {CardType.RED: "🔴 Красные", CardType.BLUE: "🔵 Синие"}


def other_team(team: CardType) -> CardType:
    return CardType.BLUE if team == CardType.RED else CardType.RED


@dataclass
class Card:
    word: str
    type: CardType
    revealed: bool = False


@dataclass
class Game:
    chat_id: int
    pack: str = "classic"

    board: list = field(default_factory=list)
    red_team: set = field(default_factory=set)
    blue_team: set = field(default_factory=set)
    red_master: Optional[int] = None
    blue_master: Optional[int] = None
    names: dict = field(default_factory=dict)        # user_id -> отображаемое имя

    phase: Phase = Phase.LOBBY
    current: CardType = CardType.RED                  # чей сейчас ход
    starting: CardType = CardType.RED

    clue_word: Optional[str] = None
    clue_number: int = 0
    guesses_left: int = 0
    guessed_this_turn: bool = False

    lobby_msg_id: Optional[int] = None
    board_msg_id: Optional[int] = None
    winner: Optional[CardType] = None
    end_reason: Optional[str] = None                  # "all" | "assassin"

    # ---------- лобби ----------

    def team_set(self, team: CardType) -> set:
        return self.red_team if team == CardType.RED else self.blue_team

    def set_master(self, team: CardType, user_id: int):
        if team == CardType.RED:
            self.red_master = user_id
            self.red_team.add(user_id)
        else:
            self.blue_master = user_id
            self.blue_team.add(user_id)

    def master_of(self, team: CardType):
        return self.red_master if team == CardType.RED else self.blue_master

    def join(self, team: CardType, user_id: int):
        other = other_team(team)
        self.team_set(other).discard(user_id)
        if self.master_of(other) == user_id:
            if other == CardType.RED:
                self.red_master = None
            else:
                self.blue_master = None
        self.team_set(team).add(user_id)

    def leave(self, user_id: int):
        self.red_team.discard(user_id)
        self.blue_team.discard(user_id)
        if self.red_master == user_id:
            self.red_master = None
        if self.blue_master == user_id:
            self.blue_master = None

    def can_start(self):
        """Возвращает (ok, причина)."""
        if self.red_master is None or self.blue_master is None:
            return False, "Нужны капитаны для обеих команд."
        red_guessers = self.red_team - {self.red_master}
        blue_guessers = self.blue_team - {self.blue_master}
        if not red_guessers or not blue_guessers:
            return False, "В каждой команде нужен хотя бы один агент кроме капитана."
        return True, ""

    # ---------- старт партии ----------

    def setup_board(self, words):
        chosen = random.sample(list(dict.fromkeys(words)), 25)
        self.starting = random.choice([CardType.RED, CardType.BLUE])
        second = other_team(self.starting)
        types = (
            [self.starting] * 9
            + [second] * 8
            + [CardType.CIVILIAN] * 7
            + [CardType.ASSASSIN] * 1
        )
        random.shuffle(types)
        self.board = [Card(w, t) for w, t in zip(chosen, types)]
        self.current = self.starting
        self.phase = Phase.CLUE
        self.clue_word = None
        self.clue_number = 0
        self.guesses_left = 0
        self.guessed_this_turn = False

    # ---------- ход игры ----------

    def remaining(self, team: CardType) -> int:
        return sum(1 for c in self.board if c.type == team and not c.revealed)

    def team_of(self, user_id: int):
        if user_id in self.red_team:
            return CardType.RED
        if user_id in self.blue_team:
            return CardType.BLUE
        return None

    def set_clue(self, word: str, number: int):
        self.clue_word = word
        self.clue_number = number
        if number == 0:
            # 0 / «любое» — без ограничения (до первой ошибки)
            self.guesses_left = sum(1 for c in self.board if not c.revealed)
        else:
            self.guesses_left = number + 1
        self.guessed_this_turn = False
        self.phase = Phase.GUESS

    def end_turn(self):
        self.current = other_team(self.current)
        self.phase = Phase.CLUE
        self.clue_word = None
        self.clue_number = 0
        self.guesses_left = 0
        self.guessed_this_turn = False

    def _finish(self, winner: CardType, reason: str):
        self.phase = Phase.FINISHED
        self.winner = winner
        self.end_reason = reason

    def apply_guess(self, index: int) -> dict:
        """Открывает карту index. Возвращает словарь с результатом.

        outcome: already | assassin | win | correct | correct_end | wrong
        """
        card = self.board[index]
        if card.revealed:
            return {"outcome": "already", "card": card}

        card.revealed = True
        self.guessed_this_turn = True
        res = {"card": card}

        # Убийца — мгновенное поражение текущей команды.
        if card.type == CardType.ASSASSIN:
            winner = other_team(self.current)
            self._finish(winner, "assassin")
            res.update(outcome="assassin", winner=winner)
            return res

        # Команда могла открыть последнюю карту любого цвета — проверяем победу.
        if self.remaining(CardType.RED) == 0:
            self._finish(CardType.RED, "all")
            res.update(outcome="win", winner=CardType.RED)
            return res
        if self.remaining(CardType.BLUE) == 0:
            self._finish(CardType.BLUE, "all")
            res.update(outcome="win", winner=CardType.BLUE)
            return res

        # Своя карта — можно продолжать.
        if card.type == self.current:
            self.guesses_left -= 1
            if self.guesses_left <= 0:
                self.end_turn()
                res["outcome"] = "correct_end"
            else:
                res["outcome"] = "correct"
            return res

        # Мирный или чужой — ход переходит.
        self.end_turn()
        res["outcome"] = "wrong"
        return res

    def can_end_turn(self) -> bool:
        return self.phase == Phase.GUESS and self.guessed_this_turn
