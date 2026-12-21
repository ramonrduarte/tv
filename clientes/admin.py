from django.contrib import admin
from .models import Cliente, Pagador


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    list_display = ['nome', 'whatsapp', 'ativo', 'criado_em']
    list_filter = ['ativo']
    search_fields = ['nome', 'whatsapp']


@admin.register(Pagador)
class PagadorAdmin(admin.ModelAdmin):
    list_display = ['nome', 'whatsapp', 'criado_em']
    search_fields = ['nome', 'whatsapp']


from .models import NumeroPagamento  # noqa: E402


@admin.register(NumeroPagamento)
class NumeroPagamentoAdmin(admin.ModelAdmin):
    list_display = ['whatsapp', 'nome', 'pagador', 'cliente', 'criado_em']
    search_fields = ['whatsapp', 'nome', 'pagador__nome', 'cliente__nome']
