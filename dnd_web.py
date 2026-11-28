import getpass
import io
import json
import os
import re
import shlex
import shutil
import sqlite3
import sys
import tempfile
import threading
import uuid
import webbrowser
import zipfile
from contextlib import ExitStack, redirect_stdout
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit

import db_backend
import dnd_fork as game
import regole_aggiuntive
import regole_sessione
import web_auth


ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
IS_RENDER = bool(os.environ.get("RENDER") or os.environ.get("RENDER_SERVICE_ID"))
DB_LOCATION = os.environ.get("DB_LOCATION", "local").strip()
DATABASE_IS_REMOTE = DB_LOCATION.casefold() != "local"
if DATABASE_IS_REMOTE and not db_backend.is_remote(DB_LOCATION):
    raise ValueError("DB_LOCATION deve essere 'local' oppure una connection string PostgreSQL (postgres:// o postgresql://).")
DATA_DIR_ENV = os.environ.get("DND_DATA_DIR", "").strip()
if IS_RENDER and not DATABASE_IS_REMOTE and not DATA_DIR_ENV:
    raise RuntimeError("DND_DATA_DIR non configurata. Su Render impostala sul mount path del disco persistente (/var/data).")
DATA_DIR = os.path.abspath(DATA_DIR_ENV or ROOT)
os.makedirs(DATA_DIR, exist_ok=True)


def migrate_persistent_data(filename, sqlite_database=False):
    source_path = os.path.join(ROOT, filename)
    target_path = os.path.join(DATA_DIR, filename)
    if os.path.abspath(source_path) == os.path.abspath(target_path) or os.path.exists(target_path) or not os.path.isfile(source_path):
        return
    if sqlite_database:
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix=".migration-", suffix=".db", dir=DATA_DIR, delete=False) as temporary_file:
                temporary_path = temporary_file.name
            source = sqlite3.connect(source_path)
            target = sqlite3.connect(temporary_path)
            try:
                source.backup(target)
            finally:
                target.close()
                source.close()
            os.replace(temporary_path, target_path)
        except Exception:
            if temporary_path and os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise
    else:
        shutil.copy2(source_path, target_path)


DB_FILENAME = os.path.basename(game.DB_FILE)
KEY_FILENAME = os.path.basename(game.KEY_FILE)
migrate_persistent_data("utenti_web.json")
migrate_persistent_data(KEY_FILENAME)
if DATABASE_IS_REMOTE:
    game.DB_FILE = DB_LOCATION
    game.KEY_FILE = os.path.join(DATA_DIR, KEY_FILENAME)
else:
    migrate_persistent_data(DB_FILENAME, sqlite_database=True)
    game.DB_FILE = os.path.join(DATA_DIR, DB_FILENAME)
    game.KEY_FILE = os.path.join(DATA_DIR, KEY_FILENAME)
HOST = os.environ.get("HOST", "0.0.0.0" if IS_RENDER else "127.0.0.1")
PORT = int(os.environ.get("PORT", "8765"))
WEB_USERNAME = os.environ.get("WEB_USERNAME", "")
WEB_PASSWORD = os.environ.get("DnD_USER_PASSWORD", "")
USERS_FILE = os.path.join(DATA_DIR, "utenti_web.json")
DB = game.DnDDatabase(game.DB_FILE)
AUTH_STORE = web_auth.WebAuthStore(game.DB_FILE, USERS_FILE, WEB_USERNAME, WEB_PASSWORD)
LOCK = threading.Lock()
ADVENTURE_LOCKS_LOCK = threading.Lock()
ADVENTURE_LOCKS = {}
RAZZE_PERSONAGGIO = ("Umano", "Elfo", "Nano", "Halfling")
RAZZA_PER_CLASSE_BECMI = {"2": "Elfo", "3": "Nano", "7": "Halfling"}
game.migra_json_in_sqlite(DB)


def api_key_active():
    key = getattr(game, "API_KEY_ATTIVA", "")
    if key:
        return key
    return game.carica_api_key_salvata() or os.environ.get("GEMINI_API_KEY", "").strip()


def api_key_status():
    saved_key = game.carica_api_key_salvata()
    environment_key = os.environ.get("GEMINI_API_KEY", "").strip()
    active_key = api_key_active()
    if active_key and active_key == saved_key:
        source = "file"
    elif active_key and active_key == environment_key:
        source = "variabile d'ambiente"
    elif active_key:
        source = "argomento o pannello admin"
    else:
        source = "non configurata"
    masked = f"{active_key[:4]}…{active_key[-4:]}" if len(active_key) > 8 else "****" if active_key else ""
    return {"configured": bool(active_key), "source": source, "masked": masked}


def strip_ansi_codes(value):
    if isinstance(value, str):
        return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    if isinstance(value, dict):
        return {strip_ansi_codes(key): strip_ansi_codes(item) for key, item in value.items()}
    if isinstance(value, list):
        return [strip_ansi_codes(item) for item in value]
    if isinstance(value, tuple):
        return tuple(strip_ansi_codes(item) for item in value)
    return value


def json_response(handler, status, data, headers=None):
    payload = json.dumps(strip_ansi_codes(data), ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store")
    for name, value in (headers or {}).items():
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(payload)


def adventure_lock_for(adventure_id):
    with ADVENTURE_LOCKS_LOCK:
        return ADVENTURE_LOCKS.setdefault(adventure_id, threading.Lock())


def body_json(handler):
    size = int(handler.headers.get("Content-Length", "0"))
    if not size:
        return {}
    return json.loads(handler.rfile.read(size).decode("utf-8"))


def safe_adventures():
    return DB.carica_tutte_avventure()


def safe_characters():
    return DB.carica_tutti_personaggi()


def character_view(character):
    return {
        "nome": character["nome"],
        "classe": character["classe"],
        "razza": character.get("razza", "Umano"),
        "livello": character["livello"],
        "allineamento": character["allineamento"],
        "deceduto": bool(character.get("deceduto", False)),
        "avventura_morte": character.get("avventura_morte", ""),
        "pf_attuali": character["pf_attuali"],
        "pf_max": character["pf_max"],
        "ca": character["ca"],
        "mo": character["mo"],
        "pe": character["pe"],
        "livello_disponibile": game.livello_disponibile(character),
    }


EDITABLE_CHARACTER_FIELDS = (
    "livello", "allineamento", "forza", "intelligenza", "saggezza", "destrezza",
    "costituzione", "carisma", "pf_attuali", "pf_max", "ca", "mo", "pe",
    "deceduto", "equip", "incantesimi_appresi", "incantesimi_memorizzati", "slot_usati",
)


def editable_character_view(hero):
    return {field: hero[field] for field in EDITABLE_CHARACTER_FIELDS}


def validate_character_edit(hero, changes, adventure):
    if not isinstance(changes, dict) or not changes or set(changes) - set(EDITABLE_CHARACTER_FIELDS):
        raise ValueError("Seleziona almeno un campo modificabile valido.")
    result = dict(hero)
    limits = {
        "livello": (1, 36 if hero.get("immortale") else game.trova_dati_classe(hero["classe"])["max_liv"]),
        "pf_attuali": (0, 1000000), "pf_max": (1, 1000000), "ca": (-100, 100),
        "mo": (0, 1000000000), "pe": (0, 1000000000),
        **{field: (1, 100) for field in ("forza", "intelligenza", "saggezza", "destrezza", "costituzione", "carisma")},
    }
    for field, value in changes.items():
        if field in limits:
            low, high = limits[field]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"Valore non valido per {field}: inserisci un intero tra {low} e {high}.")
        elif field == "allineamento":
            if value not in ("Legale", "Neutrale", "Caotico"):
                raise ValueError("Allineamento non valido.")
        elif field == "deceduto":
            if type(value) is not bool:
                raise ValueError("Stato di morte non valido.")
        elif field in ("equip", "incantesimi_appresi", "incantesimi_memorizzati"):
            if (not isinstance(value, list) or len(value) > 200 or
                    any(not isinstance(item, str) or not item.strip() or len(item) > 200 for item in value)):
                raise ValueError(f"Elenco non valido per {field}.")
            value = [item.strip() for item in value]
        elif field == "slot_usati":
            if not isinstance(value, dict) or any(
                not isinstance(key, str) or key not in tuple(str(n) for n in range(1, 10)) or
                type(count) is not int or count < 0 or count > 100 for key, count in value.items()
            ):
                raise ValueError("Slot usati non validi: indica un oggetto JSON con cerchi da 1 a 9 e conteggi interi non negativi.")
        result[field] = value
    if result["pf_attuali"] > result["pf_max"]:
        raise ValueError("I PF attuali non possono superare i PF massimi.")
    if result["deceduto"] and result["pf_attuali"] > 0:
        raise ValueError("Un personaggio deceduto deve avere 0 PF.")
    if not result["deceduto"] and result["pf_attuali"] == 0 and "morte_5e" not in regole_sessione.regole_attive(adventure):
        raise ValueError("Senza tiri salvezza contro morte un personaggio a 0 PF è deceduto.")
    slots = game.slot_incantesimi_per_cerchio(result["classe"], result["livello"], result.get("immortale", False))
    if "slot_usati" in changes or "livello" in changes:
        if any(count > slots.get(int(circle), 0) for circle, count in result["slot_usati"].items()):
            raise ValueError("Gli slot usati superano quelli disponibili per classe e livello.")
    if "incantesimi_appresi" in changes:
        classe = result["classe"].lower()
        tipo_appreso = "arcano" if classe in ("mago", "elfo") else "divino" if classe in ("chierico", "druido", "paladino") else None
        learned = result["incantesimi_appresi"]
        if len(set(learned)) != len(learned):
            raise ValueError("Gli incantesimi appresi non possono contenere duplicati.")
        for spell in learned:
            info = game.INCANTESIMI_DATABASE.get(spell)
            if not info or info["tipo"] != tipo_appreso:
                raise ValueError(f"Incantesimo non valido per la classe: {spell}.")
    if "incantesimi_memorizzati" in changes or "livello" in changes or "incantesimi_appresi" in changes:
        tipo = "arcano" if result["classe"].lower() in ("mago", "elfo") else "divino"
        counts = {}
        for spell in result["incantesimi_memorizzati"]:
            info = game.INCANTESIMI_DATABASE.get(spell)
            if not info or info["tipo"] != tipo or info["cerchio"] not in slots:
                raise ValueError(f"Incantesimo non disponibile per questo personaggio: {spell}.")
            if spell not in result["incantesimi_appresi"]:
                raise ValueError(f"Incantesimo preparato ma non appreso: {spell}. Correggi entrambi gli elenchi.")
            circle = info["cerchio"]
            counts[circle] = counts.get(circle, 0) + 1
            if counts[circle] > slots[circle]:
                raise ValueError(f"Troppi incantesimi preparati per il cerchio {circle}.")
    if result["deceduto"] and not hero.get("deceduto"):
        result["avventura_morte"] = adventure["titolo"]
    elif not result["deceduto"]:
        result["avventura_morte"] = ""
    return result


def adventure_view(adventure):
    party = adventure.get("party") or [adventure.get("eroe", "Valen di Corvobianco")]
    storia = adventure.get("storia", [])
    return {
        "id": adventure["id"],
        "titolo": adventure["titolo"],
        "party": party,
        "data": adventure.get("data", ""),
        "modulo_pdf": adventure.get("modulo_pdf", ""),
        "modalita": adventure.get("stato_dungeon", {}).get("modalita_gioco", game.MODALITA_GIOCO),
        "regole_aggiuntive": adventure.get("stato_dungeon", {}).get("regole_aggiuntive", []),
        "storia": [
            {
                "role": message["role"],
                "text": "".join(part.get("text", "") for part in message.get("parts", []))
            }
            for message in storia[-200:]
            if message.get("parts")
        ],
    }


def get_party(adventure, characters):
    party_names = adventure.get("party") or [adventure.get("eroe", "Valen di Corvobianco")]
    party = []
    for name in party_names:
        hero = characters.get(name)
        if not hero:
            _, hero = game.normalizza_personaggio_json(name, {})
            DB.salva_personaggio(hero)
            characters = DB.carica_tutti_personaggi()
            hero = characters[name]
        party.append(hero)
    return party


def action_actor_override(action, party_names):
    stripped = action.strip()
    if not stripped:
        return None
    for name in sorted(party_names, key=len, reverse=True):
        if stripped[:len(name)].casefold() != name.casefold():
            continue
        remainder = stripped[len(name):]
        if not remainder or not (remainder[0].isspace() or remainder[0] in ":,-—"):
            continue
        actor_action = remainder.lstrip(" \\t:,-—").strip()
        if actor_action:
            return name, actor_action
    return None


def parse_party_action_lines(action, party_names):
    lines = [line.strip() for line in action.splitlines() if line.strip()]
    if len(lines) < 2:
        return None

    parsed = [action_actor_override(line, party_names) for line in lines]
    if any(item is None for item in parsed):
        return []
    return parsed


def is_unverified_spell_cast(action):
    text = action.casefold()
    casting_verb = r"\b(?:lancia|lancio|lanciare|lanciamo|lanciate|cast|casts|casta|castare)\b"
    spell_names = sorted(game.INCANTESIMI_DATABASE, key=len, reverse=True)
    mentions_spell = any(spell.casefold() in text for spell in spell_names)
    mentions_spellcasting = re.search(r"\bincantesim\w*\b", text) is not None
    return (mentions_spell or mentions_spellcasting) and re.search(casting_verb, text) is not None


def resolve_web_spell_cast(action, party, actor_name):
    command, _, spell_query = action.strip().partition(" ")
    if command.casefold() not in ("/lancia", "/cast"):
        return False, "", ""

    actor = next((hero for hero in party if hero["nome"].casefold() == actor_name.casefold()), None)
    if actor is None:
        return True, "Personaggio non trovato nel party.", ""

    available = actor.get("incantesimi_memorizzati", [])
    if not spell_query.strip():
        spells = ", ".join(available) if available else "nessuno"
        return True, f"Sintassi: {actor['nome']}: /lancia <incantesimo>. Preparati disponibili: {spells}.", ""

    query = spell_query.strip().casefold()
    matches = [spell for spell in available if query == spell.casefold()]
    if not matches:
        matches = [spell for spell in available if query in spell.casefold()]
    if len(matches) != 1:
        spells = ", ".join(available) if available else "nessuno"
        message = (
            f"Incantesimo non preparato o non univoco per {actor['nome']}. "
            f"Incantesimi preparati disponibili: {spells}."
        )
        return True, message, ""

    spell = matches[0]
    if spell not in game.incantesimi_disponibili_per_eroe(actor):
        return True, f"L'incantesimo {spell} non è appreso o non è disponibile per questo personaggio; lancio annullato.", ""
    spell_data = game.INCANTESIMI_DATABASE.get(spell)
    if not spell_data:
        return True, f"L'incantesimo {spell} non ha dati validi nel catalogo; lancio annullato.", ""

    slots = game.slot_incantesimi_per_cerchio(
        actor["classe"], actor["livello"], actor.get("immortale", False)
    )
    circle = spell_data["cerchio"]
    used = actor.setdefault("slot_usati", {}).get(str(circle), 0)
    total = slots.get(circle, 0)
    if total <= 0 or used >= total:
        return True, f"Nessuno slot disponibile per l'incantesimo {spell}; lancio annullato.", ""

    actor["slot_usati"][str(circle)] = used + 1
    actor["incantesimi_memorizzati"].remove(spell)
    authorized_action = (
        f"[LANCIO INCANTESIMO AUTORIZZATO DAL MOTORE: {actor['nome']} lancia {spell} "
        f"(cerchio {circle}); uno slot consumato. Effetto catalogato: {spell_data['desc']}]"
    )
    return True, "", authorized_action


def capture_console(callback):
    output = io.StringIO()
    with redirect_stdout(output):
        result = callback()
    text = output.getvalue().strip()
    return text, result


def web_export_kind(action):
    command = " ".join(str(action).strip().lower().split())
    if command in ("/help pdf", "/comandi pdf", "/esporta manuale", "/esporta comandi", "/esporta help"):
        return "manual"
    if command in ("/scheda pdf", "/schedapdf"):
        return "character"
    if command in ("/esporta scheda", "/esporta schede", "/esporta schedapdf"):
        return "sheets"
    if command.startswith(("/mappa pdf", "/mappapdf")) or command in ("/esporta mappa", "/esporta mappapdf", "/export mappa"):
        return "map"
    if command == "/salva_cronaca" or command.startswith(("/esporta", "/export")):
        return "chronicle"
    return None


def create_web_export(kind, adventure, party):
    if kind == "manual":
        _, path = capture_console(lambda: game.aggiorna_manuale_comandi_pdf(forza=True, silenzioso=False))
    elif kind == "character":
        _, path = capture_console(lambda: game.esporta_scheda_pdf_a4(party[0]))
    elif kind == "sheets":
        _, path = capture_console(lambda: [game.esporta_scheda_pdf_a4(hero) for hero in party])
    elif kind == "map":
        _, path = capture_console(lambda: game.esporta_mappa_pdf_a4(adventure, party))
    else:
        _, path = capture_console(lambda: game.esporta_cronaca_avventura(DB, adventure, party))

    paths = path if isinstance(path, list) else [path]
    allowed_directories = {
        os.path.realpath(ROOT),
        *(os.path.realpath(os.path.join(ROOT, directory)) for directory in ("mappe", "schede", "cronache")),
    }
    for artifact_path in paths:
        if not isinstance(artifact_path, str) or not os.path.isfile(artifact_path):
            raise FileNotFoundError("L'esportazione non ha prodotto un file scaricabile.")
        resolved_path = os.path.realpath(artifact_path)
        if os.path.dirname(resolved_path) not in allowed_directories:
            raise ValueError("Il file generato si trova fuori dalle cartelle di esportazione consentite.")

    if not paths:
        raise FileNotFoundError("Nessun file è stato generato.")
    if len(paths) == 1:
        artifact_path = os.path.realpath(paths[0])
        filename = os.path.basename(artifact_path)
        content_type = "application/pdf" if filename.lower().endswith(".pdf") else "text/markdown; charset=utf-8"
        with open(artifact_path, "rb") as artifact:
            return filename, content_type, artifact.read()

    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        used_names = set()
        for index, artifact_path in enumerate(paths, start=1):
            filename = os.path.basename(artifact_path)
            archive_name = filename
            if archive_name in used_names:
                stem, extension = os.path.splitext(filename)
                archive_name = f"{stem}_{index}{extension}"
            used_names.add(archive_name)
            archive.write(artifact_path, archive_name)
    return "schede_personaggi.zip", "application/zip", archive_buffer.getvalue()


REST_MARKER = re.compile(r"\[ESITO DM:\s*RIPOSO\b[^\]\r\n]*\]", re.IGNORECASE)
REST_PROMPT = (
    "\nRIPOSO NARRATIVO: se in questa risposta decidi che uno o più personaggi hanno COMPLETATO "
    "una o più notti intere di riposo, aggiungi un solo marcatore interno "
    "[ESITO DM: RIPOSO|NomeEsatto1,NomeEsatto2|N], con i soli personaggi che hanno completato "
    "tutte le N notti (da 1 a 30). Non includere i deceduti. Non emetterlo per riposi previsti, "
    "iniziati o interrotti, né per riposi già registrati nella cronaca o per narrare un comando /regola. "
    "Il motore calcola guarigione e slot e rimuove il marcatore. Riporta nei riquadri i PF prima "
    "del recupero: il motore li aggiornerà.\n"
)


def applica_riposo_lungo_web(adventure, heroes, nights=1):
    if "riposo_5e" not in regole_sessione.regole_attive(adventure):
        return game.applica_riposo_lungo_becmi(heroes, nights)
    report = []
    for _ in range(nights):
        for hero in heroes:
            if hero.get("deceduto"):
                continue
            report.append(regole_sessione.esegui_comando(
                adventure, heroes, f"/regola riposo lungo {shlex.quote(hero['nome'])}",
                game.trova_dati_classe, game.slot_incantesimi_per_cerchio,
            ))
            if hero["pf_attuali"] > 0:
                adventure["stato_dungeon"]["stato_regole_deterministiche"].setdefault(
                    "tiri_salvezza_morte", {}
                ).pop(hero["nome"], None)
    return report


def applica_riposo_narrato(response, adventure, party, consentito=True):
    markers = list(REST_MARKER.finditer(response))
    if not markers:
        return response
    response = REST_MARKER.sub("", response).strip()
    match = re.fullmatch(r"\[ESITO DM:\s*RIPOSO\|([^|\]\r\n]+)\|(\d+)\]", markers[0].group(), re.IGNORECASE)
    names = [name.strip() for name in match.group(1).split(",")] if match else []
    by_name = {hero["nome"].casefold(): hero for hero in party}
    keys = [name.casefold() for name in names]
    valid = (consentito and len(markers) == 1 and match and 1 <= int(match.group(2)) <= 30
             and all(key in by_name and not by_name[key].get("deceduto") for key in keys)
             and len(keys) == len(set(keys)))
    if not valid:
        return response + "\n\n[Il riposo non è stato applicato: esito del DM non valido o ambiguo. Usa /riposo lungo se necessario.]"
    heroes = [by_name[key] for key in keys]
    report = applica_riposo_lungo_web(adventure, heroes, int(match.group(2)))
    for hero in heroes:
        pattern = rf"(\[\s*{re.escape(hero['nome'])}\s*\|\s*PF:\s*)-?\d+(\s*/\s*\d+)"
        response = re.sub(pattern, lambda m: f"{m.group(1)}{hero['pf_attuali']}{m.group(2)}", response, flags=re.IGNORECASE)
    return response + "\n\n[Riposo completato - risultato del motore]\n" + "\n".join(report)


def execute_slash(adventure, party, action, actor_name=None):
    stripped = action.strip()
    lower = stripped.lower()
    eroi = party

    if lower in ("/help", "/aiuto", "/comandi", "/help pdf", "/comandi pdf"):
        if lower in ("/help pdf", "/comandi pdf"):
            text, _ = capture_console(lambda: game.aggiorna_manuale_comandi_pdf(forza=True, silenzioso=False))
        else:
            text = game.HELP_TESTO + (
                "\n\nComandi web per il DM:\n"
                "  /dm <messaggio>   Domanda o correzione fuori gioco, anche su più righe.\n"
                "  /info <messaggio> Alias di /dm.\n"
                "  /magia [personaggio] o /grimorio [personaggio]   Slot, preparati e incantesimi appresi.\n"
                "  /catalogo [personaggio]   Catalogo generale della classe, anche non appreso.\n"
                "  /livello   Verifica e applica eventuali avanzamenti dovuti per PE senza consumare un turno.\n"
                "  Nome: /memorizza <incantesimo> [| <preparato>]   Prepara o sostituisce un incantesimo dello stesso cerchio."
            )
        return True, text

    if lower in ("/livello", "/levelup"):
        selected = next((hero for hero in eroi if hero["nome"].casefold() == (actor_name or "").casefold()), None)
        if selected is None:
            return True, "Personaggio non trovato nel party."
        text, _ = capture_console(lambda: game.verifica_livello_comando(selected))
        return True, text

    if lower.startswith(("/inventario", "/zaino", "/equip")):
        command = lower.split(maxsplit=1)[0]
        name = stripped[len(command):].strip()
        if name and name.lower() not in ("party", "tutti"):
            selected = next((e for e in eroi if e["nome"].lower() == name.lower()), None)
            text, _ = capture_console(lambda: game.mostra_inventario(selected) if selected else print("Personaggio non trovato."))
        else:
            text, _ = capture_console(lambda: game.mostra_inventario_party(eroi))
        return True, text

    if lower == "/catalogo" or lower.startswith("/catalogo "):
        name = stripped[len("/catalogo"):].strip() or actor_name or ""
        selected = next((hero for hero in eroi if hero["nome"].casefold() == name.casefold()), None)
        if selected is None:
            return True, f"Personaggio non trovato: {name}."
        classe = selected["classe"].casefold()
        tipo = "arcano" if classe in ("mago", "elfo") else "divino" if classe in ("chierico", "druido", "paladino") else None
        if tipo is None:
            return True, f"{selected['nome']} non ha un catalogo di incantesimi per la sua classe."
        lines = [f"Catalogo generale {tipo} (non indica gli incantesimi appresi):"]
        lines.extend(f"  {nome} ({info['cerchio']}° cerchio) — {info['desc']}"
                     for nome, info in game.INCANTESIMI_DATABASE.items() if info["tipo"] == tipo)
        lines.append("Il creatore può aggiornare gli incantesimi appresi con la matita nel pannello Partita.")
        return True, "\n".join(lines)

    magic_commands = ("/magia", "/incantesimi", "/grimorio", "/spells")
    magic_command = next((command for command in magic_commands if lower == command or lower.startswith(command + " ")), None)
    if magic_command:
        name = stripped[len(magic_command):].strip()
        spellcasters = [
            hero for hero in eroi
            if game.slot_incantesimi_per_cerchio(
                hero["classe"], hero["livello"], hero.get("immortale", False)
            )
        ]
        if name:
            selected = next((hero for hero in eroi if hero["nome"].casefold() == name.casefold()), None)
            if selected is None:
                return True, f"Personaggio non trovato: {name}."
        else:
            selected = spellcasters[0] if spellcasters else (eroi[0] if eroi else None)
        if selected is None:
            return True, "Nessun personaggio disponibile nel party."
        text, _ = capture_console(lambda: game.mostra_grimorio_e_incantesimi(selected))
        return True, text

    if lower == "/regola" or lower.startswith("/regola "):
        text, _ = capture_console(lambda: print(game.esegui_comando_regola(adventure, eroi, stripped)))
        return True, text

    if lower.startswith("/lancia"):
        text, _ = capture_console(lambda: game.gestisci_comando_lancia(DB, eroi, adventure, stripped))
        return True, text

    if lower == "/memorizza" or lower.startswith("/memorizza "):
        selected = next((hero for hero in eroi if hero["nome"].casefold() == (actor_name or "").casefold()), None)
        if selected is None:
            return True, "Personaggio non trovato nel party."
        query = stripped[len("/memorizza"):].strip()
        if not query:
            return True, f"Uso: {selected['nome']}: /memorizza <nome incantesimo> [| <incantesimo da sostituire>]. Consulta /magia {selected['nome']} per gli incantesimi appresi."
        parts = [part.strip() for part in query.split("|")]
        if len(parts) > 2 or any(not part for part in parts):
            return True, "Sintassi: /memorizza <nuovo incantesimo> [| <incantesimo da sostituire>]."
        query = parts[0]
        previous = parts[1] if len(parts) == 2 else ""
        available = game.incantesimi_disponibili_per_eroe(selected)
        matches = [name for name in available if name.casefold() == query.casefold()]
        if not matches:
            matches = [name for name in available if query.casefold() in name.casefold()]
        if len(matches) != 1:
            return True, "Incantesimo non appreso, non disponibile o non univoco. Consulta /magia."
        spell = matches[0]
        try:
            return True, game.prepara_incantesimo(selected, spell, previous)
        except ValueError as exc:
            return True, str(exc)

    if lower.startswith("/torcia"):
        subcmd = stripped[len("/torcia"):].strip()
        text, _ = capture_console(
            lambda: game.gestisci_comando_torcia(DB, eroi, adventure, subcmd, actor_name=actor_name)
        )
        return True, text

    if lower == "/ambiente" or lower.startswith("/ambiente "):
        subcmd = stripped[len("/ambiente"):].strip()
        valid = ("taverna", "locanda", "osteria", "luce", "citta", "città", "villaggio", "giorno", "sole",
                 "dungeon", "sotterraneo", "cripta", "caverna", "buio", "notte", "auto", "ripristina", "reset")
        if subcmd.casefold() not in valid:
            return True, "Uso: /ambiente taverna, citta, giorno, dungeon, notte oppure auto."
        text, _ = capture_console(lambda: game.gestisci_comando_ambiente(DB, adventure, subcmd))
        return True, text

    if lower.startswith("/incontri"):
        subcmd = stripped[len("/incontri"):].strip()
        text, _ = capture_console(lambda: game.gestisci_comando_incontri(DB, adventure, subcmd))
        return True, text

    if lower.startswith("/modalita"):
        subcmd = stripped[len("/modalita"):].strip()
        text, _ = capture_console(lambda: game.gestisci_comando_modalita(DB, adventure, subcmd))
        return True, text

    if lower == "/riposo" or lower.startswith("/riposo "):
        tipo = lower[len("/riposo"):].strip()
        if tipo not in ("breve", "lungo"):
            return True, "Uso: /riposo breve oppure /riposo lungo (per il party)."
        if "riposo_5e" in regole_sessione.regole_attive(adventure):
            if tipo == "breve":
                return True, 'Con riposo 5e usa /regola riposo breve "Nome PG" <dadi vita>.'
            return True, "\n".join(applica_riposo_lungo_web(adventure, eroi))
        text, narrato = capture_console(lambda: game.gestisci_comando_riposo(
            DB, eroi, adventure, scelta="1" if tipo == "breve" else "2"
        ))
        return True, text + ("\n" + narrato if narrato else "")

    if lower in ("/scheda pdf", "/schedapdf"):
        text, _ = capture_console(lambda: print(game.esporta_scheda_pdf_a4(eroi[0])))
        return True, text

    if lower.startswith("/mappa pdf") or lower.startswith("/mappapdf") or lower == "/esporta mappa":
        text, _ = capture_console(lambda: print(game.esporta_mappa_pdf_a4(adventure, eroi)))
        return True, text

    if lower.startswith("/esporta"):
        subcommand = lower[len("/esporta"):].strip()
        if subcommand in ("mappa", "mappapdf"):
            text, _ = capture_console(lambda: print(game.esporta_mappa_pdf_a4(adventure, eroi)))
        elif subcommand in ("scheda", "schede", "schedapdf"):
            text, _ = capture_console(lambda: [print(game.esporta_scheda_pdf_a4(hero)) for hero in eroi])
        else:
            text, _ = capture_console(lambda: print(game.esporta_cronaca_avventura(DB, adventure, eroi)))
        return True, text

    if lower in ("/suoni", "/suoni test", "/suoni prova", "/audio", "/audio test", "/audio prova"):
        command = lower.split(maxsplit=1)[0]
        sub = lower[len(command):].strip()
        if sub in ("test", "prova"):
            text, _ = capture_console(game.testa_effetti_sonori)
        else:
            game.SUONI_ATTIVI = not game.SUONI_ATTIVI
            text = "Effetti sonori attivi." if game.SUONI_ATTIVI else "Effetti sonori disattivati."
        return True, text

    if stripped.startswith("/") and not re.fullmatch(r"/\d*d\d+(?:[+-]\d+)?", lower):
        return True, "Comando non riconosciuto o non disponibile sul web. Usa /help per i comandi disponibili."
    return False, ""


LOOT_MARKER =AMBIENTE_PROMPT = (
    "\nILLUMINAZIONE: indica l'ambiente effettivo del party alla fine della scena con "
    "[Ambiente: taverna], [Ambiente: giorno] per esterni illuminati, oppure "
    "[Ambiente: buio] per dungeon, interni bui o esterni notturni. "
    "Non indicare un luogo soltanto menzionato o una destinazione non raggiunta.\n"
)


def aggiorna_ambiente_web(adventure, response):
    state = adventure.setdefault("stato_dungeon", {})
    light, name, manual = game.rileva_ambiente_e_luce(response, st_attuale=state)
    state.update(luce_ambientale=light, ambiente_nome=name, ambiente_manuale=manual)
    if light:
        adventure["buio_totale"] = False


LOOT_MARKER = re.compile(r"\[ESITO DM:\s*(?:TESORO|OGGETTO)\b[^\]\r\n]*\]", re.IGNORECASE)
LOOT_PROMPT = (
    "\nTESORI E INVENTARIO: quando un totale di monete d'oro viene realmente raccolto come bottino "
    "comune in questa risposta, emetti esattamente [ESITO DM: TESORO|totale] con il totale intero "
    "una sola volta. Il motore lo divide tra i membri vivi del party e assegna il resto al capo "
    "spedizione; assegna anche 1 PE per MO ricevuta. Non aggiungere il totale a ciascun personaggio. "
    "Quando un oggetto viene effettivamente assegnato a un personaggio, emetti "
    "[ESITO DM: OGGETTO|NomeEsatto|descrizione], uno per oggetto o gruppo di oggetti, "
    "ad esempio [ESITO DM: OGGETTO|Elara|Mantello di Elvenkind] o "
    "[ESITO DM: OGGETTO|Kael|10 Frecce]. Usa il nome e la quantità precisi. "
    "Non assegnare oggetti semplicemente scoperti, né duplicare oggetti già posseduti o eventi "
    "già avvenuti; se il destinatario è incerto chiedi ai giocatori. I marcatori vengono rimossi "
    "e il motore riporta i risultati registrati. Per correzioni fuori gioco usa i riquadri.\n"
)


def applica_bottino_dm(response, party, adventure, allow_treasure=True):
    markers = list(LOOT_MARKER.finditer(response))
    treasure = [item for item in markers if re.match(r"\[ESITO DM:\s*TESORO\b", item.group(), re.IGNORECASE)]
    objects = [item for item in markers if item not in treasure]
    response = LOOT_MARKER.sub("", response).strip()
    report = []
    if treasure:
        match = re.fullmatch(r"\[ESITO DM:\s*TESORO\|(\d{1,9})\]", treasure[0].group(), re.IGNORECASE)
        recipients = [hero for hero in party if not hero.get("deceduto")]
        if not allow_treasure or len(treasure) != 1 or not match or int(match.group(1)) <= 0 or not recipients:
            report.append("Tesoro non applicato: indicazione del DM non valida o ambigua; verifica e correggi manualmente.")
        else:
            total = int(match.group(1))
            leader = next((hero for hero in recipients if hero['nome'].casefold() == str(adventure.get('eroe', '')).casefold()), recipients[0])
            share, remainder = divmod(total, len(recipients))
            entries = []
            for hero in recipients:
                awarded = share + (remainder if hero is leader else 0)
                hero['mo'] += awarded
                hero['pe'] += awarded
                entries.append(f"{hero['nome']}: +{awarded} MO e +{awarded} PE")
            report.append(f"Tesoro di {total} MO ripartito (resto a {leader['nome']}): " + '; '.join(entries) + '.')
    seen = set()
    for marker in objects:
        match = re.fullmatch(r"\[ESITO DM:\s*OGGETTO\|([^|\]\r\n]{1,60})\|([^|\]\r\n]{1,200})\]", marker.group(), re.IGNORECASE)
        if not match:
            report.append("Oggetto non registrato: indicazione del DM non valida; verifica e correggi manualmente.")
            continue
        name, item = (part.strip() for part in match.groups())
        hero = next((hero for hero in party if hero['nome'].casefold() == name.casefold()), None)
        key = (name.casefold(), item.casefold())
        if not hero or hero.get('deceduto') or not item or key in seen:
            report.append(f"Oggetto non registrato per {name}: destinatario o indicazione non valida o duplicata.")
            continue
        seen.add(key)
        if any(existing.strip().casefold() == item.casefold() for existing in hero.get('equip', [])):
            report.append(f"{name}: {item} è già presente nell'inventario; non duplicato.")
            continue
        hero.setdefault('equip', []).append(item)
        report.append(f"{hero['nome']}: aggiunto {item} all'inventario.")
    if markers:
        for hero in party:
            pattern = rf"(\[\s*{re.escape(hero['nome'])}\s*\|[^\]\r\n]*?\|\s*MO:\s*)\d+(\s*\|\s*PE:\s*)\d+"
            response = re.sub(pattern, lambda m: f"{m.group(1)}{hero['mo']}{m.group(2)}{hero['pe']}", response, flags=re.IGNORECASE)
    if report:
        response += "\n\n[Bottino - risultato del motore]\n" + "\n".join(report)
    return response


def applica_risposta_dm(response, party, adventure, death_saves_enabled, is_rule_resolution=False, allow_rest=True, direct_dm=False):
    previously_alive = {
        hero["nome"]: not hero.get("deceduto", False) and hero["pf_attuali"] > 0
        for hero in party
    }
    treasure_present = any(re.match(r"\[ESITO DM:\s*TESORO\b", marker.group(), re.IGNORECASE) for marker in LOOT_MARKER.finditer(response))
    gold_increase = any(
        any(int(match.group(1)) > hero['mo'] for match in re.finditer(
            rf"\[\s*{re.escape(hero['nome'])}\s*\|[^\]\r\n]*?\|\s*MO:\s*(\d+)", response, re.IGNORECASE
        )) for hero in party
    )
    block_gold = treasure_present or (gold_increase and not direct_dm)
    invalid_pf = []
    if not is_rule_resolution:
        for hero in party:
            match = re.search(rf"\[\s*{re.escape(hero['nome'])}\s*\|\s*PF:\s*(-?\d+)\s*/\s*(\d+)", response, re.IGNORECASE)
            if match and (int(match.group(2)) <= 0 or int(match.group(1)) > int(match.group(2))):
                invalid_pf.append(hero['nome'])
        game.aggiorna_party_da_riquadro(party, response, adventure, aggiorna_mo_pe=not block_gold, solo_nominativi=True, avanzamento_automatico=False)
    response = game.applica_decisioni_resurrezione_dm(
        response, party, adventure, leggi_riquadri=not is_rule_resolution
    )
    for hero in party:
        if hero["pf_attuali"] <= 0 and not death_saves_enabled and not hero.get("deceduto"):
            hero["deceduto"] = True
            hero["avventura_morte"] = adventure["titolo"]
        elif previously_alive[hero["nome"]] and hero.get("deceduto"):
            hero["avventura_morte"] = adventure["titolo"]
    response = applica_bottino_dm(response, party, adventure, allow_treasure=not is_rule_resolution)
    if block_gold and not treasure_present:
        for hero in party:
            pattern = rf"(\[\s*{re.escape(hero['nome'])}\s*\|[^\]\r\n]*?\|\s*MO:\s*)\d+(\s*\|\s*PE:\s*)\d+"
            response = re.sub(pattern, lambda m: f"{m.group(1)}{hero['mo']}{m.group(2)}{hero['pe']}", response, flags=re.IGNORECASE)
        response += "\n\n[Bottino non registrato: il DM non ha specificato il totale da ripartire. Chiedi chiarimenti o usa la modifica del creatore.]"
    if invalid_pf:
        response += "\n\n[PF non registrati per " + ", ".join(invalid_pf) + ": il riquadro del DM contiene valori non validi. Chiedi una correzione o usa la matita del creatore.]"
    return applica_riposo_narrato(response, adventure, party, consentito=allow_rest and not is_rule_resolution)


def perform_action(adventure_id, action, user):
    with adventure_lock_for(adventure_id):
        with LOCK:
            adventure = safe_adventures().get(adventure_id)
            if not adventure:
                return 404, {"error": "Avventura non trovata."}
            characters = safe_characters()
            party = get_party(adventure, characters)
        if not AUTH_STORE.is_member(user["id"], adventure_id):
            return 403, {"error": "Unisciti all'avventura prima di inviare azioni."}
        direct_dm = re.match(r"^/(?:dm|info)(?=\s|$)", action, re.IGNORECASE)
        if direct_dm:
            question = action[direct_dm.end():].strip()
            if not question:
                return 400, {"error": "Scrivi una domanda dopo /dm o /info."}
            if "[LANCIO INCANTESIMO AUTORIZZATO DAL MOTORE:" in question.upper():
                return 400, {"error": "Il testo di autorizzazione al lancio è riservato al motore; usa /lancia."}
            key = api_key_active()
            if not key:
                return 400, {"error": "Chiave Gemini non configurata."}
            message = f"[Domanda al DM - {user['username']}] {question}"
            adventure["storia"].append({"role": "user", "parts": [{"text": message}]})
            with LOCK:
                DB.aggiungi_messaggio(adventure_id, "user", message)
            response = game.chiama_gemini(
                adventure["storia"], key,
                game.costruisci_system_prompt(party, adventure) + LOOT_PROMPT
                + "\nDOMANDA FUORI GIOCO: rispondi direttamente al giocatore e gestisci eventuali correzioni richieste. "
                  "Non attribuire azioni ai personaggi, non far avanzare il tempo, non consumare risorse, "
                  "non narrare riposi o lanci di incantesimi. Riporta eventuali correzioni nei riquadri del party.\n",
                desc_attesa="sta rispondendo alla domanda",
            )
            death_saves_enabled = "morte_5e" in regole_sessione.regole_attive(adventure)
            response = applica_risposta_dm(response, party, adventure, death_saves_enabled, allow_rest=False, direct_dm=True)
            adventure["storia"].append({"role": "model", "parts": [{"text": response}]})
            with LOCK:
                for hero in party:
                    DB.salva_personaggio(hero, permette_zero_pf=death_saves_enabled)
                DB.aggiungi_messaggio(adventure_id, "model", response)
                DB.salva_metadati_avventura(adventure)
            return 200, {"ok": True, "adventure": adventure_view(adventure)}
        party_names = adventure.get("party") or [adventure.get("eroe", "Valen di Corvobianco")]
        character_name = AUTH_STORE.member_character(user["id"], adventure_id)
        owned_names = {name.casefold() for name in AUTH_STORE.character_names(user["id"])}
        party_names_normalized = {name.casefold() for name in party_names}
        if not character_name or character_name.casefold() not in owned_names or character_name.casefold() not in party_names_normalized:
            character_name = next((name for name in party_names if name.casefold() in owned_names), None)
            if not character_name:
                return 409, {"error": "Non è possibile identificare il tuo personaggio in questa avventura. Contatta il proprietario della sessione."}
            AUTH_STORE.set_member_character(user["id"], adventure_id, character_name)

        party_actions = parse_party_action_lines(action, party_names)
        if party_actions == []:
            return 400, {"error": "Ogni riga deve iniziare con il nome di un personaggio del party, seguito dalla sua azione. Per una domanda diretta usa /dm seguito dal messaggio."}
        multi_actor_actions = party_actions is not None
        if multi_actor_actions:
            for requested_actor, actor_action in party_actions:
                if requested_actor.casefold() not in owned_names:
                    return 403, {"error": f"Non puoi agire con il personaggio {requested_actor}: non è associato al tuo account."}
                if actor_action.startswith("/"):
                    return 400, {"error": "I comandi con / vanno inviati separatamente; le azioni dei personaggi possono essere inviate insieme."}
                actor = next((hero for hero in party if hero["nome"].casefold() == requested_actor.casefold()), None)
                if actor is None or actor.get("deceduto") or actor["pf_attuali"] <= 0:
                    return 403, {"error": f"{requested_actor} non è cosciente e non può agire."}
            action = "\n".join(f"[{name}] {actor_action}" for name, actor_action in party_actions)
        else:
            actor_override = action_actor_override(action, party_names)
            if actor_override:
                requested_actor, action = actor_override
                if requested_actor.casefold() not in owned_names:
                    return 403, {"error": f"Non puoi agire con il personaggio {requested_actor}: non è associato al tuo account."}
                character_name = requested_actor
        if "[LANCIO INCANTESIMO AUTORIZZATO DAL MOTORE:" in action.upper():
            return 400, {"error": "Il testo di autorizzazione al lancio è riservato al motore; usa /lancia."}

        selected_character = next(
            (hero for hero in party if hero["nome"].casefold() == character_name.casefold()),
            None,
        )
        if selected_character is None:
            return 403, {"error": "Questo personaggio è nel cimitero e non può più giocare."}
        character_name = selected_character["nome"]
        death_saves_enabled = "morte_5e" in regole_sessione.regole_attive(adventure)
        slash_parts = action.strip().lower().split(maxsplit=2)
        is_rule_command = bool(slash_parts and slash_parts[0] == "/regola")
        is_rule_resolution = (
            is_rule_command and len(slash_parts) > 1
            and slash_parts[1] not in ("help", "aiuto")
        )
        is_death_save_action = is_rule_resolution and slash_parts[1] == "morte"
        if selected_character.get("deceduto") or (
            selected_character["pf_attuali"] <= 0
            and not (death_saves_enabled and is_death_save_action)
        ):
            return 403, {"error": "Questo personaggio è nel cimitero e non può più giocare."}

        key = api_key_active() if is_rule_resolution else None
        if is_rule_resolution and not key:
            return 400, {"error": "Chiave Gemini non configurata."}

        spell_command, spell_output, authorized_spell_action = resolve_web_spell_cast(
            action, party, character_name
        )
        if spell_command and not authorized_spell_action:
            return 200, {
                "ok": True,
                "output": spell_output,
                "slash": True,
                "adventure": adventure_view(adventure),
            }
        if not spell_command and is_unverified_spell_cast(action):
            return 200, {
                "ok": True,
                "output": f"Lancio non eseguito: usa {character_name}: /lancia <incantesimo> per verificare preparazione e slot.",
                "slash": True,
                "adventure": adventure_view(adventure),
            }
        if authorized_spell_action:
            if key is None:
                key = api_key_active()
            if not key:
                return 400, {"error": "Chiave Gemini non configurata."}
            with LOCK:
                DB.salva_personaggio(selected_character, permette_zero_pf=death_saves_enabled)
            action = authorized_spell_action
            slash, slash_output = False, ""
        else:
            with LOCK:
                if action.strip().casefold() in ("/livello", "/levelup"):
                    fresh = safe_characters().get(character_name)
                    if fresh is None or fresh.get("deceduto") or fresh["pf_attuali"] <= 0:
                        return 403, {"error": "Il personaggio non è più disponibile per avanzare di livello."}
                    party[party.index(selected_character)] = fresh
                    selected_character = fresh
                slash, slash_output = execute_slash(adventure, party, action, actor_name=character_name)
                if slash:
                    heroes_to_save = [selected_character] if action.strip().casefold() in ("/livello", "/levelup") else party
                    for hero in heroes_to_save:
                        if not hero.get("deceduto") and hero["pf_attuali"] <= 0 and not death_saves_enabled:
                            hero["avventura_morte"] = adventure["titolo"]
                        DB.salva_personaggio(hero, permette_zero_pf=death_saves_enabled)
                    DB.salva_metadati_avventura(adventure)
        rule_result = ""
        if slash and not is_rule_resolution:
            clean_output = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", slash_output)
            rest_command = action.strip().lower()
            if rest_command == "/riposo lungo" or (
                rest_command == "/riposo breve" and "riposo_5e" not in regole_sessione.regole_attive(adventure)
            ):
                request_text = f"[{character_name}] {action}"
                rest_text = "[Riposo completato - risultato del motore]\n" + clean_output.strip()
                adventure["storia"].extend([
                    {"role": "user", "parts": [{"text": request_text}]},
                    {"role": "model", "parts": [{"text": rest_text}]},
                ])
                with LOCK:
                    DB.aggiungi_messaggio(adventure_id, "user", request_text)
                    DB.aggiungi_messaggio(adventure_id, "model", rest_text)
            return 200, {"ok": True, "output": clean_output, "slash": True, "adventure": adventure_view(adventure)}
        if is_rule_resolution:
            rule_result = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", slash_output).strip()

        if key is None:
            key = api_key_active()
        if not key:
            return 400, {"error": "Chiave Gemini non configurata."}

        st_d = adventure.setdefault("stato_dungeon", {})
        turn = game.conta_turni_storia(adventure) + 1
        encounter = game.verifica_incontro_errante(adventure, turn)
        if encounter:
            action += "\n" + encounter
        if st_d.get("modalita_gioco") == "classica" and not is_rule_resolution:
            action += "\n" + "\n".join(
                batch["testo"] for batch in game.genera_batteria_party(party, adventure)
            )
        if rule_result:
            action += (
                "\n\n[TIRI REALI - ESITO DETERMINISTICO AUTOREVOLE]\n"
                f"{rule_result}\n"
                "Il DM deve applicare questo esito senza ricalcolare o alterare i tiri."
            )
        if adventure.get("buio_totale"):
            action += "\n[STATO AMBIENTALE: BUIO TOTALE.]"

        if not multi_actor_actions:
            action = f"[{character_name}] {action}"
        adventure["storia"].append({"role": "user", "parts": [{"text": action}]})
        with LOCK:
            DB.aggiungi_messaggio(adventure_id, "user", action)
            DB.salva_metadati_avventura(adventure)

        response = game.chiama_gemini(
            adventure["storia"], key,
            game.costruisci_system_prompt(party, adventure) + REST_PROMPT + LOOT_PROMPT + AMBIENTE_PROMPT,
            desc_attesa="sta valutando la scena",
        )
        aggiorna_ambiente_web(adventure, response)
        warnings = game.aggiorna_tempo_e_torce(adventure, party)
        response = applica_risposta_dm(response, party, adventure, death_saves_enabled, is_rule_resolution)
        if warnings:
            response += "\n\n" + "\n".join(re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", warning) for warning in warnings)
        adventure["storia"].append({"role": "model", "parts": [{"text": response}]})
        with LOCK:
            for hero in party:
                DB.salva_personaggio(hero, permette_zero_pf=death_saves_enabled)
            DB.aggiungi_messaggio(adventure_id, "model", response)
            DB.salva_metadati_avventura(adventure)
        result = {"ok": True, "adventure": adventure_view(adventure)}
        if rule_result:
            result["rule_result"] = rule_result
        return 200, result


class WebHandler(BaseHTTPRequestHandler):
    server_version = "DndScatolaRossa/1.0"

    def session_token(self):
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie", ""))
        morsel = cookie.get("dnd_session")
        return morsel.value if morsel else ""

    def session_cookie(self, token=""):
        max_age = web_auth.SESSION_TTL_SECONDS if token else 0
        secure = "; Secure" if IS_RENDER else ""
        return f"dnd_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}"

    def require_auth(self):
        try:
            user = AUTH_STORE.get_user(self.session_token())
        except (OSError, ValueError) as exc:
            json_response(self, 500, {"error": str(exc)})
            return None
        if user:
            return user
        json_response(self, 401, {"error": "Accedi per continuare."})
        return None

    def require_admin(self):
        user = self.require_auth()
        if user is None:
            return False
        if user.get("is_admin"):
            return True
        json_response(self, 403, {"error": "Accesso riservato all'amministratore."})
        return False

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/health":
            json_response(self, 200, {"status": "ok"})
            return
        static_files = {
            "/app.webmanifest": ("app.webmanifest", "application/manifest+json"),
            "/service-worker.js": ("service-worker.js", "application/javascript; charset=utf-8"),
            "/imgs/app-icon-192.png": (os.path.join("imgs", "app-icon-192.png"), "image/png"),
            "/imgs/app-icon-512.png": (os.path.join("imgs", "app-icon-512.png"), "image/png"),
            "/imgs/apple-touch-icon.png": (os.path.join("imgs", "apple-touch-icon.png"), "image/png"),
            "/imgs/favicon-32.png": (os.path.join("imgs", "favicon-32.png"), "image/png"),
            "/imgs/app-icon.svg": (os.path.join("imgs", "app-icon.svg"), "image/svg+xml"),
            "/imgs/DnD.webp": (os.path.join("imgs", "DnD.webp"), "image/webp"),
        }
        if path in static_files:
            relative_path, content_type = static_files[path]
            try:
                with open(os.path.join(ROOT, relative_path), "rb") as asset_file:
                    payload = asset_file.read()
            except OSError as exc:
                json_response(self, 500, {"error": f"Impossibile leggere l'asset {path}: {exc}"})
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            cache_control = "no-cache" if path in ("/service-worker.js", "/app.webmanifest") else "public, max-age=3600"
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)
            return
        if path == "/" or path == "/index.html":
            self.send_response(200)
            payload = PAGE.encode("utf-8")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if path == "/api/session":
            try:
                user = AUTH_STORE.get_user(self.session_token())
            except (OSError, ValueError) as exc:
                json_response(self, 500, {"error": str(exc)})
                return
            json_response(self, 200, {"authenticated": bool(user), "user": user})
            return
        if path == "/api/admin":
            if not self.require_admin():
                return
            try:
                with LOCK:
                    rows = DB.conn.execute("""
                        SELECT a.id, a.titolo,
                            (SELECT m.timestamp FROM messaggi_storia m
                             WHERE m.avventura_id = a.id ORDER BY m.id DESC LIMIT 1) AS ultimo_messaggio
                        FROM avventure a ORDER BY a.id
                    """).fetchall()
                    adventures = [
                        {"id": row["id"], "titolo": row["titolo"],
                         "ultimo_messaggio": str(row["ultimo_messaggio"]) if row["ultimo_messaggio"] is not None else None}
                        for row in rows
                    ]
                json_response(self, 200, {"users": AUTH_STORE.list_users(), "api_key": api_key_status(), "adventures": adventures})
            except (OSError, ValueError) as exc:
                json_response(self, 500, {"error": str(exc)})
            return
        user = self.require_auth()
        if user is None:
            return
        if path == "/api/state":
            with LOCK:
                adventures = safe_adventures()
                characters = safe_characters()
            owned_names = AUTH_STORE.character_names(user["id"])
            owned_name_keys = {name.casefold() for name in owned_names}
            online_adventures = AUTH_STORE.online_adventure_ids()
            visible_character_keys = set(owned_name_keys)
            for adventure in adventures.values():
                if adventure["id"] in online_adventures and AUTH_STORE.is_member(user["id"], adventure["id"]):
                    visible_character_keys.update(
                        name.casefold() for name in (adventure.get("party") or [adventure.get("eroe", "")])
                    )
            visible_characters = [
                {**character, "owned_by_current_user": name.casefold() in owned_name_keys}
                for name, character in characters.items()
                if name.casefold() in visible_character_keys
            ]
            key = api_key_active()
            adventure_data = []
            for adventure in adventures.values():
                if adventure["id"] not in online_adventures:
                    continue
                view = adventure_view(adventure)
                view["joined"] = AUTH_STORE.is_member(user["id"], adventure["id"])
                view["can_delete"] = AUTH_STORE.is_adventure_owner(user["id"], adventure["id"])
                view["members"] = AUTH_STORE.member_names(adventure["id"])
                adventure_data.append(view)
            cemetery = []
            for name, character in characters.items():
                if name.casefold() not in owned_name_keys or not character.get("deceduto"):
                    continue
                view = character_view(character)
                if not view["avventura_morte"]:
                    party_adventures = [
                        adventure["titolo"] for adventure in adventures.values()
                        if any(name.casefold() == character["nome"].casefold() for name in (adventure.get("party") or [adventure.get("eroe", "")]))
                    ]
                    view["avventura_morte"] = party_adventures[-1] if party_adventures else "Avventura non registrata"
                cemetery.append(view)
            json_response(self, 200, {
                "user": user,
                "adventures": adventure_data,
                "characters": [
                    {**character_view(character), "owned_by_current_user": character["owned_by_current_user"]}
                    for character in visible_characters
                ],
                "owned_characters": [
                    character_view(character) for name, character in characters.items()
                    if name.casefold() in owned_name_keys
                ],
                "my_characters": [character_view(characters[name]) for name in owned_names if name in characters and not characters[name].get("deceduto") and characters[name]["pf_attuali"] > 0],
                "cemetery": cemetery,
                "classes": [
                    {
                        "key": k,
                        "nome": v["classe"],
                        "livello_max": v["max_liv"],
                        "razza": RAZZA_PER_CLASSE_BECMI.get(k, "Umano"),
                    }
                    for k, v in game.CLASSI_BASE.items()
                ],
                "races": RAZZE_PERSONAGGIO,
                "modules": game.elenca_moduli_pdf(),
                "additional_rules": regole_aggiuntive.CatalogoRegoleAggiuntive.per_interfaccia(),
                "key_set": bool(key),
                "db": "PostgreSQL remoto" if DATABASE_IS_REMOTE else game.DB_FILE,
            })
            return
        json_response(self, 404, {"error": "Endpoint non trovato"})

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            data = body_json(self)

            if path == "/api/login":
                user = AUTH_STORE.authenticate(data.get("username"), data.get("password"))
                if not user:
                    json_response(self, 401, {"error": "Nome utente o password non validi."})
                    return
                token = AUTH_STORE.create_session(user["id"])
                json_response(self, 200, {"ok": True, "user": user}, {"Set-Cookie": self.session_cookie(token)})
                return

            if path == "/api/logout":
                AUTH_STORE.delete_session(self.session_token())
                json_response(self, 200, {"ok": True}, {"Set-Cookie": self.session_cookie()})
                return

            if path == "/api/presence":
                if self.require_auth() is None:
                    return
                if not AUTH_STORE.update_presence(self.session_token()):
                    json_response(self, 401, {"error": "Accedi per continuare."})
                    return
                json_response(self, 200, {"ok": True})
                return

            if path.startswith("/api/admin/"):
                if not self.require_admin():
                    return
                if path == "/api/admin/users":
                    operation = str(data.get("operation", ""))
                    username = str(data.get("username", "")).strip()
                    if operation == "create":
                        AUTH_STORE.add_user(username, data.get("password"))
                    elif operation == "update":
                        AUTH_STORE.update_password(username, data.get("password"))
                    elif operation == "delete":
                        AUTH_STORE.delete_user(username)
                    else:
                        json_response(self, 400, {"error": "Operazione utenti non valida."})
                        return
                    json_response(self, 200, {"ok": True, "users": AUTH_STORE.list_users()})
                    return
                if path == "/api/admin/delete-adventure":
                    adventure_id = str(data.get("adventure_id", "")).strip()
                    if not adventure_id:
                        json_response(self, 400, {"error": "Seleziona un'avventura."})
                        return
                    with adventure_lock_for(adventure_id):
                        with LOCK:
                            if not DB.conn.execute("SELECT 1 FROM avventure WHERE id = ?", (adventure_id,)).fetchone():
                                json_response(self, 404, {"error": "Avventura non trovata."})
                                return
                            DB.elimina_avventura(adventure_id)
                            AUTH_STORE.remove_adventure(adventure_id)
                    json_response(self, 200, {"ok": True})
                    return
                if path == "/api/admin/cleanup-adventures":
                    adventure_ids = list(safe_adventures())
                    for adventure_id in adventure_ids:
                        with adventure_lock_for(adventure_id):
                            with LOCK:
                                DB.elimina_avventura(adventure_id)
                                AUTH_STORE.remove_adventure(adventure_id)
                    json_response(self, 200, {"ok": True, "deleted": len(adventure_ids)})
                    return
                if path == "/api/admin/api-key":
                    api_key = str(data.get("api_key", "")).strip()
                    if len(api_key) > 2048:
                        json_response(self, 400, {"error": "La chiave API supera la lunghezza consentita."})
                        return
                    if api_key:
                        if not game.salva_api_key(api_key):
                            json_response(self, 500, {"error": "Impossibile salvare la chiave API sul server."})
                            return
                        game.API_KEY_ATTIVA = api_key
                    else:
                        if os.path.exists(game.KEY_FILE) and not game.elimina_api_key_salvata():
                            json_response(self, 500, {"error": "Impossibile rimuovere la chiave API salvata."})
                            return
                        game.API_KEY_ATTIVA = os.environ.get("GEMINI_API_KEY", "").strip()
                    json_response(self, 200, {"ok": True, "api_key": api_key_status()})
                    return
                json_response(self, 404, {"error": "Endpoint amministrazione non trovato."})
                return

            user = self.require_auth()
            if user is None:
                return

            if path == "/api/export":
                adventure_id = str(data.get("adventure_id", "")).strip()
                command = str(data.get("command", ""))
                export_kind = web_export_kind(command)
                if not adventure_id or not export_kind:
                    json_response(self, 400, {"error": "Comando di esportazione non valido."})
                    return
                if not AUTH_STORE.is_member(user["id"], adventure_id):
                    json_response(self, 403, {"error": "Unisciti all'avventura per scaricare i suoi file."})
                    return
                with adventure_lock_for(adventure_id):
                    with LOCK:
                        adventure = safe_adventures().get(adventure_id)
                        if not adventure:
                            json_response(self, 404, {"error": "Avventura non trovata."})
                            return
                        party = get_party(adventure, safe_characters())
                    filename, content_type, content = create_web_export(export_kind, adventure, party)
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(content)))
                    self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename)}")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(content)
                return

            if path == "/api/diary":
                adventure_id = str(data.get("adventure_id", "")).strip()
                operation = str(data.get("operation", ""))
                if not adventure_id:
                    json_response(self, 400, {"error": "Avventura non valida."})
                    return
                if not AUTH_STORE.is_member(user["id"], adventure_id):
                    json_response(self, 403, {"error": "Unisciti all'avventura per gestire il diario."})
                    return
                with adventure_lock_for(adventure_id):
                    with LOCK:
                        if operation == "add":
                            note = str(data.get("text", "")).strip()
                            if not note:
                                json_response(self, 400, {"error": "Scrivi il testo dell'annotazione."})
                                return
                            if len(note) > 2000:
                                json_response(self, 400, {"error": "L'annotazione non può superare 2000 caratteri."})
                                return
                            DB.aggiungi_nota(avventura_id=adventure_id, testo_nota=note)
                        elif operation == "delete":
                            raw_note_id = data.get("note_id")
                            if raw_note_id is None:
                                json_response(self, 400, {"error": "Annotazione non valida."})
                                return
                            try:
                                note_id = int(raw_note_id)
                            except (TypeError, ValueError):
                                json_response(self, 400, {"error": "Annotazione non valida."})
                                return
                            if note_id <= 0:
                                json_response(self, 400, {"error": "Annotazione non valida."})
                                return
                            if not DB.elimina_nota(adventure_id, note_id):
                                json_response(self, 404, {"error": "Annotazione non trovata."})
                                return
                        elif operation != "list":
                            json_response(self, 400, {"error": "Operazione diario non valida."})
                            return
                        notes = DB.carica_note_diario(adventure_id)
                json_response(self, 200, {"ok": True, "notes": notes})
                return

            if path == "/api/adventure/character-edit":
                adventure_id = str(data.get("adventure_id", "")).strip()
                name = str(data.get("character", "")).strip()
                operation = data.get("operation")
                if operation not in ("load", "save") or not adventure_id or not name:
                    json_response(self, 400, {"error": "Richiesta di modifica non valida."})
                    return
                if not AUTH_STORE.is_adventure_owner(user["id"], adventure_id):
                    json_response(self, 403, {"error": "Solo il creatore può modificare i personaggi dell'avventura."})
                    return
                with LOCK:
                    adventures = safe_adventures()
                    affected_ids = {aid for aid, item in adventures.items() if any(
                        member.casefold() == name.casefold() for member in (item.get("party") or [item.get("eroe", "")])
                    )}
                affected_ids.add(adventure_id)
                with ExitStack() as locks:
                    for aid in sorted(affected_ids):
                        locks.enter_context(adventure_lock_for(aid))
                    if not AUTH_STORE.is_adventure_owner(user["id"], adventure_id):
                        json_response(self, 403, {"error": "Solo il creatore può modificare i personaggi dell'avventura."})
                        return
                    with LOCK:
                        adventures = safe_adventures()
                        adventure = adventures.get(adventure_id)
                        if not adventure:
                            json_response(self, 404, {"error": "Avventura non trovata."})
                            return
                        names = adventure.get("party") or [adventure.get("eroe", "")]
                        canonical = next((item for item in names if item.casefold() == name.casefold()), None)
                        hero = safe_characters().get(canonical) if canonical else None
                        if hero is None:
                            json_response(self, 404, {"error": "Personaggio non presente nel party."})
                            return
                        current_ids = {aid for aid, item in adventures.items() if any(
                            member.casefold() == canonical.casefold() for member in (item.get("party") or [item.get("eroe", "")])
                        )}
                        if not current_ids.issubset(affected_ids):
                            json_response(self, 409, {"error": "Il personaggio è stato assegnato a un'altra avventura. Riprova."})
                            return
                        current = editable_character_view(hero)
                        if operation == "save":
                            if data.get("baseline") != current:
                                json_response(self, 409, {"error": "La scheda è cambiata nel frattempo. Chiudi e riaprila prima di salvare."})
                                return
                            changes = data.get("changes")
                            updated = validate_character_edit(hero, changes, adventure)
                            DB.salva_personaggio(updated, permette_zero_pf="morte_5e" in regole_sessione.regole_attive(adventure))
                            if any(field in changes for field in ("pf_attuali", "deceduto")):
                                for aid in current_ids:
                                    related = adventures[aid]
                                    rules = related.setdefault("stato_dungeon", {}).setdefault("stato_regole_deterministiche", {})
                                    rules.setdefault("tiri_salvezza_morte", {}).pop(hero["nome"], None)
                                    DB.salva_metadati_avventura(related)
                            fields = ", ".join(changes)
                            DB.aggiungi_messaggio(adventure_id, "model", f"[Correzione del creatore: {hero['nome']} — campi aggiornati: {fields}.]")
                            current = editable_character_view(updated)
                json_response(self, 200, {"ok": True, "character": canonical, "values": current})
                return

            if path == "/api/character/delete":
                requested_name = str(data.get("character", "")).strip()
                if not requested_name or not AUTH_STORE.owns_character(user["id"], requested_name):
                    json_response(self, 403, {"error": "Puoi eliminare solo un tuo personaggio."})
                    return
                with LOCK:
                    characters = safe_characters()
                    character_name = next((name for name in characters if name.casefold() == requested_name.casefold()), None)
                    adventures = safe_adventures()
                    affected_ids = [
                        adventure_id for adventure_id, adventure in adventures.items()
                        if any(name.casefold() == requested_name.casefold() for name in (adventure.get("party") or [adventure.get("eroe", "")]))
                    ]
                if not character_name:
                    json_response(self, 404, {"error": "Personaggio non trovato."})
                    return
                with ExitStack() as locks:
                    for adventure_id in sorted(affected_ids):
                        locks.enter_context(adventure_lock_for(adventure_id))
                    with LOCK:
                        adventures = safe_adventures()
                        current_ids = [
                            adventure_id for adventure_id, adventure in adventures.items()
                            if any(name.casefold() == character_name.casefold() for name in (adventure.get("party") or [adventure.get("eroe", "")]))
                        ]
                        if any(adventure_id not in affected_ids for adventure_id in current_ids):
                            json_response(self, 409, {"error": "Il personaggio è stato assegnato a una nuova avventura. Riprova."})
                            return
                        updated_parties = {}
                        for adventure_id in current_ids:
                            adventure = adventures[adventure_id]
                            party_names = adventure.get("party") or [adventure.get("eroe", "")]
                            remaining = [name for name in party_names if name.casefold() != character_name.casefold()]
                            if not remaining:
                                json_response(self, 409, {"error": "Non puoi eliminare l'ultimo personaggio di un'avventura. Elimina prima l'avventura."})
                                return
                            updated_parties[adventure_id] = remaining
                        owned_names = {name.casefold() for name in AUTH_STORE.character_names(user["id"])}
                        owned_names.discard(character_name.casefold())
                        for adventure_id, party_names in updated_parties.items():
                            adventure = adventures[adventure_id]
                            adventure["party"] = party_names
                            adventure["eroe"] = party_names[0]
                            DB.salva_metadati_avventura(adventure)
                            if AUTH_STORE.is_member(user["id"], adventure_id):
                                replacement = next((
                                    name for name in party_names
                                    if name.casefold() in owned_names
                                    and name in characters
                                    and not characters[name].get("deceduto")
                                    and characters[name]["pf_attuali"] > 0
                                ), None)
                                if replacement:
                                    AUTH_STORE.set_member_character(user["id"], adventure_id, replacement)
                                else:
                                    AUTH_STORE.remove_member(user["id"], adventure_id)
                        DB.elimina_personaggio(character_name)
                        AUTH_STORE.release_character(user["id"], character_name)
                json_response(self, 200, {"ok": True, "character": character_name})
                return

            if path == "/api/character":
                name = str(data.get("nome", "")).strip()
                class_key = str(data.get("classe", "1"))
                race = str(data.get("razza", "Umano"))
                alignment = str(data.get("allineamento", "Legale"))
                level = int(data.get("livello", 1))
                if class_key not in game.CLASSI_BASE:
                    json_response(self, 400, {"error": "Seleziona una classe valida."})
                    return
                if race not in RAZZE_PERSONAGGIO:
                    json_response(self, 400, {"error": "Seleziona una razza valida."})
                    return
                razza_classe = RAZZA_PER_CLASSE_BECMI.get(class_key, "Umano")
                if race != razza_classe:
                    json_response(self, 400, {"error": f"La classe {game.CLASSI_BASE[class_key]['classe']} richiede la razza {razza_classe}."})
                    return
                base = game.CLASSI_BASE[class_key]
                if not name:
                    name = f"{base['classe']} {len(safe_characters()) + 1}"
                if len(name) > 60:
                    json_response(self, 400, {"error": "Il nome del personaggio non può superare 60 caratteri."})
                    return
                level = max(1, min(level, base["max_liv"]))
                pf_max = max(1, base["dado_vita"] + game.mod_caratteristica(base["costituzione"]))
                hero = {
                    "nome": name,
                    "classe": base["classe"],
                    "razza": race,
                    "livello": level,
                    "allineamento": alignment,
                    "immortale": False,
                    "deceduto": False,
                    "forza": base["forza"],
                    "intelligenza": base["intelligenza"],
                    "saggezza": base["saggezza"],
                    "destrezza": base["destrezza"],
                    "costituzione": base["costituzione"],
                    "carisma": base["carisma"],
                    "pf_attuali": pf_max,
                    "pf_max": pf_max,
                    "ca": base["ca_base"] - game.mod_caratteristica(base["destrezza"]),
                    "equip": list(base["equip"]),
                    "mo": base["mo"],
                    "pe": base["xp"][level - 1],
                }
                game.sincronizza_statistiche_becmi(hero)
                with LOCK:
                    if name in safe_characters():
                        json_response(self, 409, {"error": "Esiste già un personaggio con questo nome."})
                        return
                    DB.salva_personaggio(hero)
                    AUTH_STORE.claim_character(user["id"], name)
                json_response(self, 200, {"ok": True, "character": character_view(hero)})
                return

            if path == "/api/join":
                adventure_id = str(data.get("adventure_id", ""))
                character_name = str(data.get("character", "")).strip()
                with adventure_lock_for(adventure_id):
                    with LOCK:
                        adventure = safe_adventures().get(adventure_id)
                        characters = safe_characters()
                    if not adventure:
                        json_response(self, 404, {"error": "Avventura non trovata."})
                        return
                    if AUTH_STORE.is_member(user["id"], adventure_id):
                        json_response(self, 409, {"error": "Sei già parte di questa avventura."})
                        return
                    if not AUTH_STORE.is_adventure_owner_online(adventure_id):
                        json_response(self, 409, {"error": "Il creatore dell'avventura non è online. Riprova quando sarà collegato."})
                        return
                    if not AUTH_STORE.owns_character(user["id"], character_name):
                        json_response(self, 403, {"error": "Puoi unirti solo con un tuo personaggio."})
                        return
                    character = next((name for name in characters if name.lower() == character_name.lower()), None)
                    if not character:
                        json_response(self, 404, {"error": "Personaggio non trovato."})
                        return
                    if characters[character].get("deceduto") or characters[character]["pf_attuali"] <= 0:
                        json_response(self, 403, {"error": "Questo personaggio è nel cimitero e non può unirsi a una sessione."})
                        return
                    if any(name.lower() == character.lower() for name in adventure.get("party", [])):
                        json_response(self, 409, {"error": "Questo personaggio è già nel party."})
                        return
                    adventure.setdefault("party", []).append(character)
                    adventure["eroe"] = adventure["party"][0]
                    with LOCK:
                        DB.salva_metadati_avventura(adventure)
                    AUTH_STORE.add_member(user["id"], adventure_id)
                    AUTH_STORE.set_member_character(user["id"], adventure_id, character)
                json_response(self, 200, {"ok": True, "adventure": adventure_view(adventure)})
                return

            if path == "/api/adventure":
                title = str(data.get("titolo", "")).strip()
                selected_rules = regole_aggiuntive.CatalogoRegoleAggiuntive.normalizza_selezione(
                    data.get("regole_aggiuntive", [])
                )
                party_names = data.get("party") or []
                party_names = [str(name).strip() for name in party_names if str(name).strip()]
                if not party_names:
                    json_response(self, 400, {"error": "Seleziona almeno un personaggio."})
                    return
                with LOCK:
                    characters = safe_characters()
                owned_names = AUTH_STORE.character_names(user["id"])
                if any(name not in characters or name not in owned_names for name in party_names):
                    json_response(self, 403, {"error": "Puoi avviare un'avventura solo con i tuoi personaggi."})
                    return
                if any(characters[name].get("deceduto") or characters[name]["pf_attuali"] <= 0 for name in party_names):
                    json_response(self, 403, {"error": "Un personaggio nel cimitero non può partecipare a una nuova avventura."})
                    return

                key = api_key_active()
                if not key:
                    json_response(self, 400, {"error": "Chiave Gemini non configurata."})
                    return

                module_name = str(data.get("modulo", "")).strip()
                module_pdf = ""
                module_text = ""
                if module_name:
                    module_path = os.path.join(game.MODULI_DIR, os.path.basename(module_name))
                    if os.path.isfile(module_path):
                        module_pdf = os.path.basename(module_path)
                        module_text, b64 = game.prepara_contenuto_modulo(module_path)
                        if not module_text and b64:
                            module_pdf = os.path.abspath(module_path)

                if title:
                    adventure_title = title
                elif module_name:
                    adventure_title = os.path.splitext(os.path.basename(module_name))[0].replace("_", " ").replace("-", " ")
                else:
                    adventure_title = game.SCENARI_AVVENTURA["1"][0]

                scenario_prompt = game.SCENARI_AVVENTURA["1"][1]
                adventure_id = "adv_" + uuid.uuid4().hex[:12]
                adventure = {
                    "id": adventure_id,
                    "titolo": adventure_title,
                    "eroe": party_names[0],
                    "party": party_names,
                    "data": datetime.now().strftime("%d/%m/%Y %H:%M"),
                    "storia": [],
                    "note": "",
                    "modulo_pdf": module_pdf,
                    "modulo_testo": module_text,
                    "stato_dungeon": {
                        "modalita_gioco": data.get("modalita", "interattiva"),
                        "regole_aggiuntive": selected_rules,
                        "torcia_turni": 6,
                        "torcia_attiva": True,
                        "frequenza_incontri": "raro",
                    },
                }
                with LOCK:
                    party = get_party(adventure, characters)
                prompt = f"Gruppo di avventurieri: {', '.join(party_names)}. {scenario_prompt}"
                mode = adventure["stato_dungeon"]["modalita_gioco"]
                if mode == "classica":
                    prompt += "\n" + "\n".join(
                        batch["testo"] for batch in game.genera_batteria_party(party, adventure)
                    )
                adventure["storia"] = [{"role": "user", "parts": [{"text": prompt}]}]
                response = game.chiama_gemini(
                    adventure["storia"], key,
                    game.costruisci_system_prompt(party, adventure) + LOOT_PROMPT + AMBIENTE_PROMPT,
                    desc_attesa="sta generando la scena iniziale",
                )
                aggiorna_ambiente_web(adventure, response)
                death_saves_enabled = "morte_5e" in regole_sessione.regole_attive(adventure)
                response = applica_risposta_dm(response, party, adventure, death_saves_enabled, allow_rest=False)
                adventure["storia"].append({"role": "model", "parts": [{"text": response}]})
                with LOCK:
                    for hero in party:
                        DB.salva_personaggio(hero, permette_zero_pf=death_saves_enabled)
                    DB.salva_metadati_avventura(adventure)
                    DB.aggiungi_messaggio(adventure_id, "user", prompt)
                    DB.aggiungi_messaggio(adventure_id, "model", response)
                    AUTH_STORE.add_member(user["id"], adventure_id)
                    AUTH_STORE.set_member_character(user["id"], adventure_id, party_names[0])
                    AUTH_STORE.add_adventure_owner(user["id"], adventure_id)
                json_response(self, 200, {"ok": True, "adventure": adventure_view(adventure)})
                return

            if path == "/api/action":
                adventure_id = str(data.get("adventure_id", ""))
                action = str(data.get("action", "")).strip()
                if not action:
                    json_response(self, 400, {"error": "Inserisci un'azione."})
                    return
                if len(action) > 4000:
                    json_response(self, 400, {"error": "L'azione non può superare 4000 caratteri."})
                    return
                status, result = perform_action(adventure_id, action, user)
                json_response(self, status, result)
                return

            if path == "/api/delete":
                adventure_id = str(data.get("adventure_id", ""))
                with adventure_lock_for(adventure_id):
                    if not AUTH_STORE.is_adventure_owner(user["id"], adventure_id):
                        json_response(self, 403, {"error": "Solo chi ha creato l'avventura può eliminarla."})
                        return
                    with LOCK:
                        DB.elimina_avventura(adventure_id)
                        AUTH_STORE.remove_adventure(adventure_id)
                json_response(self, 200, {"ok": True})
                return

            json_response(self, 404, {"error": "Endpoint non trovato"})
        except (ValueError, TypeError) as exc:
            json_response(self, 400, {"error": str(exc)})
        except Exception as exc:
            json_response(self, 500, {"error": str(exc)})

    def log_message(self, format, *args):
        _ = format, args


PAGE = r"""<!doctype html>
<html lang="it">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#9c1c20">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-title" content="Avventure Fantasy">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <link rel="icon" type="image/png" sizes="32x32" href="/imgs/favicon-32.png?v=3">
  <link rel="icon" type="image/svg+xml" href="/imgs/app-icon.svg?v=3">
  <link rel="apple-touch-icon" sizes="180x180" href="/imgs/apple-touch-icon.png?v=3">
  <link rel="manifest" href="/app.webmanifest">
  <title>Avventure Fantasy</title>
  <style>
    :root {
      color-scheme:light;
      --red:#9c1c20; --gold:#d5ad55; --ink:#191512; --paper:#efe6cf; --panel:#fffaf0; --green:#4a6944;
      --app-bg:#17130f; --header-start:#321313; --header-text:#fff; --status:#f4dda0;
      --line:#baaa88; --panel-border:#b7a778; --panel-heading-border:#d5cba8;
      --button-bg:#a83336; --button-border:#7c2626; --button-text:#fff;
      --secondary-bg:#eee3c5; --secondary-text:#351818; --input-bg:#fffdf7;
      --active-bg:#eadba9; --chat-bg:#faf6e9; --user-message-bg:#f0ead8; --model-message-bg:#fff;
      --composer-bg:#e9dfc2; --muted:#756d5a; --label:#5d5138; --subtle-border:#bbaa82;
      --card-shadow:0 8px 24px #0002; --focus-ring:#9c1c2055;
    }
    body[data-palette="forest"] {
      --red:#24664f; --gold:#c3a568; --ink:#19251f; --paper:#e5eee7; --panel:#fbfdfb; --green:#397354;
      --app-bg:#101a15; --header-start:#142b22; --status:#e4efcf; --line:#a9bcae; --panel-border:#b7c8ba;
      --panel-heading-border:#d5e0d6; --button-bg:#31785c; --button-border:#225b43; --secondary-bg:#e1eadc;
      --secondary-text:#193b2d; --input-bg:#fbfdfb; --active-bg:#d4e5cf; --chat-bg:#f2f7f1;
      --user-message-bg:#e4eee2; --composer-bg:#e3ebe1; --label:#455b4c; --subtle-border:#b1c6b5;
      --focus-ring:#24664f55;
    }
    body[data-palette="arcane"] {
      --red:#68469b; --gold:#c4a4e0; --ink:#211b2b; --paper:#eee8f5; --panel:#fcfaff; --green:#55755c;
      --app-bg:#181322; --header-start:#2c1e42; --status:#eee0ff; --line:#c2b5d2; --panel-border:#c9bad9;
      --panel-heading-border:#e1d7ec; --button-bg:#7653a7; --button-border:#56377f; --secondary-bg:#e9dff2;
      --secondary-text:#35264a; --input-bg:#fdfbff; --active-bg:#e5d8f2; --chat-bg:#f8f5fb;
      --user-message-bg:#eee8f4; --composer-bg:#e9e1ef; --label:#5b5068; --subtle-border:#cdbde0;
      --focus-ring:#68469b55;
    }
    body[data-palette="midnight"] {
      color-scheme:dark;
      --red:#75b5d5; --gold:#d0ad72; --ink:#e7edf3; --paper:#202a35; --panel:#283542; --green:#8ebd91;
      --app-bg:#111820; --header-start:#151e29; --status:#e4cf9f; --line:#455563; --panel-border:#485b6c;
      --panel-heading-border:#40505f; --button-bg:#386b88; --button-border:#294f66; --button-text:#fff;
      --secondary-bg:#33414d; --secondary-text:#e7edf3; --input-bg:#18222c; --active-bg:#344957;
      --chat-bg:#18222c; --user-message-bg:#273541; --model-message-bg:#222e39; --composer-bg:#202c37;
      --muted:#b0bdc9; --label:#c0ccd6; --subtle-border:#455563; --focus-ring:#75b5d555;
    }
    * { box-sizing:border-box; }
    body { margin:0; background:var(--app-bg); color:var(--ink); font-family:Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; transition:background-color .2s ease,color .2s ease; }
    #gameView { display:flex; flex-direction:column; width:100%; height:100vh; height:100dvh; min-height:0; overflow:hidden; }
    #gameView[hidden], #loginView[hidden], #adminView[hidden], #cemeteryView[hidden], #rulesView[hidden] { display:none; }
    .login-view { min-height:100vh; display:grid; place-items:center; padding:20px; background:radial-gradient(ellipse at top,var(--red),var(--app-bg) 70%); }
    .login-card { width:min(440px,100%); padding:32px; background:var(--paper); border:1px solid var(--gold); border-radius:18px; box-shadow:0 24px 64px #0005; }
    .login-card h1 { margin:0 0 8px; color:var(--red); text-align:center; letter-spacing:-.04em; }
    .login-card p { color:var(--label); line-height:1.55; }
    .login-card .login-actions { display:flex; gap:8px; margin-top:16px; }
    .login-card .login-actions button { flex:1; }
    #loginMessage { min-height:20px; color:var(--red); }
    header { min-height:64px; display:flex; align-items:center; justify-content:space-between; gap:16px; padding:8px 20px;
      background:linear-gradient(110deg,var(--header-start),var(--red)); color:var(--header-text); border-bottom:1px solid var(--gold); box-shadow:0 4px 16px #0002; }
    .app-title { display:flex; align-items:baseline; gap:8px; min-width:0; }
    header h1 { margin:0; font-size:20px; letter-spacing:-.03em; }
    .app-version { flex:0 0 auto; color:var(--status); font-size:12px; font-weight:600; }
    header .status { font-size:13px; color:var(--status); }
    .header-actions { display:flex; align-items:center; gap:12px; }
    .palette-control { display:flex; align-items:center; gap:8px; }
    .palette-control label { margin:0; color:var(--status); font-size:12px; white-space:nowrap; }
    .palette-control select { width:auto; min-width:138px; padding:7px 28px 7px 10px; border:1px solid #ffffff55; border-radius:9px; background:var(--paper); color:var(--ink); font-size:13px; }
    .login-palette-control { justify-content:center; margin-top:22px; }
    .login-palette-control label { color:var(--label); font-size:13px; }
    .login-palette-control select { border-color:var(--panel-border); }
    #databaseSavingIndicator[hidden] { display:none; }
    .database-saving-indicator { display:inline-flex; flex:0 0 auto; align-items:center; justify-content:center; width:24px; height:24px; color:var(--status); }
    .database-saving-indicator[aria-hidden="false"] { animation: database-saving-pulse 1s ease-in-out infinite alternate; }
    .database-saving-indicator svg { width:22px; height:22px; }
    @keyframes database-saving-pulse { to { transform:scale(1.12); } }
    @media (prefers-reduced-motion: reduce) { .database-saving-indicator[aria-hidden="false"] { animation:none; } }
    main { flex:1; min-height:0; height:auto; display:grid; grid-template-columns:292px minmax(0, 1fr); }
    aside, section { min-height:0; }
    aside { background:var(--paper); border-right:1px solid var(--line); overflow:auto; padding:16px; }
    #sidebarToggle { display:none; }
    #sidebarBackdrop { display:none; }
    .panel { background:var(--panel); border:1px solid var(--panel-border); border-radius:14px; padding:14px; margin-bottom:14px; box-shadow:var(--card-shadow); }
    .panel h2 { margin:0 0 12px; color:var(--red); font-size:15px; border-bottom:1px solid var(--panel-heading-border); padding-bottom:8px; letter-spacing:.01em; }
    .panel-heading { display:flex; align-items:center; justify-content:space-between; gap:8px; border-bottom:1px solid var(--panel-heading-border); margin-bottom:12px; padding-bottom:8px; }
    .panel-heading h2 { border:0; margin:0; padding:0; }
    #editPartyBtn { width:32px; height:32px; padding:5px; }
    #editPartyBtn[hidden] { display:none; }
    #editPartyBtn svg { width:19px; height:19px; }
    #editPartyDialog { width:min(600px,94vw); max-height:90vh; overflow:auto; }
    #editPartyDialog textarea { min-height:70px; resize:vertical; }
    button, select, input, textarea { font:inherit; }
    button { border:1px solid var(--button-border); background:var(--button-bg); color:var(--button-text); border-radius:9px; padding:9px 13px; cursor:pointer; font-weight:600; transition:transform .15s ease,filter .15s ease,box-shadow .15s ease; }
    button:hover:not(:disabled) { filter:brightness(1.06); transform:translateY(-1px); box-shadow:0 4px 12px #0002; }
    button.secondary { background:var(--secondary-bg); color:var(--secondary-text); border-color:var(--panel-border); }
    button.danger { background:#65201f; }
    button:disabled { opacity:.55; cursor:not-allowed; }
    input, select, textarea { width:100%; border:1px solid var(--line); background:var(--input-bg); color:var(--ink); padding:10px 11px; border-radius:9px; }
    input:focus, select:focus, textarea:focus, button:focus-visible { outline:3px solid var(--focus-ring); outline-offset:2px; }
    label { display:block; font-size:12px; margin:8px 0 4px; color:var(--label); font-weight:600; }
    .adv { width:100%; text-align:left; margin:4px 0; background:var(--input-bg); color:var(--ink); border-color:var(--subtle-border); }
    .adv.active { background:var(--active-bg); border-color:var(--red); }
    .adv-wrap { display:flex; gap:6px; margin:5px 0; }
    .adv-wrap .adv { margin:0; flex:1; }
    .adv-delete { width:38px; padding:5px; background:var(--button-bg); }
    .chat { background:var(--chat-bg); display:flex; flex-direction:column; }
    #messages { flex:1; overflow:auto; padding:24px clamp(14px,3vw,36px); scroll-behavior:smooth; }
    .message { max-width:900px; margin:0 auto 14px; white-space:pre-wrap; line-height:1.58; }
    .message.user { border:1px solid var(--subtle-border); border-left:4px solid var(--green); padding:12px 15px; background:var(--user-message-bg); border-radius:4px 13px 13px 13px; }
    .message.model { border:1px solid var(--panel-heading-border); border-left:4px solid var(--red); padding:12px 15px; background:var(--model-message-bg); border-radius:4px 13px 13px 13px; box-shadow:0 3px 12px #0000000a; }
    .message-dice-link { display:inline-grid; vertical-align:middle; place-items:center; width:36px; height:36px; margin-left:8px; padding:4px; background:var(--button-bg); border:1px solid var(--button-border); border-radius:10px; color:var(--button-text); }
    .message-dice-link svg { width:23px; height:23px; }
    .story-pagination { display:flex; align-items:center; justify-content:center; gap:12px; padding:8px 14px 12px; color:var(--muted); font-size:13px; }
    .story-pagination[hidden] { display:none; }
    .story-pagination button { min-width:90px; }
    .composer { border-top:1px solid var(--line); background:var(--composer-bg); padding:14px 18px; }
    .composer-row { display:flex; gap:10px; }
    .composer-row textarea { flex:1; min-width:0; }
    .composer textarea { resize:vertical; min-height:50px; max-height:180px; }
    .composer button { min-width:92px; }
    #commandsBtn { min-width:84px; }
    #output { min-height:30px; padding:8px 12px 0; color:var(--red); font-size:13px; }
    .hero { border-bottom:1px dashed var(--line); padding:9px 0; }
    .hero strong { color:var(--red); }
    .hero.other-player strong { color:#000; }
    .party-hero-head { display:flex; align-items:center; justify-content:space-between; gap:6px; }
    .level-up-button { padding:0 6px; margin-left:5px; font-size:20px; font-weight:bold; line-height:1.2; color:#7a4a00; background:#ffe5a0; border:1px solid #986000; }
    .hero-actions { display:flex; align-items:center; gap:5px; }
    .inventory-button, .magic-button { position:relative; z-index:32; display:grid; place-items:center; width:32px; height:30px; padding:3px; background:var(--red); border-color:#6f1115; }
    .inventory-button svg, .magic-button svg { display:block; width:21px; height:21px; }
    .party-title { color:var(--red); font-weight:bold; margin-bottom:6px; }
    .command-help-list { list-style:none; margin:0; padding:0; }
    .command-help-list li { display:block; padding:8px 0; border-bottom:1px dashed #d5cba8; font-size:12px; }
    .command-shortcut { display:block; margin-bottom:4px; padding:5px 8px; font-family:monospace; font-size:12px; }
    #inventoryBackdrop { position:fixed; z-index:29; inset:0; background:#0008; opacity:0; pointer-events:none; transition:opacity .22s ease; }
    #inventoryPanel { position:fixed; z-index:30; left:50%; bottom:0; width:min(720px,calc(100vw - 24px)); max-height:min(65vh,600px); overflow:auto; padding:18px; background:var(--paper); border:1px solid var(--panel-border); border-bottom:0; border-radius:18px 18px 0 0; box-shadow:0 -8px 28px #0005; transform:translate(-50%,calc(100% + 24px)); transition:transform .24s ease; }
    body.inventory-open #inventoryBackdrop { opacity:1; pointer-events:auto; }
    body.inventory-open #inventoryPanel { transform:translate(-50%,0); }
    .inventory-panel-heading { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:10px; }
    .inventory-panel-heading h2 { margin:0; color:var(--red); font-size:18px; }
    #inventoryClose { width:36px; padding:4px; font-size:20px; line-height:1; }
    #inventoryContent { white-space:pre-wrap; line-height:1.55; }
    .muted { color:var(--muted); font-size:12px; }
    .grid { display:grid; grid-template-columns:1fr 1fr; gap:8px; }
    #adminView main.admin-main { height:auto; min-height:calc(100vh - 64px); display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); align-content:start; gap:16px; padding:20px; }
    #cemeteryView main.cemetery-main, #rulesView main.rules-main { flex:none; height:calc(100vh - 64px); height:calc(100dvh - 64px); display:block; overflow:auto; padding:clamp(16px,4vw,36px); }
    .rules-content { max-width:1100px; margin:0 auto; }
    .rules-lead { margin:0 0 16px; padding:16px; color:var(--label); background:var(--panel); border:1px solid var(--panel-border); border-left:4px solid var(--gold); border-radius:12px; line-height:1.6; }
    .rules-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); align-items:start; gap:14px; }
    .rules-card { margin:0; line-height:1.55; }
    .rules-card h2 { margin:0 0 10px; color:var(--red); font-size:17px; }
    .rules-card ul { margin:0; padding-left:20px; }
    .rules-card li + li { margin-top:7px; }
    .rules-card a { color:var(--red); font-weight:600; }
    .rules-card .muted { line-height:1.5; }
    .cemetery-heading { max-width:1100px; margin:0 auto 18px; }
    .cemetery-heading h2 { margin:0 0 6px; color:var(--red); }
    .cemetery-grid { max-width:1100px; margin:0 auto; display:grid; grid-template-columns:repeat(auto-fill,minmax(230px,1fr)); gap:14px; }
    .cemetery-card { background:var(--panel); border:1px solid var(--panel-border); border-left:4px solid var(--muted); border-radius:14px; padding:16px; box-shadow:var(--card-shadow); }
    .cemetery-card h3 { margin:0 0 8px; color:var(--red); }
    .cemetery-empty { max-width:1100px; margin:auto; padding:24px; text-align:center; color:var(--muted); background:var(--panel); border:1px dashed var(--panel-border); border-radius:14px; }
    .admin-user-row { display:flex; align-items:center; gap:8px; border-bottom:1px dashed var(--panel-heading-border); padding:8px 0; }
    .admin-user-row strong { min-width:120px; }
    .admin-user-row input { min-width:100px; }
    .admin-key-status { margin-top:10px; color:var(--label); }
    .rules-options { margin:12px 0 0; padding:12px; border:1px solid var(--panel-border); border-radius:10px; }
    .rules-options legend { padding:0 6px; color:var(--red); font-weight:700; }
    .rules-option { display:flex; align-items:flex-start; gap:9px; margin:10px 0; color:var(--ink); }
    .rules-option input { flex:0 0 auto; width:18px; height:18px; margin:2px 0 0; accent-color:var(--red); }
    .rules-option span { line-height:1.45; }
    .rules-option strong { display:block; }
    dialog { color:var(--ink); background:var(--paper); border:1px solid var(--panel-border); border-radius:16px; box-shadow:0 24px 64px #0005; }
    dialog::backdrop { background:#11182099; backdrop-filter:blur(3px); }
    dialog h2 { color:var(--red); }
    .diary-dialog { width:min(620px,calc(100vw - 24px)); max-height:min(85vh,760px); max-height:min(85dvh,760px); padding:20px; overflow:auto; }
    .diary-dialog h2 { margin:0; }
    .diary-heading { display:flex; align-items:center; justify-content:space-between; gap:12px; }
    .diary-note-list { list-style:none; margin:12px 0 0; padding:0; }
    .diary-note { display:flex; align-items:flex-start; justify-content:space-between; gap:12px; padding:12px 0; border-top:1px solid var(--panel-heading-border); }
    .diary-note-content { flex:1; min-width:0; overflow-wrap:anywhere; white-space:pre-wrap; }
    .diary-note-time { display:block; margin-bottom:5px; color:var(--muted); font-size:12px; }
    .diary-note-delete { flex:0 0 auto; }
    .chat { min-width:0; }
    @media (max-width:900px) {
      main { grid-template-columns:240px minmax(0, 1fr); }
      .header-actions { gap:8px; }
    }
    @media (max-width:700px) {
      header { justify-content:space-between; gap:8px; padding:8px 12px; }
      .app-title { flex:1; }
      header h1 { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:16px; }
      .app-version { font-size:10px; }
      header .status, .palette-control label { display:none; }
      .header-actions { flex:0 0 auto; gap:6px; }
      .header-actions button { min-width:0; padding:7px 9px; }
      .palette-control select { min-width:0; max-width:84px; padding:7px 20px 7px 7px; font-size:12px; }
      #sidebarToggle { display:inline-flex; align-items:center; justify-content:center; min-width:40px; }
      main { display:flex; flex-direction:column; height:auto; }
      #adminView main.admin-main { display:block; height:auto; }
      #cemeteryView main.cemetery-main, #rulesView main.rules-main { height:calc(100vh - 64px); height:calc(100dvh - 64px); }
      #sidebar {
        position:fixed; z-index:20; top:64px; bottom:0; left:0;
        width:min(86vw, 320px); border-right:1px solid var(--line);
        box-shadow:8px 0 24px #0005; transform:translateX(-105%);
        transition:transform .22s ease;
      }
      body.sidebar-open #sidebar { transform:translateX(0); }
      #sidebarBackdrop {
        position:fixed; z-index:19; inset:64px 0 0;
        background:#0008;
      }
      body.sidebar-open #sidebarBackdrop { display:block; }
      .chat { flex:1; height:auto; min-height:0; }
      #messages { padding:14px 12px; }
      .composer { padding:10px; }
      .composer-row { gap:6px; }
      .composer button { min-width:72px; padding:8px; }
      #commandsBtn { min-width:68px; }
      #inventoryPanel { max-height:min(70dvh,600px); padding:16px 14px max(16px,env(safe-area-inset-bottom)); }
    }
  </style>
</head>
<body>
<section id="loginView" class="login-view">
  <form id="loginForm" class="login-card">
    <h1>Avventure Fantasy</h1>
    <p>Accedi con le credenziali fornite dall'amministratore per continuare l'avventura o unirti a una sessione.</p>
    <label for="loginUsername">Nome utente</label>
    <input id="loginUsername" name="username" autocomplete="username" minlength="3" maxlength="32" required>
    <label for="loginPassword">Password</label>
    <input id="loginPassword" name="password" type="password" autocomplete="current-password" required>
    <p id="loginMessage" role="alert"></p>
    <div class="login-actions"><button id="loginSubmit" type="submit">Accedi</button></div>
    <div class="palette-control login-palette-control"><label for="loginPalette">Aspetto</label><select class="palette-select" id="loginPalette" aria-label="Scegli la palette colori"><option value="red">Rosso</option><option value="forest">Foresta</option><option value="arcane">Arcano</option><option value="midnight">Notte</option></select></div>
  </form>
</section>
<div id="gameView" hidden>
<header>
  <button id="sidebarToggle" type="button" aria-label="Apri il menu" aria-expanded="false">☰</button>
  <div class="app-title"><h1>Avventure Fantasy</h1><span id="appVersion" class="app-version" aria-label="Versione applicazione"></span></div>
  <div class="header-actions"><span id="databaseSavingIndicator" class="database-saving-indicator" role="status" aria-label="Caricamento o salvataggio dei dati sul database in corso" aria-live="polite" aria-hidden="true" title="Caricamento o salvataggio dei dati sul database in corso" hidden><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><ellipse cx="12" cy="5" rx="8" ry="3" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3" fill="none" stroke="currentColor" stroke-width="1.8"/></svg></span><div class="status" id="status">Caricamento...</div><span id="currentUser" class="status"></span><div class="palette-control"><label for="gamePalette">Palette</label><select class="palette-select" id="gamePalette" aria-label="Scegli la palette colori"><option value="red">Rosso</option><option value="forest">Foresta</option><option value="arcane">Arcano</option><option value="midnight">Notte</option></select></div><button id="adminBtn" class="secondary" type="button" hidden>Amministrazione</button><button id="rulesBtn" class="secondary" type="button" aria-label="Consulta le regole applicate" title="Regole applicate">?</button><button id="logoutBtn" class="secondary" type="button">Esci</button></div>
</header>
<div id="sidebarBackdrop"></div>
<div id="inventoryBackdrop"></div>
<main>
  <aside id="sidebar">
    <div class="panel">
      <div class="panel-heading"><h2>Partita</h2><button id="editPartyBtn" class="secondary" type="button" title="Modifica personaggi del party" aria-label="Modifica personaggi del party" hidden><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20l4-.8L20 7a2.1 2.1 0 0 0-3-3L5 16zM14.5 6.5l3 3"/></svg></button></div>
      <div id="partyAdventureTitle" class="party-title">Nessuna avventura selezionata</div>
      <button id="diaryBtn" class="secondary" type="button" style="width:100%;margin:0 0 8px" disabled>Gestisci diario</button>
      <div id="party"></div>
    </div>
    <div class="panel">
      <h2>Avventure</h2>
      <div id="adventureList"></div>
      <button class="secondary" style="width:100%;margin-top:8px" id="newBtn">Nuova avventura</button>
    </div>
    <div class="panel">
      <h2>I miei personaggi</h2>
      <div id="characterList"></div>
      <button class="secondary" style="width:100%;margin-top:8px" id="newCharBtn">Nuovo personaggio</button>
    </div>
    <button id="cemeteryBtn" class="secondary" type="button" style="width:100%">Cimitero degli Eroi</button>
  </aside>
  <section class="chat">
    <div id="messages"></div>
    <nav id="storyPagination" class="story-pagination" aria-label="Pagine della cronaca" hidden>
      <button id="storyPrevious" class="secondary" type="button" aria-label="Pagina precedente">‹ Precedente</button>
      <span id="storyPageStatus" aria-live="polite"></span>
      <button id="storyNext" class="secondary" type="button" aria-label="Pagina successiva">Successiva ›</button>
    </nav>
    <div id="output"></div>
    <div class="composer">
      <div class="composer-row">
        <textarea id="action" placeholder="Descrivi l'azione (es. Elara: esamino la porta). Per più personaggi, una riga per ciascuno; i comandi / si inviano separatamente."></textarea>
        <button id="commandsBtn" class="secondary" type="button" aria-label="Mostra i comandi disponibili">Comandi</button>
        <button id="sendBtn">Invia</button>
      </div>
    </div>
  </section>
</main>

<section id="inventoryPanel" role="dialog" aria-modal="true" aria-labelledby="inventoryTitle" aria-hidden="true">
  <div class="inventory-panel-heading">
    <h2 id="inventoryTitle">Risultato</h2>
    <button id="inventoryClose" type="button" aria-label="Chiudi pannello">×</button>
  </div>
  <div id="inventoryContent"></div>
</section>

<dialog id="characterDialog">
  <form method="dialog" style="min-width:min(420px,90vw)">
    <h2>Nuovo personaggio</h2>
    <label>Nome</label><input id="charName" required>
    <label>Razza</label><select id="charRace"></select>
    <label>Classe</label><select id="charClass"></select>
    <p class="muted">Elfo, Nano e Halfling sono classi legate alla rispettiva razza; per Umani sono disponibili le altre classi.</p>
    <label>Allineamento</label><select id="charAlignment"><option>Legale</option><option>Neutrale</option><option>Caotico</option></select>
    <label>Livello</label><input id="charLevel" type="number" min="1" value="1">
    <div style="display:flex;gap:8px;margin-top:14px">
      <button value="cancel" class="secondary">Annulla</button>
      <button value="ok" id="createChar">Crea</button>
    </div>
  </form>
</dialog>

<dialog id="editPartyDialog" aria-labelledby="editPartyTitle">
  <form id="editPartyForm">
    <h2 id="editPartyTitle">Modifica personaggi del party</h2>
    <p class="muted">Solo il creatore può correggere i personaggi del party. Le modifiche sono condivise e valgono anche nelle altre avventure in cui sono presenti.</p>
    <label for="editPartyCharacter">Personaggio</label><select id="editPartyCharacter" required></select>
    <div id="editPartyFields"></div>
    <p id="editPartyError" role="alert"></p>
    <div style="display:flex;gap:8px;margin-top:14px"><button id="editPartyCancel" type="button" class="secondary">Chiudi</button><button id="editPartySave" type="submit" disabled>Salva correzioni</button></div>
  </form>
</dialog>

<dialog id="adventureDialog">
  <form method="dialog" style="min-width:min(520px,90vw)">
    <h2>Nuova avventura</h2>
    <label>Titolo</label><input id="advTitle" placeholder="Opzionale">
    <label>Personaggi</label><select id="advParty" multiple size="5"></select>
    <label>Modulo PDF</label><select id="advModule"><option value="">Scenario predefinito</option></select>
    <label>Modalita</label><select id="advMode"><option value="interattiva">Interattiva - dadi reali</option><option value="classica">Classica - autodadi</option></select>
    <fieldset id="additionalRules" class="rules-options">
      <legend>Regole aggiuntive opzionali</legend>
      <div id="additionalRulesOptions" aria-describedby="additionalRulesNote"></div>
      <p id="additionalRulesNote" class="muted">Le opzioni indicano quali calcoli deterministici sono disponibili via /regola e quali effetti restano al DM AI; non costituiscono un'implementazione completa dei regolamenti. Sono adattamenti di meccaniche, non riproduzioni di testi, tabelle, illustrazioni, loghi o altri elementi proprietari. Per i riferimenti SRD e l'attribuzione CC BY 4.0 consulta la pagina Regole applicate.</p>
    </fieldset>
    <div style="display:flex;gap:8px;margin-top:14px">
      <button value="cancel" class="secondary">Annulla</button>
      <button value="ok" id="createAdv">Inizia</button>
    </div>
  </form>
</dialog>

<dialog id="joinDialog">
  <form method="dialog" style="min-width:min(420px,90vw)">
    <h2>Unisciti alla sessione</h2>
    <p id="joinAdventureTitle"></p>
    <label for="joinCharacter">Personaggio da portare</label>
    <select id="joinCharacter" required></select>
    <div style="display:flex;gap:8px;margin-top:14px">
      <button value="cancel" class="secondary">Annulla</button>
      <button value="ok" id="joinSubmit">Unisciti</button>
    </div>
  </form>
</dialog>
</div>

<dialog id="diaryDialog" class="diary-dialog" aria-labelledby="diaryTitle">
  <div class="diary-heading">
    <h2 id="diaryTitle">Diario dell'avventura</h2>
    <button id="diaryClose" class="secondary" type="button" aria-label="Chiudi diario">×</button>
  </div>
  <p id="diaryAdventureTitle" class="muted"></p>
  <label for="diaryNoteInput">Nuova annotazione</label>
  <textarea id="diaryNoteInput" rows="3" maxlength="2000" placeholder="Scrivi un appunto per il gruppo..."></textarea>
  <button id="diarySave" type="button" style="margin-top:8px">Salva annotazione</button>
  <p id="diaryMessage" class="admin-key-status" role="status" aria-live="polite"></p>
  <ul id="diaryNotes" class="diary-note-list"></ul>
</dialog>

<section id="adminView" hidden>
  <header>
    <h1>Amministrazione</h1>
    <div style="display:flex;align-items:center;gap:12px"><span id="adminCurrentUser" class="status"></span><button id="adminBack" class="secondary" type="button">Torna al gioco</button><button id="adminLogoutBtn" class="secondary" type="button">Esci</button></div>
  </header>
  <main class="admin-main">
    <section class="panel">
      <h2>Account giocatori</h2>
      <p class="muted">Gli account sono conservati in modo protetto; le password non sono mai salvate in chiaro.</p>
      <form id="adminUserForm">
        <label for="newUsername">Nome utente</label><input id="newUsername" minlength="3" maxlength="32" required>
        <label for="newUserPassword">Password (almeno 10 caratteri)</label><input id="newUserPassword" type="password" minlength="10" required>
        <button type="submit" style="margin-top:10px">Crea utente</button>
      </form>
      <div id="adminUsers" style="margin-top:14px"></div>
      <p id="adminUserMessage" class="admin-key-status" role="status"></p>
    </section>
    <section class="panel">
      <h2>Manutenzione avventure</h2>
      <p class="muted">Gestisci tutte le avventure, anche quelle iniziali, senza proprietario o con creatore offline. Le date sono quelle registrate dal database.</p>
      <div id="adminAdventures" aria-label="Avventure da gestire"></div>
      <button id="cleanupAdventuresBtn" class="danger" type="button" style="margin-top:12px">Pulisci tutte le avventure</button>
      <p id="cleanupAdventuresMessage" class="admin-key-status" role="status"></p>
    </section>
    <section class="panel">
      <h2>Chiave API Gemini</h2>
      <p class="muted">La chiave salvata qui ha priorità su <code>GEMINI_API_KEY</code> e viene scritta nel file locale protetto.</p>
      <label for="adminApiKey">Nuova chiave API</label>
      <input id="adminApiKey" type="password" autocomplete="new-password" placeholder="Incolla la chiave per sostituirla">
      <div style="display:flex;gap:8px;margin-top:12px"><button id="saveApiKey" type="button">Salva chiave</button><button id="clearApiKey" class="secondary" type="button">Rimuovi chiave salvata</button></div>
      <p id="adminApiKeyStatus" class="admin-key-status" role="status"></p>
      <p id="adminApiKeyMessage" class="admin-key-status" role="alert"></p>
    </section>
  </main>
</section>
<section id="cemeteryView" hidden>
  <header>
    <h1>Cimitero degli Eroi</h1>
    <div class="header-actions"><div class="palette-control"><label for="cemeteryPalette">Palette</label><select class="palette-select" id="cemeteryPalette" aria-label="Scegli la palette colori"><option value="red">Rosso</option><option value="forest">Foresta</option><option value="arcane">Arcano</option><option value="midnight">Notte</option></select></div><button id="cemeteryBack" class="secondary" type="button">Torna all'avventura</button><button id="cemeteryLogoutBtn" class="secondary" type="button">Esci</button></div>
  </header>
  <main class="cemetery-main">
    <div class="cemetery-heading"><h2>Caduti in avventura</h2><p class="muted">I personaggi nel cimitero non possono essere scelti per nuove sessioni.</p></div>
    <div id="cemeteryList" class="cemetery-grid"></div>
  </main>
</section>
<section id="rulesView" aria-labelledby="rulesTitle" hidden>
  <header>
    <h1 id="rulesTitle" tabindex="-1">Regole applicate</h1>
    <div class="header-actions"><div class="palette-control"><label for="rulesPalette">Palette</label><select class="palette-select" id="rulesPalette" aria-label="Scegli la palette colori"><option value="red">Rosso</option><option value="forest">Foresta</option><option value="arcane">Arcano</option><option value="midnight">Notte</option></select></div><button id="rulesBack" class="secondary" type="button">Torna al gioco</button><button id="rulesLogoutBtn" class="secondary" type="button">Esci</button></div>
  </header>
  <main class="rules-main">
    <div class="rules-content">
      <p class="rules-lead">Questa guida riassume le funzionalità web, le regole e le automazioni del gioco. È un gioco di ruolo fantasy con meccaniche BECMI e opzioni ispirate allo SRD 5.2.1; non è affiliato né approvato dai titolari delle fonti. Le procedure sono adattamenti, non trascrizioni, e molte decisioni narrative sono affidate al Dungeon Master AI.</p>
      <h2>Sommario delle funzionalità</h2>
      <div class="rules-grid">
        <article class="panel rules-card">
          <h2>Accesso e aspetto</h2>
          <ul>
            <li>Accedi con un account creato dall'amministratore; la sessione resta disponibile nel browser fino alla scadenza o all'uscita.</li>
            <li>Scegli la palette Rosso, Foresta, Arcano o Notte dal login o dall'intestazione: la scelta viene conservata nel browser.</li>
            <li>Su dispositivi mobili il pannello laterale è richiudibile. L'icona del database segnala le operazioni di caricamento o salvataggio in corso.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Personaggi e avventure</h2>
          <ul>
            <li>Crea i tuoi personaggi e consulta il loro riepilogo. Puoi eliminarli; l'ultimo personaggio di un'avventura non può essere eliminato finché esiste l'avventura.</li>
            <li>Crea un'avventura scegliendo party, modalità di gioco, eventuale modulo PDF e regole opzionali. Il creatore può eliminarla.</li>
            <li>Unisciti con un tuo personaggio a un'avventura esistente: sono visibili e accessibili per il join solo quelle il cui creatore è online.</li>
            <li>Nel pannello Partita il creatore può usare la matita per correggere i personaggi del party, compresi PF, stato di morte, caratteristiche, inventario, incantesimi e slot. La scheda è condivisa anche con le altre avventure del personaggio.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Giocare insieme e consultare la cronaca</h2>
          <ul>
            <li>Invia le azioni al Dungeon Master AI; per controllare più personaggi propri scrivi una riga per ciascuno, ad esempio <code>Elara: esamino la porta</code>.</li>
            <li>La cronaca è condivisa e si aggiorna automaticamente per i partecipanti; quando è lunga viene suddivisa in pagine.</li>
            <li>Nella modalità interattiva il DM chiede i tiri dei giocatori; l'icona del dado apre il simulatore online in un popup. Nella modalità classica i tiri vengono gestiti automaticamente.</li>
            <li>Il diario dell'avventura permette di aggiungere, consultare ed eliminare annotazioni condivise con il gruppo.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Comandi, inventario e magia</h2>
          <ul>
            <li>Il pulsante Comandi apre l'elenco dei comandi web e inserisce quello scelto nella casella di testo. Invia un comando per volta: i risultati si aprono nel pannello inferiore.</li>
            <li>Per una domanda o una correzione fuori gioco usa <code>/dm</code> o <code>/info</code> seguito dal messaggio, anche su più righe. La risposta è condivisa nella cronaca e non viene consumato un turno.</li>
            <li>Usa lo zaino o <code>/inventario</code> per consultare l'equipaggiamento; <code>/magia</code> mostra slot, incantesimi preparati e appresi. <code>Nome: /memorizza &lt;incantesimo&gt;</code> prepara o sostituisce l'unico incantesimo preparato dello stesso cerchio; se ce ne sono diversi usa <code>Nome: /memorizza &lt;nuovo&gt; | &lt;preparato&gt;</code>. Gli slot usati richiedono un riposo. Il creatore gestisce gli incantesimi appresi nell'editor del party.</li>
            <li>Il bottino comune in oro viene diviso dal motore tra i membri vivi del party; il resto va al capo spedizione (il primo eroe dell'avventura, se vivo) e ogni MO assegnata conferisce un PE. Gli oggetti vengono registrati solo quando il DM ne indica il destinatario. Controlla il risultato nella cronaca; se manca, chiedi chiarimenti o usa la matita del creatore.</li>
            <li><code>/lancia &lt;incantesimo&gt;</code> verifica preparazione e slot prima del lancio. <code>/riposo lungo</code> applica una notte al party; <code>/riposo breve</code> gestisce la pausa BECMI. Con riposo 5e usa <code>/regola riposo breve "Nome PG" &lt;dadi vita&gt;</code>.</li>
            <li>Il DM può segnalare un riposo completato; controlla che il risultato del motore compaia nella cronaca. Se manca, usa il comando esplicito. I riposi non vengono applicati retroattivamente.</li>
            <li><code>/torcia</code>, <code>/ambiente</code>, <code>/incontri</code> e <code>/modalita</code> gestiscono illuminazione, esplorazione e modalità; <code>/regola</code> mostra i comandi deterministici disponibili.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Morte, esportazioni e dati</h2>
          <ul>
            <li>Il Cimitero degli Eroi mostra i personaggi deceduti e l'avventura in cui sono caduti; non possono agire o partecipare a nuove sessioni. Con la regola opzionale dei tiri contro morte, 0 PF non indica automaticamente un decesso.</li>
            <li>Il DM può decidere un ritorno in vita: il motore lo registra quando riceve un esito strutturato valido. Una correzione manuale è disponibile al creatore tramite la matita.</li>
            <li>Scarica schede e mappe PDF, manuale dei comandi e cronaca; le schede di più personaggi vengono scaricate in un archivio ZIP.</li>
            <li>Personaggi, avventure e cronaca sono salvati nel database configurato; il loro contenuto è condiviso secondo l'accesso all'avventura.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Amministrazione</h2>
          <ul>
            <li>La pagina Amministrazione è riservata all'amministratore: consente di gestire account e password e configurare la chiave API Gemini.</li>
            <li>La manutenzione mostra tutte le avventure, anche quelle non visibili ai giocatori, e la data dell'ultimo messaggio; permette di eliminarle singolarmente o tutte insieme previa conferma.</li>
          </ul>
        </article>
      </div>
      <h2>Regole e automazioni nel dettaglio</h2>
      <div class="rules-grid">
        <article class="panel rules-card">
          <h2>Ambientazione delle regole e personaggi</h2>
          <ul>
            <li>Struttura a fasce BECMI: Basic (livelli 1–3), Expert (4–14), Companion (15–25), Master (26+) e Immortal per i personaggi immortali.</li>
            <li>Nove classi selezionabili: Guerriero, Chierico, Mago, Ladro, Nano, Elfo, Halfling, Druido e Paladino. Elfo, Nano e Halfling sono vincolati alla razza omonima; le altre classi sono offerte per Umani. Druido e Paladino sono estensioni del progetto.</li>
            <li>Sei caratteristiche (Forza, Intelligenza, Saggezza, Destrezza, Costituzione, Carisma), con modificatori da −3 a +3. Creazione con valori predefiniti per classe oppure sei tiri separati di 3d6.</li>
            <li>Punti ferita iniziali basati sul dado vita e sulla Costituzione; oro iniziale fisso per classe o 3d6 × 10 nella creazione casuale. Equipaggiamento iniziale definito per classe e allineamento Legale, Neutrale o Caotico.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Combattimento, crescita e scheda</h2>
          <ul>
            <li>Classe Armatura discendente e THAC0 calcolato per classe/livello; il codice pre-calcola risultati d'attacco di riferimento contro CA 9, 5, 2, 0 e −5.</li>
            <li>Cinque categorie di Tiri Salvezza: Morte/Veleno, Bacchette, Paralisi, Soffio e Incantesimi, con valori dipendenti da classe e livello.</li>
            <li>Punti Esperienza e soglie di avanzamento per classe; il codice attribuisce 1 PE per ogni MO recuperata come istruzione al DM. Il dado vita cresce fino al 9° livello, poi si applica un incremento fisso per classe.</li>
            <li>Le soglie di livello massimo cambiano per classe; il codice gestisce anche fasce e ranghi Immortali. Senza i tiri contro morte, i personaggi a 0 PF sono considerati deceduti; con l'opzione attiva si usano i comandi deterministici per morte, danni a 0 PF e stabilizzazione.</li>
            <li>Le opzioni 5e forniscono calcoli separati, non un simulatore completo: modificatori e CD vengono forniti dall'utente, il tiro critico ai danni va indicato manualmente e competenze, azioni e flusso dei turni non sono automatizzati.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Magia e riposo</h2>
          <ul>
            <li>Slot giornalieri calcolati per classe e livello; Mago/Elfo usano magia arcana, Chierico/Druido/Paladino magia divina.</li>
            <li>Il database contiene 36 incantesimi (cerchi 1–3); si possono preparare, lanciare e consumare slot. La tabella degli slot contempla cerchi più alti, ma il catalogo presente è limitato ai primi tre.</li>
            <li>Il DM può registrare un riposo lungo completato nella narrazione; il motore applica i recuperi e li riporta nella cronaca. In alternativa usa /riposo lungo per il party o /riposo breve.</li>
            <li>Le regole opzionali di riposo 5e sono semplificate: riposo breve con dadi vita tramite /regola riposo breve; riposo lungo ripristina PF e slot e recupera fino a metà dei dadi vita, entro il livello.</li>
            <li>Con /riposo lungo BECMI, in un luogo buio è previsto un controllo di imboscata notturna, con probabilità 1 su 1d8; il riposo in un ambiente illuminato è trattato come sicuro. Per un riposo narrato la sicurezza è valutata dal DM.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Esplorazione, luce e incontri</h2>
          <ul>
            <li>Un turno di esplorazione dura 10 minuti nei dungeon bui. Una torcia dura 6 turni; la sostituzione automatica da inventario è attiva per impostazione predefinita.</li>
            <li>La luce ambientale sospende il consumo delle torce. L'ambiente può essere rilevato dalla narrazione del DM oppure impostato manualmente.</li>
            <li>Nel buio totale il prompt applica una penalità di −4 al tiro per colpire e alla CA. È una regola personalizzata del progetto.</li>
            <li>Incontri erranti nei dungeon: frequenza rara (ogni 4 turni, 1 su 1d8), normale (ogni 3, 1 su 1d6), frequente (ogni 2, 1 su 1d6), oppure disattivata; è previsto un cooldown.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Dadi e decisioni del Dungeon Master</h2>
          <ul>
            <li>Modalità Interattiva: il DM chiede al giocatore il tiro per le prove incerte e attende il risultato reale; dopo un attacco riuscito chiede separatamente il tiro dei danni. Il DM gestisce direttamente i tiri di mostri e pericoli.</li>
            <li>Modalità Classica: il DM narra le prove mostrando i tiri e i calcoli; è disponibile anche il lancio automatico dei dadi locali.</li>
            <li>Il progetto include tiri di reazione dei mostri 2d6 (da attacco immediato ad atteggiamento amichevole) e tiri di morale 2d6, richiesti dalle istruzioni al DM.</li>
            <li>Iniziativa e sorpresa opzionali vengono calcolate solo su richiesta con /regola iniziativa e /regola sorpresa, non a ogni turno. Le abilità del Ladro usano /regola ladro con una soglia fornita dall'utente.</li>
            <li>Il motore accetta le 15 condizioni standard e l'alias storico <code>impedito</code>, ma non applica i loro effetti né tiene i livelli di esaustione: questi restano al DM AI. Movimento, effetti degli incantesimi e molte procedure restano narrativi e possono variare.</li>
          </ul>
        </article>
        <article class="panel rules-card">
          <h2>Fonti aperte e idee per estensioni</h2>
          <ul>
            <li><a href="https://www.basicfantasy.org/downloads.html" target="_blank" rel="noopener noreferrer">Basic Fantasy RPG — download ufficiali</a>: gioco old-school vicino a BECMI, pubblicato con contenuti sotto CC BY-SA 4.0. Utile come riferimento per esplorazione, incontri, mostri, tesori e procedure da rendere deterministiche. Per riutilizzare materiale, verificare attribuzione e condizioni ShareAlike.</li>
            <li><a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener noreferrer">Testo della licenza CC BY-SA 4.0</a>: attribuire la fonte, indicare le modifiche e distribuire gli adattamenti alle stesse condizioni.</li>
            <li><a href="https://www.dndbeyond.com/srd" target="_blank" rel="noopener noreferrer">System Reference Document 5.2.1 (SRD 5.2.1)</a>: fonte di meccaniche rilasciate sotto CC BY 4.0. Per il materiale SRD utilizzato nel progetto si applica l'attribuzione richiesta: This work includes material from the System Reference Document 5.2.1 ("SRD 5.2.1") by Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2.1 is licensed under the Creative Commons Attribution 4.0 International License, available at https://creativecommons.org/licenses/by/4.0/legalcode. Il progetto adotta meccaniche, senza copiare testi, tabelle o illustrazioni dei manuali.</li>
            <li>Non vengono riutilizzati contenuti, marchi, loghi o nomi proprietari da fonti non distribuite con una licenza aperta compatibile.</li>
            <li>In creazione avventura puoi attivare sorpresa/iniziativa Basic Fantasy e abilità percentuali del Ladro: adattamenti homebrew con calcoli deterministici su comando, non risoluzioni automatiche a ogni turno.</li>
            <li>Prossime estensioni sensate: procedure verificabili per trappole e porte segrete; morale e reazione risolti dal codice; ingombro, turni di guardia, tesori e assegnazione PE configurabili.</li>
          </ul>
          <p class="muted">Le licenze si applicano ai contenuti e alle versioni indicati dalle rispettive fonti: verificare sempre il testo aggiornato prima di integrare regole, tabelle o testi nel progetto.</p>
        </article>
      </div>
    </div>
  </main>
</section>
<script>
let state = null;
let activeId = null;
let activeDiaryAdventureId = null;
let databaseActivityOperations = 0;
const PALETTE_NAMES = new Set(['red', 'forest', 'arcane', 'midnight']);

async function loadAppVersion() {
  const response = await fetch('/app.webmanifest', {cache:'no-cache'});
  if (!response.ok) throw new Error(`Caricamento manifest non riuscito (${response.status}).`);
  const manifest = await response.json();
  if (typeof manifest.version !== 'string' || !manifest.version.trim()) {
    throw new Error('Il manifest non contiene una versione valida.');
  }
  const version = manifest.version.trim();
  const versionLabel = document.getElementById('appVersion');
  versionLabel.textContent = `v${version}`;
  versionLabel.setAttribute('aria-label', `Versione ${version}`);
}

loadAppVersion().catch(error => console.warn('Impossibile caricare la versione dal manifest.', error));

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/service-worker.js').catch(error => {
      console.warn('Registrazione service worker non riuscita.', error);
    });
  });
}

function applyPalette(palette, persist = true) {
  const selected = PALETTE_NAMES.has(palette) ? palette : 'red';
  document.body.dataset.palette = selected;
  document.querySelectorAll('.palette-select').forEach(select => { select.value = selected; });
  const themeColors = {red:'#9c1c20', forest:'#24664f', arcane:'#68469b', midnight:'#111820'};
  document.querySelector('meta[name="theme-color"]').content = themeColors[selected];
  if (persist) {
    try {
      localStorage.setItem('dnd_web_palette', selected);
    } catch (error) {
      console.warn('Impossibile salvare la palette in questo browser.', error);
      document.getElementById('output').textContent = 'Palette applicata, ma non salvata nel browser.';
    }
  }
}

try {
  applyPalette(localStorage.getItem('dnd_web_palette') || 'red', false);
} catch (error) {
  console.warn('Impossibile leggere la palette salvata nel browser.', error);
  applyPalette('red', false);
}
document.querySelectorAll('.palette-select').forEach(select => {
  select.addEventListener('change', () => applyPalette(select.value));
});

function setDatabaseActivity(active) {
  databaseActivityOperations = Math.max(0, databaseActivityOperations + (active ? 1 : -1));
  const indicator = document.getElementById('databaseSavingIndicator');
  indicator.hidden = databaseActivityOperations === 0;
  indicator.setAttribute('aria-hidden', String(indicator.hidden));
}

const WEB_COMMANDS = [
  {label:'/help', value:'/help', description:'Mostra la guida rapida.'},
  {label:'/dm [messaggio]', value:'/dm ', description:'Invia una domanda o correzione direttamente al DM, anche su più righe, senza consumare un turno.'},
  {label:'/info [messaggio]', value:'/info ', description:'Alias di /dm.'},
  {label:'/aiuto', value:'/aiuto', description:'Alias di /help.'},
  {label:'/help pdf', value:'/help pdf', description:'Genera il manuale comandi PDF.'},
  {label:'/comandi pdf', value:'/comandi pdf', description:'Alias per generare il manuale comandi PDF.'},
  {label:'/inventario [nome|party]', value:'/inventario ', description:'Mostra l’inventario di un personaggio o del party.'},
  {label:'/zaino [nome|party]', value:'/zaino ', description:'Alias di /inventario.'},
  {label:'/livello', value:'/livello', description:'Verifica e applica gli avanzamenti dovuti per PE senza consumare un turno.'},
  {label:'/magia', value:'/magia', spellCommand:true, description:'Mostra grimorio e slot.'},
  {label:'/incantesimi', value:'/incantesimi', spellCommand:true, description:'Mostra grimorio e slot (comando per Chierici).'},
  {label:'/grimorio', value:'/grimorio', description:'Mostra slot, incantesimi preparati e appresi compatibili.'},
  {label:'/catalogo [personaggio]', value:'/catalogo ', description:'Mostra il catalogo generale della classe, anche per incantesimi non appresi.'},
  {label:'/memorizza [incantesimo]', value:'/memorizza ', description:'Prepara o sostituisce un incantesimo; per scegliere usa “Nome: /memorizza nuovo | preparato”.'},
  {label:'/lancia [incantesimo]', value:'/lancia ', description:'Lancia solo un incantesimo preparato con slot disponibile; specifica il personaggio con “Nome: /lancia …”.'},
  {label:'/riposo', value:'/riposo', description:'Mostra come scegliere il tipo di riposo.'},
  {label:'/riposo lungo', value:'/riposo lungo', description:'Applica una notte di riposo al party.'},
  {label:'/riposo breve', value:'/riposo breve', description:'Applica una pausa BECMI; per il riposo breve 5e usa /regola.'},
  {label:'/torcia [on|off|auto]', value:'/torcia ', description:'Gestisce torce; completa con on, off o auto.'},
  {label:'/ambiente [tipo]', value:'/ambiente ', description:'Imposta taverna, citta, dungeon o auto.'},
  {label:'/incontri [frequenza]', value:'/incontri ', description:'Usa raro, normale, frequente oppure off.'},
  {label:'/modalita [tipo]', value:'/modalita ', description:'Usa interattiva o classica.'},
  {label:'/regola', value:'/regola help', description:'Mostra e applica le regole deterministiche selezionate per l’avventura.'},
  {label:'/scheda pdf', value:'/scheda pdf', description:'Esporta la scheda del primo eroe del party.'},
  {label:'/mappa pdf', value:'/mappa pdf', description:'Esporta la mappa tattica PDF.'},
  {label:'/esporta', value:'/esporta', description:'Esporta la cronaca della campagna.'},
  {label:'/esporta mappa', value:'/esporta mappa', description:'Esporta la mappa tattica PDF.'},
  {label:'/esporta scheda', value:'/esporta scheda', description:'Scarica le schede PDF del party, in ZIP se sono più di una.'},
  {label:'/suoni [test|prova]', value:'/suoni ', description:'Attiva/disattiva gli effetti o prova i suoni.'},
  {label:'/audio [test|prova]', value:'/audio ', description:'Alias di /suoni.'}
];

function closeSidebar() {
  document.body.classList.remove('sidebar-open');
  document.getElementById('sidebarToggle').setAttribute('aria-expanded', 'false');
}

let activeInventoryName = null;
let activeDrawerCommand = null;
let drawerRequestId = 0;
let inventoryReturnFocus = null;

function openDrawer(title, content, inventoryName = null, drawerCommand = null) {
  closeSidebar();
  inventoryReturnFocus = document.activeElement;
  activeInventoryName = inventoryName;
  activeDrawerCommand = drawerCommand;
  drawerRequestId += 1;
  document.getElementById('inventoryTitle').textContent = title;
  document.getElementById('inventoryContent').replaceChildren(document.createTextNode(content));
  document.body.classList.add('inventory-open');
  document.getElementById('inventoryPanel').setAttribute('aria-hidden', 'false');
  document.getElementById('inventoryClose').focus();
}

function openCommandsDrawer() {
  openDrawer('Comandi disponibili', '');
  const content = document.getElementById('inventoryContent');
  content.replaceChildren();
  const adventure = state?.adventures.find(item => item.id === activeId);
  const firstCharacterName = adventure?.party?.[0];
  const firstCharacter = state?.characters.find(character => character.nome === firstCharacterName);
  const isCleric = firstCharacter?.classe?.toLowerCase() === 'chierico';
  const spellCommand = isCleric ? '/incantesimi' : '/magia';
  const list = document.createElement('ul');
  list.className = 'command-help-list';
  WEB_COMMANDS.forEach(command => {
    if (command.spellCommand && command.value !== spellCommand) return;
    const item = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'command-shortcut';
    button.textContent = command.label;
    button.title = 'Inserisci ' + command.label;
    button.onclick = () => {
      const input = document.getElementById('action');
      input.value = command.value;
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
      closeInventory();
    };
    const description = document.createElement('span');
    description.textContent = command.description;
    item.append(button, description);
    list.appendChild(item);
  });
  content.appendChild(list);
}

function closeInventory() {
  const panel = document.getElementById('inventoryPanel');
  const focusIsInside = panel.contains(document.activeElement);
  document.body.classList.remove('inventory-open');
  activeInventoryName = null;
  activeDrawerCommand = null;
  drawerRequestId += 1;
  if (focusIsInside) {
    const focusTarget = inventoryReturnFocus?.isConnected
      ? inventoryReturnFocus
      : document.getElementById('commandsBtn');
    focusTarget?.focus();
  }
  inventoryReturnFocus = null;
  panel.setAttribute('aria-hidden', 'true');
}

document.getElementById('sidebarToggle').onclick = () => {
  const open = document.body.classList.toggle('sidebar-open');
  document.getElementById('sidebarToggle').setAttribute('aria-expanded', String(open));
};
document.getElementById('sidebarBackdrop').onclick = closeSidebar;
document.getElementById('inventoryBackdrop').onclick = closeInventory;
document.getElementById('inventoryClose').onclick = closeInventory;
document.getElementById('diaryBtn').onclick = openDiary;
document.getElementById('diaryClose').onclick = () => document.getElementById('diaryDialog').close();
document.getElementById('diaryDialog').addEventListener('close', () => { activeDiaryAdventureId = null; });
document.getElementById('diarySave').onclick = saveDiaryNote;
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    closeSidebar();
    closeInventory();
  }
});

document.getElementById('commandsBtn').onclick = openCommandsDrawer;

async function api(url, data, trackDatabaseActivity = Boolean(data)) {
  if (trackDatabaseActivity) setDatabaseActivity(true);
  try {
    const res = await fetch(url, data ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)} : {});
    const json = await res.json();
    if (!res.ok) throw new Error(json.error || 'Errore');
    return json;
  } finally {
    if (trackDatabaseActivity) setDatabaseActivity(false);
  }
}

let authenticated = false;
let presenceInFlight = false;

async function updatePresence() {
  if (!authenticated || presenceInFlight) return;
  presenceInFlight = true;
  try { await api('/api/presence', {}, false); }
  finally { presenceInFlight = false; }
}

let refreshing = false;
let renderedAdventureId = null;
let renderedStorySnapshot = '';
let renderedStoryPageCount = 0;
let storyPageIndex = 0;
const STORY_PAGE_LINE_LIMIT = 60;

function showLogin(message = '') {
  authenticated = false;
  document.getElementById('gameView').hidden = true;
  document.getElementById('adminView').hidden = true;
  document.getElementById('cemeteryView').hidden = true;
  document.getElementById('rulesView').hidden = true;
  document.getElementById('loginView').hidden = false;
  document.getElementById('loginMessage').textContent = message;
  activeId = null;
  state = null;
  renderedAdventureId = null;
  renderedStorySnapshot = '';
  renderedStoryPageCount = 0;
  storyPageIndex = 0;
}

async function showGame(user) {
  authenticated = true;
  await updatePresence();
  document.getElementById('loginView').hidden = true;
  document.getElementById('adminView').hidden = true;
  document.getElementById('cemeteryView').hidden = true;
  document.getElementById('rulesView').hidden = true;
  document.getElementById('gameView').hidden = false;
  document.getElementById('currentUser').textContent = user.username;
  document.getElementById('adminBtn').hidden = !user.is_admin;
  await refresh();
}

document.getElementById('loginForm').onsubmit = async event => {
  event.preventDefault();
  const message = document.getElementById('loginMessage');
  try {
    const result = await api('/api/login', {
      username:document.getElementById('loginUsername').value,
      password:document.getElementById('loginPassword').value
    });
    document.getElementById('loginPassword').value = '';
    await showGame(result.user);
  } catch(e) { message.textContent = e.message; }
};

document.getElementById('logoutBtn').onclick = async () => {
  try {
    await api('/api/logout', {});
    activeId = null;
    showLogin();
  } catch(e) { document.getElementById('status').textContent = e.message; }
};

document.getElementById('adminBtn').onclick = openAdmin;
document.getElementById('adminLogoutBtn').onclick = () => document.getElementById('logoutBtn').click();
document.getElementById('rulesBtn').onclick = openRules;
document.getElementById('rulesLogoutBtn').onclick = () => document.getElementById('logoutBtn').click();
document.getElementById('rulesBack').onclick = () => {
  document.getElementById('rulesView').hidden = true;
  document.getElementById('gameView').hidden = false;
  document.getElementById('rulesBtn').focus();
};
document.getElementById('cemeteryBtn').onclick = () => {
  closeSidebar();
  closeInventory();
  document.getElementById('gameView').hidden = true;
  document.getElementById('cemeteryView').hidden = false;
  renderCemetery();
};
document.getElementById('cemeteryBack').onclick = async () => {
  document.getElementById('cemeteryView').hidden = true;
  document.getElementById('gameView').hidden = false;
  await refresh();
};
document.getElementById('cemeteryLogoutBtn').onclick = () => document.getElementById('logoutBtn').click();
document.getElementById('adminBack').onclick = async () => {
  document.getElementById('adminView').hidden = true;
  document.getElementById('gameView').hidden = false;
  await refresh();
};

async function openAdmin() {
  document.getElementById('gameView').hidden = true;
  document.getElementById('adminView').hidden = false;
  document.getElementById('adminCurrentUser').textContent = document.getElementById('currentUser').textContent;
  await loadAdmin();
}

function openRules() {
  closeSidebar();
  closeInventory();
  document.getElementById('gameView').hidden = true;
  document.getElementById('adminView').hidden = true;
  document.getElementById('cemeteryView').hidden = true;
  document.getElementById('rulesView').hidden = false;
  document.getElementById('rulesTitle').focus();
}

async function loadAdmin() {
  const list = document.getElementById('adminUsers');
  const adventures = document.getElementById('adminAdventures');
  list.textContent = 'Caricamento account...';
  adventures.textContent = 'Caricamento avventure...';
  document.getElementById('adminApiKeyStatus').textContent = 'Caricamento stato chiave API...';
  setDatabaseActivity(true);
  try {
    const result = await api('/api/admin');
    list.replaceChildren();
    let rows = document.createDocumentFragment();
    for (const [index, username] of result.users.entries()) {
      const row = document.createElement('div');
      row.className = 'admin-user-row';
      const name = document.createElement('strong');
      name.textContent = username;
      const password = document.createElement('input');
      password.type = 'password';
      password.minLength = 10;
      password.placeholder = 'Nuova password';
      password.autocomplete = 'new-password';
      const update = document.createElement('button');
      update.type = 'button';
      update.textContent = 'Aggiorna';
      update.onclick = async () => {
        try {
          await api('/api/admin/users', {operation:'update', username, password:password.value});
          password.value = '';
          document.getElementById('adminUserMessage').textContent = `Password aggiornata per ${username}.`;
          await loadAdmin();
        } catch(e) { document.getElementById('adminUserMessage').textContent = e.message; }
      };
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'danger';
      remove.textContent = 'Elimina';
      remove.onclick = async () => {
        if (!confirm(`Eliminare l'account ${username}?`)) return;
        try {
          await api('/api/admin/users', {operation:'delete', username});
          await loadAdmin();
        } catch(e) { document.getElementById('adminUserMessage').textContent = e.message; }
      };
      row.append(name, password, update, remove);
      rows.append(row);
      if ((index + 1) % 40 === 0) {
        list.append(rows);
        rows = document.createDocumentFragment();
        await new Promise(resolve => setTimeout(resolve, 0));
      }
    }
    list.append(rows);
    adventures.replaceChildren();
    if (!result.adventures.length) adventures.textContent = 'Nessuna avventura presente.';
    for (const adventure of result.adventures) {
      const row = document.createElement('div');
      row.className = 'admin-user-row';
      const details = document.createElement('div');
      const title = document.createElement('strong');
      title.textContent = adventure.titolo;
      const date = document.createElement('div');
      date.className = 'muted';
      date.textContent = adventure.ultimo_messaggio
        ? `Ultimo messaggio: ${adventure.ultimo_messaggio}` : 'Nessun messaggio registrato';
      details.append(title, date);
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'danger';
      remove.textContent = 'Elimina';
      remove.setAttribute('aria-label', `Elimina avventura ${adventure.titolo}`);
      remove.onclick = async () => {
        if (!confirm(`Eliminare definitivamente l'avventura "${adventure.titolo}" e la sua cronaca?`)) return;
        remove.disabled = true;
        try {
          await api('/api/admin/delete-adventure', {adventure_id:adventure.id});
          document.getElementById('cleanupAdventuresMessage').textContent = `Avventura "${adventure.titolo}" eliminata.`;
          await loadAdmin();
        } catch(e) {
          document.getElementById('cleanupAdventuresMessage').textContent = e.message;
          remove.disabled = false;
        }
      };
      row.append(details, remove);
      adventures.append(row);
    }
    const key = result.api_key;
    document.getElementById('adminApiKeyStatus').textContent = key.configured
      ? `Configurata (${key.source}): ${key.masked}` : 'Nessuna chiave Gemini configurata.';
  } catch(e) {
    list.replaceChildren();
    adventures.textContent = `Impossibile caricare le avventure: ${e.message}`;
    document.getElementById('adminApiKeyMessage').textContent = e.message;
  } finally {
    setDatabaseActivity(false);
  }
}

document.getElementById('adminUserForm').onsubmit = async event => {
  event.preventDefault();
  const message = document.getElementById('adminUserMessage');
  try {
    const result = await api('/api/admin/users', {
      operation:'create',
      username:document.getElementById('newUsername').value,
      password:document.getElementById('newUserPassword').value
    });
    document.getElementById('newUsername').value = '';
    document.getElementById('newUserPassword').value = '';
    message.textContent = 'Utente creato.';
    await loadAdmin();
  } catch(e) { message.textContent = e.message; }
};

document.getElementById('saveApiKey').onclick = async () => {
  const message = document.getElementById('adminApiKeyMessage');
  try {
    const result = await api('/api/admin/api-key', {api_key:document.getElementById('adminApiKey').value});
    document.getElementById('adminApiKey').value = '';
    message.textContent = 'Chiave API salvata.';
    const key = result.api_key;
    document.getElementById('adminApiKeyStatus').textContent = `Configurata (${key.source}): ${key.masked}`;
  } catch(e) { message.textContent = e.message; }
};

document.getElementById('cleanupAdventuresBtn').onclick = async () => {
  if (!confirm('Eliminare tutte le avventure, incluse quelle iniziali e senza proprietario? Questa operazione non si può annullare.')) return;
  const button = document.getElementById('cleanupAdventuresBtn');
  const message = document.getElementById('cleanupAdventuresMessage');
  button.disabled = true;
  try {
    const result = await api('/api/admin/cleanup-adventures', {});
    message.textContent = `Eliminate ${result.deleted} avventure.`;
    await loadAdmin();
  } catch(e) { message.textContent = e.message; }
  finally { button.disabled = false; }
};

document.getElementById('clearApiKey').onclick = async () => {
  if (!confirm('Rimuovere la chiave API salvata sul server?')) return;
  const message = document.getElementById('adminApiKeyMessage');
  try {
    const result = await api('/api/admin/api-key', {api_key:''});
    message.textContent = 'Chiave salvata rimossa; se presente verrà usata GEMINI_API_KEY.';
    const key = result.api_key;
    document.getElementById('adminApiKeyStatus').textContent = key.configured
      ? `Configurata (${key.source}): ${key.masked}` : 'Nessuna chiave Gemini configurata.';
  } catch(e) { message.textContent = e.message; }
};

function escapeHtml(value) {
  const div = document.createElement('div');
  div.textContent = value;
  return div.innerHTML;
}

function renderCemetery() {
  const cemeteryList = document.getElementById('cemeteryList');
  if (!state?.cemetery?.length) {
    cemeteryList.className = 'cemetery-empty';
    cemeteryList.textContent = 'Il cimitero è vuoto.';
    return;
  }
  cemeteryList.className = 'cemetery-grid';
  const owned = new Set((state.owned_characters || []).map(character => character.nome.toLocaleLowerCase()));
  cemeteryList.innerHTML = state.cemetery.map(character =>
    `<article class="cemetery-card"><h3>${escapeHtml(character.nome)}</h3><div>${escapeHtml(character.classe)}${character.razza ? ` | ${escapeHtml(character.razza)}` : ''}</div><div>Livello ${character.livello} | PF ${character.pf_attuali}/${character.pf_max}</div><div>Caduto nell'avventura: ${escapeHtml(character.avventura_morte || 'Avventura non registrata')}</div><div class="muted">Personaggio non più giocabile</div>${owned.has(character.nome.toLocaleLowerCase()) ? `<button class="character-delete danger" type="button" data-character="${escapeHtml(character.nome)}" style="margin-top:10px">Elimina personaggio</button>` : ''}</article>`
  ).join('');
  cemeteryList.querySelectorAll('.character-delete').forEach(button => {
    button.onclick = () => deleteCharacter(button.dataset.character);
  });
}

async function deleteCharacter(name) {
  if (!confirm(`Eliminare definitivamente il personaggio "${name}"?`)) return;
  const cemeteryVisible = !document.getElementById('cemeteryView').hidden;
  try {
    await api('/api/character/delete', {character:name});
    await refresh(true);
    if (!cemeteryVisible) document.getElementById('output').textContent = `Personaggio ${name} eliminato.`;
  } catch(e) { alert(e.message); }
}

function requestsDiceRoll(text) {
  return /\b(?:tira(?:te)?|lancia(?:te)?|effettua(?:te)?|esegui(?:te)?|fai|fate)\b.{0,100}\b(?:dado|dadi|tiro|tiri)\b|\b(?:tira(?:te)?|lancia(?:te)?|effettua(?:te)?|esegui(?:te)?|fai|fate)\b.{0,100}(?:\d*d\d+)\b|\b(?:dado|dadi)\b.{0,60}\b(?:tira|lancia|effettua|esegui|fai|fate)\b/i.test(text);
}

function estimateStoryLines(text, container) {
  const canvas = estimateStoryLines.canvas || (estimateStoryLines.canvas = document.createElement('canvas'));
  const context = canvas.getContext('2d');
  if (!context) return Math.max(1, String(text).split(/\r?\n/).length);
  context.font = getComputedStyle(container).font;
  const messageWidth = Math.max(1, Math.min(900, container.clientWidth - 48) - 38);
  let lines = 0;
  for (const paragraph of String(text).split(/\r?\n/)) {
    if (!paragraph) { lines++; continue; }
    let line = '';
    for (const word of paragraph.split(/\s+/)) {
      const candidate = line ? `${line} ${word}` : word;
      if (line && context.measureText(candidate).width > messageWidth) {
        lines++;
        line = word;
      } else {
        line = candidate;
      }
    }
    lines++;
  }
  return Math.max(1, lines);
}

function wrapStoryText(text, container) {
  const canvas = estimateStoryLines.canvas || (estimateStoryLines.canvas = document.createElement('canvas'));
  const context = canvas.getContext('2d');
  if (!context) return String(text);
  context.font = getComputedStyle(container).font;
  const messageWidth = Math.max(1, Math.min(900, container.clientWidth - 48) - 38);
  const wrappedParagraphs = String(text).split(/\r?\n/).map(paragraph => {
    if (!paragraph) return '';
    const lines = [];
    let line = '';
    for (const word of paragraph.split(/\s+/)) {
      const candidate = line ? `${line} ${word}` : word;
      if (line && context.measureText(candidate).width > messageWidth) {
        lines.push(line);
        line = word;
      } else {
        line = candidate;
      }
      while (context.measureText(line).width > messageWidth) {
        let splitAt = line.length - 1;
        while (splitAt > 1 && context.measureText(line.slice(0, splitAt)).width > messageWidth) splitAt--;
        lines.push(line.slice(0, splitAt));
        line = line.slice(splitAt);
      }
    }
    if (line) lines.push(line);
    return lines.join('\n');
  });
  return wrappedParagraphs.join('\n');
}

function paginateStory(story, container) {
  const pages = [];
  let page = [];
  let pageLines = 0;
  for (const message of story) {
    const messageLines = estimateStoryLines(message.text, container);
    const diceRequested = message.role === 'model' && requestsDiceRoll(message.text);
    const fragments = messageLines > STORY_PAGE_LINE_LIMIT
      ? wrapStoryText(message.text, container).split('\n').reduce((chunks, line) => {
          if (!chunks.length || chunks[chunks.length - 1].length >= STORY_PAGE_LINE_LIMIT) chunks.push([]);
          chunks[chunks.length - 1].push(line);
          return chunks;
        }, []).map((lines, index, chunks) => ({
          ...message,
          text:lines.join('\n'),
          diceRequested,
          isFinalFragment:index === chunks.length - 1,
        }))
      : [{...message, diceRequested, isFinalFragment:true}];
    for (const fragment of fragments) {
      const fragmentLines = estimateStoryLines(fragment.text, container);
      if (page.length && pageLines + fragmentLines > STORY_PAGE_LINE_LIMIT) {
        pages.push(page);
        page = [];
        pageLines = 0;
      }
      page.push(fragment);
      pageLines += fragmentLines;
    }
  }
  if (page.length) pages.push(page);
  return pages.length ? pages : [[]];
}

async function refresh(force = false) {
  if (refreshing || (!force && document.getElementById('gameView').hidden)) return;
  refreshing = true;
  try {
    state = await api('/api/state');
    document.getElementById('status').textContent =
      `${state.my_characters.length} personaggi | ${state.adventures.length} sessioni | ${state.key_set ? 'Gemini configurato' : 'Chiave mancante'}`;

  const list = document.getElementById('adventureList');
  list.innerHTML = '';
  if (!state.adventures.length) {
    list.textContent = 'Nessuna avventura con creatore online.';
    list.className = 'muted';
  } else {
    list.className = '';
  }
  state.adventures.forEach(a => {
    const wrap = document.createElement('div');
    wrap.className = 'adv-wrap';
    const b = document.createElement('button');
    b.className = 'adv' + (a.id === activeId ? ' active' : '');
    b.textContent = a.titolo;
    b.title = a.joined ? `Partecipanti: ${a.members.join(', ') || 'nessuno'}` : 'Sessione attiva: seleziona per unirti';
    b.onclick = () => a.joined ? selectAdventure(a.id) : openJoinDialog(a);
    wrap.appendChild(b);
    if (!a.joined) {
      const join = document.createElement('button');
      join.className = 'adv-delete';
      join.textContent = '+';
      join.title = 'Unisciti alla sessione';
      join.disabled = !state.my_characters.length;
      join.onclick = () => openJoinDialog(a);
      wrap.appendChild(join);
    } else if (a.can_delete) {
      const del = document.createElement('button');
      del.className = 'adv-delete';
      del.textContent = '×';
      del.title = 'Elimina avventura';
      del.onclick = async () => {
        if (!confirm(`Eliminare "${a.titolo}"?`)) return;
        await api('/api/delete',{adventure_id:a.id});
        if (activeId === a.id) activeId = null;
        await refresh();
      };
      wrap.appendChild(del);
    }
    list.appendChild(wrap);
  });
  renderAdventureList();

  const chars = document.getElementById('characterList');
  chars.innerHTML = state.my_characters.length ? state.my_characters.map(c =>
    `<div class="hero"><div class="party-hero-head"><strong>${escapeHtml(c.nome)}</strong><button class="character-delete danger" type="button" data-character="${escapeHtml(c.nome)}" aria-label="Elimina ${escapeHtml(c.nome)}" title="Elimina personaggio">×</button></div><span class="muted">Classe: ${escapeHtml(c.classe)} | Razza: ${escapeHtml(c.razza || 'Umano')} | Liv. ${c.livello} | PF ${c.pf_attuali}/${c.pf_max}</span></div>`
  ).join('') : '<div class="muted">Crea un personaggio per partecipare.</div>';
  chars.querySelectorAll('.character-delete').forEach(button => {
    button.onclick = () => deleteCharacter(button.dataset.character);
  });

  const classSelect = document.getElementById('charClass');
  const previousClass = classSelect.value;
  const raceSelect = document.getElementById('charRace');
  const selectedRace = raceSelect.value || 'Umano';
  raceSelect.innerHTML = state.races.map(race =>
    `<option value="${escapeHtml(race)}">${escapeHtml(race)}</option>`
  ).join('');
  if (state.races.includes(selectedRace)) raceSelect.value = selectedRace;
  const updateClassOptions = () => {
    const selectedClass = classSelect.value || previousClass;
    const matchingClasses = state.classes.filter(c => c.razza === raceSelect.value);
    classSelect.innerHTML = matchingClasses.map(c =>
      `<option value="${c.key}">${escapeHtml(c.nome)} (max Liv. ${c.livello_max})</option>`
    ).join('');
    if (matchingClasses.some(c => c.key === selectedClass)) classSelect.value = selectedClass;
  };
  updateClassOptions();
  raceSelect.onchange = updateClassOptions;
  const moduleSelect = document.getElementById('advModule');
  const selectedModule = moduleSelect.value;
  moduleSelect.innerHTML = '<option value="">Scenario predefinito</option>' +
    state.modules.map(m => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join('');
  if ([...moduleSelect.options].some(option => option.value === selectedModule)) moduleSelect.value = selectedModule;

  const additionalRulesOptions = document.getElementById('additionalRulesOptions');
  const selectedRules = new Set([...additionalRulesOptions.querySelectorAll('input:checked')].map(input => input.value));
  additionalRulesOptions.replaceChildren();
  state.additional_rules.forEach(rule => {
    const label = document.createElement('label');
    label.className = 'rules-option';
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.value = rule.id;
    checkbox.checked = selectedRules.has(rule.id);
    const text = document.createElement('span');
    const title = document.createElement('strong');
    title.textContent = rule.titolo;
    const description = document.createElement('span');
    description.textContent = rule.descrizione;
    const details = document.createElement('span');
    details.className = 'muted';
    details.textContent = `${rule.compatibilita} · ${rule.implementazione}`;
    text.append(title, description, details);
    label.append(checkbox, text);
    additionalRulesOptions.appendChild(label);
  });

  const partySelect = document.getElementById('advParty');
  const selectedParty = new Set([...partySelect.selectedOptions].map(option => option.value));
  partySelect.innerHTML = state.my_characters.map(c =>
    `<option value="${escapeHtml(c.nome)}">${escapeHtml(c.nome)} - Classe: ${escapeHtml(c.classe)} | Razza: ${escapeHtml(c.razza || 'Umano')} Liv. ${c.livello}</option>`
  ).join('');
  [...partySelect.options].forEach(option => { option.selected = selectedParty.has(option.value); });

  const joinCharacterSelect = document.getElementById('joinCharacter');
  const selectedJoinCharacter = joinCharacterSelect.value;
  joinCharacterSelect.innerHTML = state.my_characters.map(c =>
    `<option value="${escapeHtml(c.nome)}">${escapeHtml(c.nome)} - Classe: ${escapeHtml(c.classe)} | Razza: ${escapeHtml(c.razza || 'Umano')} Liv. ${c.livello}</option>`
  ).join('');
  if (state.my_characters.some(c => c.nome === selectedJoinCharacter)) joinCharacterSelect.value = selectedJoinCharacter;
  if (!state.adventures.some(a => a.id === activeId && a.joined)) {
    activeId = state.adventures.find(a => a.joined)?.id || null;
  }
  renderActive();
  renderCemetery();
  } finally {
    refreshing = false;
  }
}

function selectAdventure(id) {
  activeId = id;
  renderActive();
  renderAdventureList();
  closeSidebar();
}

let joiningAdventureId = null;
function openJoinDialog(adventure) {
  if (!state.my_characters.length) {
    alert('Crea prima un personaggio per unirti a una sessione.');
    return;
  }
  joiningAdventureId = adventure.id;
  document.getElementById('joinAdventureTitle').textContent = adventure.titolo;
  document.getElementById('joinDialog').showModal();
}

document.getElementById('joinSubmit').onclick = async event => {
  event.preventDefault();
  const button = document.getElementById('joinSubmit');
  button.disabled = true;
  try {
    await api('/api/join', {
      adventure_id:joiningAdventureId,
      character:document.getElementById('joinCharacter').value
    });
    document.getElementById('joinDialog').close();
    selectAdventure(joiningAdventureId);
    await refresh();
  } catch(e) {
    alert(e.message);
    try { await refresh(); } catch(refreshError) { reportPollingError(refreshError); }
  }
  finally { button.disabled = false; }
};

function renderAdventureList() {
  document.querySelectorAll('.adv').forEach((b,i) => {
    b.classList.toggle('active', state.adventures[i]?.id === activeId);
  });
}

function magicButton(character) {
  const className = character.classe?.trim().toLocaleLowerCase('it-IT');
  const icons = {
    mago: ['Grimorio', '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v17H6.5A2.5 2.5 0 0 0 4 22z"/><path d="M4 5.5v16M8 7h8M8 11h8"/>'],
    elfo: ['Grimorio', '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v17H6.5A2.5 2.5 0 0 0 4 22z"/><path d="M4 5.5v16M8 7h8M8 11h8"/>'],
    chierico: ['Preghiere', '<path d="M12 2v20M7 6h10M8 6c0 3 1.5 5 4 5s4-2 4-5M8 6c0 3-1.5 5-4 5M16 6c0 3 1.5 5 4 5M12 13c-3 0-5 2-5 5h10c0-3-2-5-5-5z"/>'],
    druido: ['Incantesimi del druido', '<path d="M20.5 3.5C12 3 5.5 5.5 4 11c-1 3.5 1 6 4.5 6 5.5 0 9-6.5 12-13.5Z"/><path d="M3 21c3-5 7-8 13-11"/>'],
    paladino: ['Preghiere', '<path d="M12 2v20M7 6h10M8 6c0 3 1.5 5 4 5s4-2 4-5M8 6c0 3-1.5 5-4 5M16 6c0 3 1.5 5 4 5M12 13c-3 0-5 2-5 5h10c0-3-2-5-5-5z"/>']
  };
  const icon = icons[className];
  if (!icon) return '';
  const [label, path] = icon;
  const name = escapeHtml(character.nome);
  return `<button class="magic-button" type="button" title="${label} di ${name}" aria-label="Mostra ${label.toLowerCase()} di ${name}" data-magic-character="${name}"><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${path}</svg></button>`;
}

function renderActive(allowAutoScroll = true) {
  const adv = state?.adventures.find(a => a.id === activeId && a.joined);
  const messages = document.getElementById('messages');
  const party = document.getElementById('party');
  const title = document.getElementById('partyAdventureTitle');
  document.getElementById('diaryBtn').disabled = !adv;
  document.getElementById('editPartyBtn').hidden = !adv?.can_delete;
  if (!adv) {
    title.textContent = 'Nessuna avventura selezionata';
    const placeholder = '<div class="message">Seleziona una sessione a cui partecipi o unisciti a una sessione disponibile.</div>';
    if (messages.innerHTML !== placeholder) messages.innerHTML = placeholder;
    renderedAdventureId = null;
    renderedStorySnapshot = '';
    renderedStoryPageCount = 0;
    storyPageIndex = 0;
    document.getElementById('storyPagination').hidden = true;
    party.innerHTML = '';
    return;
  }
  title.textContent = `${adv.titolo} — ${adv.members.join(', ') || 'nessun partecipante'}`;
  const wasAtBottom = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 60;
  const adventureChanged = renderedAdventureId !== adv.id;
  const storySnapshot = JSON.stringify(adv.storia);
  const storyChanged = storySnapshot !== renderedStorySnapshot;
  const wasOnLatestPage = storyPageIndex >= renderedStoryPageCount - 1;
  const pages = paginateStory(adv.storia, messages);
  if (adventureChanged || (storyChanged && wasOnLatestPage)) storyPageIndex = pages.length - 1;
  storyPageIndex = Math.min(storyPageIndex, pages.length - 1);
  renderedStoryPageCount = pages.length;
  const currentPage = pages[storyPageIndex];
  const messageHtml = currentPage.map(m => {
    const isModel = m.role === 'model';
    const showDiceLink = isModel && m.isFinalFragment !== false && (m.diceRequested ?? requestsDiceRoll(m.text));
    const diceLink = showDiceLink
      ? '<a class="message-dice-link" href="https://dice-simulator.com/app/" target="_blank" rel="noopener noreferrer" title="Apri i dadi online in un popup" aria-label="Apri i dadi online in un popup"><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="m12 2 9 5v10l-9 5-9-5V7l9-5Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="m3.5 7.3 8.5 5 8.5-5M12 12.3V22" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><circle cx="8" cy="8" r="1" fill="currentColor"/><circle cx="16" cy="8" r="1" fill="currentColor"/><circle cx="12" cy="17" r="1" fill="currentColor"/></svg></a>'
      : '';
    return `<div class="message ${isModel ? 'model' : 'user'}">${escapeHtml(m.text)}${showDiceLink ? ` ${diceLink}` : ''}</div>`;
  }).join('');
  const pagination = document.getElementById('storyPagination');
  pagination.hidden = pages.length <= 1;
  document.getElementById('storyPageStatus').textContent = pages.length > 1
    ? `Pagina ${storyPageIndex + 1} di ${pages.length}` : '';
  document.getElementById('storyPrevious').disabled = storyPageIndex === 0;
  document.getElementById('storyNext').disabled = storyPageIndex >= pages.length - 1;
  if (adventureChanged || storyChanged || messages.innerHTML !== messageHtml) {
    messages.innerHTML = messageHtml;
    renderedAdventureId = adv.id;
    renderedStorySnapshot = storySnapshot;
    renderedStoryPageCount = pages.length;
    messages.querySelectorAll('.message-dice-link').forEach(link => {
      link.addEventListener('click', event => {
        const popup = window.open(link.href, 'dndDicePopup', 'popup=yes,width=1000,height=760,resizable=yes,scrollbars=yes');
        if (popup) {
          event.preventDefault();
          popup.focus();
        }
      });
    });
    if (allowAutoScroll && (adventureChanged || storyChanged && wasOnLatestPage || wasAtBottom)) {
      requestAnimationFrame(() => { messages.scrollTop = messages.scrollHeight; });
    }
  }
  party.innerHTML = adv.party.map(name => {
    const c = state.characters.find(x => x.nome.toLocaleLowerCase() === name.toLocaleLowerCase());
    if (!c) return `<div class="hero"><strong>${escapeHtml(name)}</strong><br><span class="muted">Scheda personaggio non trovata nel database.</span></div>`;
    const safeName = escapeHtml(c.nome);
    const ownerClass = c.owned_by_current_user ? '' : ' other-player';
    const actions = c.owned_by_current_user
      ? `<div class="hero-actions"><button class="inventory-button" type="button" title="Visualizza inventario" aria-label="Visualizza inventario di ${safeName}" data-character="${safeName}"><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M8.5 6V5a3.5 3.5 0 0 1 7 0v1M7 7h10a3 3 0 0 1 3 3v9H4v-9a3 3 0 0 1 3-3Z" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><path d="M8 12h8v4H8zM7 10v8M17 10v8" fill="none" stroke="#fff" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg></button>${magicButton(c)}</div>`
      : '';
    const levelButton = c.owned_by_current_user && c.livello_disponibile
      ? `<button class="level-up-button" type="button" data-character="${safeName}" title="Avanzamento di livello disponibile" aria-label="Avanza di livello ${safeName}">*</button>` : '';
    return `<div class="hero${ownerClass}"><div class="party-hero-head"><span><strong>${safeName}</strong>${levelButton}</span>${actions}</div>Classe: ${escapeHtml(c.classe)} | Razza: ${escapeHtml(c.razza || 'Umano')}<br>Liv. ${c.livello}<br>PF ${c.pf_attuali}/${c.pf_max} | CA ${c.ca}</div>`;
  }).join('');
  party.querySelectorAll('.level-up-button').forEach(button => {
    button.onclick = () => advanceCharacterLevel(button);
  });
  party.querySelectorAll('.inventory-button').forEach(button => {
    button.onclick = () => showInventory(button.dataset.character);
  });
  party.querySelectorAll('.magic-button').forEach(button => {
    button.onclick = () => showMagic(button.dataset.magicCharacter);
  });
}

const EDIT_CHARACTER_FIELDS = [
  ['livello', 'Livello', 'number'], ['allineamento', 'Allineamento', 'alignment'],
  ['forza', 'Forza', 'number'], ['intelligenza', 'Intelligenza', 'number'],
  ['saggezza', 'Saggezza', 'number'], ['destrezza', 'Destrezza', 'number'],
  ['costituzione', 'Costituzione', 'number'], ['carisma', 'Carisma', 'number'],
  ['pf_attuali', 'PF attuali', 'number'], ['pf_max', 'PF massimi', 'number'],
  ['ca', 'Classe armatura', 'number'], ['mo', 'Monete oro', 'number'], ['pe', 'Esperienza', 'number'],
  ['deceduto', 'Stato', 'death'], ['equip', 'Inventario (una voce per riga)', 'list'],
  ['incantesimi_appresi', 'Incantesimi o preghiere appresi (uno per riga)', 'list'],
  ['incantesimi_memorizzati', 'Incantesimi preparati (uno per riga)', 'list'],
  ['slot_usati', 'Slot usati (JSON, es. {"1": 1})', 'json']
];
let editPartyAdventureId = null;
let editPartyBaseline = null;
let editPartyLoadSequence = 0;

async function loadEditableCharacter() {
  const sequence = ++editPartyLoadSequence;
  const button = document.getElementById('editPartySave');
  const container = document.getElementById('editPartyFields');
  const error = document.getElementById('editPartyError');
  button.disabled = true;
  editPartyBaseline = null;
  container.replaceChildren();
  error.textContent = '';
  try {
    const result = await api('/api/adventure/character-edit', {
      operation:'load', adventure_id:editPartyAdventureId, character:document.getElementById('editPartyCharacter').value
    }, false);
    if (sequence !== editPartyLoadSequence || !document.getElementById('editPartyDialog').open) return;
    editPartyBaseline = result.values;
    EDIT_CHARACTER_FIELDS.forEach(([field, title, type]) => {
      const label = document.createElement('label');
      label.htmlFor = `edit-field-${field}`;
      label.textContent = title;
      const input = document.createElement(type === 'list' || type === 'json' ? 'textarea' : type === 'death' || type === 'alignment' ? 'select' : 'input');
      input.id = label.htmlFor;
      if (type === 'number') { input.type = 'number'; input.step = '1'; input.required = true; }
      if (type === 'death' || type === 'alignment') {
        const options = type === 'death' ? [['false', 'Non deceduto'], ['true', 'Deceduto']] : ['Legale', 'Neutrale', 'Caotico'].map(value => [value, value]);
        options.forEach(([value, text]) => input.add(new Option(text, value)));
      }
      input.value = type === 'list' ? result.values[field].join('\n') : type === 'json' ? JSON.stringify(result.values[field]) : String(result.values[field]);
      container.append(label, input);
    });
    button.disabled = false;
  } catch(e) { if (sequence === editPartyLoadSequence) error.textContent = e.message; }
}

document.getElementById('editPartyBtn').onclick = () => {
  const adventure = state?.adventures.find(item => item.id === activeId && item.joined && item.can_delete);
  if (!adventure) return;
  editPartyAdventureId = adventure.id;
  const select = document.getElementById('editPartyCharacter');
  select.replaceChildren(...adventure.party.map(name => new Option(name, name)));
  closeSidebar();
  document.getElementById('editPartyDialog').showModal();
  loadEditableCharacter();
};
document.getElementById('editPartyCharacter').onchange = loadEditableCharacter;
document.getElementById('editPartyCancel').onclick = () => document.getElementById('editPartyDialog').close();
document.getElementById('editPartyDialog').addEventListener('close', () => { editPartyLoadSequence++; editPartyBaseline = null; });
document.getElementById('editPartyForm').onsubmit = async event => {
  event.preventDefault();
  if (!editPartyBaseline) return;
  const button = document.getElementById('editPartySave');
  const error = document.getElementById('editPartyError');
  try {
    const changes = {};
    for (const [field, , type] of EDIT_CHARACTER_FIELDS) {
      const raw = document.getElementById(`edit-field-${field}`).value;
      let value;
      if (type === 'number') {
        if (!/^-?\d+$/.test(raw) || !Number.isSafeInteger(Number(raw))) throw new Error(`Inserisci un intero valido per ${field}.`);
        value = Number(raw);
      } else if (type === 'death') value = raw === 'true';
      else if (type === 'list') value = raw.split('\n').map(item => item.trim()).filter(Boolean);
      else if (type === 'json') {
        try { value = JSON.parse(raw); } catch { throw new Error('Il JSON degli slot usati non è valido.'); }
      } else value = raw;
      if (JSON.stringify(value) !== JSON.stringify(editPartyBaseline[field])) changes[field] = value;
    }
    if (!Object.keys(changes).length) throw new Error('Nessuna modifica da salvare.');
    button.disabled = true;
    document.getElementById('editPartyCharacter').disabled = true;
    await api('/api/adventure/character-edit', {
      operation:'save', adventure_id:editPartyAdventureId, character:document.getElementById('editPartyCharacter').value,
      baseline:editPartyBaseline, changes
    });
    document.getElementById('editPartyDialog').close();
    await refresh(true);
    document.getElementById('output').textContent = 'Correzioni salvate.';
  } catch(e) { error.textContent = e.message; }
  finally {
    document.getElementById('editPartyCharacter').disabled = false;
    if (editPartyBaseline) button.disabled = false;
  }
};

document.getElementById('storyPrevious').onclick = () => {
  if (storyPageIndex > 0) {
    storyPageIndex--;
    renderActive(false);
    document.getElementById('messages').scrollTop = 0;
  }
};
document.getElementById('storyNext').onclick = () => {
  const adventure = state?.adventures.find(item => item.id === activeId && item.joined);
  if (adventure) {
    const pages = paginateStory(adventure.storia, document.getElementById('messages'));
    if (storyPageIndex < pages.length - 1) {
      storyPageIndex++;
      renderActive(false);
      document.getElementById('messages').scrollTop = 0;
    }
  }
};

async function advanceCharacterLevel(button) {
  const name = button.dataset.character;
  const adventureId = activeId;
  button.disabled = true;
  try {
    const result = await api('/api/action', {adventure_id:adventureId, action:`${name}: /livello`});
    await refresh();
    openDrawer(`Avanzamento - ${name}`, result.output || 'Nessun avanzamento disponibile.');
  } catch(e) {
    document.getElementById('output').textContent = e.message;
    button.disabled = false;
  }
}

async function showCharacterDrawer(name, title, command, loading, emptyMessage) {
  openDrawer(title, loading, name, command);
  const requestId = drawerRequestId;
  try {
    const result = await api('/api/action', {
      adventure_id:activeId,
      action:`${command} ${name}`
    });
    if (requestId === drawerRequestId) document.getElementById('inventoryContent').textContent = result.output || emptyMessage;
  } catch(e) {
    if (requestId === drawerRequestId) document.getElementById('inventoryContent').textContent = e.message;
  }
}

async function showMagic(name) {
  if (document.body.classList.contains('inventory-open') && activeInventoryName === name && activeDrawerCommand === '/magia') {
    closeInventory();
    return;
  }
  await showCharacterDrawer(name, `Incantesimi - ${name}`, '/magia', 'Caricamento incantesimi...', 'Nessun incantesimo disponibile.');
}

async function showInventory(name) {
  if (document.body.classList.contains('inventory-open') && activeInventoryName === name && activeDrawerCommand === '/inventario') {
    closeInventory();
    return;
  }
  await showCharacterDrawer(name, `Inventario - ${name}`, '/inventario', 'Caricamento inventario...', 'Inventario vuoto.');
}

async function openDiary() {
  const adventure = state?.adventures.find(item => item.id === activeId && item.joined);
  if (!adventure) return;
  closeSidebar();
  closeInventory();
  activeDiaryAdventureId = adventure.id;
  document.getElementById('diaryTitle').textContent = `Diario — ${adventure.titolo}`;
  document.getElementById('diaryAdventureTitle').textContent = 'Annotazioni condivise con il gruppo.';
  document.getElementById('diaryNoteInput').value = '';
  document.getElementById('diaryMessage').textContent = '';
  document.getElementById('diaryDialog').showModal();
  await loadDiaryNotes(adventure.id);
}

async function loadDiaryNotes(adventureId) {
  const list = document.getElementById('diaryNotes');
  list.textContent = 'Caricamento annotazioni...';
  try {
    const result = await api('/api/diary', {operation:'list', adventure_id:adventureId});
    if (activeDiaryAdventureId !== adventureId) return;
    renderDiaryNotes(result.notes, adventureId);
  } catch(e) {
    if (activeDiaryAdventureId === adventureId) {
      list.replaceChildren();
      document.getElementById('diaryMessage').textContent = e.message;
    }
  }
}

function renderDiaryNotes(notes, adventureId) {
  const list = document.getElementById('diaryNotes');
  list.replaceChildren();
  if (!notes.length) {
    const empty = document.createElement('li');
    empty.className = 'muted';
    empty.textContent = 'Nessuna annotazione salvata.';
    list.appendChild(empty);
    return;
  }
  notes.forEach(note => {
    const item = document.createElement('li');
    item.className = 'diary-note';
    const content = document.createElement('div');
    content.className = 'diary-note-content';
    const timestamp = document.createElement('time');
    timestamp.className = 'diary-note-time';
    timestamp.textContent = note.timestamp;
    const text = document.createElement('div');
    text.textContent = note.testo;
    content.append(timestamp, text);
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'danger diary-note-delete';
    remove.textContent = 'Elimina';
    remove.setAttribute('aria-label', 'Elimina annotazione');
    remove.onclick = async () => {
      if (!confirm('Eliminare questa annotazione dal diario?')) return;
      remove.disabled = true;
      try {
        const result = await api('/api/diary', {
          operation:'delete',
          adventure_id:adventureId,
          note_id:note.id
        });
        if (activeDiaryAdventureId !== adventureId) return;
        renderDiaryNotes(result.notes, adventureId);
        document.getElementById('diaryMessage').textContent = 'Annotazione eliminata.';
      } catch(e) {
        document.getElementById('diaryMessage').textContent = e.message;
        remove.disabled = false;
      }
    };
    item.append(content, remove);
    list.appendChild(item);
  });
}

async function saveDiaryNote() {
  const adventureId = activeDiaryAdventureId;
  const input = document.getElementById('diaryNoteInput');
  const button = document.getElementById('diarySave');
  const message = document.getElementById('diaryMessage');
  const text = input.value.trim();
  if (!adventureId || !text) {
    message.textContent = 'Scrivi il testo dell’annotazione.';
    return;
  }
  button.disabled = true;
  message.textContent = '';
  try {
    const result = await api('/api/diary', {operation:'add', adventure_id:adventureId, text});
    if (activeDiaryAdventureId !== adventureId) return;
    input.value = '';
    renderDiaryNotes(result.notes, adventureId);
    message.textContent = 'Annotazione salvata.';
  } catch(e) {
    message.textContent = e.message;
  } finally {
    button.disabled = false;
  }
}

document.getElementById('newCharBtn').onclick = () => document.getElementById('characterDialog').showModal();
document.getElementById('createChar').onclick = async (event) => {
  event.preventDefault();
  const dialog = document.getElementById('characterDialog');
  try {
    await api('/api/character',{
      nome:document.getElementById('charName').value,
      classe:document.getElementById('charClass').value,
      razza:document.getElementById('charRace').value,
      allineamento:document.getElementById('charAlignment').value,
      livello:parseInt(document.getElementById('charLevel').value || '1')
    });
    dialog.close();
    document.getElementById('charName').value = '';
    await refresh();
  } catch(e) { alert(e.message); }
};

document.getElementById('newBtn').onclick = () => {
  if (!state.my_characters.length) { alert('Crea prima almeno un personaggio.'); return; }
  document.querySelectorAll('#additionalRulesOptions input').forEach(input => { input.checked = false; });
  document.getElementById('adventureDialog').showModal();
};
document.getElementById('createAdv').onclick = async (event) => {
  event.preventDefault();
  const select = document.getElementById('advParty');
  const party = [...select.selectedOptions].map(o => o.value);
  if (!party.length) { alert('Seleziona almeno un personaggio.'); return; }
  const send = document.getElementById('sendBtn');
  send.disabled = true;
  try {
    const result = await api('/api/adventure',{
      titolo:document.getElementById('advTitle').value,
      party,
      modulo:document.getElementById('advModule').value,
      modalita:document.getElementById('advMode').value,
      regole_aggiuntive:[...document.querySelectorAll('#additionalRulesOptions input:checked')].map(input => input.value)
    });
    activeId = result.adventure.id;
    document.getElementById('adventureDialog').close();
    await refresh();
  } catch(e) { alert(e.message); }
  finally { send.disabled = false; }
};

document.getElementById('sendBtn').onclick = sendAction;
document.getElementById('action').onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendAction(); }
};
function isExportCommand(action) {
  const command = action.trim().toLowerCase().replace(/\s+/g, ' ');
  return command === '/help pdf' || command === '/comandi pdf' || command.startsWith('/esporta') ||
    command === '/scheda pdf' || command === '/schedapdf' || command.startsWith('/mappa pdf') ||
    command.startsWith('/mappapdf') || command === '/export mappa' || command.startsWith('/export ') ||
    command === '/salva_cronaca';
}

async function downloadExport(command) {
  const response = await fetch('/api/export', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({adventure_id:activeId, command})
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new Error(result.error || `Errore HTTP ${response.status}`);
  }
  const blob = await response.blob();
  const disposition = response.headers.get('Content-Disposition') || '';
  const encodedName = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  const filename = encodedName ? decodeURIComponent(encodedName) : 'esportazione';
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return filename;
}

async function sendAction() {
  if (!activeId) { alert('Seleziona un\'avventura.'); return; }
  const actionInput = document.getElementById('action');
  const action = actionInput.value.trim();
  if (!action) return;
  const send = document.getElementById('sendBtn');
  send.disabled = true;
  document.getElementById('output').textContent = isExportCommand(action) ? 'Preparazione del download...' : 'Il Dungeon Master sta valutando...';
  try {
    if (isExportCommand(action)) {
      const filename = await downloadExport(action);
      actionInput.value = '';
      document.getElementById('output').textContent = '';
      openDrawer('Esportazione', `Download avviato: ${filename}`);
      return;
    }
    const result = await api('/api/action',{adventure_id:activeId,action});
    actionInput.value = '';
    document.getElementById('output').textContent = '';
    await refresh();
    if (result.slash === true && typeof result.output === 'string') {
      const command = action.trim().split(/\s+/, 1)[0];
      openDrawer(`Risultato ${command}`, result.output || 'Nessun contenuto da mostrare.');
    } else if (typeof result.rule_result === 'string') {
      openDrawer('Esito deterministico /regola', result.rule_result);
    }
  } catch(e) {
    document.getElementById('output').textContent = e.message;
  } finally {
    send.disabled = false;
  }
}

async function initialize() {
  try {
    const session = await api('/api/session');
    if (session.authenticated) await showGame(session.user);
    else showLogin();
  } catch(e) { showLogin(e.message); }
}

function reportPollingError(error) {
  if (error.message === 'Accedi per continuare.') showLogin('La sessione è scaduta. Accedi di nuovo.');
  else {
    console.error('Aggiornamento della sessione non riuscito:', error);
    document.getElementById('status').textContent = error.message;
  }
}

initialize();
window.setInterval(async () => {
  try { await refresh(); }
  catch(e) { reportPollingError(e); }
}, 2500);
window.setInterval(async () => {
  try { await updatePresence(); }
  catch(e) { reportPollingError(e); }
}, 10000);
document.addEventListener('visibilitychange', async () => {
  if (!document.hidden && authenticated) {
    try { await updatePresence(); await refresh(); }
    catch(e) { reportPollingError(e); }
  }
});
</script>
</body>
</html>
"""


def main():
    global PORT, WEB_USERNAME, WEB_PASSWORD
    if len(sys.argv) > 1 and not sys.argv[1].startswith("--"):
        game.API_KEY_ATTIVA = sys.argv[1].strip()
    else:
        game.API_KEY_ATTIVA = api_key_active()

    if bool(WEB_USERNAME) != bool(WEB_PASSWORD):
        raise RuntimeError("WEB_USERNAME e DnD_USER_PASSWORD devono essere impostate entrambe.")
    if not WEB_USERNAME:
        if IS_RENDER:
            raise RuntimeError("Configura WEB_USERNAME e DnD_USER_PASSWORD nelle variabili d'ambiente Render.")
        WEB_USERNAME = input("Nome utente amministratore: ").strip()
        WEB_PASSWORD = getpass.getpass("Password amministratore: ")
    AUTH_STORE.configure_admin(WEB_USERNAME, WEB_PASSWORD)

    server = ThreadingHTTPServer((HOST, PORT), WebHandler)
    url = f"http://{HOST}:{PORT}"
    print(f"Avventure Fantasy web: {url}")
    print("Premi Ctrl+C per fermare il server.")
    if not IS_RENDER:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        DB.chiudi()


if __name__ == "__main__":
    main()
