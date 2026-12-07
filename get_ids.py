import asyncio, os
from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import Message
from dotenv import load_dotenv
load_dotenv()
dp=Dispatcher()
@dp.message(Command('start'))
async def start(m:Message):
    if m.chat.type=='private': await m.answer(f'Your Telegram ID: {m.from_user.id}')
async def main():
    await dp.start_polling(Bot(os.environ['BOT_TOKEN']))
asyncio.run(main())
