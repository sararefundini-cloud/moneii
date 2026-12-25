"""Local-demo authentication: PBKDF2 password hashes, random session tokens (stored hashed), roles, login lockout.
Not production-grade: no HTTPS/Secure cookie, MFA, password reset or identity provider."""
import hashlib, hmac, secrets, time

TTL, LOCK_AFTER, LOCK_SECONDS, ITER = 8 * 3600, 5, 300, 200_000
FAILS = {}  # username -> (consecutive failures, last failure time); in memory only

class AuthError(Exception):
    def __init__(self, msg, status=401): super().__init__(msg); self.status = status

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + '$' + hashlib.pbkdf2_hmac('sha256', pw.encode(), salt, ITER).hex()

def check_pw(pw, stored):
    salt, digest = stored.split('$')
    return hmac.compare_digest(hashlib.pbkdf2_hmac('sha256', pw.encode(), bytes.fromhex(salt), ITER).hex(), digest)

DUMMY = hash_pw('not-a-real-password')  # so unknown usernames cost the same time as wrong passwords
_sha = lambda tok: hashlib.sha256(tok.encode()).hexdigest()

def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS users(
      username TEXT PRIMARY KEY, display TEXT NOT NULL, role TEXT NOT NULL,
      tenant_id TEXT NOT NULL DEFAULT 'demo-co', pw TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS sessions(
      token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
      tenant_id TEXT NOT NULL DEFAULT 'demo-co', expires REAL NOT NULL
    );''')
    user_columns = {row[1] for row in db.execute('PRAGMA table_info(users)')}
    if 'tenant_id' not in user_columns:
        db.execute(
            "ALTER TABLE users ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'demo-co'"
        )
    session_columns = {row[1] for row in db.execute('PRAGMA table_info(sessions)')}
    if 'tenant_id' not in session_columns:
        db.execute(
            "ALTER TABLE sessions ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'demo-co'"
        )
        db.execute('''UPDATE sessions SET tenant_id = (
            SELECT tenant_id FROM users WHERE users.username = sessions.username
        ) WHERE EXISTS (SELECT 1 FROM users WHERE users.username = sessions.username)''')

    creds = {}
    if db.execute('SELECT count(*) FROM users').fetchone()[0] == 0:
        for u, d, r in (('pat', 'Pat (HR staff)', 'hr_staff'), ('sam', 'Sam (approver)', 'approver'), ('admin', 'Admin', 'admin')):
            creds[u] = secrets.token_urlsafe(9)
            db.execute(
                'INSERT INTO users(username,display,role,tenant_id,pw) VALUES(?,?,?,?,?)',
                (u, d, r, 'demo-co', hash_pw(creds[u])),
            )
    return creds  # one-time random passwords, printed at first run and never stored in plaintext

def login(db, username, password):
    if not isinstance(username, str) or not isinstance(password, str) or len(username) > 50 or len(password) > 200:
        raise AuthError('Invalid username or password')
    key, now = username.strip().lower(), time.time()
    n, last = FAILS.get(key, (0, 0))
    if now - last >= LOCK_SECONDS: n = 0
    if n >= LOCK_AFTER: raise AuthError('Too many failed attempts; try again in a few minutes', 429)
    row = db.execute('SELECT * FROM users WHERE username=?', (key,)).fetchone()
    ok = check_pw(password, row['pw'] if row else DUMMY)
    if not (row and ok):
        if len(FAILS) > 1000: FAILS.clear()
        FAILS[key] = (n + 1, now)
        raise AuthError('Invalid username or password')
    FAILS.pop(key, None)
    token = secrets.token_urlsafe(32)
    db.execute('DELETE FROM sessions WHERE expires<?', (now,))
    db.execute(
        'INSERT INTO sessions(token_hash,username,tenant_id,expires) VALUES(?,?,?,?)',
        (_sha(token), key, row['tenant_id'], now + TTL),
    )
    return token, {
        'username': key,
        'display': row['display'],
        'role': row['role'],
        'tenant_id': row['tenant_id'],
    }

def user_for(db, token):
    row = db.execute('''SELECT u.username,u.display,u.role,u.tenant_id
        FROM sessions s JOIN users u
          ON u.username=s.username AND u.tenant_id=s.tenant_id
        WHERE s.token_hash=? AND s.expires>?''', (_sha(token), time.time())).fetchone()
    return dict(row) if row else None

def logout(db, token): db.execute('DELETE FROM sessions WHERE token_hash=?', (_sha(token),))
