# RabotaBot — Резюме и отклики

Telegram-бот на Python (aiogram):

1. `/start` — приветствие и сбор ссылки на вакансию  
2. Голосовое «о себе» → резюме + сопроводительное письмо  
3. Телефон → запись заявки в Google Таблицу **RabotaBot-Заявки**  
4. `/status` — статус отклика по телефону  

Таблица ID: `1MRBFaoKDh-IcNpuI3-qQNcM9lh4z6GTKjPljAnkbhOw`

---

## Быстрый запуск

1. Скопируй `.env.example` → `.env` и заполни токены.  
2. Положи `credentials.json` в эту папку (см. инструкцию ниже).  
3. В терминале:

```bash
cd bot-5-rabotabot
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

В Telegram: `/start` → ссылка → голосовое → телефон.

---

## Как подключить сервисный аккаунт Google

Без этого шага бот **не сможет** писать в таблицу.

### 1. Создай проект в Google Cloud

1. Открой [Google Cloud Console](https://console.cloud.google.com/)  
2. Сверху выбери **создать проект** (например `RabotaBot`)  
3. Дождись, пока проект станет активным  

### 2. Включи Google Sheets API

1. Меню **APIs & Services** → **Library**  
2. Найди **Google Sheets API**  
3. Нажми **Enable** (Включить)

### 3. Создай сервисный аккаунт и скачай ключ

1. **APIs & Services** → **Credentials**  
2. **Create credentials** → **Service account**  
3. Имя: например `rabotabot-sheets` → **Create and continue**  
4. Роль можно пропустить → **Done**  
5. Открой созданный аккаунт → вкладка **Keys**  
6. **Add key** → **Create new key** → тип **JSON** → скачай файл  

### 4. Куда положить `credentials.json`

1. Переименуй скачанный файл в **`credentials.json`**  
2. Положи его **сюда**, в папку бота:

```text
AI-bots-kurs/bot-5-rabotabot/credentials.json
```

3. В `.env` должно быть:

```env
GOOGLE_CREDENTIALS=credentials.json
SHEET_ID=1MRBFaoKDh-IcNpuI3-qQNcM9lh4z6GTKjPljAnkbhOw
```

Важно: файл `credentials.json` уже в `.gitignore` — в git он не попадёт.

### 5. Дай аккаунту доступ к таблице (обязательно!)

1. Открой `credentials.json` в блокноте  
2. Найди поле **`client_email`** — выглядит так:  
   `rabotabot-sheets@....iam.gserviceaccount.com`  
3. Открой Google Таблицу **RabotaBot-Заявки**  
4. Нажми **Настройки доступа** (Share)  
5. Вставь этот email и дай право **Редактор**  
6. Отправь доступ  

Без шага 5 таблица будет «чужой» для бота — запись не пройдёт.

### 6. Проверь шапку таблицы

В первой строке должно быть:

`ID заявки | Дата/Время | Username | Имя | Телефон | Вакансия | Сумма | Статус`

---

## Переменные `.env`

| Переменная | Что это |
|---|---|
| `BOT_TOKEN` | Токен от @BotFather |
| `SHEET_ID` | ID Google Таблицы |
| `GOOGLE_CREDENTIALS` | Путь к `credentials.json` |
| `OPENAI_API_KEY` | Ключ OpenAI (голос Whisper + текст резюме) |

---

## Команды бота

| Команда | Действие |
|---|---|
| `/start` | Новый отклик: ссылка → голос → телефон |
| `/status` | Спросить телефон и показать вакансию + статус |
| `/cancel` | Отменить текущий шаг |
