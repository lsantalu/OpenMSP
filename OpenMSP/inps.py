import base64
import csv
import datetime
import io
import json
import re
import unicodedata
import urllib.parse
import zipfile
from contextlib import suppress
from decimal import Decimal, InvalidOperation

import openpyxl
import requests
import xmltodict
from django.http import HttpResponse
from django.shortcuts import render
from openpyxl import Workbook
from openpyxl.styles import PatternFill
from openpyxl.utils import get_column_letter

from impostazioni.models import (
    DatiEnte,
    InpsDurcParametri,
    InpsIseeParametri,
    UtentiParametri,
)

from . import agid
from .utils import converti_data, salva_log
from .verifica_cf import verifica_cf, verifica_cf_azienda

TIPO_PRESTAZIONE_DA_EROGARE = [
    ("A1.01", "Assegno per il nucleo familiare erogati dai comuni"),
    ("A1.02", "Assegno Maternità erogato dai Comuni"),
    ("A1.03", "Carta acquisti"),
    ("A1.04", "Contributi economici a integrazione del reddito Familiare"),
    ("A1.05", "Contributi economici per alloggio"),
    ("A1.06", "Buoni spesa o buoni pasto"),
    ("A1.07", "Contributi e integrazioni a rette per asili nido"),
    ("A1.08", "Contributi e integrazioni a rette per servizi integrativi o innovativi per la prima infanzia"),
    ("A1.09", "Contributi economici per i servizi scolastici"),
    ("A1.10", "Contributi economici per cure o prestazioni sociali a rilevanza sanitaria"),
    ("A1.11", "Assegnazioni economiche per il sostegno della domiciliarità e dell'autonomia personale"),
    ("A1.12", "Contributi e integrazioni a rette per accesso a centri Diurni"),
    ("A1.13", "Contributi e integrazioni a rette per accesso ai servizi semi-residenziali"),
    ("A1.14", "Contributi e integrazioni a rette per accesso a servizi Residenziali"),
    ("A1.15", "Contributi per servizi alla persona"),
    ("A1.16", "Contributi economici per servizio trasporto e mobilità"),
    ("A1.17", "Contributi economici erogati a titolo di prestito/prestiti d'onore"),
    ("A1.18", "Contributi economici per l'inserimento lavorativo"),
    ("A1.19", "Borse di studio"),
    ("A1.20", "Buono vacanze"),
    ("A2.01", "Mensa sociale"),
    ("A2.02", "Sostegno socio-educativo territoriale o domiciliare"),
    ("A2.03", "Prestazioni del diritto allo studio universitario"),
    ("A2.04", "Agevolazioni per tasse universitarie"),
    ("A2.05", "Agevolazioni per i servizi di pubblica utilità (telefono, luce, gas)"),
    ("A2.06", "Agevolazioni tributarie comunali (nettezza urbana, ecc.)"),
    ("A2.07", "Assistenza domiciliare socio-assistenziale"),
    ("A2.08", "A.D.I.- Assistenza domiciliare integrata con servizi Sanitari"),
    ("A2.09", "Supporto all'inserimento lavorativo"),
    ("A2.10", "Servizi integrativi per la prima infanzia"),
    ("A2.11", "Sostegno socio-educativo scolastico"),
    ("A2.12", "Mensa scolastica"),
    ("A3.01", "Strutture semiresidenziali"),
    ("A3.02", "Strutture residenziali"),
    ("A3.03", "Asilo Nido"),
    ("Z9.99", "Altro"),
]

TIPO_PRESTAZIONE_DA_EROGARE_MAP = dict(TIPO_PRESTAZIONE_DA_EROGARE)

def _get_node_by_suffix(data, suffix):
    if not isinstance(data, dict):
        return {}

    for key, value in data.items():
        if key == suffix or key.endswith(f":{suffix}"):
            return value
    return {}


def _ensure_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _humanize_key(key):
    key = key.lstrip('@').replace('_', ' ')
    output = []
    for index, char in enumerate(key):
        if index > 0 and char.isupper() and key[index - 1].islower():
            output.append(' ')
        output.append(char)
    return ''.join(output).strip()


def _format_euro(value):
    if value in (None, ""):
        return value

    try:
        amount = Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError):
        return value

    formatted = f"{amount:,.2f}"
    formatted = formatted.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"€ {formatted}"


def _format_date(value):
    if value in (None, ""):
        return value

    text = str(value).strip()
    for date_format in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            parsed = datetime.datetime.strptime(text, date_format)
            return parsed.strftime("%d/%m/%Y")
        except ValueError:
            continue
    return value


def _is_euro_field(label):
    normalized = label.lower().replace(" ", "")
    euro_tokens = (
        "isee",
        "ise",
        "isr",
        "isp",
        "reddito",
        "patrimonio",
        "detrazione",
        "somma",
        "valore",
        "saldo",
        "consistenzamedia",
    )
    return any(token in normalized for token in euro_tokens)


def _is_date_field(label):
    normalized = label.lower().replace(" ", "")
    date_tokens = (
        "data",
        "rilascio",
        "presentazione",
        "scadenza",
        "validita",
        "inizio",
        "fine",
        "controllo",
    )
    return any(token in normalized for token in date_tokens)


def _format_section_currency_fields(sections):
    for section in sections:
        for field in section.get("fields", []):
            if _is_euro_field(field.get("label", "")):
                field["value"] = _format_euro(field.get("value"))
            elif _is_date_field(field.get("label", "")):
                field["value"] = _format_date(field.get("value"))


def _collect_display_sections(node, title, sections):
    if isinstance(node, dict):
        fields = []
        child_nodes = []

        for key, value in node.items():
            if key.startswith('@'):
                fields.append({"label": _humanize_key(key), "value": value})
            elif isinstance(value, (dict, list)):
                child_nodes.append((key, value))
            else:
                fields.append({"label": _humanize_key(key), "value": value})

        if fields:
            sections.append({"title": title, "fields": fields})

        for key, value in child_nodes:
            child_title = _humanize_key(key)
            if isinstance(value, list):
                for index, item in enumerate(value, start=1):
                    _collect_display_sections(item, f"{child_title} {index}", sections)
            else:
                _collect_display_sections(value, child_title, sections)

    elif isinstance(node, list):
        for index, item in enumerate(node, start=1):
            _collect_display_sections(item, f"{title} {index}", sections)
    elif node not in (None, ""):
        sections.append({"title": title, "fields": [{"label": title, "value": node}]})


def _extract_first_indicator(ordinario):
    indicator_map = [
        ("ISEEOrdinario", "Ordinario"),
        ("ISEEFamiglia", "Famiglia"),
    ]

    for key, label in indicator_map:
        section = ordinario.get(key, {})
        if isinstance(section, dict) and section.get('Valori'):
            return label, section

    return None, {}


def inps_isee(request):
    selected_prestazione = ''
    if request.user.id:
        utente_sessione = UtentiParametri.objects.get(id=request.user.id)
        utente_abilitato = utente_sessione.inps_isee
        if request.method == 'POST':
            data = []
            cf = request.POST.get('input_CF', '').strip()
            selected_prestazione = request.POST.get('tipo_prestazione_da_erogare', '').strip()
            data.append(cf)
            correttezza_cf = verifica_cf(cf) if cf else 0
            if not selected_prestazione:
                data.append("Prestazione da erogare non selezionata")
                salva_log(request.user, "Verifica INPS - ISEE", "Tentativo verifica senza prestazione per utente " + cf)
            elif correttezza_cf == 1 or correttezza_cf == 2:
                bearer, tok_id = inps_isee_get_bearer()
                res_data, status, purp_id = RichiestaIsee(cf, bearer, selected_prestazione)
                data.append(res_data)
                data = converti_data(data)
                salva_log(request.user, "Verifica INPS - ISEE", "Verificato utente " + cf, purposeid=purp_id, resp_status=status, token_id=tok_id)
            else:
                data.append("Codice fiscale non corretto")
                salva_log(request.user, "Verifica INPS - ISEE", "Verificato utente " + cf)

            return render(request, 'inps_isee.html', {
                'data': data,
                'utente_abilitato': utente_abilitato,
                'tipo_prestazione_da_erogare': TIPO_PRESTAZIONE_DA_EROGARE,
                'selected_prestazione': selected_prestazione,
            })
    else:
        utente_abilitato = False
    return render(request, 'inps_isee.html', {
        'utente_abilitato': utente_abilitato,
        'tipo_prestazione_da_erogare': TIPO_PRESTAZIONE_DA_EROGARE if request.user.id else [],
        'selected_prestazione': selected_prestazione,
    })


def inps_isee_get_bearer():
    parametri_inps_isee = InpsIseeParametri.objects.get(id=1)
    return agid.voucher(parametri_inps_isee)


def RichiestaIsee(cf, bearer, prestazione_da_erogare="A1.01"):
    parametri_inps_isee = InpsIseeParametri.objects.get(id=1)
    url = parametri_inps_isee.target
    dati_ente = DatiEnte.objects.first()
    data_validita = datetime.date.today().isoformat()

    # SOAP Action dalla specifica WSDL
    soap_action = "http://inps.it/ConsultazioneISEE/ISvcConsultazione/ConsultazioneAttestazioneResidenti"

    headers = {
        "Authorization": f"Bearer {bearer}",
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": f'"{soap_action}"',
        "INPS-Identity-UserId": dati_ente.cf,
        "INPS-Identity-CodiceUfficio": "001"
    }

    # Costruzione dell'inviluppo SOAP basato sull'XSD e sull'XML di esempio fornito
    body = f"""<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:con="http://inps.it/ConsultazioneISEE">
   <soapenv:Header>
      <inps:Identity xmlns:inps="http://inps.it/">
         <UserId>{dati_ente.cf}</UserId>
         <CodiceUfficio>001</CodiceUfficio>
      </inps:Identity>
   </soapenv:Header>
   <soapenv:Body>
      <con:ConsultazioneAttestazioneResidenti>
         <con:request>
            <con:RicercaCF>
               <con:CodiceFiscale>{cf}</con:CodiceFiscale>
               <con:DataValidita>{data_validita}</con:DataValidita>
               <con:PrestazioneDaErogare>{prestazione_da_erogare}</con:PrestazioneDaErogare>
               <con:ProtocolloDomandaEnteErogatore>OpenMSP-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}</con:ProtocolloDomandaEnteErogatore>
               <con:StatodomandaPrestazione>Da Erogare</con:StatodomandaPrestazione>
            </con:RicercaCF>
         </con:request>
      </con:ConsultazioneAttestazioneResidenti>
   </soapenv:Body>
</soapenv:Envelope>"""

    try:
        response = requests.post(url, headers=headers, data=body.encode('utf-8'), timeout=30)
        status_code = response.status_code
        purposeid = parametri_inps_isee.purposeid

        if response.status_code == 200:
            try:
                # Parsing della risposta XML
                dict_data = xmltodict.parse(response.content)
                # Estrazione del risultato dal body SOAP
                envelope = _get_node_by_suffix(dict_data, 'Envelope')
                body = _get_node_by_suffix(envelope, 'Body')
                response_node = _get_node_by_suffix(body, 'ConsultazioneAttestazioneResidentiResponse')
                result = _get_node_by_suffix(response_node, 'ConsultazioneAttestazioneResidentiResult')

                if not result:
                    return {
                        "error": "Risposta SOAP priva del nodo ConsultazioneAttestazioneResidentiResult",
                        "raw_response": response.text[:1000],
                        "PrestazioneDaErogareCodice": prestazione_da_erogare,
                        "PrestazioneDaErogareMotivo": TIPO_PRESTAZIONE_DA_EROGARE_MAP.get(prestazione_da_erogare, ""),
                    }, status_code, purposeid

                result['DataValiditaRichiesta'] = _format_date(data_validita)
                result['PrestazioneDaErogareCodice'] = prestazione_da_erogare
                result['PrestazioneDaErogareMotivo'] = TIPO_PRESTAZIONE_DA_EROGARE_MAP.get(prestazione_da_erogare, '')

                # Decodifica dell'XML base64 se presente (contiene i dati reali dell'attestazione)
                xml_base64 = result.get('XmlEsitoAttestazione')
                if xml_base64:
                    try:
                        decoded_xml = base64.b64decode(xml_base64).decode('utf-8')
                        attestazione_dict = xmltodict.parse(decoded_xml)

                        esito_attestazione = attestazione_dict.get('EsitoAttestazione', {})
                        att = attestazione_dict.get('Attestazione', {}) or esito_attestazione.get('Attestazione', {})
                        ricerca = esito_attestazione.get('Ricerca', {})

                        result['AttestazioneXml'] = decoded_xml
                        result['AttestazioneRaw'] = att
                        result['RicercaRaw'] = ricerca

                        # Mappatura campi generali dell'attestazione
                        result['CodiceFiscaleDichiarante'] = att.get('@CodiceFiscaleDichiarante')
                        result['NumeroProtocolloDSU'] = att.get('@NumeroProtocolloDSU')
                        result['ProtocolloMittente'] = att.get('@ProtocolloMittente')
                        result['DataSottoscrizione'] = _format_date(att.get('@DataPresentazione'))
                        result['DataPresentazione'] = _format_date(att.get('@DataPresentazione'))
                        result['DataValiditaAttestazione'] = _format_date(att.get('@DataValidita'))
                        result['DataScadenza'] = _format_date(att.get('@DataScadenzaDSUCorrente'))

                        ordinario = att.get('Ordinario', {})
                        tipo_isee, indicator_section = _extract_first_indicator(ordinario)
                        indicator_values = indicator_section.get('Valori', {}) if isinstance(indicator_section, dict) else {}
                        modalita_key = next(
                            (key for key in indicator_section if key.startswith('ModalitaCalcolo')),
                            None
                        ) if isinstance(indicator_section, dict) else None
                        modalita_values = indicator_section.get(modalita_key, {}) if modalita_key else {}

                        result['TipoISEE'] = tipo_isee
                        result['ValoreISEE'] = _format_euro(indicator_values.get('@ISEE'))
                        result['ValoreISE'] = _format_euro(indicator_values.get('@ISE'))
                        result['ValoreISR'] = _format_euro(indicator_values.get('@ISR'))
                        result['ValoreISP'] = _format_euro(indicator_values.get('@ISP'))
                        result['ScalaEquivalenza'] = indicator_values.get('@ScalaEquivalenza')
                        result['DataRilascioIndicatore'] = _format_date(indicator_section.get('@DataRilascio')) if isinstance(indicator_section, dict) else None
                        result['ModalitaCalcolo'] = [
                            {
                                "label": _humanize_key(key),
                                "value": _format_euro(value) if _is_euro_field(_humanize_key(key)) else value,
                            }
                            for key, value in modalita_values.items()
                            if key.startswith('@')
                        ]

                        componenti_nucleo = []
                        for componente in _ensure_list(ordinario.get('NucleoFamiliare', {}).get('ComponenteNucleo')):
                            if isinstance(componente, dict):
                                componenti_nucleo.append({
                                    "RapportoConDichiarante": componente.get('@RapportoConDichiarante'),
                                    "Cognome": componente.get('@Cognome'),
                                    "Nome": componente.get('@Nome'),
                                    "CodiceFiscale": componente.get('@CodiceFiscale'),
                                })
                        result['ComponentiNucleo'] = componenti_nucleo

                        attestazione_sezioni = []
                        ricerca_sezioni = []
                        _collect_display_sections(att, "Attestazione", attestazione_sezioni)
                        _collect_display_sections(ricerca, "Ricerca", ricerca_sezioni)
                        _format_section_currency_fields(attestazione_sezioni)
                        _format_section_currency_fields(ricerca_sezioni)
                        result['AttestazioneSezioni'] = attestazione_sezioni
                        result['RicercaSezioni'] = ricerca_sezioni
                        result['AttestazioneJson'] = json.dumps(att, indent=2, ensure_ascii=False)
                        result['RicercaJson'] = json.dumps(ricerca, indent=2, ensure_ascii=False) if ricerca else ""

                    except Exception as e:
                        result['error_parsing_attestazione'] = str(e)
                else:
                    result['warning'] = "XmlEsitoAttestazione assente nella risposta"

                return result, status_code, purposeid
            except Exception as e:
                return {
                    "error": f"Errore nel parsing XML: {str(e)}",
                    "PrestazioneDaErogareCodice": prestazione_da_erogare,
                    "PrestazioneDaErogareMotivo": TIPO_PRESTAZIONE_DA_EROGARE_MAP.get(prestazione_da_erogare, ''),
                }, status_code, purposeid
        else:
            return False, status_code, purposeid
    except Exception as e:
        return {
            "error": f"Errore nella richiesta: {str(e)}",
            "PrestazioneDaErogareCodice": prestazione_da_erogare,
            "PrestazioneDaErogareMotivo": TIPO_PRESTAZIONE_DA_EROGARE_MAP.get(prestazione_da_erogare, ''),
        }, 500, parametri_inps_isee.purposeid


def inps_durc_get_bearer():
    parametri_inps_durc = InpsDurcParametri.objects.get(id=1)
    return agid.voucher(parametri_inps_durc)


def inps_durc_singolo(request):
    if request.user.id:
        utente_sessione = UtentiParametri.objects.get(id=request.user.id)
        utente_abilitato = utente_sessione.inps_durc_singolo
        if request.method == 'POST':
            data = []
            cf = request.POST.get('input_CF')
            data.append(cf)

            if len(cf) == 11:
                correttezza_cf = verifica_cf_azienda(cf)
            else:
                correttezza_cf = verifica_cf(cf)

            if correttezza_cf == 1 or correttezza_cf == 2:
                bearer, tok_id = inps_durc_get_bearer()
                res_data, status, purp_id = inps_durc_verifica_impresa(cf, bearer)
                if res_data and 'del' in res_data:
                    with suppress(Exception):
                        date_str = res_data['del'].split('T')[0]
                        date_obj = datetime.datetime.strptime(date_str, '%Y-%m-%d')
                        scadenza = date_obj + datetime.timedelta(days=120)
                        res_data['scadenza'] = scadenza.strftime('%Y-%m-%d')
                data.append(res_data)
                data = converti_data(data)
                salva_log(request.user, "Verifica INPS - DURC", "Verificato utente " + cf, purposeid=purp_id, resp_status=status, token_id=tok_id)
            else:
                data.append("Codice fiscale non corretto")
                salva_log(request.user, "Verifica INPS - DURC", "Verificato utente " + cf)

            return render(request, 'inps_durc_singolo.html', {'data': data, 'utente_abilitato': utente_abilitato })
    else:
        utente_abilitato = False
    return render(request, 'inps_durc_singolo.html', { 'utente_abilitato': utente_abilitato })


def inps_durc_massivo(request):
    if request.user.id:
        utente_sessione = UtentiParametri.objects.get(id=request.user.id)
        utente_abilitato = utente_sessione.inps_durc_massivo
        if request.method == 'POST' and 'cf_csv' in request.FILES:
            csv_file = request.FILES['cf_csv']
            data = []
            cfs = []

            # Lettura CF dal file
            if csv_file.name.lower().endswith('.csv'):
                try:
                    csv_file_text = io.TextIOWrapper(csv_file.file, encoding='utf-8')
                    csv_reader = csv.reader(csv_file_text)
                    for row in csv_reader:
                        if row and row[0]:
                            cfs.append(row[0].strip().upper())
                except Exception as e:
                    return render(request, 'inps_durc_massivo.html', {'error': f"Errore lettura CSV: {str(e)}", 'utente_abilitato': utente_abilitato})
            elif csv_file.name.lower().endswith('.xlsx'):
                try:
                    wb = openpyxl.load_workbook(csv_file)
                    sheet = wb.active
                    for row in sheet.iter_rows(min_row=1, values_only=True):
                        if row and row[0]:
                            cfs.append(str(row[0]).strip().upper())
                except Exception as e:
                    return render(request, 'inps_durc_massivo.html', {'error': f"Errore lettura Excel: {str(e)}", 'utente_abilitato': utente_abilitato})

            if cfs:
                bearer, tok_id = inps_durc_get_bearer()
                for cf in cfs:
                    if len(cf) == 11:
                        correttezza_cf = verifica_cf_azienda(cf)
                    else:
                        correttezza_cf = verifica_cf(cf)

                    item = {'cf': cf, 'correttezza_cf': correttezza_cf}

                    if correttezza_cf == 1 or correttezza_cf == 2:
                        res_data, status, purp_id = inps_durc_verifica_impresa(cf, bearer)
                        if res_data.get('protocollo'):
                            # Calcolo scadenza come in singolo
                            if 'del' in res_data:
                                try:
                                    date_str = res_data['del'].split('T')[0]
                                    date_obj = datetime.datetime.strptime(date_str, '%Y-%m-%d')
                                    scadenza = date_obj + datetime.timedelta(days=120)
                                    res_data['scadenza'] = scadenza.strftime('%Y-%m-%d')
                                except (ValueError, TypeError):
                                    pass
                        else:
                            # esito KO: la tabella e l'excel devono nominare il caso (404 assente,
                            # 401/500 errore), non una frase generica uguale per tutto
                            res_data.setdefault('errorMessage', 'Dati non disponibili o errore API')
                            item['error'] = res_data['errorMessage']
                        item['res_data'] = res_data
                        # ogni interrogazione lascia una riga in logs, errore compreso (invariante 2)
                        salva_log(request.user, "Verifica INPS - DURC massivo", "Verificato utente " + cf, purposeid=purp_id, resp_status=status, token_id=tok_id)
                    else:
                        item['error'] = "Codice fiscale non corretto"

                    data.append(item)

            request.session["durc_data"] = data

            return render(request, 'inps_durc_massivo.html', {'data': data, 'utente_abilitato': utente_abilitato })
    else:
        utente_abilitato = False
    return render(request, 'inps_durc_massivo.html', { 'utente_abilitato': utente_abilitato })


def _xlsx_durc(data):
    """XLSX della tabella esiti, dalle righe in sessione: unica copia, la usano
    sia `inps_durc_export_excel` sia lo ZIP (chi scarica tutto vuole anche il riepilogo)."""
    wb = Workbook()
    ws = wb.worksheets[0]
    header = ["#", "CF", "Denominazione", "Esito", "Protocollo", "Scadenza"]
    ws.append(header)
    max_lengths = [len(h) for h in header]

    for i, item in enumerate(data, 1):
        res = item.get('res_data') or {}
        if not res.get('protocollo'):
            esito = item.get('error', '-')
            color = "FFC7CE" if item.get('error') else "FFEB9C"
        elif res.get('esitoInps') == '1' or res.get('esitoInail') == '1' or res.get('esitoCe') == '1':
            esito = 'IRREGOLARE'
            color = "FFC7CE"
        else:
            esito = 'REGOLARE'
            color = "C6EFCE"

        fill = PatternFill(start_color=color, end_color=color, fill_type="solid")
        ws.append([i, item.get('cf', ''), res.get('denominazione', ''), esito,
                   res.get('protocollo', ''), res.get('scadenza', '')])
        for col in ws.iter_rows(min_row=ws.max_row, max_row=ws.max_row):
            for j, cell in enumerate(col):
                cell.fill = fill
                value_length = len(str(cell.value)) if cell.value else 0
                if len(max_lengths) <= j:
                    max_lengths.append(value_length)
                else:
                    max_lengths[j] = max(max_lengths[j], value_length)

    for i, width in enumerate(max_lengths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output.getvalue()


def inps_durc_export_excel(request):
    if request.user.id:
        utente_sessione = UtentiParametri.objects.get(id=request.user.id)
        if not utente_sessione.inps_durc_massivo:
            return HttpResponse("Utente non abilitato", status=403)
    else:
        return HttpResponse("Utente non autenticato", status=403)

    data = request.session.get("durc_data", [])
    if not data:
        return HttpResponse("Nessun dato disponibile per l'esportazione", status=400)

    response = HttpResponse(_xlsx_durc(data), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename=EsitoVerificaDURC_Massiva.xlsx'
    return response


def _riga_durc(request, protocollo):
    """Riga dell'ultima ricerca massiva che contiene il protocollo, vuota se non nota.

    Il CF non viene dall'URL: finirebbe in un Content-Disposition scritto da chi
    chiama, e qui sta gia` in sessione insieme al protocollo.
    """
    for item in request.session.get('durc_data', []):
        if (item.get('res_data') or {}).get('protocollo') == protocollo:
            return item
    return {}


def _nome_file_denominazione(denominazione):
    """Denominazione dell'erogatore resa nome di file: e' testo di terzi, non un identificatore.

    Via gli accenti, e solo lettere, cifre, spazi, punti e trattini: un `/` o un `"`
    nel nome vorrebbe dire un PDF fuori dalla cartella o un Content-Disposition spezzato.
    """
    sciolta = unicodedata.normalize('NFKD', str(denominazione or ''))
    senza_accentsi = ''.join(c for c in sciolta if not unicodedata.combining(c))
    return ' '.join(re.sub(r'[^0-9A-Za-z .-]+', ' ', senza_accentsi).split()).strip('.')[:40]


def _nome_pdf_durc(riga, protocollo):
    """CF e denominazione davanti al protocollo: da solo, un PDF DURC non dice di chi e'."""
    res = riga.get('res_data') or {}
    parti = [riga.get('cf', ''),
             _nome_file_denominazione(res.get('denominazione', '')),
             f"DURC_{protocollo}"]
    return '_'.join(p for p in parti if p) + '.pdf'


def inps_durc_export_zip(request):
    # ZIP di tutti i PDF linkati nella colonna "Azioni" dell'ultima ricerca massiva.
    if request.user.id:
        utente_sessione = UtentiParametri.objects.get(id=request.user.id)
        if not utente_sessione.inps_durc_massivo:
            return HttpResponse("Utente non abilitato", status=403)
    else:
        return HttpResponse("Utente non autenticato", status=403)

    data = request.session.get("durc_data", [])
    # Un protocollo una volta sola, nell'ordine in cui sta in tabella
    nomi = {}
    for item in data:
        res = item.get('res_data') or {}
        protocollo = res.get('protocollo')
        if protocollo and protocollo not in nomi:
            nomi[protocollo] = _nome_pdf_durc(item, protocollo)
    protocolli = list(nomi)
    if not protocolli:
        return HttpResponse("Nessun DURC da scaricare", status=400)

    bearer, tok_id = inps_durc_get_bearer()
    output = io.BytesIO()
    errori = []
    # shortcut: un PDF alla volta in sequenza, sopra qualche centinaio di CF serve un job asincrono
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as zf:
        for protocollo in protocolli:
            risposta = inps_durc_download(request, protocollo, (bearer, tok_id))
            if risposta.status_code == 200 and risposta.content:
                zf.writestr(nomi[protocollo], risposta.content)
            else:
                errori.append(f"{protocollo}: {risposta.content.decode('utf-8', 'replace')}")
        if errori:
            zf.writestr("errori.txt", "\n".join(errori))
        # il riepilogo con tutti gli esiti (KO compresi): chi scarica il ZIP non deve
        # riscaricare anche l'excel a parte; la self-check conta solo i .pdf, non la tocca
        zf.writestr("EsitoVerificaDURC_Massiva.xlsx", _xlsx_durc(data))
        # self-check: ogni DURC linkato finisce nello ZIP, da pdf o come riga di errore
        assert sum(1 for n in zf.namelist() if n.endswith('.pdf')) + len(errori) == len(protocolli)

    response = HttpResponse(output.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = 'attachment; filename=DURC_Massiva.zip'
    salva_log(request.user, "Verifica INPS - DURC massivo", f"ZIP di {len(protocolli)} DURC, {len(errori)} errori", token_id=tok_id)
    return response


def _esito_errore_durc(corpo, status_code, testo=''):
    """Normalizza in un dict leggibile dall'operatore cio' che INPS ha detto sul non-200
    (o sul 200 senza protocollo): il 404 e' un esito ('DURC assente'), il 401/500 sono
    errori. Buttare via il body voleva dire farli sembrare tutti la stessa frase generica."""
    corpo = corpo if isinstance(corpo, dict) else {}
    messaggio = (corpo.get('errorMessage') or corpo.get('descrizione') or corpo.get('detail')
                 or (testo or '').strip()[:200] or 'risposta senza messaggio')
    return {
        'esito': 'KO',
        'errorCode': str(corpo.get('errorCode') or corpo.get('codice') or status_code),
        'errorMessage': messaggio,
    }


def inps_durc_verifica_impresa(cf, bearer):
    """Esito della richiesta DURC come dict, sempre: i dati quando il DURC c'e',
    `esito`/`errorCode`/`errorMessage` quando no. Non ritorna piu' `False` e non
    solleva: la comunicazione di rete fallita e' un esito (status 0), cosi' il
    chiamante rendiconta con `salva_log` (invariante 2) e l'operatore legge cosa
    e' successo invece di prendere una pagina 500."""
    inps_durc_parametri = InpsDurcParametri.objects.get(id=1)
    url = inps_durc_parametri.target + '/getDurcInCorsoDiValidita'
    dati_ente = DatiEnte.objects.first()

    headers = {
        "Authorization": f"Bearer {bearer}",
        "Content-Type": "application/json" ,
        "INPS-Identity-UserId": dati_ente.cf ,
        "INPS-Identity-CodiceUfficio": "001"
        }
    data = {
        "codicefiscale": cf
        }

    purposeid = inps_durc_parametri.purposeid
    try:
        response = requests.post(url, headers=headers, json=data, timeout=30)
    except requests.exceptions.RequestException as e:
        # rete/timeout/TLS: niente eccezione su fino al middleware, l'errore diventa esito
        return _esito_errore_durc(
            {'errorMessage': f'Comunicazione con INPS non riuscita ({type(e).__name__})'}, 0), 0, purposeid

    status_code = response.status_code
    try:
        corpo = response.json()
    except ValueError:
        corpo = None
    if status_code == 200 and isinstance(corpo, dict) and corpo.get('protocollo'):
        return corpo, status_code, purposeid
    return _esito_errore_durc(corpo, status_code, getattr(response, 'text', '')), status_code, purposeid


def _salva_impostazioni_inps(request, modello, nome_servizio):
    if request.method == 'POST':
        campi = ['kid', 'alg', 'typ', 'iss', 'sub', 'aud', 'purposeid', 'audience', 'baseurlauth', 'target', 'clientid', 'private_key', 'ver_eservice']
        dati_post = {campo: request.POST.get(campo) for campo in campi}
        dati = modello(id=1, **dati_post)
        dati.save()
        salva_log(request.user, f"Impostazioni INPS - {nome_servizio}", "modifica parametri")


def impostazioni_inps_durc(request):
    _salva_impostazioni_inps(request, InpsDurcParametri, "DURC")
    parametri_inps_durc = InpsDurcParametri.objects.all()
    return render(request, 'impostazioni_inps_durc.html', {'parametri_inps_durc': parametri_inps_durc})


def impostazioni_inps_isee(request):
    _salva_impostazioni_inps(request, InpsIseeParametri, "ISEE")
    parametri_inps_isee = InpsIseeParametri.objects.all()
    return render(request, 'impostazioni_inps_isee.html', {'parametri_inps_isee': parametri_inps_isee})


def inps_durc_download(request, protocollo, token=None):
    """`token`: coppia (bearer, tok_id) gia` emessa, per non rifare il voucher a ogni PDF."""
    if request.user.id:
        utente_sessione = UtentiParametri.objects.get(id=request.user.id)
        if utente_sessione.inps_durc_singolo or utente_sessione.inps_durc_massivo:
            bearer, tok_id = token or inps_durc_get_bearer()
            inps_durc_parametri = InpsDurcParametri.objects.get(id=1)
            dati_ente = DatiEnte.objects.first()

            # Costruzione URL per il download secondo specifica YAML
            safe_protocollo = urllib.parse.quote(protocollo)
            url = f"{inps_durc_parametri.target}/downloadDURC/{safe_protocollo}/ITA"

            headers = {
                "Authorization": f"Bearer {bearer}",
                "INPS-Identity-UserId": dati_ente.cf,
                "INPS-Identity-CodiceUfficio": "001"
            }

            try:
                response = requests.get(url, headers=headers, timeout=30)

                if response.status_code == 200:
                    res_json = response.json()
                    base64_data = res_json.get('base64')

                    if base64_data:
                        # Decodifica dei dati base64 in binario
                        pdf_content = base64.b64decode(base64_data)

                        file_name = _nome_pdf_durc(_riga_durc(request, protocollo), protocollo)
                        django_response = HttpResponse(pdf_content, content_type='application/pdf')
                        django_response['Content-Disposition'] = f'attachment; filename="{file_name}"'

                        salva_log(request.user, "Download DURC", f"Scaricato PDF per protocollo {protocollo}", purposeid=inps_durc_parametri.purposeid, resp_status=response.status_code, token_id=tok_id)
                        return django_response
                    else:
                        return HttpResponse("Dati PDF non trovati nella risposta", status=500)
                else:
                    return HttpResponse(f"Errore API INPS: {response.status_code}", status=response.status_code)
            except Exception as e:
                return HttpResponse(f"Eccezione durante il download: {str(e)}", status=500)

    return HttpResponse("Non autorizzato", status=403)
