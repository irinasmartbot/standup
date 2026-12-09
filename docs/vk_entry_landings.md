# VK entry landings (виджет → сразу сообщение)

Публичные ссылки на `go.moscowstandupshow.ru` без логина админки.

Демо одной страницы электронного сертификата: кнопки TG/VK, в боте номер `E-001` рисует картинку без QR и сразу открывает даты BEST. Пачки из 100 токенов нет.

```text
https://go.moscowstandupshow.ru/sertifikat-e
https://go.moscowstandupshow.ru/sertifikat-e/vf1frwhjz9

Кнопки ведут в `?start=certificate_e` и `#flow=certificate_e` — отдельное приветствие, не бумажный текст.
```

## Ссылки

```text
https://go.moscowstandupshow.ru/vk/start
https://go.moscowstandupshow.ru/vk/booking
https://go.moscowstandupshow.ru/vk/residents
https://go.moscowstandupshow.ru/vk/platka
https://go.moscowstandupshow.ru/vk/raffle
https://go.moscowstandupshow.ru/vk/offline-gift
```

Публичные афиши для поля «URL картинки» в админке (файлы из `фото/afisha/`):

```text
https://go.moscowstandupshow.ru/vk/posters/<имя_файла>.jpg
```

Пример (резиденты / сольник Егора Константинова):

```text
https://go.moscowstandupshow.ru/vk/posters/residents_egor_konstantinov.jpg
```

Репетиция «Ёлки для взрослых» 7 декабря — тот же постер, что у платной ёлки:

```text
https://go.moscowstandupshow.ru/vk/posters/elka-dlya-vzroslyh.png
```

Mini App (канонические ссылки — внутри VK):

```text
https://vk.ru/app54704296_-225298932#flow=start
https://vk.ru/app54704296#flow=start
https://vk.com/app54704296_-225298932#flow=booking
https://vk.ru/app54704296#flow=residents
https://vk.ru/app54704296#flow=platka
https://vk.ru/app54704296#flow=booking_best
https://vk.com/app54704296_-225298932#flow=raffle
https://vk.com/app54704296_-225298932#flow=offline_gift
https://vk.ru/app54704296_-225298932#flow=chek_list
https://vk.ru/app54704296_-225298932#flow=new_stata_all
https://vk.ru/app54704296_-225298932#flow=certificate
https://vk.ru/app54704296#flow=certificate
```

Гость Telegram, зальный розыгрыш (проверка подписки на канал скринов, прямые тексты, пуш если зашёл и завис). Не путать со статой:

```text
https://t.me/StandUp_Show_bot?start=offline_gift
```

Служебный чек-лист участников зального розыгрыша (как Telegram `?start=chek_list`): даты → шоу → общий список VK+TG, выбор победителя. Кнопки в общем меню mini app нет.

```text
https://vk.ru/app54704296_-225298932#flow=chek_list
https://vk.ru/app54704296#flow=chek_list
https://go.moscowstandupshow.ru/vk-mini/start/chek_list
```

Служебная стата броней по мероприятиям (как Telegram `?start=new_stata_all`): даты проверки и резидентов → все / подтверждённые / не подтвердили. Кнопки в меню mini app нет.

```text
https://vk.ru/app54704296_-225298932#flow=new_stata_all
https://vk.ru/app54704296#flow=new_stata_all
https://go.moscowstandupshow.ru/vk-mini/start/new_stata_all
```

Бронь по сертификату с сайта. Без токена и без номера в ссылке — только приветствие и ввод номера. Кнопки в меню mini app нет. Прямой `write-` с внешнего сайта не открывает диалог. В WordPress:

```text
https://telegram.me/StandUp_Show_bot?start=certificate
https://vk.ru/app54704296#flow=certificate
```

VK ссылка без хвостов `?ref=` / `?ref_source=`.

На ПК ссылка с `_-225298932` иногда теряет hash и открывает общее меню — тогда короткая без группы. Это не участие гостя (`#flow=offline_gift`) и не розыгрыш за репост (`#flow=raffle`).

Для `residents` только короткая без `_-group`: на ПК иначе теряется hash и открывается общее меню.

`225298932` — `VK_GROUP_ID` сообщества, к которому привязан mini app.  
`54704296` — `VK_MINI_APP_ID`.

В кабинете VK Mini App поле **URL приложения** должно быть ровно:

```text
https://go.moscowstandupshow.ru/vk-mini
```

Не `.../vk-mini/start/booking` — иначе все `#flow=` ссылки открывают бронирование.

Служебные URL на `go…` (редиректят в VK с `#flow=`):

```text
https://go.moscowstandupshow.ru/vk-mini/start/start
https://go.moscowstandupshow.ru/vk-mini/start/booking
https://go.moscowstandupshow.ru/vk-mini/start/residents
https://go.moscowstandupshow.ru/vk-mini/start/platka
https://go.moscowstandupshow.ru/vk-mini/start/booking_best
https://go.moscowstandupshow.ru/vk-mini/start/raffle
https://go.moscowstandupshow.ru/vk-mini/start/offline_gift
https://go.moscowstandupshow.ru/vk-mini/start/chek_list
https://go.moscowstandupshow.ru/vk-mini/start/new_stata_all
https://go.moscowstandupshow.ru/vk-mini/start/certificate
```

## Как работает

1. Страница грузит OpenAPI-виджет «Разрешить сообщения от сообщества».
2. Пользователь жмёт «Разрешить» → страница получает `vk_id`.
3. Сразу `POST /vk/entry` → сообщество пишет в личку кнопку нужной ветки.
4. VK-бот обрабатывает `cmd` (`book` / `platka` / `booking_best` / `raffle` / `offline_gift`).

Писать «начать» не нужно.

Главное меню как Telegram `https://t.me/StandUp_Show_bot?start=start`. С 19:00 до 22:00 обычное «Начать» и `#flow=offline_gift` открывают подарок на шоу; эта ссылка в то же окно всё равно шлёт меню:

```text
https://vk.ru/app54704296_-225298932#flow=start
https://vk.ru/app54704296#flow=start
https://go.moscowstandupshow.ru/vk/start
https://vk.com/write-225298932?ref=standup_start
```

На ПК ссылка с `_-225298932` иногда теряет hash — тогда короткая без группы. Кнопки в общем меню mini app нет.

Кнопка рассылки с галочкой «розыгрыш за отзыв» не ставит URL mini app: клик в личке сразу запускает ту же цепочку, что `#flow=raffle`.

## Старые ссылки сольника 15.09

Шоу уже прошло. Старые URL не 404 и не открывают бронь — показывают, что мероприятие неактуально:

```text
https://go.moscowstandupshow.ru/vk/booking_resident
https://go.moscowstandupshow.ru/vk/pushkin
https://go.moscowstandupshow.ru/vk-mini/start/booking_resident
https://vk.com/app54704296_-225298932#flow=booking_resident
https://vk.ru/app54704296_-225298932#flow=pushkin
https://t.me/StandUp_Show_bot?start=booking_resident
https://t.me/StandUp_Show_bot?start=pushkin
```

То же для `ref`/`cmd` `booking_resident` / `pushkin` в VK и для старых кнопок рассылки с маркером `__flow:booking_resident__`. Новые рассылки эту бронь больше не ставят: в админке для анонса конкретной среды ставят галочку и дату из афиши — кнопка «Забронировать» открывает бронь этого шоу (`__flow:residents:<event_id>__`).

Постоянный формат «Резиденты стендап» — другие ссылки, не 15.09.

Публичная ссылка для сайта / рассылок / клиентов:

```text
https://go.moscowstandupshow.ru/vk/residents
```

- **ПК** → `https://vk.ru/app54704296#flow=residents` (экран «Резиденты» → диалог).
- **Телефон** → `https://vk.com/write-225298932?ref=standup_residents` (сразу нативный диалог приложения; mini app в мобильном браузере часто не умеет увести в app).
- По deep link / mini app `#flow=residents` под датами кнопка **«В главное меню»**; если клиент зашёл из меню бота — **«◀️ Назад»** к выбору бесплатных форматов.

Прямая короткая mini app (лучше внутри VK, не из Safari/Chrome):

```text
https://t.me/StandUp_Show_bot?start=residents
https://vk.ru/app54704296#flow=residents
```

Платная покупка (BEST / Хитлото). Ссылка с `_-225298932` на ПК часто теряет hash
и открывает общее меню — для `#flow=platka` нужна короткая без группы:

```text
https://vk.ru/app54704296#flow=platka
https://t.me/StandUp_Show_bot?start=platka
https://go.moscowstandupshow.ru/vk/platka
https://vk.com/write-225298932?ref=standup_platka
```

Открывает в личке экран «Выбирай формат шоу» с кнопками STANDUP BEST, Хитлото, Ёлка и «В главное меню». Telegram `?start=platka` — тот же экран, что кнопка «Купить билет».

Прямой вход только в BEST (без «Назад в меню» / «В главное меню»). Не путать с `platka` / `afisha_plat`:

```text
https://vk.ru/app54704296#flow=booking_best
https://t.me/StandUp_Show_bot?start=booking_best
```

Из меню бота и по `?start=afisha_plat` кнопка меню на BEST остаётся. `?start=afisha_plat` — сразу BEST, не экран «Купить билет».

## Тест передачи источника в VK-бот

Текущая ссылка сайта открывает VK Mini App:

```text
https://vk.ru/app54704296#flow=booking
```

Для неё проверяем такой тест:

```text
https://vk.ru/app54704296#flow=booking&source=test_metrika_0829
```

После перехода mini app должен отправить `/vk-mini/entry`, а в логах должна появиться
строка:

```text
VK mini entry request ... flow=booking ... source=test_metrika_0829
```

Для прямого входа в диалог VK используем только ссылки вида `write-` или `vk.me`.
Ссылка вида `vk.com/club...?ref=...` не передаёт `ref` в `message_new`.

Базовый вход в бронь:

```text
https://vk.com/write-225298932?ref=standup_book
```

Тестовая ссылка с источником:

```text
https://vk.com/write-225298932?ref=standup_book_source_test_metrika_0829
```

Если используется короткий адрес сообщества, тест такой же:

```text
https://vk.me/<screen_name>?ref=standup_book_source_test_metrika_0829
```

После перехода нажать «Начать» / отправить стартовое сообщение и смотреть в логах
`standup-vk-bot` строку:

```text
VK start_entry ... ref='standup_book_source_test_metrika_0829' ... source='test_metrika_0829'
```

Если строка есть, источник доходит до бота и пишется в `analytics_events.props.source`
на событии `bot_start`.

## Env (админка `/home/standup/app/.env`)

```env
VK_GROUP_ID=...
VK_GROUP_TOKEN=...
VK_OPENAPI_APP_ID=54704100
```

`VK_GROUP_*` — то же тестовое/боевое сообщество, от имени которого пишем.
`VK_OPENAPI_APP_ID` — ID Web-приложения с базовым доменом `go.moscowstandupshow.ru`.

Для Mini App:

```env
VK_MINI_APP_ID=54704296
VK_MINI_APP_SECRET=...
```

`VK_MINI_APP_SECRET` — защищённый ключ из кабинета VK Mini Apps, не коммитить.

## Деплой

Код лендингов — ветка **dev** (`standup-admin`).  
Обработка кнопок в чате — ветка **vk-mvp** (`standup-vk-bot`).

## Профиль VK ID

Баннер «Подтвердите профиль за 59 дней» — реальный: без подтверждения доступ к приложению могут ограничить. Для боя приложение лучше завести на профиле клиента и подтвердить бизнес.
