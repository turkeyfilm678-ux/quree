# FLEX SOLVER web app - generated from the supplied FLEX VIP bot source
import os, sys, uuid, time, sqlite3, threading, queue, secrets, logging, re, shutil, hashlib
from contextlib import contextmanager
from datetime import datetime
from flask import Flask, request, session, redirect, url_for, render_template_string, jsonify, flash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
DATA_DIR = os.getenv('FLEX_DATA_DIR', os.path.join(BASE_DIR, 'data'))
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.getenv('FLEX_DB_PATH', os.path.join(DATA_DIR, 'web_users.sqlite3'))
os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
_legacy_db = os.path.join(BASE_DIR, 'web_users.sqlite3')
if not os.getenv('FLEX_DB_PATH') and not os.path.exists(DB_PATH) and os.path.exists(_legacy_db):
    shutil.copy2(_legacy_db, DB_PATH)
ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD')  # fallback to the existing bot password after bot import
_secret_file = os.path.join(DATA_DIR, 'flask_secret.key')
if os.getenv('FLASK_SECRET_KEY'):
    SECRET_KEY = os.getenv('FLASK_SECRET_KEY')
else:
    if not os.path.exists(_secret_file):
        with open(_secret_file, 'w', encoding='utf-8') as _f: _f.write(secrets.token_hex(48))
    with open(_secret_file, 'r', encoding='utf-8') as _f: SECRET_KEY = _f.read().strip()
TRANSFER_PHONE = '01030814309'
PACKAGES = {5:25, 10:40, 25:80, 35:100, 50:165}
SINGLE_PRICE = 15
FREE_QUEUE_OPEN_DEFAULT = True
MAX_PENDING_JOBS = 100  # queue capacity; solver engine itself is intentionally serialized

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.permanent_session_lifetime = __import__('datetime').timedelta(days=365)
logging.basicConfig(level=logging.INFO)

# Load the supplied solver functions without starting Telegram polling.
import bot as solver
# Persist the solver engine's auxiliary counters/state in the same durable data volume.
_legacy_solver_db = os.path.join(BASE_DIR, 'users_db.json')
_persistent_solver_db = os.path.join(DATA_DIR, 'users_db.json')
if not os.path.exists(_persistent_solver_db) and os.path.exists(_legacy_solver_db):
    shutil.copy2(_legacy_solver_db, _persistent_solver_db)
solver.USERS_FILE = _persistent_solver_db
solver.save_db(solver.DB)
ADMIN_PASSWORD = ADMIN_PASSWORD or solver.ADMIN_PASSWORD
class WebBotAdapter:
    def edit_message_text(self, text, chat_id, message_id, **kwargs):
        update_job_status(chat_id, text)
    def send_message(self, chat_id, text, **kwargs):
        update_job_status(chat_id, text)
    def send_photo(self, *args, **kwargs):
        return None
solver.bot = WebBotAdapter()
solver.send_solve_channel_notice = lambda *a, **k: None

JOB_QUEUE = queue.PriorityQueue()
WORKER_STARTED = False
WORKER_LOCK = threading.Lock()

SCHEMA = '''
CREATE TABLE IF NOT EXISTS users(uid TEXT PRIMARY KEY, created_at TEXT, remaining INTEGER DEFAULT 0, package_limit INTEGER DEFAULT 0, used_students TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS accounts(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, uid TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, FOREIGN KEY(uid) REFERENCES users(uid));
CREATE TABLE IF NOT EXISTS payment_requests(id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT, kind TEXT, package_count INTEGER, amount INTEGER, sender_phone TEXT, status TEXT DEFAULT 'pending', created_at TEXT, decided_at TEXT, issued_code TEXT);
CREATE TABLE IF NOT EXISTS vip_codes(id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL, code_hash TEXT NOT NULL UNIQUE, package_count INTEGER NOT NULL, created_at TEXT NOT NULL, revoked INTEGER DEFAULT 0, FOREIGN KEY(uid) REFERENCES users(uid));
CREATE TABLE IF NOT EXISTS devices(device_hash TEXT PRIMARY KEY, uid TEXT NOT NULL, created_at TEXT NOT NULL, last_seen TEXT NOT NULL, FOREIGN KEY(uid) REFERENCES users(uid));
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT, student_id TEXT, platform TEXT, status TEXT, progress TEXT, created_at TEXT, finished_at TEXT, mode TEXT, UNIQUE(uid, student_id, status));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
'''
@contextmanager
def conn():
    # sqlite3's native context manager commits but does not close connections.
    # Close every connection so long-running websites do not leak file handles.
    c=sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory=sqlite3.Row
    try:
        c.execute('PRAGMA busy_timeout=30000')
        c.execute('PRAGMA foreign_keys=ON')
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
with conn() as c:
    c.executescript(SCHEMA)
    cols={r['name'] for r in c.execute('PRAGMA table_info(payment_requests)').fetchall()}
    if 'issued_code' not in cols: c.execute('ALTER TABLE payment_requests ADD COLUMN issued_code TEXT')
    # Allow the same student to be solved again after a successful paid solution.
    jobs_sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()[0]
    if 'UNIQUE(uid,student_id,status)' in jobs_sql.replace(' ', ''):
        c.execute('ALTER TABLE jobs RENAME TO jobs_old')
        c.execute('''CREATE TABLE jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT, student_id TEXT, platform TEXT, status TEXT, progress TEXT, created_at TEXT, finished_at TEXT, mode TEXT)''')
        c.execute('''INSERT INTO jobs(id,uid,student_id,platform,status,progress,created_at,finished_at,mode)
                     SELECT id,uid,student_id,platform,status,progress,created_at,finished_at,mode FROM jobs_old''')
        c.execute('DROP TABLE jobs_old')
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('free_open',?)", ('1' if FREE_QUEUE_OPEN_DEFAULT else '0',))
    # Credentials are intentionally kept only in RAM, not stored in SQLite.
    # After a restart queued/running jobs cannot safely resume; mark them interrupted
    # so users can retry without losing VIP credits.
    c.execute("UPDATE jobs SET status='failed', progress='توقف الموقع أثناء تنفيذ الطلب. لم يتم خصم أي محاولة؛ أعد المحاولة.', finished_at=? WHERE status IN ('queued','running')", (datetime.utcnow().isoformat(),))

def get_uid():
    # Browser device token is stored locally and mirrored in a first-party cookie.
    # The server stores only its SHA-256 hash and links it to the VIP balance.
    device_token=(request.cookies.get('flex_device') or '').strip()
    device_hash=hashlib.sha256(device_token.encode('utf-8')).hexdigest() if 20 <= len(device_token) <= 100 else None
    with conn() as c:
        if device_hash:
            linked=c.execute('SELECT uid FROM devices WHERE device_hash=?',(device_hash,)).fetchone()
            if linked:
                session['uid']=linked['uid']
        if 'uid' not in session:
            session['uid'] = uuid.uuid4().hex
        uid=session['uid']
        now=datetime.utcnow().isoformat()
        c.execute('INSERT OR IGNORE INTO users(uid,created_at) VALUES(?,?)',(uid,now))
        if device_hash:
            c.execute('''INSERT INTO devices(device_hash,uid,created_at,last_seen) VALUES(?,?,?,?)
                         ON CONFLICT(device_hash) DO UPDATE SET uid=excluded.uid,last_seen=excluded.last_seen''',(device_hash,uid,now,now))
    session.permanent = True
    return uid

def ensure_user(uid):
    with conn() as c: c.execute('INSERT OR IGNORE INTO users(uid,created_at) VALUES(?,?)',(uid,datetime.utcnow().isoformat()))

def update_job_status(uid_num, text):
    uid = app.config.get('NUM_TO_UID', {}).get(str(uid_num))
    if not uid: return
    with conn() as c:
        c.execute("UPDATE jobs SET progress=? WHERE uid=? AND status='running'", (str(text)[:5000],uid))

def free_open():
    with conn() as c:
        r=c.execute("SELECT value FROM settings WHERE key='free_open'").fetchone()
    return bool(r and r['value']=='1')

def user_info(uid):
    ensure_user(uid)
    with conn() as c:
        row=c.execute('SELECT * FROM users WHERE uid=?',(uid,)).fetchone()
        pending=c.execute("SELECT COUNT(*) n FROM payment_requests WHERE uid=? AND status='pending'",(uid,)).fetchone()['n']
        jobs=c.execute('SELECT * FROM jobs WHERE uid=? ORDER BY id DESC LIMIT 8',(uid,)).fetchall()
    return row,pending,jobs

def queue_position(job_id):
    with conn() as c:
        job=c.execute("SELECT id,mode,status FROM jobs WHERE id=?",(job_id,)).fetchone()
        if not job or job['status']!='queued' or job['mode']=='single':
            return None
        priority=1
        running=c.execute("SELECT COUNT(*) n FROM jobs WHERE status='running'").fetchone()['n']
        ahead=c.execute("""SELECT COUNT(*) n FROM jobs WHERE status='queued' AND
            (CASE WHEN mode='single' THEN 0 ELSE 1 END < ? OR
             (CASE WHEN mode='single' THEN 0 ELSE 1 END = ? AND id < ?))""",
            (priority,priority,job_id)).fetchone()['n']
        return int(running)+int(ahead)+1

INDEX = r'''<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>FLEX SOLVER</title><style>
:root{--bg:#050711;--panel:#101522;--line:#252d40;--muted:#9ca9bd;--cyan:#27c8ee;--violet:#7968ff}*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 82% 0%,#171a3c 0,transparent 42%),radial-gradient(ellipse at 0 30%,#062a3b 0,transparent 34%),var(--bg);color:#f7f8ff;font-family:Tahoma,Arial,sans-serif;min-height:100vh}header{height:68px;border-bottom:1px solid #22283a;display:flex;align-items:center;justify-content:space-between;padding:0 max(5%,calc((100% - 1180px)/2));position:sticky;top:0;background:#060914ed;backdrop-filter:blur(12px);z-index:5}.brand{font-size:22px;font-weight:900}.brand span{color:var(--cyan)}nav a{color:#bac5d9;text-decoration:none;margin:0 10px;font-size:13px}.wrap{max-width:1180px;margin:auto;padding:36px 22px}.hero{display:grid;grid-template-columns:1fr .8fr;gap:34px;align-items:center;min-height:340px}.eyebrow{color:var(--cyan);font-size:11px;letter-spacing:2px;font-weight:bold}.hero h1{font-size:clamp(36px,5vw,62px);line-height:1.2;margin:15px 0}.gradient{background:linear-gradient(90deg,#8d72ff,#24c8ed);background-clip:text;color:transparent}.lead{color:#aeb8ca;line-height:2;max-width:600px}.panel{background:linear-gradient(145deg,#141a2bee,#0b101c);border:1px solid var(--line);border-radius:20px;padding:22px;box-shadow:0 20px 60px #0005}.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:9px;margin:16px 0}.stat{background:#ffffff08;border:1px solid #ffffff10;border-radius:13px;padding:13px;text-align:center}.stat b{font-size:24px}.stat small{display:block;color:var(--muted);margin-top:5px;font-size:12px}.btn{border:0;border-radius:11px;padding:13px 19px;background:linear-gradient(100deg,var(--violet),var(--cyan));color:white;font-weight:bold;cursor:pointer;text-decoration:none;display:inline-block}.btn.secondary{background:#111827;border:1px solid #343c55}.btn:disabled{opacity:.45;cursor:not-allowed}.actions{display:flex;gap:10px;flex-wrap:wrap;margin:20px 0}.section{padding:28px 0}.section h2{font-size:27px;margin:0 0 16px}.muted{color:var(--muted)}.solve-layout{display:grid;grid-template-columns:1fr 1fr;gap:16px}.field{width:100%;padding:13px;border-radius:11px;border:1px solid #343d55;background:#070c16;color:white;margin:7px 0 14px;outline:none}.field:focus{border-color:var(--violet)}label{display:block;color:#d9def0;font-size:13px}.hidden{display:none!important}.notice{padding:12px;border:1px solid #284c60;background:#102535;border-radius:11px;color:#9ceaff;margin:12px 0;line-height:1.8}.history{border:1px solid var(--line);border-radius:13px;padding:13px;margin:9px 0;background:#090e19}.footer{border-top:1px solid var(--line);padding:26px;text-align:center;color:var(--muted)}.row{display:flex;justify-content:space-between;gap:12px;align-items:center}.pill{padding:5px 10px;border-radius:20px;background:#211e42;color:#b5aaff;font-size:11px}.package-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}.package{border:1px solid var(--line);background:#090e19;border-radius:15px;padding:18px;cursor:pointer;text-align:right;color:white}.package:hover{border-color:#8d72ff;background:#17152d}.package strong{font-size:27px}.price{font-size:20px;font-weight:bold;margin-top:12px}.progress-box{height:10px;background:#252c3d;border-radius:20px;overflow:hidden;margin:12px 0}.progress-box i{display:block;width:0;height:100%;background:linear-gradient(90deg,var(--violet),var(--cyan));transition:width .4s}.result{width:100%;min-height:180px;background:#070b14;border:1px solid #1d2637;border-radius:12px;padding:14px;color:#b8f3ff;white-space:pre-wrap;line-height:1.8;overflow:auto}.modal{position:fixed;inset:0;background:#02040bd9;display:flex;align-items:center;justify-content:center;padding:18px;z-index:20}.modal-card{width:min(560px,100%);max-height:90vh;overflow:auto;background:#111727;border:1px solid #38415a;border-radius:20px;padding:22px}.close{background:#20283a;color:#fff;border:1px solid #39445d;border-radius:9px;padding:8px 12px;cursor:pointer}.join-overlay{position:fixed;inset:0;background:#02040bf2;display:flex;align-items:center;justify-content:center;padding:18px;z-index:100}.join-overlay.hidden{display:none}.join-card{width:min(460px,100%);text-align:center;background:linear-gradient(145deg,#171d31,#0b1220);border:1px solid #3b4562;border-radius:24px;padding:30px;box-shadow:0 24px 80px #0009}.join-logo{width:76px;height:76px;margin:0 auto 16px;border-radius:22px;display:grid;place-items:center;background:linear-gradient(135deg,#7968ff,#27c8ee);font-size:26px;font-weight:900}.join-card h2{margin:8px 0 12px}.join-card p{color:#aeb8ca;line-height:1.9}.join-card .btn{width:100%;margin-top:10px}.free-card{border:1px solid #34415d;background:linear-gradient(145deg,#151d31,#0a111e);border-radius:22px;padding:24px;box-shadow:0 18px 48px #0004}.free-top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:18px}.free-mark{display:inline-flex;align-items:center;gap:8px;color:#6de2ff;font-weight:bold;font-size:13px}.free-mark:before{content:"";width:9px;height:9px;border-radius:50%;background:#36d6a3;box-shadow:0 0 14px #36d6a3}.free-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}.free-field{background:#080e1a;border:1px solid #303b54;border-radius:14px;padding:14px}.free-field .field{margin-bottom:0}.free-submit{width:100%;margin-top:16px;padding:15px;font-size:15px}.payment-modal-card{width:min(520px,calc(100vw - 32px));max-height:calc(100vh - 36px);padding:24px}.transfer-number{white-space:pre-wrap;word-break:break-word;font-size:clamp(25px,6vw,34px);font-weight:900;letter-spacing:1px;text-align:center;color:#54def5;background:#07111e;border:1px solid #263b56;border-radius:14px;padding:16px;margin:14px 0}.payment-submit{width:100%;margin-top:8px}.payment-wait{margin-top:16px;padding:18px;border:1px solid #30405b;background:#0a1423;border-radius:14px;display:flex;align-items:center;justify-content:center;gap:12px;flex-wrap:wrap;color:#8feaff}.payment-wait small{display:block;width:100%;text-align:center;color:#aeb8ca}.loading-spinner{width:25px;height:25px;border:3px solid #35445f;border-top-color:#37d5f3;border-radius:50%;animation:flexspin .75s linear infinite}@keyframes flexspin{to{transform:rotate(360deg)}}@media(max-width:760px){.hero,.solve-layout{grid-template-columns:1fr}.wrap{padding:25px 15px}header{padding:0 13px}nav a{margin:0 4px;font-size:11px}.hero{min-height:0}}
</style></head><body><div class="join-overlay hidden" id="join-gate"><div class="join-card"><div class="join-logo">FLEX</div><h2>هل انضممت إلى قناة FlexSolver؟</h2><p>اضغط على زر الانضمام لفتح القناة، وبعدها ارجع للموقع واضغط متابعة علشان تكمل استخدام الموقع.</p><a class="btn" href="https://t.me/flexsolver" target="_blank" rel="noopener">الانضمام إلى القناة ↗</a><button class="btn secondary" type="button" onclick="continueToSite()">نعم، انضممت — متابعة</button></div></div><header><div class="brand">FLEX <span>SOLVER</span></div><nav><a href="#solve">الحل</a><a href="#vip">VIP</a><a href="https://t.me/flexsolver" target="_blank">Telegram</a><a href="/admin">الإدارة</a><button type="button" onclick="openVipKey()" style="background:transparent;border:1px solid #39445d;color:#bac5d9;border-radius:9px;padding:8px 12px;cursor:pointer">دخول VIP بكود</button></nav></header><main class="wrap">{% with messages=get_flashed_messages() %}{% for message in messages %}<div class="notice">{{message}}</div>{% endfor %}{% endwith %}
<section class="hero"><div><div class="eyebrow">FLEX SOLVER • FAST LEARNING</div><h1>اختارها. حلّها.<br><span class="gradient">وتقدم للأمام.</span></h1><p class="lead">الحل السريع — طلبات VIP لها أولوية على المجاني المنتظر، مع طابور مجاني منظم تقدر تتابع ترتيبك فيه لحظة بلحظة.</p><div class="actions"><a class="btn" href="#solve">ابدأ الحل المجاني</a><a class="btn secondary" href="#vip">الحل السريع ⚡</a></div><div class="muted">● {{'الحل المجاني مفتوح' if free else 'الحل المجاني مغلق حالياً'}}　•　متابعة مباشرة　•　نتيجة مؤكدة</div></div><div class="panel"><div class="row"><b>FLEX SOLVER</b><span class="pill">نظام الحل</span></div><div class="stats"><div class="stat"><b>{{queue_count}}</b><small>في الطابور</small></div><div class="stat"><b>{{active_count}}</b><small>حل جاري</small></div><div class="stat"><b>{{completed_count}}</b><small>حل مكتمل</small></div></div><p class="muted">١. اكتب بيانات الطالب.</p><p class="muted">٢. اختار مجاني أو VIP.</p><p class="muted">٣. تابع التقدم والنتيجة من نفس الصفحة.</p></div></section>
<section id="solve" class="section"><div class="free-card"><div class="free-top"><div><div class="eyebrow">FLEX SOLVER • FREE MODE</div><h2 style="margin:8px 0 4px">الحل المجاني</h2><div class="muted">ارسل بياناتك وهنضيف طلبك للطابور المجاني بالترتيب.</div></div><span class="pill">{% if free %}متاح الآن{% else %}مغلق مؤقتاً{% endif %}</span></div>{% if free %}<div><div class="free-top"><b>بيانات الطالب</b><span class="free-mark">مجاني</span></div><div class="notice">اكتب بيانات الحساب الصحيحة. لن يتم إرسال طلبك إلا بعد الضغط على الزر.</div><form method="post" action="/solve"><input type="hidden" name="mode" value="free"><div class="free-grid"><div class="free-field"><label>المنصة / المادة</label><select class="field" name="platform"><option value="js">JavaScript</option><option value="python">Python</option><option value="spx">الثقافة المالية</option></select></div><div class="free-field"><label>كود الطالب</label><input class="field" name="student_id" required autocomplete="off" placeholder="اكتب كود الطالب"></div><div class="free-field" style="grid-column:1/-1"><label>كلمة السر</label><input class="field" name="password" type="password" required autocomplete="off" placeholder="اكتب كلمة السر"></div></div><button class="btn free-submit" type="submit">إرسال طلب الحل المجاني ←</button></form></div>{% else %}<div class="panel" style="text-align:center;margin-top:8px;padding:30px 22px"><div style="font-size:34px;margin-bottom:12px">⏸️</div><h3 style="margin:0 0 12px;color:#8feaff">تم إغلاق الحل المجاني لفترة مؤقتة</h3><p class="muted" style="line-height:2;margin:0 0 18px">انضم إلى قناة FlexSolver لمتابعة أي تحديثات أو معرفة موعد إعادة فتح الحل المجاني.</p><a class="btn" href="https://t.me/flexsolver" target="_blank" rel="noopener">انضم إلى القناة ↗</a></div>{% endif %}<div class="panel free-activity hidden" id="free-activity" style="margin-top:18px"><div class="row"><b>نشاط الحل المجاني</b><span class="pill" id="live-status">في الانتظار</span></div><div class="stats"><div class="stat"><b id="queue-number">—</b><small>ترتيبك الحالي</small></div><div class="stat"><b id="progress-number">0%</b><small>التقدم</small></div><div class="stat"><b>{{queue_count}}</b><small>طلبات بالطابور</small></div></div><div class="progress-box"><i id="progress-bar"></i></div><label>حالة الحل والنتيجة</label><div class="result" id="live-result">بدأ دورك، جاري متابعة الحل…</div></div></div></section>
<section id="vip" class="section"><div class="row"><h2>الحل VIP</h2><span class="pill">15 جنيه للحل الواحد</span></div><div class="panel"><div class="row"><div><b>أولوية VIP قبل الطلبات المجانية المنتظرة</b><p class="muted">بعد قبول طلب الدفع، هيوصلك كود VIP عشوائي. احتفظ به؛ تقدر تستخدمه لاسترجاع رصيدك حتى لو الرابط اتغير.</p></div><div><span class="pill">المتبقي: {{remaining}} حلول</span></div></div>{% if remaining>0 %}<div class="notice">متاح لك {{remaining}} حلول VIP. استخدم زر فتح نافذة الحل.</div><button class="btn" type="button" onclick="openVip()">فتح نافذة حل VIP</button>{% else %}<div class="notice">اطلب حل أو باقة، وبعد موافقة الإدارة هيظهر لك كود VIP عشوائي.</div>{% endif %}<button class="btn secondary" type="button" onclick="openVipKey()" style="margin-top:10px">عندي كود VIP — استرجاع الرصيد</button></div>
<div class="panel" style="margin-top:14px"><div class="row"><b>طلب حل منفرد</b><span class="pill">Vodafone Cash</span></div><p class="muted">حوّل 15 جنيه على الرقم التالي، وبعدها اكتب رقم الموبايل اللي حولت منه.</p><h2 style="color:#48d8ef;direction:ltr;text-align:right;margin:8px 0 16px">{{phone}}</h2><form method="post" action="/payment"><input type="hidden" name="kind" value="single"><label>رقم الموبايل اللي حولت منه</label><input class="field" name="sender_phone" required inputmode="tel" pattern="[0-9+ ]{8,16}"><button class="btn" type="submit">إنشاء طلب — 15 جنيه</button></form></div>
<div class="section"><h2>باقات VIP</h2><p class="muted">اختار الباقة المناسبة، وهتظهر نافذة تأكيد الدفع.</p><div class="package-grid">{% for count,price in packages.items() %}<button class="package" type="button" onclick="choosePack({{count}},{{price}})"><div class="muted">باقة VIP</div><strong>{{count}}</strong> <span>حلول</span><div class="price">{{price}} جنيه</div></button>{% endfor %}</div></div><div class="section"><h3>حالة طلبات VIP</h3>{% for r in payment_requests %}<div class="history"><div class="row"><b>طلب #{{r['id']}} — {{r['package_count']}} حل</b><span class="pill">{{'مقبول' if r['status']=='approved' else ('مرفوض' if r['status']=='rejected' else 'قيد المراجعة')}}</span></div>{% if r['status']=='approved' and r['issued_code'] %}<small class="muted" data-auto-vip-code="{{r['id']}}">تم قبول طلبك — جاري إظهار كود VIP تلقائيًا.</small>{% elif r['status']=='approved' %}<small class="muted">تم إصدار كود VIP لهذا الطلب.</small>{% endif %}</div>{% else %}<p class="muted">لا توجد طلبات VIP حتى الآن.</p>{% endfor %}</div></div></section>
<section class="section"><h2>طلباتك الأخيرة</h2><p class="muted">رصيد حلول VIP المتبقية: <b>{{remaining}}</b> — طلبات الدفع المعلقة: {{pending}}</p>{% for j in jobs %}<div class="history" data-job="{{j['id']}}"><div class="row"><b>{{j['student_id']}}</b><span class="pill job-status">{{j['status']}}</span></div><small class="muted job-progress">{{j['progress'] or 'في انتظار التحديث'}}</small></div>{% else %}<p class="muted">لسه مفيش طلبات.</p>{% endfor %}</section></main><footer class="footer">FLEX SOLVER • <a href="https://t.me/flexsolver" style="color:#39c9ed">جروب تيليجرام</a></footer>
<div class="modal hidden" id="package-pay-modal" role="dialog" aria-modal="true" aria-labelledby="paytitle"><div class="modal-card payment-modal-card"><div class="row"><h2 id="paytitle">طلب باقة VIP</h2><button class="close" type="button" onclick="closePackModal()">إغلاق ✕</button></div><div class="notice">حوّل المبلغ المطلوب على رقم فودافون كاش التالي، ثم اكتب رقم الموبايل الذي حوّلت منه.</div><div class="transfer-number" dir="ltr">01030814309</div><div class="muted" id="pack-summary">اختر باقة للمتابعة</div><form method="post" action="/payment" id="package-pay-form"><input type="hidden" name="kind" value="package"><input type="hidden" name="package_count" id="packcount" value="5"><label for="sender-phone-package">رقم الموبايل اللي حوّلت منه</label><input class="field" id="sender-phone-package" name="sender_phone" required inputmode="tel" pattern="[0-9+ ]{8,16}" placeholder="01xxxxxxxxx"><button class="btn payment-submit" type="submit" id="paybtn">إرسال طلب الباقة</button><div class="payment-wait hidden" id="payment-wait"><span class="loading-spinner"></span><b>جاري تنفيذ الطلب…</b><small>بنرسل طلب الدفع للمراجعة، من فضلك انتظر.</small></div></form></div></div>
{% if remaining>0 %}<div class="modal hidden" id="vip-modal"><div class="modal-card"><div class="row"><h2>حل VIP — رصيدك {{remaining}} حلول</h2><button class="close" type="button" onclick="closeVip()">إغلاق ✕</button></div><div class="notice">أدخل بيانات كل حل تريد تشغيله. لو الباقة 5 ستجد 5 خانات. يتم خصم الحل الناجح فقط، وأي محاولة تفشل لا تخصم من رصيدك.</div><form method="post" action="/solve"><input type="hidden" name="mode" value="single"><label>المنصة / المادة لكل الحلول</label><select class="field" name="platform"><option value="js">JavaScript</option><option value="python">Python</option><option value="spx">الثقافة المالية</option></select><div style="display:grid;gap:12px">{% for n in range(remaining) %}<div class="history"><b>الحل رقم {{n+1}}</b><label>كود الطالب</label><input class="field" name="student_id" autocomplete="off" placeholder="كود الطالب رقم {{n+1}}"><label>كلمة السر</label><input class="field" name="password" type="password" autocomplete="off" placeholder="كلمة السر"></div>{% endfor %}</div><button class="btn" type="submit">بدء الحلول المحددة ({{remaining}} كحد أقصى)</button></form></div></div>{% endif %}
<div class="modal hidden" id="vip-key-modal" role="dialog" aria-modal="true"><div class="modal-card"><div class="row"><h2>دخول VIP</h2><button class="close" type="button" onclick="closeVipKey()">إغلاق ✕</button></div><div class="notice">اكتب كود VIP العشوائي الذي استلمته بعد قبول الدفع. الكود هو كلمة مرور VIP الخاصة بك. احتفظ به ولا تشاركه؛ فهو يسترجع رصيدك وسجلّك حتى لو فتحت الموقع من رابط أو جهاز آخر.</div><form method="post" action="/vip/redeem"><label>كود VIP</label><input class="field" name="vip_code" required autocomplete="off" placeholder="FLEX-XXXX-XXXX-XXXX"><button class="btn" type="submit">تفعيل واسترجاع الرصيد</button></form></div></div>
<div class="modal hidden" id="vip-code-result-modal" role="dialog" aria-modal="true"><div class="modal-card"><div class="row"><h2>كود VIP الخاص بك</h2><button class="close" type="button" onclick="document.getElementById('vip-code-result-modal').classList.add('hidden')">إغلاق ✕</button></div><div class="notice">تم قبول طلبك! ده كود VIP الخاص بك. احفظه لاسترجاع رصيدك لو فتحت الموقع من رابط أو جهاز آخر.</div><div class="transfer-number" id="issued-vip-code" dir="ltr"></div><button class="btn" type="button" onclick="copyVipCode()">نسخ الكود</button></div></div>
<script>
function continueToSite(){try{localStorage.setItem('flexsolver_join_gate_done','1')}catch(e){}document.getElementById('join-gate').classList.add('hidden')}window.addEventListener('DOMContentLoaded',()=>{let done=false;try{done=localStorage.getItem('flexsolver_join_gate_done')==='1'}catch(e){}if(!done)document.getElementById('join-gate').classList.remove('hidden')});
let activeJob=null;function openVip(){const m=document.getElementById('vip-modal');if(m)m.classList.remove('hidden')}function closeVip(){const m=document.getElementById('vip-modal');if(m)m.classList.add('hidden')}function openVipKey(){document.getElementById('vip-key-modal').classList.remove('hidden')}function closeVipKey(){document.getElementById('vip-key-modal').classList.add('hidden')}async function claimVipCode(id){try{const fd=new FormData();fd.append('request_id',id);const r=await fetch('/vip/claim-code',{method:'POST',body:fd});const d=await r.json();if(!r.ok)throw new Error(d.error||'تعذر استلام الكود');document.getElementById('issued-vip-code').textContent=d.code;try{localStorage.setItem('flex_last_vip_code',d.code)}catch(e){}document.getElementById('vip-code-result-modal').classList.remove('hidden')}catch(e){alert(e.message)}}function copyVipCode(){const v=document.getElementById('issued-vip-code').textContent;navigator.clipboard?.writeText(v).then(()=>alert('تم نسخ كود VIP')).catch(()=>alert('انسخ الكود يدويًا'))}function choosePack(n,p){document.getElementById('packcount').value=n;document.getElementById('paytitle').textContent='طلب باقة '+n+' حلول';document.getElementById('pack-summary').textContent='الباقة: '+n+' حلول — الإجمالي: '+p+' جنيه';document.getElementById('paybtn').textContent='إرسال طلب الباقة — '+p+' جنيه';document.getElementById('package-pay-modal').classList.remove('hidden');document.getElementById('sender-phone-package').focus()}function closePackModal(){document.getElementById('package-pay-modal').classList.add('hidden')}async function initFlexDevice(){try{const existing=document.cookie.split('; ').find(x=>x.startsWith('flex_device='));let id=existing?decodeURIComponent(existing.slice('flex_device='.length)):localStorage.getItem('flex_device_id');if(!id){id=(crypto.randomUUID?crypto.randomUUID():('flex-'+Date.now()+'-'+Math.random().toString(36).slice(2)+Math.random().toString(36).slice(2)))}localStorage.setItem('flex_device_id',id);if(!existing){const cookie='flex_device='+encodeURIComponent(id)+'; Max-Age=31536000; Path=/; SameSite=Lax'+(location.protocol==='https:'?'; Secure':'');document.cookie=cookie;location.reload();return false}return true}catch(e){console.warn('Device save unavailable',e);return true}}
async function autoClaimApprovedCodes(){const ids=[...document.querySelectorAll('[data-auto-vip-code]')].map(x=>x.dataset.autoVipCode);if(!ids.length)return;const codes=[];for(const id of ids){try{const fd=new FormData();fd.append('request_id',id);const r=await fetch('/vip/claim-code',{method:'POST',body:fd});const d=await r.json();if(r.ok&&d.code)codes.push(d.code)}catch(e){console.warn('VIP code claim failed',e)}}if(codes.length){document.getElementById('issued-vip-code').textContent=codes.join('\n');try{localStorage.setItem('flex_last_vip_codes',JSON.stringify(codes));localStorage.setItem('flex_last_vip_code',codes[codes.length-1])}catch(e){}document.getElementById('vip-code-result-modal').classList.remove('hidden')}}
document.addEventListener('DOMContentLoaded',async()=>{const deviceReady=await initFlexDevice();if(deviceReady)await autoClaimApprovedCodes();const f=document.getElementById('package-pay-form');if(f)f.addEventListener('submit',()=>{const b=document.getElementById('paybtn');b.disabled=true;b.textContent='جارٍ الإرسال…';document.getElementById('payment-wait').classList.remove('hidden')})});
let vipAvailable={{remaining}};const cards=[...document.querySelectorAll('[data-job]')];if(cards.length){activeJob=cards[0].dataset.job;pollJob()}watchVip();async function watchVip(){try{const r=await fetch('/account-status');if(r.ok){const d=await r.json();if(d.remaining!==vipAvailable){location.reload();return}}}catch(e){}setTimeout(watchVip,4000)}async function pollJob(){if(!activeJob)return;try{const r=await fetch('/status/'+activeJob);if(r.ok){const d=await r.json();const card=document.querySelector('[data-job="'+activeJob+'"]');if(card){card.querySelector('.job-status').textContent=d.status;card.querySelector('.job-progress').textContent=d.progress||''}const activity=document.getElementById('free-activity');if(activity&&['running','completed','failed'].includes(d.status))activity.classList.remove('hidden');document.getElementById('live-status').textContent=d.status;document.getElementById('live-result').textContent=d.progress||'';document.getElementById('queue-number').textContent=d.mode==='single'?'VIP':(d.queue_position?('#'+d.queue_position):'—');if(d.status==='completed'){document.getElementById('progress-number').textContent='100%';document.getElementById('progress-bar').style.width='100%'}else if(d.status==='running'){document.getElementById('progress-number').textContent='جاري';document.getElementById('progress-bar').style.width='65%'}else if(d.status==='failed'){document.getElementById('progress-number').textContent='فشل';document.getElementById('progress-bar').style.width='0%'}else{document.getElementById('progress-number').textContent=d.mode==='single'?'VIP — أولوية مباشرة':'في طابور المجاني';document.getElementById('progress-bar').style.width='5%'}if(d.status==='queued'||d.status==='running')setTimeout(pollJob,2500)}}catch(e){setTimeout(pollJob,5000)}}
</script></body></html>'''

ADMIN = r'''<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>FLEX Admin</title><style>body{background:#080b15;color:#fff;font-family:Tahoma;padding:25px;max-width:1100px;margin:auto}.box{background:#12182a;border:1px solid #30384d;border-radius:16px;padding:20px;margin:14px 0}input,button{padding:12px;border-radius:9px;border:1px solid #39445e;background:#090e1a;color:white;margin:5px}button{cursor:pointer;background:#6457dc}.row{display:flex;justify-content:space-between;gap:15px;flex-wrap:wrap}.muted{color:#aab4c9}a{color:#4ad5f1}</style></head><body><h1>لوحة تحكم FLEX</h1><p><a href="/">العودة للموقع</a></p>{% if not logged %}<div class="box"><h3>دخول الأدمن</h3><form method="post"><input type="password" name="password" placeholder="كلمة مرور الأدمن" required><button>دخول</button></form></div>{% else %}<div class="box"><div class="row"><h3>الحل المجاني: {{'مفتوح' if free else 'مغلق'}}</h3><form method="post" action="/admin/toggle"><button>{{'غلق الحل المجاني' if free else 'فتح الحل المجاني'}}</button></form></div><p class="muted">طلبات VIP لها أولوية على الطلبات المجانية المنتظرة. المحرك يشغّل عملية واحدة في كل مرة لحماية بيانات العملاء.</p></div><h2>طلبات الدفع المعلقة</h2>{% for r in requests %}<div class="box"><div class="row"><div><b>#{{r['id']}} — {{'حل واحد' if r['kind']=='single' else 'باقة '+(r['package_count']|string)+' حل'}}</b><p>المبلغ: {{r['amount']}} جنيه</p><p>رقم المحوّل: {{r['sender_phone']}}</p><small class="muted">UID: {{r['uid']}} | {{r['created_at']}}</small></div><div><form method="post" action="/admin/decision"><input type="hidden" name="id" value="{{r['id']}}"><button name="decision" value="approve">قبول</button><button name="decision" value="reject">رفض</button></form></div></div></div>{% else %}<p class="muted">لا توجد طلبات معلقة.</p>{% endfor %}<h2>آخر طلبات الحل</h2>{% for j in jobs %}<div class="box"><b>{{j['student_id']}}</b> — {{j['status']}}<p class="muted">{{j['progress'] or ''}}</p></div>{% endfor %}<form method="post" action="/admin/logout"><button>تسجيل خروج</button></form>{% endif %}</body></html>'''

@app.get('/health')
def health():
    return jsonify({'ok': True, 'service': 'FLEX SOLVER'})

@app.get('/account')
def account():
    return redirect(url_for('home'))

@app.get('/')
def home():
    uid=get_uid(); row,pending,jobs=user_info(uid)
    jobs_view=[]
    for job in jobs:
        item=dict(job)
        if item['status']=='queued':
            if item.get('mode') == 'single':
                item['progress']='طلب VIP له أولوية ويتجاوز طابور الحل المجاني.'
            else:
                item['progress']=f"ترتيبك الحالي في الطابور: رقم {queue_position(item['id'])}"
        jobs_view.append(item)
    with conn() as c:
        queue_count=c.execute("SELECT COUNT(*) n FROM jobs WHERE status='queued'").fetchone()['n']
        active_count=c.execute("SELECT COUNT(*) n FROM jobs WHERE status='running'").fetchone()['n']
        completed_count=c.execute("SELECT COUNT(*) n FROM jobs WHERE status='completed'").fetchone()['n']
        payment_requests=c.execute('SELECT id,kind,package_count,amount,status,created_at,issued_code FROM payment_requests WHERE uid=? ORDER BY id DESC LIMIT 10',(uid,)).fetchall()
    return render_template_string(INDEX,free=free_open(),packages=PACKAGES,phone=TRANSFER_PHONE,remaining=row['remaining'],pending=pending,jobs=jobs_view,queue_count=queue_count,active_count=active_count,completed_count=completed_count,payment_requests=payment_requests)

@app.post('/payment')
def payment():
    uid=get_uid(); kind=request.form.get('kind','single'); count=1
    if kind=='package':
        try: count=int(request.form.get('package_count','0'))
        except: count=0
        if count not in PACKAGES: return 'باقة غير صالحة',400
        amount=PACKAGES[count]
    else: kind='single'; amount=SINGLE_PRICE
    phone=''.join(ch for ch in request.form.get('sender_phone','') if ch.isdigit() or ch=='+')
    if len(phone)<8 or len(phone)>16: return 'رقم التحويل غير صحيح',400
    with conn() as c:
        c.execute('INSERT INTO payment_requests(uid,kind,package_count,amount,sender_phone,created_at) VALUES(?,?,?,?,?,?)',(uid,kind,count,amount,phone,datetime.utcnow().isoformat()))
    flash('تم إنشاء طلب الدفع، وهيظهر للأدمن للمراجعة.')
    return redirect(url_for('home'))

@app.post('/solve')
def solve():
    uid=get_uid(); mode=request.form.get('mode','free'); platform=request.form.get('platform')
    if mode not in ('free','single'): return 'نوع الحل غير صحيح',400
    if platform not in ('js','python','spx'): return 'المنصة غير صحيحة',400
    submitted=[]
    if mode=='single':
        ids=request.form.getlist('student_id'); passwords=request.form.getlist('password')
        if len(ids)!=len(passwords): return 'تأكد من إدخال كود وكلمة سر لكل حل.',400
        
        if any((sid.strip() or pw) and not (sid.strip() and pw) for sid,pw in zip(ids,passwords)):
            return 'كل حل لازم يكون له كود طالب وكلمة سر معاً.',400
        submitted=[(sid.strip(),pw) for sid,pw in zip(ids,passwords) if sid.strip() and pw]
        if not submitted: return 'أدخل بيانات حل واحد على الأقل.',400
    else:
        student=request.form.get('student_id','').strip(); password=request.form.get('password','')
        if not student or not password: return 'بيانات ناقصة أو غير صحيحة',400
        submitted=[(student,password)]
    now=datetime.utcnow().isoformat(); queued=[]
    with conn() as c:
        row=c.execute('SELECT * FROM users WHERE uid=?',(uid,)).fetchone()
        if mode=='free' and not free_open(): return 'الحل المجاني مغلق حالياً',403
        pending_total=c.execute("SELECT COUNT(*) n FROM jobs WHERE status IN ('queued','running')").fetchone()['n']
        if int(pending_total) + len(submitted) > MAX_PENDING_JOBS:
            return 'الضغط الحالي مرتفع. حاول مرة أخرى بعد انتهاء بعض الطلبات.',429
        if mode=='single':
            reserved=c.execute("SELECT COUNT(*) n FROM jobs WHERE uid=? AND mode='single' AND status IN ('queued','running')",(uid,)).fetchone()['n']
            available=max(0,int(row['remaining'])-int(reserved))
            if len(submitted)>available:
                return f'المتاح لك حالياً {available} حلول فقط. انتظر انتهاء الطلبات الحالية أو راجع رصيدك.',403
        else:
            exists=c.execute("SELECT id FROM jobs WHERE uid=? AND status IN ('queued','running')",(uid,)).fetchone()
            if exists: return 'لديك طلب حل قيد الانتظار بالفعل. انتظر انتهاءه أولاً.',409
        for student,password in submitted:
            cur=c.execute("INSERT INTO jobs(uid,student_id,platform,status,progress,created_at,mode) VALUES(?,?,?,'queued',?,?,?)",(uid,student,platform,'طلبك في الطابور',now,mode))
            queued.append((cur.lastrowid,student,password))
    for job_id,student,password in queued:
        JOB_QUEUE.put((0 if mode=='single' else 1, job_id,uid,student,password,platform,mode))
    if mode=='single': flash(f'تم إرسال {len(queued)} طلب VIP. سيتم خصم المحاولات الناجحة فقط؛ الفاشل لا يخصم.')
    return redirect(url_for('home'))

@app.get('/account-status')
def account_status():
    uid=get_uid()
    with conn() as c:
        row=c.execute("SELECT remaining FROM users WHERE uid=?",(uid,)).fetchone()
    return jsonify({"remaining": int(row['remaining'] if row else 0)})

@app.get('/status/<int:job_id>')
def status(job_id):
    uid=get_uid()
    with conn() as c: r=c.execute('SELECT status,progress FROM jobs WHERE id=? AND uid=?',(job_id,uid)).fetchone()
    if not r:return jsonify({'error':'not found'}),404
    result=dict(r)
    with conn() as c:
        mode_row=c.execute('SELECT mode FROM jobs WHERE id=? AND uid=?',(job_id,uid)).fetchone()
    result['mode']=mode_row['mode'] if mode_row else 'free'
    result['queue_position']=queue_position(job_id)
    return jsonify(result)

@app.post('/vip/redeem')
def vip_redeem():
    raw=(request.form.get('vip_code') or '').strip().upper().replace(' ','')
    code_hash=hashlib.sha256(raw.encode('utf-8')).hexdigest() if raw else ''
    with conn() as c:
        row=c.execute('SELECT uid FROM vip_codes WHERE code_hash=? AND revoked=0',(code_hash,)).fetchone()
        if not row:
            flash('كود VIP غير صحيح أو تم إيقافه.')
            return redirect(url_for('home')+'#vip')
        uid=row['uid']
        c.execute('INSERT OR IGNORE INTO users(uid,created_at) VALUES(?,?)',(uid,datetime.utcnow().isoformat()))
    session.clear(); session['uid']=uid; session.permanent=True
    device_token=(request.cookies.get('flex_device') or '').strip()
    if 20 <= len(device_token) <= 100:
        device_hash=hashlib.sha256(device_token.encode('utf-8')).hexdigest(); now=datetime.utcnow().isoformat()
        with conn() as c:
            c.execute('''INSERT INTO devices(device_hash,uid,created_at,last_seen) VALUES(?,?,?,?)
                         ON CONFLICT(device_hash) DO UPDATE SET uid=excluded.uid,last_seen=excluded.last_seen''',(device_hash,uid,now,now))
    flash('تم تفعيل كود VIP بنجاح. رصيدك وسجل طلباتك رجعوا واتربطوا بهذا الجهاز.')
    return redirect(url_for('home')+'#vip')

@app.post('/vip/claim-code')
def vip_claim_code():
    uid=get_uid()
    try: rid=int(request.form.get('request_id','0'))
    except: return jsonify({'error':'طلب غير صالح'}),400
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        r=c.execute('SELECT issued_code,status FROM payment_requests WHERE id=? AND uid=?',(rid,uid)).fetchone()
        if not r or r['status']!='approved' or not r['issued_code']:
            return jsonify({'error':'الكود تم استلامه بالفعل أو الطلب غير مقبول بعد.'}),404
        code=r['issued_code']
        c.execute('UPDATE payment_requests SET issued_code=NULL WHERE id=? AND uid=?',(rid,uid))
    return jsonify({'code':code})

@app.route('/admin',methods=['GET','POST'])
def admin():
    if request.method=='POST' and 'password' in request.form:
        if secrets.compare_digest(request.form.get('password',''),ADMIN_PASSWORD): session['admin']=True
        else: flash('كلمة المرور غير صحيحة')
        return redirect('/admin')
    logged=bool(session.get('admin'))
    with conn() as c:
        reqs=c.execute("SELECT * FROM payment_requests WHERE status='pending' ORDER BY id DESC").fetchall() if logged else []
        jobs=c.execute('SELECT * FROM jobs ORDER BY id DESC LIMIT 30').fetchall() if logged else []
    return render_template_string(ADMIN,logged=logged,free=free_open(),requests=reqs,jobs=jobs)

@app.post('/admin/toggle')
def toggle():
    if not session.get('admin'): return redirect('/admin')
    with conn() as c: c.execute("UPDATE settings SET value=? WHERE key='free_open'",('0' if free_open() else '1',))
    return redirect('/admin')

@app.post('/admin/decision')
def decision():
    if not session.get('admin'): return redirect('/admin')
    rid=request.form.get('id'); decision=request.form.get('decision')
    with conn() as c:
        r=c.execute("SELECT * FROM payment_requests WHERE id=? AND status='pending'",(rid,)).fetchone()
        if not r:return redirect('/admin')
        if decision=='approve':
            grant=1 if r['kind']=='single' else int(r['package_count'])
            # One permanent VIP access code per approved payment; store only its hash for authentication.
            alphabet='ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
            raw_code='FLEX-'+'-'.join(''.join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))
            code_hash=hashlib.sha256(raw_code.encode('utf-8')).hexdigest()
            c.execute('INSERT INTO vip_codes(uid,code_hash,package_count,created_at) VALUES(?,?,?,?)',(r['uid'],code_hash,grant,datetime.utcnow().isoformat()))
            c.execute('UPDATE users SET remaining=remaining+?, package_limit=package_limit+? WHERE uid=?',(grant,grant,r['uid']))
            c.execute("UPDATE payment_requests SET status='approved',decided_at=?,issued_code=? WHERE id=?",(datetime.utcnow().isoformat(),raw_code,rid))
        else:c.execute("UPDATE payment_requests SET status='rejected',decided_at=? WHERE id=?",(datetime.utcnow().isoformat(),rid))
    return redirect('/admin')

@app.post('/admin/logout')
def admin_logout(): session.pop('admin',None); return redirect('/admin')

# One worker serializes free/VIP jobs. The exact supplied solver functions are reused.
def worker():
    while True:
        priority,job_id,uid,student,password,platform,mode=JOB_QUEUE.get()
        uid_num=int(uid[:14],16)
        app.config.setdefault('NUM_TO_UID',{})[str(uid_num)]=uid
        try:
            with conn() as c:c.execute("UPDATE jobs SET status='running',progress='بدأ تسجيل الدخول...',finished_at=NULL WHERE id=?",(job_id,))
            solver.USERS[uid_num]={'running':True,'queued':False,'vip_unlocked':False}
            solver.DB.setdefault('credits',{})[str(uid_num)]='max'
            solver.save_db(solver.DB)
            success_before=int(solver.DB.get('success',0) or 0)
            failed_before=int(solver.DB.get('failed',0) or 0)
            if platform=='js': solver.run_qureo_tool(uid_num,job_id,student,password,'javascript_ar','javascript_final_db.json','JavaScript')
            elif platform=='python': solver.run_qureo_tool(uid_num,job_id,student,password,'python_short_ar','max.json','Python')
            else: solver.run_spx_tool(uid_num,job_id,student,password)
            success_after=int(solver.DB.get('success',0) or 0)
            failed_after=int(solver.DB.get('failed',0) or 0)
            with conn() as c:
                current=c.execute('SELECT progress FROM jobs WHERE id=?',(job_id,)).fetchone()
                p=current['progress'] if current else ''
                success=(success_after > success_before and failed_after == failed_before)
                if success:
                    c.execute("UPDATE jobs SET status='completed',finished_at=? WHERE id=?",(datetime.utcnow().isoformat(),job_id))
                    if mode=='single':
                        row=c.execute('SELECT remaining,used_students FROM users WHERE uid=?',(uid,)).fetchone()
                        c.execute('UPDATE users SET remaining=MAX(remaining-1,0) WHERE uid=?',(uid,))
                else:
                    c.execute("UPDATE jobs SET status='failed',progress=CASE WHEN COALESCE(progress,'')='' THEN 'لم يكتمل الحل — لم يتم خصم أي محاولة.' ELSE progress || '\nلم يكتمل الحل — لم يتم خصم أي محاولة.' END,finished_at=? WHERE id=?",(datetime.utcnow().isoformat(),job_id))
            solver.USERS[uid_num]['running']=False
        except Exception as e:
            logging.exception('solve job failed')
            with conn() as c:c.execute("UPDATE jobs SET status='failed',progress=?,finished_at=? WHERE id=?",('فشل الحل ولم يتم خصم أي محاولة. '+str(e)[:900],datetime.utcnow().isoformat(),job_id))
        finally:
            try:
                if uid_num in solver.USERS:
                    solver.USERS[uid_num]['running']=False
            except Exception:
                pass
            app.config.get('NUM_TO_UID', {}).pop(str(uid_num), None)
            JOB_QUEUE.task_done()

@app.before_request
def start_worker():
    global WORKER_STARTED
    with WORKER_LOCK:
        if not WORKER_STARTED:
            threading.Thread(target=worker,daemon=True).start(); WORKER_STARTED=True

if __name__=='__main__':
    if not ADMIN_PASSWORD:
        raise SystemExit('Set ADMIN_PASSWORD before starting FLEX SOLVER. Use RUN_WEBSITE.bat.')
    app.run(host='0.0.0.0',port=int(os.getenv('PORT','5000')),debug=False)
