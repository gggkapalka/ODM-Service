import logging
import json
import asyncio
from datetime import datetime, timedelta
from typing import Optional, Tuple, List, Any
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove, InputMediaPhoto, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters,
    ConversationHandler, ContextTypes, CallbackQueryHandler
)
from telegram.error import TimedOut, NetworkError
from core import HotelBotCore
import os

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

PRIVACY_POLICY_URL = os.getenv("PRIVACY_POLICY_URL")
DATA_CONSENT_URL = os.getenv("DATA_CONSENT_URL")

# Состояния (полностью соответствуют исходным)
(
    REGISTER_ROOM, SERVICE_DETAILS, MESSAGE_TO_ADMIN, WAKE_UP_TIME, CONFIRM_ORDER,
    MANAGE_SERVICES, ADD_SERVICE, TOGGLE_SERVICE, DELETE_SERVICE,
    EDIT_SERVICE_SELECT, EDIT_SERVICE_FIELD, EDIT_SERVICE_SAVE,
    VIEW_ORDERS, CALCULATE_GUEST, MANAGE_USERS, SELECT_USER, CHANGE_ROLE,
    SYSTEM_SETTINGS, CHANGE_WELCOME_MESSAGE, SERVICE_QUANTITY, ADD_SERVICE_PHOTO,
    NOTIFICATION_START, NOTIFICATION_TEXT, NOTIFICATION_MEDIA,
    NOTIFICATION_SCHEDULE, NOTIFICATION_CONFIRM, CONFIRM_ADMIN_MESSAGE
) = range(27)

# ========== FAQ (часто задаваемые вопросы) ==========
FAQ_DATA = {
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


class TelegramBot:
    def __init__(self, token: str, core: HotelBotCore):
        self.core = core
        from telegram.request import HTTPXRequest
        request = HTTPXRequest(
            connection_pool_size=10,
            connect_timeout=30.0,
            read_timeout=30.0,
            write_timeout=30.0,
            pool_timeout=30.0
        )
        self.application = Application.builder().token(token).request(request).build()
        self.setup_handlers()
        self.application.add_error_handler(self.error_handler)

    async def error_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        logging.error(f"Telegram bot error: {context.error}", exc_info=context.error)
        if update and update.message:
            await update.message.reply_text("⚠️ Произошла внутренняя ошибка. Попробуйте позже.")

    # ---------- Вспомогательная функция для асинхронного вызова методов core ----------
    async def _run_core(self, func, *args, **kwargs):
        """Запускает синхронный метод core в отдельном потоке."""
        return await asyncio.to_thread(func, *args, **kwargs)

    # ---------- Методы для отправки уведомлений и ответов в VK ----------
    async def notify_admins(self, message: str):
        """Отправить уведомление всем администраторам Telegram."""
        admin_ids = await self._run_core(self.core.get_admin_telegram_ids)
        for admin_id in admin_ids:
            try:
                await self.application.bot.send_message(chat_id=admin_id, text=message)
            except Exception as e:
                logging.error(f"Failed to notify admin {admin_id}: {e}")

    # ---------- ВСЕ МЕТОДЫ ИЗ ИСХОДНОГО БОТА, АДАПТИРОВАННЫЕ ----------

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        context.user_data.clear()
        self._reset_all_flags(context)

        try:
            # Получаем пользователя через core
            user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
            if user and user[1] == 'developer':
                context.user_data['role'] = 'developer'
                await self.show_main_menu(update, context, 'developer')
                return ConversationHandler.END

            # Проверяем статус отеля
            hotel_active = await self._run_core(self.core.check_hotel_active, user_id, 'telegram')
            if not hotel_active:
                await update.message.reply_text("🚫 Бот временно недоступен")
                return ConversationHandler.END

            # Проверяем активный заезд
            user_with_room = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
            if user_with_room and user_with_room[3]:  # room_number не None
                room_number = user_with_room[3]
                room_info = await self._run_core(self.core.get_room_info, room_number)
                if room_info and room_info[1]:  # is_occupied = True
                    context.user_data['role'] = user_with_room[1]
                    context.user_data['room_number'] = room_number
                    await self.show_main_menu(update, context, user_with_room[1], room_number)
                    return ConversationHandler.END

            # Если нет активного заезда
            if not user:
                # Проверяем наличие активных pending check-ins
                # Для этого нужно сделать прямой запрос, т.к. в core нет специального метода
                # Но можно использовать _execute_query через core
                has_active = await self._run_core(
                    self.core._execute_query,
                    "SELECT COUNT(*) FROM pending_checkins WHERE expires_at > %s",
                    (datetime.now(),), fetch_one=True
                )
                has_active = has_active[0] > 0 if has_active else False

                if has_active:
                    await update.message.reply_text(
                        "🏨 Добро пожаловать!\n❗ Продолжая пользование ботом вы принимаете политику конфиденциальности. "
                        "Для ознакомления нажмите /info\n\nДля check-in введите номер комнаты:",
                        reply_markup=ReplyKeyboardRemove()
                    )
                    return REGISTER_ROOM
                else:
                    await update.message.reply_text(
                        "🏨 Добро пожаловать!\n❗ Продолжая пользование ботом вы принимаете политику конфиденциальности. "
                        "Для ознакомления нажмите /info\n\nВ данный момент нет доступных комнат для check-in. Обратитесь к администратору.",
                        reply_markup=ReplyKeyboardRemove()
                    )
                    return ConversationHandler.END
            else:
                role, full_name = user[1], user[2]
                context.user_data['role'] = role
                if role == 'guest':
                    # Проверяем наличие pending check-ins (аналогично)
                    has_active = await self._run_core(
                        self.core._execute_query,
                        "SELECT COUNT(*) FROM pending_checkins WHERE expires_at > %s",
                        (datetime.now(),), fetch_one=True
                    )
                    has_active = has_active[0] > 0 if has_active else False

                    if has_active:
                        await update.message.reply_text(
                            f"С возвращением, {full_name}!\n\nДля check-in введите номер комнаты:",
                            reply_markup=ReplyKeyboardRemove()
                        )
                        return REGISTER_ROOM
                    else:
                        await update.message.reply_text(
                            f"С возвращением, {full_name}!\n\nВ данный момент нет доступных комнат для check-in. Обратитесь к администратору.",
                            reply_markup=ReplyKeyboardRemove()
                        )
                        return ConversationHandler.END
                else:
                    await self.show_main_menu(update, context, role)
                    return ConversationHandler.END

        except Exception as e:
            logging.error(f"Error in start: {e}")
            await update.message.reply_text("❌ Произошла ошибка")
            return ConversationHandler.END

    async def handle_room_number(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        room_number = update.message.text.strip()
        user_id = update.effective_user.id
        full_name = update.effective_user.full_name

        try:
            # Проверяем доступность комнаты
            ok, msg = await self._run_core(self.core.check_room_available, room_number)
            if not ok:
                await update.message.reply_text(msg)
                return REGISTER_ROOM

            # Выполняем check-in
            user_db_id, stay_id = await self._run_core(
                self.core.perform_checkin, user_id, full_name, room_number, 'telegram'
            )

            await update.message.reply_text(
                f"✅ Check-in успешно выполнен!\nКомната: {room_number}\nДобро пожаловать, {full_name}!"
            )
            await self.notify_admins(
                f"✅ Новый гость заселился (TG)\nКомната: {room_number}\nГость: {full_name}"
            )

            context.user_data['role'] = 'guest'
            context.user_data['room_number'] = room_number
            await self.show_main_menu(update, context, 'guest', room_number)
            return ConversationHandler.END

        except Exception as e:
            logging.error(f"Error in handle_room_number: {e}")
            await update.message.reply_text("❌ Ошибка при check-in")
            return REGISTER_ROOM

    async def show_main_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE, role, room_number=None):
        keyboard = []
        if role == 'guest':
            welcome_text = "👋 Главное меню"
            if room_number:
                welcome_text += f"\nКомната: {room_number}"
            keyboard = [
                ['🛎️ Заказать услугу'],
                ['⏰ Заказать пробудку'],
                ['📞 Связаться с администратором', 'ℹ️ Информация']
            ]
        elif role == 'admin':
            welcome_text = "👨‍💼 Панель администратора"
            keyboard = [
                ['📊 Статистика', '✉️ Сообщения от гостей'],
                ['📝 Управление услугами', '👥 Активные гости'],
                ['🛎️ Заказы от пользователей', '💰 Посчитать пользователя'],
                ['🔑 Начать check-in', '🚪 Check-out'],
                ['📢 Рассылка уведомлений']
            ]
        elif role == 'developer':
            welcome_text = "👨‍💻 Панель разработчика"
            keyboard = [
                ['⚙️ Включить/выключить бота', '🏨 Статус бота'],
                ['📝 Управление услугами', '👥 Управление пользователями'],
                ['📈 Общая статистика', '📢 Рассылка уведомлений']
            ]
        else:
            return

        reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        await update.effective_message.reply_text(welcome_text, reply_markup=reply_markup)

    # ---------- ГОСТЕВЫЕ ФУНКЦИИ ----------
    async def order_service(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        context.user_data['service_order_active'] = True
        context.user_data.pop('selected_service', None)
        context.user_data.pop('service_quantity', None)
        context.user_data.pop('unit_price', None)

        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            context.user_data['service_order_active'] = False
            return

        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or not user[3]:
            await update.message.reply_text("❌ У вас нет активного заезда. Сначала сделайте check-in.")
            context.user_data['service_order_active'] = False
            return

        room_number = user[3]
        room_info = await self._run_core(self.core.get_room_info, room_number)
        if not room_info or not room_info[1]:
            await update.message.reply_text("❌ У вас нет активного заезда.")
            context.user_data['service_order_active'] = False
            return

        services = await self._run_core(self.core.get_active_services)
        if not services:
            await update.message.reply_text("❌ В данный момент услуги недоступны.")
            context.user_data['service_order_active'] = False
            return

        keyboard = []
        for s in services:
            photo_indicator = f" ({s[4]}📷)" if s[4] > 0 else ""
            keyboard.append([f"{s[1]} - {s[2]} руб.{photo_indicator}"])
        keyboard.append(['🔙 Назад'])

        context.user_data['services_list'] = services
        await update.message.reply_text(
            "🛎️ Выберите услугу:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return SERVICE_DETAILS

    async def handle_service_selection(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_message = update.message.text

        if not context.user_data.get('service_order_active', False):
            await update.message.reply_text("❌ Сессия заказа услуг истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_message == '🔙 Назад':
            context.user_data['service_order_active'] = False
            await self.back_to_main(update, context)
            return ConversationHandler.END

        services_list = context.user_data.get('services_list', [])
        selected_service = None
        for s in services_list:
            service_text = f"{s[1]} - {s[2]} руб."
            if s[4] > 0:
                service_text += f" ({s[4]}📷)"
            if user_message == service_text:
                selected_service = s
                break

        if not selected_service:
            await update.message.reply_text("❌ Пожалуйста, выберите услугу из списка.")
            return SERVICE_DETAILS

        context.user_data['selected_service'] = selected_service
        service_id, name, price, description, photo_count = selected_service

        # Получаем фотографии услуги
        photos = await self._run_core(self.core.get_service_photos, service_id)
        context.user_data['unit_price'] = price

        desc_text = f"🛎️ Вы выбрали: {name}\n💰 Цена за единицу: {price} руб.\n📝 Описание: {description}"
        quantity_text = "📦 Выберите количество:\n• Нажмите '1 единица' для быстрого заказа\n• Или введите нужное количество (целое число, например: 2):"
        keyboard = [['1 единица'], ['🔙 Назад']]

        if photos:
            try:
                if len(photos) > 1:
                    media_group = []
                    for i, (photo_id, file_id) in enumerate(photos):
                        if i == 0:
                            media_group.append(InputMediaPhoto(media=file_id, caption=desc_text))
                        else:
                            media_group.append(InputMediaPhoto(media=file_id))
                    await context.bot.send_media_group(chat_id=update.effective_chat.id, media=media_group)
                else:
                    await context.bot.send_photo(
                        chat_id=update.effective_chat.id,
                        photo=photos[0][1],
                        caption=desc_text
                    )
            except Exception as e:
                logging.error(f"Error sending photo: {e}")
                await update.message.reply_text(desc_text)

            await update.message.reply_text(
                quantity_text,
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
        else:
            full_text = desc_text + "\n\n" + quantity_text
            await update.message.reply_text(
                full_text,
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
        return SERVICE_QUANTITY

    async def handle_service_quantity(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_message = update.message.text

        if not context.user_data.get('service_order_active', False):
            await update.message.reply_text("❌ Сессия заказа услуг истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_message == '🔙 Назад':
            services_list = context.user_data.get('services_list', [])
            keyboard = []
            for s in services_list:
                photo_indicator = f" ({s[4]}📷)" if s[4] > 0 else ""
                keyboard.append([f"{s[1]} - {s[2]} руб.{photo_indicator}"])
            keyboard.append(['🔙 Назад'])
            await update.message.reply_text(
                "🛎️ Выберите услугу:",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return SERVICE_DETAILS

        if user_message == '1 единица':
            quantity = 1
        else:
            try:
                quantity = int(user_message)
                if quantity <= 0 or quantity > 100:
                    await update.message.reply_text(
                        "❌ Количество должно быть от 1 до 100. Введите количество:")
                    return SERVICE_QUANTITY
            except ValueError:
                await update.message.reply_text(
                    "❌ Пожалуйста, введите целое число или используйте кнопку '1 единица':")
                return SERVICE_QUANTITY

        context.user_data['service_quantity'] = quantity
        selected_service = context.user_data.get('selected_service')
        if not selected_service:
            await update.message.reply_text("❌ Ошибка: услуга не выбрана")
            return ConversationHandler.END

        name, price = selected_service[1], selected_service[2]
        unit_price = context.user_data.get('unit_price', price)
        total_price = unit_price * quantity

        quantity_text = "1 единица" if quantity == 1 else f"{quantity} единиц"
        keyboard = [['✅ Подтвердить заказ'], ['🔙 Назад']]
        await update.message.reply_text(
            f"🛎️ Подтвердите заказ:\n\n"
            f"Услуга: {name}\n"
            f"Количество: {quantity_text}\n"
            f"Цена за единицу: {unit_price} руб.\n"
            f"💰 Общая стоимость: {total_price} руб.\n\n"
            f"Описание: {selected_service[3]}\n\n"
            f"Нажмите '✅ Подтвердить заказ' для подтверждения",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return CONFIRM_ORDER

    async def handle_service_confirmation(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_message = update.message.text

        if not context.user_data.get('service_order_active', False):
            await update.message.reply_text("❌ Сессия заказа услуг истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_message == '🔙 Назад':
            selected_service = context.user_data.get('selected_service')
            if selected_service:
                service_id, name, price, description, photo_count = selected_service
                photos = await self._run_core(self.core.get_service_photos, service_id)
                desc_text = f"🛎️ Вы выбрали: {name}\n💰 Цена за единицу: {price} руб.\n📝 Описание: {description}"
                quantity_text = "📦 Выберите количество:\n• Нажмите '1 единица' для быстрого заказа\n• Или введите нужное количество (целое число, например: 2):"
                keyboard = [['1 единица'], ['🔙 Назад']]
                if photos:
                    try:
                        if len(photos) > 1:
                            media_group = []
                            for i, (photo_id, file_id) in enumerate(photos):
                                if i == 0:
                                    media_group.append(InputMediaPhoto(media=file_id, caption=desc_text))
                                else:
                                    media_group.append(InputMediaPhoto(media=file_id))
                            await context.bot.send_media_group(chat_id=update.effective_chat.id, media=media_group)
                        else:
                            await context.bot.send_photo(
                                chat_id=update.effective_chat.id,
                                photo=photos[0][1],
                                caption=desc_text
                            )
                    except Exception as e:
                        logging.error(f"Error sending photo: {e}")
                        await update.message.reply_text(desc_text)
                    await update.message.reply_text(
                        quantity_text,
                        reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
                    )
                else:
                    full_text = desc_text + "\n\n" + quantity_text
                    await update.message.reply_text(
                        full_text,
                        reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
                    )
                return SERVICE_QUANTITY
            else:
                await update.message.reply_text("❌ Ошибка: данные об услуге не найдены")
                return ConversationHandler.END

        if user_message == '✅ Подтвердить заказ':
            selected_service = context.user_data.get('selected_service')
            quantity = context.user_data.get('service_quantity', 1)
            if not selected_service:
                await update.message.reply_text("❌ Ошибка: услуга не выбрана")
                context.user_data['service_order_active'] = False
                return ConversationHandler.END

            service_id, name, price, description, photo_count = selected_service
            unit_price = context.user_data.get('unit_price', price)
            total_price = unit_price * quantity
            quantity_text = "1 единица" if quantity == 1 else f"{quantity} единиц"

            try:
                user = await self._run_core(self.core.get_user_by_platform_id, update.effective_user.id, 'telegram')
                if not user:
                    await update.message.reply_text("❌ Пользователь не найден")
                    context.user_data['service_order_active'] = False
                    return ConversationHandler.END

                user_db_id, _, _, room_number = user
                # Получаем stay_id (активное проживание)
                stay = await self._run_core(
                    self.core._execute_query,
                    "SELECT id FROM guest_stays WHERE user_id = %s AND stay_status = 'active' ORDER BY check_in_date DESC LIMIT 1",
                    (user_db_id,), fetch_one=True
                )
                stay_id = stay[0] if stay else None

                await self._run_core(self.core.create_order, user_db_id, service_id, quantity, stay_id)

                await self.notify_admins(
                    f"🆕 Новый заказ (TG)!\n"
                    f"Услуга: {name}\n"
                    f"Комната: {room_number}\n"
                    f"Количество: {quantity_text}\n"
                    f"💰 Общая стоимость: {total_price} руб."
                )

                await update.message.reply_text(
                    f"✅ Заказ принят!\nУслуга: {name}\nКоличество: {quantity_text}\n💰 Общая стоимость: {total_price} руб.",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
                )
                await self.back_to_main(update, context)
            except Exception as e:
                logging.error(f"Error in handle_service_confirmation: {e}")
                await update.message.reply_text("❌ Ошибка при оформлении заказа")

            context.user_data['service_order_active'] = False
            return ConversationHandler.END
        else:
            await update.message.reply_text("❌ Пожалуйста, подтвердите заказ или вернитесь назад.")
            return CONFIRM_ORDER

    async def order_wake_up(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        context.user_data['wakeup_order_active'] = True

        hotel_active = await self._run_core(self.core.check_hotel_active, user_id, 'telegram')
        if not hotel_active:
            await update.message.reply_text("🚫 Бот временно недоступен")
            context.user_data['wakeup_order_active'] = False
            return

        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or not user[3]:
            await update.message.reply_text("❌ У вас нет активного заезда. Сначала сделайте check-in.")
            context.user_data['wakeup_order_active'] = False
            return

        room_number = user[3]
        room_info = await self._run_core(self.core.get_room_info, room_number)
        if not room_info or not room_info[1]:
            await update.message.reply_text("❌ У вас нет активного заезда.")
            context.user_data['wakeup_order_active'] = False
            return

        keyboard = [['🔙 Назад']]
        await update.message.reply_text(
            "⏰ На какое время установить пробудку?\nУкажите время в формате ЧЧ:ММ (например, 07:30):",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return WAKE_UP_TIME

    async def handle_wake_up_time(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_message = update.message.text

        if not context.user_data.get('wakeup_order_active', False):
            await update.message.reply_text("❌ Сессия заказа пробудки истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_message == '🔙 Назад':
            context.user_data['wakeup_order_active'] = False
            await self.back_to_main(update, context)
            return ConversationHandler.END

        time_str = user_message
        if len(time_str) != 5 or time_str[2] != ':':
            await update.message.reply_text("❌ Неверный формат. Используйте ЧЧ:ММ, например 07:30")
            return WAKE_UP_TIME
        try:
            datetime.strptime(time_str, '%H:%M')
        except ValueError:
            await update.message.reply_text("❌ Неверный формат времени. Используйте ЧЧ:ММ (например, 07:30)")
            return WAKE_UP_TIME

        context.user_data['wake_up_time'] = time_str
        keyboard = [['✅ Подтвердить пробудку'], ['🔙 Назад']]
        await update.message.reply_text(
            f"⏰ Подтвердите заказ пробудки:\n\nВремя: {time_str}\n\nНажмите '✅ Подтвердить пробудку' для подтверждения",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return CONFIRM_ORDER

    async def handle_wake_up_confirmation(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_message = update.message.text

        if not context.user_data.get('wakeup_order_active', False):
            await update.message.reply_text("❌ Сессия заказа пробудки истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_message == '🔙 Назад':
            keyboard = [['🔙 Назад']]
            await update.message.reply_text(
                "⏰ На какое время установить пробудку?\nУкажите время в формате ЧЧ:ММ (например, 07:30):",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return WAKE_UP_TIME

        if user_message == '✅ Подтвердить пробудку':
            time_str = context.user_data.get('wake_up_time')
            if not time_str:
                await update.message.reply_text("❌ Ошибка: время не указано")
                context.user_data['wakeup_order_active'] = False
                return ConversationHandler.END

            try:
                user = await self._run_core(self.core.get_user_by_platform_id, update.effective_user.id, 'telegram')
                if not user:
                    await update.message.reply_text("❌ Пользователь не найден")
                    context.user_data['wakeup_order_active'] = False
                    return ConversationHandler.END

                room_number = user[3]
                await update.message.reply_text(
                    f"✅ Пробудка установлена на {time_str}!",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
                )
                await self.notify_admins(
                    f"⏰ Заказана пробудка (TG)\nКомната: {room_number}\nВремя: {time_str}"
                )
                await self.back_to_main(update, context)
                asyncio.create_task(self._send_wake_up_reminders(context, room_number, time_str))
            except Exception as e:
                logging.error(f"Error in handle_wake_up_confirmation: {e}")
                await update.message.reply_text("❌ Ошибка при установке пробудки")

            context.user_data['wakeup_order_active'] = False
            return ConversationHandler.END

        await update.message.reply_text("❌ Пожалуйста, подтвердите пробудку")
        return CONFIRM_ORDER

    async def _send_wake_up_reminders(self, context: ContextTypes.DEFAULT_TYPE, room_number: str, time_str: str):
        try:
            wake_up_time = datetime.strptime(time_str, '%H:%M').time()
            now = datetime.now()
            wake_up_datetime = datetime.combine(now.date(), wake_up_time)
            if wake_up_datetime < now:
                wake_up_datetime += timedelta(days=1)

            # Первое уведомление за 5 минут
            reminder_5min = wake_up_datetime - timedelta(minutes=5)
            if reminder_5min > now:
                wait_seconds = (reminder_5min - now).total_seconds()
                await asyncio.sleep(wait_seconds)
                await self.notify_admins(
                    f"⏰ ЧЕРЕЗ 5 МИНУТ НУЖНО РАЗБУДИТЬ ГОСТЯ!\nКомната: {room_number}\nВремя пробудки: {time_str}"
                )

            # Второе уведомление в точное время (пересчитываем оставшееся время)
            now_after = datetime.now()
            wait_seconds_exact = (wake_up_datetime - now_after).total_seconds()
            if wait_seconds_exact > 0:
                await asyncio.sleep(wait_seconds_exact)
                await self.notify_admins(
                    f"⏰ ПРЯМО СЕЙЧАС НУЖНО РАЗБУДИТЬ ГОСТЯ!\nКомната: {room_number}\nВремя: {time_str}"
                )
        except Exception as e:
            logging.error(f"Error in wake-up reminders for room {room_number}: {e}", exc_info=True)

    async def contact_admin(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        hotel_active = await self._run_core(self.core.check_hotel_active, user_id, 'telegram')
        if not hotel_active:
            await update.message.reply_text("🚫 Бот временно недоступен")
            return ConversationHandler.END

        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or not user[3]:
            await update.message.reply_text("❌ У вас нет активного заезда. Сначала сделайте check-in.")
            return ConversationHandler.END

        room_number = user[3]
        room_info = await self._run_core(self.core.get_room_info, room_number)
        if not room_info or not room_info[1]:
            await update.message.reply_text("❌ У вас нет активного заезда.")
            return ConversationHandler.END

        keyboard = [['🔙 Назад']]
        await update.message.reply_text(
            "📞 Напишите ваше сообщение администратору:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return MESSAGE_TO_ADMIN

    async def handle_admin_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_message = update.message.text
        if user_message == '🔙 Назад':
            await self.back_to_main(update, context)
            return ConversationHandler.END

        # Сохраняем сообщение во временные данные
        context.user_data['pending_admin_message'] = user_message

        # Показываем предварительный просмотр
        keyboard = [
            [
                InlineKeyboardButton("✅ Отправить", callback_data="confirm_admin_msg"),
                InlineKeyboardButton("🔙 Отмена", callback_data="cancel_admin_msg")
            ]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await update.message.reply_text(
            f"📝 Ваше сообщение администратору:\n\n{user_message}\n\nОтправить?",
            reply_markup=reply_markup
        )
        return CONFIRM_ADMIN_MESSAGE

    async def confirm_admin_message_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()

        data = query.data

        if data == "confirm_admin_msg":
            # Получаем сохранённое сообщение
            message_text = context.user_data.get('pending_admin_message')
            if not message_text:
                await query.edit_message_text("❌ Ошибка: сообщение не найдено.")
                return ConversationHandler.END

            user_id = update.effective_user.id
            user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
            if not user or not user[3]:
                await query.edit_message_text("❌ У вас нет активного заезда.")
                return ConversationHandler.END

            user_db_id, _, _, room_number = user
            room_info = await self._run_core(self.core.get_room_info, room_number)
            if not room_info or not room_info[1]:
                await query.edit_message_text("❌ У вас нет активного заезда.")
                return ConversationHandler.END

            # Сохраняем сообщение в БД
            await self._run_core(self.core.save_message, user_db_id, room_number, message_text)
            await self.notify_admins(
                f"📩 Новое сообщение от гостя (TG)\nКомната: {room_number}\nСообщение: {message_text}"
            )

            # Удаляем клавиатуру и показываем подтверждение
            await query.edit_message_text("✅ Сообщение отправлено администратору.")

            # Очищаем временные данные
            context.user_data.pop('pending_admin_message', None)
            await self.back_to_main(update, context)
            return ConversationHandler.END

        elif data == "cancel_admin_msg":
            await query.edit_message_text("❌ Отправка отменена.")
            context.user_data.pop('pending_admin_message', None)
            await self.back_to_main(update, context)
            return ConversationHandler.END

    async def show_hotel_info(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return

        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or not user[3]:
            await update.message.reply_text("❌ У вас нет активного заезда. Сначала сделайте check-in.")
            return

        room_number = user[3]
        room_info = await self._run_core(self.core.get_room_info, room_number)
        if not room_info or not room_info[1]:
            await update.message.reply_text("❌ У вас нет активного заезда.")
            return

        await self.show_faq_menu(update, context)

    # ---------- АДМИНИСТРАТИВНЫЕ ФУНКЦИИ ----------
    async def start_checkin(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return ConversationHandler.END

        user_role = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user_role or user_role[1] not in ['admin', 'developer']:
            await update.message.reply_text("❌ Доступ запрещен")
            return

        if context.args and len(context.args) == 1:
            room_number = context.args[0]
            try:
                room = await self._run_core(self.core.get_room_info, room_number)
                if not room:
                    await update.message.reply_text("❌ Комната не найдена")
                    return
                if room[1]:
                    await update.message.reply_text("❌ Комната уже занята")
                    return

                # Получаем ID администратора
                admin_info = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
                if not admin_info:
                    await update.message.reply_text("❌ Администратор не найден в БД")
                    return
                admin_db_id = admin_info[0]

                await self._run_core(self.core.create_pending_checkin, room_number, admin_db_id, 5)
                await update.message.reply_text(
                    f"✅ Check-in в комнату {room_number} доступен\nГость должен ввести номер комнаты в течение 5 минут"
                )
                asyncio.create_task(self._checkin_timeout(room_number, context))
            except Exception as e:
                logging.error(f"Error in start_checkin: {e}")
                await update.message.reply_text("❌ Ошибка при инициации check-in")
        else:
            await update.message.reply_text("❌ Используйте: /checkin номер_комнаты")

    async def _checkin_timeout(self, room_number: str, context: ContextTypes.DEFAULT_TYPE):
        """Таймаут check-in: через 5 минут удаляет pending и уведомляет админов."""
        try:
            await asyncio.sleep(300)
            pending = await self._run_core(
                self.core._execute_query,
                "SELECT id FROM pending_checkins WHERE room_number = %s",
                (room_number,), fetch_one=True
            )
            if pending:
                await self._run_core(self.core.delete_pending_checkin, room_number)
                admin_ids = await self._run_core(self.core.get_admin_telegram_ids)
                for admin_id in admin_ids:
                    try:
                        await context.bot.send_message(
                            chat_id=admin_id,
                            text=f"⏰ Время для check-in в комнату {room_number} истекло"
                        )
                    except Exception as e:
                        logging.error(f"Error sending timeout notification to admin {admin_id}: {e}")
        except asyncio.CancelledError:
            logging.info(f"Check-in timeout task for room {room_number} was cancelled")
        except Exception as e:
            logging.error(f"Error in check-in timeout: {e}")

    async def checkout(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return

        user_role = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user_role or user_role[1] not in ['admin', 'developer']:
            await update.message.reply_text("❌ Доступ запрещен")
            return

        if context.args and len(context.args) == 1:
            room_number = context.args[0]
            try:
                result = await self._run_core(self.core.checkout_room, room_number)
                if result:
                    guest_platform_user_id, platform = result
                    thank_you_text = (
                        "🏨 Спасибо за ваше пребывание в нашем отеле!\n\n"
                        "Мы благодарим вас за выбор нашего отеля и надеемся увидеть вас снова!\n\n"
                        "Желаем вам хорошего дня и приятной дороги! ✨\n\n"
                        "Если у вас остались какие-либо вопросы, не стесняйтесь обращаться к администрации."
                    )

                    if platform == 'telegram':
                        try:
                            await context.bot.send_message(
                                chat_id=guest_platform_user_id,
                                text=thank_you_text
                            )
                        except Exception as e:
                            logging.warning(
                                f"Не удалось отправить благодарность гостю Telegram (ID {guest_platform_user_id}): {e}")
                    elif platform == 'vk':
                        # Отправляем через кросс-уведомления
                        await self._run_core(
                            self.core.save_cross_message,
                            'telegram',  # источник
                            'vk',  # цель
                            'notification',
                            guest_platform_user_id,
                            thank_you_text,
                            room_number,
                            None
                        )
                        logging.info(f"Благодарность для гостя VK (ID {guest_platform_user_id}) сохранена для отправки")

                    await update.message.reply_text(
                        f"✅ Check-out выполнен для комнаты {room_number}\n"
                        f"Гостю ({platform}) отправлено благодарственное сообщение"
                    )
                else:
                    await update.message.reply_text("❌ Комната не найдена или уже свободна")
            except Exception as e:
                logging.error(f"Error in checkout: {e}")
                await update.message.reply_text("❌ Ошибка при check-out")
        else:
            await update.message.reply_text("❌ Используйте: /checkout номер_комнаты")

    async def start_checkin_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return
        user_role = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user_role or user_role[1] not in ['admin']:
            await update.message.reply_text("❌ Доступ запрещен")
            return
        await update.message.reply_text(
            "🔑 Начать процесс check-in\n\n"
            "Чтобы начать check-in для гостя, используйте команду:\n"
            "/checkin номер_комнаты\n\n"
            "Пример:\n"
            "/checkin 101\n\n"
            "После этого гость сможет ввести номер комнаты в боте для завершения check-in."
        )

    async def checkout_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return
        user_role = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user_role or user_role[1] not in ['admin']:
            await update.message.reply_text("❌ Доступ запрещен")
            return
        await update.message.reply_text(
            "🚪 Процесс check-out\n\n"
            "Чтобы выполнить check-out гостя, используйте команду:\n"
            "/checkout номер_комнаты\n\n"
            "Пример:\n"
            "/checkout 101\n\n"
            "После этого комната будет освобождена, а гостю отправлено благодарственное сообщение."
        )

    async def show_statistics(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return

        active = await self._run_core(self.core.get_active_guests_count)
        total = await self._run_core(self.core.get_total_rooms)
        today = await self._run_core(self.core.get_today_orders)
        pending = await self._run_core(self.core.get_pending_orders)
        unread = await self._run_core(self.core.get_unread_messages_count)

        stats_text = (
            f"📊 Статистика отеля:\n\n"
            f"• Занято комнат: {active}/{total}\n"
            f"• Заказов сегодня: {today}\n"
            f"• Ожидают обработки: {pending}\n"
            f"• Непрочитанных сообщений: {unread}"
        )
        await update.message.reply_text(stats_text)

    async def check_vk_notifications(self):
        """Проверяет уведомления от VK для отправки админам."""
        last_cleanup = datetime.now()

        while True:
            try:
                # Получаем уведомления для Telegram (только notifications от VK)
                messages = await self._run_core(self.core.get_pending_messages, 'telegram')

                for msg_id, source, msg_type, user_id, text, room, related_id in messages:
                    # Отправляем только уведомления от VK (не ответы админов)
                    if source == 'vk' and msg_type == 'notification':
                        # Отправляем всем админам
                        await self.notify_admins(text)
                        # Помечаем как отправленное
                        await self._run_core(self.core.mark_message_sent, msg_id)
                        # Небольшая задержка между отправками
                        await asyncio.sleep(0.3)

                # Раз в час чистим старые уведомления
                now = datetime.now()
                if (now - last_cleanup).total_seconds() > 3600:  # каждый час
                    await self._run_core(self.core.clean_old_messages, 7)
                    last_cleanup = now

            except Exception as e:
                logging.error(f"Error checking VK notifications: {e}")

            # Проверяем каждые 2 секунды
            await asyncio.sleep(10)

    async def check_scheduled_notifications(self):
        """Периодически проверяет и отправляет запланированные уведомления."""
        while True:
            try:
                now = datetime.now()
                notifications = await self._run_core(self.core.get_scheduled_notifications, now)

                for notif in notifications:
                    nid, ntype, msg_text, media_file_id, media_type, sent_by_user_id = notif
                    await self._send_notification_now(
                        self.application.bot,  # передаем bot вместо context
                        nid,
                        ntype,
                        msg_text,
                        media_file_id,
                        media_type,
                        sent_by_user_id
                    )

            except Exception as e:
                logging.error(f"Error in scheduled notifications: {e}")

            await asyncio.sleep(60)  # проверяем каждую минуту

    async def show_messages(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Показать все непрочитанные сообщения."""
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return

        messages = await self._run_core(self.core.get_unanswered_messages)
        if not messages:
            await update.message.reply_text("📭 Нет новых сообщений")
            return

        text = "📩 Сообщения от гостей:\n\n"
        for msg in messages:
            msg_id, room_number, message_text, full_name, created_at, platform = msg
            # Выбираем эмодзи в зависимости от платформы
            if platform == 'vk':
                platform_emoji = "📱"  # или "VK"
                platform_text = "VK"
            else:
                platform_emoji = "📱"  # или "TG"
                platform_text = "Telegram"

            text += f"{platform_emoji} Комната {room_number} | {full_name} ({platform_text})\n"
            text += f"Время: {created_at.strftime('%d.%m %H:%M')}\n"
            text += f"Текст: {message_text}\n"
            text += f"Ответить: /answer {msg_id} ваш_ответ\n\n"

        await self._send_long_message(update, context, text)

    async def answer_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Ответ на сообщение от гостя (команда /answer)."""
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return

        if context.args and len(context.args) >= 2:
            try:
                message_id = int(context.args[0])
                response_text = ' '.join(context.args[1:])

                # Получаем информацию о сообщении
                msg_info = await self._run_core(self.core.get_message_info, message_id)
                if not msg_info:
                    await update.message.reply_text("❌ Сообщение не найдено")
                    return

                user_db_id, platform, platform_user_id, room_number = msg_info

                # Помечаем исходное сообщение как отвеченное
                await self._run_core(self.core.mark_message_answered, message_id)

                if platform == 'telegram':
                    try:
                        await context.bot.send_message(
                            chat_id=platform_user_id,
                            text=f"📨 Ответ от администратора (Комната {room_number}):\n\n{response_text}"
                        )
                        await update.message.reply_text(f"✅ Ответ отправлен гостю в комнате {room_number}")
                    except Exception as e:
                        logging.error(f"Error sending response to Telegram user: {e}")
                        await update.message.reply_text("❌ Ошибка при отправке ответа в Telegram")

                elif platform == 'vk':
                    # Сохраняем ответ в БД для VK бота (в отдельном try-catch)
                    try:
                        await self._run_core(
                            self.core.save_cross_message,
                            'telegram',
                            'vk',
                            'admin_response',
                            platform_user_id,
                            f"📨 Ответ от администратора (Комната {room_number}):\n\n{response_text}",
                            room_number,
                            message_id
                        )
                        await update.message.reply_text(f"✅ Ответ отправлен гостю (VK) в комнате {room_number}")
                    except Exception as e:
                        logging.error(f"Error saving VK response: {e}")
                        await update.message.reply_text("❌ Ошибка при отправке ответа в VK")

                else:
                    logging.error(f"Unknown platform: {platform}")
                    await update.message.reply_text("❌ Неизвестная платформа пользователя")

            except ValueError:
                await update.message.reply_text("❌ Неверный формат. Используйте: /answer номер_сообщения текст")
            except Exception as e:
                logging.error(f"Error in answer_message: {e}")
                await update.message.reply_text("❌ Ошибка при отправке ответа")
        else:
            await update.message.reply_text("❌ Используйте: /answer номер_сообщения текст")

    async def manage_services(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return ConversationHandler.END

        user_role = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user_role or user_role[1] not in ['admin', 'developer']:
            await update.message.reply_text("❌ Доступ запрещен")
            return ConversationHandler.END

        context.user_data.pop('services_list', None)
        context.user_data.pop('selected_service', None)
        context.user_data.pop('editing_service_id', None)
        context.user_data.pop('editing_service_name', None)
        context.user_data.pop('editing_field', None)
        context.user_data.pop('pending_deletion_service', None)
        context.user_data.pop('radical_deletion', None)

        services = await self._run_core(self.core.get_all_services)
        text = "📝 Управление услугами:\n\n"
        for s in services:
            status = "✅" if s[4] else "❌"
            photo_indicator = f" ({s[5]}📷)" if s[5] > 0 else ""
            text += f"{status} {s[1]} - {s[2]} руб.{photo_indicator}\n"

        keyboard = [
            ['➕ Добавить услугу'],
            ['✏️ Редактировать услугу'],
            ['🔄 Включить/выключить услугу'],
            ['🗑️ Удалить услугу'],
            ['🔙 Главное меню']
        ]
        await update.message.reply_text(
            text,
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return MANAGE_SERVICES

    async def show_guests(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return

        guests = await self._run_core(self.core.get_active_guests)
        if not guests:
            await update.message.reply_text("👥 Нет активных гостей")
            return

        text = "👥 Активные гости:\n\n"
        for guest in guests:
            room_number, guest_name, check_in, full_name = guest
            text += f"🏠 Комната {room_number}\n"
            if guest_name:
                text += f"Гость: {guest_name}\n"
            if check_in:
                text += f"Заезд: {check_in.strftime('%d.%m.%Y')}\n"
            text += f"Выселить: /checkout {room_number}\n\n"
        await self._send_long_message(update, context, text)

    async def add_service_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return ConversationHandler.END

        await update.message.reply_text(
            "➕ Добавление новой услуги\n\n"
            "Введите данные в формате:\n"
            "Название | Описание | Цена\n\n"
            "Пример:\n"
            "Завтрак в номер | Континентальный завтрак с доставкой | 500",
            reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
        )
        return ADD_SERVICE

    async def add_service_process(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_input = update.message.text.strip()
        if user_input == '🔙 Назад':
            context.user_data['add_service_active'] = False
            await self.manage_services(update, context)
            return MANAGE_SERVICES

        try:
            parts = [part.strip() for part in user_input.split('|')]
            if len(parts) != 3:
                await update.message.reply_text(
                    "❌ Неверный формат. Используйте: Название | Описание | Цена\n\nПопробуйте еще раз:",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
                return ADD_SERVICE

            name, description, price_text = parts
            price = float(price_text)
            if price <= 0 or price > 1000000:
                await update.message.reply_text(
                    "❌ Цена должна быть положительным числом не более 1 000 000 руб.\n\nПопробуйте еще раз:",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
                return ADD_SERVICE

            context.user_data['new_service'] = {
                'name': name,
                'description': description,
                'price': price,
                'category': 'other',
                'photos': []
            }
            keyboard = [
                ['📷 Добавить фотографии'],
                ['⏩ Пропустить добавление фото'],
                ['🔙 Назад']
            ]
            await update.message.reply_text(
                f"✅ Основные данные сохранены!\n\nНазвание: {name}\nОписание: {description}\nЦена: {price} руб.\n\nХотите добавить фотографии для этой услуги?\nВы можете добавить несколько фотографий.",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return ADD_SERVICE_PHOTO
        except ValueError:
            await update.message.reply_text(
                "❌ Неверный формат цены. Убедитесь, что цена - это число.\n\nПопробуйте еще раз:",
                reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
            )
            return ADD_SERVICE
        except Exception as e:
            logging.error(f"Error adding service: {e}")
            await update.message.reply_text(
                "❌ Ошибка при добавлении услуги. Попробуйте еще раз:",
                reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
            )
            return ADD_SERVICE

    async def add_service_photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_input = update.message.text.strip() if update.message.text else ""
        if user_input == '🔙 Назад':
            context.user_data['add_service_active'] = False
            await self.manage_services(update, context)
            return MANAGE_SERVICES

        if user_input == '📷 Добавить фотографии':
            await update.message.reply_text(
                "📷 Отправьте фотографии для услуги:\n\n"
                "Вы можете отправить несколько фотографий по одной или альбомом.\n"
                "После того как добавите все фото, нажмите '✅ Готово'.\n\n"
                "Максимум 10 фотографий.",
                reply_markup=ReplyKeyboardMarkup([['✅ Готово'], ['🔙 Назад']], resize_keyboard=True)
            )
            return ADD_SERVICE_PHOTO
        elif user_input == '⏩ Пропустить добавление фото':
            new_service = context.user_data.get('new_service')
            if not new_service:
                await update.message.reply_text("❌ Ошибка: данные об услуге не найдены.")
                return ConversationHandler.END

            service_id = await self._run_core(
                self.core.add_service,
                new_service['name'],
                new_service['description'],
                new_service['price'],
                new_service['category']
            )
            desc_text = f"✅ Услуга успешно добавлена!\n\nНазвание: {new_service['name']}\nОписание: {new_service['description']}\nЦена: {new_service['price']} руб.\n📷 Фотографии: не добавлены"
            context.user_data.pop('new_service', None)
            context.user_data['add_service_active'] = False
            await update.message.reply_text(
                desc_text,
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            return ConversationHandler.END
        elif user_input == '✅ Готово':
            new_service = context.user_data.get('new_service')
            if not new_service:
                await update.message.reply_text("❌ Ошибка: данные об услуге не найдены.")
                return ConversationHandler.END

            # Сохраняем услугу
            service_id = await self._run_core(
                self.core.add_service,
                new_service['name'],
                new_service['description'],
                new_service['price'],
                new_service['category']
            )
            # Добавляем фотографии с URL
            photos = new_service.get('photos', [])
            photo_count = 0
            for file_id in photos:
                # Получаем ссылку на файл
                file = await context.bot.get_file(file_id)
                if file.file_path.startswith('http'):
                    file_url = file.file_path
                else:
                    file_url = f"https://api.telegram.org/file/bot{self.application.bot.token}/{file.file_path}"
                await self._run_core(self.core.add_service_photo_with_url, service_id, file_id, file_url)
                photo_count += 1

            desc_text = f"✅ Услуга успешно добавлена!\n\nНазвание: {new_service['name']}\nОписание: {new_service['description']}\nЦена: {new_service['price']} руб.\n📷 Фотографии: {photo_count} добавлено"
            context.user_data.pop('new_service', None)
            context.user_data['add_service_active'] = False
            await update.message.reply_text(
                desc_text,
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            return ConversationHandler.END
        elif update.message.photo:
            new_service = context.user_data.get('new_service')
            if not new_service:
                await update.message.reply_text("❌ Ошибка: данные об услуге не найдены.")
                return ConversationHandler.END

            photo_file_id = update.message.photo[-1].file_id
            if 'photos' not in new_service:
                new_service['photos'] = []
            if len(new_service['photos']) >= 10:
                await update.message.reply_text(
                    "❌ Достигнут лимит фотографий (10).\nНажмите '✅ Готово' чтобы завершить добавление услуги.",
                    reply_markup=ReplyKeyboardMarkup([['✅ Готово'], ['🔙 Назад']], resize_keyboard=True)
                )
                return ADD_SERVICE_PHOTO
            new_service['photos'].append(photo_file_id)
            photo_count = len(new_service['photos'])
            await update.message.reply_text(
                f"📷 Фотография добавлена! Всего фотографий: {photo_count}/10\n\n"
                "Отправьте еще фотографии или нажмите '✅ Готово' чтобы завершить.",
                reply_markup=ReplyKeyboardMarkup([['✅ Готово'], ['🔙 Назад']], resize_keyboard=True)
            )
            return ADD_SERVICE_PHOTO
        else:
            await update.message.reply_text(
                "❌ Пожалуйста, отправьте фотографии или используйте кнопки меню.",
                reply_markup=ReplyKeyboardMarkup([['✅ Готово'], ['🔙 Назад']], resize_keyboard=True)
            )
            return ADD_SERVICE_PHOTO

    async def toggle_service_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return ConversationHandler.END

        services = await self._run_core(
            self.core._execute_query,
            "SELECT id, name, is_active FROM services ORDER BY id",
            fetch_all=True
        )
        if not services:
            await update.message.reply_text("❌ Нет доступных услуг")
            return ConversationHandler.END

        keyboard = []
        for s in services:
            status = "✅ ВКЛ" if s[2] else "❌ ВЫКЛ"
            keyboard.append([f"{s[0]}: {s[1]} [{status}]"])
        keyboard.append(['🔙 Назад'])
        await update.message.reply_text(
            "🔄 Выберите услугу для изменения статуса:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return TOGGLE_SERVICE

    async def toggle_service_confirm(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_input = update.message.text.strip()
        if user_input == '🔙 Назад':
            await self.manage_services(update, context)
            return MANAGE_SERVICES

        try:
            service_id = int(user_input.split(':')[0].strip())
            new_status = await self._run_core(self.core.toggle_service, service_id)
            name = await self._run_core(
                self.core._execute_query,
                "SELECT name FROM services WHERE id = %s", (service_id,), fetch_one=True
            )
            status_text = "включена" if new_status else "выключена"
            await update.message.reply_text(
                f"✅ Услуга '{name[0]}' {status_text}!",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            return ConversationHandler.END
        except (ValueError, IndexError, TypeError) as e:
            logging.error(f"Error parsing service ID: {e}")
            await update.message.reply_text("❌ Ошибка при обработке услуги. Выберите из списка.")
            return TOGGLE_SERVICE

    async def delete_service_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return ConversationHandler.END

        context.user_data.pop('pending_deletion_service', None)
        context.user_data.pop('radical_deletion', None)

        services = await self._run_core(
            self.core._execute_query,
            "SELECT id, name, price FROM services ORDER BY id",
            fetch_all=True
        )
        keyboard = []
        for s in services:
            keyboard.append([f"🗑️ ID{s[0]}: {s[1]}"])
        keyboard.append(['🔙 Назад'])
        await update.message.reply_text(
            "🗑️ Удаление услуг:\n\nВыберите услугу для удаления:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return DELETE_SERVICE

    async def delete_service_confirm(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        service_text = update.message.text
        if service_text == '🔙 Назад':
            await self.manage_services(update, context)
            return MANAGE_SERVICES

        # Если это уже выбор действия
        if service_text in ['🚫 Выключить услугу', '💀 УДАЛИТЬ УСЛУГУ, ФОТОГРАФИИ И ВСЕ ЗАКАЗЫ',
                            '✅ ДА, УДАЛИТЬ ВСЁ', '🔙 Отмена', '🔙 НЕТ, ОТМЕНИТЬ',
                            '✅ Да, удалить', '❌ Нет, отменить']:
            return await self.handle_service_deletion_choice(update, context)

        try:
            if "ID" in service_text:
                clean_text = service_text.replace('🗑️ ', '').replace('✏️ ', '')
                service_id = int(clean_text.split("ID")[1].split(":")[0].strip())
            else:
                await update.message.reply_text("❌ Неверный формат. Выберите услугу из списка.")
                return DELETE_SERVICE

            service_name = await self._run_core(
                self.core._execute_query,
                "SELECT name FROM services WHERE id = %s", (service_id,), fetch_one=True
            )
            if not service_name:
                await update.message.reply_text("❌ Услуга не найдена.")
                return DELETE_SERVICE
            name = service_name[0]

            orders_count = await self._run_core(
                self.core._execute_query,
                "SELECT COUNT(*) FROM orders WHERE service_id = %s", (service_id,), fetch_one=True
            )
            orders_count = orders_count[0] if orders_count else 0

            photos_count = await self._run_core(
                self.core._execute_query,
                "SELECT COUNT(*) FROM service_photos WHERE service_id = %s", (service_id,), fetch_one=True
            )
            photos_count = photos_count[0] if photos_count else 0

            if orders_count > 0 or photos_count > 0:
                keyboard = [
                    ['🚫 Выключить услугу'],
                    ['💀 УДАЛИТЬ УСЛУГУ, ФОТОГРАФИИ И ВСЕ ЗАКАЗЫ'],
                    ['🔙 Отмена']
                ]
                context.user_data['pending_deletion_service'] = (service_id, name, orders_count, photos_count)
                await update.message.reply_text(
                    f"⚠️ Услуга '{name}' имеет:\n"
                    f"• {orders_count} связанных заказов\n"
                    f"• {photos_count} фотографий\n\n"
                    f"Выберите действие:",
                    reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
                )
                return DELETE_SERVICE
            else:
                keyboard = [['✅ Да, удалить'], ['❌ Нет, отменить']]
                context.user_data['pending_deletion_service'] = (service_id, name, orders_count, photos_count)
                context.user_data['simple_deletion'] = True
                await update.message.reply_text(
                    f"❓ Удалить услугу '{name}'?\n\nЗаказов: {orders_count}\nФотографий: {photos_count}",
                    reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
                )
                return DELETE_SERVICE
        except (ValueError, IndexError) as e:
            logging.error(f"Error parsing service ID: {e}")
            await update.message.reply_text("❌ Ошибка при обработке услуги. Выберите из списка.")
            return DELETE_SERVICE

    async def handle_service_deletion_choice(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        choice = update.message.text
        if choice in ['🔙 Отмена', '❌ Нет, отменить', '🔙 НЕТ, ОТМЕНИТЬ']:
            context.user_data.pop('pending_deletion_service', None)
            context.user_data.pop('simple_deletion', None)
            context.user_data.pop('radical_deletion', None)
            await update.message.reply_text(
                "❌ Удаление отменено",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            return ConversationHandler.END

        service_data = context.user_data.get('pending_deletion_service')
        if not service_data:
            await update.message.reply_text("❌ Ошибка: данные об услуге не найдены.")
            return ConversationHandler.END

        service_id, name, orders_count, photos_count = service_data

        if context.user_data.get('simple_deletion'):
            if choice == '✅ Да, удалить':
                try:
                    await self._run_core(self.core.delete_service, service_id)
                    await update.message.reply_text(
                        f"✅ Услуга '{name}' удалена!",
                        reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
                    )
                except Exception as e:
                    logging.error(f"Error deleting service: {e}")
                    await update.message.reply_text("❌ Ошибка при удалении")
                return ConversationHandler.END
            await update.message.reply_text("❌ Выберите действие из предложенных вариантов.")
            return DELETE_SERVICE

        if choice == '🚫 Выключить услугу':
            await self._run_core(self.core.toggle_service, service_id)
            await update.message.reply_text(
                f"✅ Услуга '{name}' выключена!",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            return ConversationHandler.END
        elif choice == '💀 УДАЛИТЬ УСЛУГУ, ФОТОГРАФИИ И ВСЕ ЗАКАЗЫ':
            keyboard = [['✅ ДА, УДАЛИТЬ ВСЁ'], ['🔙 НЕТ, ОТМЕНИТЬ']]
            context.user_data['radical_deletion'] = True
            await update.message.reply_text(
                f"🚨 Удалить всё?\nЗаказов: {orders_count}\nФото: {photos_count}",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return DELETE_SERVICE
        elif choice == '✅ ДА, УДАЛИТЬ ВСЁ' and context.user_data.get('radical_deletion'):
            try:
                # Удаляем связанные заказы, фото и саму услугу
                await self._run_core(self.core.delete_service, service_id)
                await update.message.reply_text(
                    f"✅ Всё удалено!",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
                )
            except Exception as e:
                logging.error(f"Error in radical deletion: {e}")
                await update.message.reply_text("❌ Ошибка при удалении")
            return ConversationHandler.END

        await update.message.reply_text("❌ Выберите действие из предложенных вариантов.")
        return DELETE_SERVICE

    async def edit_service_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return ConversationHandler.END

        context.user_data.pop('editing_service_id', None)
        context.user_data.pop('editing_service_name', None)
        context.user_data.pop('editing_field', None)
        context.user_data.pop('editing_service_photos', None)
        context.user_data.pop('temp_photos', None)

        services = await self._run_core(self.core.get_all_services)
        keyboard = []
        for s in services:
            photo_indicator = f" ({s[5]}📷)" if s[5] > 0 else ""
            keyboard.append([f"✏️ ID{s[0]}: {s[1]}{photo_indicator}"])
        keyboard.append(['🔙 Назад'])
        await update.message.reply_text(
            "✏️ Редактирование услуг:\n\nВыберите услугу для редактирования:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return EDIT_SERVICE_SELECT

    async def edit_service_select(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        service_text = update.message.text
        if service_text == '🔙 Назад':
            await self.manage_services(update, context)
            return MANAGE_SERVICES

        try:
            if "ID" in service_text:
                service_id = int(service_text.split("ID")[1].split(":")[0].strip())
            else:
                await update.message.reply_text("❌ Неверный формат. Выберите услугу из списка.")
                return EDIT_SERVICE_SELECT

            service_info = await self._run_core(
                self.core._execute_query,
                "SELECT name, description, price FROM services WHERE id = %s",
                (service_id,), fetch_one=True
            )
            if not service_info:
                await update.message.reply_text("❌ Услуга не найдена.")
                return EDIT_SERVICE_SELECT

            name, description, price = service_info
            photos = await self._run_core(self.core.get_service_photos, service_id)

            context.user_data['editing_service_id'] = service_id
            context.user_data['editing_service_name'] = name
            context.user_data['editing_service_photos'] = photos
            context.user_data['temp_photos'] = []
            context.user_data['managing_photos'] = False

            keyboard = [
                ['📝 Изменить название'],
                ['📄 Изменить описание'],
                ['💰 Изменить цену'],
                ['📷 Управление фотографиями'],
                ['🔙 Назад']
            ]

            if photos:
                desc_text = f"✏️ Редактирование услуги:\n\nID: {service_id}\nНазвание: {name}\nОписание: {description}\nЦена: {price} руб.\n📷 Фотографий: {len(photos)}"
                if len(photos) > 1:
                    media_group = []
                    for i, (photo_id, file_id) in enumerate(photos):
                        if i == 0:
                            media_group.append(InputMediaPhoto(media=file_id, caption=desc_text))
                        else:
                            media_group.append(InputMediaPhoto(media=file_id))
                    try:
                        await context.bot.send_media_group(chat_id=update.effective_chat.id, media=media_group)
                    except Exception as e:
                        logging.error(f"Error sending photo album: {e}")
                        for photo_id, file_id in photos:
                            try:
                                await context.bot.send_photo(
                                    chat_id=update.effective_chat.id,
                                    photo=file_id,
                                    caption=desc_text if photo_id == photos[0][0] else None,
                                    reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
                                )
                            except Exception as ex:
                                logging.error(f"Error sending single photo: {ex}")
                    await update.message.reply_text(
                        "Что хотите изменить?",
                        reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
                    )
                else:
                    try:
                        await context.bot.send_photo(
                            chat_id=update.effective_chat.id,
                            photo=photos[0][1],
                            caption=desc_text,
                            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
                        )
                    except Exception as e:
                        logging.error(f"Error sending photo: {e}")
            else:
                await update.message.reply_text(
                    f"✏️ Редактирование услуги:\n\n"
                    f"ID: {service_id}\n"
                    f"Название: {name}\n"
                    f"Описание: {description}\n"
                    f"Цена: {price} руб.\n"
                    f"📷 Фотографий: {len(photos)}\n\n"
                    f"Что хотите изменить?",
                    reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
                )
            return EDIT_SERVICE_FIELD
        except (ValueError, IndexError) as e:
            logging.error(f"Error parsing service ID: {e}")
            await update.message.reply_text("❌ Ошибка при обработке услуги. Выберите из списка.")
            return EDIT_SERVICE_SELECT

    async def edit_service_field(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.message.text:
            choice = update.message.text
            service_id = context.user_data.get('editing_service_id')
            if not service_id:
                await update.message.reply_text("❌ Ошибка: услуга не выбрана.")
                return ConversationHandler.END

            if choice == '🔙 Назад':
                await self.edit_service_start(update, context)
                return EDIT_SERVICE_SELECT

            if context.user_data.get('managing_photos', False):
                return await self.handle_photo_management(update, context)

            if choice == '📷 Управление фотографиями':
                context.user_data['managing_photos'] = True
                return await self.manage_service_photos(update, context)

            context.user_data['editing_field'] = choice

            current_service = await self._run_core(
                self.core._execute_query,
                "SELECT name, description, price FROM services WHERE id = %s",
                (service_id,), fetch_one=True
            )
            if not current_service:
                await update.message.reply_text("❌ Услуга не найдена.")
                return ConversationHandler.END

            name, description, price = current_service

            if choice == '📝 Изменить название':
                await update.message.reply_text(
                    f"📝 Введите новое название для услуги:\n\nТекущее название: {name}",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
            elif choice == '📄 Изменить описание':
                await update.message.reply_text(
                    f"📄 Введите новое описание для услуги:\n\nТекущее описание: {description}",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
            elif choice == '💰 Изменить цену':
                await update.message.reply_text(
                    f"💰 Введите новую цену для услуги:\n\nТекущая цена: {price} руб.",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
            else:
                await update.message.reply_text("❌ Пожалуйста, выберите поле для редактирования.")
                return EDIT_SERVICE_FIELD
            return EDIT_SERVICE_SAVE
        elif update.message.photo:
            if not context.user_data.get('managing_photos', False):
                context.user_data['managing_photos'] = True
            return await self.handle_photo_management(update, context)
        else:
            await update.message.reply_text("❌ Пожалуйста, используйте кнопки меню.")
            return EDIT_SERVICE_FIELD

    async def manage_service_photos(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        service_id = context.user_data.get('editing_service_id')
        if not service_id:
            await update.message.reply_text("❌ Ошибка: услуга не выбрана.")
            return ConversationHandler.END

        service_name = await self._run_core(
            self.core._execute_query,
            "SELECT name FROM services WHERE id = %s", (service_id,), fetch_one=True
        )
        if not service_name:
            await update.message.reply_text("❌ Услуга не найдена.")
            return ConversationHandler.END
        name = service_name[0]

        current_photos = await self._run_core(self.core.get_service_photos, service_id)
        temp_photos = context.user_data.get('temp_photos', [])

        keyboard = []
        for photo_id, file_id in current_photos:
            keyboard.append([f"🗑️ Удалить фото ID{photo_id}"])
        keyboard.append(['📷 Добавить новые фото'])
        keyboard.append(['✅ Сохранить изменения'])
        keyboard.append(['🔙 Назад'])

        context.user_data['current_photos'] = current_photos
        context.user_data['temp_photos'] = temp_photos

        total_photos = len(current_photos) + len(temp_photos)
        text = f"📷 Управление фотографиями услуги: {name}\n\n"
        text += f"Текущих фотографий: {len(current_photos)}\n"
        text += f"Новых фотографий (еще не сохранены): {len(temp_photos)}\n"
        text += f"Всего будет: {total_photos} фотографий\n\n"
        if total_photos > 10:
            text += "⚠️ ВНИМАНИЕ: Превышен лимит в 10 фотографий!\nУдалите некоторые фотографии перед сохранением.\n\n"
        if current_photos:
            text += "Текущие фотографии:\n"
            for i, (photo_id, file_id) in enumerate(current_photos):
                text += f"{i+1}. ID: {photo_id}\n"
        if temp_photos:
            text += "\nНовые фотографии (будут добавлены):\n"
            for i, file_id in enumerate(temp_photos):
                text += f"{i+1}. Новая фотография\n"
        text += "\nВыберите действие:"

        await update.message.reply_text(
            text,
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        logging.info(f"Service photo management shown for {name} (service_id={service_id})")
        return EDIT_SERVICE_FIELD

    async def edit_service_save(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        new_value = update.message.text if update.message.text else None
        service_id = context.user_data.get('editing_service_id')
        editing_field = context.user_data.get('editing_field')
        service_name = context.user_data.get('editing_service_name')

        if not service_id or not editing_field:
            await update.message.reply_text("❌ Ошибка: данные для редактирования не найдены.")
            return ConversationHandler.END

        if new_value and new_value == '🔙 Назад':
            keyboard = [
                ['📝 Изменить название'],
                ['📄 Изменить описание'],
                ['💰 Изменить цену'],
                ['📷 Управление фотографиями'],
                ['🔙 Назад']
            ]
            await update.message.reply_text(
                f"✏️ Редактирование услуги: {service_name}\n\nЧто хотите изменить?",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return EDIT_SERVICE_FIELD

        try:
            if editing_field == '📝 Изменить название':
                await self._run_core(self.core.update_service, service_id, name=new_value)
                field_name = "название"
            elif editing_field == '📄 Изменить описание':
                await self._run_core(self.core.update_service, service_id, description=new_value)
                field_name = "описание"
            elif editing_field == '💰 Изменить цену':
                price = float(new_value)
                if price <= 0 or price > 1000000:
                    await update.message.reply_text(
                        "❌ Цена должна быть положительным числом не более 1 000 000 руб.\n\nПопробуйте еще раз:",
                        reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                    )
                    return EDIT_SERVICE_SAVE
                await self._run_core(self.core.update_service, service_id, price=price)
                field_name = "цена"
            else:
                await update.message.reply_text("❌ Неизвестное поле для редактирования.")
                return EDIT_SERVICE_SAVE

            context.user_data.pop('editing_service_id', None)
            context.user_data.pop('editing_service_name', None)
            context.user_data.pop('editing_field', None)
            context.user_data.pop('editing_service_photos', None)
            context.user_data.pop('temp_photos', None)
            context.user_data.pop('managing_photos', None)

            await update.message.reply_text(
                f"✅ Услуга '{service_name}' обновлена!\nИзменено поле: {field_name}\nНовое значение: {new_value}",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            return ConversationHandler.END
        except ValueError:
            await update.message.reply_text(
                "❌ Неверный формат цены. Введите число (например: 500):",
                reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
            )
            return EDIT_SERVICE_SAVE
        except Exception as e:
            logging.error(f"Error updating service: {e}")
            await update.message.reply_text(
                "❌ Ошибка при обновлении услуги.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
            )
            return EDIT_SERVICE_SAVE

    async def handle_photo_management(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.message.photo:
            service_id = context.user_data.get('editing_service_id')
            if not service_id:
                await update.message.reply_text("❌ Ошибка: услуга не выбрана.")
                return ConversationHandler.END

            temp_photos = context.user_data.get('temp_photos', [])
            photo_file_id = update.message.photo[-1].file_id
            current_photos = context.user_data.get('current_photos', [])
            total_photos = len(current_photos) + len(temp_photos)
            if total_photos >= 10:
                await update.message.reply_text(
                    "❌ Достигнут лимит фотографий (10).\nУдалите некоторые фотографии или нажмите '✅ Сохранить изменения'.",
                    reply_markup=ReplyKeyboardMarkup([['✅ Сохранить изменения'], ['🔙 Назад']], resize_keyboard=True)
                )
                return EDIT_SERVICE_FIELD

            temp_photos.append(photo_file_id)
            context.user_data['temp_photos'] = temp_photos
            photo_count = len(temp_photos)
            await update.message.reply_text(
                f"📷 Фотография добавлена! Всего новых фотографий: {photo_count}\n\n"
                "Отправьте еще фотографии или нажмите '✅ Сохранить изменения'.",
                reply_markup=ReplyKeyboardMarkup([['✅ Сохранить изменения'], ['🔙 Назад']], resize_keyboard=True)
            )
            return EDIT_SERVICE_FIELD

        user_input = update.message.text.strip() if update.message.text else ""
        service_id = context.user_data.get('editing_service_id')
        if not service_id:
            await update.message.reply_text("❌ Ошибка: услуга не выбрана.")
            return ConversationHandler.END

        if user_input == '🔙 Назад':
            context.user_data['managing_photos'] = False
            keyboard = [
                ['📝 Изменить название'],
                ['📄 Изменить описание'],
                ['💰 Изменить цену'],
                ['📷 Управление фотографиями'],
                ['🔙 Назад']
            ]
            service_name = context.user_data.get('editing_service_name', '')
            await update.message.reply_text(
                f"✏️ Редактирование услуги: {service_name}\n\nЧто хотите изменить?",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return EDIT_SERVICE_FIELD

        if user_input == '📷 Добавить новые фото':
            await update.message.reply_text(
                "📷 Отправьте новые фотографии для услуги:\n\n"
                "Вы можете отправить несколько фотографий.\n"
                "После добавления всех фото нажмите '✅ Сохранить изменения'.\n\n"
                "Максимум 10 фотографий в сумме (старые + новые).",
                reply_markup=ReplyKeyboardMarkup([['✅ Сохранить изменения'], ['🔙 Назад']], resize_keyboard=True)
            )
            return EDIT_SERVICE_FIELD

        if user_input == '✅ Сохранить изменения':
            current_photos = context.user_data.get('current_photos', [])
            temp_photos = context.user_data.get('temp_photos', [])
            total_photos = len(current_photos) + len(temp_photos)
            if total_photos > 10:
                await update.message.reply_text(
                    f"❌ Превышен лимит фотографий (10).\nУ вас {total_photos} фотографий. Удалите {total_photos - 10} фотографий.",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
                return EDIT_SERVICE_FIELD

            # Добавляем новые фотографии с правильным URL
            for file_id in temp_photos:
                # Получаем ссылку на файл
                file = await context.bot.get_file(file_id)
                if file.file_path.startswith('http'):
                    file_url = file.file_path
                else:
                    file_url = f"https://api.telegram.org/file/bot{self.application.bot.token}/{file.file_path}"
                await self._run_core(self.core.add_service_photo_with_url, service_id, file_id, file_url)
                logging.info(f"Added service photo {file_id} with URL {file_url}")

            # Очищаем временные данные
            context.user_data.pop('current_photos', None)
            context.user_data.pop('temp_photos', [])
            context.user_data['managing_photos'] = False

            service_name = context.user_data.get('editing_service_name', '')
            await update.message.reply_text(
                f"✅ Изменения фотографий сохранены для услуги '{service_name}'!\nДобавлено новых фотографий: {len(temp_photos)}",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            # Завершаем редактирование
            context.user_data.pop('editing_service_id', None)
            context.user_data.pop('editing_service_name', None)
            context.user_data.pop('editing_field', None)
            context.user_data.pop('editing_service_photos', None)
            return ConversationHandler.END

        if user_input.startswith('🗑️ Удалить фото ID'):
            try:
                photo_id = int(user_input.split('ID')[1].strip())
                await self._run_core(self.core.delete_service_photo, photo_id)
                current_photos = context.user_data.get('current_photos', [])
                current_photos = [p for p in current_photos if p[0] != photo_id]
                context.user_data['current_photos'] = current_photos
                await update.message.reply_text(
                    f"✅ Фотография ID{photo_id} удалена!",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
                return await self.manage_service_photos(update, context)
            except (ValueError, IndexError) as e:
                logging.error(f"Error parsing photo ID: {e}")
                await update.message.reply_text(
                    "❌ Ошибка при удалении фотографии.",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
                return EDIT_SERVICE_FIELD

        await update.message.reply_text(
            "❌ Неизвестная команда. Используйте кнопки меню.",
            reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
        )
        return EDIT_SERVICE_FIELD

    async def view_orders(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return

        orders = await self._run_core(self.core.get_active_orders)
        if not orders:
            await update.message.reply_text("🛎️ Нет активных заказов")
            return

        text = "🛎️ Активные заказы:\n\n"
        for o in orders:
            order_id, created_at, full_name, room_number, service_name, price, status, quantity = o
            total = price * quantity
            status_icon = "🟡" if status == 'pending' else "🟠"
            status_text = "ожидает" if status == 'pending' else "в процессе"
            text += f"{status_icon} Заказ #{order_id}\n"
            text += f"Гость: {full_name} (Комната {room_number})\n"
            text += f"Услуга: {service_name} - {price} руб. x {quantity} = {total} руб.\n"
            text += f"Время: {created_at.strftime('%d.%m %H:%M')}\n"
            text += f"Статус: {status_text}\n"
            text += f"Завершить: /complete_order {order_id}\n\n"
        await self._send_long_message(update, context, text)

    async def complete_order(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            return ConversationHandler.END

        if context.args and len(context.args) == 1:
            try:
                order_id = int(context.args[0])
                success = await self._run_core(self.core.complete_order, order_id)
                if success:
                    await update.message.reply_text(f"✅ Заказ #{order_id} завершён!")
                else:
                    await update.message.reply_text(f"❌ Заказ #{order_id} не найден или уже завершён.")
            except ValueError:
                await update.message.reply_text("❌ Неверный формат. Используйте: /complete_order номер_заказа")
            except Exception as e:
                logging.error(f"Error in complete_order: {e}")
                await update.message.reply_text("❌ Ошибка при завершении заказа")
        else:
            await update.message.reply_text("❌ Используйте: /complete_order номер_заказа")

    async def calculate_guest_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        context.user_data['calculate_guest_active'] = True

        if not await self._run_core(self.core.check_hotel_active, user_id, 'telegram'):
            await update.message.reply_text("🚫 Бот временно недоступен")
            context.user_data['calculate_guest_active'] = False
            return

        active_guests = await self._run_core(self.core.get_active_guests)
        if not active_guests:
            await update.message.reply_text(
                "👥 Нет активных гостей",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            context.user_data['calculate_guest_active'] = False
            return ConversationHandler.END

        keyboard = []
        for guest in active_guests:
            room_number, guest_name, check_in, full_name = guest
            button_text = f"🏠 {room_number}: {full_name or guest_name}"
            keyboard.append([button_text])
        keyboard.append(['🔙 Назад'])

        context.user_data['active_guests'] = active_guests
        await update.message.reply_text(
            "💰 Выберите гостя для подсчета стоимости услуг:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return CALCULATE_GUEST

    async def calculate_guest_confirm(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_input = update.message.text.strip()
        if not context.user_data.get('calculate_guest_active', False):
            await update.message.reply_text("❌ Сессия подсчета истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_input == '🔙 Назад':
            context.user_data['calculate_guest_active'] = False
            await self.back_to_main(update, context)
            return ConversationHandler.END

        active_guests = context.user_data.get('active_guests', [])
        selected = None
        for guest in active_guests:
            room_number, guest_name, check_in, full_name = guest
            if user_input == f"🏠 {room_number}: {full_name or guest_name}":
                selected = (room_number, full_name or guest_name, check_in)
                break

        if not selected:
            await update.message.reply_text("❌ Пожалуйста, выберите гостя из списка")
            return CALCULATE_GUEST

        room_number, full_name, check_in_date = selected

        # Получаем заказы за текущее проживание
        orders = await self._run_core(
            self.core._execute_query,
            """SELECT s.name, s.price, o.created_at, o.status, o.quantity
               FROM orders o
               JOIN services s ON o.service_id = s.id
               JOIN users u ON o.user_id = u.id
               WHERE u.room_number = %s
               AND o.created_at >= %s
               ORDER BY o.created_at""",
            (room_number, check_in_date), fetch_all=True
        ) or []

        if not orders:
            text = f"💰 Отчет по гостю:\n\n"
            text += f"Гость: {full_name}\n"
            text += f"Комната: {room_number}\n"
            text += f"Дата заезда: {check_in_date.strftime('%d.%m.%Y %H:%M')}\n\n"
            text += "🛎️ Заказы за этот период отсутствуют\n"
            text += "💵 Итоговая стоимость: 0 руб."
        else:
            total_cost = 0
            completed = 0
            pending = 0
            text = f"💰 Отчет по гостю:\n\n"
            text += f"Гость: {full_name}\n"
            text += f"Комната: {room_number}\n"
            text += f"Дата заезда: {check_in_date.strftime('%d.%m.%Y %H:%M')}\n\n"
            text += "🛎️ Заказанные услуги:\n"
            for service_name, price, created_at, status, quantity in orders:
                total = price * quantity
                status_icon = "✅" if status == 'completed' else "⏳"
                text += f"{status_icon} {service_name} - {price} руб. x {quantity} = {total} руб.\n"
                text += f"  Дата и время: {created_at.strftime('%d.%m %H:%M')}\n"
                total_cost += total
                if status == 'completed':
                    completed += 1
                else:
                    pending += 1
            text += f"\n📊 Статистика:\n"
            text += f"• Выполнено заказов: {completed}\n"
            text += f"• Ожидает выполнения: {pending}\n"
            text += f"• Всего заказов: {len(orders)}\n"
            text += f"💵 Итоговая стоимость: {total_cost} руб."

        await update.message.reply_text(
            text,
            reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
        )
        context.user_data['calculate_guest_active'] = False
        return ConversationHandler.END

    async def start_notification(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        user_role = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user_role or user_role[1] not in ['admin', 'developer']:
            await update.message.reply_text("❌ Доступ запрещен")
            return ConversationHandler.END

        context.user_data['notification_active'] = True
        for key in ['notification_type', 'notification_text', 'media_files', 'media_type',
                    'is_scheduled', 'scheduled_at', 'recipient_count']:
            context.user_data.pop(key, None)

        keyboard = [
            ['👥 Всем гостям (когда-либо были)'],
            ['🏨 Только текущим гостям'],
            ['📭 Все, кроме текущих гостей'],
            ['🔙 Назад']
        ]
        await update.message.reply_text(
            "📢 Рассылка уведомлений\n\n"
            "Выберите аудиторию:\n\n"
            "• 👥 Всем гостям - получат все пользователи с ролью 'guest' (когда-либо были в отеле)\n"
            "• 🏨 Только текущим гостям - получат только гости с активным заездом\n"
            "• 📭 Все, кроме текущих гостей - получат гости, которые были, но сейчас не проживают",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return NOTIFICATION_START

    async def handle_notification_audience(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_input = update.message.text
        if not context.user_data.get('notification_active', False):
            await update.message.reply_text(
                "❌ Сессия рассылки уведомлений истекла. Начните заново.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_input == '🔙 Назад':
            context.user_data['notification_active'] = False
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_input == '👥 Всем гостям (когда-либо были)':
            ntype = 'all_guests'
        elif user_input == '🏨 Только текущим гостям':
            ntype = 'current_guests'
        elif user_input == '📭 Все, кроме текущих гостей':
            ntype = 'non_current_guests'
        else:
            await update.message.reply_text("❌ Пожалуйста, выберите аудиторию из списка.")
            return NOTIFICATION_START

        recipients = await self._run_core(self.core.get_all_recipients, ntype)
        recipient_count = len(recipients) if recipients else 0
        context.user_data['notification_type'] = ntype
        context.user_data['recipient_count'] = recipient_count

        if recipient_count == 0:
            await update.message.reply_text(
                "❌ Нет получателей для выбранной аудитории.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
            )
            return NOTIFICATION_START

        keyboard = [['🔙 Назад']]
        await update.message.reply_text(
            f"✅ Аудитория выбрана\n👥 Получателей: {recipient_count} чел.\n\nВведите текст уведомления:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return NOTIFICATION_TEXT

    async def handle_notification_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_input = update.message.text
        if not context.user_data.get('notification_active', False):
            await update.message.reply_text(
                "❌ Сессия рассылки уведомлений истекла. Начните заново.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            await self.back_to_main(update, context)
            return ConversationHandler.END

        if user_input == '🔙 Назад':
            keyboard = [
                ['👥 Всем гостям (когда-либо были)'],
                ['🏨 Только текущим гостям'],
                ['📭 Все, кроме текущих гостей'],
                ['🔙 Назад']
            ]
            await update.message.reply_text(
                "Выберите аудиторию:",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return NOTIFICATION_START

        context.user_data['notification_text'] = user_input
        keyboard = [
            ['📷 Добавить фото'],
            ['⏩ Без медиа'],
            ['🔙 Назад']
        ]
        await update.message.reply_text(
            "🖼️ Добавить медиа к уведомлению?\n\n"
            "• 📷 Добавить фото - можно несколько (до 10)\n"
            "• ⏩ Без медиа - только текст",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return NOTIFICATION_MEDIA

    async def handle_notification_media(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.user_data.get('notification_active', False):
            await update.message.reply_text(
                "❌ Сессия рассылки уведомлений истекла. Начните заново.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            await self.back_to_main(update, context)
            return ConversationHandler.END

        user_input = update.message.text if update.message.text else ""
        if user_input == '🔙 Назад':
            keyboard = [['🔙 Назад']]
            await update.message.reply_text(
                "Введите текст уведомления:",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return NOTIFICATION_TEXT

        if user_input == '📷 Добавить фото':
            context.user_data['media_files'] = []
            await update.message.reply_text(
                "📷 Отправьте фотографии для уведомления. Можно отправить несколько (до 10).\n"
                "После загрузки всех фото нажмите '✅ Готово'.",
                reply_markup=ReplyKeyboardMarkup([['✅ Готово'], ['🔙 Назад']], resize_keyboard=True)
            )
            return NOTIFICATION_MEDIA
        elif user_input == '⏩ Без медиа':
            context.user_data['media_files'] = []
            context.user_data['media_type'] = 'none'
            keyboard = [
                ['⏱️ Отправить сейчас'],
                ['📅 Отложить отправку'],
                ['🔙 Назад']
            ]
            await update.message.reply_text(
                "⏰ Выберите время отправки:",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return NOTIFICATION_SCHEDULE
        elif user_input == '✅ Готово':
            media_files = context.user_data.get('media_files', [])
            if media_files:
                if len(media_files) == 1:
                    context.user_data['media_type'] = 'photo'
                else:
                    context.user_data['media_type'] = 'photos'
            else:
                context.user_data['media_type'] = 'none'

            keyboard = [
                ['⏱️ Отправить сейчас'],
                ['📅 Отложить отправку'],
                ['🔙 Назад']
            ]
            count = len(media_files)
            msg = f"✅ Добавлено фото: {count}\n\n⏰ Выберите время отправки:" if count > 0 else "⏰ Выберите время отправки:"
            await update.message.reply_text(
                msg,
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return NOTIFICATION_SCHEDULE
        elif update.message.photo:
            photo_file = update.message.photo[-1]
            if 'media_files' not in context.user_data:
                context.user_data['media_files'] = []
            if len(context.user_data['media_files']) >= 10:
                await update.message.reply_text(
                    "❌ Достигнут лимит фотографий (10).\nНажмите '✅ Готово' чтобы продолжить.",
                    reply_markup=ReplyKeyboardMarkup([['✅ Готово'], ['🔙 Назад']], resize_keyboard=True)
                )
                return NOTIFICATION_MEDIA
            context.user_data['media_files'].append(photo_file.file_id)
            photo_count = len(context.user_data['media_files'])
            await update.message.reply_text(
                f"📷 Фото добавлено! Всего фото: {photo_count}/10\n\n"
                "Отправьте еще фото или нажмите '✅ Готово' чтобы продолжить.",
                reply_markup=ReplyKeyboardMarkup([['✅ Готово'], ['🔙 Назад']], resize_keyboard=True)
            )
            return NOTIFICATION_MEDIA
        else:
            await update.message.reply_text(
                "❌ Отправьте фото или используйте кнопки",
                reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
            )
            return NOTIFICATION_MEDIA

    async def handle_notification_schedule(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.user_data.get('notification_active', False):
            await update.message.reply_text(
                "❌ Сессия рассылки уведомлений истекла. Начните заново.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            await self.back_to_main(update, context)
            return ConversationHandler.END

        user_input = update.message.text
        if user_input == '🔙 Назад':
            keyboard = [
                ['📷 Добавить фото'],
                ['⏩ Без медиа'],
                ['🔙 Назад']
            ]
            await update.message.reply_text(
                "Хотите добавить медиа?",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return NOTIFICATION_MEDIA
        elif user_input == '⏱️ Отправить сейчас':
            context.user_data['is_scheduled'] = False
            context.user_data['scheduled_at'] = None
            return await self.show_notification_confirmation(update, context)
        elif user_input == '📅 Отложить отправку':
            await update.message.reply_text(
                "📅 Введите дату и время отправки в формате:\n"
                "ДД.ММ.ГГГГ ЧЧ:ММ\n\n"
                "Пример: 25.12.2024 14:30\n\n"
                "Время должно быть в будущем.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
            )
            return NOTIFICATION_SCHEDULE
        else:
            try:
                scheduled_at = datetime.strptime(user_input, '%d.%m.%Y %H:%M')
                if scheduled_at <= datetime.now():
                    await update.message.reply_text(
                        "❌ Время должно быть в будущем!\nВведите дату и время еще раз:",
                        reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                    )
                    return NOTIFICATION_SCHEDULE
                context.user_data['is_scheduled'] = True
                context.user_data['scheduled_at'] = scheduled_at
                return await self.show_notification_confirmation(update, context)
            except ValueError:
                await update.message.reply_text(
                    "❌ Неверный формат времени!\nИспользуйте: ДД.ММ.ГГГГ ЧЧ:ММ\nПример: 25.12.2024 14:30",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Назад']], resize_keyboard=True)
                )
                return NOTIFICATION_SCHEDULE

    async def show_notification_confirmation(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        ntype = context.user_data.get('notification_type')
        text = context.user_data.get('notification_text')
        media_type = context.user_data.get('media_type', 'none')
        media_files = context.user_data.get('media_files', [])
        is_scheduled = context.user_data.get('is_scheduled', False)
        scheduled_at = context.user_data.get('scheduled_at')
        recipient_count = context.user_data.get('recipient_count', 0)

        type_texts = {
            'all_guests': '👥 Всем гостям',
            'current_guests': '🏨 Только текущим гостям',
            'non_current_guests': '📭 Все, кроме текущих гостей'
        }
        type_text = type_texts.get(ntype, 'Неизвестно')

        msg = "📢 Подтверждение рассылки:\n\n"
        msg += f"📋 Аудитория: {type_text}\n"
        msg += f"👥 Получателей: {recipient_count} чел.\n"
        if media_type == 'photo':
            msg += f"📎 Медиа: 📷 1 фото\n"
        elif media_type == 'photos':
            msg += f"📎 Медиа: 📷 {len(media_files)} фото\n"
        if is_scheduled and scheduled_at:
            msg += f"⏰ Отправка: {scheduled_at.strftime('%d.%m.%Y %H:%M')}\n"
        else:
            msg += f"⏰ Отправка: Немедленно\n"
        msg += f"\n📄 Текст уведомления:\n━━━━━━━━━━━━━━━━━━━━\n{text}\n━━━━━━━━━━━━━━━━━━━━\n\n"
        if recipient_count == 0:
            msg += "⚠️ Нет получателей для выбранной аудитории!"

        keyboard = [['✅ Отправить уведомление'], ['🔙 Назад']]
        await update.message.reply_text(
            msg,
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return NOTIFICATION_CONFIRM

    async def handle_notification_confirmation(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.user_data.get('notification_active', False):
            await update.message.reply_text(
                "❌ Сессия рассылки уведомлений истекла. Начните заново.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
            await self.back_to_main(update, context)
            return ConversationHandler.END

        user_input = update.message.text
        user_id = update.effective_user.id

        if user_input == '🔙 Назад':
            keyboard = [
                ['⏱️ Отправить сейчас'],
                ['📅 Отложить отправку'],
                ['🔙 Назад']
            ]
            await update.message.reply_text(
                "Выберите время отправки:",
                reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            )
            return NOTIFICATION_SCHEDULE

        if user_input != '✅ Отправить уведомление':
            await update.message.reply_text("❌ Пожалуйста, подтвердите отправку.")
            return NOTIFICATION_CONFIRM

        ntype = context.user_data.get('notification_type')
        message_text = context.user_data.get('notification_text')
        media_type = context.user_data.get('media_type', 'none')
        media_files = context.user_data.get('media_files', [])
        is_scheduled = context.user_data.get('is_scheduled', False)
        scheduled_at = context.user_data.get('scheduled_at')

        try:
            user_info = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
            if not user_info:
                await update.message.reply_text("❌ Пользователь не найден.")
                return ConversationHandler.END
            user_db_id = user_info[0]

            # Готовим media_file_id и media_urls
            media_file_id = None
            media_urls = None
            if media_files:
                if len(media_files) == 1:
                    media_file_id = media_files[0]
                    media_type = 'photo'
                else:
                    media_file_id = json.dumps(media_files)
                    media_type = 'photos'

                # Получаем URL для каждого файла
                urls = []
                for fid in media_files:
                    file = await context.bot.get_file(fid)
                    if file.file_path.startswith('http'):
                        url = file.file_path
                    else:
                        url = f"https://api.telegram.org/file/bot{self.application.bot.token}/{file.file_path}"
                    urls.append(url)
                media_urls = json.dumps(urls)

            # Сохраняем уведомление
            notification_id = await self._run_core(
                self.core.save_notification,
                user_db_id, ntype, message_text, media_file_id, media_type,
                is_scheduled, scheduled_at, media_urls
            )
            logging.info(
                f"Notification saved with ID {notification_id}, media_urls: {media_urls is not None}, count: {len(media_files)}")
            if not is_scheduled:
                # Отправляем сейчас (для VK пока без фото)
                await self._send_notification_now(
                    self.application.bot,
                    notification_id,
                    ntype,
                    message_text,
                    media_file_id,
                    media_type,
                    user_db_id
                )
            else:
                await update.message.reply_text(
                    f"✅ Уведомление запланировано на {scheduled_at.strftime('%d.%m.%Y %H:%M')}!",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
                )

            # Очищаем данные
            context.user_data['notification_active'] = False
            for key in ['notification_type', 'notification_text', 'media_files',
                        'media_type', 'is_scheduled', 'scheduled_at', 'recipient_count']:
                context.user_data.pop(key, None)

        except Exception as e:
            logging.error(f"Error in notification sending: {e}")
            context.user_data['notification_active'] = False
            await update.message.reply_text(
                "❌ Ошибка при отправке уведомления.",
                reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
            )
        return ConversationHandler.END

    async def _send_notification_now(self, bot, notification_id, notification_type,
                                     message_text, media_file_id, media_type, sent_by_user_db_id):
        """Мгновенная отправка уведомления получателям из всех платформ."""
        recipients = await self._run_core(self.core.get_all_recipients, notification_type)
        total_recipients = len(recipients)

        if total_recipients == 0:
            await self._run_core(self.core.update_notification_status, notification_id, 'failed', 0)
            return

        sender_info = await self._run_core(self.core.get_user_by_db_id, sent_by_user_db_id)
        sender_platform_user_id = None
        sender_platform = None
        if sender_info:
            sender_platform_user_id, sender_platform = sender_info

        if sender_info and sender_platform == 'telegram':
            try:
                tg_count = len([r for r in recipients if r[0] == 'telegram'])
                vk_count = len([r for r in recipients if r[0] == 'vk'])
                await bot.send_message(
                    sender_platform_user_id,
                    f"📤 Начинаю рассылку...\nПолучателей: {total_recipients} чел.\n📱 Telegram: {tg_count}\n📱 VK: {vk_count}"
                )
            except Exception as e:
                logging.error(f"Error sending start message to sender: {e}")

        sent_count = 0
        failed_count = 0
        tg_sent = 0
        vk_sent = 0

        for platform, user_id in recipients:
            try:
                if platform == 'telegram':
                    if media_type == 'photo' and media_file_id:
                        await bot.send_photo(
                            user_id,
                            media_file_id,
                            caption=f"📢 Уведомление от отеля:\n\n{message_text}"
                        )
                    elif media_type == 'photos' and media_file_id:
                        try:
                            file_ids = json.loads(media_file_id)
                        except:
                            file_ids = [media_file_id]
                        media_group = []
                        for i, file_id in enumerate(file_ids):
                            if i == 0:
                                media_group.append(InputMediaPhoto(media=file_id,
                                                                   caption=f"📢 Уведомление от отеля:\n\n{message_text}"))
                            else:
                                media_group.append(InputMediaPhoto(media=file_id))
                        await bot.send_media_group(user_id, media_group)
                    else:
                        await bot.send_message(
                            user_id,
                            f"📢 Уведомление от отеля:\n\n{message_text}"
                        )
                    tg_sent += 1
                elif platform == 'vk':
                    if media_type == 'none' or not media_files:  # нет медиа
                        # Отправляем сразу
                        await self._run_core(
                            self.core.save_cross_message,
                            'telegram',
                            'vk',
                            'notification',
                            user_id,
                            f"📢 Уведомление от отеля:\n\n{message_text}",
                            None,
                            None,
                            None
                        )
                    else:
                        # Для VK с медиа запускаем отложенную отправку
                        asyncio.create_task(
                            self._send_vk_notification_later(
                                notification_id,
                                user_id,
                                message_text,
                                None
                            )
                        )
                    vk_sent += 1
                sent_count += 1
                await asyncio.sleep(0.1)
            except Exception as e:
                logging.error(f"Error sending notification to {platform} user {user_id}: {e}")
                failed_count += 1

        await self._run_core(self.core.update_notification_status, notification_id, 'sent', sent_count)

        if sender_info and sender_platform == 'telegram':
            try:
                await bot.send_message(
                    sender_platform_user_id,
                    f"✅ Рассылка завершена!\n\n📊 Статистика:\n"
                    f"• Всего: {sent_count}\n"
                    f"• Telegram: {tg_sent}\n"
                    f"• VK: {vk_sent}\n"
                    f"• Ошибок: {failed_count}",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
                )
            except Exception as e:
                logging.error(f"Error sending final message to sender: {e}")

    async def check_scheduled_notifications(self):
        """Периодически проверяет и отправляет запланированные уведомления."""
        while True:
            try:
                now = datetime.now()
                notifications = await self._run_core(self.core.get_scheduled_notifications, now)

                for notif in notifications:
                    nid, ntype, msg_text, media_file_id, media_type, sent_by_user_id = notif
                    # Передаем self.application.bot вместо context
                    await self._send_notification_now(
                        self.application.bot,  # передаем bot
                        nid,
                        ntype,
                        msg_text,
                        media_file_id,
                        media_type,
                        sent_by_user_id
                    )

            except Exception as e:
                logging.error(f"Error in scheduled notifications: {e}")

            await asyncio.sleep(60)  # проверяем каждую минуту

    async def show_faq_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Показывает меню часто задаваемых вопросов."""
        keyboard = []
        items = list(FAQ_DATA.items())
        for i in range(0, len(items), 2):
            row = []
            for key, data in items[i:i+2]:
                row.append(InlineKeyboardButton(data["button"], callback_data=f"faq_{key}"))
            keyboard.append(row)
        keyboard.append([InlineKeyboardButton("🔙 Главное меню", callback_data="back_to_main")])

        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.message.reply_text(
            "ℹ️ Информация об отеле\n\nВыберите интересующий раздел:",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )

    async def faq_callback_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Обрабатывает нажатия на кнопки FAQ."""
        query = update.callback_query
        await query.answer()
        data = query.data

        if data == "back_to_main":
            await query.edit_message_reply_markup(reply_markup=None)
            await self.back_to_main(update, context)
            return

        if data.startswith("faq_"):
            key = data[4:]
            faq_item = FAQ_DATA.get(key)
            if not faq_item:
                return

            keyboard = [
                [InlineKeyboardButton("🔙 К списку вопросов", callback_data="back_to_faq")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="back_to_main")]
            ]
            reply_markup = InlineKeyboardMarkup(keyboard)
            await query.edit_message_text(
                faq_item["answer"],
                reply_markup=reply_markup,
            )

        elif data == "back_to_faq":
            keyboard = []
            items = list(FAQ_DATA.items())
            for i in range(0, len(items), 2):
                row = []
                for key, faq in items[i:i+2]:
                    row.append(InlineKeyboardButton(faq["button"], callback_data=f"faq_{key}"))
                keyboard.append(row)
            keyboard.append([InlineKeyboardButton("🔙 Главное меню", callback_data="back_to_main")])
            reply_markup = InlineKeyboardMarkup(keyboard)
            await query.edit_message_text(
                "ℹ️ Информация об отеле\n\nВыберите интересующий раздел:",
                reply_markup=reply_markup,
            )

    # ---------- ФУНКЦИИ ДЛЯ РАЗРАБОТЧИКА ----------
    async def show_general_statistics(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or user[1] != 'developer':
            await update.message.reply_text("❌ Доступ запрещен")
            return

        stats = await self._run_core(self.core.get_general_statistics)
        text = "📈 ОБЩАЯ СТАТИСТИКА СИСТЕМЫ\n\n"
        text += f"🏨 СТАТУС БОТА:\n• {'✅ ВКЛЮЧЕН' if stats['hotel_active'] else '❌ ВЫКЛЮЧЕН'}\n\n"
        text += f"👥 ПОЛЬЗОВАТЕЛИ:\n• Всего: {stats['total_users']}\n• Разработчики: {stats['developers']}\n• Администраторы: {stats['admins']}\n• Гости: {stats['guests']}\n• Активных гостей: {stats['active_guests']}\n\n"
        text += f"🏠 КОМНАТЫ:\n• Всего: {stats['total_rooms']}\n• Занято: {stats['occupied_rooms']}\n• Свободно: {stats['free_rooms']}\n\n"
        text += f"🛎️ УСЛУГИ:\n• Всего: {stats['total_services']}\n• Активных: {stats['active_services']}\n\n"
        text += f"📦 ЗАКАЗЫ:\n• Всего: {stats['total_orders']}\n• Сегодня: {stats['today_orders']}\n• Ожидают: {stats['pending_orders']}\n• Выполнено: {stats['completed_orders']}\n\n"
        text += f"📨 СООБЩЕНИЯ:\n• Всего: {stats['total_messages']}\n• Без ответа: {stats['unanswered_messages']}"
        await self._send_long_message(update, context, text)

    async def manage_users(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        context.user_data.pop('users_list', None)
        context.user_data.pop('selected_user', None)
        keyboard = [['👥 Список пользователей'], ['🔙 Главное меню']]
        await update.message.reply_text(
            "👥 Управление пользователями\n\nВыберите действие:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return MANAGE_USERS

    async def start_manage_users(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or user[1] != 'developer':
            await update.message.reply_text("❌ Доступ запрещен")
            return ConversationHandler.END
        context.user_data['manage_users_active'] = True
        return await self.manage_users(update, context)

    async def show_users_list(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.user_data.get('manage_users_active', False):
            await update.message.reply_text("❌ Сессия управления пользователями истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        users = await self._run_core(self.core.get_admins_and_developers)
        if not users:
            await update.message.reply_text("❌ Пользователи не найдены")
            return MANAGE_USERS

        text = "👥 Список пользователей:\n\n"
        keyboard = []
        for i, (tg_id, full_name, role, room_number, created_at) in enumerate(users[:50], 1):
            role_emoji = "👑" if role == 'developer' else "👨‍💼" if role == 'admin' else "👤"
            room_info = f" (Комната: {room_number})" if room_number else ""
            text += f"{i}. {role_emoji} {full_name}\n   ID: {tg_id} | Роль: {role}{room_info}\n   Зарегистрирован: {created_at.strftime('%d.%m.%Y')}\n\n"
            keyboard.append([f"👤 {full_name} ({role})"])
        keyboard.append(['🔙 Назад'])
        context.user_data['users_list'] = users
        await self._send_long_message(update, context, text)
        await update.message.reply_text(
            "Выберите пользователя для управления:",
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return SELECT_USER

    async def select_user(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.user_data.get('manage_users_active', False):
            await update.message.reply_text("❌ Сессия управления пользователями истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        user_input = update.message.text
        if user_input == '🔙 Назад':
            await self.manage_users(update, context)
            return MANAGE_USERS

        users_list = context.user_data.get('users_list', [])
        selected = None
        for user in users_list:
            tg_id, full_name, role, room_number, created_at = user
            if user_input == f"👤 {full_name} ({role})":
                selected = user
                break

        if not selected:
            await update.message.reply_text("❌ Пользователь не найден")
            return SELECT_USER

        tg_id, full_name, role, room_number, created_at = selected
        context.user_data['selected_user'] = selected

        role_emoji = "👑" if role == 'developer' else "👨‍💼" if role == 'admin' else "👤"
        room_info = f"\n🏠 Комната: {room_number}" if room_number else ""
        keyboard = []
        if role == 'guest':
            keyboard.append(['👨‍💼 Сделать администратором'])
        elif role == 'admin':
            keyboard.append(['👤 Сделать гостем'])
        keyboard.append(['🔙 Назад'])

        text = f"👤 Информация о пользователе:\n\nИмя: {full_name}\nTelegram ID: {tg_id}\nРоль: {role_emoji} {role}{room_info}\nДата регистрации: {created_at.strftime('%d.%m.%Y %H:%M')}"
        await update.message.reply_text(
            text,
            reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        )
        return CHANGE_ROLE

    async def change_user_role(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.user_data.get('manage_users_active', False):
            await update.message.reply_text("❌ Сессия управления пользователями истекла. Начните заново.")
            await self.back_to_main(update, context)
            return ConversationHandler.END

        user_input = update.message.text
        selected = context.user_data.get('selected_user')
        if not selected:
            await update.message.reply_text("❌ Ошибка: пользователь не выбран")
            return MANAGE_USERS

        if user_input == '🔙 Назад':
            await self.show_users_list(update, context)
            return SELECT_USER

        tg_id, full_name, current_role, room_number, created_at = selected
        new_role = None
        if user_input == '👨‍💼 Сделать администратором' and current_role == 'guest':
            new_role = 'admin'
        elif user_input == '👤 Сделать гостем' and current_role == 'admin':
            new_role = 'guest'

        if new_role:
            try:
                await self._run_core(self.core.change_user_role, tg_id, 'telegram', new_role)
                role_text = "администратором" if new_role == 'admin' else "гостем"
                await update.message.reply_text(
                    f"✅ Пользователь {full_name} стал {role_text}!",
                    reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
                )
                try:
                    await context.bot.send_message(
                        chat_id=tg_id,
                        text=f"🔔 Ваша роль в системе отеля изменена!\n\nТеперь вы стали: {new_role}\n\nПерезапустите бота командой /start для обновления меню."
                    )
                except Exception as e:
                    logging.error(f"Error notifying user about role change: {e}")
                context.user_data['manage_users_active'] = False
                return ConversationHandler.END
            except Exception as e:
                logging.error(f"Error changing user role: {e}")
                await update.message.reply_text("❌ Ошибка при изменении роли")
                return CHANGE_ROLE

        await update.message.reply_text("❌ Неизвестное действие")
        return CHANGE_ROLE

    async def show_hotel_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        try:
            hotel_active = await self._run_core(
                self.core._execute_query,
                "SELECT is_active FROM hotel_settings WHERE id = 1", fetch_one=True
            )
            hotel_active = hotel_active[0] if hotel_active else True
            active_guests = await self._run_core(self.core.get_active_guests_count)
            total_rooms = await self._run_core(self.core.get_total_rooms)
            today_orders = await self._run_core(self.core.get_today_orders)
            pending_orders = await self._run_core(self.core.get_pending_orders)
            unread_messages = await self._run_core(self.core.get_unread_messages_count)

            status_text = "✅ ВКЛЮЧЕН" if hotel_active else "❌ ВЫКЛЮЧЕН"
            status_emoji = "🟢" if hotel_active else "🔴"
            text = f"{status_emoji} СТАТУС БОТА: {status_text}\n\n"
            text += f"📊 Статистика отеля:\n"
            text += f"• Занято комнат: {active_guests}/{total_rooms}\n"
            text += f"• Заказов сегодня: {today_orders}\n"
            text += f"• Ожидают обработки: {pending_orders}\n"
            text += f"• Непрочитанных сообщений: {unread_messages}\n"
            if not hotel_active:
                text += f"\n⚠️ ВНИМАНИЕ: Бот временно недоступен для гостей и администраторов"
            await update.message.reply_text(text)
        except Exception as e:
            logging.error(f"Error in show_hotel_status: {e}")
            await update.message.reply_text("❌ Ошибка при получении статуса отеля")

    async def toggle_hotel(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or user[1] != 'developer':
            await update.message.reply_text("❌ Доступ запрещен. Только разработчик может изменять статус отеля.")
            return
        try:
            current = await self._run_core(
                self.core._execute_query,
                "SELECT is_active FROM hotel_settings WHERE id = 1", fetch_one=True
            )
            new_status = not current[0]
            await self._run_core(
                self.core._execute_query,
                "UPDATE hotel_settings SET is_active = %s WHERE id = 1", (new_status,)
            )
            status_text = "включен" if new_status else "выключен"
            await update.message.reply_text(f"✅ Бот {status_text}")
        except Exception as e:
            logging.error(f"Error in toggle_hotel: {e}")
            await update.message.reply_text("❌ Ошибка при изменении статуса отеля")

    async def check_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        try:
            user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
            if user:
                role, room_number = user[1], user[3]
                await update.message.reply_text(f"Ваш статус: {role}, Комната: {room_number or 'нет'}")
            else:
                await update.message.reply_text("Вы не зарегистрированы в системе")
            # Активные check-in
            active = await self._run_core(
                self.core._execute_query,
                "SELECT room_number FROM pending_checkins WHERE expires_at > %s",
                (datetime.now(),), fetch_all=True
            )
            if active:
                rooms = ", ".join([r[0] for r in active])
                await update.message.reply_text(f"Активные check-in: {rooms}")
            else:
                await update.message.reply_text("Нет активных check-in")
        except Exception as e:
            logging.error(f"Error in check_status: {e}")
            await update.message.reply_text("❌ Ошибка при проверке статуса")

    async def want_admin_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        full_name = update.effective_user.full_name

        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user:
            user_db_id = await self._run_core(self.core.create_user, user_id, full_name, 'telegram')
            role = 'guest'
            room_number = None
        else:
            user_db_id, role, full_name, room_number = user

        if role == 'admin':
            await update.message.reply_text("✅ Вы уже администратор!")
            return
        if role == 'developer':
            await update.message.reply_text("❌ Вы разработчик, вам не нужно подавать заявку.")
            return

        # Проверяем, нет ли уже активной заявки
        pending = await self._run_core(
            self.core._execute_query,
            "SELECT admin_request FROM users WHERE id = %s",
            (user_db_id,), fetch_one=True
        )
        if pending and pending[0]:
            await update.message.reply_text("⏳ Ваша заявка уже рассматривается.")
            return

        # Устанавливаем флаг pending
        await self._run_core(
            self.core._execute_query,
            "UPDATE users SET admin_request = TRUE WHERE id = %s",
            (user_db_id,)
        )

        dev_ids = await self._run_core(self.core.get_developer_telegram_ids)
        if not dev_ids:
            # Если нет разработчиков – сбрасываем флаг
            await self._run_core(
                self.core._execute_query,
                "UPDATE users SET admin_request = FALSE WHERE id = %s",
                (user_db_id,)
            )
            await update.message.reply_text("❌ Нет доступных разработчиков для обработки заявки.")
            return

        text = (f"👤 Запрос на назначение администратором:\n"
                f"Имя: {full_name}\n"
                f"Telegram ID: {user_id}\n"
                )

        keyboard = [
            [
                InlineKeyboardButton("✅ Подтвердить", callback_data=f"appadmin_{user_db_id}"),
                InlineKeyboardButton("❌ Отклонить", callback_data=f"rejadmin_{user_db_id}")
            ]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)

        for dev_id in dev_ids:
            try:
                await context.bot.send_message(
                    chat_id=dev_id,
                    text=text,
                    reply_markup=reply_markup
                )
            except Exception as e:
                logging.error(f"Не удалось уведомить разработчика {dev_id}: {e}")

    async def handle_admin_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()

        dev_id = update.effective_user.id
        dev = await self._run_core(self.core.get_user_by_platform_id, dev_id, 'telegram')
        if not dev or dev[1] != 'developer':
            await query.edit_message_text("❌ Эта функция доступна только разработчику.")
            return

        action, user_db_id_str = query.data.split('_')
        user_db_id = int(user_db_id_str)

        # Проверяем, есть ли активная заявка
        pending = await self._run_core(
            self.core._execute_query,
            "SELECT admin_request FROM users WHERE id = %s",
            (user_db_id,), fetch_one=True
        )
        if not pending or not pending[0]:
            await query.edit_message_text("⚠️ Заявка уже обработана другим разработчиком.")
            return

        user_info = await self._run_core(self.core.get_user_by_db_id, user_db_id)
        if not user_info:
            await query.edit_message_text("❌ Пользователь не найден.")
            # Сбрасываем флаг на всякий случай
            await self._run_core(
                self.core._execute_query,
                "UPDATE users SET admin_request = FALSE WHERE id = %s",
                (user_db_id,)
            )
            return
        platform_user_id, platform = user_info

        if action == 'appadmin':
            # Меняем роль
            await self._run_core(self.core.change_user_role, platform_user_id, platform, 'admin')
            # Уведомляем пользователя (только Telegram)
            if platform == 'telegram':
                try:
                    await context.bot.send_message(
                        chat_id=platform_user_id,
                        text="🎉 Поздравляем! Ваша заявка на роль администратора одобрена.\n"
                             "Перезапустите бота командой /start для обновления меню."
                    )
                except Exception as e:
                    logging.error(f"Не удалось уведомить нового админа {platform_user_id}: {e}")
            await query.edit_message_text("✅ Заявка одобрена. Пользователь уведомлён.")
        else:  # rejadmin
            await query.edit_message_text("❌ Заявка отклонена.")

        # В любом случае сбрасываем флаг pending
        await self._run_core(
            self.core._execute_query,
            "UPDATE users SET admin_request = FALSE WHERE id = %s",
            (user_db_id,)
        )


    # ---------- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ----------
    async def cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        context.user_data.clear()
        self._reset_all_flags(context)
        try:
            user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
            if user:
                role, room_number = user[1], user[3]
                await self.show_main_menu(update, context, role, room_number)
            else:
                await update.message.reply_text(
                    "Действие отменено. Начните с команды /start",
                    reply_markup=ReplyKeyboardMarkup([['/start']], resize_keyboard=True)
                )
        except Exception as e:
            logging.error(f"Error in cancel: {e}")
            await update.message.reply_text("Действие отменено")
        return ConversationHandler.END

    async def back_to_main(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        context.user_data.clear()
        self._reset_all_flags(context)
        try:
            user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')

            if not user:
                await update.effective_message.reply_text(
                    "Пожалуйста, начните с команды /start",
                    reply_markup=ReplyKeyboardRemove()
                )
                return

            user_db_id, role, full_name, room_number = user
            if role in ('admin', 'developer'):
                await self.show_main_menu(update, context, role, room_number)
                return

            has_active_stay = False
            if room_number:
                room_info = await self._run_core(self.core.get_room_info, room_number)
                if room_info and room_info[1]:
                    has_active_stay = True

            if not has_active_stay:
                await update.effective_message.reply_text(
                    "У вас нет активного заезда. Для продолжения необходимо заселиться.\n"
                    "Пожалуйста, начните с команды /start",
                    reply_markup=ReplyKeyboardRemove()
                )
                return
            else:
                await self.show_main_menu(update, context, role, room_number)

        except Exception as e:
            logging.error(f"Error in back_to_main: {e}")
            await update.effective_message.reply_text(
                "❌ Ошибка",
                reply_markup=ReplyKeyboardMarkup([['/start']], resize_keyboard=True)
            )

    async def info_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or not user[3]:
            await update.message.reply_text("❌ У вас нет активного заезда.")
            return
        room_number = user[3]
        room_info = await self._run_core(self.core.get_room_info, room_number)
        if not room_info or not room_info[1]:
            await update.message.reply_text("❌ У вас нет активного заезда.")
            return

        text = (
            "📄 Юридическая информация\n\n"
            f"📜 Политика конфиденциальности: {PRIVACY_POLICY_URL}\n"
            f"📜 Согласие на обработку персональных данных: {DATA_CONSENT_URL}\n\n"
            "Для скачивания нажмите на ссылку выше."
        )
        await update.message.reply_text(text)

    def _split_long_message(self, text: str, max_length: int = 4096) -> list:
        if len(text) <= max_length:
            return [text]
        parts = []
        while text:
            if len(text) <= max_length:
                parts.append(text)
                break
            split_index = text.rfind('\n', 0, max_length)
            if split_index == -1:
                split_index = text.rfind(' ', 0, max_length)
            if split_index == -1:
                split_index = max_length
            parts.append(text[:split_index])
            text = text[split_index:].lstrip()
        return parts

    async def _send_long_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, max_length: int = 4096):
        parts = self._split_long_message(text, max_length)
        for i, part in enumerate(parts):
            if i == 0:
                await update.message.reply_text(part)
            else:
                await context.bot.send_message(chat_id=update.effective_chat.id, text=part)
            await asyncio.sleep(0.1)

    def _reset_all_flags(self, context: ContextTypes.DEFAULT_TYPE):
        flags = [
            'service_order_active', 'wakeup_order_active', 'calculate_guest_active',
            'manage_users_active', 'system_settings_active', 'add_service_active',
            'edit_service_active', 'toggle_service_active', 'delete_service_active',
            'manage_services_active', 'managing_photos', 'notification_active'
        ]
        for flag in flags:
            context.user_data[flag] = False

    async def unknown_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text(
            "❌ Неизвестная команда. Пожалуйста, используйте кнопки меню или команды.",
            reply_markup=ReplyKeyboardMarkup([['🔙 Главное меню']], resize_keyboard=True)
        )
        await self.back_to_main(update, context)

    async def force_manage_users(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        user = await self._run_core(self.core.get_user_by_platform_id, user_id, 'telegram')
        if not user or user[1] != 'developer':
            await update.message.reply_text("❌ Доступ запрещен")
            return
        context.user_data.clear()
        return await self.manage_users(update, context)

    async def reset_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        context.user_data.clear()
        self._reset_all_flags(context)
        await update.message.reply_text(
            "🔄 Состояние полностью сброшено!\n\nВсе временные данные и состояния разговора очищены.\nИспользуйте /start для перезапуска бота.",
            reply_markup=ReplyKeyboardRemove()
        )
        return ConversationHandler.END

    async def _send_vk_notification_later(self, notification_id: int, target_user_id: int, message_text: str,
                                          room_number: str = None):
        """Отправить уведомление в VK после загрузки фото (максимум 120 сек ожидания)."""
        logging.info(f"Starting delayed VK notification for notification {notification_id}, user {target_user_id}")
        for attempt in range(120):  # 120 секунд = 2 минуты
            await asyncio.sleep(1)
            row = await self._run_core(
                self.core._execute_query,
                "SELECT vk_attachments FROM notifications WHERE id = %s",
                (notification_id,), fetch_one=True
            )
            if row and row[0]:
                attachments = row[0]
                logging.info(
                    f"VK attachments ready after {attempt + 1} sec for notification {notification_id}: {attachments[:100]}")
                await self._run_core(
                    self.core.save_cross_message,
                    'telegram',
                    'vk',
                    'notification',
                    target_user_id,
                    f"📢 Уведомление от отеля:\n\n{message_text}",
                    room_number,
                    None,
                    attachments
                )
                return
        # Если за 120 секунд фото не загрузились – отправляем без фото
        logging.warning(
            f"VK attachments not ready after 120 sec for notification {notification_id}, sending without photo")
        await self._run_core(
            self.core.save_cross_message,
            'telegram',
            'vk',
            'notification',
            target_user_id,
            f"📢 Уведомление от отеля:\n\n{message_text}",
            room_number,
            None,
            None
        )

    def setup_handlers(self):
        """Регистрация всех обработчиков команд и сообщений."""
        # Обработчик старта и регистрации
        start_conv = ConversationHandler(
            entry_points=[CommandHandler('start', self.start)],
            states={
                REGISTER_ROOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_room_number)],
            },
            fallbacks=[CommandHandler('cancel', self.cancel)]
        )
        self.application.add_handler(start_conv)

        # Обработчик управления пользователями (для разработчика)
        manage_users_conv = ConversationHandler(
            entry_points=[MessageHandler(filters.Regex('^👥 Управление пользователями$'), self.start_manage_users)],
            states={
                MANAGE_USERS: [
                    MessageHandler(filters.Regex('^👥 Список пользователей$'), self.show_users_list),
                    MessageHandler(filters.Regex('^🔙 Главное меню$'), self.cancel)
                ],
                SELECT_USER: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.select_user)
                ],
                CHANGE_ROLE: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.change_user_role)
                ]
            },
            fallbacks=[CommandHandler('cancel', self.cancel)]
        )
        self.application.add_handler(manage_users_conv)

        # Обработчик заказа услуг
        service_conv = ConversationHandler(
            entry_points=[MessageHandler(filters.Regex('^🛎️ Заказать услугу$'), self.order_service)],
            states={
                SERVICE_DETAILS: [MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_service_selection)],
                SERVICE_QUANTITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_service_quantity)],
                CONFIRM_ORDER: [MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_service_confirmation)]
            },
            fallbacks=[CommandHandler('cancel', self.cancel)]
        )
        self.application.add_handler(service_conv)

        # Обработчик пробудки
        wakeup_conv = ConversationHandler(
            entry_points=[MessageHandler(filters.Regex('^⏰ Заказать пробудку$'), self.order_wake_up)],
            states={
                WAKE_UP_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_wake_up_time)],
                CONFIRM_ORDER: [MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_wake_up_confirmation)]
            },
            fallbacks=[CommandHandler('cancel', self.cancel)]
        )
        self.application.add_handler(wakeup_conv)

        # Обработчик связи с администратором
        admin_contact_conv = ConversationHandler(
            entry_points=[MessageHandler(filters.Regex('^📞 Связаться с администратором$'), self.contact_admin)],
            states={
                MESSAGE_TO_ADMIN: [MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_admin_message)],
                CONFIRM_ADMIN_MESSAGE: [CallbackQueryHandler(self.confirm_admin_message_callback,
                                                             pattern="^(confirm_admin_msg|cancel_admin_msg)$")]
            },
            fallbacks=[CommandHandler('cancel', self.cancel)],
            per_message = True
        )
        self.application.add_handler(admin_contact_conv)

        # Обработчик управления услугами
        manage_services_conv = ConversationHandler(
            entry_points=[MessageHandler(filters.Regex('^📝 Управление услугами$'), self.manage_services)],
            states={
                MANAGE_SERVICES: [
                    MessageHandler(filters.Regex('^➕ Добавить услугу$'), self.add_service_start),
                    MessageHandler(filters.Regex('^✏️ Редактировать услугу$'), self.edit_service_start),
                    MessageHandler(filters.Regex('^🔄 Включить/выключить услугу$'), self.toggle_service_start),
                    MessageHandler(filters.Regex('^🗑️ Удалить услугу$'), self.delete_service_start),
                    MessageHandler(filters.Regex('^🔙 Главное меню$'), self.back_to_main)
                ],
                ADD_SERVICE: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.add_service_process)
                ],
                ADD_SERVICE_PHOTO: [
                    MessageHandler(filters.TEXT | filters.PHOTO, self.add_service_photo)
                ],
                TOGGLE_SERVICE: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.toggle_service_confirm)
                ],
                DELETE_SERVICE: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.delete_service_confirm),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_service_deletion_choice)
                ],
                EDIT_SERVICE_SELECT: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.edit_service_select)
                ],
                EDIT_SERVICE_FIELD: [
                    MessageHandler(filters.TEXT | filters.PHOTO, self.edit_service_field)
                ],
                EDIT_SERVICE_SAVE: [
                    MessageHandler(filters.TEXT, self.edit_service_save)
                ]
            },
            fallbacks=[CommandHandler('cancel', self.cancel)]
        )
        self.application.add_handler(manage_services_conv)

        # Обработчик подсчета стоимости услуг
        calculate_guest_conv = ConversationHandler(
            entry_points=[MessageHandler(filters.Regex('^💰 Посчитать пользователя$'), self.calculate_guest_start)],
            states={
                CALCULATE_GUEST: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.calculate_guest_confirm)
                ]
            },
            fallbacks=[CommandHandler('cancel', self.cancel)]
        )
        self.application.add_handler(calculate_guest_conv)

        # Обработчик рассылки уведомлений
        notification_conv = ConversationHandler(
            entry_points=[MessageHandler(filters.Regex('^📢 Рассылка уведомлений$'), self.start_notification)],
            states={
                NOTIFICATION_START: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_notification_audience)
                ],
                NOTIFICATION_TEXT: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_notification_text)
                ],
                NOTIFICATION_MEDIA: [
                    MessageHandler(filters.TEXT | filters.PHOTO, self.handle_notification_media)
                ],
                NOTIFICATION_SCHEDULE: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_notification_schedule)
                ],
                NOTIFICATION_CONFIRM: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_notification_confirmation)
                ]
            },
            fallbacks=[CommandHandler('cancel', self.cancel)]
        )
        self.application.add_handler(notification_conv)

        # Команды
        self.application.add_handler(CommandHandler('reset', self.reset_command))
        self.application.add_handler(CommandHandler('cancel', self.cancel))
        self.application.add_handler(CommandHandler('status', self.check_status))
        self.application.add_handler(CommandHandler('complete_order', self.complete_order))
        self.application.add_handler(CommandHandler('answer', self.answer_message))
        self.application.add_handler(CommandHandler('checkin', self.start_checkin))
        self.application.add_handler(CommandHandler('checkout', self.checkout))
        self.application.add_handler(CommandHandler('wantadmin', self.want_admin_command))
        self.application.add_handler(CommandHandler('info', self.info_command))
        # Обработчики для гостей
        self.application.add_handler(MessageHandler(filters.Regex('^ℹ️ Информация$'), self.show_hotel_info))

        # Обработчики для администратора
        self.application.add_handler(MessageHandler(filters.Regex('^🛎️ Заказы от пользователей$'), self.view_orders))
        self.application.add_handler(MessageHandler(filters.Regex('^📊 Статистика$'), self.show_statistics))
        self.application.add_handler(MessageHandler(filters.Regex('^✉️ Сообщения от гостей$'), self.show_messages))
        self.application.add_handler(MessageHandler(filters.Regex('^👥 Активные гости$'), self.show_guests))
        self.application.add_handler(MessageHandler(filters.Regex('^🔑 Начать check-in$'), self.start_checkin_button))
        self.application.add_handler(MessageHandler(filters.Regex('^🚪 Check-out$'), self.checkout_button))

        # Обработчики для разработчика
        self.application.add_handler(MessageHandler(filters.Regex('^⚙️ Включить/выключить бота$'), self.toggle_hotel))
        self.application.add_handler(MessageHandler(filters.Regex('^🏨 Статус бота'), self.show_hotel_status))
        self.application.add_handler(
            MessageHandler(filters.Regex('^📈 Общая статистика$'), self.show_general_statistics))
        self.application.add_handler(CallbackQueryHandler(self.handle_admin_callback, pattern="^(appadmin|rejadmin)_"))
        self.application.add_handler(CallbackQueryHandler(self.faq_callback_handler, pattern="^(faq_|back_to_faq|back_to_main)"))

        # Обработчик возврата в главное меню
        self.application.add_handler(MessageHandler(filters.Regex('^🔙 Главное меню$'), self.back_to_main))

        # Обработчик неизвестных сообщений
        self.application.add_handler(MessageHandler(filters.ALL, self.unknown_message))

    # ---------- ЗАПУСК ----------
    async def run(self):
        await self.application.initialize()
        await self.application.start()
        await self.application.updater.start_polling()

        # Запускаем фоновую задачу для проверки уведомлений
        asyncio.create_task(self.check_vk_notifications())
        asyncio.create_task(self.check_scheduled_notifications())
        logging.info("Telegram bot started with notification checker")
        while True:
            await asyncio.sleep(3600)

    async def stop(self):
        await self.application.updater.stop()
        await self.application.stop()
        await self.application.shutdown()