from django.db import models
from django.utils import timezone


class Mensalidade(models.Model):
    STATUS_CHOICES = [
        ('pendente', 'Pendente'),
        ('pago', 'Pago'),
        ('atrasado', 'Atrasado'),
        ('cancelado', 'Cancelado'),
    ]

    lista = models.ForeignKey(
        'listas.ListaCanais', on_delete=models.CASCADE,
        related_name='mensalidades', verbose_name='Lista de Canais'
    )
    valor = models.DecimalField('Valor (R$)', max_digits=10, decimal_places=2)
    vencimento = models.DateField('Vencimento')
    data_pagamento = models.DateField('Data do Pagamento', null=True, blank=True)
    status = models.CharField('Status', max_length=20, choices=STATUS_CHOICES, default='pendente')
    referencia = models.CharField('Referência', max_length=7, blank=True, help_text='Formato: YYYY-MM')
    notas = models.TextField('Observações', blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Mensalidade'
        verbose_name_plural = 'Mensalidades'
        ordering = ['-vencimento']

    def __str__(self):
        return f'{self.lista.nome} — {self.referencia} ({self.get_status_display()})'

    def save(self, *args, **kwargs):
        if not self.referencia:
            self.referencia = self.vencimento.strftime('%Y-%m')
        # Auto-marca como atrasado se venceu sem pagamento
        if self.status == 'pendente' and self.vencimento < timezone.now().date():
            self.status = 'atrasado'
        super().save(*args, **kwargs)

    @property
    def status_cor(self):
        mapa = {
            'pago': 'green',
            'pendente': 'yellow',
            'atrasado': 'red',
            'cancelado': 'gray',
        }
        return mapa.get(self.status, 'gray')


class Comprovante(models.Model):
    """
    Comprovante de pagamento recebido pelo WhatsApp (Chatwoot → n8n → API).
    Guarda o que foi lido do arquivo e a decisão tomada, e impede que o mesmo
    comprovante dê baixa duas vezes.
    """
    STATUS_CHOICES = [
        ('aguardando', 'Aguardando conferência'),
        ('baixado', 'Baixado'),
        ('rejeitado', 'Rejeitado'),
    ]

    status = models.CharField('Situação', max_length=20, choices=STATUS_CHOICES, default='aguardando')
    motivo = models.TextField('Motivo / observação', blank=True)

    # Origem
    whatsapp = models.CharField('WhatsApp do remetente', max_length=30, blank=True)
    contato_nome = models.CharField('Nome no WhatsApp', max_length=200, blank=True)
    conversa_id = models.CharField('Conversa no Chatwoot', max_length=50, blank=True)
    mensagem_id = models.CharField('Mensagem no Chatwoot', max_length=50, blank=True, null=True, unique=True)
    anexo_url = models.URLField('Arquivo', max_length=1000, blank=True)
    arquivo_hash = models.CharField('SHA-256 do arquivo', max_length=64, blank=True, null=True, unique=True)

    # Lido do comprovante
    valor = models.DecimalField('Valor (R$)', max_digits=10, decimal_places=2, null=True, blank=True)
    data_pagamento = models.DateField('Data do pagamento', null=True, blank=True)
    id_transacao = models.CharField('ID da transação / E2E', max_length=100, blank=True, null=True, unique=True)
    tipo = models.CharField('Tipo', max_length=30, blank=True)
    pagador_nome = models.CharField('Pagador no comprovante', max_length=200, blank=True)
    pagador_documento = models.CharField('CPF/CNPJ do pagador', max_length=30, blank=True)
    recebedor_nome = models.CharField('Recebedor no comprovante', max_length=200, blank=True)
    recebedor_documento = models.CharField('CPF/CNPJ do recebedor', max_length=30, blank=True)
    recebedor_chave = models.CharField('Chave Pix do recebedor', max_length=200, blank=True)
    banco = models.CharField('Banco', max_length=100, blank=True)
    dados_extraidos = models.JSONField('Leitura completa', default=dict, blank=True)

    # Identificação e baixa
    pagador_identificado = models.CharField('Pagador no sistema', max_length=200, blank=True)
    mensalidades = models.ManyToManyField(Mensalidade, blank=True, related_name='comprovantes')
    decidido_por = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    decidido_em = models.DateTimeField(null=True, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Comprovante'
        verbose_name_plural = 'Comprovantes'
        ordering = ['-criado_em']

    def __str__(self):
        return f'{self.contato_nome or self.whatsapp} — R$ {self.valor} ({self.get_status_display()})'
