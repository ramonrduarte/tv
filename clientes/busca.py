"""
Busca que ignora acento e maiúsculas nos dois lados ("jose" acha "José" e
"José" acha "Jose") e aceita várias palavras em qualquer ordem.
Feita em Python: o cadastro é pequeno e assim vale igual no PostgreSQL e no SQLite.
"""
import unicodedata
from collections import defaultdict


def normalizar(texto):
    return ''.join(
        c for c in unicodedata.normalize('NFD', str(texto or '').lower())
        if unicodedata.category(c) != 'Mn'
    )


def _digitos(texto):
    return ''.join(c for c in str(texto or '') if c.isdigit())


def bate(texto, busca):
    """Todas as palavras da busca aparecem no texto (WhatsApp vale só pelos dígitos)."""
    alvo = normalizar(texto)
    so_numeros = _digitos(texto)
    for palavra in normalizar(busca).split():
        if palavra in alvo:
            continue
        numero = palavra.strip('+()').replace('-', '').replace('(', '').replace(')', '')
        if len(numero) >= 4 and numero.isdigit() and numero in so_numeros:
            continue
        return False
    return True


def filtrar(qs, busca, campos):
    """Devolve qs só com os registros em que a busca bate em algum dos campos (podem ter __)."""
    busca = (busca or '').strip()
    if not busca:
        return qs
    textos = defaultdict(list)
    for linha in qs.model.objects.filter(pk__in=qs.values('pk')).values_list('pk', *campos):
        textos[linha[0]].extend(str(v) for v in linha[1:] if v)
    ids = [pk for pk, partes in textos.items() if bate(' '.join(partes), busca)]
    return qs.filter(pk__in=ids)
