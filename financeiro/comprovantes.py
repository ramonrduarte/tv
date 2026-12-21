"""
Recebimento e conferência de comprovantes de pagamento.

Fluxo: o n8n lê o comprovante (imagem ou PDF) enviado no WhatsApp e chama
POST /api/v1/comprovantes/. Aqui o comprovante é guardado, conferido e, se a
baixa automática estiver ligada e tudo bater, baixado. Caso contrário fica
aguardando na tela Mensalidades › Comprovantes.
"""
import unicodedata
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from .baixa import aplicar_baixa, buscar_pagador, listas_da_pessoa, planejar_baixa, so_digitos
from .models import Comprovante


def _sem_acento(texto):
    texto = unicodedata.normalize('NFKD', texto or '')
    return ''.join(c for c in texto if not unicodedata.combining(c)).casefold().strip()


def recebedor_confere(comprovante):
    """True se o recebedor do comprovante é um dos configurados em COMPROVANTE_RECEBEDORES."""
    esperados = settings.COMPROVANTE_RECEBEDORES
    if not esperados:
        return None  # não configurado
    nome = _sem_acento(comprovante.recebedor_nome)
    chave = _sem_acento(comprovante.recebedor_chave)
    doc = so_digitos(comprovante.recebedor_documento)
    for e in esperados:
        e_txt = _sem_acento(e)
        e_dig = so_digitos(e)
        if e_txt and (e_txt == nome or e_txt == chave or (len(e_txt) >= 5 and e_txt in nome)):
            return True
        # CPF/CNPJ costuma vir mascarado (***.456.789-**): confere os dígitos visíveis.
        if e_dig and len(e_dig) >= 11 and doc and len(doc) >= 5 and doc in e_dig:
            return True
        if e_dig and e_dig == so_digitos(comprovante.recebedor_chave):
            return True
    return False


def avaliar(comprovante, pessoa=None):
    """
    Confere o comprovante sem gravar nada. `pessoa` ('p<id>' ou 'c<id>') troca
    a identificação pelo WhatsApp pela pessoa escolhida na tela.
    Devolve (pendencias, nome_pagador, listas, plano). Sem pendências = pode baixar sozinho.
    """
    pendencias = []

    if pessoa:
        nome_pagador, listas = listas_da_pessoa(pessoa)
    else:
        nome_pagador, listas = buscar_pagador(whatsapp=comprovante.whatsapp)
    plano = None
    if not nome_pagador:
        pendencias.append('Pagador não encontrado pelo WhatsApp')
    if comprovante.valor is None or comprovante.valor <= 0:
        pendencias.append('Valor não lido no comprovante')
    elif nome_pagador:
        plano = planejar_baixa(listas, comprovante.valor)
        if not plano.a_pagar and not plano.futuras:
            if plano.restantes:
                pendencias.append('Valor não cobre a mensalidade mais antiga em aberto')
            else:
                pendencias.append('Nenhuma mensalidade em aberto e nada para adiantar')
        elif not plano.fecha_exato:
            if plano.futuras:
                pendencias.append('Sobra valor: pagaria mês adiantado')
            if plano.saldo > 0:
                pendencias.append(f'Sobra R$ {plano.saldo} sem destino')
            if plano.restantes:
                pendencias.append('Pagamento parcial: ficam mensalidades em aberto')

    hoje = timezone.localdate()
    if not comprovante.data_pagamento:
        pendencias.append('Data não lida no comprovante')
    elif comprovante.data_pagamento > hoje:
        pendencias.append('Data no futuro (pode ser agendamento)')
    elif comprovante.data_pagamento < hoje - timedelta(days=settings.COMPROVANTE_DIAS_MAX):
        pendencias.append(f'Comprovante com mais de {settings.COMPROVANTE_DIAS_MAX} dias')

    if not comprovante.id_transacao:
        pendencias.append('Sem ID da transação')

    rec = recebedor_confere(comprovante)
    if rec is None:
        pendencias.append('Recebedor não conferido (COMPROVANTE_RECEBEDORES vazio)')
    elif not rec:
        pendencias.append('Recebedor diferente do esperado')

    if comprovante.dados_extraidos.get('agendamento'):
        pendencias.append('Comprovante de agendamento, não de pagamento')

    return pendencias, nome_pagador, listas, plano


def _texto_nota(comprovante, extra=''):
    url = settings.URL_PUBLICA.rstrip('/') + reverse('financeiro:comprovante', args=[comprovante.pk])
    valor = f'R$ {comprovante.valor}' if comprovante.valor is not None else 'valor não lido'
    data = comprovante.data_pagamento.strftime('%d/%m/%Y') if comprovante.data_pagamento else 'sem data'
    if comprovante.status == 'baixado':
        refs = ', '.join(
            f'{m.lista.nome} {m.vencimento:%m/%Y}' for m in comprovante.mensalidades.select_related('lista')
        )
        cab = f'✅ Baixa feita no IPTV: {valor} de {data}\n{refs}'
        if comprovante.pagador_identificado:
            from .baixa import buscar_pagador, mensalidades_em_aberto
            _, listas = buscar_pagador(whatsapp=comprovante.whatsapp)
            abertas = mensalidades_em_aberto(listas) if listas is not None else []
            if abertas:
                cab += '\nContinua em aberto: ' + ', '.join(
                    f'{m.lista.nome} {m.vencimento:%m/%Y} (R$ {m.valor})' for m in abertas)
    elif comprovante.status == 'rejeitado':
        cab = f'⛔ Comprovante não baixado: {comprovante.motivo}'
    else:
        cab = f'🕒 Comprovante {valor} de {data} aguardando conferência:\n- ' + comprovante.motivo.replace('\n', '\n- ')
    return f'{cab}{extra}\n{url}'


def registrar(dados):
    """
    Guarda o comprovante e tenta a baixa. `dados` vem validado do serializer.
    Devolve (comprovante, novo: bool, nota: str).
    """
    mensagem_id = dados.get('mensagem_id') or None
    if mensagem_id:
        existente = Comprovante.objects.filter(mensagem_id=mensagem_id).first()
        if existente:  # o n8n repetiu o mesmo webhook
            return existente, False, _texto_nota(existente)

    leitura = dados.get('dados_extraidos') or {}
    campos = dict(
        whatsapp=dados.get('whatsapp', ''),
        contato_nome=dados.get('contato_nome', ''),
        conversa_id=str(dados.get('conversa_id') or ''),
        mensagem_id=mensagem_id,
        anexo_url=dados.get('anexo_url', ''),
        arquivo_hash=dados.get('arquivo_hash') or None,
        valor=dados.get('valor'),
        data_pagamento=dados.get('data_pagamento'),
        id_transacao=(dados.get('id_transacao') or '').strip() or None,
        tipo=dados.get('tipo', ''),
        pagador_nome=dados.get('pagador_nome', ''),
        pagador_documento=dados.get('pagador_documento', ''),
        recebedor_nome=dados.get('recebedor_nome', ''),
        recebedor_documento=dados.get('recebedor_documento', ''),
        recebedor_chave=dados.get('recebedor_chave', ''),
        banco=dados.get('banco', ''),
        dados_extraidos=leitura,
    )

    # Mesmo comprovante já enviado antes (mesma transação ou mesmo arquivo)?
    anterior = None
    if campos['id_transacao']:
        anterior = Comprovante.objects.filter(id_transacao=campos['id_transacao']).first()
    if not anterior and campos['arquivo_hash']:
        anterior = Comprovante.objects.filter(arquivo_hash=campos['arquivo_hash']).first()
    if anterior:
        campos['dados_extraidos'] = {**leitura, 'id_transacao': campos['id_transacao'],
                                     'arquivo_hash': campos['arquivo_hash']}
        campos['id_transacao'] = None
        campos['arquivo_hash'] = None
        c = Comprovante.objects.create(
            status='rejeitado',
            motivo=f'Comprovante repetido: já recebido em {timezone.localtime(anterior.criado_em):%d/%m/%Y %H:%M} '
                   f'(nº {anterior.pk}, {anterior.get_status_display().lower()})',
            **campos,
        )
        return c, True, _texto_nota(c)

    if leitura.get('eh_comprovante') is False:
        c = Comprovante.objects.create(status='rejeitado', motivo='O arquivo não é um comprovante de pagamento', **campos)
        return c, True, _texto_nota(c)

    try:
        with transaction.atomic():
            c = Comprovante.objects.create(**campos)
    except IntegrityError:
        # Corrida com outro envio igual: devolve o que ganhou.
        c = (Comprovante.objects.filter(mensagem_id=mensagem_id).first()
             or Comprovante.objects.filter(id_transacao=campos['id_transacao']).first()
             or Comprovante.objects.filter(arquivo_hash=campos['arquivo_hash']).first())
        return c, False, _texto_nota(c)

    pendencias, nome_pagador, listas, plano = avaliar(c)
    c.pagador_identificado = nome_pagador or ''

    if not pendencias and settings.COMPROVANTE_BAIXA_AUTOMATICA:
        pagas = aplicar_baixa(plano, c.data_pagamento, notas=f'Comprovante nº {c.pk} (automático)')
        c.status = 'baixado'
        c.motivo = 'Baixa automática: tudo conferiu'
        c.decidido_em = timezone.now()
        c.save()
        c.mensalidades.set(pagas)
    else:
        if not pendencias:
            pendencias = ['Tudo conferiu; baixa automática desligada']
        c.motivo = '\n'.join(pendencias)
        c.save()
    return c, True, _texto_nota(c)


def aprovar(comprovante, usuario, mensalidades_ids, incluir_futuras=False, pessoa=None):
    """Baixa manual pela tela de conferência. Devolve as mensalidades pagas."""
    from .baixa import PlanoBaixa
    from .models import Mensalidade

    _, nome_pagador, listas, plano = avaliar(comprovante, pessoa=pessoa)
    escolhidas = list(
        Mensalidade.objects.filter(pk__in=mensalidades_ids, status__in=['pendente', 'atrasado'])
        .select_related('lista').order_by('vencimento')
    )
    plano_final = PlanoBaixa(valor=comprovante.valor or Decimal('0'), a_pagar=escolhidas)
    if incluir_futuras and plano and plano.futuras:
        plano_final.futuras = plano.futuras
    data = comprovante.data_pagamento or timezone.localdate()
    with transaction.atomic():
        pagas = aplicar_baixa(plano_final, data, notas=f'Comprovante nº {comprovante.pk}')
        comprovante.status = 'baixado'
        comprovante.motivo = (comprovante.motivo + f'\nAprovado manualmente por {usuario}').strip()
        comprovante.decidido_por = usuario
        comprovante.decidido_em = timezone.now()
        if nome_pagador:
            comprovante.pagador_identificado = nome_pagador
        comprovante.save()
        comprovante.mensalidades.add(*pagas)
    return pagas


def rejeitar(comprovante, usuario, motivo):
    comprovante.status = 'rejeitado'
    comprovante.motivo = (comprovante.motivo + f'\nRejeitado por {usuario}: {motivo or "sem motivo"}').strip()
    comprovante.decidido_por = usuario
    comprovante.decidido_em = timezone.now()
    comprovante.save()
