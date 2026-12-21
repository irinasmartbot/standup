# База данных — схема таблиц

## Общие правила

- Брони и мероприятия **не hard-delete** — меняется статус
- По запросу субъекта ПДн owner может **обезличить** гостя в админке (вкладка «Пользователи»): стираются имя, телефон, Telegram/VK ID; активные брони отменяются; история броней без контактов остаётся
- В старых backup'ах ПДн могут оставаться до ротации (14 дней)
- Менеджер может архивировать, но не удалять и не обезличивать
- Серверная PostgreSQL-схема хранится в `bot/db/schema_postgres.sql`

---

## Таблица `events` — мероприятия

Все форматы шоу хранятся в одной таблице, разделяются по полю `format`.

| Поле | Тип | Описание |
|---|---|---|
| id | INTEGER | Уникальный номер |
| format | TEXT | Формат шоу (см. ниже) |
| date | TEXT | Дата (ДД.ММ.ГГГГ) |
| weekday | TEXT | День недели |
| time | TEXT | Время начала |
| address | TEXT | Полный адрес площадки |
| location | TEXT | Короткое название (Escobar) |
| description | TEXT | Описание мероприятия |
| image_url | TEXT | Ссылка на афишу |
| price | INTEGER | Стоимость (0 = бесплатно) |
| payment_url | TEXT | Ссылка на оплату (для платных) |
| host | TEXT | Ведущий (для мастер-классов) |
| max_seats | INTEGER | Максимум мест |
| status | TEXT | active / past |
| updated_at | TEXT | Когда последний раз обновлялось |

### Значения поля `format`

| Значение | Что это | Бесплатно |
|---|---|---|
| `proverka` | Проверка материала | Да |
| `1plus1` | 1+1 | Да |
| `best` | StandUp BEST | Нет |
| `masterclass` | Мастер-класс | Нет |
| `hitloto` | Хит-лото | Нет |
| `residents` | Резиденты стендап | Да |

Подарок на шоу (`vk_offline_gift_entries` с `vk_id` или `telegram_id`, таймеры `vk_offline_gift_*` / `tg_offline_gift_*`): гость VK — `#flow=offline_gift`, гость Telegram — `?start=offline_gift` (проверка подписки на канал `CHANNEL_USERNAME`, тот же что у розыгрыша по скринам). Стата / выбор победителя — Telegram `?start=chek_list` и VK `#flow=chek_list`, общий список VK+TG. Форматы шоу: `proverka`, `best`, `hitloto`, `residents`.

Стата менеджера (`?start=new_stata` / `new_stata_all`, VK `#flow=new_stata_all`): брони проверки и резидентов (`MANAGER_STATA_FORMATS`). `new_stata_all` показывает booked + confirmed.

### Статус мероприятия
- Присваивается **автоматически** по дате — не нужно менять вручную
- `active` — дата >= сегодня
- `past` — дата < сегодня
- Менеджер может вручную снять мероприятие не удаляя его

### Синхронизация с Google Таблицей
Пока нет админ-панели — раз в час скрипт читает каждый лист таблицы и обновляет базу:

| Лист Google Таблицы | format в БД |
|---|---|
| Проверка материала | proverka |
| 1+1 | 1plus1 |
| StandUp BEST | best |
| Хит-лото | hitloto |
| Мастер-классы | masterclass |

Каждый лист читается отдельно — данные не смешиваются.

---

## Таблица `users` — пользователи

Запись создаётся когда пользователь оставил номер телефона в процессе бронирования бесплатной ветки. По платным веткам (BEST, мастер-классы, хит-лото) пользователи в таблицу не попадают.

| Поле | Тип | Описание |
|---|---|---|
| id | INTEGER | Уникальный номер |
| telegram_id | INTEGER | ID в Telegram (главный идентификатор) |
| vk_id | INTEGER | ID ВКонтакте (заполняется при подключении VK-бота) |
| username | TEXT | Никнейм в Telegram |
| name | TEXT | Имя (из профиля или введённое вручную) |
| phone | TEXT | Номер телефона |
| source | TEXT | Источник: telegram / vkontakte |
| is_blocked | BOOLEAN | Telegram: пользователь остановил бота |
| vk_is_blocked | BOOLEAN | VK: не разрешил сообщения сообществу (ошибка рассылки 901) |
| vk_blocked_at | TIMESTAMPTZ | Когда зафиксирован VK-отказ |
| rozygrysh_used | INTEGER | Использовал розыгрыш: 0 = нет, 1 = да |
| consent_accepted_at | TIMESTAMPTZ | Когда принято согласие на обработку ПДн |
| consent_version | TEXT | Версия текста согласия (`consent_v1_short`) |
| created_at | TEXT | Дата первого обращения |
| last_active_at | TEXT | Дата последней активности |

Согласие спрашивается один раз перед именем/телефоном (бронь и розыгрыш, TG и VK). При смене версии в `bot/pdn_consent.py` экран показывают снова.

### Логика `rozygrysh_used`

| Значение | Когда |
|---|---|
| `0` (не использовал) | Ещё не участвовал |
| `0` (не использовал) | Участвовал но отменил бронь — шанс возвращается |
| `1` (использовал) | Получил билет и не отменил — даже если не пришёл |

Менеджер может вручную сбросить значение на `0` через админ-панель (если клиент не пришёл по уважительной причине).

### Главный идентификатор — `telegram_id`
- Уникален для каждого человека, никогда не меняется
- Когда человек пишет боту — ищем его по `telegram_id`
- Есть в базе → берём существующего пользователя
- Нет в базе → создаём нового

---

## Таблица `bookings` — брони

Содержит только брони по бесплатным веткам и розыгрышам. По платным веткам брони не фиксируются.

**Фиксируются:**
- Проверка материала
- 1+1
- Розыгрыш

**НЕ фиксируются:**
- StandUp BEST
- Мастер-классы
- Хит-лото

| Поле | Тип | Описание |
|---|---|---|
| id | INTEGER | Уникальный номер брони |
| user_id | INTEGER | Ссылка на users.id |
| event_id | INTEGER | Ссылка на events.id |
| guests | INTEGER | Количество гостей (1–4) |
| format | TEXT | proverka / 1plus1 / rozygrysh |
| source | TEXT | telegram / vkontakte |
| status | TEXT | Статус брони (см. ниже) |
| created_at | TEXT | Когда создана |
| confirmed_at | TEXT | Когда получил билет |
| annulled_at | TEXT | Когда аннулирована системой |
| reminder_24h_sent | INTEGER | Напоминание за сутки отправлено (0/1) |
| reminder_day_sent | INTEGER | Напоминание в день шоу отправлено (0/1) |

### Статусы брони

| Статус | Когда возникает |
|---|---|
| Забронировано | Человек прошёл все шаги, бронь создана |
| Подтверждено | Нажал «Получить билет» |
| Отменено | Сам нажал «Отменить бронь» |
| Аннулировано | Не подтвердил вовремя — система отменила автоматически |

### Серверные брони в PostgreSQL

На VPS новые брони и пользователи записываются в PostgreSQL-таблицы `users` и `bookings`. Источник выбирается переменной:

```env
BOOKINGS_SOURCE=postgres
```

Если `BOOKINGS_SOURCE` не задан, но есть `DATABASE_URL`, серверный бот использует PostgreSQL. Для локальной разработки без PostgreSQL можно оставить `BOOKINGS_SOURCE=sqlite`.

Тестовые брони из серверного `bookings.db` не переносились в PostgreSQL. После переключения новые тестовые и будущие реальные брони создаются уже в таблице `bookings`.

Проверено на VPS: создание брони добавляет записи в `users` и `bookings`, изменение количества гостей обновляет `bookings.guests`, отмена меняет `bookings.status` на `cancelled`.

### Розыгрыш — особые правила
- Человек может участвовать **только один раз** (проверяется по `users.rozygrysh_used`)
- При выборе даты показываются только мероприятия BEST с датой **строго позже сегодняшнего дня**
- Бронь по розыгрышу: `format = rozygrysh`, мероприятие остаётся с `format = best` в таблице events
- Скрины на модерации: таблица `raffle_submissions` (`post` / `review`, статусы pending/approved/rejected)
- ID сообщений выбора даты/карточки: таблица `raffle_nav` (удаляются при отмене/аннуляции/после шоу)
- Очередь шага после принятия скрина: таблица `raffle_after_accept` (подписка + даты). Строка снимается после успешной отправки дат; ретрай берёт только записи старше 90 сек, чтобы не пересечься с живым воркером.

### Рассылка
- Кампании: `mailing_campaigns` (текст, канал, фильтры, очередь). `photo_paths` JSONB — до трёх файлов; `photo_path` дублирует первое для старых кампаний. Текст, картинки и кнопку запланированной или стоящей на паузе кампании можно обновить на месте (`set_campaign_content`); очередь получателей при этом не пересчитывается. `scheduled_at` — отложенный старт по Москве; воркер берёт только `queued` с пустым или наступившим временем. Telegram и VK идут двумя воркерами параллельно (две кампании или канал «Оба»). Кнопка брони сольника хранит в `followup_html` маркер `__flow:residents:<event_id>__`; кнопка «Выбрать дату» — `__flow:residents_dates__` (живой список дат из афиши без картинки, письмо не удаляется). `followup_until` — дата шоу; клик отвечает «уже неактуально» на следующий день и в сам день шоу после времени начала из письма.
- Фильтр `exclude_elka_rehearsal`: не брать пользователей с `booked`/`confirmed` на 07.12.2026, если бронь `format=elka` или слот 19:00 Temple Bar. Отмены не отсекаются.
- Фильтр `event_ids`: слать тем, у кого бронь на выбранные `events.id` (любая дата из афиши). Пересекается со статусом и датой. Без статуса — `booked` и `confirmed`.
- Постоянный skip: `MAIL_SKIP_USERNAMES`, `MAIL_SKIP_USER_IDS` и `MAIL_SKIP_VK_IDS` не входят в аудиторию и в остаток после лимита. Перед отправкой pending с этого списка помечаются `skipped` (`apply_owner_mail_skip`). Сейчас ещё: Илья 68329, Сергей 39818, Женя 66925, Анна @satanumrev 68491. `@Nastya_Stand_Up` в skip нет (снят 2026-12-21).
- Получатели: `mailing_recipients`.
- Шаблоны текстов: `mailing_templates` (четыре ключа: BEST/Музлото × Telegram/VK). Тело правится в админке и не затирается при деплое. В BEST при подстановке заполняются `{концерт}` / `{концерт_дата}`, `{когда}`, `{время}`, `{площадка}`, `{адрес}`; для VK-followup ещё `{начало_vk}` и `{напишите_vk}` (сегодня — «успеваете», иначе дата и «Напишите»).

---

## Связи между таблицами

```
users (id) ←── bookings (user_id)
events (id) ←── bookings (event_id)
```

Один пользователь может иметь много броней.  
Одно мероприятие может иметь много броней.  
Каждая бронь привязана к одному пользователю и одному мероприятию.

---

## Импорт начальных данных

При запуске новой системы:

1. **Из Salebot CSV** → таблица `users` (только пользователи с номером телефона, за последние 12 месяцев)
2. **Из Google Таблицы** → таблица `bookings` (только активные брони на будущие мероприятия)
3. Сопоставление по номеру телефона — если телефон уже есть в `users`, дубль не создаётся

### Порядок запуска на сервере

Минимальный порядок для текущей версии, где полноценно работает ветка «Проверка материала»:

1. Применить PostgreSQL-схему:

```bash
psql -d standup_db -f bot/db/schema_postgres.sql
```

2. Заполнить серверный `.env`, включая `DATABASE_URL`.

3. Импортировать актуальные мероприятия «Проверки материала»:

```bash
python scripts/import_events_from_sheets.py
```

4. При необходимости перенести активные будущие брони из локальной SQLite-базы:

```bash
python scripts/migrate_bookings_from_sqlite.py
```

5. Запустить синхронизацию мероприятий:

```bash
python scripts/sync_events_hourly.py
```

На продакшен-сервере синхронизация должна запускаться не вручную, а через `systemd` на Шаге 3.

### Импорт мероприятий из Google Sheets

Скрипт `scripts/import_events_from_sheets.py` импортирует актуальные будущие мероприятия из опубликованного CSV Google Sheets в таблицу `events`.

Сейчас скрипт покрывает листы «Проверка материала» и `StandUp BEST`. Остальные листы (`1+1`, МК, Хит-лото) добавляются позже вместе с реализацией соответствующих веток бота, когда будут понятны реальные колонки и ссылки CSV.

Перед запуском в `.env` должна быть переменная:

```env
DATABASE_URL=postgresql://standup_user:password@localhost:5432/standup_db
```

Запуск для текущего листа «Проверка материала»:

```bash
python scripts/import_events_from_sheets.py
```

Запуск для листа `StandUp BEST`:

```bash
python scripts/import_events_from_sheets.py \
  --csv-url "$BEST_CSV_URL" \
  --format best \
  --source-sheet "StandUp BEST"
```

Скрипт делает upsert по связке `format + event_date + event_time + location`: если мероприятие уже есть, оно обновляется.

### Синхронизация мероприятий раз в час

Скрипт `scripts/sync_events_hourly.py` запускает импорт мероприятий в цикле раз в час:

```bash
python scripts/sync_events_hourly.py
```

На VPS синхронизация запущена как `systemd`-служба `standup-events-sync.service`:

```bash
sudo systemctl status standup-events-sync
sudo journalctl -u standup-events-sync -n 100 --no-pager
```

Для текущей версии синхронизируется лист «Афиша бесплатников» в формат `proverka`.

Серверный бот читает события из таблицы `events`, а не напрямую из Google Sheets. Источник выбирается переменной `EVENTS_SOURCE`:

```env
EVENTS_SOURCE=postgres
```

Если `EVENTS_SOURCE` не задан, но есть `DATABASE_URL`, бот использует PostgreSQL. Для локальной разработки без PostgreSQL можно оставить `EVENTS_SOURCE=sheets`.

### Перенос броней из SQLite

Скрипт `scripts/migrate_bookings_from_sqlite.py` переносит активные будущие брони из локальной SQLite-базы в PostgreSQL.

Запускать его нужно после импорта мероприятий, потому что каждая бронь привязывается к записи в таблице `events`.

```bash
python scripts/migrate_bookings_from_sqlite.py
```

По умолчанию скрипт берёт:

- SQLite-файл из `DB_PATH` или `bookings.db`
- PostgreSQL-подключение из `DATABASE_URL`

Переносятся только брони со статусом `booked` или `confirmed` на будущие даты. Если соответствующее мероприятие не найдено в `events`, бронь пропускается и выводится в отчёте.

### Отложенные импорты перед продакшен-запуском

Эти задачи обязательны перед переключением реального бота на PostgreSQL, но не блокируют текущую разработку и настройку сервера:

1. Импорт пользователей из Salebot CSV в `users`.
2. Импорт активных будущих броней из Google Sheets в `bookings`.
3. Сопоставление броней с пользователями по телефону.
4. Автоматическое создание пользователя, если в брони есть телефон, но пользователя ещё нет.

---

## Эксплуатация PostgreSQL на VPS

PostgreSQL используется как основная серверная база. Облачную БД Beget пока не используем: база работает на том же VPS, где запущен бот.

Первичная схема создаётся SQL-файлом:

Та же команда указана выше в порядке запуска.

Обязательные настройки перед запуском на реальных клиентах:

1. Разрешить подключение к PostgreSQL только локально внутри VPS.
2. Проверить, что порт PostgreSQL не открыт наружу через firewall.
3. Настроить ежедневный backup базы `standup_db`.
4. Хранить последние backup'ы минимум 7-14 дней.
5. Проверить восстановление backup'а на тестовой базе.
6. Описать ручной порядок обновления системы и PostgreSQL.

Локально для разработки можно продолжать использовать SQLite. Серверная версия должна работать с PostgreSQL.

### Backup PostgreSQL

Backup-скрипт хранится в `scripts/backup_postgres.sh`. На VPS он запускается каждый день через `cron`:

```bash
15 3 * * * /home/standup/app/scripts/backup_postgres.sh >> /home/standup/backups/postgres/backup.log 2>&1
```

Скрипт:

1. Делает `pg_dump` в `/home/standup/backups/postgres` (формат custom, `-F c`).
2. Удаляет локальные dump'ы старше 14 дней.
3. Если в `.env` заданы `S3_BACKUP_*`, заливает свежий файл в Beget Object Storage и чистит в бакете dump'ы старше 14 дней.

Переменные на VPS (см. `.env.example`): `S3_BACKUP_ENDPOINT`, `S3_BACKUP_BUCKET`, `S3_BACKUP_ACCESS_KEY`, `S3_BACKUP_SECRET_KEY`, `S3_BACKUP_REGION`. На сервере нужен AWS CLI (`aws`).

Ручной запуск:

```bash
/home/standup/app/scripts/backup_postgres.sh
```

После запуска проверить локальный файл и объект в бакете Beget:

```bash
ls -lh /home/standup/backups/postgres
```

Вне Beget (личный диск и т.п.) пока можно раз в неделю скачивать свежий `.dump` вручную.

### Проверка восстановления backup

Восстановление проверяется на отдельной тестовой базе, рабочая база `standup_db` при этом не трогается:

```bash
sudo -u postgres dropdb --if-exists standup_restore_test
sudo -u postgres createdb -O standup_user standup_restore_test

cd /home/standup/app
set -a; source .env; set +a
RESTORE_URL="${DATABASE_URL/standup_db/standup_restore_test}"

pg_restore --no-owner --dbname="$RESTORE_URL" /home/standup/backups/postgres/<backup-file>.dump
psql "$RESTORE_URL" -c "\dt"
```

Успешная проверка: в тестовой базе видны таблицы `bookings`, `events`, `users`.

### Ручное обновление системы и PostgreSQL

Перед обновлением нужно убедиться, что есть свежий backup:

```bash
/home/standup/app/scripts/backup_postgres.sh
ls -lh /home/standup/backups/postgres
```

Обновление пакетов на VPS:

```bash
sudo apt update
sudo apt upgrade
```

После обновления проверить PostgreSQL и бота:

```bash
sudo systemctl status postgresql
sudo systemctl status standup-bot
```

Если система просит перезагрузку, выполнить её только после проверки backup'а:

```bash
sudo reboot
```

После перезагрузки снова проверить сервисы:

```bash
sudo systemctl status postgresql
sudo systemctl status standup-bot
```

Если бот не запущен:

```bash
sudo systemctl restart standup-bot
sudo journalctl -u standup-bot -n 100 --no-pager
```
