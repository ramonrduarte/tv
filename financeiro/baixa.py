"""
Regras de baixa por valor, usadas pela API (pagamento avulso e comprovantes)
e pela tela de conferência de comprovantes.

O valor recebido paga as mensalidades em aberto mais antigas primeiro.
Meses futuros só são gerados e pagos quando não sobra nenhuma em aberto.
"""
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q


# ---------------------------------------------------------------------------
# Identificação do pagador pelo WhatsApp
# ---------------------------------------------------------------------------

def so_digitos(numero):
    return ''.join(filter(str.isdigit, numero or ''))


def numero_canonico(numero):
    """
    Reduz o número a DDD + 8 dígitos, para que '+55 11 98765-4321',
    '11987654321' e '551187654321' (sem o nono dígito, como o WhatsApp
    às vezes manda) virem o mesmo valor.
    """
    d = so_digitos(numero)
    if len(d) >= 12 and d.startswith('55'):
        d = d[2:]
    if len(d) == 11 and d[2] == '9':
        d = d[:2] + d[3:]
    return d


def padronizar_telefone(numero):
    """
    Deixa o número no padrão +55 (DD) 9XXXX-XXXX. Celular gravado sem o nono
    dígito ganha o 9; fixo (8 dígitos começando com 2 a 5) fica como está.
    Número que não dá para entender (sem DDD, estrangeiro) volta sem mudança.
    """
    d = so_digitos(numero)
    if len(d) in (12, 13) and d.startswith('55'):
        d = d[2:]
    if len(d) == 10 and d[2] in '6789':
        d = d[:2] + '9' + d[2:]
    if len(d) == 11 and d[2] == '9':
        return f'+55 ({d[:2]}) {d[2:7]}-{d[7:]}'
    if len(d) == 10:
        return f'+55 ({d[:2]}) {d[2:6]}-{d[6:]}'
    return (numero or '').strip()


def numero_wa(numero):
    """Número para links wa.me: só dígitos, com o 55."""
    d = so_digitos(padronizar_telefone(numero))
    return d if d.startswith('55') else ('55' + d if d else '')


def mesmo_numero(a, b):
    ca, cb = numero_canonico(a), numero_canonico(b)
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    # Compatível com a busca antiga, para números cadastrados sem DDD.
    da, db = so_digitos(a), so_digitos(b)
    return len(da) >= 8 and len(db) >= 8 and (da.endswith(db) or db.endswith(da))


def listas_da_pessoa(chave):
    """
    chave = 'p<id>' (Pagador) ou 'c<id>' (Cliente). Devolve (nome, listas_ativas)
    ou (None, None). Do cliente entram só as listas sem pagador separado.
    """
    from clientes.models import Cliente, Pagador
    from listas.models import ListaCanais

    chave = (chave or '').strip()
    if len(chave) < 2 or chave[0] not in 'pc' or not chave[1:].isdigit():
        return None, None
    pk = int(chave[1:])
    if chave[0] == 'p':
        p = Pagador.objects.filter(pk=pk).first()
        return (p.nome, ListaCanais.objects.filter(ativa=True, pagador=p)) if p else (None, None)
    c = Cliente.objects.filter(pk=pk).first()
    return (c.nome, ListaCanais.objects.filter(ativa=True, cliente=c, pagador__isnull=True)) if c else (None, None)


def pessoa_pelo_whatsapp(whatsapp):
    """
    Chave ('p<id>' ou 'c<id>') de quem paga por este número: primeiro o WhatsApp
    do Pagador, depois o do Cliente, depois os números extras salvos.
    """
    from clientes.models import Cliente, NumeroPagamento, Pagador

    if not so_digitos(whatsapp):
        return None
    for p in Pagador.objects.exclude(whatsapp=''):
        if mesmo_numero(p.whatsapp, whatsapp):
            return f'p{p.pk}'
    for c in Cliente.objects.filter(ativo=True):
        if mesmo_numero(c.whatsapp, whatsapp):
            return f'c{c.pk}'
    extra = NumeroPagamento.objects.filter(numero_canonico=numero_canonico(whatsapp)).first()
    if extra:
        return f'p{extra.pagador_id}' if extra.pagador_id else f'c{extra.cliente_id}'
    return None


def buscar_pagador(whatsapp=None, nome=None):
    """
    Identifica quem está pagando e devolve (nome_exibicao, listas_ativas).
    Pelo WhatsApp (inclusive números extras salvos) ou, sem ele, pelo nome.
    Devolve (None, None) se não achar.
    """
    from clientes.models import Cliente, Pagador

    if whatsapp:
        chave = pessoa_pelo_whatsapp(whatsapp)
        if chave:
            return listas_da_pessoa(chave)

    if nome:
        nome_q = nome.strip()
        from clientes.busca import filtrar
        p = (Pagador.objects.filter(nome__iexact=nome_q).first()
             or filtrar(Pagador.objects.all(), nome_q, ('nome',)).first())
        if p:
            return listas_da_pessoa(f'p{p.pk}')
        c = (Cliente.objects.filter(nome__iexact=nome_q, ativo=True).first()
             or filtrar(Cliente.objects.filter(ativo=True), nome_q, ('nome',)).first())
        if c:
            return listas_da_pessoa(f'c{c.pk}')

    return None, None


def buscar_pessoas(texto, limite=15):
    """Pagadores e clientes cujo nome (ou apelido) contém o texto, para escolher na tela."""
    from clientes.models import Cliente, Pagador
    from django.db.models import Count, Q as Q_

    texto = (texto or '').strip()
    if len(texto) < 2:
        return []
    achados = []
    from clientes.busca import filtrar
    for p in (filtrar(Pagador.objects.all(), texto, ('nome',))
              .annotate(n=Count('listas_pagas', filter=Q_(listas_pagas__ativa=True)))[:limite]):
        achados.append({'chave': f'p{p.pk}', 'nome': p.nome, 'tipo': 'Pagador',
                        'whatsapp': p.whatsapp, 'listas': p.n})
    for c in (filtrar(Cliente.objects.all(), texto, ('nome', 'apelido'))
              .annotate(n=Count('listas', filter=Q_(listas__ativa=True, listas__pagador__isnull=True)))[:limite]):
        achados.append({'chave': f'c{c.pk}', 'nome': c.nome, 'tipo': 'Cliente' + ('' if c.ativo else ' (inativo)'),
                        'whatsapp': c.whatsapp, 'listas': c.n})
    return achados[:limite * 2]


def sugerir_pessoas(nome_no_comprovante, limite=5):
    """
    Sugestões de pagador/cliente pelo nome lido no comprovante. Primeiro o nome
    inteiro; se não achar, quem tem o primeiro e o último nome. Sem acento e
    sem diferença de maiúsculas. Só sugere: quem escolhe é a pessoa na tela.
    """
    import unicodedata

    def limpo(t):
        t = unicodedata.normalize('NFKD', t or '')
        return ''.join(c for c in t if not unicodedata.combining(c)).casefold().split()

    partes = [p for p in limpo(nome_no_comprovante) if len(p) > 2 and p not in ('dos', 'das', 'de', 'da', 'do')]
    if not partes:
        return []
    brutos = [p for p in (nome_no_comprovante or '').split() if len(p) > 2]
    termos = {partes[0], partes[-1]} | ({brutos[0], brutos[-1]} if brutos else set())
    candidatos = {}
    for termo in termos:
        for p in buscar_pessoas(termo, limite=50):
            candidatos[p['chave']] = p
    pontuados = []
    for p in candidatos.values():
        nome = limpo(p['nome'])
        if not nome:
            continue
        acertos = sum(1 for x in partes if x in nome)
        if nome[0] == partes[0] and acertos >= 2:
            p = dict(p, acertos=acertos, exato=(acertos == len(partes) and len(nome) == len(partes)))
            pontuados.append(p)
    pontuados.sort(key=lambda p: (-p['exato'], -p['acertos'], p['nome']))
    return pontuados[:limite]


def salvar_numero(whatsapp, chave, nome=''):
    """
    Grava o WhatsApp como número de pagamento da pessoa escolhida.
    Devolve (salvou: bool, mensagem).
    """
    from clientes.models import NumeroPagamento

    if not so_digitos(whatsapp) or len(numero_canonico(whatsapp)) < 10:
        return False, 'Número de WhatsApp inválido; nada foi salvo.'
    atual = pessoa_pelo_whatsapp(whatsapp)
    nome_pessoa, _ = listas_da_pessoa(chave)
    if not nome_pessoa:
        return False, 'Pessoa não encontrada; o número não foi salvo.'
    if atual == chave:
        return False, f'O número já está ligado a {nome_pessoa}.'
    if atual:
        outro, _ = listas_da_pessoa(atual)
        return False, (f'O número já pertence a {outro} e continua ligado a ele. '
                       f'Para mudar, ajuste o cadastro de {outro}.')
    NumeroPagamento.objects.create(
        whatsapp=whatsapp, nome=nome or '',
        pagador_id=int(chave[1:]) if chave[0] == 'p' else None,
        cliente_id=int(chave[1:]) if chave[0] == 'c' else None,
    )
    return True, f'Número salvo: os próximos comprovantes dele vão para {nome_pessoa}.'


# ---------------------------------------------------------------------------
# Plano de baixa
# ---------------------------------------------------------------------------

def mensalidades_em_aberto(listas):
    """Pendentes e atrasadas das listas, mais antigas primeiro, respeitando 'Controlar a partir de'."""
    from .models import Mensalidade

    return list(
        Mensalidade.objects
        .filter(lista__in=listas, status__in=['pendente', 'atrasado'])
        .filter(Q(lista__controle_desde__isnull=True) | Q(vencimento__gte=F('lista__controle_desde')))
        .select_related('lista__cliente', 'lista__pagador')
        .order_by('vencimento', 'lista_id')
    )


@dataclass
class PlanoBaixa:
    valor: Decimal
    a_pagar: list = field(default_factory=list)        # mensalidades em aberto que serão pagas
    futuras: list = field(default_factory=list)        # (lista, vencimento) a criar já pagas
    restantes: list = field(default_factory=list)      # em aberto que continuam em aberto
    saldo: Decimal = Decimal('0')                      # sobra sem destino

    @property
    def total_aplicado(self):
        return self.valor - self.saldo

    @property
    def fecha_exato(self):
        """O valor pagou exatamente as mensalidades em aberto, sem sobra e sem mês futuro."""
        return bool(self.a_pagar) and not self.futuras and self.saldo == 0


def planejar_baixa(listas, valor, gerar_futuras=True):
    """
    Monta o plano sem gravar nada. Paga as mais antigas primeiro e para na
    primeira que o valor não cobre. Só gera meses futuros quando todas as
    mensalidades em aberto foram cobertas, um mês de cada lista por vez.
    """
    from listas.models import add_one_month

    valor = Decimal(str(valor))
    plano = PlanoBaixa(valor=valor)
    abertas = mensalidades_em_aberto(listas)
    saldo = valor

    for i, m in enumerate(abertas):
        if saldo < m.valor:
            plano.restantes = abertas[i:]
            break
        plano.a_pagar.append(m)
        saldo -= m.valor

    if gerar_futuras and saldo > 0 and not plano.restantes:
        # Próximo mês de cada lista; a sobra vai sempre para o vencimento mais
        # antigo entre elas, então paga um mês de cada antes de repetir uma lista.
        proximos = {}
        for ordem, lista in enumerate(listas):
            if not lista.data_ativacao or lista.valor_mensalidade <= 0:
                continue
            ultima = lista.mensalidades.order_by('-vencimento').first()
            proximos[ordem] = (lista, add_one_month(ultima.vencimento) if ultima else lista.data_ativacao)
        while proximos:
            ordem = min(proximos, key=lambda k: (proximos[k][1], k))
            lista, proximo = proximos[ordem]
            if saldo < lista.valor_mensalidade:
                break
            if lista.mensalidades.filter(vencimento=proximo).exists():
                del proximos[ordem]
                continue
            plano.futuras.append((lista, proximo))
            saldo -= lista.valor_mensalidade
            proximos[ordem] = (lista, add_one_month(proximo))

    plano.saldo = saldo
    return plano


def aplicar_baixa(plano, data_pagamento, notas=''):
    """Grava o plano numa transação só. Devolve as mensalidades pagas."""
    from .models import Mensalidade

    pagas = []
    with transaction.atomic():
        for m in plano.a_pagar:
            m = Mensalidade.objects.select_for_update().get(pk=m.pk)
            if m.status == 'pago':
                continue
            m.status = 'pago'
            m.data_pagamento = data_pagamento
            if notas:
                m.notas = (m.notas + '\n' + notas).strip() if m.notas else notas
            m.save()
            pagas.append(m)
        for lista, vencimento in plano.futuras:
            # O signal pode ter acabado de criar a pendente deste mês: paga ela.
            existente = lista.mensalidades.filter(vencimento=vencimento).first()
            if existente:
                if existente.status != 'pago':
                    existente.status = 'pago'
                    existente.data_pagamento = data_pagamento
                    existente.notas = notas or existente.notas
                    existente.save()
                    pagas.append(existente)
                continue
            pagas.append(Mensalidade.objects.create(
                lista=lista,
                valor=lista.valor_mensalidade,
                vencimento=vencimento,
                referencia=vencimento.strftime('%Y-%m'),
                status='pago',
                data_pagamento=data_pagamento,
                notas=notas or '',
            ))
    return pagas
