import mysql.connector
from datetime import datetime, timedelta
from typing import Optional, Tuple, List, Any
import logging

class HotelBotCore:
    def __init__(self, db_config: dict):
        self.db_config = db_config

    # ---------- Базовые методы работы с БД ----------
    def _execute_query(self, query: str, params: tuple = None,
                       fetch_one: bool = False, fetch_all: bool = False) -> Any:
        """Выполнить SQL-запрос с автоматическим подключением и закрытием."""
        conn = mysql.connector.connect(**self.db_config)
        cursor = conn.cursor()
        try:
            cursor.execute(query, params or ())
            if fetch_one:
                result = cursor.fetchone()
            elif fetch_all:
                result = cursor.fetchall()
            else:
                conn.commit()
                result = cursor.rowcount
            return result
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            cursor.close()
            conn.close()

    def _insert_and_get_id(self, query: str, params: tuple = None) -> int:
        """Вставить запись и вернуть её ID (одно соединение)."""
        conn = mysql.connector.connect(**self.db_config)
        cursor = conn.cursor()
        try:
            cursor.execute(query, params or ())
            conn.commit()
            return cursor.lastrowid
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            cursor.close()
            conn.close()

    # ---------- Проверка статуса отеля ----------
    def check_hotel_active(self, user_id: int, platform: str) -> bool:
        """Проверить статус отеля (для разработчика всегда True)."""
        user_role = self._execute_query(
            "SELECT role FROM users WHERE platform_user_id = %s AND platform = %s",
            (user_id, platform), fetch_one=True
        )
        if user_role and user_role[0] == 'developer':
            return True
        result = self._execute_query(
            "SELECT is_active FROM hotel_settings WHERE id = 1", fetch_one=True
        )
        return result[0] if result else True

    def cleanup_expired_checkins(self):
        """Удалить просроченные pending_checkins."""
        self._execute_query(
            "DELETE FROM pending_checkins WHERE expires_at <= %s",
            (datetime.now(),)
        )

    # ---------- Работа с пользователями ----------
    def get_user_by_platform_id(self, platform_user_id: int, platform: str) -> Optional[Tuple]:
        """Получить данные пользователя по ID платформы.
        Возвращает (id, role, full_name, room_number) или None."""
        return self._execute_query(
            "SELECT id, role, full_name, room_number FROM users "
            "WHERE platform_user_id = %s AND platform = %s",
            (platform_user_id, platform), fetch_one=True
        )

    def get_user_by_db_id(self, user_db_id: int) -> Optional[Tuple]:
        """Получить platform_user_id и platform пользователя по его ID в БД."""
        return self._execute_query(
            "SELECT platform_user_id, platform FROM users WHERE id = %s",
            (user_db_id,), fetch_one=True
        )

    def create_user(self, platform_user_id: int, full_name: str, platform: str) -> int:
        """Создать нового пользователя (гостя). Возвращает его ID."""
        query = "INSERT INTO users (platform_user_id, platform, role, full_name) VALUES (%s, %s, 'guest', %s)"
        return self._insert_and_get_id(query, (platform_user_id, platform, full_name))

    def update_user_room(self, user_db_id: int, room_number: str):
        """Привязать пользователя к комнате."""
        self._execute_query(
            "UPDATE users SET room_number = %s WHERE id = %s",
            (room_number, user_db_id)
        )

    def get_all_users(self) -> List[Tuple]:
        """Получить всех пользователей (для разработчика)."""
        return self._execute_query(
            """SELECT platform_user_id, full_name, role, room_number, created_at
               FROM users ORDER BY created_at DESC""",
            fetch_all=True
        ) or []

    def get_admins_and_developers(self) -> List[Tuple]:
        """Получить список всех администраторов и разработчиков.
        Возвращает (platform_user_id, full_name, role, room_number, created_at)."""
        return self._execute_query(
            """SELECT platform_user_id, full_name, role, room_number, created_at
               FROM users
               WHERE role IN ('admin', 'developer')
               ORDER BY created_at DESC""",
            fetch_all=True
        ) or []

    def change_user_role(self, platform_user_id: int, platform: str, new_role: str):
        """Изменить роль пользователя."""
        self._execute_query(
            "UPDATE users SET role = %s WHERE platform_user_id = %s AND platform = %s",
            (new_role, platform_user_id, platform)
        )

    # ---------- Комнаты и check-in ----------
    def get_room_info(self, room_number: str) -> Optional[Tuple]:
        """Получить информацию о комнате: (id, is_occupied, guest_name, check_in_date, current_stay_id)."""
        return self._execute_query(
            "SELECT id, is_occupied, guest_name, check_in_date, current_stay_id FROM rooms WHERE room_number = %s",
            (room_number,), fetch_one=True
        )

    def check_room_available(self, room_number: str) -> Tuple[bool, str]:
        """Проверить, можно ли заселиться в комнату."""
        room = self.get_room_info(room_number)
        if not room:
            return False, "❌ Комната не найдена"
        if room[1]:
            return False, "❌ Комната уже занята"
        pending = self._execute_query(
            "SELECT id FROM pending_checkins WHERE room_number = %s AND expires_at > %s",
            (room_number, datetime.now()), fetch_one=True
        )
        if not pending:
            return False, "❌ Для этой комнаты нет активного check-in. Обратитесь к администратору."
        return True, "OK"

    def perform_checkin(self, platform_user_id: int, full_name: str,
                        room_number: str, platform: str) -> Tuple[int, int]:
        """Выполнить check-in: создать/обновить пользователя, запись в guest_stays,
        обновить комнату, удалить pending. Возвращает (user_db_id, stay_id)."""
        user = self.get_user_by_platform_id(platform_user_id, platform)
        if user:
            user_db_id = user[0]
            self.update_user_room(user_db_id, room_number)
        else:
            user_db_id = self.create_user(platform_user_id, full_name, platform)
            self.update_user_room(user_db_id, room_number)

        stay_id = self._insert_and_get_id(
            "INSERT INTO guest_stays (user_id, room_number, check_in_date, stay_status) VALUES (%s, %s, NOW(), 'active')",
            (user_db_id, room_number)
        )

        self._execute_query(
            "UPDATE rooms SET is_occupied = TRUE, guest_name = %s, check_in_date = NOW(), current_stay_id = %s "
            "WHERE room_number = %s",
            (full_name, stay_id, room_number)
        )
        self._execute_query("DELETE FROM pending_checkins WHERE room_number = %s", (room_number,))

        return user_db_id, stay_id

    def create_pending_checkin(self, room_number: str, admin_db_id: int, expires_minutes: int = 5):
        """Создать запись ожидания check-in."""
        expires_at = datetime.now() + timedelta(minutes=expires_minutes)
        self._execute_query(
            "DELETE FROM pending_checkins WHERE room_number = %s",
            (room_number,)
        )
        self._execute_query(
            "INSERT INTO pending_checkins (room_number, admin_id, expires_at) VALUES (%s, %s, %s)",
            (room_number, admin_db_id, expires_at)
        )

    def delete_pending_checkin(self, room_number: str):
        """Удалить ожидание check-in."""
        self._execute_query("DELETE FROM pending_checkins WHERE room_number = %s", (room_number,))

    def checkout_room(self, room_number: str) -> Optional[int]:
        """Освободить комнату, вернуть platform_user_id гостя (если есть)."""
        guest_info = self._execute_query(
            """SELECT u.platform_user_id, u.platform, u.full_name, r.guest_name, u.id, r.current_stay_id
               FROM rooms r
               LEFT JOIN users u ON r.room_number = u.room_number
               WHERE r.room_number = %s AND r.is_occupied = TRUE""",
            (room_number,), fetch_one=True
        )
        if not guest_info:
            return None

        platform_user_id, platform, guest_full_name, guest_name_in_room, user_db_id, current_stay_id = guest_info

        if current_stay_id:
            stay_stats = self._execute_query(
                """SELECT COUNT(*), SUM(s.price * o.quantity)
                   FROM orders o
                   JOIN services s ON o.service_id = s.id
                   WHERE o.stay_id = %s AND o.status = 'completed'""",
                (current_stay_id,), fetch_one=True
            )
            total_services = stay_stats[0] if stay_stats and stay_stats[0] else 0
            total_spent = stay_stats[1] if stay_stats and stay_stats[1] else 0.00

            self._execute_query(
                """UPDATE guest_stays
                   SET check_out_date = NOW(), stay_status = 'completed',
                       total_services_ordered = %s, total_spent = %s
                   WHERE id = %s""",
                (total_services, total_spent, current_stay_id)
            )
        elif user_db_id:
            stay_info = self._execute_query(
                "SELECT id FROM guest_stays WHERE user_id = %s AND room_number = %s AND stay_status = 'active' ORDER BY check_in_date DESC LIMIT 1",
                (user_db_id, room_number), fetch_one=True
            )
            if stay_info:
                stay_id = stay_info[0]
                stay_stats = self._execute_query(
                    """SELECT COUNT(*), SUM(s.price * o.quantity)
                       FROM orders o
                       JOIN services s ON o.service_id = s.id
                       WHERE o.stay_id = %s AND o.status = 'completed'""",
                    (stay_id,), fetch_one=True
                )
                total_services = stay_stats[0] if stay_stats and stay_stats[0] else 0
                total_spent = stay_stats[1] if stay_stats and stay_stats[1] else 0.00
                self._execute_query(
                    """UPDATE guest_stays
                       SET check_out_date = NOW(), stay_status = 'completed',
                           total_services_ordered = %s, total_spent = %s
                       WHERE id = %s""",
                    (total_services, total_spent, stay_id)
                )

        self._execute_query(
            "UPDATE rooms SET is_occupied = FALSE, guest_name = NULL, check_out_date = NOW(), current_stay_id = NULL WHERE room_number = %s",
            (room_number,)
        )
        self._execute_query(
            "UPDATE users SET room_number = NULL WHERE room_number = %s",
            (room_number,)
        )
        return platform_user_id, platform

    # ---------- Услуги ----------
    def get_active_services(self) -> List[Tuple]:
        """Получить список активных услуг с количеством фотографий."""
        return self._execute_query(
            """SELECT s.id, s.name, s.price, s.description, COUNT(sp.id) as photo_count
               FROM services s
               LEFT JOIN service_photos sp ON s.id = sp.service_id
               WHERE s.is_active = TRUE
               GROUP BY s.id, s.name, s.price, s.description
               ORDER BY s.id""",
            fetch_all=True
        ) or []

    def get_all_services(self) -> List[Tuple]:
        """Получить список всех услуг (для админки)."""
        return self._execute_query(
            """SELECT s.id, s.name, s.price, s.description, s.is_active, COUNT(sp.id) as photo_count
               FROM services s
               LEFT JOIN service_photos sp ON s.id = sp.service_id
               GROUP BY s.id, s.name, s.price, s.description, s.is_active
               ORDER BY s.id""",
            fetch_all=True
        ) or []

    def add_service(self, name: str, description: str, price: float, category: str = 'other') -> int:
        """Добавить новую услугу, возвращает её ID."""
        return self._insert_and_get_id(
            "INSERT INTO services (name, description, price, category) VALUES (%s, %s, %s, %s)",
            (name, description, price, category)
        )

    def update_service(self, service_id: int, **kwargs):
        """Обновить поля услуги (name, description, price, is_active)."""
        allowed = {'name', 'description', 'price', 'is_active'}
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return
        set_clause = ", ".join([f"{k} = %s" for k in updates])
        values = list(updates.values()) + [service_id]
        query = f"UPDATE services SET {set_clause} WHERE id = %s"
        self._execute_query(query, tuple(values))

    def delete_service(self, service_id: int):
        """Удалить услугу (и все связанные записи в order и photo – через каскад?)."""
        # Сначала удаляем связанные фото (если нет каскада)
        self._execute_query("DELETE FROM service_photos WHERE service_id = %s", (service_id,))
        # Заказы обычно остаются для истории, но можно тоже удалить
        self._execute_query("DELETE FROM orders WHERE service_id = %s", (service_id,))
        self._execute_query("DELETE FROM services WHERE id = %s", (service_id,))

    def toggle_service(self, service_id: int) -> bool:
        """Переключить статус is_active, возвращает новое состояние."""
        current = self._execute_query(
            "SELECT is_active FROM services WHERE id = %s", (service_id,), fetch_one=True
        )
        if not current:
            return False
        new_status = not current[0]
        self._execute_query(
            "UPDATE services SET is_active = %s WHERE id = %s",
            (new_status, service_id)
        )
        return new_status

    # ---------- Фотографии услуг ----------
    def get_service_photos(self, service_id: int) -> List[Tuple]:
        """Получить фотографии услуги: (id, file_id)."""
        return self._execute_query(
            "SELECT id, file_id FROM service_photos WHERE service_id = %s ORDER BY id",
            (service_id,), fetch_all=True
        ) or []

    def add_service_photo(self, service_id: int, file_id: str):
        """Добавить фотографию к услуге."""
        self._execute_query(
            "INSERT INTO service_photos (service_id, file_id) VALUES (%s, %s)",
            (service_id, file_id)
        )

    def delete_service_photo(self, photo_id: int):
        """Удалить фотографию по её ID."""
        self._execute_query("DELETE FROM service_photos WHERE id = %s", (photo_id,))

    def add_service_photo_with_url(self, service_id: int, file_id: str, file_url: str):
        """Добавить фото с указанием file_id и telegram_file_url."""
        query = "INSERT INTO service_photos (service_id, file_id, telegram_file_url) VALUES (%s, %s, %s)"
        self._execute_query(query, (service_id, file_id, file_url))

    def update_service_photo_vk_attachment(self, photo_id: int, vk_attachment: str):
        """Обновить поле vk_attachment для фото."""
        query = "UPDATE service_photos SET vk_attachment = %s WHERE id = %s"
        self._execute_query(query, (vk_attachment, photo_id))

    def get_service_photos_with_urls(self, service_id: int):
        """Получить фото услуги: (id, file_id, telegram_file_url, vk_attachment)."""
        return self._execute_query(
            "SELECT id, file_id, telegram_file_url, vk_attachment FROM service_photos WHERE service_id = %s ORDER BY id",
            (service_id,), fetch_all=True
        ) or []

    # ---------- Заказы ----------
    def create_order(self, user_db_id: int, service_id: int, quantity: int, stay_id: int = None):
        """Создать заказ и обновить статистику проживания."""
        price = self._execute_query(
            "SELECT price FROM services WHERE id = %s", (service_id,), fetch_one=True
        )[0]
        total_price = price * quantity
        details = f"Количество: {quantity}"
        self._execute_query(
            "INSERT INTO orders (user_id, service_id, details, quantity, stay_id) "
            "VALUES (%s, %s, %s, %s, %s)",
            (user_db_id, service_id, details, quantity, stay_id)
        )
        if stay_id:
            self._execute_query(
                """UPDATE guest_stays
                   SET total_services_ordered = total_services_ordered + %s,
                       total_spent = total_spent + %s
                   WHERE id = %s""",
                (quantity, total_price, stay_id)
            )

    def get_active_orders(self) -> List[Tuple]:
        """Получить все активные заказы (не completed) с количеством."""
        return self._execute_query(
            """SELECT o.id, o.created_at, u.full_name, r.room_number, s.name, s.price, o.status, o.quantity
               FROM orders o
               JOIN users u ON o.user_id = u.id
               JOIN rooms r ON u.room_number = r.room_number
               JOIN services s ON o.service_id = s.id
               WHERE o.status != 'completed'
               ORDER BY o.created_at DESC""",
            fetch_all=True
        ) or []

    def complete_order(self, order_id: int) -> bool:
        """Завершить заказ. Возвращает True, если успешно, False если заказ не найден или уже завершён."""
        order_info = self._execute_query(
            """SELECT o.stay_id, o.quantity, s.price, o.status
               FROM orders o
               JOIN services s ON o.service_id = s.id
               WHERE o.id = %s""",
            (order_id,), fetch_one=True
        )
        if not order_info:
            return False  # заказ не найден
        stay_id, quantity, price, status = order_info
        if status == 'completed':
            return False  # уже завершён
        total = price * quantity
        self._execute_query(
            "UPDATE orders SET status = 'completed' WHERE id = %s",
            (order_id,)
        )
        if stay_id:
            self._execute_query(
                """UPDATE guest_stays
                   SET total_services_ordered = total_services_ordered + %s,
                       total_spent = total_spent + %s
                   WHERE id = %s""",
                (quantity, total, stay_id)
            )
        return True

    # ---------- Сообщения администратору ----------
    def save_message(self, user_db_id: int, room_number: str, message_text: str):
        """Сохранить сообщение от гостя."""
        self._execute_query(
            "INSERT INTO messages (user_id, room_number, message_text) VALUES (%s, %s, %s)",
            (user_db_id, room_number, message_text)
        )

    def get_unanswered_messages(self) -> List[Tuple]:
        """Получить все сообщения без ответа с информацией о платформе."""
        return self._execute_query(
            """SELECT m.id, m.room_number, m.message_text, u.full_name, m.created_at, u.platform
               FROM messages m
               JOIN users u ON m.user_id = u.id
               WHERE m.is_answered = FALSE
               ORDER BY m.created_at DESC""",
            fetch_all=True
        ) or []

    def mark_message_answered(self, message_id: int):
        """Пометить сообщение как отвеченное."""
        self._execute_query(
            "UPDATE messages SET is_answered = TRUE, responded_at = NOW() WHERE id = %s",
            (message_id,)
        )

    # В core.py уже есть этот метод, но убедимся что он правильный:
    def get_message_info(self, message_id: int) -> Optional[Tuple]:
        """Получить информацию о сообщении: user_db_id, platform, platform_user_id, room_number."""
        return self._execute_query(
            """SELECT u.id, u.platform, u.platform_user_id, m.room_number
               FROM messages m
               JOIN users u ON m.user_id = u.id
               WHERE m.id = %s""",
            (message_id,), fetch_one=True
        )

    # ---------- Статистика ----------
    def get_active_guests_count(self) -> int:
        return self._execute_query(
            "SELECT COUNT(*) FROM rooms WHERE is_occupied = TRUE", fetch_one=True
        )[0]

    def get_total_rooms(self) -> int:
        return self._execute_query("SELECT COUNT(*) FROM rooms", fetch_one=True)[0]

    def get_today_orders(self) -> int:
        return self._execute_query(
            "SELECT COUNT(*) FROM orders WHERE DATE(created_at) = CURDATE()", fetch_one=True
        )[0]

    def get_pending_orders(self) -> int:
        return self._execute_query(
            "SELECT COUNT(*) FROM orders WHERE status = 'pending'", fetch_one=True
        )[0]

    def get_unread_messages_count(self) -> int:
        return self._execute_query(
            "SELECT COUNT(*) FROM messages WHERE is_answered = FALSE", fetch_one=True
        )[0]

    def get_general_statistics(self) -> dict:
        """Собрать общую статистику для разработчика."""
        stats = {}
        stats['total_users'] = self._execute_query("SELECT COUNT(*) FROM users", fetch_one=True)[0]
        stats['developers'] = self._execute_query("SELECT COUNT(*) FROM users WHERE role = 'developer'", fetch_one=True)[0]
        stats['admins'] = self._execute_query("SELECT COUNT(*) FROM users WHERE role = 'admin'", fetch_one=True)[0]
        stats['guests'] = self._execute_query("SELECT COUNT(*) FROM users WHERE role = 'guest'", fetch_one=True)[0]
        stats['active_guests'] = self._execute_query(
            "SELECT COUNT(*) FROM users WHERE role = 'guest' AND room_number IS NOT NULL", fetch_one=True
        )[0]
        stats['total_rooms'] = self.get_total_rooms()
        stats['occupied_rooms'] = self.get_active_guests_count()
        stats['free_rooms'] = stats['total_rooms'] - stats['occupied_rooms']
        stats['total_services'] = self._execute_query("SELECT COUNT(*) FROM services", fetch_one=True)[0]
        stats['active_services'] = self._execute_query("SELECT COUNT(*) FROM services WHERE is_active = TRUE", fetch_one=True)[0]
        stats['total_orders'] = self._execute_query("SELECT COUNT(*) FROM orders", fetch_one=True)[0]
        stats['pending_orders'] = self.get_pending_orders()
        stats['completed_orders'] = self._execute_query(
            "SELECT COUNT(*) FROM orders WHERE status = 'completed'", fetch_one=True
        )[0]
        stats['today_orders'] = self.get_today_orders()
        stats['total_messages'] = self._execute_query("SELECT COUNT(*) FROM messages", fetch_one=True)[0]
        stats['unanswered_messages'] = self.get_unread_messages_count()
        hotel_status = self._execute_query("SELECT is_active FROM hotel_settings WHERE id = 1", fetch_one=True)
        stats['hotel_active'] = hotel_status[0] if hotel_status else True
        return stats

    # ---------- Активные гости ----------
    def get_active_guests(self) -> List[Tuple]:
        """Получить список активных гостей."""
        return self._execute_query(
            """SELECT r.room_number, r.guest_name, r.check_in_date, u.full_name
               FROM rooms r
               LEFT JOIN users u ON r.room_number = u.room_number
               WHERE r.is_occupied = TRUE
               ORDER BY r.room_number""",
            fetch_all=True
        ) or []

    # ---------- Рассылки ----------
    def get_all_recipients(self, notification_type: str) -> List[Tuple[str, int]]:
        """Получить список получателей для рассылки со всех платформ.
        Возвращает список кортежей (platform, platform_user_id)."""
        recipients = []

        # Получаем Telegram получателей
        if notification_type == 'all_guests':
            query = "SELECT platform, platform_user_id FROM users WHERE role = 'guest'"
        elif notification_type == 'current_guests':
            query = """SELECT u.platform, u.platform_user_id FROM users u
                       JOIN rooms r ON u.room_number = r.room_number
                       WHERE u.role = 'guest' AND r.is_occupied = TRUE"""
        elif notification_type == 'non_current_guests':
            query = """SELECT u.platform, u.platform_user_id FROM users u
                       LEFT JOIN rooms r ON u.room_number = r.room_number
                       WHERE u.role = 'guest'
                       AND (r.is_occupied = FALSE OR r.is_occupied IS NULL)"""
        else:
            return []

        result = self._execute_query(query, fetch_all=True) or []
        return [(row[0], row[1]) for row in result]

    def save_notification(self, sent_by_user_id: int, notification_type: str, message_text: str,
                          media_file_id: str = None, media_type: str = 'none',
                          is_scheduled: bool = False, scheduled_at: datetime = None,
                          media_urls: str = None) -> int:
        """Сохранить уведомление с возможными media_urls."""
        query = """
            INSERT INTO notifications
            (sent_by_user_id, notification_type, message_text, media_file_id, media_type,
             is_scheduled, scheduled_at, status, media_urls)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', %s)
        """
        return self._insert_and_get_id(
            query,
            (sent_by_user_id, notification_type, message_text, media_file_id, media_type,
             is_scheduled, scheduled_at, media_urls)
        )

    def get_scheduled_notifications(self, now: datetime = None) -> List[Tuple]:
        """Получить запланированные уведомления, которые нужно отправить."""
        if now is None:
            now = datetime.now()
        return self._execute_query(
            """SELECT id, notification_type, message_text, media_file_id, media_type, sent_by_user_id
               FROM notifications
               WHERE is_scheduled = TRUE AND status = 'pending' AND scheduled_at <= %s""",
            (now,), fetch_all=True
        ) or []

    def update_notification_status(self, notification_id: int, status: str, sent_count: int = 0):
        """Обновить статус уведомления."""
        self._execute_query(
            "UPDATE notifications SET status = %s, sent_count = %s, sent_at = NOW() WHERE id = %s",
            (status, sent_count, notification_id)
        )

    def update_notification_vk_attachments(self, notification_id: int, vk_attachments: str):
        """Обновить поле vk_attachments в уведомлении."""
        query = "UPDATE notifications SET vk_attachments = %s WHERE id = %s"
        self._execute_query(query, (vk_attachments, notification_id))

    def save_cross_message(self, source: str, target: str, msg_type: str,
                           target_user_id: int, text: str, room_number: str = None,
                           related_msg_id: int = None, attachments: str = None):
        """Сохранить кросс-сообщение с возможными вложениями."""
        # Проверка дубликата
        check = self._execute_query(
            """SELECT id FROM cross_platform_messages
               WHERE target_platform = %s AND target_user_id = %s AND message_text = %s
               AND created_at > DATE_SUB(NOW(), INTERVAL 5 SECOND) AND is_sent = FALSE""",
            (target, target_user_id, text), fetch_one=True
        )
        if check:
            logging.info(f"Duplicate cross message detected, skipping: {text[:50]}...")
            return

        query = """
            INSERT INTO cross_platform_messages
            (source_platform, target_platform, message_type, target_user_id,
             message_text, room_number, related_message_id, attachments)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """
        self._execute_query(query, (source, target, msg_type, target_user_id,
                                    text, room_number, related_msg_id, attachments))
        logging.info(
            f"Cross message saved: source={source}, target={target}, type={msg_type}, user={target_user_id}, attachments={attachments is not None}")

    def get_pending_messages(self, target_platform: str) -> List[Tuple]:
        """Получить все ожидающие сообщения для указанной платформы с attachments."""
        return self._execute_query(
            """SELECT id, source_platform, message_type, target_user_id,
                      message_text, room_number, related_message_id, attachments
               FROM cross_platform_messages
               WHERE target_platform = %s AND is_sent = FALSE
               ORDER BY created_at ASC""",
            (target_platform,), fetch_all=True
        ) or []

    def mark_message_sent(self, msg_id: int):
        """Пометить сообщение как отправленное."""
        self._execute_query(
            "UPDATE cross_platform_messages SET is_sent = TRUE, sent_at = NOW() WHERE id = %s",
            (msg_id,)
        )

    def clean_old_messages(self, days: int = 7):
        """Удалить старые отправленные сообщения."""
        self._execute_query(
            "DELETE FROM cross_platform_messages WHERE is_sent = TRUE AND created_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
            (days,)
        )


    # ---------- Методы для администраторов (общие) ----------
    def get_admin_telegram_ids(self) -> List[int]:
        """Получить список platform_user_id администраторов Telegram."""
        result = self._execute_query(
            "SELECT platform_user_id FROM users WHERE role = 'admin' AND platform = 'telegram'",
            fetch_all=True
        )
        return [row[0] for row in result] if result else []

    def get_developer_telegram_ids(self) -> List[int]:
        result = self._execute_query(
            "SELECT platform_user_id FROM users WHERE role = 'developer' AND platform = 'telegram'",
            fetch_all=True
        )
        return [row[0] for row in result] if result else []