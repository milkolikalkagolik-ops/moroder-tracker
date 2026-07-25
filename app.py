import sqlite3, datetime, secrets, json, os, time, requests, threading
from flask import Flask, request, redirect, render_template_string, session, send_from_directory, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
import psutil

app = Flask(__name__)
import base64

LOGO_PATH = '/opt/moroder-tracker/jack.png'
try:
    with open(LOGO_PATH, 'rb') as f:
        LOGO_BASE64 = base64.b64encode(f.read()).decode('utf-8')
except:
    LOGO_BASE64 = ''  # если файла нет, будет пусто
    FAVICON_PATH = '/opt/moroder-tracker/favicon.png'
try:
    with open(FAVICON_PATH, 'rb') as f:
        FAVICON_BASE64 = base64.b64encode(f.read()).decode('utf-8')
except:
    FAVICON_BASE64 = ''
app.secret_key = 'morader_secret_key_change_me'
DB = 'tracker.db'
PER_PAGE = 15
TEMPLATES_FILE = 'affiliate_networks.json'
UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'landers')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# ------------------------------------------------------------
# Глобальный домен (будет загружен из БД при старте)
DOMAIN = 'localhost'

def init_db():
    conn = sqlite3.connect(DB)
    c = conn.cursor()

    c.execute('''CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, password_hash TEXT, role TEXT DEFAULT 'guest')''')
    c.execute("INSERT OR IGNORE INTO users (username, password_hash, role) VALUES ('admin', ?, 'admin')",
              (generate_password_hash('admin'),))

    c.execute('''CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE)''')

    c.execute('''CREATE TABLE IF NOT EXISTS landers (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, group_id INTEGER,
        url TEXT DEFAULT '', language TEXT DEFAULT '', type TEXT DEFAULT 'url',
        file_path TEXT DEFAULT '', index_file TEXT DEFAULT 'index.html',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY(group_id) REFERENCES groups(id))''')

    c.execute('''CREATE TABLE IF NOT EXISTS offers (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, group_id INTEGER,
        affiliate_network_id INTEGER, url TEXT DEFAULT '', payout REAL DEFAULT 0,
        country TEXT DEFAULT '', cap_enabled INTEGER DEFAULT 0, cap_clicks INTEGER DEFAULT 0,
        cap_conversions INTEGER DEFAULT 0, cap_reset_period_hours INTEGER DEFAULT 0,
        cap_reset_time_utc3 TEXT DEFAULT '', reserve_offer_id INTEGER DEFAULT NULL,
        default_lander_id INTEGER DEFAULT NULL, created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(group_id) REFERENCES groups(id), FOREIGN KEY(affiliate_network_id) REFERENCES affiliate_networks(id),
        FOREIGN KEY(reserve_offer_id) REFERENCES offers(id), FOREIGN KEY(default_lander_id) REFERENCES landers(id))''')

    c.execute('''CREATE TABLE IF NOT EXISTS traffic_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, type TEXT DEFAULT 'postback',
        url_template TEXT DEFAULT '', postback_url_template TEXT DEFAULT '', api_key TEXT DEFAULT '')''')

    c.execute('''CREATE TABLE IF NOT EXISTS affiliate_networks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, url_template TEXT DEFAULT '',
        postback_url_template TEXT DEFAULT '')''')

    c.execute('''CREATE TABLE IF NOT EXISTS campaigns (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, lander_id INTEGER,
        offer_id INTEGER, cpc REAL DEFAULT 0.002, traffic_source_id INTEGER,
        affiliate_network_id INTEGER, api_spent REAL DEFAULT 0,
        js_challenge_enabled INTEGER DEFAULT 0, js_challenge_level TEXT DEFAULT 'easy',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(lander_id) REFERENCES landers(id), FOREIGN KEY(offer_id) REFERENCES offers(id),
        FOREIGN KEY(traffic_source_id) REFERENCES traffic_sources(id),
        FOREIGN KEY(affiliate_network_id) REFERENCES affiliate_networks(id))''')

    c.execute('''CREATE TABLE IF NOT EXISTS clicks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id INTEGER, lander_id INTEGER,
        offer_id INTEGER, click_id TEXT, ip TEXT, user_agent TEXT, country TEXT, city TEXT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY(campaign_id) REFERENCES campaigns(id))''')

    c.execute('''CREATE TABLE IF NOT EXISTS leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id INTEGER, offer_id INTEGER,
        lander_id INTEGER, click_id TEXT, status TEXT DEFAULT 'pending', payout REAL DEFAULT 0,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY(campaign_id) REFERENCES campaigns(id))''')

    c.execute('''CREATE TABLE IF NOT EXISTS conversions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, click_id TEXT, payout REAL,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP)''')

    c.execute('''CREATE TABLE IF NOT EXISTS rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id INTEGER NOT NULL, name TEXT,
        condition_type TEXT, operator TEXT, value TEXT, action TEXT,
        lander_id INTEGER, offer_id INTEGER, js_challenge INTEGER DEFAULT 0,
        priority INTEGER DEFAULT 0, FOREIGN KEY(campaign_id) REFERENCES campaigns(id),
        FOREIGN KEY(lander_id) REFERENCES landers(id), FOREIGN KEY(offer_id) REFERENCES offers(id))''')

    c.execute('''CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY, value TEXT DEFAULT '')''')
    conn.commit()
    conn.close()

def load_domain():
    global DOMAIN
    try:
        conn = sqlite3.connect(DB)
        c = conn.cursor()
        c.execute("SELECT value FROM settings WHERE key='domain'")
        row = c.fetchone()
        conn.close()
        if row and row[0]:
            DOMAIN = row[0]
    except:
        pass

init_db()
load_domain()

# Фоновая синхронизация Push.House (без изменений)
def sync_api_spent():
    while True:
        time.sleep(3600)
        try:
            conn = sqlite3.connect(DB)
            c = conn.cursor()
            c.execute("SELECT id, name, api_key FROM traffic_sources WHERE api_key != ''")
            for src_id, src_name, api_key in c.fetchall():
                try:
                    resp = requests.get('https://api.push.house/v1/statistics',
                                        headers={'Authorization': f'Bearer {api_key}'},
                                        params={'date_from': (datetime.datetime.now() - datetime.timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S'),
                                                'date_to': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')})
                    if resp.status_code == 200:
                        for item in resp.json().get('campaigns', []):
                            c.execute("UPDATE campaigns SET api_spent = api_spent + ? WHERE name=? AND traffic_source_id=?",
                                      (item.get('spent', 0), item.get('name'), src_id))
                except: pass
            conn.commit()
            conn.close()
        except: pass

threading.Thread(target=sync_api_spent, daemon=True).start()

# ------------------------------------------------------------
# Авторизация
def get_user(username):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE username=?", (username,))
    row = c.fetchone()
    conn.close()
    return dict(zip(['id','username','password_hash','role'], row)) if row else None

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username','')
        password = request.form.get('password','')
        user = get_user(username)
        if user and check_password_hash(user['password_hash'], password):
            session.update(logged_in=True, user_id=user['id'], username=user['username'], role=user['role'])
            return redirect('/campaigns')
        return 'Неверный логин или пароль. <a href="/login">Попробовать снова</a>'
    return '''<form method="post">Логин: <input type="text" name="username"><br>Пароль: <input type="password" name="password"><br><input type="submit" value="Войти"></form>'''

def login_required(f):
    def wrap(*args, **kwargs):
        if not session.get('logged_in'): return redirect('/login')
        return f(*args, **kwargs)
    wrap.__name__ = f.__name__
    return wrap

def admin_required(f):
    def wrap(*args, **kwargs):
        if session.get('role') != 'admin': return "Доступ запрещён", 403
        return f(*args, **kwargs)
    wrap.__name__ = f.__name__
    return wrap

@app.route('/')
@login_required
def index(): return redirect('/campaigns')

# ------------------------------------------------------------
# Настройки (админ)
@app.route('/settings', methods=['GET', 'POST'])
@login_required
@admin_required
def settings_page():
    global DOMAIN
    if request.method == 'POST':
        domain = request.form.get('domain','').strip()
        if domain:
            conn = sqlite3.connect(DB)
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('domain', ?)", (domain,))
            conn.commit()
            conn.close()
            DOMAIN = domain  # обновляем глобальную переменную сразу
        return redirect('/settings')
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("SELECT value FROM settings WHERE key='domain'")
    row = c.fetchone()
    current_domain = row[0] if row and row[0] else ''
    conn.close()
    return render_template_string(SETTINGS_HTML, domain=current_domain, active_page='settings')

# ------ Users ------
@app.route('/admin/users')
@admin_required
def admin_users():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT id, username, role FROM users ORDER BY username')
    users = c.fetchall()
    conn.close()
    return render_template_string(USERS_HTML, users=users, active_page='admin')

@app.route('/admin/user/create', methods=['POST'])
@admin_required
def create_user():
    username = request.form['username'].strip()
    password = request.form['password'].strip()
    role = request.form.get('role', 'guest')
    conn = sqlite3.connect(DB)
    try:
        conn.execute("INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                     (username, generate_password_hash(password), role))
        conn.commit()
    except: pass
    conn.close()
    return redirect('/admin/users')

@app.route('/admin/user/edit/<int:id>', methods=['POST'])
@admin_required
def edit_user(id):
    username = request.form['username'].strip()
    password = request.form.get('password', '').strip()
    role = request.form.get('role', 'guest')
    conn = sqlite3.connect(DB)
    if password:
        conn.execute("UPDATE users SET username=?, password_hash=?, role=? WHERE id=?",
                     (username, generate_password_hash(password), role, id))
    else:
        conn.execute("UPDATE users SET username=?, role=? WHERE id=?", (username, role, id))
    conn.commit()
    conn.close()
    return redirect('/admin/users')

@app.route('/admin/user/delete/<int:id>', methods=['POST'])
@admin_required
def delete_user(id):
    conn = sqlite3.connect(DB)
    conn.execute("DELETE FROM users WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect('/admin/users')

# ------ Server status ------
@app.route('/server-status')
@login_required
def server_status():
    cpu = psutil.cpu_percent(interval=0.5)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage('/')
    load = psutil.getloadavg()
    uptime = time.time() - psutil.boot_time()
    uptime_str = str(datetime.timedelta(seconds=int(uptime)))
    return render_template_string(SERVER_STATUS_HTML, cpu=cpu, mem=mem, disk=disk, load=load, uptime_str=uptime_str, active_page='server')

# ------ Manual ops ------
@app.route('/manual-ops')
@login_required
def manual_ops():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT id, name FROM campaigns ORDER BY name')
    campaigns = c.fetchall()
    c.execute('SELECT id, name FROM landers ORDER BY name')
    landers = c.fetchall()
    c.execute('SELECT id, name FROM offers ORDER BY name')
    offers = c.fetchall()
    conn.close()
    return render_template_string(MANUAL_OPS_HTML, campaigns=campaigns, landers=landers, offers=offers, active_page='manual')

@app.route('/manual-ops/add-conversion', methods=['POST'])
@login_required
def add_conversion():
    campaign_id = request.form.get('campaign_id')
    payout = float(request.form.get('payout', 0))
    if not campaign_id: return "Кампания не выбрана", 400
    click_id = f"manual_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(4)}"
    ip = request.remote_addr
    ua = request.headers.get('User-Agent', '')
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("SELECT lander_id, offer_id FROM campaigns WHERE id=?", (campaign_id,))
    camp = c.fetchone()
    lander_id, offer_id = camp if camp else (None, None)
    c.execute('''INSERT INTO clicks (campaign_id, lander_id, offer_id, click_id, ip, user_agent, country, city)
                 VALUES (?, ?, ?, ?, ?, ?, '', '')''',
              (campaign_id, lander_id, offer_id, click_id, ip, ua))
    c.execute('''INSERT INTO leads (campaign_id, offer_id, lander_id, click_id, status, payout)
                 VALUES (?, ?, ?, ?, 'approved', ?)''',
              (campaign_id, offer_id, lander_id, click_id, payout))
    c.execute("INSERT INTO conversions (click_id, payout) VALUES (?, ?)", (click_id, payout))
    conn.commit()
    conn.close()
    return redirect('/manual-ops')

@app.route('/manual-ops/add-spent', methods=['POST'])
@login_required
def add_spent():
    campaign_id = request.form.get('campaign_id')
    amount = float(request.form.get('amount', 0))
    if campaign_id:
        conn = sqlite3.connect(DB)
        conn.execute("UPDATE campaigns SET api_spent = api_spent + ? WHERE id=?", (amount, campaign_id))
        conn.commit()
        conn.close()
    return redirect('/manual-ops')

# ------ Campaigns ------
@app.route('/campaigns')
@login_required
def campaigns():
    page = request.args.get('page', 1, type=int)
    offset = (page - 1) * PER_PAGE
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT COUNT(*) FROM campaigns')
    total = c.fetchone()[0]
    c.execute('''
        SELECT c.id, c.name,
               COALESCE(l.name,'-'), COALESCE(o.name,'-'),
               COALESCE(ts.name,'-'), COALESCE(an.name,'-'),
               c.js_challenge_enabled, c.js_challenge_level,
               COUNT(DISTINCT clicks.id) as clicks,
               COUNT(DISTINCT leads.id) as total_leads,
               SUM(CASE WHEN leads.status='approved' THEN 1 ELSE 0 END) as approved,
               COALESCE(SUM(CASE WHEN leads.status='approved' THEN leads.payout ELSE 0 END),0) as revenue,
               COALESCE(MAX(c.api_spent), COUNT(DISTINCT clicks.id)*MAX(c.cpc)) as cost
        FROM campaigns c
        LEFT JOIN landers l ON c.lander_id = l.id
        LEFT JOIN offers o ON c.offer_id = o.id
        LEFT JOIN traffic_sources ts ON c.traffic_source_id = ts.id
        LEFT JOIN affiliate_networks an ON c.affiliate_network_id = an.id
        LEFT JOIN clicks ON clicks.campaign_id = c.id
        LEFT JOIN leads ON leads.campaign_id = c.id
        GROUP BY c.id
        ORDER BY c.id DESC
        LIMIT ? OFFSET ?
    ''', (PER_PAGE, offset))
    camps = c.fetchall()
    c.execute('SELECT id, name FROM landers ORDER BY name')
    landers = c.fetchall()
    c.execute('SELECT id, name, default_lander_id FROM offers ORDER BY name')
    offers = c.fetchall()
    c.execute('SELECT id, name FROM traffic_sources ORDER BY name')
    sources = c.fetchall()
    c.execute('SELECT id, name FROM affiliate_networks ORDER BY name')
    networks = c.fetchall()
    conn.close()
    total_pages = (total + PER_PAGE - 1) // PER_PAGE
    return render_template_string(CAMPAIGNS_HTML, camps=camps, landers=landers, offers=offers,
                                  sources=sources, networks=networks, page=page, total_pages=total_pages,
                                  active_page='campaigns', DOMAIN=DOMAIN)

@app.route('/campaign/create', methods=['POST'])
@login_required
def create_campaign():
    name = request.form['name'].strip()
    lander_id = request.form.get('lander_id') or None
    offer_id = request.form.get('offer_id') or None
    src_id = request.form.get('source_id') or None
    net_id = request.form.get('network_id') or None
    js_enabled = 1 if request.form.get('js_challenge_enabled') else 0
    js_level = request.form.get('js_challenge_level', 'easy')
    conn = sqlite3.connect(DB)
    try:
        conn.execute("INSERT INTO campaigns (name,cpc,lander_id,offer_id,traffic_source_id,affiliate_network_id,js_challenge_enabled,js_challenge_level) VALUES (?,0.002,?,?,?,?,?,?)",
                     (name, lander_id, offer_id, src_id, net_id, js_enabled, js_level))
        conn.commit()
    except: pass
    conn.close()
    return redirect('/campaigns')

@app.route('/campaign/edit/<int:id>', methods=['POST'])
@login_required
def edit_campaign(id):
    name = request.form['name'].strip()
    lander_id = request.form.get('lander_id') or None
    offer_id = request.form.get('offer_id') or None
    src_id = request.form.get('source_id') or None
    net_id = request.form.get('network_id') or None
    js_enabled = 1 if request.form.get('js_challenge_enabled') else 0
    js_level = request.form.get('js_challenge_level', 'easy')
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE campaigns SET name=?, lander_id=?, offer_id=?, traffic_source_id=?, affiliate_network_id=?, js_challenge_enabled=?, js_challenge_level=? WHERE id=?",
                 (name, lander_id, offer_id, src_id, net_id, js_enabled, js_level, id))
    conn.commit()
    conn.close()
    return redirect('/campaigns')

@app.route('/campaign/delete/<int:id>', methods=['POST'])
@login_required
def delete_campaign(id):
    conn = sqlite3.connect(DB)
    conn.execute("DELETE FROM clicks WHERE campaign_id=?", (id,))
    conn.execute("DELETE FROM leads WHERE campaign_id=?", (id,))
    conn.execute("DELETE FROM campaigns WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect('/campaigns')

@app.route('/campaign/links/<int:id>')
@login_required
def campaign_links(id):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('''SELECT c.name, ts.url_template, an.postback_url_template
                 FROM campaigns c
                 LEFT JOIN traffic_sources ts ON c.traffic_source_id=ts.id
                 LEFT JOIN affiliate_networks an ON c.affiliate_network_id=an.id
                 WHERE c.id=?''', (id,))
    camp = c.fetchone()
    conn.close()
    if not camp: return "Кампания не найдена", 404
    name, tmpl, ptmpl = camp
    # формируем ссылки с доменом
    if not tmpl: tmpl = f"{DOMAIN}/click?camp={{camp}}&click_id={{click_id}}"
    else: tmpl = tmpl.replace('{host}', DOMAIN)
    if not ptmpl: ptmpl = f"{DOMAIN}/postback?click_id={{click_id}}&payout={{payout}}"
    else: ptmpl = ptmpl.replace('{host}', DOMAIN)
    click_link = tmpl.replace('{camp}', name).replace('{click_id}', '{click_id}')
    postback_link = ptmpl
    return f'<p>Клик: <code>{click_link}</code></p><p>Постбек: <code>{postback_link}</code></p>'

# ------ Rules ------
@app.route('/rules')
@login_required
def rules_list():
    campaign_id = request.args.get('campaign_id')
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    if campaign_id:
        c.execute('SELECT r.*, c.name FROM rules r JOIN campaigns c ON r.campaign_id=c.id WHERE r.campaign_id=? ORDER BY r.priority', (campaign_id,))
        rules = c.fetchall()
        c.execute('SELECT id, name FROM campaigns ORDER BY name')
        campaigns = c.fetchall()
        c.execute('SELECT id, name FROM landers ORDER BY name')
        landers = c.fetchall()
        c.execute('SELECT id, name FROM offers ORDER BY name')
        offers = c.fetchall()
        conn.close()
        return render_template_string(RULES_HTML, rules=rules, campaigns=campaigns, landers=landers, offers=offers, selected_campaign=campaign_id, active_page='rules')
    else:
        c.execute('SELECT id, name FROM campaigns ORDER BY name')
        campaigns = c.fetchall()
        conn.close()
        return render_template_string(RULES_HTML, rules=[], campaigns=campaigns, landers=[], offers=[], selected_campaign=None, active_page='rules')

@app.route('/rule/create', methods=['POST'])
@login_required
def create_rule():
    campaign_id = request.form.get('campaign_id')
    name = request.form.get('name','')
    condition_type = request.form.get('condition_type')
    operator = request.form.get('operator','equals')
    value = request.form.get('value','')
    action = request.form.get('action')
    lander_id = request.form.get('lander_id') or None
    offer_id = request.form.get('offer_id') or None
    js_challenge = 1 if request.form.get('js_challenge') else 0
    priority = int(request.form.get('priority',0))
    if not campaign_id or not condition_type: return "Не все поля заполнены", 400
    conn = sqlite3.connect(DB)
    conn.execute('''INSERT INTO rules (campaign_id,name,condition_type,operator,value,action,lander_id,offer_id,js_challenge,priority)
                    VALUES (?,?,?,?,?,?,?,?,?,?)''',
                 (campaign_id,name,condition_type,operator,value,action,lander_id,offer_id,js_challenge,priority))
    conn.commit()
    conn.close()
    return redirect(f'/rules?campaign_id={campaign_id}')

@app.route('/rule/edit/<int:id>', methods=['POST'])
@login_required
def edit_rule(id):
    campaign_id = request.form.get('campaign_id')
    name = request.form.get('name','')
    condition_type = request.form.get('condition_type')
    operator = request.form.get('operator','equals')
    value = request.form.get('value','')
    action = request.form.get('action')
    lander_id = request.form.get('lander_id') or None
    offer_id = request.form.get('offer_id') or None
    js_challenge = 1 if request.form.get('js_challenge') else 0
    priority = int(request.form.get('priority',0))
    conn = sqlite3.connect(DB)
    conn.execute('''UPDATE rules SET campaign_id=?,name=?,condition_type=?,operator=?,value=?,action=?,lander_id=?,offer_id=?,js_challenge=?,priority=? WHERE id=?''',
                 (campaign_id,name,condition_type,operator,value,action,lander_id,offer_id,js_challenge,priority,id))
    conn.commit()
    conn.close()
    return redirect(f'/rules?campaign_id={campaign_id}')

@app.route('/rule/delete/<int:id>', methods=['POST'])
@login_required
def delete_rule(id):
    conn = sqlite3.connect(DB)
    conn.execute("DELETE FROM rules WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect(request.referrer or '/rules')

# ------ Click & cloak ------
def check_rules(campaign_id, environ):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT * FROM rules WHERE campaign_id=? ORDER BY priority', (campaign_id,))
    rules = c.fetchall()
    conn.close()
    ua = environ.get('HTTP_USER_AGENT', '')
    country = ''
    device = 'desktop'
    if 'Mobi' in ua: device = 'mobile'
    elif 'Tablet' in ua: device = 'tablet'
    os = 'other'
    for kw in ['Windows','Android','iOS','Linux','Mac OS X']:
        if kw in ua: os = kw; break
    browser = 'other'
    for kw in ['Chrome','Firefox','Safari','Edge']:
        if kw in ua: browser = kw; break
    connection_type = 'unknown'
    for rule in rules:
        (id,campaign_id,name,cond_type,op,val,action,lander_id,offer_id,js_challenge,priority) = rule
        if cond_type == 'country':
            if op=='equals' and country!=val: continue
            if op=='not_equals' and country==val: continue
        elif cond_type == 'device':
            if op=='equals' and device!=val: continue
            if op=='not_equals' and device==val: continue
        elif cond_type == 'os':
            if op=='equals' and os!=val: continue
            if op=='not_equals' and os==val: continue
        elif cond_type == 'browser':
            if op=='equals' and browser!=val: continue
            if op=='not_equals' and browser==val: continue
        elif cond_type == 'connection_type':
            if op=='equals' and connection_type!=val: continue
            if op=='not_equals' and connection_type==val: continue
        elif cond_type == 'bot_keywords':
            keywords = [k.strip().lower() for k in val.split(',')]
            ua_lower = ua.lower()
            if op=='equals' and not any(k in ua_lower for k in keywords): continue
            if op=='not_equals' and any(k in ua_lower for k in keywords): continue
        return (action, lander_id, offer_id, js_challenge)
    return None

@app.route('/click')
def click():
    campaign_name = request.args.get('camp','')
    click_id = secrets.token_hex(8)
    ip = request.remote_addr
    ua = request.headers.get('User-Agent','')
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("SELECT id, lander_id, offer_id, js_challenge_enabled, js_challenge_level FROM campaigns WHERE name=?", (campaign_name,))
    camp = c.fetchone()
    if not camp:
        conn.close()
        return f"Кампания '{campaign_name}' не найдена.", 404
    campaign_id, def_lander_id, def_offer_id, js_enabled, js_level = camp
    environ = {'REMOTE_ADDR': ip, 'HTTP_USER_AGENT': ua}
    rule_result = check_rules(campaign_id, environ)
    if rule_result:
        action, lander_id, offer_id, rule_js = rule_result
        if action == 'block':
            conn.close()
            return "Blocked", 403
        final_lander = lander_id if lander_id else def_lander_id
        final_offer = offer_id if offer_id else def_offer_id
        need_js = js_enabled or rule_js
    else:
        final_lander = def_lander_id
        final_offer = def_offer_id
        need_js = js_enabled

    # Записываем клик
    c.execute('''INSERT INTO clicks (campaign_id, lander_id, offer_id, click_id, ip, user_agent, country, city)
                 VALUES (?, ?, ?, ?, ?, ?, '', '')''',
              (campaign_id, final_lander, final_offer, click_id, ip, ua))
    conn.commit()

    lander_url = ''
    if final_lander:
        c.execute("SELECT type, url, file_path FROM landers WHERE id=?", (final_lander,))
        lander = c.fetchone()
        if lander:
            if lander[0] == 'file' and lander[2]:
                lander_url = f"http://{request.host}/lander/{final_lander}/index.html"
            else:
                lander_url = lander[1]
    conn.close()

    if not lander_url:
        lander_url = "https://example.com"

    if need_js:
        complexity = {'super_easy': 10000, 'easy': 50000, 'medium': 200000}.get(js_level, 50000)
        a = secrets.randbelow(complexity)
        b = secrets.randbelow(complexity)
        challenge = f"{a}+{b}"
        expected = str(a + b)
        return render_template_string(CHALLENGE_HTML, click_id=click_id, lander_url=lander_url,
                                      challenge=challenge, expected=expected)
    else:
        return redirect(f"{lander_url}?click_id={click_id}", 302)

@app.route('/verify-challenge', methods=['POST'])
def verify_challenge():
    click_id = request.form.get('click_id')
    lander_url = request.form.get('lander_url')
    answer = request.form.get('answer')
    expected = request.form.get('expected')
    if answer == expected:
        return redirect(f"{lander_url}?click_id={click_id}", 302)
    return "Challenge failed", 403

@app.route('/postback')
def postback():
    click_id = request.args.get('click_id','')
    payout = float(request.args.get('payout', 0))
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("UPDATE leads SET status='approved', payout=? WHERE click_id=? AND status='pending'", (payout, click_id))
    if c.rowcount == 0:
        c.execute('''INSERT INTO leads (campaign_id, offer_id, lander_id, click_id, status, payout)
                     VALUES (NULL, NULL, NULL, ?, 'approved', ?)''', (click_id, payout))
    c.execute("INSERT INTO conversions (click_id, payout) VALUES (?, ?)", (click_id, payout))
    conn.commit()
    conn.close()
    return "OK", 200

@app.route('/offer/<int:offer_id>/default-lander')
def get_default_lander(offer_id):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("SELECT default_lander_id FROM offers WHERE id=?", (offer_id,))
    row = c.fetchone()
    conn.close()
    return jsonify({'lander_id': row[0] if row and row[0] else None})

# ------ Clicklog ------
@app.route('/clicklog')
@login_required
def clicklog():
    page = request.args.get('page',1,type=int)
    offset = (page-1)*PER_PAGE
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT COUNT(*) FROM clicks')
    total = c.fetchone()[0]
    c.execute('''SELECT c.name, COALESCE(l.name,'-'), COALESCE(o.name,'-'),
                        cl.click_id, cl.ip, cl.user_agent, cl.country, cl.city,
                        cl.timestamp, conv.payout, conv.timestamp
                 FROM clicks cl
                 JOIN campaigns c ON cl.campaign_id=c.id
                 LEFT JOIN landers l ON cl.lander_id=l.id
                 LEFT JOIN offers o ON cl.offer_id=o.id
                 LEFT JOIN conversions conv ON cl.click_id=conv.click_id
                 ORDER BY cl.timestamp DESC LIMIT ? OFFSET ?''',(PER_PAGE,offset))
    rows = c.fetchall()
    conn.close()
    total_pages = (total + PER_PAGE - 1)//PER_PAGE
    return render_template_string(CLICKLOG_HTML, rows=rows, page=page, total_pages=total_pages, active_page='clicklog')

@app.route('/lander/<int:lander_id>/<path:filename>')
def serve_lander(lander_id,filename):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("SELECT file_path FROM landers WHERE id=? AND type='file'",(lander_id,))
    row = c.fetchone()
    conn.close()
    if row:
        folder = os.path.join(UPLOAD_FOLDER,str(lander_id))
        return send_from_directory(folder,filename)
    return "Not found",404

# ------ Landers ------
@app.route('/landers')
@login_required
def landers():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT id,name,group_id,url,language,type,index_file FROM landers ORDER BY name')
    landers_list = c.fetchall()
    c.execute('SELECT id,name FROM groups ORDER BY name')
    groups_list = c.fetchall()
    c.execute('''SELECT c.lander_id,
                        COUNT(clicks.id) as clicks, COUNT(leads.id) as total_leads,
                        SUM(CASE WHEN leads.status='approved' THEN 1 ELSE 0 END) as approved,
                        COALESCE(SUM(CASE WHEN leads.status='approved' THEN leads.payout ELSE 0 END),0) as revenue,
                        COALESCE(SUM(c.api_spent), COUNT(clicks.id)*MAX(c.cpc)) as cost
                 FROM campaigns c JOIN clicks ON clicks.campaign_id=c.id
                 LEFT JOIN leads ON leads.campaign_id=c.id
                 WHERE c.lander_id IS NOT NULL GROUP BY c.lander_id''')
    stats_raw = c.fetchall()
    stats = {row[0]: {'clicks':row[1],'leads':row[2],'approved':row[3],'revenue':row[4] or 0.0,'cost':row[5] or 0.0} for row in stats_raw}
    conn.close()
    return render_template_string(LANDERS_HTML, landers=landers_list, groups=groups_list, stats=stats, active_page='landers')

@app.route('/lander/create', methods=['POST'])
@login_required
def create_lander():
    name = request.form['name'].strip()
    group_id = request.form.get('group_id') or None
    url = request.form.get('url','').strip()
    language = request.form.get('language','').strip()
    ltype = request.form.get('type','url')
    index_file = request.form.get('index_file','index.html').strip() or 'index.html'
    if ltype == 'file':
        uploaded = request.files.get('file')
        if not uploaded or not uploaded.filename: return "Файл не выбран", 400
        tmp_zip = os.path.join(UPLOAD_FOLDER, f'tmp_{secrets.token_hex(4)}.zip')
        uploaded.save(tmp_zip)
        try:
            import zipfile
            if not zipfile.is_zipfile(tmp_zip):
                os.remove(tmp_zip)
                return "Файл не является ZIP-архивом", 400
            conn = sqlite3.connect(DB)
            c = conn.cursor()
            c.execute("INSERT INTO landers (name,group_id,type,file_path,index_file) VALUES (?,?,'file','',?)",
                      (name, group_id, index_file))
            lander_id = c.lastrowid
            dest = os.path.join(UPLOAD_FOLDER, str(lander_id))
            os.makedirs(dest, exist_ok=True)
            with zipfile.ZipFile(tmp_zip, 'r') as z: z.extractall(dest)
            c.execute("UPDATE landers SET file_path=? WHERE id=?", (dest, lander_id))
            conn.commit()
            conn.close()
            os.remove(tmp_zip)
            return redirect('/landers')
        except Exception as e:
            if os.path.exists(tmp_zip): os.remove(tmp_zip)
            return f"Ошибка при распаковке: {str(e)}", 500
    conn = sqlite3.connect(DB)
    try:
        conn.execute("INSERT INTO landers (name,group_id,url,language,type,index_file) VALUES (?,?,?,?,?,?)",
                     (name, group_id, url, language, ltype, index_file))
        conn.commit()
    except: pass
    conn.close()
    return redirect('/landers')

@app.route('/lander/edit/<int:id>', methods=['POST'])
@login_required
def edit_lander(id):
    name = request.form['name'].strip()
    group_id = request.form.get('group_id') or None
    url = request.form.get('url','').strip()
    language = request.form.get('language','').strip()
    index_file = request.form.get('index_file','index.html').strip() or 'index.html'
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE landers SET name=?, group_id=?, url=?, language=?, index_file=? WHERE id=?",
                 (name, group_id, url, language, index_file, id))
    conn.commit()
    conn.close()
    return redirect('/landers')

@app.route('/lander/delete/<int:id>', methods=['POST'])
@login_required
def delete_lander(id):
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE campaigns SET lander_id=NULL WHERE lander_id=?", (id,))
    conn.execute("DELETE FROM landers WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect('/landers')

# ------ Offers ------
@app.route('/offers')
@login_required
def offers():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT id,name,group_id,affiliate_network_id,url,payout,country,cap_enabled,cap_clicks,cap_conversions,cap_reset_period_hours,cap_reset_time_utc3,reserve_offer_id,default_lander_id FROM offers ORDER BY name')
    offers_list = c.fetchall()
    c.execute('SELECT id,name FROM groups ORDER BY name')
    groups_list = c.fetchall()
    c.execute('SELECT id,name FROM affiliate_networks ORDER BY name')
    networks = c.fetchall()
    c.execute('SELECT id,name FROM landers ORDER BY name')
    landers = c.fetchall()
    c.execute('''SELECT c.offer_id,
                        COUNT(clicks.id) as clicks, COUNT(leads.id) as total_leads,
                        SUM(CASE WHEN leads.status='approved' THEN 1 ELSE 0 END) as approved,
                        COALESCE(SUM(CASE WHEN leads.status='approved' THEN leads.payout ELSE 0 END),0) as revenue,
                        COALESCE(SUM(c.api_spent), COUNT(clicks.id)*MAX(c.cpc)) as cost
                 FROM campaigns c JOIN clicks ON clicks.campaign_id=c.id
                 LEFT JOIN leads ON leads.campaign_id=c.id
                 WHERE c.offer_id IS NOT NULL GROUP BY c.offer_id''')
    stats_raw = c.fetchall()
    stats = {row[0]: {'clicks':row[1],'leads':row[2],'approved':row[3],'revenue':row[4] or 0.0,'cost':row[5] or 0.0} for row in stats_raw}
    conn.close()
    return render_template_string(OFFERS_HTML, offers=offers_list, groups=groups_list, networks=networks, landers=landers, stats=stats, active_page='offers')

@app.route('/offer/create', methods=['POST'])
@login_required
def create_offer():
    data = (request.form['name'].strip(), request.form.get('group_id') or None,
            request.form.get('network_id') or None, request.form.get('url','').strip(),
            float(request.form.get('payout',0)), request.form.get('country','').strip(),
            1 if request.form.get('cap_enabled') else 0, int(request.form.get('cap_clicks',0)),
            int(request.form.get('cap_conversions',0)), int(request.form.get('cap_reset_period_hours',0)),
            request.form.get('cap_reset_time_utc3','').strip(), request.form.get('reserve_offer_id') or None,
            request.form.get('default_lander_id') or None)
    conn = sqlite3.connect(DB)
    try:
        conn.execute('''INSERT INTO offers (name,group_id,affiliate_network_id,url,payout,country,cap_enabled,cap_clicks,cap_conversions,cap_reset_period_hours,cap_reset_time_utc3,reserve_offer_id,default_lander_id)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''', data)
        conn.commit()
    except: pass
    conn.close()
    return redirect('/offers')

@app.route('/offer/edit/<int:id>', methods=['POST'])
@login_required
def edit_offer(id):
    data = (request.form['name'].strip(), request.form.get('group_id') or None,
            request.form.get('network_id') or None, request.form.get('url','').strip(),
            float(request.form.get('payout',0)), request.form.get('country','').strip(),
            1 if request.form.get('cap_enabled') else 0, int(request.form.get('cap_clicks',0)),
            int(request.form.get('cap_conversions',0)), int(request.form.get('cap_reset_period_hours',0)),
            request.form.get('cap_reset_time_utc3','').strip(), request.form.get('reserve_offer_id') or None,
            request.form.get('default_lander_id') or None, id)
    conn = sqlite3.connect(DB)
    conn.execute('''UPDATE offers SET name=?,group_id=?,affiliate_network_id=?,url=?,payout=?,country=?,cap_enabled=?,cap_clicks=?,cap_conversions=?,cap_reset_period_hours=?,cap_reset_time_utc3=?,reserve_offer_id=?,default_lander_id=? WHERE id=?''', data)
    conn.commit()
    conn.close()
    return redirect('/offers')

@app.route('/offer/delete/<int:id>', methods=['POST'])
@login_required
def delete_offer(id):
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE campaigns SET offer_id=NULL WHERE offer_id=?", (id,))
    conn.execute("DELETE FROM offers WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect('/offers')

# ------ Traffic sources ------
@app.route('/traffic-sources')
@login_required
def traffic_sources():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT id,name,type,url_template,postback_url_template,api_key FROM traffic_sources ORDER BY name')
    sources = c.fetchall()
    c.execute('''SELECT c.traffic_source_id, COUNT(clicks.id) as clicks, COUNT(leads.id) as total_leads,
                        SUM(CASE WHEN leads.status='approved' THEN 1 ELSE 0 END) as approved,
                        COALESCE(SUM(CASE WHEN leads.status='approved' THEN leads.payout ELSE 0 END),0) as revenue,
                        COALESCE(MAX(c.api_spent), COUNT(clicks.id)*MAX(c.cpc)) as cost
                 FROM campaigns c LEFT JOIN clicks ON clicks.campaign_id=c.id LEFT JOIN leads ON leads.campaign_id=c.id GROUP BY c.id''')
    camp_stats = c.fetchall()
    conn.close()
    src_stats = {s[0]: {'clicks':0,'leads':0,'approved':0,'revenue':0.0,'cost':0.0} for s in sources}
    for row in camp_stats:
        sid = row[0]
        if sid and sid in src_stats:
            src_stats[sid]['clicks'] += row[1] or 0
            src_stats[sid]['leads'] += row[2] or 0
            src_stats[sid]['approved'] += row[3] or 0
            src_stats[sid]['revenue'] += row[4] or 0.0
            src_stats[sid]['cost'] += row[5] or 0.0
    return render_template_string(SOURCES_HTML, sources=sources, stats=src_stats, active_page='sources')

@app.route('/traffic-source/create', methods=['POST'])
@login_required
def create_traffic_source():
    conn = sqlite3.connect(DB)
    try:
        conn.execute("INSERT INTO traffic_sources (name,type,url_template,postback_url_template,api_key) VALUES (?,?,?,?,?)",
                     (request.form['name'].strip(), request.form.get('type','postback'),
                      request.form.get('url_template','').strip(), request.form.get('postback_url_template','').strip(),
                      request.form.get('api_key','').strip()))
        conn.commit()
    except: pass
    conn.close()
    return redirect('/traffic-sources')

@app.route('/traffic-source/edit/<int:id>', methods=['POST'])
@login_required
def edit_traffic_source(id):
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE traffic_sources SET name=?,type=?,url_template=?,postback_url_template=?,api_key=? WHERE id=?",
                 (request.form['name'].strip(), request.form.get('type','postback'),
                  request.form.get('url_template','').strip(), request.form.get('postback_url_template','').strip(),
                  request.form.get('api_key','').strip(), id))
    conn.commit()
    conn.close()
    return redirect('/traffic-sources')

@app.route('/traffic-source/delete/<int:id>', methods=['POST'])
@login_required
def delete_traffic_source(id):
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE campaigns SET traffic_source_id = NULL WHERE traffic_source_id=?", (id,))
    conn.execute("DELETE FROM traffic_sources WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect('/traffic-sources')

# ------ Affiliate networks ------
@app.route('/affiliate-networks')
@login_required
def affiliate_networks():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT id,name,url_template,postback_url_template FROM affiliate_networks ORDER BY name')
    networks = c.fetchall()
    c.execute('''SELECT c.affiliate_network_id, COUNT(clicks.id) as clicks, COUNT(leads.id) as total_leads,
                        SUM(CASE WHEN leads.status='approved' THEN 1 ELSE 0 END) as approved,
                        COALESCE(SUM(CASE WHEN leads.status='approved' THEN leads.payout ELSE 0 END),0) as revenue,
                        COALESCE(MAX(c.api_spent), COUNT(clicks.id)*MAX(c.cpc)) as cost
                 FROM campaigns c LEFT JOIN clicks ON clicks.campaign_id=c.id LEFT JOIN leads ON leads.campaign_id=c.id GROUP BY c.id''')
    camp_stats = c.fetchall()
    conn.close()
    net_stats = {n[0]: {'clicks':0,'leads':0,'approved':0,'revenue':0.0,'cost':0.0} for n in networks}
    for row in camp_stats:
        nid = row[0]
        if nid and nid in net_stats:
            net_stats[nid]['clicks'] += row[1] or 0
            net_stats[nid]['leads'] += row[2] or 0
            net_stats[nid]['approved'] += row[3] or 0
            net_stats[nid]['revenue'] += row[4] or 0.0
            net_stats[nid]['cost'] += row[5] or 0.0
    templates = {}
    if os.path.exists(TEMPLATES_FILE):
        with open(TEMPLATES_FILE,'r') as f:
            try: templates = json.load(f)
            except: pass
    return render_template_string(AFFILIATE_HTML, networks=networks, stats=net_stats, templates=templates, active_page='affiliate')

@app.route('/affiliate-network/create', methods=['POST'])
@login_required
def create_affiliate_network():
    conn = sqlite3.connect(DB)
    try:
        conn.execute("INSERT INTO affiliate_networks (name,url_template,postback_url_template) VALUES (?,?,?)",
                     (request.form['name'].strip(), request.form.get('url_template','').strip(),
                      request.form.get('postback_url_template','').strip()))
        conn.commit()
    except: pass
    conn.close()
    return redirect('/affiliate-networks')

@app.route('/affiliate-network/edit/<int:id>', methods=['POST'])
@login_required
def edit_affiliate_network(id):
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE affiliate_networks SET name=?,url_template=?,postback_url_template=? WHERE id=?",
                 (request.form['name'].strip(), request.form.get('url_template','').strip(),
                  request.form.get('postback_url_template','').strip(), id))
    conn.commit()
    conn.close()
    return redirect('/affiliate-networks')

@app.route('/affiliate-network/delete/<int:id>', methods=['POST'])
@login_required
def delete_affiliate_network(id):
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE campaigns SET affiliate_network_id = NULL WHERE affiliate_network_id=?", (id,))
    conn.execute("DELETE FROM affiliate_networks WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect('/affiliate-networks')

# ------ Groups ------
@app.route('/groups')
@login_required
def groups():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT id,name FROM groups ORDER BY name')
    groups_list = c.fetchall()
    conn.close()
    return render_template_string(GROUPS_HTML, groups=groups_list, active_page='groups')

@app.route('/group/create', methods=['POST'])
@login_required
def create_group():
    conn = sqlite3.connect(DB)
    try: conn.execute("INSERT INTO groups (name) VALUES (?)", (request.form['name'].strip(),)); conn.commit()
    except: pass
    conn.close()
    return redirect('/groups')

@app.route('/group/edit/<int:id>', methods=['POST'])
@login_required
def edit_group(id):
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE groups SET name=? WHERE id=?", (request.form['name'].strip(), id))
    conn.commit()
    conn.close()
    return redirect('/groups')

@app.route('/group/delete/<int:id>', methods=['POST'])
@login_required
def delete_group(id):
    conn = sqlite3.connect(DB)
    conn.execute("UPDATE landers SET group_id=NULL WHERE group_id=?", (id,))
    conn.execute("UPDATE offers SET group_id=NULL WHERE group_id=?", (id,))
    conn.execute("DELETE FROM groups WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect('/groups')

# ------------------------------------------------------------
HEADER = '''
<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Мародёр Трекер</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
  <link rel="icon" type="image/png" href="data:image/png;base64,''' + LOGO_BASE64 + '''">
  <style>
    body {
      background-color: #1a1a2e;
      color: #e0e0e0;
      font-size: 0.9rem;
    }
    .navbar {
      background: linear-gradient(135deg, #0f3460 0%, #16213e 100%);
      border-bottom: 2px solid #e2a03f;
      box-shadow: 0 2px 10px rgba(0,0,0,0.5);
      padding: 0.2rem 1rem;
    }
    .navbar-brand {
      font-family: 'Georgia', serif;
      font-size: 1.3rem;
      font-weight: bold;
      color: #e2a03f !important;
      text-shadow: 2px 2px 4px #000000;
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 0;
      white-space: nowrap;
    }
    .navbar-brand img {
      height: 32px;
      width: 32px;
      border-radius: 50%;
      border: 2px solid #e2a03f;
      box-shadow: 0 0 6px #e2a03f;
    }
    /* ГЛАВНОЕ: разрешаем меню переноситься на новую строку */
    .navbar-nav {
      flex-wrap: wrap;
    }
    .navbar-nav .nav-link {
      color: #c0c0c0 !important;
      font-weight: 500;
      font-size: 0.8rem;
      padding: 4px 6px !important;
      margin: 2px;
      border-radius: 4px;
      transition: all 0.2s;
      white-space: nowrap;
    }
    .navbar-nav .nav-link:hover {
      color: #fff !important;
      background-color: rgba(226, 160, 63, 0.2);
    }
    .navbar-text {
      font-size: 0.8rem;
      margin-right: 0.5rem !important;
      white-space: nowrap;
    }
    .btn-outline-light {
      border-color: #e2a03f;
      color: #e2a03f;
      font-size: 0.8rem;
      padding: 2px 8px;
      transition: 0.2s;
      white-space: nowrap;
    }
    .btn-outline-light:hover {
      background-color: #e2a03f;
      color: #000;
    }
    .container-fluid {
      padding-top: 10px;
    }
    /* таблицы */
    .table {
      background-color: #16213e;
      color: #e0e0e0;
      border-radius: 8px;
      overflow: hidden;
      box-shadow: 0 4px 10px rgba(0,0,0,0.4);
      font-size: 0.85rem;
    }
    .table thead {
      background-color: #0f3460;
    }
    .table th {
      color: #e2a03f;
      font-weight: bold;
      border-bottom: 1px solid #e2a03f;
    }
    .table td, .table th {
      border-color: #2a2a4a;
      padding: 0.4rem;
    }
    .table-hover tbody tr:hover {
      background-color: rgba(226, 160, 63, 0.08);
    }
    .btn {
      font-size: 0.8rem;
      padding: 3px 8px;
      border-radius: 4px;
    }
    .btn-sm {
      font-size: 0.7rem;
      padding: 2px 6px;
    }
  </style>
</head>
<body>
<nav class="navbar navbar-expand-lg navbar-dark">
  <div class="container-fluid">
    <a class="navbar-brand" href="/campaigns">
      <img src="data:image/png;base64,''' + LOGO_BASE64 + '''" alt="Jolly Roger">
      Мародёр
    </a>
    <!-- кнопка бургера появляется на мобильных, но на десктопе меню всегда видно -->
    <button class="navbar-toggler" type="button" data-bs-toggle="collapse" data-bs-target="#navbarNav">
      <span class="navbar-toggler-icon"></span>
    </button>
    <div class="collapse navbar-collapse" id="navbarNav">
      <ul class="navbar-nav me-auto">
        <li class="nav-item"><a class="nav-link" href="/campaigns">Кампании</a></li>
        <li class="nav-item"><a class="nav-link" href="/clicklog">Клик-лог</a></li>
        <li class="nav-item"><a class="nav-link" href="/traffic-sources">Источники</a></li>
        <li class="nav-item"><a class="nav-link" href="/affiliate-networks">Партнёрки</a></li>
        <li class="nav-item"><a class="nav-link" href="/landers">Лендинги</a></li>
        <li class="nav-item"><a class="nav-link" href="/offers">Офферы</a></li>
        <li class="nav-item"><a class="nav-link" href="/groups">Группы</a></li>
        <li class="nav-item"><a class="nav-link" href="/manual-ops">Ручные</a></li>
        <li class="nav-item"><a class="nav-link" href="/server-status">Сервер</a></li>
        <li class="nav-item"><a class="nav-link" href="/rules">Правила</a></li>
        {% if session.role == 'admin' %}
        <li class="nav-item"><a class="nav-link" href="/admin/users">Пользователи</a></li>
        {% endif %}
      </ul>
      <span class="navbar-text me-3">
        {{ session.username }} ({{ session.role }})
      </span>
      <a class="btn btn-outline-light btn-sm" href="/login">Выход</a>
    </div>
  </div>
</nav>
<div class="container-fluid">
'''
FOOTER = '''</div><hr><div id="tg-banner" class="text-center mb-3"><small>
  <img src="data:image/png;base64,''' + FAVICON_BASE64 + '''" style="height:16px; vertical-align:middle; margin-right:4px;">
  🔥 Подпишись на Telegram-канал разработчика: <a href="https://t.me/moraderweb" target="_blank" style="color: #ff4444; font-weight: bold;">@moraderweb</a> — там анонсы, обновления и полезные плюшки для арбитража.
  <button onclick="document.getElementById('tg-banner').style.display='none'" style="background:none;border:none;color:#aaa;cursor:pointer;font-size:1.2em;">&times;</button>
</small></div><script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js"></script></body></html>'''

SETTINGS_HTML = HEADER + '''
<h4>Настройки</h4>
<form method="post" class="row g-3">
  <div class="col-md-6">
    <label>Домен трекера</label>
    <input class="form-control" name="domain" value="{{ domain }}" placeholder="example.com">
    <small class="text-muted">с https:// После сохранения все ссылки будут использовать этот домен.</small>
  </div>
  <div class="col-12">
    <button class="btn btn-primary">Сохранить</button>
  </div>
</form>
''' + FOOTER

USERS_HTML = HEADER + '''
<h4>Пользователи <button class="btn btn-primary btn-sm float-end" data-bs-toggle="modal" data-bs-target="#createUserModal">Создать</button></h4>
<table class="table table-striped table-hover"><thead><tr><th>ID</th><th>Логин</th><th>Роль</th><th></th></tr></thead><tbody>
{% for u in users %}<tr><td>{{u[0]}}</td><td>{{u[1]}}</td><td>{{u[2]}}</td><td>
<button class="btn btn-sm btn-warning" data-bs-toggle="modal" data-bs-target="#editUserModal{{u[0]}}">✎</button>
<form method="post" action="/admin/user/delete/{{u[0]}}" style="display:inline"><button class="btn btn-sm btn-danger">🗑</button></form>
</td></tr>{% endfor %}</tbody></table>

{% for u in users %}
<div class="modal fade" id="editUserModal{{u[0]}}" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/admin/user/edit/{{u[0]}}"><div class="modal-header"><h5>Редактировать пользователя</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body">
<label>Логин</label><input class="form-control" name="username" value="{{u[1]}}" required>
<label>Новый пароль</label><input class="form-control" name="password" type="password" placeholder="Оставьте пустым">
<label>Роль</label><select class="form-select" name="role"><option value="admin" {{'selected' if u[2]=='admin'}}>Админ</option><option value="manager" {{'selected' if u[2]=='manager'}}>Менеджер</option><option value="guest" {{'selected' if u[2]=='guest'}}>Гость</option></select>
</div><div class="modal-footer"><button class="btn btn-primary">Сохранить</button></div></form></div></div>
{% endfor %}

<div class="modal fade" id="createUserModal" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/admin/user/create"><div class="modal-header"><h5>Новый пользователь</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body">
<label>Логин</label><input class="form-control" name="username" required><label>Пароль</label><input class="form-control" name="password" type="password" required>
<label>Роль</label><select class="form-select" name="role"><option value="admin">Админ</option><option value="manager">Менеджер</option><option value="guest">Гость</option></select>
</div><div class="modal-footer"><button class="btn btn-primary">Создать</button></div></form></div></div>''' + FOOTER

SERVER_STATUS_HTML = HEADER + '''
<h4>Состояние сервера</h4>
<table class="table table-striped"><tbody>
<tr><td>CPU</td><td>{{ cpu }}%</td></tr>
<tr><td>RAM</td><td>{{ mem.used // 1024**2 }} MB / {{ mem.total // 1024**2 }} MB ({{ mem.percent }}%)</td></tr>
<tr><td>Диск</td><td>{{ disk.used // 1024**3 }} GB / {{ disk.total // 1024**3 }} GB ({{ disk.percent }}%)</td></tr>
<tr><td>Нагрузка</td><td>{{ "%.2f %.2f %.2f"|format(load[0], load[1], load[2]) }}</td></tr>
<tr><td>Аптайм</td><td>{{ uptime_str }}</td></tr>
</tbody></table><meta http-equiv="refresh" content="2">''' + FOOTER

MANUAL_OPS_HTML = HEADER + '''<h4>Ручные операции</h4><div class="row"><div class="col-md-6">
<h5>Добавить конверсию</h5><form method="post" action="/manual-ops/add-conversion">
<label>Кампания</label><select class="form-select" name="campaign_id" required><option value="">--</option>{% for c in campaigns %}<option value="{{c[0]}}">{{c[1]}}</option>{% endfor %}</select>
<label>Выплата $</label><input class="form-control" name="payout" value="0" step="0.01" required>
<button class="btn btn-success mt-2">Добавить</button></form></div><div class="col-md-6">
<h5>Добавить расход</h5><form method="post" action="/manual-ops/add-spent">
<label>Кампания</label><select class="form-select" name="campaign_id" required><option value="">--</option>{% for c in campaigns %}<option value="{{c[0]}}">{{c[1]}}</option>{% endfor %}</select>
<label>Сумма $</label><input class="form-control" name="amount" value="0" step="0.01" required>
<button class="btn btn-warning mt-2">Добавить</button></form></div></div>''' + FOOTER

CAMPAIGNS_HTML = HEADER + '''<h4>Кампании <button class="btn btn-primary btn-sm float-end" data-bs-toggle="modal" data-bs-target="#createModal">Создать</button></h4>
<table class="table table-striped table-hover"><thead><tr><th>ID</th><th>Название</th><th>Лендинг</th><th>Оффер</th><th>Клики</th><th>Лиды</th><th>Аппрув</th><th>Доход</th><th>Расход</th><th>ROI</th><th>Источник</th><th>Сеть</th><th></th></tr></thead><tbody>
{% for c in camps %}{% set clicks = c[8] %}{% set leads = c[9] %}{% set approved = c[10] %}{% set revenue = c[11] %}{% set cost = c[12] %}
<tr><td>{{c[0]}}</td><td>{{c[1]}}</td><td>{{c[2]}}</td><td>{{c[3]}}</td><td>{{clicks}}</td><td>{{leads}}</td><td>{{ "%.1f"|format((approved/leads*100) if leads>0 else 0) }}%</td><td>${{"%.2f"|format(revenue)}}</td><td>${{"%.4f"|format(cost)}}</td><td>{{"%.1f"|format(((revenue-cost)/cost*100) if cost>0 else 0)}}%</td><td>{{c[4]}}</td><td>{{c[5]}}</td>
<td>
  <button class="btn btn-sm btn-warning" data-bs-toggle="modal" data-bs-target="#editModal{{c[0]}}">✎</button>
  <form method="post" action="/campaign/delete/{{c[0]}}" style="display:inline"><button class="btn btn-sm btn-danger">🗑</button></form>
  <button class="btn btn-sm btn-info" onclick="loadLinks({{c[0]}})">🔗</button>
</td></tr>
{% endfor %}</tbody></table>
<nav><ul class="pagination">{% for p in range(1,total_pages+1) %}<li class="page-item {{'active' if p==page}}"><a class="page-link" href="?page={{p}}">{{p}}</a></li>{% endfor %}</ul></nav>

{% for c in camps %}
<div class="modal fade" id="editModal{{c[0]}}" tabindex="-1">
  <div class="modal-dialog">
    <form class="modal-content" method="post" action="/campaign/edit/{{c[0]}}">
      <div class="modal-header"><h5>Редактировать кампанию</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div>
      <div class="modal-body">
        <label>Название</label><input class="form-control" name="name" value="{{c[1]}}" required>
        <label>Лендинг</label>
        <select class="form-select" name="lander_id" id="edit_lander{{c[0]}}">
          <option value="">-- Без лендинга --</option>
          {% for l in landers %}<option value="{{l[0]}}" {{ 'selected' if c[2]==l[1] else '' }}>{{l[1]}}</option>{% endfor %}
        </select>
        <label>Оффер</label>
        <select class="form-select" name="offer_id" onchange="autoFillLander('edit_lander{{c[0]}}', this.value)">
          <option value="">-- Без оффера --</option>
          {% for o in offers %}<option value="{{o[0]}}" {{ 'selected' if c[3]==o[1] else '' }}>{{o[1]}}</option>{% endfor %}
        </select>
        <label>Источник трафика</label>
        <select class="form-select" name="source_id">
          <option value="">-- Без источника --</option>
          {% for s in sources %}<option value="{{s[0]}}" {{ 'selected' if c[4]==s[1] else '' }}>{{s[1]}}</option>{% endfor %}
        </select>
        <label>Партнёрская сеть</label>
        <select class="form-select" name="network_id">
          <option value="">-- Без сети --</option>
          {% for n in networks %}<option value="{{n[0]}}" {{ 'selected' if c[5]==n[1] else '' }}>{{n[1]}}</option>{% endfor %}
        </select>
        <div class="form-check mt-2">
          <input class="form-check-input" type="checkbox" name="js_challenge_enabled" {{ 'checked' if c[6] else '' }}>
          <label class="form-check-label">JS-челлендж</label>
        </div>
        <label>Уровень челленджа</label>
        <select class="form-select" name="js_challenge_level">
          <option value="super_easy" {{ 'selected' if c[7]=='super_easy' else '' }}>Супер простой</option>
          <option value="easy" {{ 'selected' if c[7]=='easy' else '' }}>Простой</option>
          <option value="medium" {{ 'selected' if c[7]=='medium' else '' }}>Средний</option>
        </select>
      </div>
      <div class="modal-footer"><button class="btn btn-primary">Сохранить</button></div>
    </form>
  </div>
</div>
{% endfor %}

<div class="modal fade" id="createModal" tabindex="-1">
  <div class="modal-dialog">
    <form class="modal-content" method="post" action="/campaign/create">
      <div class="modal-header"><h5>Новая кампания</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div>
      <div class="modal-body">
        <label>Название</label><input class="form-control" name="name" required>
        <label>Лендинг</label>
        <select class="form-select" name="lander_id" id="create_lander">
          <option value="">-- Без лендинга --</option>
          {% for l in landers %}<option value="{{l[0]}}">{{l[1]}}</option>{% endfor %}
        </select>
        <label>Оффер</label>
        <select class="form-select" name="offer_id" onchange="autoFillLander('create_lander', this.value)">
          <option value="">-- Без оффера --</option>
          {% for o in offers %}<option value="{{o[0]}}">{{o[1]}}</option>{% endfor %}
        </select>
        <label>Источник трафика</label>
        <select class="form-select" name="source_id">
          <option value="">-- Без источника --</option>
          {% for s in sources %}<option value="{{s[0]}}">{{s[1]}}</option>{% endfor %}
        </select>
        <label>Партнёрская сеть</label>
        <select class="form-select" name="network_id">
          <option value="">-- Без сети --</option>
          {% for n in networks %}<option value="{{n[0]}}">{{n[1]}}</option>{% endfor %}
        </select>
        <div class="form-check mt-2">
          <input class="form-check-input" type="checkbox" name="js_challenge_enabled">
          <label class="form-check-label">JS-челлендж</label>
        </div>
        <label>Уровень челленджа</label>
        <select class="form-select" name="js_challenge_level">
          <option value="super_easy">Супер простой</option>
          <option value="easy" selected>Простой</option>
          <option value="medium">Средний</option>
        </select>
      </div>
      <div class="modal-footer"><button class="btn btn-primary">Создать</button></div>
    </form>
  </div>
</div>

<div class="modal fade" id="linksModal" tabindex="-1">
  <div class="modal-dialog">
    <div class="modal-content">
      <div class="modal-header"><h5>Ссылки для залива</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div>
      <div class="modal-body" id="linksContent">загрузка...</div>
    </div>
  </div>
</div>

<script>
async function loadLinks(id) {
  const resp = await fetch('/campaign/links/' + id);
  const html = await resp.text();
  document.getElementById('linksContent').innerHTML = html;
  new bootstrap.Modal(document.getElementById('linksModal')).show();
}
function autoFillLander(selectId, offerId) {
  if (!offerId) return;
  fetch('/offer/' + offerId + '/default-lander')
    .then(r => r.json())
    .then(data => {
      if (data.lander_id) {
        document.getElementById(selectId).value = data.lander_id;
      }
    });
}
</script>
''' + FOOTER

CLICKLOG_HTML = HEADER + '''<h4>Клик-лог</h4><table class="table table-striped table-hover"><thead><tr><th>Кампания</th><th>Лендинг</th><th>Оффер</th><th>Click ID</th><th>IP</th><th>User-Agent</th><th>Страна</th><th>Город</th><th>Время клика</th><th>Выплата</th><th>Время конверсии</th></tr></thead><tbody>
{% for r in rows %}<tr><td>{{r[0]}}</td><td>{{r[1]}}</td><td>{{r[2]}}</td><td><code>{{r[3]}}</code></td><td>{{r[4]}}</td><td style="max-width:200px;overflow:hidden;text-overflow:ellipsis">{{r[5]}}</td><td>{{r[6] or '-'}}</td><td>{{r[7] or '-'}}</td><td>{{r[8]}}</td><td>{{"$%.2f"|format(r[9]) if r[9] else '-'}}</td><td>{{r[10] or '-'}}</td></tr>{% endfor %}</tbody></table>
<nav><ul class="pagination">{% for p in range(1,total_pages+1) %}<li class="page-item {{'active' if p==page}}"><a class="page-link" href="?page={{p}}">{{p}}</a></li>{% endfor %}</ul></nav>''' + FOOTER

SOURCES_HTML = HEADER + '''<h4>Источники трафика <button class="btn btn-primary btn-sm float-end" data-bs-toggle="modal" data-bs-target="#createSourceModal">Создать</button></h4>
<table class="table table-striped table-hover"><thead><tr><th>ID</th><th>Название</th><th>Тип</th><th>Клики</th><th>Лиды</th><th>Аппрув</th><th>Доход</th><th>Расход</th><th>ROI</th><th>CPC</th><th>EPC</th><th>CR</th><th></th></tr></thead><tbody>
{% for s in sources %}{% set st = stats[s[0]] %}<tr><td>{{s[0]}}</td><td>{{s[1]}}</td><td>{{s[2]}}</td><td>{{st.clicks}}</td><td>{{st.leads}}</td><td>{{"%.1f"|format((st.approved/st.leads*100) if st.leads>0 else 0)}}%</td><td>${{"%.2f"|format(st.revenue)}}</td><td>${{"%.4f"|format(st.cost)}}</td><td>{{"%.1f"|format(((st.revenue-st.cost)/st.cost*100) if st.cost>0 else 0)}}%</td><td>${{"%.4f"|format((st.cost/st.clicks) if st.clicks>0 else 0)}}</td><td>${{"%.4f"|format((st.revenue/st.clicks) if st.clicks>0 else 0)}}</td><td>{{"%.2f"|format((st.leads/st.clicks*100) if st.clicks>0 else 0)}}%</td><td><button class="btn btn-sm btn-warning" data-bs-toggle="modal" data-bs-target="#editSourceModal{{s[0]}}">✎</button><form method="post" action="/traffic-source/delete/{{s[0]}}" style="display:inline"><button class="btn btn-sm btn-danger">🗑</button></form></td></tr>{% endfor %}</tbody></table>

{% for s in sources %}
<div class="modal fade" id="editSourceModal{{s[0]}}" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/traffic-source/edit/{{s[0]}}"><div class="modal-header"><h5>Редактировать источник</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body">
<label>Название</label><input class="form-control" name="name" value="{{s[1]}}" required>
<label>Тип</label><select class="form-select" name="type"><option value="postback" selected>Postback</option></select>
<label>Шаблон URL клика</label><input class="form-control" name="url_template" value="{{s[3]}}">
<label>Шаблон URL постбека</label><input class="form-control" name="postback_url_template" value="{{s[4]}}">
<label>API-ключ</label><input class="form-control" name="api_key" value="{{s[5]}}"></div><div class="modal-footer"><button class="btn btn-primary">Сохранить</button></div></form></div></div>
{% endfor %}

<div class="modal fade" id="createSourceModal" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/traffic-source/create"><div class="modal-header"><h5>Новый источник</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body">
<label>Название</label><input class="form-control" name="name" required><label>Тип</label><select class="form-select" name="type"><option value="postback">Postback</option></select>
<label>Шаблон URL клика</label><input class="form-control" name="url_template" placeholder="https://сеть/click?camp={camp}&click_id={click_id}">
<label>Шаблон URL постбека</label><input class="form-control" name="postback_url_template" placeholder="http://{host}/postback?click_id={click_id}&payout={payout}">
<label>API-ключ</label><input class="form-control" name="api_key" placeholder="Вставьте ключ"></div><div class="modal-footer"><button class="btn btn-primary">Создать</button></div></form></div></div>''' + FOOTER

AFFILIATE_HTML = HEADER + '''<h4>Партнёрские сети <button class="btn btn-primary btn-sm float-end" data-bs-toggle="modal" data-bs-target="#createAffModal">Создать</button></h4>
<table class="table table-striped table-hover"><thead><tr><th>ID</th><th>Название</th><th>Клики</th><th>Лиды</th><th>Аппрув</th><th>Доход</th><th>Расход</th><th>ROI</th><th>CPC</th><th>EPC</th><th>CR</th><th></th></tr></thead><tbody>
{% for n in networks %}{% set ns = stats[n[0]] %}<tr><td>{{n[0]}}</td><td>{{n[1]}}</td><td>{{ns.clicks}}</td><td>{{ns.leads}}</td><td>{{"%.1f"|format((ns.approved/ns.leads*100) if ns.leads>0 else 0)}}%</td><td>${{"%.2f"|format(ns.revenue)}}</td><td>${{"%.4f"|format(ns.cost)}}</td><td>{{"%.1f"|format(((ns.revenue-ns.cost)/ns.cost*100) if ns.cost>0 else 0)}}%</td><td>${{"%.4f"|format((ns.cost/ns.clicks) if ns.clicks>0 else 0)}}</td><td>${{"%.4f"|format((ns.revenue/ns.clicks) if ns.clicks>0 else 0)}}</td><td>{{"%.2f"|format((ns.leads/ns.clicks*100) if ns.clicks>0 else 0)}}%</td><td><button class="btn btn-sm btn-warning" data-bs-toggle="modal" data-bs-target="#editAffModal{{n[0]}}">✎</button><form method="post" action="/affiliate-network/delete/{{n[0]}}" style="display:inline"><button class="btn btn-sm btn-danger">🗑</button></form></td></tr>{% endfor %}</tbody></table>

{% for n in networks %}
<div class="modal fade" id="editAffModal{{n[0]}}" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/affiliate-network/edit/{{n[0]}}"><div class="modal-header"><h5>Редактировать партнёрскую сеть</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><label>Название</label><input class="form-control" name="name" value="{{n[1]}}" required><label>Шаблон URL клика</label><input class="form-control" name="url_template" value="{{n[2]}}"><label>Шаблон URL постбека</label><input class="form-control" name="postback_url_template" value="{{n[3]}}"><div class="mt-2"><button type="button" class="btn btn-sm btn-outline-info" onclick="showTemplates('edit')">Шаблоны</button></div></div><div class="modal-footer"><button class="btn btn-primary">Сохранить</button></div></form></div></div>
{% endfor %}

<div class="modal fade" id="createAffModal" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/affiliate-network/create"><div class="modal-header"><h5>Новая партнёрская сеть</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><label>Название</label><input class="form-control" name="name" required><label>Шаблон URL клика</label><input class="form-control" name="url_template" placeholder="{offer_url}?sub1={click_id}"><label>Шаблон URL постбека</label><input class="form-control" name="postback_url_template" placeholder="http://{host}/postback?click_id={sub1}&payout={payment}"><div class="mt-2"><button type="button" class="btn btn-sm btn-outline-info" onclick="showTemplates('create')">Шаблоны</button></div></div><div class="modal-footer"><button class="btn btn-primary">Создать</button></div></form></div></div>
<div class="modal fade" id="templatesModal" tabindex="-1"><div class="modal-dialog modal-lg"><div class="modal-content"><div class="modal-header"><h5>Шаблоны партнёрских сетей</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><div class="list-group">{% for name, tpl in templates.items() %}<a href="#" class="list-group-item list-group-item-action" onclick="fillFromTemplate('{{name}}')">{{name}}</a>{% endfor %}</div></div></div></div>
<script>const templates = {{ templates|tojson|safe }};let activeForm='create';function showTemplates(formType){activeForm=formType;new bootstrap.Modal(document.getElementById('templatesModal')).show()}function fillFromTemplate(name){const tpl=templates[name];if(!tpl)return;const modal=document.getElementById(activeForm==='create'?'createAffModal':'editAffModal');if(!modal)return;modal.querySelector('input[name="url_template"]').value=tpl.url_template;modal.querySelector('input[name="postback_url_template"]').value=tpl.postback_template;bootstrap.Modal.getInstance(document.getElementById('templatesModal')).hide()}</script>''' + FOOTER

LANDERS_HTML = HEADER + '''<h4>Лендинги <button class="btn btn-primary btn-sm float-end" data-bs-toggle="modal" data-bs-target="#createLanderModal">Создать</button></h4>
<table class="table table-striped table-hover"><thead><tr><th>ID</th><th>Название</th><th>Группа</th><th>URL</th><th>Язык</th><th>Тип</th><th>Индексный файл</th><th>Клики</th><th>Лиды</th><th>Аппрув</th><th>Доход</th><th>Расход</th><th>ROI</th><th>CPC</th><th>EPC</th><th>CR</th><th></th></tr></thead><tbody>
{% for l in landers %}{% set st = stats.get(l[0], {'clicks':0,'leads':0,'approved':0,'revenue':0.0,'cost':0.0}) %}<tr><td>{{l[0]}}</td><td>{{l[1]}}</td><td>{{l[2] or '-'}}</td><td><a href="{{l[3]}}" target="_blank">{{l[3]}}</a></td><td>{{l[4]}}</td><td>{{l[5]}}</td><td>{{l[6]}}</td><td>{{st.clicks}}</td><td>{{st.leads}}</td><td>{{"%.1f"|format((st.approved/st.leads*100) if st.leads>0 else 0)}}%</td><td>${{"%.2f"|format(st.revenue)}}</td><td>${{"%.4f"|format(st.cost)}}</td><td>{{"%.1f"|format(((st.revenue-st.cost)/st.cost*100) if st.cost>0 else 0)}}%</td><td>${{"%.4f"|format((st.cost/st.clicks) if st.clicks>0 else 0)}}</td><td>${{"%.4f"|format((st.revenue/st.clicks) if st.clicks>0 else 0)}}</td><td>{{"%.2f"|format((st.leads/st.clicks*100) if st.clicks>0 else 0)}}%</td><td><button class="btn btn-sm btn-warning" data-bs-toggle="modal" data-bs-target="#editLanderModal{{l[0]}}">✎</button><form method="post" action="/lander/delete/{{l[0]}}" style="display:inline"><button class="btn btn-sm btn-danger">🗑</button></form></td></tr>{% endfor %}</tbody></table>

{% for l in landers %}
<div class="modal fade" id="editLanderModal{{l[0]}}" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/lander/edit/{{l[0]}}"><div class="modal-header"><h5>Редактировать лендинг</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><label>Название</label><input class="form-control" name="name" value="{{l[1]}}" required><label>Группа</label><select class="form-select" name="group_id"><option value="">--</option>{% for g in groups %}<option value="{{g[0]}}" {{'selected' if l[2]==g[1]}}>{{g[1]}}</option>{% endfor %}</select><label>URL</label><input class="form-control" name="url" value="{{l[3]}}"><label>Язык</label><input class="form-control" name="language" value="{{l[4]}}"><label>Индексный файл</label><input class="form-control" name="index_file" value="{{l[6] or 'index.html'}}"></div><div class="modal-footer"><button class="btn btn-primary">Сохранить</button></div></form></div></div>
{% endfor %}

<div class="modal fade" id="createLanderModal" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/lander/create" enctype="multipart/form-data"><div class="modal-header"><h5>Новый лендинг</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><label>Название</label><input class="form-control" name="name" required><label>Группа</label><select class="form-select" name="group_id"><option value="">--</option>{% for g in groups %}<option value="{{g[0]}}">{{g[1]}}</option>{% endfor %}</select><label>Тип</label><select class="form-select" name="type"><option value="url">URL</option><option value="file">Загрузить ZIP</option></select><label>URL (если URL)</label><input class="form-control" name="url"><label>Файл (если ZIP)</label><input class="form-control" type="file" name="file" accept=".zip"><label>Язык</label><input class="form-control" name="language" placeholder="ru, en"><label>Индексный файл</label><input class="form-control" name="index_file" placeholder="index.html"></div><div class="modal-footer"><button class="btn btn-primary">Создать</button></div></form></div></div>''' + FOOTER

OFFERS_HTML = HEADER + '''<h4>Офферы <button class="btn btn-primary btn-sm float-end" data-bs-toggle="modal" data-bs-target="#createOfferModal">Создать</button></h4>
<table class="table table-striped table-hover"><thead><tr><th>ID</th><th>Название</th><th>Группа</th><th>ПП</th><th>URL</th><th>Выплата</th><th>Страна</th><th>Капа</th><th>Лендинг умолч.</th><th>Клики</th><th>Лиды</th><th>Аппрув</th><th>Доход</th><th>Расход</th><th>ROI</th><th></th></tr></thead><tbody>
{% for o in offers %}{% set st = stats.get(o[0], {'clicks':0,'leads':0,'approved':0,'revenue':0.0,'cost':0.0}) %}<tr><td>{{o[0]}}</td><td>{{o[1]}}</td><td>{{o[2] or '-'}}</td><td>{{o[3] or '-'}}</td><td><a href="{{o[4]}}" target="_blank">{{o[4]}}</a></td><td>${{"%.2f"|format(o[5])}}</td><td>{{o[6]}}</td><td>{{'Да' if o[7] else 'Нет'}}</td><td>{{o[14] or '-'}}</td><td>{{st.clicks}}</td><td>{{st.leads}}</td><td>{{"%.1f"|format((st.approved/st.leads*100) if st.leads>0 else 0)}}%</td><td>${{"%.2f"|format(st.revenue)}}</td><td>${{"%.4f"|format(st.cost)}}</td><td>{{"%.1f"|format(((st.revenue-st.cost)/st.cost*100) if st.cost>0 else 0)}}%</td><td><button class="btn btn-sm btn-warning" data-bs-toggle="modal" data-bs-target="#editOfferModal{{o[0]}}">✎</button><form method="post" action="/offer/delete/{{o[0]}}" style="display:inline"><button class="btn btn-sm btn-danger">🗑</button></form></td></tr>{% endfor %}</tbody></table>

{% for o in offers %}
<div class="modal fade" id="editOfferModal{{o[0]}}" tabindex="-1"><div class="modal-dialog modal-lg"><form class="modal-content" method="post" action="/offer/edit/{{o[0]}}"><div class="modal-header"><h5>Редактировать оффер</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><div class="row"><div class="col"><label>Название</label><input class="form-control" name="name" value="{{o[1]}}" required><label>Группа</label><select class="form-select" name="group_id"><option value="">--</option>{% for g in groups %}<option value="{{g[0]}}" {{'selected' if o[2]==g[1]}}>{{g[1]}}</option>{% endfor %}</select><label>Партнёрка</label><select class="form-select" name="network_id"><option value="">--</option>{% for n in networks %}<option value="{{n[0]}}" {{'selected' if o[3]==n[1]}}>{{n[1]}}</option>{% endfor %}</select><label>URL</label><input class="form-control" name="url" value="{{o[4]}}"><label>Выплата $</label><input class="form-control" name="payout" value="{{o[5]}}"><label>Страна</label><input class="form-control" name="country" value="{{o[6]}}"><label>Лендинг по умолч.</label><select class="form-select" name="default_lander_id"><option value="">--</option>{% for l in landers %}<option value="{{l[0]}}" {{'selected' if o[14]==l[0]}}>{{l[1]}}</option>{% endfor %}</select></div><div class="col"><label>Капа</label><input type="checkbox" name="cap_enabled" {{'checked' if o[7]}}><label>Лимит кликов</label><input class="form-control" name="cap_clicks" value="{{o[8]}}"><label>Лимит конверсий</label><input class="form-control" name="cap_conversions" value="{{o[9]}}"><label>Сброс (часов)</label><input class="form-control" name="cap_reset_period_hours" value="{{o[10]}}"><label>Время сброса UTC+3</label><input class="form-control" name="cap_reset_time_utc3" value="{{o[11]}}"><label>Резервный оффер</label><select class="form-select" name="reserve_offer_id"><option value="">--</option>{% for off in offers %}<option value="{{off[0]}}" {{'selected' if o[12]==off[0]}}>{{off[1]}}</option>{% endfor %}</select></div></div></div><div class="modal-footer"><button class="btn btn-primary">Сохранить</button></div></form></div></div>
{% endfor %}

<div class="modal fade" id="createOfferModal" tabindex="-1"><div class="modal-dialog modal-lg"><form class="modal-content" method="post" action="/offer/create"><div class="modal-header"><h5>Новый оффер</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><div class="row"><div class="col"><label>Название</label><input class="form-control" name="name" required><label>Группа</label><select class="form-select" name="group_id"><option value="">--</option>{% for g in groups %}<option value="{{g[0]}}">{{g[1]}}</option>{% endfor %}</select><label>Партнёрка</label><select class="form-select" name="network_id"><option value="">--</option>{% for n in networks %}<option value="{{n[0]}}">{{n[1]}}</option>{% endfor %}</select><label>URL</label><input class="form-control" name="url"><label>Выплата $</label><input class="form-control" name="payout" value="0"><label>Страна</label><input class="form-control" name="country"><label>Лендинг по умолч.</label><select class="form-select" name="default_lander_id"><option value="">--</option>{% for l in landers %}<option value="{{l[0]}}">{{l[1]}}</option>{% endfor %}</select></div><div class="col"><label>Капа</label><input type="checkbox" name="cap_enabled"><label>Лимит кликов</label><input class="form-control" name="cap_clicks" value="0"><label>Лимит конверсий</label><input class="form-control" name="cap_conversions" value="0"><label>Сброс (часов)</label><input class="form-control" name="cap_reset_period_hours" value="0"><label>Время сброса UTC+3</label><input class="form-control" name="cap_reset_time_utc3"><label>Резервный оффер</label><select class="form-select" name="reserve_offer_id"><option value="">--</option>{% for off in offers %}<option value="{{off[0]}}">{{off[1]}}</option>{% endfor %}</select></div></div></div><div class="modal-footer"><button class="btn btn-primary">Создать</button></div></form></div></div>''' + FOOTER

GROUPS_HTML = HEADER + '''<h4>Группы <button class="btn btn-primary btn-sm float-end" data-bs-toggle="modal" data-bs-target="#createGroupModal">Создать</button></h4>
<table class="table table-striped table-hover"><thead><tr><th>ID</th><th>Название</th><th></th></tr></thead><tbody>
{% for g in groups %}<tr><td>{{g[0]}}</td><td>{{g[1]}}</td><td><button class="btn btn-sm btn-warning" data-bs-toggle="modal" data-bs-target="#editGroupModal{{g[0]}}">✎</button><form method="post" action="/group/delete/{{g[0]}}" style="display:inline"><button class="btn btn-sm btn-danger">🗑</button></form></td></tr>{% endfor %}</tbody></table>

{% for g in groups %}
<div class="modal fade" id="editGroupModal{{g[0]}}" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/group/edit/{{g[0]}}"><div class="modal-header"><h5>Редактировать группу</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><label>Название</label><input class="form-control" name="name" value="{{g[1]}}" required></div><div class="modal-footer"><button class="btn btn-primary">Сохранить</button></div></form></div></div>
{% endfor %}

<div class="modal fade" id="createGroupModal" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/group/create"><div class="modal-header"><h5>Новая группа</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><label>Название</label><input class="form-control" name="name" required></div><div class="modal-footer"><button class="btn btn-primary">Создать</button></div></form></div></div>''' + FOOTER

RULES_HTML = HEADER + '''<h4>Правила</h4><form method="get" class="row g-3 mb-3"><div class="col-auto"><label>Кампания</label><select class="form-select" name="campaign_id" onchange="this.form.submit()"><option value="">--</option>{% for c in campaigns %}<option value="{{c[0]}}" {{'selected' if c[0]|string==selected_campaign}}>{{c[1]}}</option>{% endfor %}</select></div></form>
{% if selected_campaign %}
<button class="btn btn-primary mb-3" data-bs-toggle="modal" data-bs-target="#createRuleModal">Создать правило</button>
<table class="table table-striped table-hover"><thead><tr><th>ID</th><th>Название</th><th>Тип</th><th>Условие</th><th>Действие</th><th>Лендинг</th><th>Оффер</th><th>JS</th><th>Приор.</th><th></th></tr></thead><tbody>
{% for r in rules %}<tr><td>{{r[0]}}</td><td>{{r[2]}}</td><td>{{r[3]}}</td><td>{{r[4]}} {{r[5]}}</td><td>{{r[6]}}</td><td>{{r[7] or '-'}}</td><td>{{r[8] or '-'}}</td><td>{{'Да' if r[9] else 'Нет'}}</td><td>{{r[10]}}</td><td><button class="btn btn-sm btn-warning" data-bs-toggle="modal" data-bs-target="#editRuleModal{{r[0]}}">✎</button><form method="post" action="/rule/delete/{{r[0]}}" style="display:inline"><button class="btn btn-sm btn-danger">🗑</button></form></td></tr>{% endfor %}</tbody></table>

{% for r in rules %}
<div class="modal fade" id="editRuleModal{{r[0]}}" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/rule/edit/{{r[0]}}"><div class="modal-header"><h5>Редактировать правило</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><input type="hidden" name="campaign_id" value="{{selected_campaign}}"><label>Название</label><input class="form-control" name="name" value="{{r[2]}}"><label>Тип условия</label><select class="form-select" name="condition_type"><option value="country" {{'selected' if r[3]=='country'}}>Страна</option><option value="device" {{'selected' if r[3]=='device'}}>Устройство</option><option value="os" {{'selected' if r[3]=='os'}}>ОС</option><option value="browser" {{'selected' if r[3]=='browser'}}>Браузер</option><option value="connection_type" {{'selected' if r[3]=='connection_type'}}>Тип соединения</option><option value="bot_keywords" {{'selected' if r[3]=='bot_keywords'}}>Ключевые слова ботов</option></select><label>Оператор</label><select class="form-select" name="operator"><option value="equals" {{'selected' if r[4]=='equals'}}>Равно</option><option value="not_equals" {{'selected' if r[4]=='not_equals'}}>Не равно</option></select><label>Значение</label><input class="form-control" name="value" value="{{r[5]}}"><label>Действие</label><select class="form-select" name="action"><option value="allow_path" {{'selected' if r[6]=='allow_path'}}>Показать путь</option><option value="block" {{'selected' if r[6]=='block'}}>Заблокировать</option><option value="allow_default" {{'selected' if r[6]=='allow_default'}}>По умолчанию</option></select><label>Лендинг</label><select class="form-select" name="lander_id"><option value="">--</option>{% for l in landers %}<option value="{{l[0]}}" {{'selected' if r[7]==l[0]}}>{{l[1]}}</option>{% endfor %}</select><label>Оффер</label><select class="form-select" name="offer_id"><option value="">--</option>{% for o in offers %}<option value="{{o[0]}}" {{'selected' if r[8]==o[0]}}>{{o[1]}}</option>{% endfor %}</select><div class="form-check"><input class="form-check-input" type="checkbox" name="js_challenge" {{'checked' if r[9]}}><label>JS-челлендж</label></div><label>Приоритет</label><input class="form-control" name="priority" type="number" value="{{r[10]}}"></div><div class="modal-footer"><button class="btn btn-primary">Сохранить</button></div></form></div></div>
{% endfor %}

<div class="modal fade" id="createRuleModal" tabindex="-1"><div class="modal-dialog"><form class="modal-content" method="post" action="/rule/create"><div class="modal-header"><h5>Новое правило</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><input type="hidden" name="campaign_id" value="{{selected_campaign}}"><label>Название</label><input class="form-control" name="name"><label>Тип условия</label><select class="form-select" name="condition_type"><option value="country">Страна</option><option value="device">Устройство</option><option value="os">ОС</option><option value="browser">Браузер</option><option value="connection_type">Тип соединения</option><option value="bot_keywords">Ключевые слова ботов</option></select><label>Оператор</label><select class="form-select" name="operator"><option value="equals">Равно</option><option value="not_equals">Не равно</option></select><label>Значение</label><input class="form-control" name="value"><label>Действие</label><select class="form-select" name="action"><option value="allow_path">Показать путь</option><option value="block">Заблокировать</option><option value="allow_default">По умолчанию</option></select><label>Лендинг</label><select class="form-select" name="lander_id"><option value="">--</option>{% for l in landers %}<option value="{{l[0]}}">{{l[1]}}</option>{% endfor %}</select><label>Оффер</label><select class="form-select" name="offer_id"><option value="">--</option>{% for o in offers %}<option value="{{o[0]}}">{{o[1]}}</option>{% endfor %}</select><div class="form-check"><input class="form-check-input" type="checkbox" name="js_challenge"><label>JS-челлендж</label></div><label>Приоритет</label><input class="form-control" name="priority" type="number" value="0"></div><div class="modal-footer"><button class="btn btn-primary">Создать</button></div></form></div></div>
{% endif %}''' + FOOTER

@app.route('/favicon.png')
def favicon():
    from flask import send_from_directory
    return send_from_directory(os.path.dirname(os.path.abspath(__file__)), 'favicon.png')
    
if __name__ == '__main__':
    import socket
    hostname = socket.gethostname()
    local_ip = socket.gethostbyname(hostname)
    print("="*50)
    print("Мародёр Трекер запущен!")
    print(f"Локально: http://{local_ip}:5000")
    if DOMAIN != 'localhost':
        print(f"Домен:    http://{DOMAIN}")
    else:
        print("Домен не настроен. Перейди в /settings для указания домена.")
    print("="*50)
    app.run(host='0.0.0.0', port=5000)
    
