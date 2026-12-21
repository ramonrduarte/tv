from django.contrib import admin
from .models import Mensalidade


@admin.register(Mensalidade)
class MensalidadeAdmin(admin.ModelAdmin):
    list_display = ['lista', 'referencia', 'valor', 'vencimento', 'data_pagamento', 'status']
    list_filter = ['status']
    search_fields = ['lista__nome', 'lista__cliente__nome']
    date_hierarchy = 'vencimento'


from .models import Comprovante  # noqa: E402


@admin.register(Comprovante)
class ComprovanteAdmin(admin.ModelAdmin):
    list_display = ['criado_em', 'contato_nome', 'whatsapp', 'valor', 'data_pagamento', 'status']
    list_filter = ['status']
    search_fields = ['contato_nome', 'whatsapp', 'id_transacao', 'pagador_nome']
    filter_horizontal = ['mensalidades']
