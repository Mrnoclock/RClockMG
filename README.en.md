<p align="center">
  <img src="./preview.png" alt="RClockMG" width="720" />
</p>

<h1 align="center">RClockMG</h1>

<p align="center">Migrate to Rebecca, change its database, restore, and back up automatically</p>

<p align="center">
  <a href="https://github.com/Mrnoclock/RClockMG/releases/latest"><img src="https://img.shields.io/badge/version-26.0.0-2f6bff?style=flat-square" alt="v26.0.0" /></a>
  <img src="https://img.shields.io/badge/Ubuntu%20%7C%20Debian-555?style=flat-square" alt="Ubuntu | Debian" />
</p>

<p align="center"><a href="README.md">فارسی</a> · <b>English</b> · <a href="README.ru.md">Русский</a></p>

> ⚠️ Take a full backup before a migration or restore. [Rebecca](https://github.com/rebeccapanel/Rebecca) itself must already be installed on the server.

## ✨ Two separate tools

| Tool | What it does | Port |
|---|---|---|
| 🧭 **RClockMG** | Wizard for migration, restore and database change | `7000` |
| 💾 **RClockBackup** | Automatic backup panel | `7001` |

Each is installed and removed on its own, without touching the other.

## 📥 Install and update

Run this on the server:

```bash
sudo bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"
```

📦 Download the latest version: [Releases](https://github.com/Mrnoclock/RClockMG/releases/latest). Unpack it on the server and run `sudo bash install.sh` inside the folder.

Choose **1** (wizard) or **2** (backup panel) in the menu. The address and login token are shown at the end. Uninstall and redirect management are in the same menu.

<details>
<summary>Install without questions</summary>

```bash
# Wizard
sudo R_MIGRATOR_ACTION=install-wizard R_MIGRATOR_PORT=7000 bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"

# Backup panel
sudo R_MIGRATOR_ACTION=install-backup R_BACKUP_PORT=7001 bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"
```

</details>

## 🧭 Wizard

Upload the backup file; the panel, database and number of users are detected automatically.

| Feature | Supported |
|---|---|
| 🔄 Migration to Rebecca | PasarGuard · Marzban · 3x-ui · Hiddify |
| 🧪 Experimental migration | S-UI · Marzneshin · Remnawave |
| 🗄️ Restore and database change | Restore: SQLite · MySQL · MariaDB — change: SQLite to MySQL or MariaDB and back |
| 📁 Input file | `zip` · `tar.gz` · `sql` · `db` · `json` |

- 🔗 Old subscription links keep working and are tested after the job
- 👥 Users keep their usage, limits, expiry and credentials
- 🔐 SSL certificates are moved too
- ↩️ If a job fails, the server returns to its previous state automatically
- 🖥️ Nodes are moved switched off; each node server needs [rebecca-node](https://github.com/rebeccapanel/rebecca-node)

## 💾 Backup panel

- 📦 Full backup of panel and database, including the redirect service for old links
- ⏰ Automatic schedule and clean-up of old backups
- 📱 Delivery to Telegram, with optional encryption and proxy
- 🧪 Real restore test in a temporary database
- 🌊 Sends a backup straight to the wizard on another server

## 🛠️ Useful commands

```bash
cat /opt/r-migrator/.access_token              # wizard token
cat /opt/r-backup/backup_panel/.setup_token    # first login token of the backup panel
journalctl -u r-migrator -f                    # wizard log
journalctl -u r-backup -f                      # backup panel log
```


---

**© 2026 Mrnoclock** — All rights reserved · [`LICENSE`](LICENSE)

Based on [RClockMG by Mrnoclock](https://github.com/Mrnoclock/RClockMG)
