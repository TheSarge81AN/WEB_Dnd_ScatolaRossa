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

web.AUTH_STORE.configure_admin('tester', 'Password-test-123')
response_text = 'La scena prosegue.'
def fake_gemini(history, key, prompt, **kwargs):
	assert 'RIPOSO NARRATIVO' in prompt or len(history) == 1
	return response_text

with patch.object(web.game, 'chiama_gemini', fake_gemini), patch.object(web.game, 'suona'), patch.object(web.game.random, 'randint', return_value=2), web.ThreadingHTTPServer(('127.0.0.1', 0), web.WebHandler) as server:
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
		post('/api/login', {'username': 'tester', 'password': 'Password-test-123'})
		classes = {v['classe'].casefold(): k for k, v in web.game.CLASSI_BASE.items()}
		for name, cls in [('Thorin', 'guerriero'), ('Elara', 'mago'), ('Kael', 'guerriero')]:
			post('/api/character', {'nome': name, 'classe': classes[cls], 'razza': 'Umano'})
		adventure = post('/api/adventure', {'titolo': 'Riposo', 'party': ['Thorin', 'Elara', 'Kael'], 'modalita': 'interattiva', 'regole_aggiuntive': []})['adventure']
		for name, maximum, hp in [('Thorin', 9, 1), ('Elara', 4, 4), ('Kael', 7, 1)]:
			hero = web.DB.carica_tutti_personaggi()[name]
			hero.update(pf_max=maximum, pf_attuali=hp, equip=['4 Razioni'])
			if name == 'Elara':
				hero['slot_usati'] = {'1': 1}
			web.DB.salva_personaggio(hero)
		response_text = ('Il gruppo trascorre due notti al sicuro.\n'
			'[Thorin | PF: 1/9 | CA: 2 | MO: 40 | PE: 0]\n'
			'[Elara | PF: 4/4 | CA: 8 | MO: 35 | PE: 16]\n'
			'[Kael | PF: 1/7 | CA: 5 | MO: 25 | PE: 0]\n'
			'[ESITO DM: RIPOSO|Thorin,Elara,Kael|2]')
		result = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Thorin: riposiamo per due notti.'})
		text = result['adventure']['storia'][-1]['text']
		assert '[ESITO DM: RIPOSO' not in text and 'Riposo completato - risultato del motore' in text, text
		assert '[Thorin | PF: 5/9' in text and '[Kael | PF: 5/7' in text, text
		heroes = web.DB.carica_tutti_personaggi()
		assert heroes['Thorin']['pf_attuali'] == 5 and heroes['Kael']['pf_attuali'] == 5, heroes
		assert heroes['Elara']['slot_usati'] == {}, heroes['Elara']
		assert all('2 Razioni' in heroes[n]['equip'] for n in heroes if n in ('Thorin', 'Elara', 'Kael')), heroes
		reloaded = web.game.DnDDatabase(web.DB.db_path)
		assert reloaded.carica_tutti_personaggi()['Thorin']['pf_attuali'] == 5
		assert '2 Razioni' in reloaded.carica_tutti_personaggi()['Elara']['equip']
		reloaded.chiudi()
		response_text = 'Il riposo viene interrotto.'
		post('/api/action', {'adventure_id': adventure['id'], 'action': 'Thorin: proviamo a riposare.'})
		assert web.DB.carica_tutti_personaggi()['Thorin']['pf_attuali'] == 5
		result = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Thorin: /riposo lungo'})
		assert result.get('slash') and 'Thorin:' in result['output'], result
		assert 'Riposo completato - risultato del motore' in result['adventure']['storia'][-1]['text'], result
		saved = web.DB.carica_tutte_avventure()[adventure['id']]['storia'][-1]['parts'][0]['text']
		assert 'Thorin:' in saved, saved
		heroes = web.DB.carica_tutti_personaggi()
		assert heroes['Thorin']['pf_attuali'] == 7 and '1 Razioni' in heroes['Thorin']['equip'], heroes['Thorin']
		response_text = '[ESITO DM: RIPOSO|Thorin,Thorin|2]'
		result = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Thorin: aspetto.'})
		assert 'non è stato applicato' in result['adventure']['storia'][-1]['text'], result
		assert web.DB.carica_tutti_personaggi()['Thorin']['pf_attuali'] == 7
		heroes = list(web.DB.carica_tutti_personaggi().values())
		thorin = next(h for h in heroes if h['nome'] == 'Thorin')
		kael = next(h for h in heroes if h['nome'] == 'Kael')
		thorin.update(pf_attuali=1, slot_usati={'1': 1})
		kael.update(pf_attuali=0, deceduto=True, avventura_morte='Riposo')
		adventure_5e = {'stato_dungeon': {'regole_aggiuntive': ['riposo_5e'], 'stato_regole_deterministiche': {'tiri_salvezza_morte': {'Thorin': {'successi': 1}}}}}
		text = web.applica_riposo_narrato('[Thorin | PF: 1/9 | CA: 2 | MO: 40 | PE: 0] [ESITO DM: RIPOSO|Thorin|1]', adventure_5e, heroes)
		assert thorin['pf_attuali'] == thorin['pf_max'] and thorin['slot_usati'] == {}, thorin
		assert 'Thorin | PF: 9/9' in text and 'Thorin' not in adventure_5e['stato_dungeon']['stato_regole_deterministiche']['tiri_salvezza_morte'], text
		assert kael['deceduto'] and kael['pf_attuali'] == 0, kael
		thorin['pf_attuali'] = 1
		text = web.applica_riposo_narrato('[ESITO DM: RIPOSO|Thorin,Kael|1]', adventure_5e, heroes)
		assert 'non è stato applicato' in text and thorin['pf_attuali'] == 1, text
		text = web.applica_riposo_narrato('[ESITO DM: RIPOSO|Thorin|1]', adventure_5e, heroes, consentito=False)
		assert 'non è stato applicato' in text and thorin['pf_attuali'] == 1, text
		print('REST_RESULT=OK')
	finally:
		server.shutdown()
		thread.join()
		web.DB.chiudi()
'''


class TestWebRest(unittest.TestCase):
	def test_completed_narrative_and_explicit_rest_persist(self):
		with tempfile.TemporaryDirectory() as directory:
			env = os.environ.copy()
			env.pop('RENDER', None)
			env.pop('RENDER_SERVICE_ID', None)
			env.update(DND_DATA_DIR=directory, DB_LOCATION='local', GEMINI_API_KEY='fake-for-test',
					   WEB_USERNAME='tester', DnD_USER_PASSWORD='Password-test-123')
			run = subprocess.run([sys.executable, '-B', '-c', SCENARIO], cwd=Path(__file__).resolve().parent,
								 env=env, capture_output=True, text=True, timeout=30)
		self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
		self.assertIn('REST_RESULT=OK', run.stdout, run.stdout + run.stderr)


if __name__ == '__main__':
	unittest.main()
