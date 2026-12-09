# import mysql.connector
#
# DB_CONFIG = {
#     'host': 'amvera-gggkapalka-run-vktg-hotelbot',
#     'user': 'root',
#     'password': 'Qwerty123'
# }
#
#
# def init_database():
#     conn = mysql.connector.connect(**DB_CONFIG)
#     cursor = conn.cursor()
#     cursor.execute("DROP DATABASE hotel_bot")
#     cursor.execute("CREATE DATABASE IF NOT EXISTS hotel_bot")
#     cursor.execute("USE hotel_bot")
#
#     # Таблица hotel_settings
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS hotel_settings (
#             id INT PRIMARY KEY DEFAULT 1,
#             is_active BOOLEAN DEFAULT TRUE,
#             CONSTRAINT one_row CHECK (id = 1)
#         )
#     """)
#
#     # Таблица users с поддержкой нескольких платформ
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS users (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             platform_user_id BIGINT NOT NULL,
#             platform ENUM('telegram', 'vk') NOT NULL,
#             role ENUM('developer', 'admin', 'guest') NOT NULL,
#             full_name VARCHAR(100),
#             room_number VARCHAR(10),
#             created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
#             admin_request BOOLEAN DEFAULT FALSE,
#             UNIQUE KEY unique_platform_user (platform_user_id, platform)
#         )
#     """)
#
#     # Таблица guest_stays
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS guest_stays (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             user_id INT NOT NULL,
#             room_number VARCHAR(10) NOT NULL,
#             check_in_date DATETIME NOT NULL,
#             check_out_date DATETIME,
#             total_services_ordered INT DEFAULT 0,
#             total_spent DECIMAL(10,2) DEFAULT 0.00,
#             stay_status ENUM('active', 'completed', 'cancelled') DEFAULT 'active',
#             FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
#         )
#     """)
#
#     # Таблица rooms
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS rooms (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             room_number VARCHAR(10) UNIQUE,
#             is_occupied BOOLEAN DEFAULT FALSE,
#             guest_name VARCHAR(100),
#             check_in_date DATETIME NULL,
#             check_out_date DATETIME NULL,
#             created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
#             current_stay_id INT,
#             FOREIGN KEY (current_stay_id) REFERENCES guest_stays(id) ON DELETE SET NULL
#         )
#     """)
#
#     # Таблица services
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS services (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             name VARCHAR(100) NOT NULL,
#             description TEXT,
#             price DECIMAL(10,2),
#             is_active BOOLEAN DEFAULT TRUE,
#             category ENUM('room_service', 'breakfast', 'cleaning', 'wakeup', 'other') NOT NULL
#         )
#     """)
#
#     # Таблица service_photos – добавлены поля для поддержки VK
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS service_photos (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             service_id INT NOT NULL,
#             file_id VARCHAR(255) NOT NULL,
#             telegram_file_url VARCHAR(512),
#             vk_attachment VARCHAR(255),
#             created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
#             FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE CASCADE
#         )
#     """)
#
#     # Таблица orders
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS orders (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             user_id INT,
#             service_id INT,
#             details TEXT,
#             status ENUM('pending', 'in_progress', 'completed') DEFAULT 'pending',
#             created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
#             stay_id INT,
#             quantity INT DEFAULT 1,
#             FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
#             FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE SET NULL,
#             FOREIGN KEY (stay_id) REFERENCES guest_stays(id) ON DELETE SET NULL
#         )
#     """)
#
#     # Таблица messages
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS messages (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             user_id INT,
#             room_number VARCHAR(10),
#             message_text TEXT,
#             admin_response TEXT,
#             is_answered BOOLEAN DEFAULT FALSE,
#             created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
#             responded_at TIMESTAMP NULL,
#             FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
#         )
#     """)
#
#     # Таблица pending_checkins
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS pending_checkins (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             room_number VARCHAR(10) UNIQUE,
#             admin_id INT,
#             created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
#             expires_at TIMESTAMP,
#             FOREIGN KEY (admin_id) REFERENCES users(id) ON DELETE SET NULL
#         )
#     """)
#
#     # Таблица notifications – добавлены поля для медиа-URL и VK attachments
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS notifications (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             sent_by_user_id INT NOT NULL,
#             notification_type ENUM('all_guests', 'current_guests', 'non_current_guests') NOT NULL,
#             message_text TEXT NOT NULL,
#             media_file_id TEXT,
#             media_type ENUM('none', 'photo', 'photos'),
#             media_urls TEXT,
#             vk_attachments TEXT,
#             is_scheduled BOOLEAN DEFAULT FALSE,
#             scheduled_at DATETIME,
#             status ENUM('pending', 'sent', 'failed') DEFAULT 'pending',
#             sent_count INT DEFAULT 0,
#             sent_at DATETIME,
#             created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
#             FOREIGN KEY (sent_by_user_id) REFERENCES users(id) ON DELETE CASCADE
#         )
#     """)
#
#     # Таблица cross_platform_messages – добавлено поле attachments
#     cursor.execute("""
#         CREATE TABLE IF NOT EXISTS cross_platform_messages (
#             id INT AUTO_INCREMENT PRIMARY KEY,
#             source_platform ENUM('telegram', 'vk') NOT NULL,
#             target_platform ENUM('telegram', 'vk') NOT NULL,
#             message_type ENUM('notification', 'admin_response') NOT NULL,
#             target_user_id BIGINT NOT NULL,
#             message_text TEXT NOT NULL,
#             attachments TEXT,
#             room_number VARCHAR(10),
#             related_message_id INT,
#             created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
#             is_sent BOOLEAN DEFAULT FALSE,
#             sent_at TIMESTAMP NULL,
#             INDEX idx_target_platform (target_platform),
#             INDEX idx_created (created_at)
#         )
#     """)
#
#     # Вставляем настройки отеля
#     cursor.execute("INSERT IGNORE INTO hotel_settings (id) VALUES (1)")
#
#     # Очищаем и заполняем услуги заново (для теста)
#     cursor.execute("DELETE FROM services WHERE id > 0")
#     services = [
#         ("Континентальный завтрак", "Кофе, сок, выпечка, йогурт", 500.00, "breakfast"),
#         ("Английский завтрак", "Яичница, бекон, тосты, фасоль", 800.00, "breakfast"),
#         ("Уборка номера", "Полная уборка номера", 0.00, "cleaning"),
#         ("Пробудка", "Звонок-будильник в указанное время", 0.00, "wakeup"),
#         ("Рум-сервис", "Доставка еды в номер", 300.00, "room_service"),
#         ("Минеральная вода", "Бутылка минеральной воды 0.5л", 100.00, "room_service")
#     ]
#     for service in services:
#         cursor.execute(
#             "INSERT INTO services (name, description, price, category) VALUES (%s, %s, %s, %s)",
#             service
#         )
#
#     # Создаём тестовые комнаты (1-19)
#     for i in range(1, 20):
#         cursor.execute("INSERT IGNORE INTO rooms (room_number) VALUES (%s)", (f"{i}",))
#
#     # Вставляем тестовых пользователей (разработчики и администраторы)
#     test_users = [
#         (1609896577, 'telegram', 'developer', 'Developer'),
#         (1062985735, 'telegram', 'developer', 'Mihalich'),
#         (464360401, 'telegram', 'developer', 'Pshek'),
#     ]
#     for pid, plat, role, name in test_users:
#         cursor.execute("""
#             INSERT IGNORE INTO users (platform_user_id, platform, role, full_name)
#             VALUES (%s, %s, %s, %s)
#         """, (pid, plat, role, name))
#
#     conn.commit()
#     cursor.close()
#     conn.close()
#     print("База данных инициализирована успешно!")
#
#
# if __name__ == '__main__':
#     init_database()