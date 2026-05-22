import logging
import sqlite3
import uuid
import json
from datetime import datetime
from typing import Optional, List, Dict, Any
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, InputFile
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes, ConversationHandler

# ─────────────────────────────────────────────
#  КОНФИГУРАЦИЯ
# ─────────────────────────────────────────────
TOKEN = '8554480773:AAGMYpT1A2CMfbI78-gQ35pTlAdzZvkVUk4'
OWNER_IDS = [1554051346]  # Главные владельцы бота (можно добавлять через админку)
DB_NAME = 'recruitment_bot.db'

# Состояния для ConversationHandler
WAITING_PROJECT_TITLE = 1
WAITING_PROJECT_DESC = 2
WAITING_PROJECT_MEDIA = 3
WAITING_PROJECT_LINK = 4
WAITING_SUPPORT_MESSAGE = 5
WAITING_REPLY_TO_SUPPORT = 6
WAITING_BLACKLIST_REASON = 7

# ─────────────────────────────────────────────
#  ЛОГИРОВАНИЕ
# ─────────────────────────────────────────────
logging.basicConfig(
    format='%(asctime)s | %(levelname)s | %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────
#  БАЗА ДАННЫХ
# ─────────────────────────────────────────────
def db():
    return sqlite3.connect(DB_NAME)

def init_db():
    conn = db()
    c = conn.cursor()

    # Пользователи
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        first_name TEXT,
        last_name TEXT,
        bio TEXT DEFAULT '',
        photo_id TEXT,
        created_at TIMESTAMP,
        updated_at TIMESTAMP
    )''')

    # Проекты (наборы)
    c.execute('''CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,
        owner_id INTEGER,
        title TEXT,
        description TEXT,
        media_type TEXT,  -- 'photo', 'video', 'none'
        media_id TEXT,
        chat_link TEXT,   -- ссылка на чат/канал
        recruitment_type TEXT,  -- 'members' или 'moderators'
        is_active INTEGER DEFAULT 1,
        unique_link TEXT,  -- уникальная ссылка для подачи заявок
        form_template TEXT,  -- шаблон анкеты (для модераторов)
        created_at TIMESTAMP,
        updated_at TIMESTAMP
    )''')

    # Анкеты (заявки от кандидатов)
    c.execute('''CREATE TABLE IF NOT EXISTS applications (
        id TEXT PRIMARY KEY,
        project_id TEXT,
        user_id INTEGER,
        username TEXT,
        answers TEXT,  -- JSON с ответами
        status TEXT DEFAULT 'pending',  -- pending, approved, rejected, deleted
        admin_comment TEXT,
        created_at TIMESTAMP,
        updated_at TIMESTAMP,
        reviewed_by INTEGER
    )''')

    # Администраторы проектов
    c.execute('''CREATE TABLE IF NOT EXISTS project_admins (
        project_id TEXT,
        user_id INTEGER,
        role TEXT DEFAULT 'admin',  -- admin, owner
        added_by INTEGER,
        added_at TIMESTAMP,
        PRIMARY KEY (project_id, user_id)
    )''')

    # Глобальные администраторы бота
    c.execute('''CREATE TABLE IF NOT EXISTS bot_admins (
        user_id INTEGER PRIMARY KEY,
        added_by INTEGER,
        added_at TIMESTAMP,
        is_owner INTEGER DEFAULT 0
    )''')

    # Глобальный черный список
    c.execute('''CREATE TABLE IF NOT EXISTS global_blacklist (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        reason TEXT,
        blocked_by INTEGER,
        blocked_at TIMESTAMP
    )''')

    # Запросы в поддержку
    c.execute('''CREATE TABLE IF NOT EXISTS support_requests (
        id TEXT PRIMARY KEY,
        user_id INTEGER,
        username TEXT,
        message TEXT,
        status TEXT DEFAULT 'pending',
        admin_reply TEXT,
        created_at TIMESTAMP,
        replied_at TIMESTAMP,
        replied_by INTEGER
    )''')

    # Добавляем владельцев бота
    for owner_id in OWNER_IDS:
        c.execute('INSERT OR IGNORE INTO bot_admins (user_id, added_by, added_at, is_owner) VALUES (?, ?, ?, 1)',
                  (owner_id, owner_id, datetime.now()))

    conn.commit()
    conn.close()

# ─────────────────────────────────────────────
#  HELPER FUNCTIONS
# ─────────────────────────────────────────────
def is_bot_admin(user_id: int) -> bool:
    conn = db()
    c = conn.cursor()
    c.execute('SELECT 1 FROM bot_admins WHERE user_id = ?', (user_id,))
    result = c.fetchone()
    conn.close()
    return result is not None

def is_project_admin(project_id: str, user_id: int) -> bool:
    conn = db()
    c = conn.cursor()
    c.execute('SELECT 1 FROM project_admins WHERE project_id = ? AND user_id = ?', (project_id, user_id))
    result = c.fetchone()
    conn.close()
    return result is not None

def is_project_owner(project_id: str, user_id: int) -> bool:
    conn = db()
    c = conn.cursor()
    c.execute('SELECT 1 FROM projects WHERE id = ? AND owner_id = ?', (project_id, user_id))
    result = c.fetchone()
    conn.close()
    return result is not None

def is_global_banned(user_id: int) -> bool:
    conn = db()
    c = conn.cursor()
    c.execute('SELECT 1 FROM global_blacklist WHERE user_id = ?', (user_id,))
    result = c.fetchone()
    conn.close()
    return result is not None

def get_user_stats(user_id: int) -> Dict:
    conn = db()
    c = conn.cursor()
    c.execute('SELECT COUNT(*) FROM projects WHERE owner_id = ?', (user_id,))
    projects_count = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM applications WHERE user_id = ?', (user_id,))
    apps_count = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM project_admins WHERE user_id = ?', (user_id,))
    admin_projects = c.fetchone()[0]
    conn.close()
    return {
        'projects': projects_count,
        'applications': apps_count,
        'admin_projects': admin_projects
    }

def generate_unique_link() -> str:
    return str(uuid.uuid4())[:12]

def get_project_by_link(link: str):
    conn = db()
    c = conn.cursor()
    c.execute('SELECT * FROM projects WHERE unique_link = ? AND is_active = 1', (link,))
    result = c.fetchone()
    conn.close()
    return result

# ─────────────────────────────────────────────
#  КЛАВИАТУРЫ
# ─────────────────────────────────────────────
def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✨ Создать набор", callback_data='create_project')],
        [InlineKeyboardButton("📁 Мои проекты", callback_data='my_projects')],
        [InlineKeyboardButton("👤 Профиль", callback_data='profile')],
        [InlineKeyboardButton("💬 Поддержка", callback_data='support')],
        [InlineKeyboardButton("👥 Администраторы", callback_data='my_admins')],
        [InlineKeyboardButton("⚙️ Админ-панель", callback_data='admin_panel')],
    ])

def admin_panel_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👥 Управление владельцами", callback_data='manage_owners')],
        [InlineKeyboardButton("🚫 Глобальный ЧС", callback_data='global_blacklist')],
        [InlineKeyboardButton("📋 Запросы в поддержку", callback_data='support_requests')],
        [InlineKeyboardButton("🔍 Поиск пользователя", callback_data='search_user')],
        [InlineKeyboardButton("📊 Статистика бота", callback_data='bot_stats')],
        [InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')],
    ])

def project_type_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👥 Набор участников", callback_data='project_type_members')],
        [InlineKeyboardButton("🛡️ Набор модераторов", callback_data='project_type_moderators')],
        [InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')],
    ])

def project_settings_keyboard(project_id: str):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Список заявок", callback_data=f'project_apps_{project_id}')],
        [InlineKeyboardButton("✏️ Редактировать проект", callback_data=f'edit_project_{project_id}')],
        [InlineKeyboardButton("🔗 Поделиться ссылкой", callback_data=f'share_project_{project_id}')],
        [InlineKeyboardButton("👥 Админы проекта", callback_data=f'project_admins_{project_id}')],
        [InlineKeyboardButton("❌ Закрыть набор", callback_data=f'close_project_{project_id}')],
        [InlineKeyboardButton("🔙 Назад", callback_data='my_projects')],
    ])

def application_review_keyboard(app_id: str, project_id: str):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Одобрить", callback_data=f'app_approve_{app_id}'),
            InlineKeyboardButton("❌ Отклонить", callback_data=f'app_reject_{app_id}'),
        ],
        [InlineKeyboardButton("💬 Ответить с комментарием", callback_data=f'app_comment_{app_id}')],
        [InlineKeyboardButton("🔙 Назад к проекту", callback_data=f'project_apps_{project_id}')],
    ])

def support_admin_reply_keyboard(request_id: str):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Ответить", callback_data=f'reply_support_{request_id}')],
        [InlineKeyboardButton("🗑️ Закрыть запрос", callback_data=f'close_support_{request_id}')],
    ])

# ─────────────────────────────────────────────
#  ОСНОВНЫЕ КОМАНДЫ
# ─────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id

    if is_global_banned(user_id):
        await update.message.reply_text("⛔ Вы заблокированы и не можете использовать бота.")
        return

    # Сохраняем/обновляем пользователя
    conn = db()
    c = conn.cursor()
    c.execute('''INSERT OR REPLACE INTO users (user_id, username, first_name, last_name, updated_at)
                 VALUES (?, ?, ?, ?, ?)''',
              (user_id, user.username, user.first_name, user.last_name, datetime.now()))
    conn.commit()
    conn.close()

    welcome_text = (
        f"✨ Привет, {user.first_name}! ✨\n\n"
        "Я помогу тебе создавать наборы людей в твои проекты.\n"
        "Тут можно набирать как обычных участников, так и модераторов.\n\n"
        "👇 Выбирай действие на кнопках ниже:"
    )

    # Если пользователь зашел по уникальной ссылке
    if context.args and len(context.args) > 0:
        link = context.args[0]
        project = get_project_by_link(link)
        if project:
            await handle_application_form(update, context, project)
            return

    await update.message.reply_text(welcome_text, reply_markup=main_keyboard())

# ─────────────────────────────────────────────
#  СОЗДАНИЕ ПРОЕКТА
# ─────────────────────────────────────────────
async def create_project_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if is_global_banned(query.from_user.id):
        await query.edit_message_text("⛔ Вы заблокированы.")
        return

    await query.edit_message_text(
        "📋 Куда хотите набрать людей?",
        reply_markup=project_type_keyboard()
    )

async def create_project_type(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    rec_type = query.data.split('_')[-1]  # members или moderators
    context.user_data['recruitment_type'] = rec_type

    await query.edit_message_text(
        "📝 Напишите название вашего проекта:\n(например: «AoT:R Community»)"
    )
    return WAITING_PROJECT_TITLE

async def receive_project_title(update: Update, context: ContextTypes.DEFAULT_TYPE):
    title = update.message.text.strip()
    context.user_data['project_title'] = title

    await update.message.reply_text(
        "📄 Теперь напишите описание вашего проекта:\n"
        "Расскажите, кого вы ищете, какие задачи, требования и т.д."
    )
    return WAITING_PROJECT_DESC

async def receive_project_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    description = update.message.text.strip()
    context.user_data['project_description'] = description

    await update.message.reply_text(
        "🖼️ Хотите добавить изображение или видео?\n"
        "Пришлите фото/видео, или нажмите «Пропустить»",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⏭️ Пропустить", callback_data='skip_media')]
        ])
    )
    return WAITING_PROJECT_MEDIA

async def receive_project_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    media_type = None
    media_id = None

    if update.message.photo:
        media_type = 'photo'
        media_id = update.message.photo[-1].file_id
    elif update.message.video:
        media_type = 'video'
        media_id = update.message.video.file_id

    context.user_data['media_type'] = media_type
    context.user_data['media_id'] = media_id

    await update.message.reply_text(
        "🔗 Пришлите ссылку на ваш чат или Telegram канал:\n"
        "(куда будут попадать одобренные кандидаты)"
    )
    return WAITING_PROJECT_LINK

async def skip_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    context.user_data['media_type'] = 'none'
    context.user_data['media_id'] = None

    await query.edit_message_text(
        "🔗 Пришлите ссылку на ваш чат или Telegram канал:\n"
        "(куда будут попадать одобренные кандидаты)"
    )
    return WAITING_PROJECT_LINK

async def receive_project_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_link = update.message.text.strip()
    context.user_data['chat_link'] = chat_link

    rec_type = context.user_data.get('recruitment_type')
    title = context.user_data['project_title']
    description = context.user_data['project_description']
    media_type = context.user_data.get('media_type')
    media_id = context.user_data.get('media_id')
    user_id = update.effective_user.id

    project_id = str(uuid.uuid4())[:8]
    unique_link = generate_unique_link()

    conn = db()
    c = conn.cursor()

    # Создаем проект
    c.execute('''INSERT INTO projects 
                 (id, owner_id, title, description, media_type, media_id, chat_link, 
                  recruitment_type, unique_link, created_at, updated_at)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
              (project_id, user_id, title, description, media_type, media_id,
               chat_link, rec_type, unique_link, datetime.now(), datetime.now()))

    # Добавляем владельца как админа проекта
    c.execute('''INSERT INTO project_admins (project_id, user_id, role, added_by, added_at)
                 VALUES (?, ?, 'owner', ?, ?)''',
              (project_id, user_id, user_id, datetime.now()))

    conn.commit()
    conn.close()

    # Для набора модераторов создаем шаблон анкеты
    if rec_type == 'moderators':
        default_template = (
            "📝 Анкета кандидата\n\n"
            "1. Ваш возраст:\n"
            "2. Опыт модерации:\n"
            "3. Почему хотите стать модератором?\n"
            "4. Ваши сильные стороны:\n"
            "5. Сколько времени готовы уделять?"
        )
        await update.message.reply_text(
            f"✅ Проект «{title}» создан!\n\n"
            f"Теперь настройте шаблон анкеты для модераторов.\n"
            f"Вот шаблон по умолчанию:\n\n{default_template}\n\n"
            f"Отправьте новый текст шаблона или нажмите «Пропустить» чтобы оставить текущий:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⏭️ Пропустить", callback_data=f'skip_template_{project_id}')]
            ])
        )
        context.user_data['template_project_id'] = project_id
        return ConversationHandler.END

    # Для набора участников
    bot_link = f"https://t.me/{context.bot.username}?start={unique_link}"

    success_text = (
        f"✅ Проект «{title}» создан!\n\n"
        f"🔗 Универсальная ссылка для набора:\n"
        f"<code>{bot_link}</code>\n\n"
        f"📌 Отправьте эту ссылку туда, где хотите набирать людей.\n"
        f"По ней человек перейдет в бота и сможет подать заявку.\n\n"
        f"Управлять проектом можно в разделе «Мои проекты»."
    )

    await update.message.reply_text(success_text, parse_mode='HTML', reply_markup=main_keyboard())

async def save_project_template(update: Update, context: ContextTypes.DEFAULT_TYPE):
    template = update.message.text.strip()
    project_id = context.user_data.get('template_project_id')

    if project_id:
        conn = db()
        c = conn.cursor()
        c.execute('UPDATE projects SET form_template = ? WHERE id = ?', (template, project_id))
        conn.commit()

        # Получаем unique_link
        c.execute('SELECT unique_link FROM projects WHERE id = ?', (project_id,))
        unique_link = c.fetchone()[0]
        conn.close()

        bot_link = f"https://t.me/{context.bot.username}?start={unique_link}"

        await update.message.reply_text(
            f"✅ Шаблон сохранен!\n\n"
            f"🔗 Ссылка для набора модераторов:\n"
            f"<code>{bot_link}</code>\n\n"
            f"Теперь модераторы смогут подавать заявки.",
            parse_mode='HTML',
            reply_markup=main_keyboard()
        )
    return ConversationHandler.END

async def skip_template(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    project_id = query.data.split('_')[-1]

    conn = db()
    c = conn.cursor()
    c.execute('SELECT unique_link FROM projects WHERE id = ?', (project_id,))
    unique_link = c.fetchone()[0]
    conn.close()

    bot_link = f"https://t.me/{context.bot.username}?start={unique_link}"

    await query.edit_message_text(
        f"✅ Проект создан!\n\n"
        f"🔗 Ссылка для набора модераторов:\n"
        f"<code>{bot_link}</code>\n\n"
        f"Шаблон анкеты можно будет изменить позже.",
        parse_mode='HTML',
        reply_markup=main_keyboard()
    )
    return ConversationHandler.END

# ─────────────────────────────────────────────
#  ЗАПОЛНЕНИЕ АНКЕТЫ
# ─────────────────────────────────────────────
async def handle_application_form(update: Update, context: ContextTypes.DEFAULT_TYPE, project):
    user_id = update.effective_user.id
    project_id = project[0]  # id
    rec_type = project[7]  # recruitment_type
    form_template = project[9] if len(project) > 9 else None  # form_template

    if is_global_banned(user_id):
        await update.message.reply_text("⛔ Вы заблокированы и не можете подавать заявки.")
        return

    # Проверяем, не подавал ли уже заявку
    conn = db()
    c = conn.cursor()
    c.execute('SELECT 1 FROM applications WHERE project_id = ? AND user_id = ? AND status != "deleted"',
              (project_id, user_id))
    existing = c.fetchone()
    conn.close()

    if existing:
        await update.message.reply_text(
            "⚠️ Вы уже подавали заявку в этот проект.\n"
            "Ожидайте решения администратора."
        )
        return

    if rec_type == 'moderators' and form_template:
        # Отправляем шаблон для заполнения
        context.user_data['current_project_id'] = project_id
        context.user_data['current_template'] = form_template

        await update.message.reply_text(
            f"📝 Для подачи заявки в проект ответьте на вопросы:\n\n{form_template}\n\n"
            f"Отправьте ваши ответы одним сообщением, каждый ответ с новой строки."
        )
        return

    # Для участников - простая анкета
    await update.message.reply_text(
        "📝 Расскажите немного о себе:\n"
        "Почему хотите присоединиться к проекту?",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='cancel_application')]
        ])
    )
    context.user_data['current_project_id'] = project_id
    context.user_data['app_type'] = 'simple'

async def receive_application(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message.text.strip()
    user_id = update.effective_user.id
    username = update.effective_user.username or f"user{user_id}"
    project_id = context.user_data.get('current_project_id')

    if not project_id:
        await update.message.reply_text("❌ Ошибка. Начните заново с команды /start")
        return

    app_id = str(uuid.uuid4())[:8]
    answers = json.dumps({'text': message})

    conn = db()
    c = conn.cursor()

    c.execute('''INSERT INTO applications 
                 (id, project_id, user_id, username, answers, created_at, updated_at)
                 VALUES (?, ?, ?, ?, ?, ?, ?)''',
              (app_id, project_id, user_id, username, answers, datetime.now(), datetime.now()))

    # Получаем всех админов проекта
    c.execute('SELECT user_id FROM project_admins WHERE project_id = ?', (project_id,))
    admins = c.fetchall()
    conn.commit()
    conn.close()

    # Уведомляем админов
    for admin in admins:
        admin_id = admin[0]
        try:
            await context.bot.send_message(
                admin_id,
                f"📨 Получена новая заявка!\n\n"
                f"От: @{username}\n"
                f"ID заявки: <code>{app_id}</code>\n\n"
                f"{message[:200]}...",
                parse_mode='HTML',
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("👁️ Просмотреть заявку", callback_data=f'view_app_{app_id}')]
                ])
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить админа {admin_id}: {e}")

    await update.message.reply_text(
        f"✅ Ваша заявка отправлена!\n"
        f"Администраторы рассмотрят её в ближайшее время.\n"
        f"ID заявки: <code>{app_id}</code>",
        parse_mode='HTML',
        reply_markup=main_keyboard()
    )

    context.user_data.pop('current_project_id', None)
    context.user_data.pop('app_type', None)

async def cancel_application(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data.pop('current_project_id', None)
    context.user_data.pop('app_type', None)
    await query.edit_message_text("❌ Отменено.", reply_markup=main_keyboard())

# ─────────────────────────────────────────────
#  МОИ ПРОЕКТЫ
# ─────────────────────────────────────────────
async def my_projects(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    conn = db()
    c = conn.cursor()
    c.execute('''SELECT id, title, description, recruitment_type, is_active, unique_link 
                 FROM projects WHERE owner_id = ?''', (user_id,))
    projects = c.fetchall()
    conn.close()

    if not projects:
        await query.edit_message_text(
            "📁 У вас пока нет проектов.\n"
            "Нажмите «Создать набор», чтобы начать!",
            reply_markup=main_keyboard()
        )
        return

    text = "📁 <b>Ваши проекты:</b>\n\n"
    buttons = []
    for proj in projects:
        proj_id, title, desc, rec_type, is_active, link = proj
        status_emoji = "🟢" if is_active else "🔴"
        type_emoji = "👥" if rec_type == 'members' else "🛡️"
        text += f"{status_emoji} {type_emoji} <b>{title}</b>\n"
        text += f"└ ID: <code>{proj_id}</code>\n\n"
        buttons.append([InlineKeyboardButton(f"{status_emoji} {title[:20]}", callback_data=f'project_{proj_id}')])

    buttons.append([InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')])

    await query.edit_message_text(
        text,
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup(buttons)
    )

async def show_project(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    project_id = query.data.split('_')[1]
    user_id = query.from_user.id

    if not is_project_admin(project_id, user_id):
        await query.edit_message_text("⛔ У вас нет доступа к этому проекту.")
        return

    conn = db()
    c = conn.cursor()
    c.execute('SELECT * FROM projects WHERE id = ?', (project_id,))
    project = c.fetchone()
    conn.close()

    if not project:
        await query.edit_message_text("❌ Проект не найден.")
        return

    # project: id, owner_id, title, description, media_type, media_id, chat_link, recruitment_type, is_active, unique_link, form_template, created_at, updated_at
    title = project[2]
    desc = project[3]
    rec_type = "участников" if project[7] == 'members' else "модераторов"
    status = "активен 🟢" if project[8] else "закрыт 🔴"
    created = project[11][:10] if project[11] else "?"

    # Считаем заявки
    conn = db()
    c = conn.cursor()
    c.execute('SELECT COUNT(*) FROM applications WHERE project_id = ? AND status = "pending"', (project_id,))
    pending = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM applications WHERE project_id = ? AND status = "approved"', (project_id,))
    approved = c.fetchone()[0]
    conn.close()

    text = (
        f"📋 <b>{title}</b>\n\n"
        f"{desc}\n\n"
        f"📊 Статистика:\n"
        f"├ Тип набора: {rec_type}\n"
        f"├ Статус: {status}\n"
        f"├ Создан: {created}\n"
        f"├ ⏳ Ожидают: {pending}\n"
        f"└ ✅ Одобрено: {approved}\n\n"
        f"🔗 Ссылка: <code>https://t.me/{context.bot.username}?start={project[9]}</code>"
    )

    await query.edit_message_text(
        text,
        parse_mode='HTML',
        reply_markup=project_settings_keyboard(project_id)
    )

async def project_applications(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    project_id = query.data.split('_')[2]

    conn = db()
    c = conn.cursor()
    c.execute('''SELECT id, user_id, username, answers, status, created_at 
                 FROM applications WHERE project_id = ? AND status != "deleted"
                 ORDER BY created_at DESC''', (project_id,))
    apps = c.fetchall()
    conn.close()

    if not apps:
        await query.edit_message_text(
            "📋 Заявок пока нет.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад к проекту", callback_data=f'project_{project_id}')]
            ])
        )
        return

    text = f"📋 <b>Заявки в проект ({len(apps)}):</b>\n\n"
    buttons = []

    for app in apps[:10]:
        app_id, user_id, username, answers, status, created = app
        status_emoji = "⏳" if status == 'pending' else ("✅" if status == 'approved' else "❌")
        buttons.append([
            InlineKeyboardButton(f"{status_emoji} @{username} ({app_id})", callback_data=f'app_detail_{app_id}')
        ])

    buttons.append([InlineKeyboardButton("🔙 Назад к проекту", callback_data=f'project_{project_id}')])

    await query.edit_message_text(
        text,
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup(buttons)
    )

async def application_detail(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    app_id = query.data.split('_')[2]

    conn = db()
    c = conn.cursor()
    c.execute('SELECT * FROM applications WHERE id = ?', (app_id,))
    app = c.fetchone()
    conn.close()

    if not app:
        await query.edit_message_text("❌ Заявка не найдена.")
        return

    # app: id, project_id, user_id, username, answers, status, admin_comment, created_at, updated_at, reviewed_by
    answers_dict = json.loads(app[4]) if app[4] else {}
    answers_text = answers_dict.get('text', 'Нет данных') if isinstance(answers_dict, dict) else str(answers_dict)

    status_map = {'pending': '⏳ На рассмотрении', 'approved': '✅ Одобрена', 'rejected': '❌ Отклонена'}
    status_text = status_map.get(app[5], app[5])

    text = (
        f"📋 <b>Заявка #{app_id}</b>\n\n"
        f"👤 Пользователь: @{app[3]}\n"
        f"🆔 ID: <code>{app[2]}</code>\n"
        f"📊 Статус: {status_text}\n"
        f"📅 Дата: {app[7][:16] if app[7] else '?'}\n\n"
        f"📝 <b>Ответы:</b>\n{answers_text}\n"
    )

    if app[5] != 'pending':
        text += f"\n💬 Комментарий админа: {app[6] if app[6] else '—'}"

    await query.edit_message_text(
        text,
        parse_mode='HTML',
        reply_markup=application_review_keyboard(app_id, app[1])
    )

# ─────────────────────────────────────────────
#  ПРОФИЛЬ
# ─────────────────────────────────────────────
async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    conn = db()
    c = conn.cursor()
    c.execute('SELECT username, first_name, last_name, bio, photo_id FROM users WHERE user_id = ?', (user_id,))
    user_data = c.fetchone()
    conn.close()

    stats = get_user_stats(user_id)

    text = (
        f"👤 <b>Ваш профиль</b>\n\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        f"📛 Имя: {user_data[1] if user_data else '?'}\n"
        f"🔗 Username: @{user_data[0] if user_data else '?'}\n\n"
        f"📊 <b>Статистика:</b>\n"
        f"├ Проектов: {stats['projects']}\n"
        f"├ Заявок подано: {stats['applications']}\n"
        f"└ Проектов где вы админ: {stats['admin_projects']}\n"
    )

    if user_data and user_data[3]:
        text += f"\n📝 <b>О себе:</b>\n{user_data[3]}"

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Редактировать", callback_data='edit_profile')],
        [InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')],
    ])

    if user_data and user_data[4]:
        try:
            await query.edit_message_media(
                media=InputMediaPhoto(media=user_data[4], caption=text, parse_mode='HTML'),
                reply_markup=keyboard
            )
            return
        except:
            pass

    await query.edit_message_text(text, parse_mode='HTML', reply_markup=keyboard)

async def edit_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "✏️ <b>Редактирование профиля</b>\n\n"
        "Вы можете:\n"
        "• Прислать новое фото\n"
        "• Написать новый текст «О себе»\n\n"
        "Просто отправьте фото или сообщение!",
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Назад", callback_data='profile')]
        ])
    )
    context.user_data['editing_profile'] = True

async def save_profile_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not context.user_data.get('editing_profile'):
        return

    conn = db()
    c = conn.cursor()

    if update.message.photo:
        photo_id = update.message.photo[-1].file_id
        c.execute('UPDATE users SET photo_id = ?, updated_at = ? WHERE user_id = ?',
                  (photo_id, datetime.now(), user_id))
        await update.message.reply_text("✅ Фото профиля обновлено!")
    elif update.message.text:
        bio = update.message.text.strip()
        c.execute('UPDATE users SET bio = ?, updated_at = ? WHERE user_id = ?',
                  (bio, datetime.now(), user_id))
        await update.message.reply_text("✅ «О себе» обновлено!")

    conn.commit()
    conn.close()

    context.user_data['editing_profile'] = False
    await update.message.reply_text("Вернитесь в профиль через меню.")

# ─────────────────────────────────────────────
#  ПОДДЕРЖКА
# ─────────────────────────────────────────────
async def support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "💬 <b>Поддержка</b>\n\n"
        "Нужна помощь или есть предложения?\n"
        "Напишите нам, и мы ответим!",
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✏️ Написать в поддержку", callback_data='write_support')],
            [InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')],
        ])
    )

async def write_support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "📝 Напишите ваш запрос или вопрос.\n"
        "Я передам его администраторам.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='support')]
        ])
    )
    context.user_data['writing_support'] = True

async def receive_support_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get('writing_support'):
        return

    user = update.effective_user
    message = update.message.text.strip()
    request_id = str(uuid.uuid4())[:8]

    conn = db()
    c = conn.cursor()
    c.execute('''INSERT INTO support_requests 
                 (id, user_id, username, message, created_at)
                 VALUES (?, ?, ?, ?, ?)''',
              (request_id, user.id, user.username, message, datetime.now()))
    conn.commit()
    conn.close()

    await update.message.reply_text(
        "✅ Ваш запрос отправлен!\n"
        "Мы ответим как можно скорее."
    )

    # Уведомляем админов бота
    conn = db()
    c = conn.cursor()
    c.execute('SELECT user_id FROM bot_admins')
    admins = c.fetchall()
    conn.close()

    for admin in admins:
        try:
            await context.bot.send_message(
                admin[0],
                f"🆕 Новый запрос в поддержку!\n\n"
                f"От: @{user.username}\n"
                f"ID запроса: <code>{request_id}</code>\n"
                f"Сообщение:\n{message}",
                parse_mode='HTML',
                reply_markup=support_admin_reply_keyboard(request_id)
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить админа {admin[0]}: {e}")

    context.user_data['writing_support'] = False

# ─────────────────────────────────────────────
#  АДМИНИСТРИРОВАНИЕ ПРОЕКТОВ
# ─────────────────────────────────────────────
async def my_admins(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    conn = db()
    c = conn.cursor()
    c.execute('''SELECT p.id, p.title, pa.role 
                 FROM project_admins pa
                 JOIN projects p ON pa.project_id = p.id
                 WHERE pa.user_id = ?''', (user_id,))
    admin_projects = c.fetchall()
    conn.close()

    if not admin_projects:
        await query.edit_message_text(
            "👥 Вы не являетесь администратором ни одного проекта.\n\n"
            "Если хотите добавить помощника в свой проект — создайте проект, затем в его настройках нажмите «Админы проекта».",
            reply_markup=main_keyboard()
        )
        return

    text = "👥 <b>Проекты, где вы администратор:</b>\n\n"
    buttons = []
    for proj in admin_projects:
        proj_id, title, role = proj
        role_emoji = "👑" if role == 'owner' else "🛡️"
        buttons.append([InlineKeyboardButton(f"{role_emoji} {title}", callback_data=f'project_{proj_id}')])

    buttons.append([InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')])

    await query.edit_message_text(
        text,
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup(buttons)
    )

async def project_admins_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    project_id = query.data.split('_')[2]
    user_id = query.from_user.id

    if not is_project_owner(project_id, user_id):
        await query.edit_message_text("⛔ Только владелец проекта может управлять администраторами.")
        return

    conn = db()
    c = conn.cursor()
    c.execute('''SELECT u.user_id, u.username, pa.role, u.first_name
                 FROM project_admins pa
                 JOIN users u ON pa.user_id = u.user_id
                 WHERE pa.project_id = ?''', (project_id,))
    admins = c.fetchall()
    conn.close()

    text = f"👥 <b>Администраторы проекта</b>\n\n"
    buttons = []

    for admin in admins:
        admin_id, username, role, name = admin
        role_text = "👑 Владелец" if role == 'owner' else "🛡️ Админ"
        text += f"• {name} (@{username}) — {role_text}\n"

        if role != 'owner' and is_project_owner(project_id, user_id):
            buttons.append([InlineKeyboardButton(f"❌ Удалить @{username}", callback_data=f'remove_admin_{project_id}_{admin_id}')])

    buttons.append([InlineKeyboardButton("➕ Добавить администратора", callback_data=f'add_admin_{project_id}')])
    buttons.append([InlineKeyboardButton("🔙 Назад к проекту", callback_data=f'project_{project_id}')])

    await query.edit_message_text(
        text,
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup(buttons)
    )

async def add_admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    project_id = query.data.split('_')[2]
    context.user_data['adding_admin_to'] = project_id

    await query.edit_message_text(
        "👤 Введите Telegram ID пользователя, которого хотите назначить администратором:\n\n"
        "ℹ️ ID можно узнать у пользователя через @userinfobot",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data=f'project_admins_{project_id}')]
        ])
    )

async def add_admin_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        target_id = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Неверный формат. Введите числовой ID.")
        return

    project_id = context.user_data.get('adding_admin_to')
    if not project_id:
        await update.message.reply_text("❌ Ошибка. Попробуйте снова.")
        return

    # Проверяем, существует ли пользователь
    conn = db()
    c = conn.cursor()
    c.execute('SELECT 1 FROM users WHERE user_id = ?', (target_id,))
    user_exists = c.fetchone()
    conn.close()

    if not user_exists:
        await update.message.reply_text(
            "⚠️ Пользователь не найден в базе.\n"
            "Возможно, он ещё не запускал бота. Попросите его написать /start."
        )
        return

    conn = db()
    c = conn.cursor()
    c.execute('INSERT OR IGNORE INTO project_admins (project_id, user_id, role, added_by, added_at) VALUES (?, ?, ?, ?, ?)',
              (project_id, target_id, 'admin', update.effective_user.id, datetime.now()))
    conn.commit()
    conn.close()

    await update.message.reply_text(
        f"✅ Пользователь {target_id} добавлен как администратор проекта!",
        reply_markup=main_keyboard()
    )

    # Уведомляем нового админа
    try:
        await context.bot.send_message(
            target_id,
            f"🎉 Вы назначены администратором проекта!\n"
            f"Теперь вы можете просматривать и обрабатывать заявки."
        )
    except:
        pass

    context.user_data.pop('adding_admin_to', None)

async def remove_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    parts = query.data.split('_')
    project_id = parts[2]
    admin_id = int(parts[3])

    conn = db()
    c = conn.cursor()
    c.execute('DELETE FROM project_admins WHERE project_id = ? AND user_id = ? AND role != "owner"',
              (project_id, admin_id))
    conn.commit()
    conn.close()

    await query.edit_message_text("✅ Администратор удален.")
    await project_admins_menu(update, context)

# ─────────────────────────────────────────────
#  ГЛОБАЛЬНАЯ АДМИН-ПАНЕЛЬ
# ─────────────────────────────────────────────
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    if not is_bot_admin(user_id):
        await query.edit_message_text("⛔ У вас нет доступа к админ-панели.")
        return

    await query.edit_message_text(
        "⚙️ <b>Панель управления ботом</b>\n\n"
        "Здесь вы можете управлять глобальными настройками бота.",
        parse_mode='HTML',
        reply_markup=admin_panel_keyboard()
    )

async def manage_owners(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not is_bot_admin(query.from_user.id):
        await query.edit_message_text("⛔ Нет доступа.")
        return

    conn = db()
    c = conn.cursor()
    c.execute('SELECT user_id, is_owner FROM bot_admins')
    admins = c.fetchall()
    conn.close()

    text = "👑 <b>Владельцы и администраторы бота:</b>\n\n"
    buttons = []

    for admin_id, is_owner in admins:
        role = "👑 Владелец" if is_owner else "🛡️ Админ"
        text += f"• <code>{admin_id}</code> — {role}\n"
        if not is_owner:
            buttons.append([InlineKeyboardButton(f"❌ Удалить {admin_id}", callback_data=f'remove_bot_admin_{admin_id}')])

    buttons.append([InlineKeyboardButton("➕ Добавить владельца", callback_data='add_bot_owner')])
    buttons.append([InlineKeyboardButton("➕ Добавить администратора", callback_data='add_bot_admin')])
    buttons.append([InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')])

    await query.edit_message_text(
        text,
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup(buttons)
    )

async def add_bot_owner_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "👑 Введите Telegram ID пользователя, которого хотите сделать владельцем бота:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='manage_owners')]
        ])
    )
    context.user_data['adding_bot_owner'] = True

async def add_bot_admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "🛡️ Введите Telegram ID пользователя, которого хотите сделать администратором бота:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='manage_owners')]
        ])
    )
    context.user_data['adding_bot_admin'] = True

async def add_bot_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        target_id = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Неверный формат.")
        return

    is_owner = context.user_data.pop('adding_bot_owner', False)
    is_admin = context.user_data.pop('adding_bot_admin', False)

    if not (is_owner or is_admin):
        return

    conn = db()
    c = conn.cursor()
    c.execute('INSERT OR IGNORE INTO bot_admins (user_id, added_by, added_at, is_owner) VALUES (?, ?, ?, ?)',
              (target_id, update.effective_user.id, datetime.now(), 1 if is_owner else 0))
    conn.commit()
    conn.close()

    role = "владельцем" if is_owner else "администратором"
    await update.message.reply_text(f"✅ Пользователь {target_id} назначен {role} бота!")

    try:
        await context.bot.send_message(
            target_id,
            f"🎉 Вы назначены {role} бота для управления наборами!"
        )
    except:
        pass

async def remove_bot_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = int(query.data.split('_')[3])
    current_user = query.from_user.id

    # Нельзя удалить самого себя из админов если ты не владелец? Проверим
    conn = db()
    c = conn.cursor()
    c.execute('DELETE FROM bot_admins WHERE user_id = ? AND user_id != ?', (user_id, current_user))
    conn.commit()
    conn.close()

    await query.edit_message_text("✅ Администратор удален.")

async def global_blacklist_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    conn = db()
    c = conn.cursor()
    c.execute('SELECT user_id, username, reason, blocked_at FROM global_blacklist ORDER BY blocked_at DESC')
    blocked = c.fetchall()
    conn.close()

    text = "🚫 <b>Глобальный черный список</b>\n\n"
    if blocked:
        for b in blocked[:20]:
            text += f"• <code>{b[0]}</code> (@{b[1]}) — {b[2][:30]}\n"
    else:
        text += "Список пуст."

    buttons = [
        [InlineKeyboardButton("🚫 Заблокировать пользователя", callback_data='block_global_start')],
        [InlineKeyboardButton("✅ Разблокировать пользователя", callback_data='unblock_global_start')],
        [InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')],
    ]

    await query.edit_message_text(text, parse_mode='HTML', reply_markup=InlineKeyboardMarkup(buttons))

async def block_global_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "🚫 Введите ID пользователя и причину блокировки через пробел:\n"
        "Пример: <code>123456789 Спам в боте</code>",
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='global_blacklist')]
        ])
    )
    context.user_data['blocking_global'] = True

async def block_global_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    parts = text.split(' ', 1)

    if len(parts) < 2:
        await update.message.reply_text("❌ Укажите ID и причину.")
        return

    try:
        target_id = int(parts[0])
        reason = parts[1]
    except ValueError:
        await update.message.reply_text("❌ Неверный формат ID.")
        return

    conn = db()
    c = conn.cursor()
    c.execute('SELECT username FROM users WHERE user_id = ?', (target_id,))
    user_data = c.fetchone()
    username = user_data[0] if user_data else f"user{target_id}"

    c.execute('INSERT OR REPLACE INTO global_blacklist (user_id, username, reason, blocked_by, blocked_at) VALUES (?, ?, ?, ?, ?)',
              (target_id, username, reason, update.effective_user.id, datetime.now()))
    conn.commit()
    conn.close()

    await update.message.reply_text(f"✅ Пользователь <code>{target_id}</code> заблокирован.\nПричина: {reason}", parse_mode='HTML')

    try:
        await context.bot.send_message(target_id, f"⛔ Вы заблокированы в боте.\nПричина: {reason}")
    except:
        pass

    context.user_data.pop('blocking_global', None)

async def unblock_global_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "✅ Введите ID пользователя для разблокировки:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='global_blacklist')]
        ])
    )
    context.user_data['unblocking_global'] = True

async def unblock_global_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        target_id = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Неверный формат.")
        return

    conn = db()
    c = conn.cursor()
    c.execute('DELETE FROM global_blacklist WHERE user_id = ?', (target_id,))
    conn.commit()
    conn.close()

    await update.message.reply_text(f"✅ Пользователь <code>{target_id}</code> разблокирован.", parse_mode='HTML')
    context.user_data.pop('unblocking_global', None)

async def support_requests(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    conn = db()
    c = conn.cursor()
    c.execute('SELECT id, user_id, username, message, status, created_at FROM support_requests WHERE status = "pending" ORDER BY created_at')
    requests = c.fetchall()
    conn.close()

    if not requests:
        await query.edit_message_text(
            "📋 Нет активных запросов в поддержку.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')]
            ])
        )
        return

    text = "📋 <b>Запросы в поддержку:</b>\n\n"
    buttons = []

    for req in requests:
        req_id, user_id, username, message, status, created = req
        text += f"• <b>@{username}</b> — {created[:16]}\n"
        text += f"<code>{message[:100]}</code>\n\n"
        buttons.append([InlineKeyboardButton(f"✏️ Ответить на запрос от @{username}", callback_data=f'reply_support_{req_id}')])

    buttons.append([InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')])

    await query.edit_message_text(text, parse_mode='HTML', reply_markup=InlineKeyboardMarkup(buttons))

async def reply_to_support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    request_id = query.data.split('_')[2]
    context.user_data['replying_to_support'] = request_id

    await query.edit_message_text(
        "💬 Введите ваш ответ на запрос:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='support_requests')]
        ])
    )

async def send_support_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    request_id = context.user_data.get('replying_to_support')
    if not request_id:
        return

    reply = update.message.text.strip()

    conn = db()
    c = conn.cursor()
    c.execute('SELECT user_id, message FROM support_requests WHERE id = ?', (request_id,))
    req_data = c.fetchone()
    c.execute('UPDATE support_requests SET status = "replied", admin_reply = ?, replied_at = ?, replied_by = ? WHERE id = ?',
              (reply, datetime.now(), update.effective_user.id, request_id))
    conn.commit()
    conn.close()

    if req_data:
        user_id = req_data[0]
        original_msg = req_data[1]
        try:
            await context.bot.send_message(
                user_id,
                f"💬 <b>Ответ на ваш запрос:</b>\n\n{reply}\n\n"
                f"Если остались вопросы — можете написать снова.",
                parse_mode='HTML'
            )
        except:
            pass

    await update.message.reply_text("✅ Ответ отправлен пользователю!")
    context.user_data.pop('replying_to_support', None)

async def search_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "🔍 Введите ID пользователя для поиска:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')]
        ])
    )
    context.user_data['searching_user'] = True

async def show_user_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        target_id = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Неверный формат.")
        return

    conn = db()
    c = conn.cursor()
    c.execute('SELECT username, first_name, last_name, bio, created_at FROM users WHERE user_id = ?', (target_id,))
    user_data = c.fetchone()

    stats = get_user_stats(target_id)

    c.execute('SELECT COUNT(*) FROM applications WHERE user_id = ? AND status = "pending"', (target_id,))
    pending_apps = c.fetchone()[0]

    c.execute('SELECT 1 FROM global_blacklist WHERE user_id = ?', (target_id,))
    is_banned = c.fetchone() is not None
    conn.close()

    if user_data:
        text = (
            f"🔍 <b>Информация о пользователе</b>\n\n"
            f"🆔 ID: <code>{target_id}</code>\n"
            f"📛 Имя: {user_data[1]} {user_data[2] or ''}\n"
            f"🔗 Username: @{user_data[0] or '?'}\n"
            f"📅 Регистрация: {user_data[4][:10] if user_data[4] else '?'}\n\n"
            f"📊 Статистика:\n"
            f"├ Проектов: {stats['projects']}\n"
            f"├ Заявок подано: {stats['applications']}\n"
            f"└ Ожидает рассмотрения: {pending_apps}\n\n"
            f"🚫 В ЧС: {'Да' if is_banned else 'Нет'}\n"
        )
        if user_data[3]:
            text += f"\n📝 О себе:\n{user_data[3]}"
    else:
        text = f"⚠️ Пользователь <code>{target_id}</code> не найден в базе."

    buttons = []
    if not is_banned:
        buttons.append([InlineKeyboardButton("🚫 Заблокировать", callback_data=f'ban_user_{target_id}')])
    else:
        buttons.append([InlineKeyboardButton("✅ Разблокировать", callback_data=f'unban_user_{target_id}')])
    buttons.append([InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')])

    await update.message.reply_text(text, parse_mode='HTML', reply_markup=InlineKeyboardMarkup(buttons))

    context.user_data.pop('searching_user', None)

async def bot_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    conn = db()
    c = conn.cursor()
    c.execute('SELECT COUNT(*) FROM users')
    total_users = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM projects')
    total_projects = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM applications')
    total_apps = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM applications WHERE status = "pending"')
    pending_apps = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM support_requests WHERE status = "pending"')
    pending_support = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM global_blacklist')
    banned_users = c.fetchone()[0]
    conn.close()

    text = (
        f"📊 <b>Статистика бота</b>\n\n"
        f"👥 Всего пользователей: {total_users}\n"
        f"📁 Всего проектов: {total_projects}\n"
        f"📋 Всего заявок: {total_apps}\n"
        f"├ Ожидают: {pending_apps}\n"
        f"├ Одобрено: {total_apps - pending_apps}\n"
        f"└ Отклонено: 0\n\n"
        f"💬 Запросов в поддержку: {pending_support}\n"
        f"🚫 В черном списке: {banned_users}\n"
    )

    await query.edit_message_text(text, parse_mode='HTML', reply_markup=admin_panel_keyboard())

async def back_to_main(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = query.from_user
    welcome_text = (
        f"✨ Привет, {user.first_name}! ✨\n\n"
        "Я помогу тебе создавать наборы людей в твои проекты.\n"
        "Тут можно набирать как обычных участников, так и модераторов.\n\n"
        "👇 Выбирай действие на кнопках ниже:"
    )

    await query.edit_message_text(welcome_text, reply_markup=main_keyboard())

# ─────────────────────────────────────────────
#  APPLICATION REVIEW HANDLERS
# ─────────────────────────────────────────────
async def approve_application(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    app_id = query.data.split('_')[2]

    conn = db()
    c = conn.cursor()
    c.execute('SELECT project_id, user_id, username FROM applications WHERE id = ?', (app_id,))
    app = c.fetchone()

    if not app:
        await query.edit_message_text("❌ Заявка не найдена.")
        return

    project_id, user_id, username = app

    # Получаем ссылку на чат из проекта
    c.execute('SELECT chat_link, title FROM projects WHERE id = ?', (project_id,))
    project = c.fetchone()
    chat_link = project[0] if project else None
    project_title = project[1] if project else "проект"

    c.execute('UPDATE applications SET status = "approved", reviewed_by = ?, updated_at = ? WHERE id = ?',
              (query.from_user.id, datetime.now(), app_id))
    conn.commit()
    conn.close()

    # Уведомляем кандидата
    try:
        msg = f"🎉 Поздравляем! Ваша заявка в проект «{project_title}» одобрена!\n\n"
        if chat_link:
            msg += f"🔗 Присоединяйтесь: {chat_link}"
        await context.bot.send_message(user_id, msg)
    except Exception as e:
        logger.warning(f"Не удалось уведомить {user_id}: {e}")

    await query.edit_message_text("✅ Заявка одобрена!")

async def reject_application(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    app_id = query.data.split('_')[2]
    await query.edit_message_text(
        "❌ Введите причину отклонения (или отправьте «нет»):",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='back_to_main')]
        ])
    )
    context.user_data['rejecting_app'] = app_id

async def reject_application_reason(update: Update, context: ContextTypes.DEFAULT_TYPE):
    app_id = context.user_data.get('rejecting_app')
    if not app_id:
        return

    reason = update.message.text.strip()
    if reason.lower() == 'нет':
        reason = "Без указания причины"

    conn = db()
    c = conn.cursor()
    c.execute('SELECT project_id, user_id, username, project_id FROM applications WHERE id = ?', (app_id,))
    app = c.fetchone()

    if app:
        project_id, user_id, username, _ = app
        c.execute('SELECT title FROM projects WHERE id = ?', (project_id,))
        project = c.fetchone()
        project_title = project[0] if project else "проект"

        c.execute('UPDATE applications SET status = "rejected", admin_comment = ?, reviewed_by = ?, updated_at = ? WHERE id = ?',
                  (reason, update.effective_user.id, datetime.now(), app_id))
        conn.commit()

        try:
            await context.bot.send_message(
                user_id,
                f"❌ Ваша заявка в проект «{project_title}» отклонена.\nПричина: {reason}"
            )
        except:
            pass

    conn.close()
    await update.message.reply_text("❌ Заявка отклонена!")
    context.user_data.pop('rejecting_app', None)

async def comment_on_application(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    app_id = query.data.split('_')[2]
    await query.edit_message_text(
        "💬 Введите комментарий для кандидата (он получит его вместе с решением):\n\n"
        "Затем нажмите «Одобрить» или «Отклонить» в том же сообщении.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Отмена", callback_data='back_to_main')]
        ])
    )
    context.user_data['commenting_app'] = app_id

async def send_application_decision(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Эта функция будет вызываться после ввода комментария
    pass

# ─────────────────────────────────────────────
#  ЗАПУСК И НАСТРОЙКА
# ─────────────────────────────────────────────
def main():
    init_db()

    app = Application.builder().token(TOKEN).build()

    # ConversationHandler для создания проекта
    create_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(create_project_type, pattern='^project_type_')],
        states={
            WAITING_PROJECT_TITLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_project_title)],
            WAITING_PROJECT_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_project_desc)],
            WAITING_PROJECT_MEDIA: [
                MessageHandler(filters.PHOTO | filters.VIDEO, receive_project_media),
                CallbackQueryHandler(skip_media, pattern='^skip_media$'),
            ],
            WAITING_PROJECT_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_project_link)],
        },
        fallbacks=[CommandHandler('start', start)],
        per_message=False
    )

    # ConversationHandler для сохранения шаблона модераторов
    template_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.TEXT & ~filters.COMMAND, save_project_template)],
        states={},
        fallbacks=[CommandHandler('start', start)],
        per_message=False
    )

    # ConversationHandler для подачи заявки
    app_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.TEXT & ~filters.COMMAND, receive_application)],
        states={},
        fallbacks=[CommandHandler('start', start)],
        per_message=False
    )

    app.add_handler(CommandHandler("start", start))

    # Основные колбэки
    app.add_handler(CallbackQueryHandler(create_project_start, pattern='^create_project$'))
    app.add_handler(CallbackQueryHandler(my_projects, pattern='^my_projects$'))
    app.add_handler(CallbackQueryHandler(profile, pattern='^profile$'))
    app.add_handler(CallbackQueryHandler(support, pattern='^support$'))
    app.add_handler(CallbackQueryHandler(my_admins, pattern='^my_admins$'))
    app.add_handler(CallbackQueryHandler(admin_panel, pattern='^admin_panel$'))
    app.add_handler(CallbackQueryHandler(back_to_main, pattern='^back_to_main$'))

    # Управление проектами
    app.add_handler(CallbackQueryHandler(show_project, pattern='^project_'))
    app.add_handler(CallbackQueryHandler(project_applications, pattern='^project_apps_'))
    app.add_handler(CallbackQueryHandler(application_detail, pattern='^app_detail_'))
    app.add_handler(CallbackQueryHandler(project_admins_menu, pattern='^project_admins_'))
    app.add_handler(CallbackQueryHandler(add_admin_start, pattern='^add_admin_'))
    app.add_handler(CallbackQueryHandler(remove_admin, pattern='^remove_admin_'))

    # Рецензирование заявок
    app.add_handler(CallbackQueryHandler(approve_application, pattern='^app_approve_'))
    app.add_handler(CallbackQueryHandler(reject_application, pattern='^app_reject_'))
    app.add_handler(CallbackQueryHandler(comment_on_application, pattern='^app_comment_'))

    # Профиль
    app.add_handler(CallbackQueryHandler(edit_profile, pattern='^edit_profile$'))
    app.add_handler(CallbackQueryHandler(write_support, pattern='^write_support$'))

    # Админ-панель
    app.add_handler(CallbackQueryHandler(manage_owners, pattern='^manage_owners$'))
    app.add_handler(CallbackQueryHandler(add_bot_owner_start, pattern='^add_bot_owner$'))
    app.add_handler(CallbackQueryHandler(add_bot_admin_start, pattern='^add_bot_admin$'))
    app.add_handler(CallbackQueryHandler(remove_bot_admin, pattern='^remove_bot_admin_'))
    app.add_handler(CallbackQueryHandler(global_blacklist_menu, pattern='^global_blacklist$'))
    app.add_handler(CallbackQueryHandler(block_global_start, pattern='^block_global_start$'))
    app.add_handler(CallbackQueryHandler(unblock_global_start, pattern='^unblock_global_start$'))
    app.add_handler(CallbackQueryHandler(support_requests, pattern='^support_requests$'))
    app.add_handler(CallbackQueryHandler(reply_to_support, pattern='^reply_support_'))
    app.add_handler(CallbackQueryHandler(search_user, pattern='^search_user$'))
    app.add_handler(CallbackQueryHandler(bot_stats, pattern='^bot_stats$'))

    # Обработчики сообщений
    app.add_handler(create_conv)
    app.add_handler(template_conv)
    app.add_handler(app_conv)
    app.add_handler(CallbackQueryHandler(skip_template, pattern='^skip_template_'))
    app.add_handler(CallbackQueryHandler(cancel_application, pattern='^cancel_application$'))

    # Сообщения для профиля и поддержки
    app.add_handler(MessageHandler(filters.PHOTO, save_profile_update))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_support_message))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, add_admin_confirm))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, add_bot_user))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, block_global_confirm))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unblock_global_confirm))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, send_support_reply))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, show_user_info))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, reject_application_reason))

    print("🤖 Бот запущен и готов к работе!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == '__main__':
    main()