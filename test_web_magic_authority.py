import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCENARIO = r"""
import copy
import json
import threading
from urllib.request import Request, urlopen
from unittest.mock import patch
import dnd_web as web

web.AUTH_STORE.configure_admin('tester', 'Password-test-123')
gemini_calls = []
system_prompts = []
def fake_gemini(history, *args, **kwargs):
	gemini_calls.append(copy.deepcopy(history))
	system_prompts.append(args[1])
	return 'Il personaggio esegue l’azione autorizzata.'

with patch.object(web.game, 'chiama_gemini', fake_gemini), web.ThreadingHTTPServer(('127.0.0.1', 0), web.WebHandler) as server:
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
	try:
		post('/api/login', {'username': 'tester', 'password': 'Password-test-123'})
		classes = {value['classe'].casefold(): key for key, value in web.game.CLASSI_BASE.items()}
		post('/api/character', {'nome': 'Elara', 'classe': classes['mago'], 'razza': 'Umano'})
		post('/api/character', {'nome': 'Dorian', 'classe': classes['guerriero'], 'razza': 'Umano'})
		post('/api/character', {'nome': 'Kael', 'classe': classes['druido'], 'razza': 'Umano'})
		adventure = post('/api/adventure', {
			'titolo': 'Test lancio', 'party': ['Dorian', 'Elara', 'Kael'],
			'modalita': 'interattiva', 'regole_aggiuntive': []
		})['adventure']
		initial_calls = len(gemini_calls)
		for command in ('/magia Elara', '/grimorio Elara', '/incantesimi Elara', '/spells Elara'):
			output = post('/api/action', {'adventure_id': adventure['id'], 'action': command})['output']
			assert 'Dardo Incantato' in output and 'Sonno' in output, output
			assert 'Palla di Fuoco' not in output and 'Cura Ferite Leggere' not in output, output
			assert 'liberi per preparazione: 0' in output, output
			assert 'Scudo' not in output and 'Luce' in output, output
			assert 'La preparazione richiede uno slot libero.' not in output, output
			assert 'Sul web usa Elara: /memorizza' not in output, output
		output = post('/api/action', {'adventure_id': adventure['id'], 'action': '/grimorio Kael'})['output']
		assert 'Purificare Cibo e Acqua' in output and 'Cura Ferite Leggere' not in output and 'Dardo Incantato' not in output, output
		catalog = post('/api/action', {'adventure_id': adventure['id'], 'action': '/catalogo Elara'})['output']
		assert 'Scudo' in catalog and 'Palla di Fuoco' in catalog and 'Cura Ferite Leggere' not in catalog, catalog
		output = post('/api/action', {'adventure_id': adventure['id'], 'action': '/magia Dorian'})['output']
		assert 'non ha ancora slot' in output, output
		full = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /memorizza Sonno'})
		assert 'ha sostituito Dardo Incantato con Sonno' in full['output'], full
		assert web.DB.carica_tutti_personaggi()['Elara']['incantesimi_memorizzati'] == ['Sonno']
		reset = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /memorizza Dardo Incantato'})
		assert 'ha sostituito Sonno con Dardo Incantato' in reset['output'], reset
		assert len(gemini_calls) == initial_calls

		narrative_cast = post('/api/action', {
			'adventure_id': adventure['id'], 'action': 'Elara: lancia Dardo Incantato'
		})
		assert narrative_cast.get('slash') is True and 'usa Elara: /lancia' in narrative_cast.get('output', ''), narrative_cast
		assert len(gemini_calls) == initial_calls, 'Lancio narrativo non autorizzato inviato al DM'

		rejected = post('/api/action', {
			'adventure_id': adventure['id'], 'action': 'Elara: /lancia Palla di Fuoco'
		})
		assert rejected.get('slash') is True, rejected
		assert 'non preparato' in rejected.get('output', '').casefold(), rejected
		assert len(gemini_calls) == initial_calls, 'Incantesimo non preparato inviato al DM'

		accepted = post('/api/action', {
			'adventure_id': adventure['id'], 'action': 'Elara: /lancia Dardo Incantato'
		})
		assert accepted.get('ok') is True, accepted
		cast_message = gemini_calls[-1][-1]['parts'][0]['text']
		assert '[LANCIO INCANTESIMO AUTORIZZATO DAL MOTORE: Elara lancia Dardo Incantato' in cast_message, cast_message
		assert 'CONTROLLO INCANTESIMI OBBLIGATORIO' in system_prompts[-1], system_prompts[-1]
		assert 'INFORMAZIONI NASCOSTE' in system_prompts[-1], system_prompts[-1]
		assert 'Non rivelare, nominare o descrivere' in system_prompts[-1], system_prompts[-1]
		assert 'Slot disponibili: 1°: 0/1' in system_prompts[-1], system_prompts[-1]
		elara = web.DB.carica_tutti_personaggi()['Elara']
		assert elara['incantesimi_memorizzati'] == [], elara
		assert elara['slot_usati'].get('1') == 1, elara
		slot_consumed = elara['slot_usati']['1']

		elara['incantesimi_memorizzati'].append('Dardo Incantato')
		web.DB.salva_personaggio(elara)
		repeated = post('/api/action', {
			'adventure_id': adventure['id'], 'action': 'Elara: /lancia Dardo Incantato'
		})
		assert repeated.get('slash') is True and 'nessuno slot disponibile' in repeated.get('output', '').casefold(), repeated
		assert len(gemini_calls) == initial_calls + 1, 'Il secondo lancio senza slot è arrivato al DM'
		elara['incantesimi_memorizzati'] = []
		web.DB.salva_personaggio(elara)
		used = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /memorizza Sonno'})
		assert 'Nessuno slot libero' in used['output'], used
		elara['slot_usati'] = {}
		web.DB.salva_personaggio(elara)
		invalid = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /memorizza Scudo'})
		assert 'non appreso' in invalid['output'], invalid
		elara['incantesimi_memorizzati'] = ['Scudo']
		web.DB.salva_personaggio(elara)
		grimorio = post('/api/action', {'adventure_id': adventure['id'], 'action': '/grimorio Elara'})['output']
		assert 'NON APPRESO' in grimorio, grimorio
		blocked = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /lancia Scudo'})
		assert 'non è appreso' in blocked['output'], blocked
		assert len(gemini_calls) == initial_calls + 1
		elara['incantesimi_memorizzati'] = []
		web.DB.salva_personaggio(elara)
		prepared = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /memorizza Sonno'})
		assert 'ha preparato Sonno' in prepared['output'], prepared
		assert web.DB.carica_tutti_personaggi()['Elara']['incantesimi_memorizzati'] == ['Sonno']
		elara = web.DB.carica_tutti_personaggi()['Elara']
		elara['livello'] = 3
		elara['incantesimi_memorizzati'] = ['Sonno', 'Dardo Incantato']
		web.DB.salva_personaggio(elara)
		ambiguous = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /memorizza Luce'})
		assert 'Scegli quale' in ambiguous['output'], ambiguous
		assert web.DB.carica_tutti_personaggi()['Elara']['incantesimi_memorizzati'] == ['Sonno', 'Dardo Incantato']
		replaced = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /memorizza Luce | Sonno'})
		assert 'ha sostituito Sonno con Luce' in replaced['output'], replaced
		assert web.DB.carica_tutti_personaggi()['Elara']['incantesimi_memorizzati'] == ['Luce', 'Dardo Incantato']
		assert len(gemini_calls) == initial_calls + 1
		print('MAGIC_RESULT=' + json.dumps({'unprepared_rejected': True, 'prepared_cast_authorized': True,
			'slot_consumed': slot_consumed, 'repeat_rejected': True}))
	finally:
		server.shutdown()
		thread.join()
		web.DB.chiudi()
"""


class TestWebMagicAuthority(unittest.TestCase):
	def test_only_prepared_spells_with_available_slots_reach_dm(self):
		with tempfile.TemporaryDirectory() as directory:
			env = os.environ.copy()
			env.pop('RENDER', None)
			env.pop('RENDER_SERVICE_ID', None)
			env.update(
				DND_DATA_DIR=directory,
				DB_LOCATION='local',
				GEMINI_API_KEY='fake-for-test',
				WEB_USERNAME='tester',
				DnD_USER_PASSWORD='Password-test-123',
			)
			run = subprocess.run(
				[sys.executable, '-B', '-c', SCENARIO],
				cwd=Path(__file__).resolve().parent,
				env=env,
				capture_output=True,
				text=True,
				timeout=30,
			)
		self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
		result_line = next(line for line in run.stdout.splitlines() if line.startswith('MAGIC_RESULT='))
		result = json.loads(result_line.split('=', 1)[1])
		self.assertEqual(result, {
			'unprepared_rejected': True,
			'prepared_cast_authorized': True,
			'slot_consumed': 1,
			'repeat_rejected': True,
		})


if __name__ == '__main__':
	unittest.main()
