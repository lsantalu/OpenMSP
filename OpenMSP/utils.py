# pyright: reportAttributeAccessIssue=false
# (Django 6 non pubblica py.typed: per pyright .objects e ._meta non esistono)
import csv
import datetime
import io
import json
import re
from datetime import date
from typing import Any

import openpyxl
import pytz
from django.db import connection
from django.utils.safestring import mark_safe

from impostazioni.models import Logs, ServiziParametri

_LOGS_COLUMNS = None


TABELLA_LOGS = "logs"   # db_table del modello Logs, letterale: niente SQL costruito a runtime


def _get_logs_columns():
    """Colonne realmente presenti in logs (lo schema puo' divergere dal modello)."""
    global _LOGS_COLUMNS
    if _LOGS_COLUMNS is None:
        with connection.cursor() as cursor:
            _LOGS_COLUMNS = {
                col.name for col in connection.introspection.get_table_description(
                    cursor, TABELLA_LOGS
                )
            }
    return _LOGS_COLUMNS


# Le colonne del DB possono divergere dal modello (storia: tocken_id). Ogni variante ha la
# sua istruzione LETTERALE, cosi' nell'SQL non finisce nulla costruito a runtime.
AGGIORNA_LOG = {
    "purposeid":   "UPDATE logs SET purposeid = %s WHERE id = %s",
    "purpose_id":  "UPDATE logs SET purpose_id = %s WHERE id = %s",
    "resp_status": "UPDATE logs SET resp_status = %s WHERE id = %s",
    "respStatus":  'UPDATE logs SET "respStatus" = %s WHERE id = %s',
    "token_id":    "UPDATE logs SET token_id = %s WHERE id = %s",
    "tocken_id":   "UPDATE logs SET tocken_id = %s WHERE id = %s",
}
for _colonna in AGGIORNA_LOG:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", _colonna):
        raise RuntimeError(f"chiave non valida in AGGIORNA_LOG: {_colonna!r}")  # non assert: -O lo salterebbe

def cf_da_file(allegato):
    """Codici fiscali dalla colonna A di un CSV o di un XLSX; None se il formato non e' leggibile.
    Nessuna riga di intestazione viene saltata (come nelle pagine attuali): un CF inesistente
    lo rifiuta gia' verifica_cf."""
    nome = allegato.name.lower()
    if nome.endswith('.csv'):
        # delimitatore ';' perche' cosi' esportano Excel e LibreOffice: solo la colonna A, il
        # resto della riga va ignorato (un reader con il dialetto di default si prende la riga)
        letture = csv.reader(io.TextIOWrapper(allegato.file, encoding='utf-8-sig'), delimiter=';')
        return [riga[0].strip().upper() for riga in letture if riga and riga[0].strip()]
    if nome.endswith('.xlsx'):
        foglio = openpyxl.load_workbook(allegato).worksheets[0]
        return [str(riga[0]).strip().upper() for riga in foglio.iter_rows(values_only=True) if riga and riga[0]]
    return None


def converti_data(data: Any) -> Any:
    date_pattern = re.compile(r'^\d{4}-\d{2}-\d{2}$')
    if isinstance(data, dict):
        for key, value in data.items():
            data[key] = converti_data(value)
    elif isinstance(data, list):
        for i in range(len(data)):
            data[i] = converti_data(data[i])
    elif isinstance(data, str) and date_pattern.match(data):
        # Convertire la data nel formato DD-MM-YYYY
        date_obj = datetime.datetime.strptime(data, '%Y-%m-%d')
        return date_obj.strftime('%d-%m-%Y')
    return data

def normalizza_data(data_input):
    if isinstance(data_input, date):
        return data_input
    else:
        try:
            data_input = re.sub(r'[-.]', '/', data_input)
            parts = data_input.split('/')
            if len(parts[0]) == 4:
                anno, mese, giorno = map(int, parts)
            elif len(parts[0]) == 2 and len(data_input) == 10 :
                giorno, mese, anno = map(int, parts)
            elif len(data_input) == 8 :
                parts[2] = "20"+parts[2]
                giorno, mese, anno = map(int, parts)
            else:
                # nessun formato riconosciuto: meglio None che UnboundLocalError su date()
                return None
            parsed_date = date(anno, mese, giorno)
            return parsed_date
        except (ValueError, AttributeError, TypeError, IndexError):
            # qui cadono tutti gli input marcio: None, numeri, date spezzate, formato ignoto
            return None

def is_daylight_saving(date, timezone):
    tz = pytz.timezone(timezone)
    aware_date = tz.localize(datetime.datetime.combine(date, datetime.datetime.min.time()), is_dst=None)
    return aware_date.dst() != datetime.timedelta(0)

def _status_log(valore):
    """resp_status e' una IntegerField: qualche chiamante passa testo (es. res.text[:256]).

    Senza normalizzazione l'INSERT solleva ValueError e la richiesta finisce 500.
    """
    try:
        return int(valore)
    except (TypeError, ValueError):
        return None


def salva_log(utente, servizio, richiesta, purposeid=None, resp_status=None, token_id=None):
    resp_status = _status_log(resp_status)
    log = Logs(
        utente_id=utente,
        servizio=servizio,
        richiesta=richiesta,
        purposeid=purposeid,
        resp_status=resp_status,
        token_id=token_id,
    )
    log.save()

    # Aggiorna direttamente le colonne presenti nel DB per coprire
    # eventuali differenze di naming tra modello e schema reale.
    updates = {}
    columns = _get_logs_columns()

    if purposeid is not None:
        if "purposeid" in columns:
            updates["purposeid"] = str(purposeid)
        elif "purpose_id" in columns:
            updates["purpose_id"] = str(purposeid)

    if resp_status is not None:
        if "resp_status" in columns:
            updates["resp_status"] = resp_status
        elif "respStatus" in columns:
            updates["respStatus"] = resp_status

    if token_id is not None:
        if "token_id" in columns:
            updates["token_id"] = str(token_id)
        elif "tocken_id" in columns:
            updates["tocken_id"] = str(token_id)

    with connection.cursor() as cursor:
        for colonna, valore in updates.items():
            cursor.execute(AGGIORNA_LOG[colonna], [valore, log.pk])


def permessi_servizi(utente, tabella):
    """Doppio gate (invariante 1) per le pagine unificate: domicili digitali, ANPR, Istruzione.

    `tabella` e' un dict chiave -> {codice, flag, flag_massivo, label}. Ritorna
    (servizi, permessi, utente_abilitato):
      * `servizi` contiene SOLO gli eService attivi in servizi_parametri: se il servizio non e'
        attivo l'operatore non lo vede proprio;
      * `permessi[chiave][modalita']` e' il permesso dell'utente (attivo AND flag di
        utenti_parametri): falso = voce mostrata ma disabilitata;
      * le tre viste ri-validano il POST su `permessi`, quindi un form manomesso non ottiene un
        servizio spento o non abilitato.
    """
    attivi = {servizio.codice_servizio: servizio.attivo for servizio in ServiziParametri.objects.all()}
    # `attributi` e' una stringa gia' sicura: il template la inserisce nel tag senza {% if %} inline,
    # che i validatore HTML non tollera dentro un multiline. Il motivo nel title, cosi' l'operatore
    # capisce perche' la voce e' grigia senza dover aprire le impostazioni.
    SENZA_PERMESSO = mark_safe('disabled title="L\'utente non e abilitato a questa interrogazione"')
    servizi = []
    permessi = {}
    utente_abilitato = False
    for chiave, conf in tabella.items():
        attivo = bool(attivi.get(conf['codice'], False))
        singola = attivo and bool(utente) and bool(getattr(utente, conf['flag'], False))
        massiva = attivo and bool(utente) and bool(getattr(utente, conf['flag_massivo'], False))
        permessi[chiave] = {'singola': singola, 'massiva': massiva}
        if attivo:
            servizi.append({'chiave': chiave, 'label': conf['label'],
                            'singola': singola, 'massiva': massiva,
                            'attributi': '' if (singola or massiva) else SENZA_PERMESSO})
        utente_abilitato = utente_abilitato or singola or massiva
    return servizi, permessi, utente_abilitato


def svuota_none(oggetti):
    """None -> '' sui campi testo, perche' il filtro `| default:\'\'` non copre gli `if`.

    I parametri salvati prima della migrazione dei campi non-nullable arrivano come None
    e i template li mostrano come 'None' (issue #12).
    """
    da_pulire = [f.name for f in oggetti.model._meta.fields
                 if f.get_internal_type() in ("CharField", "TextField")]
    for o in oggetti:
        for nome in da_pulire:
            if getattr(o, nome, None) is None:
                setattr(o, nome, "")
    return oggetti


CAMPI_PARAMETRI_ESERVICE = ('kid', 'alg', 'typ', 'iss', 'sub', 'aud', 'purposeid', 'audience',
                            'baseurlauth', 'target', 'clientid', 'private_key', 'ver_eservice')

# I quattro campi renderizzati disabilitati (alg, typ, target, ver_eservice) non stanno qui: la
# pagina non puo' modificarli e un POST che non li porta deve tenere quello che c'e' gia' a terra.
OBBLIGATORI_PARAMETRI_ESERVICE = ('kid', 'iss', 'sub', 'aud', 'purposeid', 'audience',
                                  'baseurlauth', 'clientid', 'private_key')


def gate_parametri_eservice(righe):
    """[(url, attivo)] -> {numero_tab: attivo}.

    Il numero di tab si legge dall'url di servizi_parametri ('impostazioni_anpr/#tab3'), che e'
    la stessa mappa che il megamenu usa per puntare la pagina: non la posizione della riga nel
    gruppo, che si sposta da sola se qualcuno aggiunge o rinumera un e-service. Le righe senza
    '#tabN' non mappano: una tab non mappata e' un errore detto, non un permesso ereditato.
    """
    mappa = {}
    for url, attivo in righe:
        trovato = re.search(r'#tab(\d+)', url or '')
        if trovato:
            mappa[int(trovato.group(1))] = bool(attivo)
    return mappa


def valori_parametri_da_post(post, tab, obbligatori, correnti):
    """Puro: (valori da scrivere, campi obbligatori vuoti).

    Un campo obbligatorio vuoto e' un errore detto, non una riga di credenziali cancellata; un
    campo non obbligatorio vuoto tiene il valore gia' a terra (la chiave privata di ANNCSU e i
    campi disabilitati). I valori si salvano come arrivano: il textareas le manda con un a-capo
    iniziale e toglierlo vorrebbe dire riscrivere la chiave a ogni salvataggio.
    """
    valori, vuoti = {}, []
    for campo in CAMPI_PARAMETRI_ESERVICE:
        inviato = post.get(f'{campo}{tab}') or ''
        if inviato.strip():
            valori[campo] = inviato
        elif campo in obbligatori:
            vuoti.append(campo)
        else:
            valori[campo] = correnti.get(campo) or ''
    return (None, vuoti) if vuoti else (valori, [])


def salva_parametri_eservice(request, modello, gruppo_id, etichetta,
                             obbligatori=OBBLIGATORI_PARAMETRI_ESERVICE):
    """Una copia sola del gate e della validazione delle impostazioni a tab (ANPR, ANIS/ANIST,
    MIT, ANNCSU). Ritorna (tab, errori): il chiamante ci costruisce il message e il fragment.

    Sostituisce quattro copie identiche di ~35 righe che (a) decidevano il permesso dalla
    posizione della riga nel gruppo, (b) senza active_tab riscrivevano ogni riga della tabella,
    (c) accepttavano un POST vuoto cancellando kid/iss/private_key, (d) chiamavano salva_log
    anche quando non avevano scritto niente (l'audit recitava 'modifica parametri' a vuoto).
    """
    tab = _tab_in_vista(request)
    if tab is None:
        return None, ['nessuna tab indicata nel modulo: niente salvato']
    mappa = gate_parametri_eservice(
        ServiziParametri.objects.filter(gruppo_id=gruppo_id).values_list('url', 'attivo'))
    if tab not in mappa:
        return tab, [f'nessun servizio del gruppo {gruppo_id} punta alla tab {tab}: niente salvato']
    if not mappa[tab]:
        return tab, [f'e-service della tab {tab} spento: i parametri restano come sono']
    corrente = modello.objects.filter(id=tab).first()
    if corrente is None:
        return tab, [f'nessuna riga {tab} in {modello._meta.db_table}: niente salvato']
    correnti = {campo: getattr(corrente, campo) for campo in CAMPI_PARAMETRI_ESERVICE}
    valori, vuoti = valori_parametri_da_post(request.POST, tab, tuple(obbligatori), correnti)
    if valori is None:
        return tab, ['campi obbligatori vuoti: ' + ', '.join(vuoti) + ' (niente salvato)']
    for campo, valore in valori.items():
        setattr(corrente, campo, valore)
    corrente.save()
    salva_log(request.user, etichetta, 'modifica parametri')
    return tab, []


def _tab_in_vista(request):
    """Quale tab era visibile all'invio; None se il POST non la dice (si fallisce chiuso)."""
    crudo = (request.POST.get('active_tab') or '').replace('tab', '').strip()
    return int(crudo) if crudo.isdigit() else None


def normalizza_chiavi(d):
    """Chiavi XML utilizzabili come nomi di campo: `-` -> `_`, via `@` e `#`.

    Le risposte PDND passano da xmltodict, che mantiene i prefissi e gli attributi
    del XML (`@xmlns`, `#text`): senza normalizzazione ogni servizio si ritrova a
    fare lo stesso "replace" a valle. Ricorsiva su dict e liste di dict.
    """
    nuovo = {}
    for chiave, valore in d.items():
        if isinstance(valore, dict):
            valore = normalizza_chiavi(valore)
        elif isinstance(valore, list):
            valore = [normalizza_chiavi(v) if isinstance(v, dict) else v for v in valore]
        nuovo[chiave.replace("-", "_").replace("@", "").replace("#", "")] = valore
    return nuovo


def json_da_response(response) -> dict:
    """JSON di una risposta iPA/PDND: un 200 con corpo non JSON (manutenzione, proxy, HTML di
    errore) altrimenti esplode in un 500 nel mezzo di un'interrogazione massiva.

    Vive qui e non in views perche' views importa i moduli dei servizi: da un servizio
    sarebbe un import circolare. `UnicodeDecodeError` non va nel tuple: non e' importato
    e la sua classe di base (ValueError) lo cattura gia'.
    """
    try:
        return json.loads(response.content.decode('utf-8'))
    except ValueError:
        return {}
