#!/bin/bash
set -e

echo ">>> Установка Мародёр Трекера..."

# Установка системных зависимостей
apt-get update
apt-get install -y python3 python3-pip nginx git zip unzip

# Создаём рабочую папку
mkdir -p /opt/moroder-tracker
cd /opt/moroder-tracker

# Клонируем репозиторий (если папка пустая)
if [ ! -f app.py ]; then
    git clone https://github.com/ТВОЙ_ЛОГИН/moroder-tracker.git .
fi

# Устанавливаем Python-библиотеки
pip3 install -r requirements.txt

# Создаём systemd-сервис для автозапуска
cat << 'SERVICE' > /etc/systemd/system/moroder.service
[Unit]
Description=Moroder Tracker
After=network.target

[Service]
User=root
WorkingDirectory=/opt/moroder-tracker
ExecStart=/usr/bin/python3 /opt/moroder-tracker/app.py
Restart=always

[Install]
WantedBy=multi-user.target
SERVICE

systemctl daemon-reload
systemctl enable moroder
systemctl start moroder

# Показываем статус
systemctl status moroder --no-pager

echo ""
echo "=============================================="
echo " Мародёр Трекер успешно установлен!"
echo " Откройте http://ваш-ip:5000 (логин admin/admin)"
echo " Для домена настройте nginx, пример в nginx.conf.example"
echo "=============================================="
