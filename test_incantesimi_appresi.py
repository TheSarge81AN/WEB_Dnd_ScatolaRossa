import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO

import dnd_fork as game


class TestIncantesimiAppresi(unittest.TestCase):
	def test_migrazione_e_persistenza_senza_reimportazione(self):
		with tempfile.TemporaryDirectory() as directory:
			path = os.path.join(directory, 'test.db')
			db = game.DnDDatabase(path)
			_, mage = game.normalizza_personaggio_json('Elara', {
				'classe': 'Mago', 'equip': ['Libro Incantesimi (Sonno, Dardo Incantato, Luce, Magia sconosciuta)'],
				'incantesimi_memorizzati': ['Scudo'],
			})
			_, druid = game.normalizza_personaggio_json('Kael', {
				'classe': 'Druido', 'incantesimi_memorizzati': ['Purificare Cibo e Acqua'],
			})
			for hero in (mage, druid):
				db.salva_personaggio(hero)
			with db.conn:
				db.conn.execute('DROP TABLE incantesimi_appresi')
				db.conn.execute('ALTER TABLE personaggi DROP COLUMN appresi_inizializzati')
			db.chiudi()
			db = game.DnDDatabase(path)
			heroes = db.carica_tutti_personaggi()
			self.assertEqual(set(heroes['Elara']['incantesimi_appresi']), {'Sonno', 'Dardo Incantato', 'Luce'})
			self.assertEqual(heroes['Elara']['incantesimi_memorizzati'], ['Scudo'])
			self.assertEqual(heroes['Kael']['incantesimi_appresi'], ['Purificare Cibo e Acqua'])
			output = StringIO()
			with redirect_stdout(output):
				game.mostra_grimorio_e_incantesimi(heroes['Elara'])
			self.assertIn('NON APPRESO', output.getvalue())
			heroes['Elara']['incantesimi_appresi'] = []
			db.salva_personaggio(heroes['Elara'])
			db.chiudi()
			db = game.DnDDatabase(path)
			self.assertEqual(db.carica_tutti_personaggi()['Elara']['incantesimi_appresi'], [])
			db.elimina_personaggio('Kael')
			self.assertEqual(db.conn.execute('SELECT COUNT(*) FROM incantesimi_appresi').fetchone()[0], 0)
			db.chiudi()

	def test_preghiere_e_nomi_sconosciuti_non_sono_inventati(self):
		cleric = {'classe': 'Chierico', 'incantesimi_memorizzati': ['Cura Ferite Leggere', 'Scudo']}
		self.assertEqual(game.incantesimi_iniziali(cleric), ['Cura Ferite Leggere'])
		elf = {'classe': 'Elfo', 'equip': ['Libro Incantesimi (Sonno, Lettura Magico)']}
		self.assertEqual(game.incantesimi_iniziali(elf), ['Sonno'])


if __name__ == '__main__':
	unittest.main()
