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


def mesmo_numero(a, b):
    ca, cb = numero_canonico(a), numero_canonico(b)
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    # Compatível com a busca antiga, para números cadastrados sem DDD.
    da, db = so_digitos(a), so_digitos(b)
    return len(da) >= 8 and len(db) >= 8 and (da.endswith(db) or db.endswith(da))


def buscar_pagador(whatsapp=None, nome=None):
    """
    Identifica quem está pagando e devolve (nome_exibicao, listas_ativas).
    Procura primeiro em Pagador e depois em Cliente (quem paga as próprias
    listas). Devolve (None, None) se não achar.
    """
    from clientes.models import Cliente, Pagador
    from listas.models import ListaCanais

    if whatsapp:
        for p in Pagador.objects.exclude(whatsapp=''):
            if mesmo_numero(p.whatsapp, whatsapp):
                return p.nome, ListaCanais.objects.filter(ativa=True, pagador=p)
        for c in Cliente.objects.filter(ativo=True):
            if mesmo_numero(c.whatsapp, whatsapp):
                return c.nome, ListaCanais.objects.filter(ativa=True, cliente=c, pagador__isnull=True)

    if nome:
        nome_q = nome.strip()
        p = (Pagador.objects.filter(nome__iexact=nome_q).first()
             or Pagador.objects.filter(nome__icontains=nome_q).first())
        if p:
            return p.nome, ListaCanais.objects.filter(ativa=True, pagador=p)
        c = (Cliente.objects.filter(nome__iexact=nome_q, ativo=True).first()
             or Cliente.objects.filter(nome__icontains=nome_q, ativo=True).first())
        if c:
            return c.nome, ListaCanais.objects.filter(ativa=True, cliente=c, pagador__isnull=True)

    return None, None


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
    mensalidades em aberto foram cobertas.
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
        for lista in listas:
            if not lista.data_ativacao or lista.valor_mensalidade <= 0:
                continue
            ultima = lista.mensalidades.order_by('-vencimento').first()
            proximo = add_one_month(ultima.vencimento) if ultima else lista.data_ativacao
            while saldo >= lista.valor_mensalidade:
                if lista.mensalidades.filter(vencimento=proximo).exists():
                    break
                plano.futuras.append((lista, proximo))
                saldo -= lista.valor_mensalidade
                proximo = add_one_month(proximo)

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
