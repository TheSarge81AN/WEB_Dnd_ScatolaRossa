import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from web_auth import PRESENCE_TTL_SECONDS, WebAuthStore


SCENARIO = r"""
import hashlib
import json
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import dnd_web as web

owner = web.AUTH_STORE.authenticate('owner', 'Owner-password-123')
player = web.AUTH_STORE.add_user('player', 'Player-password-123')
_, hero = web.game.normalizza_personaggio_json('PresenceOwnerHero', {})
_, visitor = web.game.normalizza_personaggio_json('PresenceVisitorHero', {})
web.DB.salva_personaggio(hero)
web.DB.salva_personaggio(visitor)
web.AUTH_STORE.claim_character(owner['id'], hero['nome'])
web.AUTH_STORE.claim_character(player['id'], visitor['nome'])
for adventure_id in ('online-test', 'no-owner'):
	web.DB.salva_metadati_avventura({
		'id': adventure_id, 'titolo': adventure_id, 'eroe': hero['nome'],
		'party': [hero['nome']], 'storia': []
	})
web.AUTH_STORE.add_adventure_owner(owner['id'], 'online-test')
web.AUTH_STORE.add_member(owner['id'], 'online-test')

with web.ThreadingHTTPServer(('127.0.0.1', 0), web.WebHandler) as server:
	thread = threading.Thread(target=server.serve_forever, daemon=True)
	thread.start()
	def request(path, cookie='', data=None):
		headers = {'Cookie': cookie}
		payload = None
		if data is not None:
			headers['Content-Type'] = 'application/json'
			payload = json.dumps(data).encode()
		req = Request(f'http://127.0.0.1:{server.server_port}{path}', payload, headers)
		try:
			response = urlopen(req, timeout=5)
		except HTTPError as exc:
			response = exc
		with response:
			return response.status, json.load(response), response.headers.get('Set-Cookie', '').split(';')[0]
	try:
		_, _, player_cookie = request('/api/login', data={'username': 'player', 'password': 'Player-password-123'})
		status, state, _ = request('/api/state', player_cookie)
		assert status == 200 and not state['adventures'], state['adventures']
		status, response, _ = request('/api/join', player_cookie, {'adventure_id': 'online-test', 'character': visitor['nome']})
		assert status == 409 and 'non è online' in response['error'], response
		_, _, owner_cookie = request('/api/login', data={'username': 'owner', 'password': 'Owner-password-123'})
		_, _, owner_cookie2 = request('/api/login', data={'username': 'owner', 'password': 'Owner-password-123'})
		_, state, _ = request('/api/state', player_cookie)
		assert [a['id'] for a in state['adventures']] == ['online-test'], state['adventures']
		request('/api/logout', owner_cookie, {})
		assert web.AUTH_STORE.is_adventure_owner_online('online-test')
		token = owner_cookie2.split('=', 1)[1]
		token_hash = hashlib.sha256(token.encode()).hexdigest()
		with web.AUTH_STORE._connect() as conn:
			conn.execute('UPDATE web_sessions SET last_seen_at = ? WHERE token_hash = ?',
						 (int(time.time()) - web.web_auth.PRESENCE_TTL_SECONDS, token_hash))
		_, state, _ = request('/api/state', player_cookie)
		assert not state['adventures'], state['adventures']
		status, response, _ = request('/api/join', player_cookie, {'adventure_id': 'online-test', 'character': visitor['nome']})
		assert status == 409 and 'non è online' in response['error'], response
		status, _, _ = request('/api/presence', owner_cookie2, {})
		assert status == 200
		status, response, _ = request('/api/join', player_cookie, {'adventure_id': 'online-test', 'character': visitor['nome']})
		assert status == 200 and response['ok'], response
		request('/api/logout', owner_cookie2, {})
		_, state, _ = request('/api/state', player_cookie)
		assert not state['adventures'], state['adventures']
		status, _, _ = request('/api/presence', owner_cookie2, {})
		assert status == 401
	finally:
		server.shutdown()
		thread.join()
		web.DB.chiudi()
"""


class TestWebPresence(unittest.TestCase):
	def test_existing_sessions_migrate_as_offline(self):
		with tempfile.TemporaryDirectory() as directory:
			path = os.path.join(directory, 'test.db')
			with closing(sqlite3.connect(path)) as conn:
				conn.execute('CREATE TABLE web_sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires_at INTEGER NOT NULL)')
				conn.execute('INSERT INTO web_sessions VALUES (?, ?, ?)', ('legacy', 1, 9999999999))
				conn.commit()
			store = WebAuthStore(path, os.path.join(directory, 'users.json'))
			with store._connect() as conn:
				row = conn.execute('SELECT last_seen_at FROM web_sessions WHERE token_hash = ?', ('legacy',)).fetchone()
			self.assertEqual(row['last_seen_at'], 0)
			self.assertEqual(PRESENCE_TTL_SECONDS, 90)

	def test_visibility_and_join_require_online_owner(self):
		with tempfile.TemporaryDirectory() as directory:
			Path(directory, 'utenti_web.json').write_text('{"users": []}', encoding='utf-8')
			env = os.environ.copy()
			env.pop('RENDER', None)
			env.pop('RENDER_SERVICE_ID', None)
			env.update(DND_DATA_DIR=directory, DB_LOCATION='local', WEB_USERNAME='owner',
					   DnD_USER_PASSWORD='Owner-password-123', GEMINI_API_KEY='fake-for-test')
			run = subprocess.run([sys.executable, '-B', '-c', SCENARIO], cwd=Path(__file__).resolve().parent,
								 env=env, capture_output=True, text=True, timeout=30)
		self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == '__main__':
	unittest.main()
