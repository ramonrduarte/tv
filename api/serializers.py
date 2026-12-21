from rest_framework import serializers
from clientes.models import Cliente, Pagador
from listas.models import ListaCanais, ListaApp, AppIPTV
from financeiro.models import Mensalidade


class AppIPTVSerializer(serializers.ModelSerializer):
    class Meta:
        model = AppIPTV
        fields = ['id', 'nome']


class ListaAppSerializer(serializers.ModelSerializer):
    app_nome = serializers.CharField(source='app.nome', read_only=True)

    class Meta:
        model = ListaApp
        fields = ['id', 'app_nome', 'usuario_app', 'device_id']


class ListaCanaisResumoSerializer(serializers.ModelSerializer):
    status_pagamento = serializers.SerializerMethodField()
    dns = serializers.SerializerMethodField()
    data_vencimento = serializers.SerializerMethodField()

    class Meta:
        model = ListaCanais
        fields = ['id', 'nome', 'usuario', 'num_telas', 'dns', 'valor_mensalidade',
                  'data_ativacao', 'data_vencimento', 'ultima_atualizacao', 'ativa', 'status_pagamento']

    def get_status_pagamento(self, obj):
        return obj.status_pagamento()

    def get_dns(self, obj):
        return obj.dns_efetivo

    def get_data_vencimento(self, obj):
        proxima = obj.proxima_data_vencimento()
        return proxima.isoformat() if proxima else None


class ClienteSerializer(serializers.ModelSerializer):
    listas = ListaCanaisResumoSerializer(many=True, read_only=True)

    class Meta:
        model = Cliente
        fields = ['id', 'nome', 'whatsapp', 'ativo', 'listas']


class MensalidadeSerializer(serializers.ModelSerializer):
    lista_nome = serializers.CharField(source='lista.nome', read_only=True)
    cliente_nome = serializers.CharField(source='lista.cliente.nome', read_only=True)
    pagador_nome = serializers.SerializerMethodField()

    class Meta:
        model = Mensalidade
        fields = ['id', 'lista', 'lista_nome', 'cliente_nome', 'pagador_nome',
                  'valor', 'vencimento', 'data_pagamento', 'status', 'notas']
        read_only_fields = ['id']

    def get_pagador_nome(self, obj):
        if obj.lista.pagador:
            return obj.lista.pagador.nome
        return obj.lista.cliente.nome


class RegistrarPagamentoSerializer(serializers.Serializer):
    lista_id = serializers.IntegerField()
    data_pagamento = serializers.DateField(required=False)
    notas = serializers.CharField(required=False, allow_blank=True)


class PagamentoAvulsoSerializer(serializers.Serializer):
    """Pagamento distribuído por valor — cobre múltiplas listas/meses automaticamente."""
    whatsapp = serializers.CharField(required=False, allow_blank=True,
                                     help_text='WhatsApp do pagador ou cliente')
    nome = serializers.CharField(required=False, allow_blank=True,
                                 help_text='Nome do pagador ou cliente (busca parcial)')
    valor = serializers.DecimalField(max_digits=10, decimal_places=2,
                                     help_text='Valor total enviado (R$)')
    data_pagamento = serializers.DateField(required=False,
                                           help_text='Data do pagamento (padrão: hoje)')
    notas = serializers.CharField(required=False, allow_blank=True,
                                  help_text='Observação (ex: Pix, Transferência)')

    def validate(self, data):
        if not data.get('whatsapp') and not data.get('nome'):
            raise serializers.ValidationError('Informe whatsapp ou nome do pagador.')
        if data.get('valor', 0) <= 0:
            raise serializers.ValidationError('O valor deve ser maior que zero.')
        return data


class ComprovanteSerializer(serializers.Serializer):
    """Comprovante lido pelo n8n. Só valor e data importam para a baixa; o resto ajuda a conferir."""
    whatsapp = serializers.CharField(required=False, allow_blank=True, max_length=30)
    contato_nome = serializers.CharField(required=False, allow_blank=True, max_length=200)
    conversa_id = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=50)
    mensagem_id = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=50)
    anexo_url = serializers.URLField(required=False, allow_blank=True, max_length=1000)
    arquivo_hash = serializers.RegexField(r'^[0-9a-fA-F]{64}$', required=False, allow_blank=True, allow_null=True)
    valor = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, allow_null=True)
    data_pagamento = serializers.DateField(required=False, allow_null=True)
    id_transacao = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=100)
    tipo = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=30, default='')
    pagador_nome = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=200, default='')
    pagador_documento = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=30, default='')
    recebedor_nome = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=200, default='')
    recebedor_documento = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=30, default='')
    recebedor_chave = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=200, default='')
    banco = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=100, default='')
    dados_extraidos = serializers.JSONField(required=False, default=dict)

    def validate(self, data):
        # O modelo de IA manda null em campo que não achou: vira texto vazio.
        for campo in ('tipo', 'pagador_nome', 'pagador_documento', 'recebedor_nome',
                      'recebedor_documento', 'recebedor_chave', 'banco'):
            if data.get(campo) is None:
                data[campo] = ''
        if data.get('arquivo_hash'):
            data['arquivo_hash'] = data['arquivo_hash'].lower()
        if not data.get('whatsapp') and not data.get('mensagem_id'):
            raise serializers.ValidationError('Informe whatsapp ou mensagem_id.')
        return data
