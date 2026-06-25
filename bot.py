import os
import re
import json
import logging
from datetime import datetime

import discord
from discord.ext import commands, tasks
import gspread
from google.oauth2.service_account import Credentials
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("balance-bot")

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
SHEET_ID = os.getenv("GOOGLE_SHEET_ID")
CREDS_FILE = os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
CREDS_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON")  # альтернатива файлу, удобно для хостинга
SHEET_NAME = os.getenv("GOOGLE_SHEET_TAB")  # необязательно, если не задано — берём первый лист
SNAPSHOT_SHEET_NAME = os.getenv("GOOGLE_SNAPSHOT_TAB", "Snapshot")  # технический лист, не трогать руками
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "30"))

HISTORY_HEADER = ["Дата", "Изменение баланса"]
INVALID_SHEET_CHARS = re.compile(r"[\\/\?\*\[\]:]")

# Нужна запись (бот сам создаёт листы и пишет в них), не только чтение
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

intents = discord.Intents.default()
intents.message_content = True  # обязательно включить в Discord Developer Portal

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

_spreadsheet_cache = None


def get_spreadsheet():
    """Подключается к Google Sheets. Кэширует объект таблицы между вызовами."""
    global _spreadsheet_cache
    if _spreadsheet_cache is not None:
        return _spreadsheet_cache

    if CREDS_JSON:
        info = json.loads(CREDS_JSON)
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    else:
        creds = Credentials.from_service_account_file(CREDS_FILE, scopes=SCOPES)

    log.info(f"Используется сервисный аккаунт: {creds.service_account_email}")

    client = gspread.authorize(creds)
    spreadsheet = client.open_by_key(SHEET_ID)

    _spreadsheet_cache = spreadsheet
    return spreadsheet


def get_balance_sheet():
    spreadsheet = get_spreadsheet()
    return spreadsheet.worksheet(SHEET_NAME) if SHEET_NAME else spreadsheet.sheet1


def get_or_create_worksheet(name, header=None):
    spreadsheet = get_spreadsheet()
    try:
        ws = spreadsheet.worksheet(name)
    except gspread.exceptions.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=name, rows=2000, cols=max(len(header) if header else 2, 2))
        if header:
            ws.append_row(header)
    return ws


def sanitize_sheet_title(name: str) -> str:
    """Google Sheets не разрешает \\ / ? * [ ] : в названии листа и больше 100 символов."""
    cleaned = INVALID_SHEET_CHARS.sub("_", name).strip()
    return (cleaned or "unnamed")[:100]


def get_nick_sheet(nickname: str, worksheets_cache: dict):
    """Возвращает лист для конкретного ника, создавая его при необходимости.
    worksheets_cache — словарь {название.lower(): worksheet}, чтобы не дёргать API лишний раз."""
    title = sanitize_sheet_title(nickname)
    key = title.lower()
    if key in worksheets_cache:
        return worksheets_cache[key]

    spreadsheet = get_spreadsheet()
    try:
        ws = spreadsheet.worksheet(title)
    except gspread.exceptions.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=title, rows=1000, cols=2)
        ws.append_row(HISTORY_HEADER)

    worksheets_cache[key] = ws
    return ws


def format_change(old_value: str, new_value: str) -> str:
    """Пытается посчитать числовую разницу. Если баланс не число — просто показывает было/стало."""
    try:
        old_num = float(old_value.replace(",", ".").replace(" ", ""))
        new_num = float(new_value.replace(",", ".").replace(" ", ""))
        delta = new_num - old_num
        sign = "+" if delta >= 0 else ""
        delta_str = f"{sign}{int(delta)}" if delta == int(delta) else f"{sign}{delta}"
        return f"{old_value} \u2192 {new_value} ({delta_str})"
    except (ValueError, AttributeError):
        return f"{old_value} \u2192 {new_value}"


def check_balance_changes():
    """Сверяет текущие балансы со снапшотом и для каждого изменившегося ника
    дописывает строку в его персональный лист."""
    balance_rows = get_balance_sheet().get_all_values()

    snapshot_ws = get_or_create_worksheet(SNAPSHOT_SHEET_NAME, header=["Ник", "Баланс"])
    snapshot_rows = snapshot_ws.get_all_values()[1:]
    snapshot = {r[0].strip().lower(): r[1] for r in snapshot_rows if len(r) >= 2 and r[0].strip()}

    spreadsheet = get_spreadsheet()
    worksheets_cache = {ws.title.lower(): ws for ws in spreadsheet.worksheets()}

    fresh_snapshot_rows = []
    changed_count = 0

    for row in balance_rows:
        if len(row) < 2 or not row[0].strip():
            continue
        nick, value = row[0].strip(), row[1].strip()
        key = nick.lower()
        fresh_snapshot_rows.append([nick, value])

        old_value = snapshot.get(key)
        if old_value is None:
            continue  # видим ника впервые — просто запоминаем, без записи в лог
        if old_value != value:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            change_str = format_change(old_value, value)
            nick_ws = get_nick_sheet(nick, worksheets_cache)
            nick_ws.append_row([timestamp, change_str])
            changed_count += 1

    if changed_count:
        log.info(f"Залогировано изменений баланса: {changed_count}")

    snapshot_ws.clear()
    snapshot_ws.append_row(["Ник", "Баланс"])
    if fresh_snapshot_rows:
        snapshot_ws.append_rows(fresh_snapshot_rows)


@tasks.loop(seconds=POLL_INTERVAL_SECONDS)
async def poll_balance_changes():
    try:
        await bot.loop.run_in_executor(None, check_balance_changes)
    except Exception:
        log.exception("Ошибка при проверке изменений баланса")


@bot.event
async def on_ready():
    log.info(f"Бот запущен как {bot.user} (id: {bot.user.id})")
    if not poll_balance_changes.is_running():
        poll_balance_changes.start()


@bot.command(name="balance", aliases=["bal"])
async def balance(ctx: commands.Context, *, nickname: str = None):
    if not nickname:
        await ctx.send("Укажи ник: `!balance <ник>`")
        return

    try:
        rows = get_balance_sheet().get_all_values()
    except Exception:
        log.exception("Ошибка при обращении к Google Sheets")
        await ctx.send("\u26a0\ufe0f Не удалось получить данные из таблицы. Попробуй позже.")
        return

    target = nickname.strip().lower()
    found_balance = None

    for row in rows:
        if len(row) >= 2 and row[0].strip().lower() == target:
            found_balance = row[1].strip()
            break

    if found_balance is not None:
        await ctx.send(f"\U0001f4b0 Баланс **{nickname}**: {found_balance}")
    else:
        await ctx.send(f"\u274c Ник **{nickname}** не найден в таблице.")


@balance.error
async def balance_error(ctx: commands.Context, error):
    await ctx.send("Что-то пошло не так с командой. Формат: `!balance <ник>`")
    log.exception(error)


@bot.command(name="history", aliases=["hist"])
async def history(ctx: commands.Context, *, args: str = None):
    if not args:
        await ctx.send("Укажи ник: `!history <ник> [количество]` (по умолчанию — 5 последних записей)")
        return

    parts = args.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].isdigit():
        nickname, limit = parts[0], min(int(parts[1]), 20)
    else:
        nickname, limit = args, 5

    title = sanitize_sheet_title(nickname)

    try:
        spreadsheet = get_spreadsheet()
        target_ws = None
        for ws in spreadsheet.worksheets():
            if ws.title.lower() == title.lower():
                target_ws = ws
                break

        if target_ws is None:
            await ctx.send(f"История изменений для **{nickname}** пока пуста — изменений не было.")
            return

        rows = target_ws.get_all_values()[1:]
    except Exception:
        log.exception("Ошибка при чтении истории")
        await ctx.send("\u26a0\ufe0f Не удалось получить историю. Попробуй позже.")
        return

    if not rows:
        await ctx.send(f"История изменений для **{nickname}** пока пуста — изменений не было.")
        return

    matches = rows[-limit:][::-1]
    lines = [f"`{r[0]}` {r[1]}" for r in matches if len(r) >= 2]

    await ctx.send(f"\U0001f4dc История баланса **{nickname}**:\n" + "\n".join(lines))


@history.error
async def history_error(ctx: commands.Context, error):
    await ctx.send("Что-то пошло не так с командой. Формат: `!history <ник> [количество]`")
    log.exception(error)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise RuntimeError("DISCORD_TOKEN не задан (см. .env)")
    if not SHEET_ID:
        raise RuntimeError("GOOGLE_SHEET_ID не задан (см. .env)")

    bot.run(DISCORD_TOKEN)
