# 🐉 Avventure Fantasy - AI Dungeon Master

Un gioco di ruolo fantasy testuale con regole BECMI e procedure opzionali ispirate allo SRD 5.2.1, animato dall'intelligenza artificiale **Google Gemini** come Dungeon Master interattivo. Il progetto è indipendente e non affiliato ai titolari delle fonti citate.

Il motore di gioco usa la **Standard Library**; le richieste a Gemini usano l'SDK ufficiale Google `google-genai`.

---

## ✨ Caratteristiche Principali

* **🎲 Modalità Interattiva con Chiamata Dadi Reali**: Il DM AI narra le scene e, nelle situazioni di incertezza, emette una chiamata esplicita (`[CHIAMATA DADO: NomePG - Tira 1d20...]`) e si ferma attendendo il tiro fisico dei dadi o il comando del giocatore prima di proseguire.
* **📜 Motore Regole BECMI Fedele**:
  * 7 classi tradizionali BECMI: Guerriero, Chierico, Mago, Ladro, Nano, Elfo, Halfling; il progetto aggiunge Druido e Paladino.
  * Nel personaggio web Elfo, Nano e Halfling sono classi legate alla rispettiva razza; le altre classi sono selezionabili per Umani.
  * Tabella progressione fino al 36° livello (Basic, Expert, Companion, Master, Immortal).
  * Calcolo THAC0, matrice tiri per colpire, 5 Tiri Salvezza BECMI distinti per classe e livello.
  * Tiri reazione mostri 2d6 e tiri morale 2d6.
* **🕯️ Gestione Torce, Illuminazione & Buio Totale**:
  * Tempo a turni di 10 minuti (con orologio Hh MMm).
  * Riconoscimento automatico di ambienti illuminati (locande, città, luce del giorno) per non sprecare torce.
  * Countdown torce nei dungeon e penalità BECMI in caso di buio totale.
* **🧙‍♂️ Sistema Magia & Grimorio**:
  * 36 incantesimi per cerchi 1-3 (Arcani e Divini).
  * Slot giornalieri calcolati dinamicamente, preparazione, memorizzazione e lancio con `/lancia`.
* **🎒 Gestione Inventario & Zaino**:
  * Visualizzazione suddivisa per Armi/Munizioni, Armature/CA, Zaino/Attrezzatura e Borsello monete d'oro con `/inventario`.
* **📄 Esportazioni Vettoriali PDF A4 Native (senza librerie terze)**:
  * **Schede personaggio A4 PDF** con impaginazione originale del progetto (`/scheda pdf`, Menu `[P]`).
  * **Mappe Tattiche A4 PDF** con griglia blueprint da 10 piedi, stanze, porte segrete, pericoli, token party e dossier descrittivo (`/mappa pdf`).
  * **Manuale Comandi PDF A4** a 2 pagine con auto-sincronizzazione crittografica delle modifiche (`manuale_comandi_dnd.pdf`, `/help pdf`).
* **🎵 Motore Audio Chiptune Retro 8-bit**:
  * Effetti sonori procedurali (dado, colpo critico, fallimento, danno, tesoro, level-up, incantesimo).
  * Riproduzione tramite `paplay`, `pw-play`, `aplay` o beep di riserva.
* **🌐 Multiplayer LAN**:
  * Supporto per party cooperativo e architettura TCP Client/Server per giocare in rete locale.
* **💾 Persistenza SQLite**:
  * Database locale `dnd_becmi.db` con salvataggi automatici a ogni turno e gestione multi-avventura.

---

## 🚀 Requisiti e Installazione

### Requisiti
- **Linux / macOS / WSL** (compatibile con qualsiasi terminale ANSI a 256 colori).
- **Python 3.10+**.
- **SDK ufficiale Google Gemini** (`google-genai`, installato da `requirements.txt`).
- Una **Chiave API Google Gemini** (gratuita) ottenibile su [Google AI Studio](https://aistudio.google.com/app/apikey).

### Installazione
Clona il repository e installa la dipendenza Gemini:

```bash
git clone https://github.com/nghtcp/Dnd_ScatolaRossa.git
cd Dnd_ScatolaRossa
python -m pip install -r requirements.txt
```

Se la rete richiede un proxy, impostare `HTTP_PROXY` e `HTTPS_PROXY` nell'ambiente prima di installare le dipendenze e avviare il gioco; `pip` e l'SDK Gemini useranno queste variabili.

---

## 🎮 Avvio del Gioco

### Interfaccia web

Per usare il nuovo menu web locale:

```bash
python dnd_web.py
```

Il server apre `http://127.0.0.1:8765`; accedi con l'account amministratore oppure con un account creato dall'amministratore. L'amministratore usa `WEB_USERNAME` e `DnD_USER_PASSWORD`; nel pannello Amministrazione può gestire gli account e aggiornare la chiave Gemini. Con `DB_LOCATION=local` gli account giocatore sono conservati in `utenti_web.json`; con una connection string PostgreSQL sono conservati nel DB remoto. Le password sono protette con hash e salt, mai in chiaro. In locale, se le variabili admin mancano, vengono richieste nel terminale. È possibile passare la chiave API come argomento:

```bash
python dnd_web.py LA_TUA_CHIAVE_API
```

L'interfaccia web sostituisce il menu e gli input della console per le operazioni principali. La pagina è servita direttamente da `dnd_web.py` (non usa Flask); l'utente può scegliere tra le palette Rosso, Foresta, Arcano e Notte dalla schermata di login o dall'intestazione. La scelta viene conservata nel browser.

- login e sessione persistente nel browser; gli account sono creati dall'amministratore;
- gestione amministrativa degli account (JSON locale o tabella PostgreSQL remota) e della chiave Gemini;
- creazione ed eliminazione dei personaggi associati al proprio account; l'eliminazione li rimuove dai party delle avventure, ma è bloccata se sono l'ultimo personaggio di un'avventura;
- creazione di avventure e join alle sessioni esistenti usando un proprio personaggio: sono visibili solo le avventure il cui creatore è online e il server verifica nuovamente la presenza quando ci si unisce;
- regole opzionali per avventura: calcoli deterministici parziali sono disponibili su richiesta con `/regola` (iniziativa, attacco/danno, prove, tiri salvezza, tiri contro morte, condizioni registrate e riposi; sorpresa e abilità del Ladro Basic Fantasy). Modificatori e CD sono forniti dall'utente; il motore non simula l'intero combattimento e gli effetti delle condizioni restano al DM. `/regola sorpresa` si usa all'inizio di un incontro, non viene tirato a ogni turno. Per i critici specifica `critico` nel comando danno; `/regola stabilizza "Nome PG" <modificatore Medicina>` tenta la stabilizzazione a CD 10. Il risultato deterministico prevale nel turno del comando; nei turni narrativi successivi prevalgono i riquadri del DM;
- selezione ed eliminazione delle avventure create dal proprio account;
- sidebar con riepilogo partita, richiudibile su schermi mobili; un asterisco cliccabile accanto al proprio personaggio indica che ha PE sufficienti per avanzare. Sul web l'avanzamento va confermato con l'asterisco o `/livello`; i PE non lo applicano automaticamente. Il creatore dell'avventura può usare la matita nel pannello Partita per correggere PF, stato di morte, caratteristiche, inventario, incantesimi e slot dei personaggi del party. Le modifiche sono globali al personaggio e condivise anche nelle altre avventure; il server verifica il creatore e rifiuta salvataggi su una scheda modificata nel frattempo;
- pulsante zaino per consultare l'inventario dei membri del party e helper dei comandi web; i risultati dei comandi slash sono mostrati nel drawer;
- i comandi web di esportazione scaricano direttamente i PDF e le cronache Markdown; l'esportazione delle schede di un party scarica un archivio ZIP;
- pagina Cimitero degli Eroi con personaggi a 0 PF o contrassegnati come deceduti, indicazione dell'avventura in cui sono caduti, non selezionabili per nuove avventure o per unirsi a sessioni;
- guida accessibile dal pulsante `?` accanto ad Amministrazione, con un sommario delle funzionalità web e il dettaglio delle regole implementate, dei limiti dell'automazione, delle fonti e delle proposte di estensione;
- manutenzione amministrativa di tutte le avventure, anche iniziali, senza proprietario o con creatore offline, con data dell'ultimo messaggio registrata dal database ed eliminazione singola o completa previa conferma;
- scelta dei moduli in `moduli_pdf/`; il contenuto testuale è fornito al DM come riferimento riservato per adjudicare ricerche e segreti, con istruzioni di rivelarlo solo dopo una scoperta valida; non viene passato al generatore di mappe;
- invio delle azioni al DM; con `/dm <messaggio>` o `/info <messaggio>` si possono porre domande o chiedere correzioni fuori gioco, anche su più righe, senza consumare un turno. La richiesta e la risposta sono condivise nella cronaca; il DM può riportare correzioni nei riquadri, mentre per quelle non recepite è disponibile la matita del creatore;
- consultazione della cronaca, automaticamente suddivisa in pagine da circa 60 righe quando è lunga;
- icona dei dadi in fondo alle richieste di tiro del Master, con apertura in popup.

Gli incantesimi appresi sono registrati nella tabella `incantesimi_appresi` separatamente da quelli preparati. Alla migrazione, maghi ed elfi ricevono solo i nomi riconosciuti nel testo `Libro Incantesimi (...)` dell'inventario; chierici, druidi e paladini ricevono le preghiere già preparate riconosciute. I nomi non presenti nel catalogo non vengono importati. Il libro testuale non è sincronizzato automaticamente con il registro dopo la migrazione: il creatore dell'avventura può aggiungere o correggere gli incantesimi appresi con la matita, usando i nomi esatti del catalogo. Gli incantesimi già preparati ma non appresi restano visibili con un avviso e non possono essere lanciati; il creatore può correggere gli elenchi senza perdere dati automaticamente.

I comandi `/...` possono essere inviati dalla casella azione della pagina; i relativi risultati vengono aperti nel drawer, come l'inventario. Nei turni narrativi i PF nei riquadri del DM aggiornano i personaggi anche se precedentemente modificati dal motore; durante la risoluzione di `/regola` prevale invece il risultato deterministico. Quando è attiva la regola dei tiri salvezza contro morte, 0 PF non significa automaticamente decesso; senza questa regola i personaggi a 0 PF vengono storicizzati come deceduti e mostrati nel Cimitero. Il riposo non annulla lo stato di morte. Se il DM decide una resurrezione, i PF positivi validi nel riquadro nominativo del personaggio o il marcatore interno di resurrezione ne registrano il ritorno in vita; la sola narrazione senza un esito strutturato non modifica il database. I personaggi deceduti non possono giocare né essere selezionati per avviare o unirsi a un'avventura. Dalla pagina Amministrazione è possibile eliminare tutte le avventure con un'azione esplicita e irreversibile. In modalità locale il file utenti viene inizializzato con `{"users": []}` e aggiornato dal pannello; in modalità PostgreSQL i dati account sono memorizzati nella tabella `web_users`. In entrambi i casi sono conservati salt e hash scrypt, mai password in chiaro. Crea o reimposta le password dal pannello amministrativo.

Un riquadro del DM con PF attuali maggiori dei PF massimi o con massimo non positivo non aggiorna i PF; il web segnala l'errore nella cronaca. Chiedi una correzione oppure usa la matita del creatore.

Le torce non si consumano nei comandi di gestione come `/livello`, né negli ambienti illuminati. Il web rileva l'ambiente dalla risposta del DM, quindi il riconoscimento automatico dipende dalla narrazione; usa `/ambiente taverna`, `/ambiente giorno` o `/ambiente dungeon` per impostarlo manualmente e `/ambiente auto` per riattivare il rilevamento automatico. I comandi manuali mantengono l'impostazione fino al ritorno in modalità automatica.

Il DM può segnalare al motore un riposo lungo completato nella narrazione: il risultato calcolato appare nella cronaca e viene salvato. Il riconoscimento dipende dalla risposta del modello; se il risultato non appare, usa `/riposo lungo` per applicare una notte al party senza attendere la console. Con le regole BECMI il motore recupera 1d3 PF per notte, ripristina gli slot e consuma una razione disponibile per personaggio; con `riposo_5e` usa le regole opzionali. `/riposo breve` gestisce la pausa BECMI; per il riposo breve 5e usa `/regola riposo breve "Nome PG" <dadi vita>`. Nessun riposo modifica i personaggi deceduti. Non vengono rielaborati automaticamente i messaggi precedenti.

Nel web il DM segnala al motore il totale del bottino comune raccolto: il motore lo divide tra i membri vivi, assegna il resto all'eroe principale dell'avventura (o al primo membro vivo se è deceduto) e assegna 1 PE per MO ricevuta. Gli oggetti sono inseriti nell'inventario solo quando il DM comunica un destinatario preciso; il risultato è riportato nella cronaca. Il modello può omettere le indicazioni strutturate: se il bottino o gli oggetti non vengono registrati, chiedi chiarimenti oppure usa la matita del creatore. I saldi e gli oggetti precedenti non vengono corretti automaticamente.

### Pubblicazione su Render

Il repository include `render.yaml` per creare un Web Service Render con disco persistente (piano Starter a pagamento). Puoi usarlo come Blueprint oppure impostare manualmente:

- **Build Command:** `python -m compileall -q dnd_web.py dnd_fork.py motore_regole.py regole_aggiuntive.py regole_sessione.py web_auth.py db_backend.py`
- **Start Command:** `python dnd_web.py`
- **Health Check Path:** `/health`
- **Environment:** `DB_LOCATION`, `WEB_USERNAME`, `DnD_USER_PASSWORD`, `GEMINI_API_KEY`
- In modalità locale: disco persistente da almeno 1 GB montato su `/var/data` e `DND_DATA_DIR=/var/data`

Il servizio usa `PORT` fornita da Render e ascolta su `0.0.0.0`. `WEB_USERNAME` identifica l'amministratore e Render genera `DnD_USER_PASSWORD`. L'amministratore crea gli account giocatore dalla pagina Amministrazione; le sessioni attive sono condivise tra account e la cronaca viene aggiornata automaticamente nel browser. Il browser invia un segnale di presenza ogni 10 secondi anche nelle altre pagine dell'applicazione; una sessione non risulta più online dopo 90 secondi senza segnale o al logout. Il creatore resta online se ha almeno un'altra sessione attiva; quando è offline le sue avventure non sono visibili né accessibili per nuovi join. Le avventure senza un creatore associato non vengono mostrate; la loro pulizia resta disponibile all'amministratore. La presenza può essere influenzata dalle sospensioni delle schede o della rete.

**Database e persistenza:** `DB_LOCATION` non distingue maiuscole/minuscole per il valore `local`. In questo caso viene usato SQLite `dnd_becmi.db` e su Render occorre il disco persistente montato su `/var/data` (`DND_DATA_DIR=/var/data`); account e chiave Gemini restano nei file `utenti_web.json` e `.gemini_api_key` sul disco. Se `DB_LOCATION` contiene una connection string `postgres://` o `postgresql://`, l'app usa PostgreSQL remoto per personaggi, avventure, messaggi, account, sessioni e associazioni; il file `utenti_web.json`, se presente al primo avvio e la tabella `web_users` è vuota, viene importato una volta. Per Neon copia la connection string PostgreSQL **pooled** dalla dashboard e impostala in Render come variabile segreta `DB_LOCATION` (in genere inizia con `postgresql://` e include `sslmode=require`); non inserirla nel repository. In modalità remota non è necessario un disco per i dati DB; la chiave salvata dal pannello resta invece locale, quindi usa `GEMINI_API_KEY` oppure conserva `.gemini_api_key` su un disco persistente. Le connessioni PostgreSQL sono gestite da `psycopg`. Passare da SQLite a PostgreSQL non trasferisce automaticamente personaggi, avventure o cronache già salvati nel DB SQLite: esportali/migrali prima del cambio. Il Blueprint è configurato per modalità locale con disco persistente e piano Starter; per usare Neon su Render Free, imposta `DB_LOCATION` nella dashboard, seleziona il piano Free e rimuovi dal servizio sia il disco sia la variabile `DND_DATA_DIR` (il filesystem gratuito resta effimero).

Il repository include lo script principale pronto all'uso:

```bash
python3 dnd-fork.py
```

### Gestione della Chiave API Gemini
Al primo avvio, il programma ti chiederà di inserire la tua chiave API Gemini:
1. **Salvataggio locale facoltativo**: Puoi scegliere di salvarla in `.gemini_api_key` (con permessi protetti `0600`) per non doverla reinserire ai successivi avvii.
2. **Linea di comando**: Puoi passare la chiave direttamente come argomento:
   ```bash
   python3 dnd-fork.py LA_TUA_CHIAVE_API
   ```
3. **Variabile d'ambiente**: Oppure impostare la variabile:
   ```bash
   export GEMINI_API_KEY="LA_TUA_CHIAVE_API"
   python3 dnd-fork.py
   ```
4. **Gestione in-game**: Dal Menu Principale, premi `[K]` per visualizzare la chiave mascherata, cambiarla o eliminare il file salvato.

---

## ⌨️ Comandi di Gioco Rapidi

Durante la partita puoi digitare comandi naturali per il DM oppure utilizzare i comandi rapidi:

| Comando | Descrizione |
|---|---|
| `/help` / `/aiuto` | Mostra la guida comandi e le azioni disponibili |
| `/help pdf` | Genera o apre la guida comandi in PDF A4 (`manuale_comandi_dnd.pdf`) |
| `/inventario` | Mostra equipaggiamento, armi, armatura e monete d'oro |
| `/torcia [on\|off]` | Accende o ripone la torcia nello zaino |
| `/livello` | Verifica e applica gli avanzamenti dovuti in base ai PE del personaggio selezionato, mostrando PF e prossima soglia, senza consumare un turno. Per una decisione esplicita del DM sotto soglia, il creatore può correggere livello e PF con la matita |
| `/magia [personaggio]` / `/grimorio [personaggio]` | Mostra slot, incantesimi preparati e incantesimi appresi compatibili con classe e cerchi accessibili |
| `/catalogo [personaggio]` | Mostra i nomi del catalogo generale della classe, inclusi quelli non appresi o di cerchi ancora non accessibili |
| `Nome: /memorizza <incantesimo>` | Prepara un incantesimo appreso in uno slot libero; se il cerchio è pieno e c'è un solo incantesimo preparato, lo sostituisce. Se ce ne sono più tipi usa `Nome: /memorizza <nuovo> \| <preparato>`; gli slot usati non vengono ripristinati |
| `Nome: /lancia <incantesimo>` | Lancia solo un incantesimo preparato e consuma uno slot; i lanci narrativi non autorizzati vengono rifiutati |
| `/riposo` | Effettua un riposo breve (10m) o lungo (8h, recupera PF e slot) |
| `/scheda pdf` | Esporta la scheda del personaggio in PDF vettoriale A4 |
| `/mappa pdf` | Esporta la mappa tattica e il dossier del dungeon in PDF A4 |
| `/modalita` | Alterna tra Modalità Interattiva (chiamata dadi) e Classica |
| `/incontri` | Regola la frequenza dei mostri erranti (raro, normale, frequente, off) |
| `/suoni` | Attiva o disattiva gli effetti sonori retro 8-bit |
| `/esporta` | Salva la cronaca completa dell'avventura in Markdown |

Il DM mantiene la discrezionalità narrativa anche sulle eccezioni alle regole, incluso un eventuale ritorno in vita; il programma aggiorna lo stato del personaggio solo in seguito a una decisione esplicita del DM.

---

## 📁 Struttura del Repository

```text
├── dnd-fork.py            # Entry point principale CLI
├── dnd_fork.py            # Motore condiviso con l'interfaccia web
├── dnd_web.py             # Entry point del sito web multiplayer
├── motore_regole.py       # Calcoli deterministici per regole 5e e Basic Fantasy
├── regole_aggiuntive.py   # Catalogo e istruzioni delle regole opzionali per avventura
├── regole_sessione.py     # Collegamento condiviso motore/catalogo e comandi di sessione
├── db_backend.py          # Backend SQLite locale / PostgreSQL remoto
├── web_auth.py            # Autenticazione, account e appartenenze
├── utenti_web.json        # Account locali (generato dall'admin, ignorato da Git)
├── db_manager.py          # Modulo per la gestione del database SQLite
├── manuale_comandi_dnd.pdf# Manuale comandi pronto per la stampa
├── avventure_dnd.json     # Dati iniziali delle avventure predefinite
├── personaggi_dnd.json    # Dati iniziali degli eroi pregenerati
├── suoni/                 # Effetti sonori chiptune a 8-bit (.wav)
├── cronache/              # Cartella di output per le cronache esportate (.md)
├── mappe/                 # Cartella di output per le mappe A4 in PDF
├── schede/                # Cartella di output per le schede PG A4 in PDF
├── PROJECT_CONTEXT.md     # Documentazione architetturale dettagliata
└── README.md              # Questo file
```

---

## Licenza e attribuzione

Le opzioni 5e riutilizzano meccaniche dello SRD 5.2.1 secondo CC BY 4.0. Attribuzione richiesta: This work includes material from the System Reference Document 5.2.1 ("SRD 5.2.1") by Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2.1 is licensed under the Creative Commons Attribution 4.0 International License, available at https://creativecommons.org/licenses/by/4.0/legalcode.

Il progetto contiene adattamenti di meccaniche e testi originali; non riproduce testi, tabelle, illustrazioni, loghi o impaginazione di fonti non distribuite con licenza aperta compatibile. È indipendente e non affiliato né approvato dai titolari delle fonti.
