import http.client, json
def call(method, path, body=None, cookie=None, headers=None, include_headers=False):
    c = http.client.HTTPConnection('127.0.0.1', 8765, timeout=5)
    h = {'Content-Type': 'application/json'}
    if cookie: h['Cookie'] = cookie
    h.update(headers or {})
    payload = body if isinstance(body, (str, bytes)) else (
        None if body is None else json.dumps(body)
    )
    c.request(method, path, payload, h)
    r = c.getresponse(); raw = r.read()
    result = json.loads(raw) if raw[:1] in (b'{', b'[') else raw
    if include_headers:
        return r.status, dict(r.getheaders()), result
    return r.status, r.getheader('Set-Cookie'), result
def login(user, pw):
    st, cookie, _ = call('POST', '/api/login', {'username': user, 'password': pw})
    if st != 200: raise RuntimeError(f'login failed: {st}')
    return cookie.split(';')[0]
