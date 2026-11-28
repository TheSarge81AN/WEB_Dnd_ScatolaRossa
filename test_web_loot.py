import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCENARIO = r"""
import json
import threading
from urllib.request import Request, urlopen
from unittest.mock import patch
import dnd_web as web

owner = web.AUTH_STORE.authenticate('owner', 'Owner-password-123')
for name, gold, xp in [('Thorin', 40, 0), ('Elara', 35, 16), ('Kael', 25, 0)]:
	_, hero = web.game.normalizza_personaggio_json(name, {})
	hero.update(pf_attuali=4, pf_max=9, mo=gold, pe=xp, equip=['Zaino'])
	web.DB.salva_personaggio(hero)
	web.AUTH_STORE.claim_character(owner['id'], name)
adventure = {'id': 'treasure', 'titolo': 'Convento', 'eroe': 'Thorin',
			 'party': ['Thorin', 'Elara', 'Kael'], 'storia': [], 'stato_dungeon': {}}
web.DB.salva_metadati_avventura(adventure)
web.AUTH_STORE.add_adventure_owner(owner['id'], 'treasure')
web.AUTH_STORE.add_member(owner['id'], 'treasure')
web.AUTH_STORE.set_member_character(owner['id'], 'treasure', 'Thorin')
response_text = '''Il gruppo recupera 200 monete. Elara prende il mantello.
[ESITO DM: TESORO|200]
[ESITO DM: OGGETTO|Elara|Mantello di Elvenkind]
[ESITO DM: OGGETTO|Kael|10 Frecce]
[Thorin | PF: 4/9 | CA: 3 | MO: 240 | PE: 200]
[Elara | PF: 4/9 | CA: 3 | MO: 235 | PE: 216]
[Kael | PF: 4/9 | CA: 3 | MO: 225 | PE: 200]'''
def dm(history, key, prompt, **kwargs):
	assert 'TESORI E INVENTARIO' in prompt
	return response_text

with patch.object(web.game, 'chiama_gemini', dm), patch.object(web.game, 'suona'), web.ThreadingHTTPServer(('127.0.0.1', 0), web.WebHandler) as server:
	thread = threading.Thread(target=server.serve_forever, daemon=True)
	thread.start()
	cookie = ''
	def post(path, payload):
		global cookie
		request = Request(f'http://127.0.0.1:{server.server_port}{path}', json.dumps(payload).encode(), {'Content-Type': 'application/json', 'Cookie': cookie})
		with urlopen(request, timeout=5) as response:
			cookie = response.headers.get('Set-Cookie', '').split(';')[0] or cookie
			return json.load(response)
	try:
		post('/api/login', {'username': 'owner', 'password': 'Owner-password-123'})
		result = post('/api/action', {'adventure_id': 'treasure', 'action': 'Thorin: ispezioniamo.'})
		heroes = web.DB.carica_tutti_personaggi()
		assert [(heroes[n]['mo'], heroes[n]['pe']) for n in ('Thorin','Elara','Kael')] == [(108,68),(101,82),(91,66)], heroes
		assert 'Mantello di Elvenkind' in heroes['Elara']['equip'] and '10 Frecce' in heroes['Kael']['equip'], heroes
		story = result['adventure']['storia'][-1]['text']
		assert '[ESITO DM:' not in story and 'MO: 108 | PE: 68' in story and 'MO: 101 | PE: 82' in story, story
		reloaded = web.game.DnDDatabase(web.DB.db_path)
		assert reloaded.carica_tutti_personaggi()['Kael']['equip'] == ['Zaino', '10 Frecce']
		reloaded.chiudi()
		response_text = '''Vengono trovate altre monete.
[Thorin | PF: 4/9 | CA: 3 | MO: 308 | PE: 268]
[Elara | PF: 4/9 | CA: 3 | MO: 301 | PE: 282]
[Kael | PF: 4/9 | CA: 3 | MO: 291 | PE: 266]'''
		result = post('/api/action', {'adventure_id': 'treasure', 'action': 'Thorin: continuo.'})
		heroes = web.DB.carica_tutti_personaggi()
		assert [heroes[n]['mo'] for n in ('Thorin','Elara','Kael')] == [108,101,91]
		assert 'Bottino non registrato' in result['adventure']['storia'][-1]['text']
		party = [heroes[n] for n in ('Thorin','Elara','Kael')]
		before = [(h['mo'], h['pe'], list(h['equip'])) for h in party]
		for text in ('[ESITO DM: TESORO|200][ESITO DM: TESORO|200]', '[ESITO DM: TESORO|zero]',
					 '[ESITO DM: OGGETTO|Sconosciuto|Arco]', '[ESITO DM: OGGETTO|Elara|Mantello di Elvenkind]'):
			output = web.applica_bottino_dm(text, party, adventure)
			assert 'non registrato' in output or 'non applicato' in output or 'già presente' in output, output
			assert [(h['mo'],h['pe'],h['equip']) for h in party] == before
		party[0]['deceduto'] = True
		web.applica_bottino_dm('[ESITO DM: TESORO|5]', party, adventure)
		assert [h['mo'] for h in party] == [108,104,93], party
		party[0]['deceduto'] = False
		party[0]['pe'] = 1999
		web.applica_bottino_dm('[ESITO DM: TESORO|3]', party, adventure)
		assert party[0]['pe'] == 2000 and party[0]['livello'] == 1, party[0]
		assert web.character_view(party[0])['livello_disponibile']
		party[1]['pe'] = 1999
		web.applica_risposta_dm('[Elara | PF: 4/9 | CA: 3 | MO: 104 | PE: 2000]', party, adventure, False)
		assert party[1]['pe'] == 2000 and party[1]['livello'] == 1 and web.character_view(party[1])['livello_disponibile'], party[1]
		print('LOOT_RESULT=OK')
	finally:
		server.shutdown()
		thread.join()
		web.DB.chiudi()
"""


class TestWebLoot(unittest.TestCase):
	def test_loot_distribution_inventory_and_persistence(self):
		with tempfile.TemporaryDirectory() as directory:
			env = os.environ.copy()
			env.pop('RENDER', None)
			env.pop('RENDER_SERVICE_ID', None)
			env.update(DND_DATA_DIR=directory, DB_LOCATION='local', WEB_USERNAME='owner',
					   DnD_USER_PASSWORD='Owner-password-123', GEMINI_API_KEY='fake-for-test')
			run = subprocess.run([sys.executable, '-B', '-c', SCENARIO], cwd=Path(__file__).resolve().parent,
								 env=env, capture_output=True, text=True, timeout=30)
		self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
		self.assertIn('LOOT_RESULT=OK', run.stdout, run.stdout + run.stderr)


if __name__ == '__main__':
	unittest.main()
