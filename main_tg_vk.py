import asyncio
import logging
import multiprocessing
import sys
import time
from core import HotelBotCore
from telegram_bot import TelegramBot
from vk_bot import VKBot
import os

# Ваши данные
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
VK_TOKEN = os.getenv("VK_TOKEN")
DB_CONFIG = {
    'host': 'localhost',
    'user': 'root',
    'password': 'Qwerty123',
    'database': 'hotel_bot',
    'auth_plugin': 'mysql_native_password'
}

logging.basicConfig(level=logging.INFO)


def run_vk_process():
    """Запускает VK бота в отдельном процессе."""
    from core import HotelBotCore
    from vk_bot import VKBot

    core = HotelBotCore(DB_CONFIG)
    vk_bot = VKBot(VK_TOKEN, core)
    print("Starting VK bot...")
    try:
        vk_bot.run_forever()
    except Exception as e:
        logging.error(f"VK bot error: {e}")


async def run_telegram_with_retry():
    """Запускает Telegram бота с повторными попытками при ошибках подключения."""
    max_retries = 5
    retry_delay = 5

    for attempt in range(max_retries):
        try:
            core = HotelBotCore(DB_CONFIG)

            # Создаём бота с увеличенными таймаутами
            from telegram.request import HTTPXRequest
            request = HTTPXRequest(
                connection_pool_size=10,
                connect_timeout=30.0,
                read_timeout=30.0,
                write_timeout=30.0,
                pool_timeout=30.0
            )

            tg_bot = TelegramBot(TELEGRAM_TOKEN, core)
            tg_bot.application = tg_bot.application.builder().token(TELEGRAM_TOKEN).request(request).build()
            tg_bot.setup_handlers()

            logging.info(f"Starting Telegram bot (attempt {attempt + 1}/{max_retries})...")
            await tg_bot.run()
            break  # Успешно запустились
        except Exception as e:
            logging.error(f"Telegram bot startup failed (attempt {attempt + 1}/{max_retries}): {e}")
            if attempt < max_retries - 1:
                logging.info(f"Retrying in {retry_delay} seconds...")
                await asyncio.sleep(retry_delay)
            else:
                logging.error("Max retries reached. Telegram bot failed to start.")
                raise


if __name__ == "__main__":
    if sys.platform == "win32":
        multiprocessing.freeze_support()

    # Запускаем VK бота в отдельном процессе
    vk_process = multiprocessing.Process(target=run_vk_process)
    vk_process.start()
    logging.info(f"VK bot started with PID: {vk_process.pid}")

    # Даём VK боту время на инициализацию
    time.sleep(2)

    # Запускаем Telegram бота в основном процессе
    logging.info("Starting Telegram bot...")
    try:
        asyncio.run(run_telegram_with_retry())
    except KeyboardInterrupt:
        logging.info("Shutting down...")
    except Exception as e:
        logging.error(f"Telegram bot error: {e}")
    finally:
        vk_process.terminate()
        vk_process.join()