import asyncio
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Optional, Tuple

from aiogram import Bot, Dispatcher, Router
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, Message
from aiogram.filters import Command
from aiogram.exceptions import TelegramAPIError
from aiogram.client.session.aiohttp import AiohttpSession

import config
from database import Gift, ProfitAnalysis

logger = logging.getLogger(__name__)

AVAILABLE_SETTINGS = {
    'min_profit_percent': {'label': '💰 Мин. профит', 'min': 5, 'max': 100, 'step': 5, 'suffix': '%', 'default': '20'},
    'max_price_ton': {'label': '🏷 Макс. цена', 'min': 1, 'max': 500, 'step': 5, 'suffix': ' TON', 'default': '40'},
    'max_risk_score': {'label': '⚠️ Макс. риск', 'min': 0, 'max': 100, 'step': 5, 'suffix': '', 'default': '50'},
    'scan_interval_seconds': {'label': '🔄 Интервал скана', 'min': 1, 'max': 60, 'step': 1, 'suffix': 'с', 'default': '5'},
    'sales_history_days': {'label': '📊 Глубина истории', 'min': 7, 'max': 180, 'step': 7, 'suffix': 'дн', 'default': '60'},
    'min_sales_required': {'label': '📋 Мин. продаж', 'min': 1, 'max': 20, 'step': 1, 'suffix': '', 'default': '3'},
    'max_cheaper_nfts': {'label': '🎯 Конкуренты макс.', 'min': 0, 'max': 20, 'step': 1, 'suffix': '', 'default': '2'},
    'max_parallel_analyses': {'label': '⚡ Паралл. анализ', 'min': 1, 'max': 10, 'step': 1, 'suffix': '', 'default': '3'},
    'scan_limit': {'label': '🔍 Лимит скана', 'min': 50, 'max': 1000, 'step': 50, 'suffix': '', 'default': '500'},
}

class TelegramNotifier:
    def __init__(self, nft_bot=None):
        if not config.TELEGRAM_BOT_TOKEN:
            raise ValueError("TELEGRAM_BOT_TOKEN not configured in config.py")
        if not config.TELEGRAM_CHAT_ID:
            raise ValueError("TELEGRAM_CHAT_ID not configured in config.py")

        proxy = getattr(config, 'TELEGRAM_PROXY', '').strip()
        if proxy:
            session = AiohttpSession(proxy=proxy)
            self.bot = Bot(token=config.TELEGRAM_BOT_TOKEN, session=session)
            logger.info(f"Using Telegram proxy: {proxy}")
        else:
            self.bot = Bot(token=config.TELEGRAM_BOT_TOKEN)
        self.user_id = config.TELEGRAM_CHAT_ID
        self.nft_bot = nft_bot
        self.dp = Dispatcher()
        self.router = Router()

        self._register_handlers()
        self.dp.include_router(self.router)

        logger.info("TelegramNotifier initialized with interactive menu")

    def _register_handlers(self):
        self.router.message.register(self.cmd_start, Command("start"))
        self.router.message.register(self.cmd_menu, Command("menu"))
        self.router.message.register(self.log_all_messages)

        self.router.callback_query.register(
            self.handle_menu, lambda c: c.data and c.data.startswith("menu:")
        )
        self.router.callback_query.register(
            self.handle_scan_control, lambda c: c.data in ("scan:start", "scan:stop")
        )
        self.router.callback_query.register(
            self.handle_setting_change, lambda c: c.data and c.data.startswith("set:")
        )
        self.router.callback_query.register(
            self.handle_stats, lambda c: c.data == "stats:show"
        )
        self.router.callback_query.register(
            self.handle_finds, lambda c: c.data == "finds:show"
        )
        self.router.callback_query.register(
            self.handle_help, lambda c: c.data == "help:show"
        )
        self.router.callback_query.register(
            self.handle_copy_mint, lambda c: c.data and c.data.startswith("copy_mint")
        )

    def _get_current_settings(self) -> dict:
        db_settings = {}
        if self.nft_bot and hasattr(self.nft_bot, 'db'):
            db_settings = self.nft_bot.db.get_all_settings()
        settings = {}
        for key, meta in AVAILABLE_SETTINGS.items():
            raw = db_settings.get(key)
            if raw is not None:
                try:
                    settings[key] = int(raw)
                except ValueError:
                    settings[key] = int(meta['default'])
            else:
                settings[key] = int(meta['default'])
        return settings

    def _build_main_menu(self, is_scanning: bool) -> InlineKeyboardMarkup:
        scan_btn = "⏹ Остановить" if is_scanning else "▶️ Запустить"
        scan_cb = "scan:stop" if is_scanning else "scan:start"
        status = "🟢 Работаю" if is_scanning else "🔴 Остановлен"

        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"{scan_btn} сканирование", callback_data=scan_cb)],
            [InlineKeyboardButton(text="📊 Статистика", callback_data="stats:show"),
             InlineKeyboardButton(text="⚙️ Настройки", callback_data="menu:settings")],
            [InlineKeyboardButton(text="📋 Последние находки", callback_data="finds:show")],
            [InlineKeyboardButton(text="🆘 Помощь", callback_data="help:show")],
            [InlineKeyboardButton(text=f"Статус: {status}", callback_data="menu:main")],
        ])

    def _build_settings_menu(self, settings: dict, page: int = 0) -> InlineKeyboardMarkup:
        keys = list(AVAILABLE_SETTINGS.keys())
        per_page = 5
        total_pages = (len(keys) + per_page - 1) // per_page
        start_idx = page * per_page
        page_keys = keys[start_idx:start_idx + per_page]

        keyboard = []
        for key in page_keys:
            meta = AVAILABLE_SETTINGS[key]
            val = settings.get(key, int(meta['default']))
            keyboard.append([
                InlineKeyboardButton(text=f"{meta['label']}: {val}{meta['suffix']}", callback_data="menu:nop"),
            ])
            keyboard.append([
                InlineKeyboardButton(text="➖", callback_data=f"set:{key}:-"),
                InlineKeyboardButton(text=f"{val}", callback_data="menu:nop"),
                InlineKeyboardButton(text="➕", callback_data=f"set:{key}:+"),
            ])

        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="◀️ Назад", callback_data=f"menu:settings_p{page - 1}"))
        if page < total_pages - 1:
            nav_row.append(InlineKeyboardButton(text="Вперёд ▶️", callback_data=f"menu:settings_p{page + 1}"))
        if nav_row:
            keyboard.append(nav_row)

        keyboard.append([InlineKeyboardButton(text="🔙 Главное меню", callback_data="menu:main")])
        return InlineKeyboardMarkup(inline_keyboard=keyboard)

    async def log_all_messages(self, message: Message):
        logger.info(f"Received message: '{message.text}' from user {message.from_user.id}")

    async def cmd_start(self, message: Message):
        try:
            user_id = str(message.from_user.id)
            logger.info(f"Received /start from user {user_id} (configured: {self.user_id})")
            if user_id != str(self.user_id):
                await message.answer("❌ У вас нет доступа к этому боту.")
                return
            is_scanning = self.nft_bot and getattr(self.nft_bot, 'scanning_enabled', False)
            keyboard = self._build_main_menu(is_scanning)
            await message.answer(
                "<b>🤖 NFT Gift Bot</b>\n\n"
                "Управляйте ботом через кнопки ниже:\n"
                "• ▶️ Запустить сканирование рынка\n"
                "• ⚙️ Настроить параметры поиска\n"
                "• 📊 Посмотреть статистику\n\n"
                "<i>Бот ищет NFT дешевле рыночной цены и присылает уведомления о профитных сделках.</i>",
                parse_mode="HTML",
                reply_markup=keyboard
            )
        except Exception as e:
            logger.error(f"Error in cmd_start: {e}", exc_info=True)
            try:
                await message.answer("❌ Произошла внутренняя ошибка бота.")
            except:
                pass

    async def cmd_menu(self, message: Message):
        try:
            if str(message.from_user.id) != str(self.user_id):
                return
            is_scanning = self.nft_bot and getattr(self.nft_bot, 'scanning_enabled', False)
            keyboard = self._build_main_menu(is_scanning)
            await message.answer("🏠 Главное меню:", reply_markup=keyboard)
        except Exception as e:
            logger.error(f"Error in cmd_menu: {e}", exc_info=True)

    async def handle_menu(self, callback: CallbackQuery):
        if str(callback.from_user.id) != str(self.user_id):
            await callback.answer("Нет доступа", show_alert=True)
            return
        data = callback.data
        await callback.answer()

        if data == "menu:main":
            is_scanning = self.nft_bot and getattr(self.nft_bot, 'scanning_enabled', False)
            keyboard = self._build_main_menu(is_scanning)
            await callback.message.edit_text("🏠 <b>Главное меню</b>", parse_mode="HTML", reply_markup=keyboard)

        elif data == "menu:settings":
            settings = self._get_current_settings()
            keyboard = self._build_settings_menu(settings, page=0)
            await callback.message.edit_text(
                "<b>⚙️ Настройки</b>\n\n"
                "Используйте ➕/➖ для изменения параметров:\n"
                "<i>Изменения применяются сразу</i>",
                parse_mode="HTML", reply_markup=keyboard
            )

        elif data.startswith("menu:settings_p"):
            page = int(data.split("_p")[1])
            settings = self._get_current_settings()
            keyboard = self._build_settings_menu(settings, page=page)
            await callback.message.edit_text(
                "<b>⚙️ Настройки</b> (страница {}/{})".format(page + 1, (len(AVAILABLE_SETTINGS) + 4) // 5),
                parse_mode="HTML", reply_markup=keyboard
            )

    async def handle_scan_control(self, callback: CallbackQuery):
        if str(callback.from_user.id) != str(self.user_id):
            await callback.answer("Нет доступа", show_alert=True)
            return
        await callback.answer()

        if callback.data == "scan:start":
            if self.nft_bot:
                await self.nft_bot.start_scanning()
            scanned = getattr(self.nft_bot, 'stats', {}).get('total_scanned', 0)
            await callback.message.edit_text(
                f"<b>▶️ Сканирование запущено!</b>\n\n"
                f"Бот ищет профитные NFT на Portals.gift.\n"
                f"Уже просканировано: {scanned} NFT\n\n"
                f"<i>Уведомления будут приходить в этот чат.</i>",
                parse_mode="HTML",
                reply_markup=self._build_main_menu(True)
            )

        elif callback.data == "scan:stop":
            if self.nft_bot:
                await self.nft_bot.stop_scanning()
            await callback.message.edit_text(
                "<b>⏹ Сканирование остановлено</b>\n\n"
                "Бот больше не сканирует рынок.\n"
                "Нажмите «▶️ Запустить» чтобы продолжить.",
                parse_mode="HTML",
                reply_markup=self._build_main_menu(False)
            )

    async def handle_setting_change(self, callback: CallbackQuery):
        if str(callback.from_user.id) != str(self.user_id):
            await callback.answer("Нет доступа", show_alert=True)
            return

        parts = callback.data.split(":")
        if len(parts) != 3:
            await callback.answer("Ошибка", show_alert=True)
            return

        key, direction = parts[1], parts[2]
        if key not in AVAILABLE_SETTINGS:
            await callback.answer("Неизвестный параметр", show_alert=True)
            return

        meta = AVAILABLE_SETTINGS[key]
        settings = self._get_current_settings()
        current = settings.get(key, int(meta['default']))

        if direction == "+":
            new_val = min(current + meta['step'], meta['max'])
        else:
            new_val = max(current - meta['step'], meta['min'])

        if new_val == current:
            await callback.answer(f"Уже {new_val}{meta['suffix']}", show_alert=False)
            return

        if self.nft_bot and hasattr(self.nft_bot, 'db'):
            self.nft_bot.db.update_setting(key, str(new_val))
            if hasattr(self.nft_bot, 'load_settings_from_db'):
                self.nft_bot.load_settings_from_db()

        await callback.answer(f"{meta['label']}: {new_val}{meta['suffix']}", show_alert=False)

        settings[key] = new_val
        page = 0
        await callback.message.edit_text(
            "<b>⚙️ Настройки</b>\n\n"
            f"{meta['label']}: {new_val}{meta['suffix']} ✓",
            parse_mode="HTML",
            reply_markup=self._build_settings_menu(settings, page)
        )

    async def handle_stats(self, callback: CallbackQuery):
        if str(callback.from_user.id) != str(self.user_id):
            await callback.answer("Нет доступа", show_alert=True)
            return
        await callback.answer()

        stats = getattr(self.nft_bot, 'stats', {})
        if not stats:
            await callback.message.edit_text(
                "📊 <b>Статистика</b>\n\n"
                "Нет данных. Запустите сканирование.",
                parse_mode="HTML",
                reply_markup=self._build_main_menu(False)
            )
            return

        uptime = stats.get('uptime_seconds', 0)
        uptime_str = f"{uptime / 3600:.1f}ч" if uptime > 0 else "0ч"
        total_found = stats.get('total_found', 0)
        total_scanned = stats.get('total_scanned', 0)
        duplicates = stats.get('total_duplicates', 0)
        cycles = stats.get('cycles_completed', 0)
        errors = stats.get('total_errors', 0)
        notif_success = stats.get('successful_notifications', 0)
        notif_total = stats.get('total_notifications', 0)
        notif_rate = (notif_success / max(1, notif_total)) * 100

        text = (
            f"<b>📊 Статистика</b>\n\n"
            f"⏱ Аптайм: {uptime_str}\n"
            f"🔄 Циклов: {cycles}\n"
            f"🔍 Просканировано: {total_scanned}\n"
            f"♻️ Дубликатов: {duplicates}\n"
            f"🎯 Найдено профитов: {total_found}\n"
            f"📨 Уведомлений: {notif_success}/{notif_total} ({notif_rate:.0f}%)\n"
            f"❌ Ошибок: {errors}"
        )

        try:
            if self.nft_bot and hasattr(self.nft_bot, 'db'):
                db_stats = self.nft_bot.db.get_statistics()
                text += f"\n💾 В БД: {db_stats.get('total_gifts', 0)} NFT"
        except:
            pass

        is_scanning = self.nft_bot and getattr(self.nft_bot, 'scanning_enabled', False)
        keyboard = self._build_main_menu(is_scanning)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)

    async def handle_finds(self, callback: CallbackQuery):
        if str(callback.from_user.id) != str(self.user_id):
            await callback.answer("Нет доступа", show_alert=True)
            return
        await callback.answer()

        recent = getattr(self.nft_bot, 'recent_finds', [])
        if not recent:
            text = "<b>📋 Последние находки</b>\n\nПока нет найденных профитов."
        else:
            text = "<b>📋 Последние находки</b>\n\n"
            for i, find in enumerate(recent[-10:], 1):
                text += (
                    f"{i}. <b>{find.get('name', '?')}</b> #{find.get('number', '?')}\n"
                    f"   💰 {find.get('price', 0):.2f} TON → 🎯 {find.get('target', 0):.2f} TON\n"
                    f"   📈 {find.get('roi', 0):.1f}% | {find.get('strategy', '?')}\n\n"
                )

        is_scanning = self.nft_bot and getattr(self.nft_bot, 'scanning_enabled', False)
        keyboard = self._build_main_menu(is_scanning)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)

    async def handle_help(self, callback: CallbackQuery):
        if str(callback.from_user.id) != str(self.user_id):
            await callback.answer("Нет доступа", show_alert=True)
            return
        await callback.answer()

        text = (
            "<b>🆘 Помощь</b>\n\n"
            "<b>Как это работает:</b>\n"
            "1️⃣ Бот сканирует маркетплейс Portals.gift\n"
            "2️⃣ Находит NFT дешевле рыночной цены\n"
            "3️⃣ Присылает уведомление со ссылкой на покупку\n\n"
            "<b>Стратегии поиска:</b>\n"
            "• <b>Арбитраж модели</b> — самая дешёвая NFT → продажа по средней\n"
            "• <b>Премиум фон</b> — редкий фон по цене ниже ожидаемой\n"
            "• <b>Монохром</b> — совпадение цвета модели и фона\n"
            "• <b>Особые номера</b> — #0, #69, палиндромы и т.д.\n\n"
            "<b>Кнопки в уведомлении:</b>\n"
            "• 🛒 <b>Купить</b> — открыть в Portals для покупки\n"
            "• 📋 <b>Копировать ID</b> — скопировать номер NFT\n\n"
            "<b>Требуется обновить токен Portals?</b>\n"
            "Откройте web.telegram.org → Portals → DevTools (F12)\n"
            "→ Network → скопируйте Authorization header\n"
            "Отправьте его сюда: /set_token <токен>"
        )

        is_scanning = self.nft_bot and getattr(self.nft_bot, 'scanning_enabled', False)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=self._build_main_menu(is_scanning))

    async def handle_copy_mint(self, callback: CallbackQuery):
        try:
            mint_number = callback.data.split(":")[1]
            await callback.answer(f"Mint #{mint_number}", show_alert=True)
        except IndexError:
            await callback.answer("❌ Ошибка", show_alert=True)

    async def send_opportunity_alert(
        self,
        gift: Gift,
        analysis: ProfitAnalysis,
        ton_usd: float,
        sales_history: Optional[List[Dict]] = None,
        extra: Optional[Dict] = None
    ) -> bool:
        try:
            model, backdrop, symbol = self._extract_attributes(gift.attributes)
            buy_usd = gift.price * ton_usd
            target_usd = analysis.target_price * ton_usd
            profit_usd = analysis.profit_ton * ton_usd
            sales_info = self._build_sales_info(sales_history)
            special_type = self._get_special_type_indicator(analysis.strategy)

            model_str = model or "Unknown"
            backdrop_str = backdrop or "Unknown"
            attr_line = f"{special_type} {model_str} + {backdrop_str}" if special_type else f"{model_str} + {backdrop_str}"

            risk_text = "Низкий" if analysis.risk_score < 30 else "Средний" if analysis.risk_score < 60 else "Высокий"

            floor_text = ""
            if extra:
                floor = extra.get('model_floor')
                if floor:
                    floor_text = f"\n  • Floor модели: {floor:.2f} TON"
                similar = extra.get('similar_count')
                if similar is not None:
                    floor_text += f"\n  • Похожих NFT: {similar}"

            message = (
                f"<b>🎯 ПРОФИТНАЯ НАХОДКА</b>\n\n"
                f"<b>📦 {gift.name}</b> #{gift.number}\n"
                f"{attr_line}\n\n"
                f"💰 <b>Цена:</b> {gift.price:.2f} TON (${buy_usd:.2f})\n"
                f"🎯 <b>Цель:</b> {analysis.target_price:.2f} TON (${target_usd:.2f})\n"
                f"💎 <b>Профит:</b> {analysis.profit_ton:.2f} TON (${profit_usd:.2f})\n"
                f"📈 <b>ROI:</b> {analysis.profit_percent:.1f}%\n"
                f"⚡ <b>Стратегия:</b> {analysis.strategy}\n"
                f"🛡 <b>Риск:</b> {risk_text} ({analysis.risk_score:.0f}%)\n"
                f"⭐ <b>Уверенность:</b> {analysis.confidence:.0%}\n"
                f"{'📊 <b>Продажи:</b>' + sales_info if sales_info else ''}"
                f"{floor_text}\n\n"
                f"🧠 {analysis.reasoning}\n\n"
                f"<b>ID:</b> <code>{gift.id}</code>"
            )

            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text="🛒 Купить на Portals",
                    url=f"https://t.me/portals/market?startapp=gift_{gift.id}_gkal9v"
                )],
                [InlineKeyboardButton(
                    text="📋 Копировать ID",
                    callback_data=f"copy_mint:{gift.number}"
                )]
            ])

            await self.bot.send_message(
                chat_id=self.user_id,
                text=message,
                parse_mode="HTML",
                reply_markup=keyboard,
                disable_web_page_preview=True
            )

            logger.info(f"Sent opportunity alert: {gift.name} #{gift.number}")
            return True

        except TelegramAPIError as e:
            logger.error(f"Telegram API error: {e}")
            return False
        except Exception as e:
            logger.error(f"Error sending notification: {e}", exc_info=True)
            return False

    def _extract_attributes(self, attributes: List[Dict]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        model, backdrop, symbol = None, None, None
        for attr in attributes:
            attr_type = attr.get('type')
            value = attr.get('value')
            if attr_type == 'model':
                model = value
            elif attr_type == 'backdrop':
                backdrop = value
            elif attr_type == 'symbol':
                symbol = value
        return model, backdrop, symbol

    def _build_sales_info(self, sales_history: Optional[List[Dict]]) -> str:
        if not sales_history:
            return ""
        try:
            prices = [s['price'] for s in sales_history if 'price' in s]
            if not prices:
                return ""
            avg_price = sum(prices) / len(prices)
            cutoff_date = datetime.now(timezone.utc) - timedelta(days=14)
            recent_count = 0
            for sale in sales_history:
                if 'date' not in sale:
                    continue
                sale_date = sale['date']
                if sale_date.tzinfo is None:
                    sale_date = sale_date.replace(tzinfo=timezone.utc)
                if sale_date >= cutoff_date:
                    recent_count += 1
            min_p = min(prices)
            max_p = max(prices)
            return (
                f"\n  • Всего: {len(sales_history)} | {recent_count} за 14дн\n"
                f"  • Средняя: {avg_price:.2f} | Мин: {min_p:.2f} | Макс: {max_p:.2f} TON"
            )
        except Exception as e:
            logger.warning(f"Error building sales info: {e}")
            return ""

    def _get_special_type_indicator(self, strategy: str) -> str:
        if "Premium" in strategy or "premium" in strategy:
            return "✨ Premium"
        elif "Monochrome" in strategy:
            return "🎨 Monochrome"
        elif "SPECIAL NUMBER" in strategy or "Special #" in strategy:
            return "🔢 Special #"
        return ""

    async def send_error_notification(self, error_message: str) -> bool:
        try:
            message = (
                f"🚨 <b>Ошибка бота</b>\n\n"
                f"<code>{error_message}</code>\n\n"
                f"<i>{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</i>"
            )
            await self.bot.send_message(
                chat_id=self.user_id,
                text=message,
                parse_mode="HTML"
            )
            return True
        except TelegramAPIError as e:
            logger.error(f"Failed to send error notification: {e}")
            return False
        except Exception as e:
            logger.error(f"Failed to send error notification: {e}", exc_info=True)
            return False

    async def send_status_update(self, status: str, details: str = "") -> bool:
        try:
            message = f"ℹ️ <b>Статус</b>\n\n{status}"
            if details:
                message += f"\n\n<i>{details}</i>"
            message += f"\n\n<i>{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</i>"
            await self.bot.send_message(
                chat_id=self.user_id,
                text=message,
                parse_mode="HTML"
            )
            return True
        except TelegramAPIError as e:
            logger.error(f"Failed to send status update: {e}")
            return False
        except Exception as e:
            logger.error(f"Failed to send status update: {e}", exc_info=True)
            return False

    async def start_polling(self):
        retry_delay = 1
        while True:
            try:
                logger.info("Starting Telegram bot polling...")
                await self.dp.start_polling(
                    self.bot,
                    allowed_updates=["callback_query", "message"]
                )
                retry_delay = 1
            except TelegramAPIError as e:
                logger.error(f"Telegram API error: {e}, retrying in {retry_delay}s...")
            except Exception as e:
                logger.error(f"Polling error: {e}, retrying in {retry_delay}s...", exc_info=True)
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 30)

    async def cleanup(self):
        try:
            logger.info("Cleaning up Telegram bot resources...")
            await self.bot.session.close()
            logger.info("Telegram bot cleanup completed")
        except Exception as e:
            logger.error(f"Error during bot cleanup: {e}", exc_info=True)
