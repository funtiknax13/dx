# Деплой на прод

Рассчитано на слабый VPS: в Docker живут только `db` и `api`, фронтенд —
статические файлы, которые отдаёт nginx, установленный прямо на хост (не в
контейнере). Это экономит память/CPU на лишнем контейнере и на сборке
фронтенда на самом сервере (её лучше вообще не делать на слабой машине —
см. шаг 3).

## 0. Что нужно на сервере

- Docker + Docker Compose plugin.
- nginx (пакет из дистрибутива, не контейнер).
- certbot + плагин `certbot-nginx` (для TLS).
- Node.js **не обязателен** на сервере — фронтенд собирается заранее в другом
  месте (см. шаг 3).

## 1. Клонировать репозиторий

```bash
git clone https://github.com/funtiknax13/dx.git /srv/dh
cd /srv/dh
```

## 2. Секреты

```bash
cp .env.example .env
```

Заполнить `.env` (лежит в корне репозитория, рядом с `docker-compose.prod.yml`):

- `SECRET_KEY`, `ADMIN_SECRET_KEY` — сгенерировать отдельно каждый:
  `openssl rand -hex 32`
- `POSTGRES_PASSWORD` — любой длинный случайный пароль.
- `FRONTEND_ORIGIN` — реальный домен с `https://`.
- `INITIAL_ADMIN_EMAIL` / `INITIAL_ADMIN_PASSWORD` — с этим войдёшь как
  первый admin при первом старте.
- `SMTP_*` — данные Яндекс.Почты (см. комментарий в `backend/.env.example`,
  там же инструкция про пароль приложения).
- `MEDIA_HOST_PATH` — куда на диске сервера будут физически лежать
  загруженные фото/GPX/FIT, по умолчанию `/srv/dh/media`.

Приложение **откажется стартовать**, если `ENVIRONMENT=production`, а
`SECRET_KEY`/`ADMIN_SECRET_KEY`/`INITIAL_ADMIN_PASSWORD` остались дефолтными
или короче 32 символов — это защита от “забыл поменять”, а не баг, если
увидишь ошибку при первом запуске — значит `.env` не до конца заполнен.

Создать директорию для медиа заранее:

```bash
mkdir -p /srv/dh/media
```

## 3. Собрать фронтенд (не на сервере, если он слабый)

Собери `frontend/dist` на своей машине или в CI (см.
`.github/workflows/ci.yml` — можно добавить туда джобу, которая по тегу
собирает и кладёт архив в Release) и залей на сервер:

```bash
# локально
cd frontend
npm ci
npm run build   # берёт frontend/.env.production — относительные /api/v1, /media

# на сервере
mkdir -p /srv/dh/frontend-dist
rsync -avz --delete dist/ user@server:/srv/dh/frontend-dist/
```

⚠️ Собирай из чистого клона/CI, не из dev-контейнера `frontend`
(`docker-compose.yml`) — там `VITE_API_URL`/`VITE_MEDIA_URL` уже
проставлены в окружении контейнера (`frontend/.env`, абсолютный
`http://localhost:8000`), а такие переменные у Vite имеют приоритет над
`.env.production` и молча запекутся в сборку вместо относительных путей.

Если сервер всё же достаточно живой, чтобы собрать фронтенд на месте —
просто `npm ci && npm run build` в `/srv/dh/frontend` и скопировать
`dist/` в `/srv/dh/frontend-dist`.

## 4. Поднять backend + БД

```bash
cd /srv/dh
docker compose -f docker-compose.prod.yml up -d --build
```

Applies миграции автоматически при старте (`alembic upgrade head` — часть
команды контейнера `api`). API слушает только `127.0.0.1:8000` — наружу не
торчит, доступ только через nginx на хосте.

## 5. Настроить nginx на хосте

```bash
sudo cp nginx/dh.conf /etc/nginx/sites-available/dh
sudo ln -s /etc/nginx/sites-available/dh /etc/nginx/sites-enabled/dh
```

В скопированном файле заменить:
- `CHANGE_ME.example` → реальный домен (в обоих `server` блоках).
- `/srv/dh/frontend-dist` и `/srv/dh/media/` → пути с шага 2–3, если
  выбрал другие.

Первый запуск — до выпуска сертификата TLS-блок (`listen 443`) ещё не
сможет стартовать (нет файлов сертификата). Порядок:

```bash
# 1. временно закомментировать server-блок с listen 443 в /etc/nginx/sites-available/dh
sudo nginx -t && sudo systemctl reload nginx

# 2. получить сертификат (certbot сам допишет location для ACME-challenge,
#    либо используется /.well-known/acme-challenge/ из конфига выше)
sudo certbot --nginx -d CHANGE_ME.example

# 3. раскомментировать блок с listen 443 обратно, certbot обычно делает это сам
sudo nginx -t && sudo systemctl reload nginx
```

Certbot настраивает автопродление сам (systemd timer), но **сам nginx не
перезагружает** (сертификат здесь выпускается через `webroot`, а не через
`--nginx`-плагин) — продлённый файл на диске без этого так и останется
непрочитанным рабочими процессами nginx до следующего ручного `reload`,
пока не наступит реальный простой из-за просроченного in-memory
сертификата (ровно так уже разово ловили на проде). Поставить hook —
обязательный, разовый шаг:

```bash
sudo cp nginx/certbot-deploy-hooks/reload-nginx.sh \
  /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
sudo chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
```

Проверить, что сработает: `sudo certbot renew --dry-run` — в выводе/логе
(`/var/log/letsencrypt/letsencrypt.log`) должен появиться hook
`reload-nginx.sh` (dry-run его не выполняет, только находит).

⚠️ Сразу после этого — поставить `SECURE_COOKIES=true` в `.env` (в корне,
рядом с `docker-compose.prod.yml`) и `docker compose -f
docker-compose.prod.yml up -d --force-recreate api`. Пока сайт живёт на
голом HTTP, это должно быть `false` — иначе браузер молча отказывается
сохранять cookie сессии `/admin-tools`/SQLAdmin (помечена `Secure`, а
соединение не HTTPS), и зайти в админку не получится ни с каким паролем,
хотя сами учётные данные будут верными. Первое включение до появления
домена — ровно так наступили в этот баг.

## 6. Проверка

- `curl -I https://твой-домен/` → 200, отдаёт `index.html`.
- `curl https://твой-домен/api/v1/events` → JSON.
- Залогиниться как `INITIAL_ADMIN_EMAIL` / `INITIAL_ADMIN_PASSWORD` из `.env`,
  зайти в `/admin-tools`, сразу поменять свой пароль через `/admin-tools`
  или SQLAdmin.

## 7. Обновление после изменений в коде

Вручную (если CI/CD из шага 7.1 не настроен или нужно обновить руками):

```bash
cd /srv/dh
git pull
docker compose -f docker-compose.prod.yml up -d --build   # пересобирает и перезапускает api
# при изменениях фронтенда — повторить шаг 3 (собрать и rsync dist/)
```

`docker compose restart` **не** подхватывает изменения `.env` — если менял
секреты, нужно `docker compose -f docker-compose.prod.yml up -d --force-recreate api`.

### Справочник городов (GeoNames)

Список городов для выбора города в профиле лежит готовым файлом в репозитории
(`backend/app/data/cities.csv.gz`, данные © GeoNames, CC BY 4.0). После первой
выкатки этой фичи (и после обновления файла) залить его в БД — команда
идемпотентна, интернет не нужен:

```bash
docker compose -f docker-compose.prod.yml exec api python -m app.scripts.cities load
# один раз — перенести старые текстовые города пользователей на справочник:
docker compose -f docker-compose.prod.yml exec api python -m app.scripts.cities backfill
```

Обновить сам датасет (локально, качает GeoNames) — `python -m app.scripts.cities
build`, затем закоммитить обновлённый `cities.csv.gz`.

### 7.1 CI/CD (автодеплой при пуше в main)

`.github/workflows/ci.yml` содержит джобу `deploy`, которая запускается
после того, как оба джоба (`backend`, `frontend`) прошли зелёными, и только
при пуше в `main` (не на PR). Она сама:

1. Собирает `frontend/dist` на раннере GitHub (не на слабом VPS).
2. Заливает его на сервер по `rsync` в `/srv/dh/frontend-dist`.
3. По SSH заходит на сервер, делает `git fetch && git reset --hard
   origin/main`, пересобирает и перезапускает `api` через
   `docker compose -f docker-compose.prod.yml up -d --build`.
4. Чистит неиспользуемые образы/билд-кэш (`docker image/builder prune`) —
   без этого диск на слабом VPS быстро забивается пересборками.

**Настройка (один раз)** — три секрета в GitHub: репозиторий →
Settings → Secrets and variables → Actions → New repository secret:

| Имя | Значение |
|---|---|
| `DEPLOY_SSH_KEY` | Приватный ключ целиком (весь файл `~/.ssh/dh_deploy_ed25519`, включая `-----BEGIN...-----`/`-----END...-----` строки) |
| `DEPLOY_HOST` | IP или домен сервера |
| `DEPLOY_USER` | `root` (или другой пользователь с доступом к `/srv/dh` и Docker) |

Публичный ключ уже должен быть в `~/.ssh/authorized_keys` на сервере — это
тот же ключ, которым разворачивали сервер изначально, просто даём GitHub
Actions пользоваться им тоже.

После этого любой `git push` в `main` (прошедший CI) автоматически
доезжает до продакшена за пару минут — прогресс виден во вкладке Actions
репозитория на GitHub.

**Важно**: деплой-скрипт делает `git reset --hard origin/main` на
сервере — любые ручные правки прямо в `/srv/dh` на сервере будут потеряны
при следующем автодеплое. Все изменения — только через git.

## 8. Бэкап БД

Не автоматизировано — на первое время вручную:

```bash
docker compose -f docker-compose.prod.yml exec db \
  pg_dump -U dh dh | gzip > "backup-$(date +%F).sql.gz"
```

Стоит повесить на cron и складывать куда-то за пределы того же диска.

## 9. Закрытое тестирование Garmin

Страница `/lab/garmin` отсутствует в меню. Интеграция использует неофициальную
библиотеку `garminconnect`: её работоспособность зависит от изменений Garmin Connect.
До включения пилота API возвращает 404; после включения доступ имеют администраторы
DH и участники, принявшие приглашение. Обычная авторизация DH обязательна.

В `.env` на сервере (локально — `backend/.env`) задайте:

```dotenv
GARMIN_PILOT_ENABLED=true
GARMIN_PILOT_INVITE_TOKEN=<случайный секрет длиной не менее 32 символов>
GARMIN_SESSION_KEY=<ключ Fernet>
```

Сгенерировать два независимых значения можно в окружении backend:

```bash
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

После установки переменных пересоздайте контейнер API; штатный запуск применит
миграцию. Секрет приглашения отправляйте только тестировщикам, в ссылке вида
`https://<домен>/lab/garmin#invite=<GARMIN_PILOT_INVITE_TOKEN>`. Фрагмент ссылки
не передаётся серверу при открытии страницы; после входа DH приложение обменивает
его на доступ через POST и удаляет из адресной строки. Смена секрета останавливает
приём старых приглашений; уже принятый доступ сохраняется в `garmin_connections`.
Для полного выключения пилота используйте `GARMIN_PILOT_ENABLED=false`.

Ключ Fernet храните отдельно от БД и включите в защищённый бэкап конфигурации:
без него сохранённые сессии нельзя расшифровать. Пароль не сохраняется в постоянной
сессии. При MFA временное состояние входа (оно может содержать пароль) шифруется,
действует пять минут и удаляется после подтверждения, отмены или следующего
обращения к статусу после истечения срока. Участник может отключить Garmin на странице.

Пилот получает до 30 последних тренировок по кнопке, без фонового опроса.
Беговая тренировка предлагается к привязке, если есть участие этого пользователя
в загруженном организатором протоколе, совпадают дата события по Москве, старт
и дистанция в пределах обычных допусков DH. Перед сохранением скачивается исходный
FIT и повторно проверяется; подтверждение привязки запрашивается у участника.
Неоднозначные совпадения и замена существующих результатов запрещены. При
отключении Garmin результаты и отметки об импорте сохраняются, токены удаляются.

Проверять настоящий вход и MFA нужно из целевого окружения с тестовым аккаунтом
Garmin: автоматические тесты заменяют сетевые обращения и не проверяют доступность
Garmin из России. Сначала включите пилот для нескольких тестировщиков через HTTPS.
