<p align="center">
  <img src="./preview.png" alt="RClockMG" width="720" />
</p>

<h1 align="center">RClockMG</h1>

<p align="center">Миграция на Rebecca, смена базы данных, восстановление и автоматические бэкапы</p>

<p align="center">
  <a href="https://github.com/Mrnoclock/RClockMG/releases/latest"><img src="https://img.shields.io/badge/version-26.0.0-2f6bff?style=flat-square" alt="v26.0.0" /></a>
  <img src="https://img.shields.io/badge/Ubuntu%20%7C%20Debian-555?style=flat-square" alt="Ubuntu | Debian" />
</p>

<p align="center"><a href="README.md">فارسی</a> · <a href="README.en.md">English</a> · <b>Русский</b></p>

> ⚠️ Перед миграцией или восстановлением сделайте полный бэкап. Сам [Rebecca](https://github.com/rebeccapanel/Rebecca) должен быть уже установлен на сервере.

## ✨ Два отдельных инструмента

| Инструмент | Назначение | Порт |
|---|---|---|
| 🧭 **RClockMG** | Мастер миграции, восстановления и смены базы | `7000` |
| 💾 **RClockBackup** | Панель автоматических бэкапов | `7001` |

Каждый устанавливается и удаляется отдельно и не затрагивает другой.

## 📥 Установка и обновление

Запустите на сервере:

```bash
sudo bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"
```

📦 Скачать последнюю версию: [Releases](https://github.com/Mrnoclock/RClockMG/releases/latest). Распакуйте на сервере и запустите в папке `sudo bash install.sh`.

Выберите в меню **1** (мастер) или **2** (панель бэкапов). В конце будут показаны адрес и токен для входа. Удаление и управление редиректом находятся в том же меню.

<details>
<summary>Установка без вопросов</summary>

```bash
# Мастер
sudo R_MIGRATOR_ACTION=install-wizard R_MIGRATOR_PORT=7000 bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"

# Панель бэкапов
sudo R_MIGRATOR_ACTION=install-backup R_BACKUP_PORT=7001 bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"
```

</details>

## 🧭 Мастер

Загрузите файл бэкапа: панель, база и число пользователей определяются автоматически.

| Возможность | Поддержка |
|---|---|
| 🔄 Миграция на Rebecca | PasarGuard · Marzban · 3x-ui · Hiddify |
| 🧪 Экспериментальная миграция | S-UI · Marzneshin · Remnawave |
| 🗄️ Восстановление и смена базы | Восстановление: SQLite · MySQL · MariaDB; смена: SQLite на MySQL или MariaDB и обратно |
| 📁 Входной файл | `zip` · `tar.gz` · `sql` · `db` · `json` |

- 🔗 Старые ссылки подписки продолжают работать и проверяются после завершения
- 👥 Трафик, лимиты, срок действия и данные подключения сохраняются
- 🔐 SSL-сертификаты тоже переносятся
- ↩️ При ошибке сервер автоматически возвращается к прежнему состоянию
- 🖥️ Узлы переносятся выключенными; на каждый сервер узла нужно установить [rebecca-node](https://github.com/rebeccapanel/rebecca-node)

## 💾 Панель бэкапов

- 📦 Полный бэкап панели и базы, включая сервис редиректа старых ссылок
- ⏰ Автоматическое расписание и удаление старых бэкапов
- 📱 Отправка в Telegram с возможностью шифрования и прокси
- 🧪 Реальная проверка восстановления во временной базе
- 🌊 Прямая отправка бэкапа в мастер на другом сервере

## 🛠️ Полезные команды

```bash
cat /opt/r-migrator/.access_token              # токен мастера
cat /opt/r-backup/backup_panel/.setup_token    # токен первого входа в панель бэкапов
journalctl -u r-migrator -f                    # лог мастера
journalctl -u r-backup -f                      # лог панели бэкапов
```


---

**© 2026 Mrnoclock** — Все права защищены · [`LICENSE`](LICENSE)

На основе [RClockMG by Mrnoclock](https://github.com/Mrnoclock/RClockMG)
