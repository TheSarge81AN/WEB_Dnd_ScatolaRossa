import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCENARIO = r"""
import json
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import dnd_web as web

player = web.AUTH_STORE.add_user('player', 'Player-password-123')
for adventure_id in ('admin-offline', 'admin-no-owner', 'admin-empty'):
	web.DB.salva_metadati_avventura({
		'id': adventure_id, 'titolo': adventure_id, 'eroe': 'Eroe', 'party': ['Eroe']
	})
web.AUTH_STORE.add_adventure_owner(player['id'], 'admin-offline')
web.AUTH_STORE.add_member(player['id'], 'admin-offline')
web.AUTH_STORE.set_member_character(player['id'], 'admin-offline', 'Eroe')
with web.DB.conn:
	web.DB.conn.execute("INSERT INTO messaggi_storia (avventura_id, ruolo, testo, timestamp) VALUES (?, ?, ?, ?)",
						('admin-offline', 'user', 'Primo', '2020-01-02 03:04:05'))
	web.DB.conn.execute("INSERT INTO messaggi_storia (avventura_id, ruolo, testo, timestamp) VALUES (?, ?, ?, ?)",
						('admin-offline', 'model', 'Ultimo', '2021-06-07 08:09:10'))
	web.DB.conn.execute("INSERT INTO diario_note (avventura_id, testo) VALUES (?, ?)", ('admin-offline', 'Nota'))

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
		_, _, admin = request('/api/login', data={'username': 'admin', 'password': 'Admin-password-123'})
		_, _, user = request('/api/login', data={'username': 'player', 'password': 'Player-password-123'})
		request('/api/logout', user, {})
		_, _, user = request('/api/login', data={'username': 'player', 'password': 'Player-password-123'})
		with web.AUTH_STORE._connect() as conn:
			conn.execute('UPDATE web_sessions SET last_seen_at = 0 WHERE user_id = ?', (player['id'],))
		status, state, _ = request('/api/state', user)
		assert status == 200 and not any(a['id'] == 'admin-offline' for a in state['adventures'])
		status, data, _ = request('/api/admin', admin)
		assert status == 200, data
		adventures = {a['id']: a for a in data['adventures']}
		assert adventures['admin-offline']['ultimo_messaggio'] == '2021-06-07 08:09:10', adventures
		assert adventures['admin-empty']['ultimo_messaggio'] is None
		assert 'admin-no-owner' in adventures
		status, _, _ = request('/api/admin', user)
		assert status == 403
		status, _, _ = request('/api/admin/delete-adventure', user, {'adventure_id': 'admin-offline'})
		assert status == 403
		status, _, _ = request('/api/admin/delete-adventure', admin, {'adventure_id': ''})
		assert status == 400
		status, _, _ = request('/api/admin/delete-adventure', admin, {'adventure_id': 'unknown'})
		assert status == 404
		status, result, _ = request('/api/admin/delete-adventure', admin, {'adventure_id': 'admin-offline'})
		assert status == 200 and result['ok'], result
		assert 'admin-offline' not in web.DB.carica_tutte_avventure()
		assert 'admin-empty' in web.DB.carica_tutte_avventure()
		assert not web.AUTH_STORE.is_member(player['id'], 'admin-offline')
		assert web.AUTH_STORE.member_character(player['id'], 'admin-offline') is None
		assert not web.AUTH_STORE.is_adventure_owner(player['id'], 'admin-offline')
		assert web.DB.conn.execute('SELECT COUNT(*) AS n FROM messaggi_storia WHERE avventura_id = ?', ('admin-offline',)).fetchone()['n'] == 0
		assert web.DB.conn.execute('SELECT COUNT(*) AS n FROM diario_note WHERE avventura_id = ?', ('admin-offline',)).fetchone()['n'] == 0
		status, _, _ = request('/api/admin/delete-adventure', admin, {'adventure_id': 'admin-no-owner'})
		assert status == 200
		status, data, _ = request('/api/admin', admin)
		assert status == 200 and not any(a['id'] in ('admin-offline', 'admin-no-owner') for a in data['adventures'])
	finally:
		server.shutdown()
		thread.join()
		web.DB.chiudi()
"""


class TestWebAdminAdventures(unittest.TestCase):
	def test_list_and_delete_individual_adventures(self):
		with tempfile.TemporaryDirectory() as directory:
			Path(directory, 'utenti_web.json').write_text('{"users": []}', encoding='utf-8')
			env = os.environ.copy()
			env.pop('RENDER', None)
			env.pop('RENDER_SERVICE_ID', None)
			env.update(DND_DATA_DIR=directory, DB_LOCATION='local', WEB_USERNAME='admin',
					   DnD_USER_PASSWORD='Admin-password-123', GEMINI_API_KEY='fake-for-test')
			run = subprocess.run([sys.executable, '-B', '-c', SCENARIO], cwd=Path(__file__).resolve().parent,
								 env=env, capture_output=True, text=True, timeout=30)
		self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == '__main__':
	unittest.main()
