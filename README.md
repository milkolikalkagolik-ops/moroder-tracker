Мародёр Трекер – Полная установка и настройка
Что нужно перед началом
Сервер с Ubuntu 22.04 (чистый, только что установленный)

Домен, привязанный к IP сервера (создана A-запись)

Доступ к серверу по SSH (терминал)

Шаг 1. Установка трекера (одной командой)
Скопируй и вставь весь блок в терминал:

bash
cd /tmp && \
wget -q https://raw.githubusercontent.com/milkolikalkagolik-ops/moroder-tracker/main/install.sh -O install.sh && \
sed -i 's/ТВОЙ_ЛОГИН/milkolikalkagolik-ops/g' install.sh && \
bash install.sh

Жди 5 минут. сначало не будет нечего происходить В конце увидишь сообщение «Мародёр Трекер успешно установлен!».
Трекер уже запущен и доступен по адресу http://твой-ip-сервера:5000.
Логин: admin, пароль: admin.

Шаг 2. Настройка SSL (замочек)
Теперь сделаем, чтобы трекер открывался по https://ТВОЙДОМЕН.ЗОНА.
Важно: везде замени ТВОЙДОМЕН.ЗОНА на свой реальный домен, а ТВОЯ@ПОЧТА.ЗОНА на свою почту.

2.1. Создай временный конфиг nginx

bash
cat << 'EOF' > /etc/nginx/sites-available/tracker
server {
    listen 80;
    server_name ТВОЙДОМЕН.ЗОНА;
    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
EOF
ln -sf /etc/nginx/sites-available/tracker /etc/nginx/sites-enabled/tracker
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl restart nginx

2.2. Выпусти SSL-сертификат

bash
wget -O - https://get.acme.sh | sh -s email=ТВОЯ@ПОЧТА.ЗОНА
source ~/.bashrc
acme.sh --issue -d ТВОЙДОМЕН.ЗОНА --nginx

Дождись надписи «Cert success».

2.3. Установи сертификат и переведи сайт на HTTPS

bash
mkdir -p /etc/nginx/ssl
acme.sh --install-cert -d ТВОЙДОМЕН.ЗОНА \
  --key-file       /etc/nginx/ssl/ТВОЙДОМЕН.ЗОНА.key \
  --fullchain-file /etc/nginx/ssl/ТВОЙДОМЕН.ЗОНА.cer \
  --reloadcmd     "systemctl reload nginx"

cat << 'EOF' > /etc/nginx/sites-available/tracker
server {
    listen 80;
    server_name ТВОЙДОМЕН.ЗОНА;
    return 301 https://$host$request_uri;
}
server {
    listen 443 ssl;
    server_name ТВОЙДОМЕН.ЗОНА;
    ssl_certificate /etc/nginx/ssl/ТВОЙДОМЕН.ЗОНА.cer;
    ssl_certificate_key /etc/nginx/ssl/ТВОЙДОМЕН.ЗОНА.key;
    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
EOF
nginx -t && systemctl restart nginx

Проверка: открой в браузере https://ТВОЙДОМЕН.ЗОНА – должен появиться замочек и страница входа в трекер.

Шаг 3. Последний штрих
Войди в трекер (логин admin, пароль admin).

В левом меню нажми «Настройки».

В поле «Домен трекера» введи https://ТВОЙДОМЕН.ЗОНА (обязательно с https://).

Нажми «Сохранить».

Теперь все ссылки (клик-урлы, постбеки, лендинги) будут использовать твой домен с HTTPS.

Как пользоваться (кратко)
Создание лендинга
Лендинги → Создать.

Выбери тип URL и вставь ссылку на свой лендинг.
Или выбери Загрузить ZIP, загрузи архив с лендингом (главная страница должна называться index.html, либо укажи своё имя в поле «Индексный файл»).

Нажми «Создать».

Добавление оффера
Офферы → Создать.

Введи название, вставь URL оффера (из партнёрской сети), укажи выплату (например, 2.5).

Нажми «Создать».

Запуск кампании
Кампании → Создать.

Дай название кампании.

Выбери созданные лендинг и оффер.

При необходимости включи JS-челлендж (защита от ботов).

Нажми «Создать».

В списке кампаний нажми значок 🔗 рядом с нужной кампанией.

Скопируй клик-урл – его вставляешь в рекламную сеть.

Постбек-урл отдай партнёрской сети, чтобы она сообщала о конверсиях.

Просмотр статистики
Все данные (клики, лиды, аппрув, доход, расход) смотри в разделе Кампании, а также в Лендингах, Офферах, Источниках и Партнёрках. Клик-лог показывает каждый клик с деталями.

Если что-то пошло не так – полный сброс и повтор
Выполни эти команды, чтобы удалить трекер и все настройки, и начни заново с Шага 1:

bash
systemctl stop moroder
systemctl disable moroder
rm -f /etc/systemd/system/moroder.service
rm -rf /opt/moroder-tracker
rm -f /etc/nginx/sites-available/tracker /etc/nginx/sites-enabled/tracker
rm -rf /etc/nginx/ssl /root/.acme.sh
nginx -t && systemctl restart nginx
