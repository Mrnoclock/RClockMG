<p align="center">
  <img src="./preview.png" alt="RClockMG" width="720" />
</p>

<h1 align="center">RClockMG</h1>

<p align="center" dir="rtl">مهاجرت به ربکا، تغییر دیتابیس، ریستور و بکاپ خودکار</p>

<p align="center">
  <a href="https://github.com/Mrnoclock/RClockMG/releases/latest"><img src="https://img.shields.io/badge/version-26.0.0-2f6bff?style=flat-square" alt="v26.0.0" /></a>
  <img src="https://img.shields.io/badge/Ubuntu%20%7C%20Debian-555?style=flat-square" alt="Ubuntu | Debian" />
</p>

<p align="center"><b>فارسی</b> · <a href="README.en.md">English</a> · <a href="README.ru.md">Русский</a></p>

<div dir="rtl" align="right">

> ⚠️ قبل از مهاجرت یا ریستور یک بکاپ کامل بگیرید. خود [ربکا](https://github.com/rebeccapanel/Rebecca) باید از قبل روی سرور نصب باشد.

## ✨ دو ابزار جدا

| ابزار | کار | پورت |
|---|---|---|
| 🧭 **RClockMG** | ویزارد مهاجرت، ریستور و تغییر دیتابیس | `7000` |
| 💾 **RClockBackup** | پنل بکاپ خودکار | `7001` |

هرکدام جدا نصب و حذف می‌شود و به دیگری کاری ندارد.

## 📥 نصب و به‌روزرسانی

روی سرور اجرا کنید:

<div dir="ltr" align="left">

```bash
sudo bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"
```

</div>

📦 دانلود آخرین نسخه: [Releases](https://github.com/Mrnoclock/RClockMG/releases/latest) — فایل را روی سرور باز کنید و داخل پوشه `sudo bash install.sh` بزنید.

از منو گزینهٔ **۱** (ویزارد) یا **۲** (پنل بکاپ) را بزنید. در پایان، آدرس و توکن ورود نمایش داده می‌شود. حذف و مدیریت ریدایرکت هم در همین منو است.

<details>
<summary>نصب بدون سؤال</summary>

<div dir="ltr" align="left">

```bash
# ویزارد
sudo R_MIGRATOR_ACTION=install-wizard R_MIGRATOR_PORT=7000 bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"

# پنل بکاپ
sudo R_MIGRATOR_ACTION=install-backup R_BACKUP_PORT=7001 bash -c "$(curl -fsSL 'https://raw.githubusercontent.com/Mrnoclock/RClockMG/main/install.sh?v='$(date +%s))"
```

</div>

</details>

## 🧭 ویزارد

فایل بکاپ را آپلود کنید؛ پنل، دیتابیس و تعداد کاربران خودکار تشخیص داده می‌شود.

| امکان | پشتیبانی |
|---|---|
| 🔄 مهاجرت به ربکا | PasarGuard · Marzban · 3x-ui · Hiddify |
| 🧪 مهاجرت آزمایشی | S-UI · Marzneshin · Remnawave |
| 🗄️ ریستور و تغییر دیتابیس | ریستور: SQLite · MySQL · MariaDB — تغییر: SQLite به MySQL یا MariaDB و برعکس |
| 📁 فایل ورودی | `zip` · `tar.gz` · `sql` · `db` · `json` |

- 🔗 لینک‌های اشتراک قدیمی فعال می‌مانند و بعد از کار تست می‌شوند
- 👥 مصرف، حجم، انقضا و مشخصات اتصال کاربران حفظ می‌شود
- 🔐 گواهی‌های SSL هم منتقل می‌شوند
- ↩️ اگر کار خطا بدهد، سرور خودکار به حالت قبل برمی‌گردد
- 🖥️ نودها خاموش منتقل می‌شوند؛ روی هر سرور نود باید [rebecca-node](https://github.com/rebeccapanel/rebecca-node) نصب شود

## 💾 پنل بکاپ

- 📦 بکاپ کامل پنل و دیتابیس، همراه سرویس ریدایرکت لینک‌های قدیمی
- ⏰ زمان‌بندی خودکار و حذف بکاپ‌های قدیمی
- 📱 ارسال به تلگرام، با امکان رمزگذاری و پروکسی
- 🧪 تست واقعی ریستور در یک دیتابیس موقت
- 🌊 ارسال مستقیم بکاپ به ویزارد سرور مقصد

## 🛠️ دستورات کاربردی

<div dir="ltr" align="left">

```bash
cat /opt/r-migrator/.access_token              # توکن ویزارد
cat /opt/r-backup/backup_panel/.setup_token    # توکن اولین ورود پنل بکاپ
journalctl -u r-migrator -f                    # لاگ ویزارد
journalctl -u r-backup -f                      # لاگ پنل بکاپ
```

</div>


---

**© 2026 Mrnoclock** — همه حقوق محفوظ است · [`LICENSE`](LICENSE)

بر پایهٔ [RClockMG by Mrnoclock](https://github.com/Mrnoclock/RClockMG)

</div>
