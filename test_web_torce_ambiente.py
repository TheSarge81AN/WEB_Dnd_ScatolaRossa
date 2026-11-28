import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCENARIO = r'''
import json
import threading
from urllib.request import Request, urlopen
from unittest.mock import patch
import dnd_web as web

owner = web.AUTH_STORE.authenticate('owner', 'Owner-password-123')
_, hero = web.game.normalizza_personaggio_json('Thorin', {})
web.DB.salva_personaggio(hero)
web.AUTH_STORE.claim_character(owner['id'], 'Thorin')
adventure = {'id': 'torch-test', 'titolo': 'Torcia', 'eroe': 'Thorin', 'party': ['Thorin'], 'storia': [],
	'stato_dungeon': {'torcia_turni': 4, 'torcia_attiva': True, 'luce_ambientale': False, 'frequenza_incontri': 'off'}}
web.DB.salva_metadati_avventura(adventure)
web.AUTH_STORE.add_adventure_owner(owner['id'], 'torch-test')
web.AUTH_STORE.add_member(owner['id'], 'torch-test')
web.AUTH_STORE.set_member_character(owner['id'], 'torch-test', 'Thorin')
responses = iter(['Entrate nella locanda. [Ambiente: taverna]\n[Thorin | PF: 99/4 | CA: 3 | MO: 15 | PE: 2000]', 'Viaggiate di giorno verso il villaggio. [Ambiente: giorno]',
				  'Entrate nel sotterraneo. [Ambiente: buio]', 'Procedete nella cripta. [Ambiente: buio]',
				  'Siete all’aperto di giorno. [Ambiente: giorno]'])
calls = []
def fake_dm(history, *args, **kwargs):
	calls.append(history[-1]['parts'][0]['text'])
	return next(responses)

with patch.object(web.game, 'chiama_gemini', fake_dm), web.ThreadingHTTPServer(('127.0.0.1', 0), web.WebHandler) as server:
	thread = threading.Thread(target=server.serve_forever, daemon=True)
	thread.start()
	cookie = ''
	def post(path, payload):
		global cookie
		request = Request(f'http://127.0.0.1:{server.server_port}{path}', json.dumps(payload).encode(),
						  {'Content-Type': 'application/json', 'Cookie': cookie})
		with urlopen(request, timeout=5) as response:
			cookie = response.headers.get('Set-Cookie', '').split(';')[0] or cookie
			return json.load(response)
	def state():
		return web.DB.carica_tutte_avventure()['torch-test']['stato_dungeon']
	def act(text):
		return post('/api/action', {'adventure_id': 'torch-test', 'action': text})
	try:
		post('/api/login', {'username': 'owner', 'password': 'Owner-password-123'})
		for command in ('/livello', '/levelup', '/inventario', '/invalido'):
			result = act(command)
			assert result['slash'] and state()['torcia_turni'] == 4, result
		assert not calls
		hero = web.DB.carica_tutti_personaggi()['Thorin']
		hero['pe'] = 2000
		web.DB.salva_personaggio(hero)
		request = Request(f'http://127.0.0.1:{server.server_port}/api/state', headers={'Cookie': cookie})
		with urlopen(request, timeout=5) as response:
			state_before = json.load(response)
		assert next(c for c in state_before['characters'] if c['nome'] == 'Thorin')['livello_disponibile']
		assert 'level-up-button' in web.PAGE and 'advanceCharacterLevel(button)' in web.PAGE
		with patch.object(web.game.random, 'randint', return_value=3), patch.object(web.game, 'suona'):
			result = act('Thorin: /livello')
			assert 'PASSAGGIO DI LIVELLO' in result['output'], result
			saved = web.DB.carica_tutti_personaggi()['Thorin']
			assert saved['livello'] == 2 and saved['pf_max'] == hero['pf_max'] + 4, saved
			result = act('Thorin: /levelup')
			assert 'PASSAGGIO DI LIVELLO' not in result['output'], result
			assert web.DB.carica_tutti_personaggi()['Thorin']['pf_max'] == saved['pf_max']
		request = Request(f'http://127.0.0.1:{server.server_port}/api/state', headers={'Cookie': cookie})
		with urlopen(request, timeout=5) as response:
			state_after = json.load(response)
		assert not next(c for c in state_after['characters'] if c['nome'] == 'Thorin')['livello_disponibile']
		assert state()['torcia_turni'] == 4 and not calls
		result = act('Thorin: entriamo nella locanda.')
		assert 'PF non registrati per Thorin' in result['adventure']['storia'][-1]['text'], result
		assert web.DB.carica_tutti_personaggi()['Thorin']['pf_max'] == saved['pf_max']
		assert state()['luce_ambientale'] and state()['torcia_turni'] == 4, state()
		act('Thorin: viaggiamo di giorno.')
		assert state()['luce_ambientale'] and state()['torcia_turni'] == 4, state()
		act('Thorin: entriamo nel sotterraneo.')
		assert not state()['luce_ambientale'] and state()['torcia_turni'] == 3, state()
		act('Thorin: proseguo.')
		assert state()['torcia_turni'] == 2, state()
		act('/ambiente dungeon')
		act('Thorin: proseguo.')
		assert not state()['luce_ambientale'] and state()['ambiente_manuale'] and state()['torcia_turni'] == 1, state()
		act('/ambiente giorno')
		assert state()['luce_ambientale'] and state()['torcia_turni'] == 1, state()
		print('TORCH_RESULT=OK')
	finally:
		server.shutdown()
		thread.join()
		web.DB.chiudi()
'''


class TestWebTorceAmbiente(unittest.TestCase):
	def test_comandi_ambienti_e_persistenza(self):
		with tempfile.TemporaryDirectory() as directory:
			env = os.environ.copy()
			env.pop('RENDER', None)
			env.pop('RENDER_SERVICE_ID', None)
			env.update(DND_DATA_DIR=directory, DB_LOCATION='local', WEB_USERNAME='owner',
					   DnD_USER_PASSWORD='Owner-password-123', GEMINI_API_KEY='fake-for-test')
			run = subprocess.run([sys.executable, '-B', '-c', SCENARIO], cwd=Path(__file__).resolve().parent,
								 env=env, capture_output=True, text=True, timeout=30)
		self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
		self.assertIn('TORCH_RESULT=OK', run.stdout)


if __name__ == '__main__':
	unittest.main()
