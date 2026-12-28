from decimal import Decimal
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from django.conf import settings
from django.utils import timezone

from clientes.models import Cliente, Pagador
from listas.models import ListaCanais
from financeiro.models import Mensalidade
from financeiro.baixa import aplicar_baixa, buscar_pagador, mesmo_numero, planejar_baixa, so_digitos
from financeiro import comprovantes
from clientes.chatwoot import numeros_do_iptv
from .serializers import (
    ClienteSerializer, ListaCanaisResumoSerializer,
    MensalidadeSerializer, RegistrarPagamentoSerializer,
    PagamentoAvulsoSerializer, ComprovanteSerializer,
)


class WhatsAppTokenPermission:
    """Valida token fixo para o agente WhatsApp."""
    def has_permission(self, request):
        token = request.headers.get('X-Api-Token', '')
        expected = settings.API_TOKEN_WHATSAPP
        return expected and token == expected


def _normalizar_whatsapp(numero):
    return so_digitos(numero)


def _buscar_pagador(whatsapp=None, nome=None):
    """Ver financeiro.baixa.buscar_pagador (aceita número com ou sem o nono dígito)."""
    return buscar_pagador(whatsapp=whatsapp, nome=nome)


# ---------------------------------------------------------------------------
# Endpoints existentes
# ---------------------------------------------------------------------------

class ClientePorWhatsAppView(APIView):
    """Busca cliente pelo número de WhatsApp."""
    permission_classes = []

    def get(self, request):
        if not WhatsAppTokenPermission().has_permission(request):
            return Response({'erro': 'Token inválido'}, status=status.HTTP_403_FORBIDDEN)

        whatsapp = request.query_params.get('whatsapp', '').strip()
        if not whatsapp:
            return Response({'erro': 'Parâmetro whatsapp é obrigatório'}, status=status.HTTP_400_BAD_REQUEST)

        encontrado = next(
            (c for c in Cliente.objects.filter(ativo=True) if mesmo_numero(c.whatsapp, whatsapp)), None
        )

        if not encontrado:
            return Response({'erro': 'Cliente não encontrado'}, status=status.HTTP_404_NOT_FOUND)

        serializer = ClienteSerializer(encontrado)
        return Response(serializer.data)


class ListasPorWhatsAppView(APIView):
    """Retorna listas ativas de um cliente pelo WhatsApp."""
    permission_classes = []

    def get(self, request):
        if not WhatsAppTokenPermission().has_permission(request):
            return Response({'erro': 'Token inválido'}, status=status.HTTP_403_FORBIDDEN)

        whatsapp = request.query_params.get('whatsapp', '').strip()
        if not whatsapp:
            return Response({'erro': 'Parâmetro whatsapp é obrigatório'}, status=status.HTTP_400_BAD_REQUEST)

        encontrado = next(
            (c for c in Cliente.objects.filter(ativo=True) if mesmo_numero(c.whatsapp, whatsapp)), None
        )

        if not encontrado:
            return Response({'erro': 'Cliente não encontrado'}, status=status.HTTP_404_NOT_FOUND)

        listas = ListaCanais.objects.filter(cliente=encontrado, ativa=True)
        serializer = ListaCanaisResumoSerializer(listas, many=True)
        return Response({
            'cliente': encontrado.nome,
            'whatsapp': encontrado.whatsapp,
            'listas': serializer.data,
        })


class RegistrarPagamentoView(APIView):
    """Registra pagamento de uma mensalidade específica (por lista_id)."""
    permission_classes = []

    def post(self, request):
        if not WhatsAppTokenPermission().has_permission(request):
            return Response({'erro': 'Token inválido'}, status=status.HTTP_403_FORBIDDEN)

        serializer = RegistrarPagamentoSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        lista_id = serializer.validated_data['lista_id']
        data_pagamento = serializer.validated_data.get('data_pagamento', timezone.now().date())
        notas = serializer.validated_data.get('notas', '')

        try:
            lista = ListaCanais.objects.get(pk=lista_id)
        except ListaCanais.DoesNotExist:
            return Response({'erro': 'Lista não encontrada'}, status=status.HTTP_404_NOT_FOUND)

        mensalidade = (
            Mensalidade.objects
            .filter(lista=lista, status__in=['pendente', 'atrasado'])
            .order_by('vencimento')
            .first()
        )

        if not mensalidade:
            return Response(
                {'erro': 'Nenhuma mensalidade pendente encontrada para esta lista'},
                status=status.HTTP_404_NOT_FOUND
            )

        mensalidade.status = 'pago'
        mensalidade.data_pagamento = data_pagamento
        if notas:
            mensalidade.notas = notas
        mensalidade.save()

        return Response({
            'sucesso': True,
            'mensagem': f'Pagamento de {mensalidade.vencimento} registrado para {lista.cliente.nome}',
            'mensalidade': MensalidadeSerializer(mensalidade).data,
        })


class StatusMensalidadesView(APIView):
    """Retorna status das mensalidades de um cliente."""
    permission_classes = []

    def get(self, request):
        if not WhatsAppTokenPermission().has_permission(request):
            return Response({'erro': 'Token inválido'}, status=status.HTTP_403_FORBIDDEN)

        whatsapp = request.query_params.get('whatsapp', '').strip()
        if not whatsapp:
            return Response({'erro': 'Parâmetro whatsapp é obrigatório'}, status=status.HTTP_400_BAD_REQUEST)

        encontrado = next(
            (c for c in Cliente.objects.filter(ativo=True) if mesmo_numero(c.whatsapp, whatsapp)), None
        )

        if not encontrado:
            return Response({'erro': 'Cliente não encontrado'}, status=status.HTTP_404_NOT_FOUND)

        resultado = []
        for lista in encontrado.listas.filter(ativa=True):
            ultima = lista.mensalidades.order_by('-vencimento').first()
            resultado.append({
                'lista_id': lista.id,
                'lista_nome': lista.nome,
                'status': lista.status_pagamento(),
                'ultima_mensalidade': MensalidadeSerializer(ultima).data if ultima else None,
            })

        return Response({
            'cliente': encontrado.nome,
            'listas': resultado,
        })


# ---------------------------------------------------------------------------
# Novos endpoints — pagamento por valor (múltiplas listas/meses)
# ---------------------------------------------------------------------------

class PendenciasView(APIView):
    """
    Retorna todas as mensalidades pendentes/atrasadas de um pagador.
    Usado pelo agente antes de registrar o pagamento.

    GET /api/pendencias/?whatsapp=5511...
    GET /api/pendencias/?nome=Raquel
    """
    permission_classes = []

    def get(self, request):
        if not WhatsAppTokenPermission().has_permission(request):
            return Response({'erro': 'Token inválido'}, status=status.HTTP_403_FORBIDDEN)

        whatsapp = request.query_params.get('whatsapp', '').strip()
        nome = request.query_params.get('nome', '').strip()

        if not whatsapp and not nome:
            return Response(
                {'erro': 'Informe whatsapp ou nome do pagador'},
                status=status.HTTP_400_BAD_REQUEST
            )

        nome_exibicao, listas = _buscar_pagador(whatsapp=whatsapp or None, nome=nome or None)

        if not nome_exibicao:
            return Response({'erro': 'Pagador não encontrado'}, status=status.HTTP_404_NOT_FOUND)

        mensalidades = (
            Mensalidade.objects
            .filter(lista__in=listas, status__in=['pendente', 'atrasado'])
            .select_related('lista__cliente')
            .order_by('vencimento')
        )

        total_pendente = sum(m.valor for m in mensalidades)

        return Response({
            'pagador': nome_exibicao,
            'total_pendente': str(total_pendente),
            'quantidade': mensalidades.count(),
            'mensalidades': MensalidadeSerializer(mensalidades, many=True).data,
        })


class PagamentoAvulsoView(APIView):
    """
    Registra pagamento por valor, distribuindo automaticamente
    pelas mensalidades mais antigas do pagador.

    Exemplo: pagador envia R$100 → cobre múltiplas listas/meses.
    O valor é aplicado às mensalidades mais antigas primeiro.
    Se sobrar troco (valor > total devido), é informado no retorno.

    POST /api/pagamento-avulso/
    {
      "whatsapp": "5511999999999",   // OU
      "nome": "Raquel",
      "valor": 100.00,
      "data_pagamento": "2026-03-30",  // opcional
      "notas": "Pix recebido"          // opcional
    }
    """
    permission_classes = []

    def post(self, request):
        if not WhatsAppTokenPermission().has_permission(request):
            return Response({'erro': 'Token inválido'}, status=status.HTTP_403_FORBIDDEN)

        serializer = PagamentoAvulsoSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        dados = serializer.validated_data
        data_pagamento = dados.get('data_pagamento', timezone.now().date())
        notas = dados.get('notas', '')
        valor_enviado = Decimal(str(dados['valor']))

        nome_exibicao, listas = _buscar_pagador(
            whatsapp=dados.get('whatsapp') or None,
            nome=dados.get('nome') or None,
        )

        if not nome_exibicao:
            return Response({'erro': 'Pagador não encontrado'}, status=status.HTTP_404_NOT_FOUND)

        plano = planejar_baixa(listas, valor_enviado)

        if not plano.a_pagar and not plano.restantes:
            # Sem nada em aberto não adianta meses (mesmo comportamento de antes).
            return Response({
                'pagador': nome_exibicao,
                'aviso': 'Nenhuma mensalidade pendente encontrada.',
                'valor_enviado': str(valor_enviado),
            }, status=status.HTTP_200_OK)

        pagas = aplicar_baixa(plano, data_pagamento, notas=notas)
        saldo = plano.saldo
        ainda_pendentes = plano.restantes
        total_pago = valor_enviado - saldo

        resposta = {
            'pagador': nome_exibicao,
            'valor_enviado': str(valor_enviado),
            'total_pago': str(total_pago),
            'mensalidades_pagas': MensalidadeSerializer(pagas, many=True).data,
        }

        if saldo > 0 and not ainda_pendentes:
            resposta['troco'] = str(saldo)
            resposta['aviso'] = f'Valor enviado excede o total. Troco: R$ {saldo}'
        elif saldo > 0:
            resposta['saldo_nao_aplicado'] = str(saldo)
            resposta['aviso'] = (f'R$ {saldo} não cobre a próxima mensalidade em aberto '
                                 f'e não foi aplicado.')

        if ainda_pendentes:
            total_restante = sum(m.valor for m in ainda_pendentes)
            resposta['pendente_restante'] = str(total_restante)
            resposta['mensalidades_pendentes_restantes'] = MensalidadeSerializer(
                ainda_pendentes, many=True
            ).data

        return Response(resposta, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Comprovantes recebidos pelo WhatsApp (n8n)
# ---------------------------------------------------------------------------

class ComprovanteView(APIView):
    """
    Recebe um comprovante já lido pelo n8n, guarda, confere e (se permitido) dá baixa.
    O mesmo comprovante (mesma mensagem, mesmo ID de transação ou mesmo arquivo)
    nunca dá baixa duas vezes.

    POST /api/v1/comprovantes/
    {
      "whatsapp": "5511999999999", "contato_nome": "Fulano",
      "conversa_id": 123, "mensagem_id": 456,
      "anexo_url": "https://...", "arquivo_hash": "<sha256>",
      "valor": 35.00, "data_pagamento": "2026-12-20",
      "id_transacao": "E000...", "tipo": "pix",
      "pagador_nome": "...", "pagador_documento": "...",
      "recebedor_nome": "...", "recebedor_documento": "...", "recebedor_chave": "...",
      "banco": "...", "dados_extraidos": {...leitura completa...}
    }
    Resposta: {"id", "status", "novo", "pagador_identificado", "mensalidades", "nota"}
    A "nota" é o texto para a nota privada na conversa.
    """
    permission_classes = []

    def post(self, request):
        if not WhatsAppTokenPermission().has_permission(request):
            return Response({'erro': 'Token inválido'}, status=status.HTTP_403_FORBIDDEN)

        serializer = ComprovanteSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        c, novo, nota = comprovantes.registrar(serializer.validated_data)
        return Response({
            'id': c.pk,
            'status': c.status,
            'novo': novo,
            'pagador_identificado': c.pagador_identificado,
            'motivo': c.motivo,
            'mensalidades': MensalidadeSerializer(
                c.mensalidades.select_related('lista__cliente', 'lista__pagador'), many=True
            ).data,
            'nota': nota,
        }, status=status.HTTP_201_CREATED if novo else status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Contatos (só leitura)
# ---------------------------------------------------------------------------

class ContatosIPTVView(APIView):
    """
    GET /api/v1/contatos/
    Números de WhatsApp de quem tem lista ativa (cliente, pagador e números
    extras de pagamento), já reduzidos a DDD + 8 dígitos.
    Resposta: {"total": N, "contatos": [{"numero": "1187654321", "nome": "..."}]}
    """
    permission_classes = []

    def get(self, request):
        if not WhatsAppTokenPermission().has_permission(request):
            return Response({'erro': 'Token inválido'}, status=status.HTTP_403_FORBIDDEN)
        numeros = numeros_do_iptv()
        contatos = [{'numero': n, 'nome': nome} for n, nome in sorted(numeros.items(), key=lambda x: x[1])]
        return Response({'total': len(contatos), 'contatos': contatos})
