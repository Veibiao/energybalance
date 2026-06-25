import os
import json
import logging

import discord
from discord.ext import commands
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

SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]

intents = discord.Intents.default()
intents.message_content = True  # обязательно включить в Discord Developer Portal

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

_sheet_cache = None


def get_sheet():
    """Подключается к Google Sheets. Кэширует объект листа между вызовами."""
    global _sheet_cache
    if _sheet_cache is not None:
        return _sheet_cache

    if CREDS_JSON:
        info = json.loads(CREDS_JSON)
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    else:
        creds = Credentials.from_service_account_file(CREDS_FILE, scopes=SCOPES)

    client = gspread.authorize(creds)
    spreadsheet = client.open_by_key(SHEET_ID)
    sheet = spreadsheet.worksheet(SHEET_NAME) if SHEET_NAME else spreadsheet.sheet1

    _sheet_cache = sheet
    return sheet


@bot.event
async def on_ready():
    log.info(f"Бот запущен как {bot.user} (id: {bot.user.id})")


@bot.command(name="balance", aliases=["bal"])
async def balance(ctx: commands.Context, *, nickname: str = None):
    if not nickname:
        await ctx.send("Укажи ник: `!balance <ник>`")
        return

    try:
        sheet = get_sheet()
        rows = sheet.get_all_values()
    except Exception as e:
        log.exception("Ошибка при обращении к Google Sheets")
        await ctx.send("⚠️ Не удалось получить данные из таблицы. Попробуй позже.")
        return

    target = nickname.strip().lower()
    found_balance = None

    for row in rows:
        if len(row) >= 2 and row[0].strip().lower() == target:
            found_balance = row[1].strip()
            break

    if found_balance is not None:
        await ctx.send(f"💰 Баланс **{nickname}**: {found_balance}")
    else:
        await ctx.send(f"❌ Ник **{nickname}** не найден в таблице.")


@balance.error
async def balance_error(ctx: commands.Context, error):
    await ctx.send("Что-то пошло не так с командой. Формат: `!balance <ник>`")
    log.exception(error)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise RuntimeError("DISCORD_TOKEN не задан (см. .env)")
    if not SHEET_ID:
        raise RuntimeError("GOOGLE_SHEET_ID не задан (см. .env)")

    bot.run(DISCORD_TOKEN)
