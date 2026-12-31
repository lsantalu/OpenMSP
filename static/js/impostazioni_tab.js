/* static/js/impostazioni_tab.js
 *
 * Le quattro pagine di impostazioni a tab (ANPR, ANIS/ANIST, MIT, ANNCSU) sono UN form solo,
 * con dentro tutti i tab. La validazione HTML5 del navigatore non guarda quale tab sia visibile:
 * finche' anche un solo tab resta vuoto (tipicamente quello di un e-service disattivato) il
 * pulsante Salva non parte e non dice niente, perche' il controllo invalido e' in un panes
 * display:none e il bubbone del navigatore non puo' essere mostrato.
 *
 * Qui si valida solo il panes che verra' salvato: quello di #active_tab, che e' quello che il
 * server legge (non quello visibile: coincidono finche' gira la sincronizzazione qui sotto, e
 * se non gira e' comunque #active_tab il panes che il server stara' a salvare). L'errore lo
 * scrive un avviso, perche' il navigatore non puo' farlo lui.
 *
 * Con il JavaScript spento niente di questo succede: torna il comportamento di prima (Salva
 * muto se un tab qualsiasi e' vuoto), e il rifiuto lo dice il server - utils.salva_parametri_eservice
 * non scrive una riga se mancano i campi obbligatori e rende l'alert.
 */
document.addEventListener('DOMContentLoaded', () => {
  const form = document.querySelector('form[id^="parametri_"]');
  if (!form || !form.querySelector('.tab-pane')) return;
  const campoAttivo = document.querySelector('#active_tab');

  // La validazione la fa questo file: quella nativa bloccherebbe l'invio per i tab non visibili.
  form.noValidate = true;

  const etichetta = (campo) => {
    const etichettaDelCampo = campo.id ? document.querySelector(`label[for="${campo.id}"]`) : null;
    const testo = etichettaDelCampo ? etichettaDelCampo.textContent.trim() : '';
    return (testo || campo.name || campo.id || 'campo').replace(/\s*:\s*$/, '');
  };

  const motivo = (validita) => {
    if (validita.valueMissing) return 'obbligatorio';
    if (validita.patternMismatch) return 'formato non valido';
    if (validita.tooLong) return 'troppo lungo';
    if (validita.typeMismatch) return 'valore non valido';
    return 'non valido';
  };

  const pannelloDaSalvare = () => {
    const richiesto = document.querySelector(`#${(campoAttivo ? campoAttivo.value : '') || '-'}`);
    if (richiesto && form.contains(richiesto)) return richiesto;
    return form.querySelector('.tab-pane.active');
  };

  const avviso = () => {
    let nodo = document.querySelector('#avviso_tab');
    if (!nodo) {
      nodo = document.createElement('div');
      nodo.id = 'avviso_tab';
      nodo.className = 'alert alert-danger alert-dismissible fade';
      nodo.setAttribute('role', 'alert');
      const testo = document.createElement('span');
      testo.className = 'alert-content';
      const chiusura = document.createElement('button');
      chiusura.type = 'button';
      chiusura.className = 'btn-close';
      chiusura.setAttribute('data-bs-dismiss', 'alert');
      chiusura.setAttribute('aria-label', 'Chiudi');
      nodo.append(testo, chiusura);
      form.prepend(nodo);
    }
    return nodo;
  };

  const nascondiAvviso = () => {
    const nodo = document.querySelector('#avviso_tab');
    if (nodo) nodo.classList.remove('show');
    for (const campo of form.querySelectorAll('.is-invalid')) campo.classList.remove('is-invalid');
  };

  const segnalaInvalidi = (invalidi) => {
    const perMotivo = {};
    for (const campo of invalidi) {
      campo.classList.add('is-invalid');
      const nome = motivo(campo.validity);
      if (!perMotivo[nome]) perMotivo[nome] = [];
      perMotivo[nome].push(etichetta(campo));
    }
    const frase = Object.entries(perMotivo)
      .map(([nome, campi]) => `${campi.join(', ')} (${nome})`)
      .join(' - ');
    const nodo = avviso();
    nodo.querySelector('.alert-content').textContent =
      `Compila i campi del tab attivo prima di salvare: ${frase}.`;
    nodo.classList.add('show');
    invalidi[0].focus();
  };

  form.addEventListener('submit', (evento) => {
    const pannello = pannelloDaSalvare();
    if (!pannello) return; // nessun panes da validare: ci pensa il server
    const invalidi = [...pannello.querySelectorAll('input, select, textarea')].filter(
      (campo) => !campo.disabled && campo.willValidate && !campo.validity.valid,
    );
    if (invalidi.length) {
      evento.preventDefault();
      segnalaInvalidi(invalidi);
      return;
    }
    nascondiAvviso();
  });

  // Listener prima del ripristino dell'hash: .show() fa partire shown.bs.tab, e senza questo
  // ordine arrivare su /impostazioni_anpr/#tab5 voleva dire guardare la tab 5 e salvare la 1.
  for (const collegamento of form.querySelectorAll('a[data-bs-toggle="tab"]')) {
    collegamento.addEventListener('shown.bs.tab', (evento) => {
      if (campoAttivo) campoAttivo.value = evento.target.getAttribute('href').replace('#', '');
      nascondiAvviso();
    });
  }

  // Da qui in la' e' il codice che prima era copiato nei quattro template, in una copia sola.
  const hash = window.location.hash;
  if (hash && window.bootstrap) {
    const collegamento = document.querySelector(`a[href="${hash}"]`);
    if (collegamento) {
      new window.bootstrap.Tab(collegamento).show();
      setTimeout(() => window.scrollTo({ top: 0, behavior: 'auto' }), 50);
    }
  }
});
