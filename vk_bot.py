import logging
import asyncio
import json
from datetime import datetime, timedelta
from vkbottle.bot import Bot, Message
from vkbottle import (
    Keyboard, KeyboardButtonColor, Text, BaseStateGroup, Callback,
    GroupEventType, GroupTypes
)
from core import HotelBotCore
import aiohttp
import os
from tempfile import NamedTemporaryFile

logging.basicConfig(level=logging.INFO)

PRIVACY_POLICY_URL = os.getenv("PRIVACY_POLICY_URL")
DATA_CONSENT_URL = os.getenv("DATA_CONSENT_URL")

class States(BaseStateGroup):
    WAITING_ROOM_NUMBER = "waiting_room_number"
    SELECTING_SERVICE = "selecting_service"
    ENTERING_QUANTITY = "entering_quantity"
    CONFIRMING_ORDER = "confirming_order"
    WAITING_WAKEUP_TIME = "waiting_wakeup_time"
    CONFIRMING_WAKEUP = "confirming_wakeup"
    WAITING_ADMIN_MESSAGE = "waiting_admin_message"
    CONFIRMING_ADMIN_MESSAGE = "confirming_admin_message"


class VKBot:
    def __init__(self, token: str, core: HotelBotCore):
        self.bot = Bot(token=token)
        self.core = core
        self.user_data = {}

        # Данные для FAQ
        self.faq_data = {
            "checkin": {
                "button": "🕒 Время заезда/выезда",
                "answer": "🕒 Время заезда: после 14:00\n🕒 Время выезда: до 12:00\n\nВы можете заказать ранний заезд или поздний выезд за дополнительную плату (уточняйте у администратора)."
            },
            "transfer": {
                "button": "🚗 Трансфер",
                "answer": "🚗 Трансфер от/до аэропорта\nСтоимость: 1500 руб.\nДля заказа свяжитесь с администратором через кнопку «📞 Связаться с администратором»."
            },
            "breakfast": {
                "button": "🍳 Завтрак",
                "answer": "🍳 Завтрак\nПодаётся с 7:00 до 10:00 в ресторане на первом этаже.\nТакже доступен завтрак в номер (платная услуга, закажите через кнопку «🛎️ Заказать услугу»)."
            },
            "cleaning": {
                "button": "🧹 Уборка",
                "answer": "🧹 Уборка номеров\nПроизводится ежедневно с 10:00 до 15:00.\nЕсли вам не требуется уборка, повесьте табличку «Не беспокоить»."
            },
            "contacts": {
                "button": "📞 Контакты",
                "answer": "📞 Контакты администрации\nТелефон: +7 (123) 456-78-90\nВнутренняя связь: 101\nТакже вы можете отправить сообщение через бота (кнопка «📞 Связаться с администратором»)."
            },
            "wifi": {
                "button": "📶 Wi-Fi",
                "answer": "📶 Wi-Fi\nСеть: Hotel_WiFi\nПароль: 12345678"
            }
        }

        self.setup_handlers()

    async def download_file(self, url: str) -> bytes:
        """Скачивает файл по URL и возвращает его содержимое."""
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    return await resp.read()
                else:
                    raise Exception(f"Failed to download {url}: {resp.status}")

    async def upload_photo_to_vk(self, photo_data: bytes) -> str:
        """Загружает фото в VK и возвращает attachment (например, photo123_456)."""
        # Получаем сервер для загрузки
        logging.info("Starting upload_photo_to_vk")
        upload_server = await self.bot.api.photos.get_messages_upload_server()
        upload_url = upload_server.upload_url
        logging.info(f"Got upload server: {upload_url}")
        # Сохраняем байты во временный файл
        with NamedTemporaryFile(delete=False, suffix='.jpg') as tmp:
            tmp.write(photo_data)
            tmp_path = tmp.name

        try:
            # Загружаем файл на сервер
            with open(tmp_path, 'rb') as f:
                form_data = aiohttp.FormData()
                form_data.add_field('photo', f, filename='photo.jpg')

                async with aiohttp.ClientSession() as session:
                    async with session.post(upload_url, data=form_data) as resp:
                        upload_result = await resp.json()
            logging.info(f"Upload result: {upload_result}")
            # Сохраняем фото в сообщениях
            saved_photos = await self.bot.api.photos.save_messages_photo(
                photo=upload_result['photo'],
                server=upload_result['server'],
                hash=upload_result['hash']
            )
            photo = saved_photos[0]
            logging.info(f"Photo saved: owner_id={photo.owner_id}, id={photo.id}")
            return f"photo{photo.owner_id}_{photo.id}"
        finally:
            os.unlink(tmp_path)

    async def send_message(self, user_id: int, text: str, keyboard: Keyboard = None):
        """Отправить сообщение конкретному пользователю VK."""
        try:
            params = {
                "user_id": user_id,
                "message": text,
                "random_id": 0
            }
            if keyboard:
                params["keyboard"] = keyboard.get_json()
            await self.bot.api.messages.send(**params)
            logging.info(f"Message sent to VK user {user_id}")
        except Exception as e:
            logging.error(f"Failed to send VK message to {user_id}: {e}")

    async def _run_core(self, func, *args, **kwargs):
        return await asyncio.to_thread(func, *args, **kwargs)

    async def safe_state_delete(self, peer_id: int):
        """Безопасно удаляет состояние."""
        try:
            await self.bot.state_dispenser.delete(peer_id)
        except KeyError:
            pass
        except Exception as e:
            logging.error(f"Error deleting state: {e}")

    async def get_user_full_name(self, vk_id: int) -> str:
        try:
            users = await self.bot.api.users.get(vk_id)
            if users:
                user = users[0]
                return f"{user.first_name} {user.last_name}".strip()
            else:
                logging.warning(f"VK API вернул пустой список для пользователя {vk_id}")
                return "Гость"
        except Exception as e:
            logging.error(f"Error getting VK user name {vk_id}: {e}")
            return "Гость"

    def setup_handlers(self):
        # Обработчики текстовых команд
        self.bot.on.private_message(text=["Начать", "начать"])(self.start_handler)
        self.bot.on.private_message(text="🛎️ Заказать услугу")(self.order_service_handler)
        self.bot.on.private_message(text="⏰ Заказать пробудку")(self.wakeup_handler)
        self.bot.on.private_message(text="📞 Связаться с администратором")(self.contact_admin_handler)
        self.bot.on.private_message(text="ℹ️ Информация")(self.hotel_info_handler)
        self.bot.on.private_message(text="🔙 Назад")(self.back_handler)
        self.bot.on.private_message(text="🔙 Главное меню")(self.start_handler)
        self.bot.on.private_message(text="🔄 Начать заново")(self.start_handler)
        self.bot.on.private_message(text=["Info", "info"])(self.info_command)
        # Обработчики по состояниям
        self.bot.on.private_message(state=States.WAITING_ROOM_NUMBER)(self.handle_room_number)
        self.bot.on.private_message(state=States.SELECTING_SERVICE)(self.handle_service_selection)
        self.bot.on.private_message(state=States.ENTERING_QUANTITY)(self.handle_service_quantity)
        self.bot.on.private_message(state=States.CONFIRMING_ORDER)(self.awaiting_confirmation_handler)
        self.bot.on.private_message(state=States.WAITING_WAKEUP_TIME)(self.handle_wakeup_time)
        self.bot.on.private_message(state=States.CONFIRMING_WAKEUP)(self.awaiting_confirmation_handler)
        self.bot.on.private_message(state=States.WAITING_ADMIN_MESSAGE)(self.handle_admin_message)
        self.bot.on.private_message(state=States.CONFIRMING_ADMIN_MESSAGE)(self.awaiting_confirmation_handler)

        # Обработчик callback-событий (для inline-кнопок)
        self.bot.on.raw_event(GroupEventType.MESSAGE_EVENT, GroupTypes.MessageEvent)(self.faq_callback_handler)

    @staticmethod
    def main_menu_keyboard():
        kb = Keyboard(inline=False)
        kb.add(Text("🛎️ Заказать услугу"), color=KeyboardButtonColor.PRIMARY)
        kb.add(Text("⏰ Заказать пробудку"), color=KeyboardButtonColor.SECONDARY)
        kb.row()
        kb.add(Text("📞 Связаться с администратором"))
        kb.add(Text("ℹ️ Информация"))
        return kb

    @staticmethod
    def back_keyboard():
        kb = Keyboard(inline=False)
        kb.add(Text("🔙 Назад"))
        return kb

    @staticmethod
    def quantity_keyboard():
        kb = Keyboard(inline=False)
        kb.add(Text("1 единица"), color=KeyboardButtonColor.PRIMARY)
        kb.add(Text("🔙 Назад"))
        return kb

    def _build_faq_keyboard(self) -> Keyboard:
        kb = Keyboard(inline=True)
        items = list(self.faq_data.items())
        for i in range(0, len(items), 2):
            row_items = items[i:i+2]
            key1, data1 = row_items[0]
            kb.add(Callback(data1["button"], payload={"cmd": "faq", "key": key1}))
            if len(row_items) == 2:
                key2, data2 = row_items[1]
                kb.add(Callback(data2["button"], payload={"cmd": "faq", "key": key2}))
            kb.row()
        kb.add(Callback("🔙 Главное меню", payload={"cmd": "back_to_main"}))
        return kb

    # ==================== ОСНОВНЫЕ ОБРАБОТЧИКИ ====================

    async def start_handler(self, message: Message):
        peer_id = message.peer_id
        vk_id = message.from_id
        full_name = await self.get_user_full_name(vk_id)

        hotel_active = await self._run_core(self.core.check_hotel_active, vk_id, 'vk')
        if not hotel_active:
            await message.answer("🚫 Бот временно недоступен")
            return

        user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
        logging.info(f"User on start: {user}")

        if user and user[3]:
            room_number = user[3]
            room_info = await self._run_core(self.core.get_room_info, room_number)
            if room_info and room_info[1]:
                await self.show_main_menu(message)
                return

        has_pending = await self._run_core(
            self.core._execute_query,
            "SELECT COUNT(*) FROM pending_checkins WHERE expires_at > %s",
            (datetime.now(),), fetch_one=True
        )
        has_pending = has_pending[0] > 0 if has_pending else False

        if has_pending:
            await message.answer(
                "Добро пожаловать!\n❗ Продолжая пользование ботом вы принимаете политику конфиденциальности. "
                "Для ознакомления отправьте слово info.\n\nВведите номер вашей комнаты для check-in:",
                keyboard=self.back_keyboard()
            )
            await self.bot.state_dispenser.set(peer_id, States.WAITING_ROOM_NUMBER)
        else:
            await message.answer(
                "Добро пожаловать!\n❗ Продолжая пользование ботом вы принимаете политику конфиденциальности. "
                "Для ознакомления отправьте слово info.\n\n В данный момент нет доступных комнат для check-in. Обратитесь к администратору.",
                keyboard=self.back_keyboard()
            )

    async def handle_room_number(self, message: Message):
        peer_id = message.peer_id
        room = message.text.strip()
        vk_id = message.from_id
        full_name = await self.get_user_full_name(vk_id)

        if room == "🔙 Назад":
            await self.safe_state_delete(peer_id)
            await message.answer("Действие отменено.", keyboard=self.main_menu_keyboard())
            return

        ok, msg = await self._run_core(self.core.check_room_available, room)
        if not ok:
            await message.answer(msg, keyboard=self.back_keyboard())
            return

        try:
            user_db_id, stay_id = await self._run_core(
                self.core.perform_checkin, vk_id, full_name, room, 'vk'
            )
            logging.info(f"Check-in completed: user_db_id={user_db_id}, stay_id={stay_id}")

            await message.answer(
                f"✅ Check-in успешно выполнен!\nКомната: {room}\nДобро пожаловать, {full_name}!",
                keyboard=self.main_menu_keyboard()
            )
            await self.safe_state_delete(peer_id)

            await self._run_core(
                self.core.save_cross_message,
                'vk',
                'telegram',
                'notification',
                0,
                f"✅ Новый гость заселился (VK)\nКомната: {room}\nГость: {full_name}",
                room,
                None
            )
        except Exception as e:
            logging.error(f"Check-in error: {e}")
            await message.answer(
                "❌ Ошибка при check-in. Попробуйте позже.",
                keyboard=self.back_keyboard()
            )

    async def show_main_menu(self, message: Message):
        peer_id = message.peer_id
        await self.safe_state_delete(peer_id)
        vk_id = message.from_id
        user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')

        # Проверка наличия активного заезда
        has_active_stay = False
        if user and user[3]:  # есть номер комнаты
            room_info = await self._run_core(self.core.get_room_info, user[3])
            if room_info and room_info[1]:  # комната занята
                has_active_stay = True

        if has_active_stay:
            welcome_text = "👋 Главное меню"
            if user and user[3]:
                welcome_text += f"\nКомната: {user[3]}"
            await message.answer(welcome_text, keyboard=self.main_menu_keyboard())
            return

        # Активного заезда нет – проверяем наличие ожидающего check-in
        has_pending = await self._run_core(
            self.core._execute_query,
            "SELECT COUNT(*) FROM pending_checkins WHERE expires_at > %s",
            (datetime.now(),), fetch_one=True
        )
        has_pending = has_pending[0] > 0 if has_pending else False

        if has_pending:
            await message.answer(
                "Для доступа к функциям отеля необходимо заселиться.\nВведите номер вашей комнаты:",
                keyboard=self.back_keyboard()
            )
            await self.bot.state_dispenser.set(peer_id, States.WAITING_ROOM_NUMBER)
        else:
            # Нет ни заезда, ни pending – предлагаем проверить статус заново
            kb = Keyboard(inline=False)
            kb.add(Text("🔄 Начать заново"))
            await message.answer(
                "У вас нет активного заезда. Нажмите «🔄 Начать заново», чтобы проверить статус ещё раз.",
                keyboard=kb
            )

    # -------------------- ЗАКАЗ УСЛУГ --------------------
    async def order_service_handler(self, message: Message):
        peer_id = message.peer_id
        vk_id = message.from_id
        user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
        if not user or not user[3]:
            await self.show_main_menu(message)
            return

        room_number = user[3]
        room_info = await self._run_core(self.core.get_room_info, room_number)
        if not room_info or not room_info[1]:
            await self.show_main_menu(message)
            return

        services = await self._run_core(self.core.get_active_services)
        if not services:
            await message.answer("❌ Услуги временно недоступны.", keyboard=self.main_menu_keyboard())
            return

        self.user_data[peer_id] = {'services': services}

        kb = Keyboard(inline=False)
        for s in services:
            button_text = f"{s[1]} - {s[2]} руб."
            if len(button_text) > 40:
                button_text = button_text[:37] + "…"
            kb.add(Text(button_text))
            kb.row()
        kb.add(Text("🔙 Назад"))
        await message.answer("🛎️ Выберите услугу:", keyboard=kb)
        await self.bot.state_dispenser.set(peer_id, States.SELECTING_SERVICE)

    async def handle_service_selection(self, message: Message):
        peer_id = message.peer_id
        text = message.text
        if text == "🔙 Назад":
            await self.safe_state_delete(peer_id)
            await self.show_main_menu(message)
            return

        services = self.user_data.get(peer_id, {}).get('services', [])
        selected = None
        for s in services:
            button_text = f"{s[1]} - {s[2]} руб."
            if len(button_text) > 40:
                button_text = button_text[:37] + "…"
            if text == button_text:
                selected = s
                break
        if not selected:
            await message.answer("❌ Пожалуйста, выберите услугу из списка.")
            return

        service_id = selected[0]
        # Получаем фото с vk_attachment
        photos = await self._run_core(self.core.get_service_photos_with_urls, service_id)
        attachments = [p[3] for p in photos if p[3] is not None]

        desc = f"🛎️ Вы выбрали: {selected[1]}\n💰 Цена: {selected[2]} руб.\n📝 {selected[3]}"
        logging.info(f"Service {service_id}: found {len(photos)} photos, attachments: {attachments}")

        if attachments:
            await message.answer(
                desc,
                attachment=",".join(attachments[:10])
            )
        else:
            await message.answer(desc)

        if peer_id not in self.user_data:
            self.user_data[peer_id] = {}
        self.user_data[peer_id]['selected_service'] = selected

        await message.answer(
            "Введите количество (целое число) или нажмите '1 единица':",
            keyboard=self.quantity_keyboard()
        )
        await self.bot.state_dispenser.set(peer_id, States.ENTERING_QUANTITY)

    async def handle_service_quantity(self, message: Message):
        peer_id = message.peer_id
        text = message.text

        if text == "🔙 Назад":
            await self.bot.state_dispenser.set(peer_id, States.SELECTING_SERVICE)
            await self.order_service_handler(message)
            return

        if text == "1 единица":
            quantity = 1
        else:
            try:
                quantity = int(text)
                if quantity <= 0 or quantity > 100:
                    raise ValueError
            except ValueError:
                await message.answer("❌ Введите целое число от 1 до 100.")
                return

        if peer_id not in self.user_data:
            self.user_data[peer_id] = {}
        self.user_data[peer_id]['quantity'] = quantity

        await self._show_order_confirmation(message)
        await self.bot.state_dispenser.set(peer_id, States.CONFIRMING_ORDER)

    async def _show_order_confirmation(self, message: Message):
        peer_id = message.peer_id
        data = self.user_data.get(peer_id, {})
        selected = data.get('selected_service')
        quantity = data.get('quantity')

        if not selected or not quantity:
            await message.answer("❌ Ошибка данных. Начните заново.")
            await self.safe_state_delete(peer_id)
            return

        total = selected[2] * quantity
        kb = Keyboard(inline=True)
        kb.add(Callback("✅ Подтвердить", payload={"cmd": "confirm_order"}))
        kb.add(Callback("🔙 Отмена", payload={"cmd": "cancel_order"}))

        await message.answer(
            f"🛎️ Подтвердите заказ:\n\n"
            f"Услуга: {selected[1]}\n"
            f"Количество: {quantity}\n"
            f"💰 Общая стоимость: {total} руб.\n\n"
            "Всё верно?",
            keyboard=kb
        )

    # -------------------- ПРОБУДКА --------------------
    async def wakeup_handler(self, message: Message):
        peer_id = message.peer_id
        vk_id = message.from_id
        user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
        if not user or not user[3]:
            await self.show_main_menu(message)
            return
        await message.answer(
            "⏰ Введите время пробудки в формате ЧЧ:ММ (например, 07:30):",
            keyboard=self.back_keyboard()
        )
        await self.bot.state_dispenser.set(peer_id, States.WAITING_WAKEUP_TIME)

    async def handle_wakeup_time(self, message: Message):
        peer_id = message.peer_id
        text = message.text

        if text == "🔙 Назад":
            await self.safe_state_delete(peer_id)
            await self.show_main_menu(message)
            return

        if len(text) != 5 or text[2] != ':':
            await message.answer("❌ Неверный формат. Используйте ЧЧ:ММ, например 07:30")
            return
        try:
            datetime.strptime(text, '%H:%M')
        except ValueError:
            await message.answer("❌ Неверный формат. Используйте ЧЧ:ММ (например, 07:30).")
            return

        if peer_id not in self.user_data:
            self.user_data[peer_id] = {}
        self.user_data[peer_id]['wakeup_time'] = text

        await self._show_wakeup_confirmation(message)
        await self.bot.state_dispenser.set(peer_id, States.CONFIRMING_WAKEUP)

    async def _show_wakeup_confirmation(self, message: Message):
        peer_id = message.peer_id
        time_str = self.user_data.get(peer_id, {}).get('wakeup_time')
        if not time_str:
            await message.answer("❌ Ошибка: время не указано")
            await self.safe_state_delete(peer_id)
            return

        kb = Keyboard(inline=True)
        kb.add(Callback("✅ Подтвердить", payload={"cmd": "confirm_wakeup"}))
        kb.add(Callback("🔙 Отмена", payload={"cmd": "cancel_wakeup"}))

        await message.answer(
            f"⏰ Подтвердите пробудку:\n\nВремя: {time_str}\n\nВсё верно?",
            keyboard=kb
        )

    # -------------------- СООБЩЕНИЕ АДМИНИСТРАТОРУ --------------------
    async def contact_admin_handler(self, message: Message):
        peer_id = message.peer_id
        vk_id = message.from_id
        user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
        if not user or not user[3]:
            await self.show_main_menu(message)
            return
        await message.answer(
            "📞 Напишите ваше сообщение администратору:",
            keyboard=self.back_keyboard()
        )
        await self.bot.state_dispenser.set(peer_id, States.WAITING_ADMIN_MESSAGE)

    async def handle_admin_message(self, message: Message):
        peer_id = message.peer_id
        text = message.text
        if text == "🔙 Назад":
            await self.safe_state_delete(peer_id)
            await self.show_main_menu(message)
            return

        # Ограничение длины сообщения
        MAX_LEN = 4000
        if len(text) > MAX_LEN:
            await message.answer(
                f"❌ Сообщение слишком длинное. Максимум {MAX_LEN} символов.",
                keyboard=self.back_keyboard()
            )
            return

        # Инициализация user_data
        if peer_id not in self.user_data:
            self.user_data[peer_id] = {}

        self.user_data[peer_id]['pending_admin_message'] = text

        kb = Keyboard(inline=True)
        kb.add(Callback("✅ Отправить", payload={"cmd": "confirm_admin_msg"}))
        kb.add(Callback("🔙 Отмена", payload={"cmd": "cancel_admin_msg"}))

        await message.answer(
            f"📝 Ваше сообщение администратору:\n\n{text}\n\nОтправить?",
            keyboard=kb
        )
        await self.bot.state_dispenser.set(peer_id, States.CONFIRMING_ADMIN_MESSAGE)

    # -------------------- ИНФОРМАЦИЯ (FAQ) --------------------
    async def hotel_info_handler(self, message: Message):
        vk_id = message.from_id
        user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
        if not user or not user[3]:
            await self.show_main_menu(message)
            return

        room_number = user[3]
        room_info = await self._run_core(self.core.get_room_info, room_number)
        if not room_info or not room_info[1]:
            await self.show_main_menu(message)
            return

        await self.show_faq_menu(message)

    async def show_faq_menu(self, message: Message):
        await message.answer(
            "ℹ️ Информация об отеле\n\nВыберите интересующий раздел:",
            keyboard=self._build_faq_keyboard()
        )

    # -------------------- ОБРАБОТЧИК CALLBACK'ОВ --------------------
    async def faq_callback_handler(self, event: GroupTypes.MessageEvent):
        payload = event.object.payload
        if not payload:
            await event.answer("Ошибка: отсутствуют данные")
            return

        cmd = payload.get("cmd")
        peer_id = event.object.peer_id

        # Получаем ID сообщения для редактирования
        # В личных сообщениях используем conversation_message_id, если есть, иначе message_id
        msg_id = getattr(event.object, 'conversation_message_id', None)
        if not msg_id:
            msg_id = getattr(event.object, 'message_id', None)
        if not msg_id:
            # Если ID не удалось получить, отправляем новое сообщение вместо редактирования
            await event.answer("Не удалось определить ID сообщения")
            return

        if cmd == "faq":
            key = payload.get("key")
            item = self.faq_data.get(key)
            if not item:
                await event.answer("Раздел не найден")
                return

            kb = Keyboard(inline=True)
            kb.add(Callback("🔙 К списку вопросов", payload={"cmd": "back_to_faq"}))
            kb.row()
            kb.add(Callback("🏠 Главное меню", payload={"cmd": "back_to_main"}))

            try:
                await self.bot.api.messages.edit(
                    peer_id=peer_id,
                    conversation_message_id=msg_id,
                    message=item["answer"],
                    keyboard=kb.get_json()
                )
            except Exception as e:
                logging.error(f"Error editing message: {e}")
                # Если не удалось отредактировать, отправляем новое сообщение
                await self.bot.api.messages.send(
                    peer_id=peer_id,
                    message=item["answer"],
                    keyboard=kb.get_json(),
                    random_id=0
                )

        elif cmd == "back_to_faq":
            try:
                await self.bot.api.messages.edit(
                    peer_id=peer_id,
                    conversation_message_id=msg_id,
                    message="ℹ️ Информация об отеле\n\nВыберите интересующий раздел:",
                    keyboard=self._build_faq_keyboard().get_json()
                )
            except Exception as e:
                logging.error(f"Error editing message: {e}")
                await self.bot.api.messages.send(
                    peer_id=peer_id,
                    message="ℹ️ Информация об отеле\n\nВыберите интересующий раздел:",
                    keyboard=self._build_faq_keyboard().get_json(),
                    random_id=0
                )

        elif cmd == "back_to_main":
            # Удаляем исходное сообщение с информацией
            try:
                await self.bot.api.messages.delete(
                    cmids=msg_id,
                    peer_id=peer_id,
                    delete_for_all=True
                )
            except Exception as e:
                logging.error(f"Error deleting message: {e}")

            # Получаем данные пользователя для отображения комнаты
            vk_id = event.object.user_id
            user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
            welcome_text = "👋 Главное меню"
            if user and user[3]:  # user[3] — номер комнаты
                welcome_text += f"\nКомната: {user[3]}"

            # Отправляем новое сообщение с обычной клавиатурой
            await self.bot.api.messages.send(
                peer_id=peer_id,
                message=welcome_text,
                keyboard=self.main_menu_keyboard().get_json(),
                random_id=0
            )
            # Сбрасываем состояние, если оно было
            await self.safe_state_delete(peer_id)

        # ----- Подтверждение заказа услуги -----
        elif cmd == "confirm_order":
            data = self.user_data.get(peer_id, {})
            selected = data.get('selected_service')
            quantity = data.get('quantity')
            if not selected or not quantity:
                await event.answer("Ошибка: данные заказа не найдены")
                return

            vk_id = event.object.user_id
            user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
            if not user:
                await event.answer("Пользователь не найден")
                return

            user_db_id, _, _, room_number = user
            stay = await self._run_core(
                self.core._execute_query,
                "SELECT id FROM guest_stays WHERE user_id = %s AND stay_status = 'active' ORDER BY check_in_date DESC LIMIT 1",
                (user_db_id,), fetch_one=True
            )
            stay_id = stay[0] if stay else None

            await self._run_core(self.core.create_order, user_db_id, selected[0], quantity, stay_id)

            total_price = selected[2] * quantity
            quantity_text = "1 единица" if quantity == 1 else f"{quantity} единиц"
            await self._run_core(
                self.core.save_cross_message,
                'vk',
                'telegram',
                'notification',
                0,
                f"🆕 Новый заказ (VK)!\n"
                f"Услуга: {selected[1]}\n"
                f"Комната: {room_number}\n"
                f"Количество: {quantity_text}\n"
                f"💰 Общая стоимость: {total_price} руб.",
                room_number,
                None
            )

            self.user_data.pop(peer_id, None)
            await self.safe_state_delete(peer_id)

            try:
                await self.bot.api.messages.edit(
                    peer_id=peer_id,
                    conversation_message_id=msg_id,
                    message=f"✅ Заказ принят!\nУслуга: {selected[1]}\nКоличество: {quantity_text}"
                )
            except Exception as e:
                logging.error(f"Error editing message: {e}")
                await self.bot.api.messages.send(
                    peer_id=peer_id,
                    message=f"✅ Заказ принят!\nУслуга: {selected[1]}\nКоличество: {quantity_text}",
                    random_id=0
                )
            await self.bot.api.messages.send(
                peer_id=peer_id,
                message="👋 Главное меню",
                keyboard=self.main_menu_keyboard().get_json(),
                random_id=0
            )

        elif cmd == "cancel_order":
            self.user_data[peer_id].pop('quantity', None)
            await self.bot.state_dispenser.set(peer_id, States.ENTERING_QUANTITY)

            try:
                await self.bot.api.messages.edit(
                    peer_id=peer_id,
                    conversation_message_id=msg_id,
                    message="❌ Заказ отменён. Введите количество заново:"
                )
            except Exception as e:
                logging.error(f"Error editing message: {e}")
                await self.bot.api.messages.send(
                    peer_id=peer_id,
                    message="❌ Заказ отменён. Введите количество заново:",
                    random_id=0
                )
            await self.bot.api.messages.send(
                peer_id=peer_id,
                message="Введите количество (целое число) или нажмите '1 единица':",
                keyboard=self.quantity_keyboard().get_json(),
                random_id=0
            )

        # ----- Подтверждение пробудки -----
        elif cmd == "confirm_wakeup":
            time_str = self.user_data.get(peer_id, {}).get('wakeup_time')
            if not time_str:
                await event.answer("Ошибка: время не указано")
                return

            vk_id = event.object.user_id
            user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
            if not user or not user[3]:
                await event.answer("У вас нет активного заезда")
                return

            _, _, _, room_number = user

            await self._run_core(
                self.core.save_cross_message,
                'vk',
                'telegram',
                'notification',
                0,
                f"⏰ Заказана пробудка (VK)\nКомната: {room_number}\nВремя: {time_str}",
                room_number,
                None
            )

            asyncio.create_task(self._send_wake_up_reminders(room_number, time_str))

            self.user_data.pop(peer_id, None)
            await self.safe_state_delete(peer_id)

            try:
                await self.bot.api.messages.edit(
                    peer_id=peer_id,
                    conversation_message_id=msg_id,
                    message=f"✅ Пробудка установлена на {time_str}!"
                )
            except Exception as e:
                logging.error(f"Error editing message: {e}")
                await self.bot.api.messages.send(
                    peer_id=peer_id,
                    message=f"✅ Пробудка установлена на {time_str}!",
                    random_id=0
                )
            await self.bot.api.messages.send(
                peer_id=peer_id,
                message="👋 Главное меню",
                keyboard=self.main_menu_keyboard().get_json(),
                random_id=0
            )

        elif cmd == "cancel_wakeup":
            self.user_data[peer_id].pop('wakeup_time', None)
            await self.bot.state_dispenser.set(peer_id, States.WAITING_WAKEUP_TIME)

            try:
                await self.bot.api.messages.edit(
                    peer_id=peer_id,
                    conversation_message_id=msg_id,
                    message="❌ Пробудка отменена. Введите время заново:"
                )
            except Exception as e:
                logging.error(f"Error editing message: {e}")
                await self.bot.api.messages.send(
                    peer_id=peer_id,
                    message="❌ Пробудка отменена. Введите время заново:",
                    random_id=0
                )
            await self.bot.api.messages.send(
                peer_id=peer_id,
                message="⏰ Введите время пробудки в формате ЧЧ:ММ (например, 07:30):",
                keyboard=self.back_keyboard().get_json(),
                random_id=0
            )

        # ----- Подтверждение сообщения администратору -----
        elif cmd == "confirm_admin_msg":
            data = self.user_data.get(peer_id, {})
            text = data.get('pending_admin_message')
            if not text:
                await event.answer("Ошибка: сообщение не найдено")
                return

            vk_id = event.object.user_id
            user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
            if not user or not user[3]:
                await event.answer("У вас нет активного заезда")
                return

            user_db_id, _, _, room_number = user
            await self._run_core(self.core.save_message, user_db_id, room_number, text)
            await self._run_core(
                self.core.save_cross_message,
                'vk',
                'telegram',
                'notification',
                0,
                f"📩 Новое сообщение от гостя (VK)\nКомната: {room_number}\nСообщение: {text}",
                room_number,
                None
            )

            self.user_data.pop(peer_id, None)
            await self.safe_state_delete(peer_id)

            try:
                await self.bot.api.messages.edit(
                    peer_id=peer_id,
                    conversation_message_id=msg_id,
                    message="✅ Сообщение отправлено администратору."
                )
            except Exception as e:
                logging.error(f"Error editing message: {e}")
                await self.bot.api.messages.send(
                    peer_id=peer_id,
                    message="✅ Сообщение отправлено администратору.",
                    random_id=0
                )
            await self.bot.api.messages.send(
                peer_id=peer_id,
                message="👋 Главное меню",
                keyboard=self.main_menu_keyboard().get_json(),
                random_id=0
            )

        elif cmd == "cancel_admin_msg":
            self.user_data.pop(peer_id, None)
            await self.safe_state_delete(peer_id)

            try:
                await self.bot.api.messages.edit(
                    peer_id=peer_id,
                    conversation_message_id=msg_id,
                    message="❌ Отправка отменена."
                )
            except Exception as e:
                logging.error(f"Error editing message: {e}")
                await self.bot.api.messages.send(
                    peer_id=peer_id,
                    message="❌ Отправка отменена.",
                    random_id=0
                )
            await self.bot.api.messages.send(
                peer_id=peer_id,
                message="👋 Главное меню",
                keyboard=self.main_menu_keyboard().get_json(),
                random_id=0
            )

        else:
            await event.answer("Неизвестная команда")

    # -------------------- ВСПОМОГАТЕЛЬНЫЕ --------------------
    async def awaiting_confirmation_handler(self, message: Message):
        await message.answer("Пожалуйста, подтвердите или отмените действие с помощью кнопок выше.")

    async def back_handler(self, message: Message):
        peer_id = message.peer_id
        await self.safe_state_delete(peer_id)
        self.user_data.pop(peer_id, None)
        await self.show_main_menu(message)


    async def _send_wake_up_reminders(self, room_number: str, time_str: str):
        """Отправляет два уведомления администраторам: за 5 мин и в точное время."""
        try:
            wake_up_time = datetime.strptime(time_str, '%H:%M').time()
            now = datetime.now()
            wake_up_datetime = datetime.combine(now.date(), wake_up_time)
            if wake_up_datetime < now:
                wake_up_datetime += timedelta(days=1)

            reminder_5min = wake_up_datetime - timedelta(minutes=5)
            if reminder_5min > now:
                wait_seconds = (reminder_5min - now).total_seconds()
                await asyncio.sleep(wait_seconds)
                await self._run_core(
                    self.core.save_cross_message,
                    'vk',
                    'telegram',
                    'notification',
                    0,
                    f"⏰ ЧЕРЕЗ 5 МИНУТ НУЖНО РАЗБУДИТЬ ГОСТЯ (VK)!\nКомната: {room_number}\nВремя пробудки: {time_str}",
                    room_number,
                    None
                )

            wait_seconds = (wake_up_datetime - now).total_seconds()
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)
                await self._run_core(
                    self.core.save_cross_message,
                    'vk',
                    'telegram',
                    'notification',
                    0,
                    f"⏰ ПРЯМО СЕЙЧАС НУЖНО РАЗБУДИТЬ ГОСТЯ (VK)!\nКомната: {room_number}\nВремя: {time_str}",
                    room_number,
                    None
                )
        except Exception as e:
            logging.error(f"Error in wake-up reminders (VK): {e}")

    async def info_command(self, message: Message):
        vk_id = message.from_id
        user = await self._run_core(self.core.get_user_by_platform_id, vk_id, 'vk')
        if not user or not user[3]:
            await message.answer("❌ У вас нет активного заезда.")
            return
        room_number = user[3]
        room_info = await self._run_core(self.core.get_room_info, room_number)
        if not room_info or not room_info[1]:
            await message.answer("❌ У вас нет активного заезда.")
            return

        text = (
            "📄 Юридическая информация\n\n"
            f"📜 Политика конфиденциальности: {PRIVACY_POLICY_URL}\n"
            f"📜 Согласие на обработку персональных данных: {DATA_CONSENT_URL}\n\n"
            "Для скачивания нажмите на ссылку выше."
        )
        await message.answer(text)

    # -------------------- ФОНОВЫЕ ЗАДАЧИ --------------------
    async def process_service_photos(self):
        """Фоновая задача: загружает в VK фото услуг, у которых нет vk_attachment."""
        while True:
            try:
                rows = await self._run_core(
                    self.core._execute_query,
                    """SELECT id, telegram_file_url FROM service_photos
                       WHERE vk_attachment IS NULL AND telegram_file_url IS NOT NULL""",
                    fetch_all=True
                ) or []
                for photo_id, url in rows:
                    try:
                        photo_data = await self.download_file(url)
                        attachment = await self.upload_photo_to_vk(photo_data)
                        await self._run_core(
                            self.core.update_service_photo_vk_attachment,
                            photo_id, attachment
                        )
                    except Exception as e:
                        logging.error(f"Failed to upload service photo {photo_id}: {e}")
                    await asyncio.sleep(1)
            except Exception as e:
                logging.error(f"Error in process_service_photos: {e}")
            await asyncio.sleep(60)  # было 60

    async def process_notification_photos(self):
        """Фоновая задача: загружает в VK фото для уведомлений, у которых нет vk_attachments."""
        while True:
            try:
                rows = await self._run_core(
                    self.core._execute_query,
                    """SELECT id, media_urls FROM notifications
                       WHERE media_urls IS NOT NULL AND vk_attachments IS NULL""",
                    fetch_all=True
                ) or []
                for notif_id, urls_json in rows:
                    try:
                        urls = json.loads(urls_json)
                        attachments = []
                        for idx, url in enumerate(urls):
                            photo_data = await self.download_file(url)
                            attachment = await self.upload_photo_to_vk(photo_data)
                            attachments.append(attachment)
                        await self._run_core(
                            self.core.update_notification_vk_attachments,
                            notif_id, json.dumps(attachments)
                        )
                    except Exception as e:
                        logging.error(f"Failed to process notification photos {notif_id}: {e}")
                    await asyncio.sleep(1)
            except Exception as e:
                logging.error(f"Error in process_notification_photos: {e}")
            await asyncio.sleep(60)  # было 60

    # async def check_telegram_notifications(self):
    #     while True:
    #         try:
    #             messages = await self._run_core(self.core.get_pending_messages, 'vk')
    #             for msg_id, source, msg_type, user_id, text, room, related_id, attachments in messages:
    #                 if source == 'telegram' and msg_type == 'notification':
    #                     try:
    #                         params = {
    #                             "user_id": user_id,
    #                             "message": text,
    #                             "random_id": 0
    #                         }
    #                         if attachments:
    #                             att_list = json.loads(attachments)
    #                             params["attachment"] = ",".join(att_list[:10])
    #                         await self.bot.api.messages.send(**params)
    #                         await self._run_core(self.core.mark_message_sent, msg_id)
    #                     except Exception as e:
    #                         logging.error(f"Failed to send to VK user {user_id}: {e}")
    #         except Exception as e:
    #             logging.error(f"Error checking Telegram notifications: {e}")
    #         await asyncio.sleep(10)
    #
    # async def check_admin_responses(self):
    #     while True:
    #         try:
    #             responses = await self._run_core(self.core.get_pending_messages, 'vk')
    #             for msg_id, source, msg_type, user_id, text, room, related_id, attachments in responses:
    #                 if msg_type == 'admin_response':
    #                     try:
    #                         await self.bot.api.messages.send(
    #                             user_id=user_id,
    #                             message=text,
    #                             random_id=0
    #                         )
    #                         await self._run_core(self.core.mark_message_sent, msg_id)
    #                     except Exception as e:
    #                         logging.error(f"Failed to send to VK user {user_id}: {e}")
    #         except Exception as e:
    #             logging.error(f"Error checking responses: {e}")
    #         await asyncio.sleep(10)

    async def check_vk_incoming(self):
        """Объединённая проверка уведомлений и ответов администраторов от Telegram."""
        while True:
            try:
                messages = await self._run_core(self.core.get_pending_messages, 'vk')
                for msg_id, source, msg_type, user_id, text, room, related_id, attachments in messages:
                    if source == 'telegram' and msg_type == 'notification':
                        params = {
                            "user_id": user_id,
                            "message": text,
                            "random_id": 0
                        }
                        if attachments:
                            att_list = json.loads(attachments)
                            params["attachment"] = ",".join(att_list[:10])
                        await self.bot.api.messages.send(**params)
                        await self._run_core(self.core.mark_message_sent, msg_id)
                    elif msg_type == 'admin_response':
                        await self.bot.api.messages.send(
                            user_id=user_id,
                            message=text,
                            random_id=0
                        )
                        await self._run_core(self.core.mark_message_sent, msg_id)
            except Exception as e:
                logging.error(f"Error in check_vk_incoming: {e}")
            await asyncio.sleep(10)  # интервал 10 секунд

    async def background_task(self):
        """Фоновая задача для очистки check-in."""
        while True:
            await self._run_core(self.core.cleanup_expired_checkins)
            await asyncio.sleep(60)

    def run_forever(self):
        """Запускает VK бота (блокирующий вызов)."""
        self.bot.loop_wrapper.add_task(self.background_task())
        # self.bot.loop_wrapper.add_task(self.check_admin_responses())
        # self.bot.loop_wrapper.add_task(self.check_telegram_notifications())
        self.bot.loop_wrapper.add_task(self.check_vk_incoming())
        self.bot.loop_wrapper.add_task(self.process_service_photos())
        self.bot.loop_wrapper.add_task(self.process_notification_photos())
        self.bot.run_forever()