from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.shortcuts import render, get_object_or_404, redirect
from django.views.generic import ListView, CreateView, UpdateView
from django.urls import reverse_lazy, reverse
from django.utils import timezone
from datetime import date

from .models import Mensalidade
from .forms import MensalidadeForm
from listas.models import ListaCanais


class MensalidadeListView(LoginRequiredMixin, ListView):
    model = Mensalidade
    template_name = 'financeiro/lista.html'
    context_object_name = 'mensalidades'
    paginate_by = 30

    SORT_FIELDS = {
        'cliente': 'lista__cliente__nome',
        'lista': 'lista__nome',
        'vencimento': 'vencimento',
        'pagamento': 'data_pagamento',
        'valor': 'valor',
        'status': 'status',
    }

    def get_queryset(self):
        hoje = timezone.now().date()
        # Atualiza pendentes vencidas
        Mensalidade.objects.filter(status='pendente', vencimento__lt=hoje).update(status='atrasado')

        qs = Mensalidade.objects.select_related('lista__cliente', 'lista__servidor', 'lista__pagador')
        status = self.request.GET.get('status', '')
        q = self.request.GET.get('q', '')
        mes = self.request.GET.get('mes', '')

        if status:
            qs = qs.filter(status=status)
        if q:
            qs = (
                qs.filter(lista__cliente__nome__icontains=q)
                | Mensalidade.objects.filter(lista__nome__icontains=q)
                | Mensalidade.objects.filter(lista__pagador__nome__icontains=q)
            )
        if mes:
            qs = qs.filter(referencia=mes)

        sort = self.request.GET.get('sort', 'vencimento')
        direction = self.request.GET.get('dir', 'asc')
        orm_field = self.SORT_FIELDS.get(sort, 'vencimento')
        if direction == 'desc':
            orm_field = '-' + orm_field

        return qs.distinct().order_by(orm_field)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['status_filtro'] = self.request.GET.get('status', '')
        ctx['q'] = self.request.GET.get('q', '')
        ctx['mes'] = self.request.GET.get('mes', '')
        ctx['status_choices'] = Mensalidade.STATUS_CHOICES
        from django.db.models import Count
        contagem = dict(Mensalidade.objects.values_list('status').annotate(n=Count('id')))
        ctx['abas_status'] = [('', 'Todas', sum(contagem.values()))] + [
            (val, nome, contagem.get(val, 0)) for val, nome in Mensalidade.STATUS_CHOICES]
        ctx['sort'] = self.request.GET.get('sort', 'vencimento')
        ctx['sort_dir'] = self.request.GET.get('dir', 'desc')
        return ctx


class MensalidadeCreateView(LoginRequiredMixin, CreateView):
    model = Mensalidade
    form_class = MensalidadeForm
    template_name = 'financeiro/form.html'
    success_url = reverse_lazy('financeiro:lista')

    def get_initial(self):
        initial = super().get_initial()
        lista_id = self.request.GET.get('lista')
        if lista_id:
            try:
                lista = ListaCanais.objects.get(pk=lista_id)
                initial['lista'] = lista
                initial['valor'] = lista.valor_mensalidade
            except ListaCanais.DoesNotExist:
                pass
        return initial

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = 'Registrar Mensalidade'
        ctx['btn_label'] = 'Registrar'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Mensalidade registrada!')
        return super().form_valid(form)

    def get_success_url(self):
        lista_id = self.object.lista.pk
        return reverse('listas:detalhe', kwargs={'pk': lista_id})


class MensalidadeUpdateView(LoginRequiredMixin, UpdateView):
    model = Mensalidade
    form_class = MensalidadeForm
    template_name = 'financeiro/form.html'
    success_url = reverse_lazy('financeiro:lista')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = f'Editar Mensalidade — {self.object.referencia}'
        ctx['btn_label'] = 'Salvar'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Mensalidade atualizada!')
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('listas:detalhe', kwargs={'pk': self.object.lista.pk})


@login_required
def mensalidade_pagar(request, pk):
    """Marca uma mensalidade como paga, aceitando data customizada via POST."""
    mensalidade = get_object_or_404(Mensalidade, pk=pk)
    if request.method == 'POST':
        data_str = request.POST.get('data_pagamento', '')
        try:
            from datetime import datetime
            data_pg = datetime.strptime(data_str, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            data_pg = timezone.now().date()
        mensalidade.status = 'pago'
        mensalidade.data_pagamento = data_pg
        mensalidade.save()  # signal gera a próxima automaticamente
        messages.success(request, f'Pagamento de {mensalidade.referencia} registrado!')
    return redirect(request.POST.get('next', reverse('financeiro:lista')))


@login_required
def mensalidade_excluir(request, pk):
    mensalidade = get_object_or_404(Mensalidade, pk=pk)
    lista_pk = mensalidade.lista.pk
    if request.method == 'POST':
        mensalidade.delete()
        messages.success(request, 'Mensalidade excluída!')
    return redirect(reverse('listas:detalhe', kwargs={'pk': lista_pk}))


@login_required
def pagar_lote(request):
    if request.method == 'POST':
        ids = request.POST.getlist('ids')
        if ids:
            hoje = timezone.now().date()
            atualizadas = Mensalidade.objects.filter(pk__in=ids).exclude(status='pago')
            total = atualizadas.update(status='pago', data_pagamento=hoje)
            messages.success(request, f'{total} mensalidade(s) marcada(s) como pagas!')
        else:
            messages.warning(request, 'Nenhuma mensalidade selecionada.')
    return redirect(request.POST.get('next', reverse('financeiro:lista')))


@login_required
def visao_geral(request):
    """Painel matricial: linhas = listas ativas, colunas = últimos 6 meses."""
    hoje = date.today()

    # Monta lista dos últimos 6 meses (mais antigo → mais recente)
    meses = []
    for i in range(5, -1, -1):
        ano = hoje.year
        mes = hoje.month - i
        while mes <= 0:
            mes += 12
            ano -= 1
        meses.append((ano, mes, date(ano, mes, 1).strftime('%b/%y')))

    listas = (
        ListaCanais.objects
        .filter(ativa=True)
        .select_related('cliente')
        .prefetch_related('mensalidades')
        .order_by('cliente__nome', 'nome')
    )

    linhas = []
    for lista in listas:
        celulas = []
        for ano, mes, label in meses:
            ref = f'{ano:04d}-{mes:02d}'
            m = lista.mensalidades.filter(referencia=ref).first()
            if m:
                celulas.append({
                    'status': m.status,
                    'pk': m.pk,
                    'valor': m.valor,
                    'data_pagamento': m.data_pagamento,
                    'vencimento': m.vencimento,
                })
            else:
                celulas.append({'status': None, 'pk': None})
        linhas.append({'lista': lista, 'celulas': celulas})

    return render(request, 'financeiro/visao_geral.html', {
        'meses': meses,
        'linhas': linhas,
        'hoje': hoje,
    })


@login_required
def exportar_csv(request):
    import csv
    from django.http import HttpResponse
    tipo = request.GET.get('tipo', 'mensalidades')
    response = HttpResponse(content_type='text/csv; charset=utf-8')

    if tipo == 'clientes':
        from clientes.models import Cliente
        response['Content-Disposition'] = 'attachment; filename="clientes.csv"'
        writer = csv.writer(response)
        writer.writerow(['Nome', 'Apelido', 'WhatsApp', 'Status', 'Cadastrado em'])
        for c in Cliente.objects.all().order_by('nome'):
            writer.writerow([c.nome, c.apelido, c.whatsapp,
                             'Ativo' if c.ativo else 'Inativo',
                             c.criado_em.strftime('%d/%m/%Y')])
    else:
        response['Content-Disposition'] = 'attachment; filename="mensalidades.csv"'
        writer = csv.writer(response)
        writer.writerow(['Cliente', 'Lista', 'Referência', 'Vencimento', 'Valor', 'Status', 'Data Pagamento'])
        qs = Mensalidade.objects.select_related('lista__cliente').order_by('-vencimento')
        status = request.GET.get('status', '')
        if status:
            qs = qs.filter(status=status)
        for m in qs:
            writer.writerow([
                m.lista.cliente.nome, m.lista.nome, m.referencia,
                m.vencimento.strftime('%d/%m/%Y'), m.valor, m.get_status_display(),
                m.data_pagamento.strftime('%d/%m/%Y') if m.data_pagamento else '',
            ])
    return response


# ---------------------------------------------------------------------------
# Comprovantes recebidos pelo WhatsApp
# ---------------------------------------------------------------------------

@login_required
def comprovantes_lista(request):
    from .models import Comprovante
    status = request.GET.get('status', 'aguardando')
    qs = Comprovante.objects.all()
    if status:
        qs = qs.filter(status=status)
    return render(request, 'financeiro/comprovantes.html', {
        'comprovantes': qs[:200],
        'status_filtro': status,
        'status_choices': Comprovante.STATUS_CHOICES,
        'contagem': {s: Comprovante.objects.filter(status=s).count() for s, _ in Comprovante.STATUS_CHOICES},
    })


@login_required
def comprovante_detalhe(request, pk):
    from .models import Comprovante
    from . import comprovantes as svc
    from .baixa import (buscar_pessoas, mensalidades_em_aberto, pessoa_pelo_whatsapp, salvar_numero,
                        sugerir_pessoas)

    c = get_object_or_404(Comprovante, pk=pk)
    pessoa = (request.POST.get('pessoa') or request.GET.get('pessoa') or '').strip() or None
    busca = (request.GET.get('busca') or '').strip()

    if request.method == 'POST' and c.status == 'aguardando':
        acao = request.POST.get('acao')
        if acao == 'aprovar':
            ids = request.POST.getlist('mensalidades')
            futuras = request.POST.get('futuras') == '1'
            if not ids and not futuras:
                messages.warning(request, 'Marque ao menos uma mensalidade para dar baixa.')
            else:
                pagas = svc.aprovar(c, request.user, ids, incluir_futuras=futuras, pessoa=pessoa)
                messages.success(request, f'Baixa feita em {len(pagas)} mensalidade(s).')
                if pessoa and request.POST.get('salvar_numero') == '1':
                    salvou, texto = salvar_numero(c.whatsapp, pessoa, nome=c.contato_nome)
                    (messages.success if salvou else messages.warning)(request, texto)
                return redirect('financeiro:comprovantes')
        elif acao == 'vincular' and pessoa:
            salvou, texto = salvar_numero(c.whatsapp, pessoa, nome=c.contato_nome)
            (messages.success if salvou else messages.warning)(request, texto)
            if salvou:
                return redirect('financeiro:comprovante', pk=c.pk)
        elif acao == 'rejeitar':
            svc.rejeitar(c, request.user, request.POST.get('motivo', '').strip())
            messages.success(request, 'Comprovante rejeitado.')
            return redirect('financeiro:comprovantes')

    pendencias, nome_pagador, listas, plano = svc.avaliar(c, pessoa=pessoa)
    abertas = mensalidades_em_aberto(listas) if listas is not None else []
    marcadas = {m.pk for m in plano.a_pagar} if plano else set()
    eh_pdf = '.pdf' in (c.anexo_url or '').lower() or c.dados_extraidos.get('formato') == 'pdf'
    dono_do_numero = pessoa_pelo_whatsapp(c.whatsapp) if c.whatsapp else None
    return render(request, 'financeiro/comprovante_detalhe.html', {
        'c': c,
        'pendencias': pendencias,
        'nome_pagador': nome_pagador,
        'abertas': abertas,
        'marcadas': marcadas,
        'plano': plano,
        'pessoa': pessoa or '',
        'busca': busca,
        'achados': buscar_pessoas(busca) if busca else [],
        'sugestoes': (sugerir_pessoas(c.pagador_nome)
                      if c.status == 'aguardando' and not dono_do_numero and not busca else []),
        'pode_salvar_numero': bool(pessoa and c.whatsapp and dono_do_numero != pessoa),
        'numero_de_outro': bool(pessoa and dono_do_numero and dono_do_numero != pessoa),
        'eh_pdf': eh_pdf,
    })
