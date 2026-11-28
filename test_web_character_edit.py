import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCENARIO = r'''
import json
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import dnd_web as web

owner = web.AUTH_STORE.authenticate('owner', 'Owner-password-123')
player = web.AUTH_STORE.add_user('player', 'Player-password-123')
_, hero = web.game.normalizza_personaggio_json('Thorin', {})
_, visitor = web.game.normalizza_personaggio_json('Elara', {})
_, mage = web.game.normalizza_personaggio_json('Morgana', {'classe': 'Mago'})
mage['slot_usati'] = {'1': 1}
for character, account in ((hero, owner), (visitor, player), (mage, player)):
	web.DB.salva_personaggio(character)
	web.AUTH_STORE.claim_character(account['id'], character['nome'])
adventure = {'id': 'edit-test', 'titolo': 'La Cripta', 'eroe': 'Thorin',
			 'party': ['Thorin', 'Elara', 'Morgana'], 'storia': [], 'stato_dungeon': {'regole_aggiuntive': []}}
web.DB.salva_metadati_avventura(adventure)
web.AUTH_STORE.add_adventure_owner(owner['id'], 'edit-test')
web.AUTH_STORE.add_member(owner['id'], 'edit-test')
web.AUTH_STORE.add_member(player['id'], 'edit-test')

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
		_, _, owner_cookie = request('/api/login', data={'username': 'owner', 'password': 'Owner-password-123'})
		_, _, player_cookie = request('/api/login', data={'username': 'player', 'password': 'Player-password-123'})
		base = {'adventure_id': 'edit-test', 'character': 'Elara'}
		status, _, _ = request('/api/adventure/character-edit', player_cookie, {**base, 'operation': 'load'})
		assert status == 403, status
		status, _, _ = request('/api/adventure/character-edit', player_cookie, {**base, 'operation': 'save', 'baseline': {}, 'changes': {'mo': 999}})
		assert status == 403, status
		status, _, _ = request('/api/adventure/character-edit', owner_cookie, {'adventure_id': 'edit-test', 'character': 'estraneo', 'operation': 'load'})
		assert status == 404, status
		status, result, _ = request('/api/adventure/character-edit', owner_cookie, {**base, 'operation': 'load'})
		assert status == 200, result
		baseline = result['values']
		for changes in ({'pf_attuali': baseline['pf_max'] + 1}, {'mo': -1}, {'nome': 'Diverso'}, {'slot_usati': {'1': 99}}, {'deceduto': True}):
			status, _, _ = request('/api/adventure/character-edit', owner_cookie, {**base, 'operation': 'save', 'baseline': baseline, 'changes': changes})
			assert status == 400, (status, changes)
		changes = {'pf_attuali': 0, 'deceduto': True, 'mo': 42, 'equip': ['Pozione', '2 Razioni']}
		status, result, _ = request('/api/adventure/character-edit', owner_cookie, {**base, 'operation': 'save', 'baseline': baseline, 'changes': changes})
		assert status == 200, result
		updated = web.DB.carica_tutti_personaggi()['Elara']
		assert updated['deceduto'] and updated['avventura_morte'] == 'La Cripta' and updated['mo'] == 42 and updated['equip'] == changes['equip'], updated
		_, state, _ = request('/api/state', player_cookie)
		assert any(c['nome'] == 'Elara' for c in state['cemetery']), state
		status, _, _ = request('/api/adventure/character-edit', owner_cookie, {**base, 'operation': 'save', 'baseline': baseline, 'changes': {'mo': 3}})
		assert status == 409, status
		status, result, _ = request('/api/adventure/character-edit', owner_cookie, {**base, 'operation': 'save', 'baseline': result['values'], 'changes': {'deceduto': False, 'pf_attuali': 1}})
		assert status == 200, result
		restored = web.DB.carica_tutti_personaggi()['Elara']
		assert not restored['deceduto'] and restored['pf_attuali'] == 1 and restored['avventura_morte'] == '', restored
		_, state, _ = request('/api/state', player_cookie)
		assert any(c['nome'] == 'Elara' for c in state['my_characters']) and not state['cemetery'], state
		mage_base = {'adventure_id': 'edit-test', 'character': 'Morgana'}
		_, mage_data, _ = request('/api/adventure/character-edit', owner_cookie, {**mage_base, 'operation': 'load'})
		mage_values = mage_data['values']
		status, _, _ = request('/api/adventure/character-edit', owner_cookie, {**mage_base, 'operation': 'save', 'baseline': mage_values, 'changes': {'incantesimi_memorizzati': ['Incantesimo inesistente']}})
		assert status == 400
		status, _, _ = request('/api/adventure/character-edit', owner_cookie, {**mage_base, 'operation': 'save', 'baseline': mage_values, 'changes': {'incantesimi_appresi': ['Cura Ferite Leggere']}})
		assert status == 400
		status, _, _ = request('/api/adventure/character-edit', owner_cookie, {**mage_base, 'operation': 'save', 'baseline': mage_values, 'changes': {'incantesimi_appresi': ['Scudo'], 'incantesimi_memorizzati': ['Scudo']}})
		assert status == 200 and web.DB.carica_tutti_personaggi()['Morgana']['incantesimi_appresi'] == ['Scudo']
		_, mage_data, _ = request('/api/adventure/character-edit', owner_cookie, {**mage_base, 'operation': 'load'})
		mage_values = mage_data['values']
		status, _, _ = request('/api/adventure/character-edit', owner_cookie, {**mage_base, 'operation': 'save', 'baseline': mage_values, 'changes': {'slot_usati': {}}})
		assert status == 200 and web.DB.carica_tutti_personaggi()['Morgana']['slot_usati'] == {}
		current_adventure = web.DB.carica_tutte_avventure()['edit-test']
		current_adventure['stato_dungeon']['regole_aggiuntive'] = ['morte_5e']
		current_adventure['stato_dungeon']['stato_regole_deterministiche'] = {'tiri_salvezza_morte': {'Elara': {'successi': 1}}}
		web.DB.salva_metadati_avventura(current_adventure)
		status, result, _ = request('/api/adventure/character-edit', owner_cookie, {**base, 'operation': 'save', 'baseline': result['values'], 'changes': {'pf_attuali': 0}})
		assert status == 200, result
		assert not web.DB.carica_tutti_personaggi()['Elara']['deceduto']
		current_adventure = web.DB.carica_tutte_avventure()['edit-test']
		assert 'Elara' not in current_adventure['stato_dungeon']['stato_regole_deterministiche']['tiri_salvezza_morte']
		story = current_adventure['storia']
		assert any('Correzione del creatore: Elara' in m['parts'][0]['text'] for m in story), story
		assert "label:'/riposo lungo'" in web.PAGE and "label:'/riposo breve'" in web.PAGE and 'id="editPartyBtn"' in web.PAGE
		print('EDIT_RESULT=OK')
	finally:
		server.shutdown()
		thread.join()
		web.DB.chiudi()
'''


class TestWebCharacterEdit(unittest.TestCase):
	def test_owner_edit_and_authorization(self):
		with tempfile.TemporaryDirectory() as directory:
			env = os.environ.copy()
			env.pop('RENDER', None)
			env.pop('RENDER_SERVICE_ID', None)
			env.update(DND_DATA_DIR=directory, DB_LOCATION='local', WEB_USERNAME='owner',
					   DnD_USER_PASSWORD='Owner-password-123', GEMINI_API_KEY='fake-for-test')
			run = subprocess.run([sys.executable, '-B', '-c', SCENARIO], cwd=Path(__file__).resolve().parent,
								 env=env, capture_output=True, text=True, timeout=30)
		self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
		self.assertIn('EDIT_RESULT=OK', run.stdout, run.stdout + run.stderr)


if __name__ == '__main__':
	unittest.main()
