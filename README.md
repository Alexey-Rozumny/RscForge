# RscForge

Self-hosted веб-сервис для управления доменами и подсетями и генерации
готовых к импорту `.rsc`-файлов с `ip/firewall/address-list` для MikroTik
RouterOS v7 (PBR / маршрутизация в VPN).

## Возможности

- Источники трёх типов: URL, загруженный файл, ручной ввод.
- Парсинг TXT/CSV/hosts/AdBlock/AdGuard-списков, дедупликация и валидация.
- HTML-страницы: домены извлекаются из видимого текста и внешних ссылок,
  а не из навигации и служебной разметки. Для страниц на Zerum CMS
  (например, `checkprovider.in.ua`) список автоматически догружается через
  их постраничный AJAX-эндпоинт.
- DNS-резолв доменов на сервере: в `.rsc` попадают IPv4-адреса, а домен
  сохраняется в комментарии записи.
- Автоматическое обновление по расписанию и кнопка «Обновить все».
- Push-обновление MikroTik: сервер по классическому API (8728) запускает
  заранее созданный скрипт с `/tool fetch` + `/import`. Ручное добавление
  записей запускает его сразу, внешние источники — кнопкой.
- Редактирование записей: поиск, фильтры, включение/выключение, удаление.
- Экспорт списков обратно в TXT: все записи, отфильтрованные записи или
  отдельный источник (кнопка «Скачать TXT» / «TXT»).
- Генерация `.rsc` с идемпотентным обновлением address-list.
- Опциональный PBR-блок: mangle, routing table и default route через VPN.
- Basic-аутентификация и отдельный токен для эндпоинта экспорта.
- SQLite и один Docker-контейнер — без внешних зависимостей.

## Быстрый старт

```bash
cp .env.example .env
# отредактируйте .env: задайте RSCFORGE_PASSWORD и RSCFORGE_EXPORT_TOKEN
docker compose up -d --build
```

UI: `http://<host>:8080`

В Docker данные лежат в named volume `rscforge-data`. Если нужен обычный
каталог `./data`, замените в `docker-compose.yml` строку
`- rscforge-data:/data` на `- ./data:/data` и при необходимости выполните
`chown -R 10001:10001 ./data` (контейнер работает не от root).

Без Docker:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn rscforge.main:app --host 0.0.0.0 --port 8000
```

Данные хранятся в `./data` (SQLite + загруженные файлы).

## Переменные окружения

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `RSCFORGE_DATA_DIR` | `data` | Каталог для БД и загрузок |
| `RSCFORGE_DB_PATH` | `<data>/rscforge.db` | Путь к SQLite |
| `RSCFORGE_USERNAME` | `admin` | Логин Basic-аутентификации |
| `RSCFORGE_PASSWORD` | пусто | Пароль; пусто — аутентификация выключена |
| `RSCFORGE_EXPORT_TOKEN` | пусто | Токен для `/export.rsc?token=...` |
| `RSCFORGE_HOST` | `0.0.0.0` | Адрес для `python app.py` |
| `RSCFORGE_PORT` | `8000` | Порт для `python app.py` |
| `RSCFORGE_HTTP_PORT` | `8080` | Порт на хосте (только docker-compose) |
| `RSCFORGE_FETCH_TIMEOUT` | `30` | Таймаут загрузки источника, сек |
| `RSCFORGE_MAX_FETCH_BYTES` | `16777216` | Лимит размера источника |
| `RSCFORGE_MAX_UPLOAD_BYTES` | `16777216` | Лимит размера загружаемого файла |
| `RSCFORGE_DNS_CACHE_TTL` | `600` | Время жизни DNS-кэша, сек |
| `RSCFORGE_DNS_TIMEOUT` | `5` | Таймаут одного DNS-запроса, сек |
| `RSCFORGE_DNS_TOTAL_TIMEOUT` | `20` | Общий лимит ожидания DNS при экспорте, сек |
| `RSCFORGE_DNS_CONCURRENCY` | `32` | Параллельных DNS-запросов |
| `RSCFORGE_MIKROTIK_HOST` | пусто | IP/FQDN MikroTik; пусто — push выключен |
| `RSCFORGE_MIKROTIK_PORT` | `8728` | Порт классического API |
| `RSCFORGE_MIKROTIK_USERNAME` | `admin` | Пользователь API MikroTik |
| `RSCFORGE_MIKROTIK_PASSWORD` | пусто | Пароль пользователя API |
| `RSCFORGE_MIKROTIK_SCRIPT` | `rscforge-update` | Имя скрипта на роутере |
| `RSCFORGE_MIKROTIK_TIMEOUT` | `600` | Таймаут API, сек (ожидает завершения скрипта) |
| `RSCFORGE_NETFLOW_ENABLED` | `true` | Включить коллектор NetFlow v5 |
| `RSCFORGE_NETFLOW_HOST` | `0.0.0.0` | Адрес прослушивания UDP |
| `RSCFORGE_NETFLOW_PORT` | `2055` | Порт коллектора NetFlow |
| `RSCFORGE_NETFLOW_FLUSH_SECONDS` | `5` | Интервал записи накопленных flow-записей |
| `RSCFORGE_NETFLOW_QUEUE_SIZE` | `10000` | Размер очереди datagram |
| `RSCFORGE_DHCP_POLL_MINUTES` | `5` | Интервал опроса DHCP-аренд MikroTik |
| `RSCFORGE_STATS_RETENTION_MINUTES` | `10080` | Хранение статистики, мин (7 дней) |

## Как пользоваться

1. **Источники** — добавьте URL или загрузите файл. Сервис сразу скачает и
   распарсит список. Для каждого источника задаётся интервал обновления.
2. **Записи** — проверьте результат, отключите лишнее, добавьте свои домены,
   IP или CIDR. Ручные записи не удаляются при обновлении источников.
   Кнопка «Скачать TXT» выгружает записи (с учётом фильтров) обратно в
   текстовый список; в таблице источников кнопка «TXT» скачивает все записи
   конкретного источника.
3. **Экспорт** — настройте имя address-list, wildcard-политику и при
   необходимости PBR-правила. Домены разрешаются в IPv4 на сервере, в
   комментарии каждой записи остаётся имя домена. Скопируйте готовый `.rsc`
   или скачайте файл. Кнопка «Скачать TXT» выгружает исходные значения
   активных записей без DNS-резолва.
4. Настройте MikroTik на периодическую загрузку и импорт файла.

### Обновление списков

При обновлении внешнего источника сервис добавляет новые записи, удаляет
исчезнувшие и сохраняет ваши изменения (включение/выключение и комментарии).
Ручные записи не затрагиваются. Выключенный источник не обновляется по
расписанию и его записи не попадают в экспорт `.rsc` и в карту статистики;
записи при этом сохраняются и доступны для скачивания в TXT.

### Wildcard-домены

RouterOS address-list не поддерживает `*.example.com`. По умолчанию для таких
записей разрешается базовый домен (`example.com`) и в address-list попадает его
IP. Конкретные поддомены из источников разрешаются отдельно, каждый в свой IP;
wildcard сам по себе не даёт способа перечислить все поддомены. В настройках
экспорта можно вернуть старое поведение — `skip` (полностью пропускать
wildcard-записи).

### HTML-источники

Если по URL отдаётся HTML-страница, сервис извлекает домены из её видимого
текста и внешних ссылок. Служебные ссылки вроде `home.html` или `style.css` и
содержимое `<script>`/`<style>` игнорируются. Если страница использует
постраничную подгрузку Zerum CMS (`pagtemplate` + `site_ajax.php`), сервис
сам обходит все страницы и собирает полный список. Ограничение — 500 страниц
и общий лимит `RSCFORGE_MAX_FETCH_BYTES`.

### DNS-резолв

Домены разрешаются в IPv4-адреса самим сервисом в момент экспорта. Каждый
полученный адрес добавляется в address-list отдельной записью, а имя домена
попадает в комментарий:

```rsc
add list="vpn-filter" address=93.184.216.34 comment="rscforge:example.com"
```

Если несколько доменов указывают на один IP, адрес добавляется один раз, а
домены перечисляются в комментарии через запятую. Неразрешённые домены
пропускаются; их количество выводится в заголовке файла. Результаты кэшируются
на `RSCFORGE_DNS_CACHE_TTL` секунд, при временном сбое DNS используется
устаревший кэш. Временный сбой без кэша не запоминается как пустой результат:
при следующем экспорте домен будет запрошен снова. Общий лимит ожидания DNS
(`RSCFORGE_DNS_TOTAL_TIMEOUT`) не даёт недоступному резолверу заблокировать
экспорт и интерфейс: по его истечении экспорт продолжает работу с уже
разрешёнными адресами.

В Docker укажите DNS-серверы явно, если системный DNS контейнера недоступен:

```yaml
dns:
  - 1.1.1.1
  - 8.8.8.8
```

Если не удалось разрешить ни одного домена (например, нет доступа к DNS),
экспорт завершается ошибкой `503`, чтобы MikroTik не импортировал пустой
address-list и не удалил старые записи. Если в заголовке `.rsc` есть
`unresolved domains`, проверьте DNS перед импортом: такие домены в этот раз
в список не попадут.

## Настройка MikroTik

Пример скрипта и планировщика (RouterOS v7):

```rsc
/system script add name=rscforge-update source={
    /tool fetch url="http://192.168.88.10:8080/export.rsc?token=CHANGE_ME" dst-path=rscforge.rsc
    /import file-name=rscforge.rsc
}

/system scheduler add name=rscforge interval=1h on-event=rscforge-update
```

Если включена Basic-аутентификация, добавьте в `fetch`:

```rsc
/tool fetch url="http://192.168.88.10:8080/export.rsc" \
    user=admin password="CHANGE_ME" dst-path=rscforge.rsc
```

### Обновление по инициативе сервера

Вместо планировщика на роутере сервер может сам запускать тот же скрипт
через классический API MikroTik (порт 8728). Скрипт создаётся на роутере
вручную, сервер только выполняет `/system/script/run`:

```rsc
/ip service set api disabled=no
# /tool fetch требует ftp, /import требует write.
# Скрипт через API запускается с правами вызвавшего пользователя, поэтому
# и у пользователя, и у скрипта должны быть ftp,read,write,test.
/user group add name=rscforge policy=ftp,read,write,test
/user add name=api group=rscforge password=CHANGE_ME address=192.168.88.10/32
/system script add name=rscforge-update policy=ftp,read,write,test source={
    /tool fetch url="http://192.168.88.10:8080/export.rsc?token=CHANGE_ME" dst-path=rscforge.rsc
    /import file-name=rscforge.rsc
}
```

В WinBox те же права ставятся галочками: `System → Users → Groups` и
`System → Scripts → rscforge-update → Policy` (`ftp`, `read`, `write`, `test`).
Флажок `Don't Require Permissions` можно оставить выключенным — скрипт
запускается с правами API-пользователя. Если он включён, права всё равно
должны быть выставлены в самом скрипте.

Затем заполните переменные окружения:

```bash
RSCFORGE_MIKROTIK_HOST=192.168.88.1
RSCFORGE_MIKROTIK_USERNAME=api
RSCFORGE_MIKROTIK_PASSWORD=CHANGE_ME
RSCFORGE_MIKROTIK_SCRIPT=rscforge-update
```

После этого:

- добавление доменов/IP/CIDR в поле «Добавить вручную» сразу запускает
  скрипт на MikroTik;
- после обновления внешних источников нажмите «Отправить на MikroTik»;

Статус интеграции виден на вкладке «Настройки». Если роутер недоступен,
записи в RscForge всё равно сохраняются, а ошибка отображается в уведомлении.

### PBR-блок

Если включить PBR, в `.rsc` добавляются:

- правила `mangle` для mark-connection и mark-routing;
- routing table с флагом `fib`;
- default route `0.0.0.0/0` через VPN-шлюз.

Для правила mark-connection нужен address-list локальной сети (по умолчанию
`local-networks`). Создайте его заранее или укажите другое имя в настройках:

```rsc
/ip/firewall/address-list add list=local-networks address=192.168.88.0/24
```

Имена списка, таблицы, меток и шлюз настраиваются на вкладке «Экспорт».
Значения по умолчанию: `vpn-filter`, `vpn-filter-con`, `new-con`,
`local-networks`.

## Формат `.rsc`

```rsc
# RscForge export
# generated: 2026-11-21T12:00:00+00:00
# list: vpn-filter
# entries: 2 (resolved domains: 1, ip/cidr: 1, unresolved domains: 0)
# resolved IPs from domains: 1

/ip/firewall/address-list
remove [find list="vpn-filter" comment~"^rscforge:"]
add list="vpn-filter" address=93.184.216.34 comment="rscforge:example.com"
add list="vpn-filter" address=10.0.0.0/8 comment="rscforge:LAN"
```

Обновление идемпотентно: удаляются только записи с комментарием `rscforge:`,
поэтому ручные записи в том же address-list не затрагиваются.

## Статистика попаданий

Вкладка «Статистика» показывает, к каким адресам из экспорта обращались
устройства сети: устройства, количество совпадений, пакеты, трафик и топ доменов.
Это **не лог DNS-запросов**, а соединения, которые RouterOS видит через NetFlow.

Учитываются только потоки, у которых хотя бы один адрес (`src_ip` или `dst_ip`)
совпал с записью address-list из карты адресов. Обычный трафик устройств в цифры
не входит, поэтому «Совпадений» — это не общее число соединений устройства.

RscForge слушает UDP-порт NetFlow v5 и сопоставляет адреса с картой, которая
сохраняется при каждом построении экспорта. Для доменов меткой становится
домен, для IP/CIDR — комментарий записи или имя источника. Имена и MAC
устройств берутся из DHCP-аренд через уже настроенный MikroTik API.

На роутере:

```rsc
/ip traffic-flow set enabled=yes active-flow-timeout=1m \
    interfaces=bridge-local,wireguard-vpn-home,vlan3,vlan4-iot,vlan20
/ip traffic-flow target add dst-address=192.168.88.23 port=2055 version=5 \
    src-address=192.168.88.1
```

Укажите только клиентские интерфейсы, не WAN — иначе трафик может считаться
дважды. Если нужен только основной LAN, оставьте `interfaces=bridge-local`.

Если RscForge работает в Docker, проброс порта уже добавлен в `docker-compose.yml`:

```yaml
ports:
  - "2055:2055/udp"
```

После включения NetFlow нажмите «Обновить» на вкладке «Статистика»; первые
записи появятся после истечения таймаута потока (в примере — до 1 минуты).
В таблице «Устройства» остаются только локальные IP (из DHCP-аренд и приватных
сетей); публичные адреса интернета попадают только в топ доменов/меток.
Для устройств без DHCP-аренды в таблице будет показан IP-адрес.

## API

| Метод | Путь | Назначение |
|---|---|---|
| `GET` | `/` | Web UI |
| `GET` | `/healthz` | Healthcheck (без auth) |
| `GET/POST` | `/api/sources` | Список / создание URL-источника |
| `POST` | `/api/sources/upload` | Загрузка файла |
| `PATCH/DELETE` | `/api/sources/{id}` | Изменение / удаление |
| `POST` | `/api/sources/{id}/refresh` | Обновить один источник |
| `POST` | `/api/sources/refresh-all` | Обновить все источники |
| `GET/POST` | `/api/entries` | Список / ручное добавление |
| `GET` | `/api/entries/stats` | Сводная статистика |
| `PATCH/DELETE` | `/api/entries/{id}` | Изменение / удаление |
| `POST` | `/api/entries/bulk` | Массовые операции |
| `GET` | `/api/export/preview` | Предпросмотр `.rsc` |
| `GET` | `/api/export/download` | Скачивание `.rsc` из UI |
| `GET` | `/export.rsc` | Эндпоинт для MikroTik (токен или Basic auth) |
| `GET/PATCH` | `/api/settings` | Настройки экспорта |
| `GET` | `/api/mikrotik` | Статус интеграции с MikroTik |
| `POST` | `/api/mikrotik/run` | Запустить скрипт обновления на MikroTik |
| `GET` | `/api/stats/summary` | Сводка по NetFlow, устройствам и DHCP |
| `GET` | `/api/stats/devices` | Устройства и топ доменов по каждому |
| `GET` | `/api/stats/lists` | Топ доменов и меток из карты адресов |
| `GET` | `/api/stats/timeseries` | График попаданий по времени |

## Разработка

```bash
pip install -r requirements-dev.txt
pytest
```

Структура:

```
rscforge/
  main.py          # FastAPI, lifespan, роутеры
  config.py        # переменные окружения
  db.py            # SQLite-схема
  repositories.py  # доступ к данным
  parsers.py       # парсинг и нормализация
  htmlparse.py     # извлечение доменов из HTML-страниц
  resolver.py      # DNS-резолв доменов с кэшем
  mikrotik.py      # запуск скрипта обновления через API MikroTik
  stats/           # NetFlow, DHCP-опрос и агрегаты статистики
  rsc.py           # генератор .rsc
  services.py      # загрузка и обновление источников
  scheduler.py     # периодическое обновление
  auth.py          # Basic auth + export token
  routers/         # HTTP API
  templates/       # Jinja2 UI
  static/          # CSS/JS
tests/
```

## Ограничения

- Один address-list и один набор настроек экспорта (без мультисписков).
- Нет многопользовательского режима и ролей.
- Домены резолвятся сервером в IPv4 (A-записи). Домены только с IPv6
  пропускаются; для IPv6 нужен отдельный `/ipv6/firewall/address-list`.
- Wildcard-домены не поддерживаются RouterOS address-list: для `*.example.com`
  можно разрешить только базовый домен, перечислить все поддомены невозможно.
- Записи внешних источников синхронизируются с источником; ручные — нет.
- NetFlow видит только трафик, обработанный CPU RouterOS; HW-offloaded/traffic
  через switch chip в статистику не попадает.

## Безопасность

- Обязательно задайте `RSCFORGE_PASSWORD`, если сервис доступен другим
  устройствам в сети.
- Для MikroTik используйте `RSCFORGE_EXPORT_TOKEN`, чтобы не передавать
  пароль администратора в скриптах.
- Сервис `api` (8728) не шифрует трафик: ограничьте его доступ списком адресов
  сервера RscForge и используйте отдельного пользователя без прав `policy`
  и `reboot`.
- Не публикуйте сервис в интернет напрямую; при необходимости — reverse proxy
  с HTTPS.
- Источники скачиваются сервером, поэтому не добавляйте URL от недоверенных
  пользователей (риск SSRF).
