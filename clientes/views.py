from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.shortcuts import render, get_object_or_404, redirect
from django.views.generic import ListView, CreateView, UpdateView
from django.urls import reverse_lazy, reverse
from django.utils import timezone
from datetime import date, timedelta
import calendar
from django.db.models import Sum, F, ExpressionWrapper, DecimalField, Count, Q

from .models import Cliente, Pagador, TemplateMensagem
from .forms import ClienteForm, PagadorForm
from .agrupamento import agrupar_cobrancas, agrupar_por_cliente, agrupar_por_pagador
from conferencia.status import situacao_bit
from listas.models import ListaCanais, ListaApp
from financeiro.models import Mensalidade


def _proxima_ocorrencia_dia(dia, a_partir_de):
    """
    Retorna a próxima data que cai no mesmo 'dia' do mês a partir de 'a_partir_de'.
    Ex: dia=7, a_partir_de=01/04 → 07/04. dia=7, a_partir_de=10/04 → 07/05.
    """
    ano, mes = a_partir_de.year, a_partir_de.month
    ultimo = calendar.monthrange(ano, mes)[1]
    candidata = date(ano, mes, min(dia, ultimo))
    if candidata < a_partir_de:
        mes = mes % 12 + 1
        ano = ano + (1 if mes == 1 else 0)
        ultimo = calendar.monthrange(ano, mes)[1]
        candidata = date(ano, mes, min(dia, ultimo))
    return candidata


def gerar_proximas_mensalidades():
    """
    Garante que cada lista ativa tenha uma mensalidade pendente/futura.
    Chamado no dashboard para manter a lista sempre atualizada.
    """
    from listas.models import add_one_month

    hoje = date.today()
    inicio_mes_atual = hoje.replace(day=1)

    # Primeiro: atualiza pendentes vencidas para atrasado
    Mensalidade.objects.filter(status='pendente', vencimento__lt=hoje).update(status='atrasado')

    # Para cada lista ativa com data_ativacao
    for lista in ListaCanais.objects.filter(ativa=True, data_ativacao__isnull=False):
        ultima = lista.mensalidades.order_by('-vencimento').first()

        if ultima is None:
            # Nunca teve mensalidade — calcula próxima ocorrência do dia de ativação
            # respeitando controle_desde se definido
            referencia = lista.controle_desde or lista.data_ativacao
            if lista.data_ativacao >= referencia:
                proxima = lista.data_ativacao
            else:
                proxima = _proxima_ocorrencia_dia(lista.data_ativacao.day, referencia)
        elif ultima.status == 'pago':
            # Última foi paga — gera a do próximo mês mantendo o dia original
            proxima = add_one_month(ultima.vencimento)
        else:
            # Tem uma pendente/atrasada — não gera nova
            continue

        # Não gera mensalidades de meses anteriores ao mês atual
        if proxima < inicio_mes_atual:
            continue

        # Só cria se ainda não existe mensalidade para esse vencimento
        if not lista.mensalidades.filter(vencimento=proxima).exists():
            Mensalidade.objects.create(
                lista=lista,
                valor=lista.valor_mensalidade,
                vencimento=proxima,
                referencia=proxima.strftime('%Y-%m'),
                status='pendente',
            )


@login_required
def dashboard(request):
    hoje = date.today()
    sete_dias = hoje + timedelta(days=7)

    gerar_proximas_mensalidades()

    total_clientes = Cliente.objects.filter(ativo=True).count()
    total_listas = ListaCanais.objects.filter(ativa=True).count()
    total_atrasadas = Mensalidade.objects.filter(status='atrasado').count()

    # Financeiro do mês atual
    mensalidades_pagas_mes = Mensalidade.objects.filter(
        status='pago',
        data_pagamento__year=hoje.year,
        data_pagamento__month=hoje.month,
    )
    pagas_mes = mensalidades_pagas_mes.count()
    receita_mes = mensalidades_pagas_mes.aggregate(t=Sum('valor'))['t'] or 0

    # Custo estimado: listas ativas com plano definido
    custo_mes = (
        ListaCanais.objects
        .filter(ativa=True, plano__isnull=False)
        .annotate(custo_lista=ExpressionWrapper(
            F('plano__custo_por_tela') * F('num_telas'),
            output_field=DecimalField(max_digits=10, decimal_places=2)
        ))
        .aggregate(t=Sum('custo_lista'))['t'] or 0
    )
    lucro_mes = receita_mes - custo_mes

    alertas_atrasadas = (
        Mensalidade.objects
        .filter(status='atrasado')
        .select_related('lista__cliente', 'lista__pagador')
        .order_by('vencimento')
    )
    alertas_vencendo = (
        Mensalidade.objects
        .filter(status='pendente', vencimento__gte=hoje, vencimento__lte=sete_dias)
        .select_related('lista__cliente', 'lista__pagador')
        .order_by('vencimento')
    )
    cobrar = agrupar_cobrancas(alertas_atrasadas)
    avisar = agrupar_cobrancas(alertas_vencendo)

    listas_em_teste = (
        ListaCanais.objects
        .filter(ativa=True, em_teste=True)
        .select_related('cliente')
        .order_by('data_inicio_teste')
    )

    apps_vencidos = (
        ListaApp.objects
        .filter(lista__ativa=True, data_vencimento__isnull=False, data_vencimento__lt=hoje)
        .select_related('lista__cliente', 'app')
        .order_by('data_vencimento')
    )
    apps_vencendo = (
        ListaApp.objects
        .filter(lista__ativa=True, data_vencimento__isnull=False,
                data_vencimento__gte=hoje, data_vencimento__lte=sete_dias)
        .select_related('lista__cliente', 'app')
        .order_by('data_vencimento')
    )

    # DNS únicos em uso para o painel de saúde
    from listas.models import Servidor
    dns_saude = {}
    for s in Servidor.objects.filter(ativo=True).exclude(dns=''):
        dns_saude[s.endereco] = s.nome
    for dns_custom in (ListaApp.objects
                       .filter(lista__ativa=True)
                       .exclude(dns_customizado='')
                       .values_list('dns_customizado', flat=True)
                       .distinct()):
        if dns_custom not in dns_saude:
            dns_saude[dns_custom] = dns_custom
    dns_saude_list = [{'url': k, 'nome': v} for k, v in dns_saude.items()]

    # Receita dos últimos 6 meses para o gráfico
    import json
    meses_labels = []
    meses_receita = []
    for i in range(5, -1, -1):
        mes_ref = hoje.replace(day=1) - timedelta(days=i * 30)
        label = mes_ref.strftime('%b/%y')
        receita_m = Mensalidade.objects.filter(
            status='pago',
            data_pagamento__year=mes_ref.year,
            data_pagamento__month=mes_ref.month,
        ).aggregate(t=Sum('valor'))['t'] or 0
        meses_labels.append(label)
        meses_receita.append(float(receita_m))
    grafico_labels = json.dumps(meses_labels)
    grafico_receita = json.dumps(meses_receita)

    return render(request, 'dashboard.html', {
        'total_clientes': total_clientes,
        'total_listas': total_listas,
        'pagas_mes': pagas_mes,
        'total_atrasadas': total_atrasadas,
        'receita_mes': receita_mes,
        'custo_mes': custo_mes,
        'lucro_mes': lucro_mes,
        'cobrar': cobrar,
        'avisar': avisar,
        'total_cobrar': sum(g['total'] for g in cobrar),
        'total_avisar': sum(g['total'] for g in avisar),
        'qtd_vencendo': sum(len(g['itens']) for g in avisar),
        'listas_em_teste': listas_em_teste,
        'grafico_labels': grafico_labels,
        'grafico_receita': grafico_receita,
        'dns_saude_list': dns_saude_list,
        'tpl_atrasado': TemplateMensagem.get_template('atrasado'),
        'tpl_vencendo': TemplateMensagem.get_template('vencendo'),
        'tpl_teste': TemplateMensagem.get_template('teste'),
        'hoje': hoje,
        'apps_vencidos': apps_vencidos,
        'apps_vencendo': apps_vencendo,
        'bit': situacao_bit(),
        'comprovantes_recentes': _comprovantes_recentes(),
        'saudacao': 'Bom dia' if 5 <= timezone.localtime().hour < 12 else ('Boa tarde' if 12 <= timezone.localtime().hour < 18 else 'Boa noite'),
    })


def _comprovantes_recentes():
    from financeiro.models import Comprovante
    return list(Comprovante.objects.filter(status='aguardando').order_by('-criado_em')[:5])


@login_required
def configurar_mensagens(request):
    tipos = ['atrasado', 'vencendo', 'teste']

    if request.method == 'POST':
        for tipo in tipos:
            mensagem = request.POST.get(f'mensagem_{tipo}', '').strip()
            if mensagem:
                TemplateMensagem.objects.update_or_create(
                    tipo=tipo,
                    defaults={'mensagem': mensagem}
                )
        messages.success(request, 'Templates salvos com sucesso!')
        return redirect('configurar_mensagens')

    templates = {}
    for tipo in tipos:
        templates[tipo] = TemplateMensagem.get_template(tipo)

    return render(request, 'configurar_mensagens.html', {
        'templates': templates,
        'variaveis': TemplateMensagem.VARIAVEIS,
        'choices': dict(TemplateMensagem.TIPO_CHOICES),
    })


@login_required
def encerrar_teste(request, lista_pk):
    from listas.models import ListaCanais
    lista = get_object_or_404(ListaCanais, pk=lista_pk)
    if request.method == 'POST':
        lista.em_teste = False
        lista.data_inicio_teste = None
        lista.save()
        messages.success(request, f'Teste de {lista.cliente.nome_tratamento} encerrado. Lista marcada como ativa.')
    return redirect('/')


def _q_whatsapp(q, campo='whatsapp'):
    """Acha o número digitado com ou sem espaço, parêntese e traço (ex.: 997979715)."""
    digitos = ''.join(c for c in q if c.isdigit())
    if len(digitos) < 4:
        return Q(**{f'{campo}__icontains': q})
    return Q(**{f'{campo}__regex': r'\D*'.join(digitos)})


@login_required
def busca_global(request):
    q = request.GET.get('q', '').strip()
    clientes_r = []
    listas_r = []
    if q:
        clientes_r = Cliente.objects.filter(
            Q(nome__icontains=q) | _q_whatsapp(q) | Q(apelido__icontains=q)
            | Q(listas__pagador__nome__icontains=q)
        ).distinct().order_by('nome')[:20]
        listas_r = ListaCanais.objects.filter(
            Q(nome__icontains=q) | Q(usuario__icontains=q) | Q(cliente__nome__icontains=q)
            | Q(pagador__nome__icontains=q)
        ).select_related('cliente', 'pagador').order_by('cliente__nome')[:20]
    return render(request, 'busca.html', {'q': q, 'clientes_r': clientes_r, 'listas_r': listas_r})


# --- Clientes ---

class ClienteListView(LoginRequiredMixin, ListView):
    model = Cliente
    template_name = 'clientes/lista.html'
    context_object_name = 'clientes'

    SORT_FIELDS = {
        'nome': 'nome',
        'whatsapp': 'whatsapp',
    }
    FILTROS = [
        ('todos', 'Todos'),
        ('atrasado', 'Atrasados'),
        ('em_dia', 'Em dia'),
        ('teste', 'Em teste'),
        ('inativa', 'Inativas'),
    ]

    def get_queryset(self):
        qs = Cliente.objects.prefetch_related('listas')
        q = self.request.GET.get('q', '')
        if q:
            from django.db import connection
            if connection.vendor == 'postgresql':
                qs = (
                    Cliente.objects.filter(nome__unaccent__icontains=q)
                    | Cliente.objects.filter(apelido__unaccent__icontains=q)
                    | Cliente.objects.filter(_q_whatsapp(q))
                    | Cliente.objects.filter(listas__pagador__nome__unaccent__icontains=q)
                )
            else:
                qs = (
                    Cliente.objects.filter(nome__icontains=q)
                    | Cliente.objects.filter(apelido__icontains=q)
                    | Cliente.objects.filter(_q_whatsapp(q))
                    | Cliente.objects.filter(listas__pagador__nome__icontains=q)
                )

        sort = self.request.GET.get('sort', 'nome')
        direction = self.request.GET.get('dir', 'asc')
        orm_field = self.SORT_FIELDS.get(sort, 'nome')
        if direction == 'desc':
            orm_field = '-' + orm_field

        return (
            qs.prefetch_related(
                'listas__servidor', 'listas__pagador', 'listas__apps__app', 'listas__mensalidades',
            )
            .distinct().order_by(orm_field)
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ver = 'pagador' if self.request.GET.get('ver') == 'pagador' else 'cliente'
        filtro = self.request.GET.get('filtro', 'todos')
        if filtro not in dict(self.FILTROS):
            filtro = 'todos'
        agrupar = agrupar_por_pagador if ver == 'pagador' else agrupar_por_cliente
        grupos = agrupar(ctx['clientes'], filtro)
        contagens = {valor: (len(grupos) if valor == filtro else len(agrupar(ctx['clientes'], valor)))
                     for valor, _ in self.FILTROS}
        ctx.update({
            'q': self.request.GET.get('q', ''),
            'ver': ver,
            'filtro': filtro,
            'filtros': [(v, n, contagens[v]) for v, n in self.FILTROS],
            'grupos': grupos,
            'qtd_listas': sum(len(g['itens']) for g in grupos),
        })
        return ctx


class ClienteCreateView(LoginRequiredMixin, CreateView):
    model = Cliente
    form_class = ClienteForm
    template_name = 'clientes/form.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = 'Novo Cliente'
        ctx['btn_label'] = 'Cadastrar Cliente'
        return ctx

    def form_valid(self, form):
        cliente = form.save()

        if form.cleaned_data.get('tem_pagador_diferente'):
            pagador_existente = form.cleaned_data.get('pagador_existente')
            if pagador_existente:
                messages.success(
                    self.request,
                    f'Cliente cadastrado! Selecione o pagador "{pagador_existente.nome}" ao criar as listas dele.'
                )
            elif form.cleaned_data.get('pagador_nome'):
                Pagador.objects.create(
                    nome=form.cleaned_data['pagador_nome'],
                    whatsapp=form.cleaned_data.get('pagador_whatsapp', ''),
                    notas=f'Pagador de {cliente.nome}',
                )
                messages.success(self.request, 'Cliente e pagador cadastrados com sucesso!')
        else:
            messages.success(self.request, 'Cliente cadastrado com sucesso!')

        if self.request.POST.get('outro'):
            return redirect('clientes:novo')
        return redirect('clientes:detalhe', pk=cliente.pk)


class ClienteUpdateView(LoginRequiredMixin, UpdateView):
    model = Cliente
    form_class = ClienteForm
    template_name = 'clientes/form.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = f'Editar: {self.object.nome}'
        ctx['btn_label'] = 'Salvar Alterações'
        ctx['editando'] = True
        return ctx

    def form_valid(self, form):
        cliente = form.save()

        if form.cleaned_data.get('tem_pagador_diferente'):
            pagador_existente = form.cleaned_data.get('pagador_existente')
            if pagador_existente:
                messages.success(
                    self.request,
                    f'Cliente atualizado! Selecione o pagador "{pagador_existente.nome}" ao criar as listas dele.'
                )
            elif form.cleaned_data.get('pagador_nome'):
                Pagador.objects.create(
                    nome=form.cleaned_data['pagador_nome'],
                    whatsapp=form.cleaned_data.get('pagador_whatsapp', ''),
                    notas=f'Pagador de {cliente.nome}',
                )
                messages.success(self.request, 'Cliente atualizado e pagador adicionado!')
        else:
            messages.success(self.request, 'Cliente atualizado com sucesso!')

        return redirect('clientes:detalhe', pk=cliente.pk)


@login_required
def cliente_excluir(request, pk):
    cliente = get_object_or_404(Cliente, pk=pk)
    if request.method == 'POST':
        cliente.delete()
        messages.success(request, f'Cliente {cliente.nome} excluído.')
    return redirect('clientes:lista')


@login_required
def cliente_alternar_ativo(request, pk):
    cliente = get_object_or_404(Cliente, pk=pk)
    if request.method == 'POST':
        cliente.ativo = not cliente.ativo
        cliente.save(update_fields=['ativo'])
        if cliente.ativo:
            messages.success(request, f'Cliente {cliente.nome} reativado.')
        else:
            messages.success(request, f'Cliente {cliente.nome} inativado. O histórico foi mantido.')
        return redirect(request.POST.get('next') or reverse('clientes:detalhe', kwargs={'pk': pk}))
    return redirect('clientes:detalhe', pk=pk)


@login_required
def cliente_detalhe(request, pk):
    cliente = get_object_or_404(Cliente, pk=pk)
    todas_listas = list(
        cliente.listas
        .select_related('servidor', 'pagador', 'plano')
        .prefetch_related('apps__app')
        .all()
    )

    for lista in todas_listas:
        # Últimas 6 mensalidades em ordem cronológica (antiga → recente) para o histórico
        lista.historico_pagamento = list(
            lista.mensalidades.order_by('-vencimento')[:6]
        )[::-1]
        # Mensalidade mais recente ainda não paga (para o botão Pagar)
        lista.mensalidade_pendente = lista.mensalidades.filter(
            status__in=['pendente', 'atrasado']
        ).order_by('-vencimento').first()

    from conferencia.leitura import painel_do_servidor, tem_token
    from conferencia.operacoes import acessos_das_listas, pacote_da_lista
    acessos = acessos_das_listas(todas_listas)
    for lista in todas_listas:
        lista.acesso_painel = acessos.get(lista.pk)
        lista.historico_painel = list(lista.operacoes_painel.all()[:4])
        lista.pacote_cadastro, lista.pacote_no_painel = pacote_da_lista(lista, lista.acesso_painel)
        lista.tem_link_curto = bool(lista.acesso_painel and lista.acesso_painel.painel == 'bit' and tem_token('bit'))
        lista.usa_m3u = (lista.acesso_painel.painel if lista.acesso_painel else painel_do_servidor(lista.servidor)) != 'knewcms'

    ativas = [l for l in todas_listas if l.ativa]
    inativas = [l for l in todas_listas if not l.ativa]
    resumo = {
        'total': len(todas_listas),
        'ativas': len(ativas),
        'em_dia': sum(1 for l in ativas if l.status_pagamento() == 'em_dia'),
        'atrasado': sum(1 for l in ativas if l.status_pagamento() == 'atrasado'),
        'pendente': sum(1 for l in ativas if l.status_pagamento() == 'pendente'),
    }
    from financeiro.models import Mensalidade
    abertas = Mensalidade.objects.filter(lista__in=ativas, status__in=['pendente', 'atrasado'])
    resumo['valor_atrasado'] = sum(m.valor for m in abertas if m.status == 'atrasado')
    resumo['valor_pendente'] = sum(m.valor for m in abertas if m.status == 'pendente')
    resumo['mensal'] = sum(l.valor_mensalidade for l in ativas)
    pagadores = list(dict.fromkeys(l.pagador for l in ativas if l.pagador_id))

    return render(request, 'clientes/detalhe.html', {
        'cliente': cliente,
        'listas': ativas,
        'listas_inativas': inativas,
        'renovaveis': [l for l in ativas if l.acesso_painel and not l.acesso_painel.lixeira],
        'meses_renovacao': (1, 2, 3, 6, 12),
        'resumo': resumo,
        'pagadores': pagadores,
        'hoje': date.today(),
    })


# --- Pagadores ---

class PagadorListView(LoginRequiredMixin, ListView):
    model = Pagador
    template_name = 'clientes/pagadores.html'
    context_object_name = 'pagadores'


class PagadorCreateView(LoginRequiredMixin, CreateView):
    model = Pagador
    form_class = PagadorForm
    template_name = 'clientes/pagador_form.html'
    success_url = reverse_lazy('clientes:pagadores')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = 'Novo Pagador'
        ctx['btn_label'] = 'Cadastrar Pagador'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Pagador cadastrado com sucesso!')
        return super().form_valid(form)


class PagadorUpdateView(LoginRequiredMixin, UpdateView):
    model = Pagador
    form_class = PagadorForm
    template_name = 'clientes/pagador_form.html'
    success_url = reverse_lazy('clientes:pagadores')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = f'Editar: {self.object.nome}'
        ctx['btn_label'] = 'Salvar Alterações'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Pagador atualizado com sucesso!')
        return super().form_valid(form)


@login_required
def pagador_excluir(request, pk):
    pagador = get_object_or_404(Pagador, pk=pk)
    if request.method == 'POST':
        pagador.delete()
        messages.success(request, 'Pagador excluído.')
    return redirect('clientes:pagadores')


@login_required
def numero_pagamento_remover(request, pk):
    from .models import NumeroPagamento
    numero = get_object_or_404(NumeroPagamento, pk=pk)
    volta = (reverse('clientes:pagador_editar', args=[numero.pagador_id]) if numero.pagador_id
             else reverse('clientes:detalhe', args=[numero.cliente_id]))
    if request.method == 'POST':
        numero.delete()
        messages.success(request, f'Número {numero.whatsapp} desvinculado.')
    return redirect(volta)


# --- Relatórios ---

@login_required
def relatorios(request):
    hoje = date.today()
    dias = int(request.GET.get('dias', 7))
    limite = hoje + timedelta(days=dias)

    vencendo = (
        Mensalidade.objects
        .filter(status='pendente', vencimento__gte=hoje, vencimento__lte=limite)
        .select_related('lista__cliente', 'lista__servidor')
        .order_by('vencimento')
    )

    atrasadas = (
        Mensalidade.objects
        .filter(status='atrasado')
        .select_related('lista__cliente')
        .order_by('vencimento')
    )

    total_listas = ListaCanais.objects.filter(ativa=True).count()

    por_servidor = (
        ListaCanais.objects
        .filter(ativa=True)
        .values('servidor__nome')
        .annotate(total=Count('id'))
        .order_by('-total')
    )

    por_aparelho = (
        ListaApp.objects
        .filter(lista__ativa=True)
        .exclude(aparelho='')
        .values('aparelho')
        .annotate(total=Count('id'))
        .order_by('-total')
    )

    sem_aparelho = ListaApp.objects.filter(lista__ativa=True, aparelho='').count()

    # Receita dos últimos 6 meses agrupada por referência
    receita_por_mes = (
        Mensalidade.objects
        .filter(status='pago')
        .values('referencia')
        .annotate(qtd=Count('id'), total=Sum('valor'))
        .order_by('-referencia')[:6]
    )
    # Formata referência YYYY-MM → Mês/Ano
    meses_pt = ['', 'Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun',
                'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']
    receita_formatada = []
    for row in receita_por_mes:
        try:
            ano, mes = row['referencia'].split('-')
            label = f"{meses_pt[int(mes)]}/{ano}"
        except Exception:
            label = row['referencia']
        receita_formatada.append({'mes': label, 'qtd': row['qtd'], 'total': row['total']})

    return render(request, 'relatorios.html', {
        'dias': dias,
        'vencendo': vencendo,
        'atrasadas': atrasadas,
        'total_listas': total_listas,
        'por_servidor': por_servidor,
        'por_aparelho': por_aparelho,
        'sem_aparelho': sem_aparelho,
        'receita_por_mes': receita_formatada,
    })
