import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import dnd_fork as game


class TestProgressioneLivello(unittest.TestCase):
	def make_hero(self, classe='Paladino', pe=0):
		data = next(value for value in game.CLASSI_BASE.values() if value['classe'] == classe)
		_, hero = game.normalizza_personaggio_json('Eroe', {
			'classe': classe, 'livello': 1, 'pe': pe, 'pf_attuali': 3, 'pf_max': 9,
			'costituzione': data['costituzione'], 'equip': list(data['equip']),
		})
		return hero

	def test_soglie_esempio(self):
		for classe, pe, soglia in [('Paladino', 466, 2000), ('Mago', 482, 2500), ('Druido', 466, 1500)]:
			with self.subTest(classe=classe):
				hero = self.make_hero(classe, pe)
				output = io.StringIO()
				with redirect_stdout(output):
					result = game.verifica_livello_comando(hero)
				self.assertEqual(result, [])
				self.assertEqual(hero['livello'], 1)
				self.assertIn(f'Prossima soglia: {soglia} PE', output.getvalue())
				self.assertIn(f'mancano {soglia - pe} PE', output.getvalue())
				self.assertIn('Non può ancora avanzare', output.getvalue())

	def test_idoneita_soglie_personaggi(self):
		for classe, pe, soglia in [('Paladino', 200, 2000), ('Mago', 216, 2500), ('Druido', 200, 1500)]:
			with self.subTest(classe=classe):
				hero = self.make_hero(classe, pe)
				self.assertFalse(game.livello_disponibile(hero))
				hero['pe'] = soglia - 1
				self.assertFalse(game.livello_disponibile(hero))
				hero['pe'] = soglia
				self.assertTrue(game.livello_disponibile(hero))
				hero['pf_attuali'] = 0
				self.assertFalse(game.livello_disponibile(hero))
				hero['pf_attuali'] = 3
				hero['immortale'] = True
				self.assertFalse(game.livello_disponibile(hero))
		hero = self.make_hero('Paladino', 100000000)
		hero['livello'] = game.trova_dati_classe('Paladino')['max_liv']
		self.assertFalse(game.livello_disponibile(hero))

	def test_cli_persistenza_e_idempotenza(self):
		with tempfile.TemporaryDirectory() as directory:
			db = game.DnDDatabase(os.path.join(directory, 'test.db'))
			hero = self.make_hero(pe=2000)
			db.salva_personaggio(hero)
			adventure = {'id': 'test', 'storia': []}
			with patch.object(game, 'scegli_membro_party', return_value=hero), patch.object(game, 'clear_console'), \
				 patch.object(game, 'suona'), patch.object(game.random, 'randint', return_value=5), \
				 patch('builtins.input', return_value=''), redirect_stdout(io.StringIO()):
				game.gestisci_comando_livello(db, [hero], adventure)
				saved = db.carica_tutti_personaggi()['Eroe']
				self.assertEqual((saved['livello'], saved['pf_attuali'], saved['pf_max']), (2, 9, 15))
				self.assertEqual(adventure['storia'], [])
				self.assertEqual(game.verifica_livello_comando(saved), [])
				self.assertEqual((saved['livello'], saved['pf_attuali'], saved['pf_max']), (2, 9, 15))
			db.chiudi()

	def test_riquadro_pf_superiori_al_massimo_non_corrompe_la_scheda(self):
		hero = self.make_hero(classe='Mago', pe=100)
		with self.assertLogs(level='WARNING'):
			game.aggiorna_party_da_riquadro([hero], '[Eroe | PF: 7/4 | CA: 8 | MO: 15 | PE: 482]')
		self.assertEqual((hero['pf_attuali'], hero['pf_max'], hero['pe']), (3, 9, 482))

	def test_incosciente_non_avanza(self):
		hero = self.make_hero(pe=2000)
		hero['pf_attuali'] = 0
		with redirect_stdout(io.StringIO()):
			self.assertEqual(game.verifica_livello_comando(hero), [])
		self.assertEqual(hero['livello'], 1)


if __name__ == '__main__':
	unittest.main()
