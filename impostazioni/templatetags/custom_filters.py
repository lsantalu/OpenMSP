from django import template

register = template.Library()

@register.filter
def getattribute(obj, attr):
    return getattr(obj, attr, None)

@register.filter
def get_item(dictionary, key):
    # xmltodict rende un elemento singolo come dizionario e una sequenza di testo come stringa:
    # un get su una str sarebbe un 500 nel mezzo di una visura, meglio un campo vuoto.
    return dictionary.get(key, None) if isinstance(dictionary, dict) else None


@register.filter
def to_list(value):
    if isinstance(value, list):
        return value
    return [value]


@register.filter
def classe_alert(tags):
    """I tag di django.contrib.messages non coincidono con le classi di Bootstrap Italia:
    'error' non esiste, il rosso e' 'danger'. Serve un filtro perche' il linter HTML di progetto
    non regge un {% if %} dentro un tag di apertura.
    """
    return 'danger' if tags == 'error' else (tags or 'info')
