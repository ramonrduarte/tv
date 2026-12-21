from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.shortcuts import render, get_object_or_404, redirect
from django.views.generic import ListView, CreateView, UpdateView
from django.urls import reverse_lazy, reverse

from .models import ListaCanais, ListaApp, Servidor, AppIPTV, Plano
from .forms import SELECT_CLASS, ListaCanaisForm, ListaAppForm, ServidorForm, AppIPTVForm, PlanoForm


class ListaCanaisListView(LoginRequiredMixin, ListView):
    model = ListaCanais
    template_name = 'listas/lista.html'
    context_object_name = 'listas'

    SORT_FIELDS = {
        'nome': 'nome',
        'cliente': 'cliente__nome',
        'servidor': 'servidor__nome',
        'telas': 'num_telas',
        'atualizacao': 'ultima_atualizacao',
    }

    def get_queryset(self):
        qs = ListaCanais.objects.select_related('cliente', 'servidor', 'pagador')
        q = self.request.GET.get('q', '')
        status = self.request.GET.get('status', '')
        if q:
            qs = (
                qs.filter(nome__icontains=q)
                | ListaCanais.objects.filter(cliente__nome__icontains=q)
                | ListaCanais.objects.filter(pagador__nome__icontains=q)
            )
        if status == 'ativa':
            qs = qs.filter(ativa=True)
        elif status == 'inativa':
            qs = qs.filter(ativa=False)

        sort = self.request.GET.get('sort', 'cliente')
        direction = self.request.GET.get('dir', 'asc')
        orm_field = self.SORT_FIELDS.get(sort, 'cliente__nome')
        if direction == 'desc':
            orm_field = '-' + orm_field

        return qs.distinct().order_by(orm_field)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['q'] = self.request.GET.get('q', '')
        ctx['status_filtro'] = self.request.GET.get('status', '')
        ctx['status_abas'] = [('', 'Todas'), ('ativa', 'Ativas'), ('inativa', 'Inativas')]
        ctx['sort'] = self.request.GET.get('sort', 'cliente')
        ctx['sort_dir'] = self.request.GET.get('dir', 'asc')
        return ctx


def _planos_json():
    import json
    dados = {
        str(p.pk): {
            'preco': float(p.preco_por_tela),
            'custo': float(p.custo_por_tela),
            'nome': p.nome,
        }
        for p in Plano.objects.filter(ativo=True)
    }
    return json.dumps(dados)


class PacoteMixin:
    """Pacote de TV da lista, com as opções do painel do servidor escolhido. Separado do plano de cobrança."""

    def _acesso_qualquer(self):
        if not getattr(self, 'object', None) or not self.object.pk:
            return None
        if not hasattr(self, '_acesso_lista'):
            from conferencia.operacoes import acessos_das_listas
            self._acesso_lista = acessos_das_listas([self.object]).get(self.object.pk)
        return self._acesso_lista

    def _pacotes(self):
        if not hasattr(self, '_pacotes_cache'):
            from conferencia.operacoes import pacotes_do_painel
            self._pacotes_cache = {p: pacotes_do_painel(p) for p in ('bit', 'knewcms')}
        return self._pacotes_cache

    def _adicionar_pacote(self, form):
        from django import forms
        from conferencia.operacoes import pacote_da_lista
        acesso = self._acesso_qualquer()
        atual = pacote_da_lista(self.object, acesso)[0] if acesso or (getattr(self, 'object', None) and self.object.pk) else ''
        for painel, pacotes in self._pacotes().items():
            pacotes = list(pacotes)
            inicial = next((pid for pid, nome in pacotes if atual and nome.strip().lower() == atual.strip().lower()), '')
            if atual and not inicial and acesso and acesso.painel == painel:
                pacotes.append((atual, atual))
                inicial = atual
            # Campo de texto com lista de opções: só o pacote do painel do servidor escolhido é usado e conferido.
            form.fields[f'pacote_{painel}'] = forms.CharField(
                label='Pacote', required=False, initial=inicial,
                widget=forms.Select(choices=[('', 'Não definido')] + pacotes,
                                    attrs={'class': SELECT_CLASS, 'data-pacote-painel': painel}),
            )
        return form

    def _salvar_pacote(self, form, lista):
        from conferencia.leitura import painel_do_servidor
        from conferencia.operacoes import salvar_pacote_da_lista
        painel = painel_do_servidor(lista.servidor) or ''
        pacotes = self._pacotes().get(painel, [])
        pacote = form.cleaned_data.get(f'pacote_{painel}', '') if painel in ('bit', 'knewcms') else ''
        if pacote and pacote not in dict(pacotes):
            return  # Valor fora das opções do painel: mantém o pacote que já estava.
        salvar_pacote_da_lista(lista, painel, pacote, pacotes)


class ListaCanaisCreateView(PacoteMixin, LoginRequiredMixin, CreateView):
    model = ListaCanais
    form_class = ListaCanaisForm
    template_name = 'listas/form.html'

    def _cliente_fixo(self):
        from clientes.models import Cliente
        cliente_id = self.request.GET.get('cliente')
        if cliente_id:
            try:
                return Cliente.objects.get(pk=cliente_id)
            except Cliente.DoesNotExist:
                pass
        return None

    def get_form(self, form_class=None):
        return self._adicionar_pacote(super().get_form(form_class))

    def get_initial(self):
        initial = super().get_initial()
        cliente = self._cliente_fixo()
        if cliente:
            initial['cliente'] = cliente
        return initial

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = 'Nova Lista de Canais'
        ctx['btn_label'] = 'Cadastrar Lista'
        ctx['planos_json'] = _planos_json()
        cliente = self._cliente_fixo()
        if cliente:
            ctx['cliente_fixo'] = cliente
            ctx['cancel_url'] = reverse('clientes:detalhe', kwargs={'pk': cliente.pk})
        else:
            ctx['cancel_url'] = reverse('listas:lista')
        return ctx

    def form_valid(self, form):
        lista = form.save(commit=False)
        if lista.plano:
            lista.valor_mensalidade = lista.plano.preco_por_tela * lista.num_telas
        lista.save()
        self.object = lista
        self._salvar_pacote(form, lista)
        messages.success(self.request, 'Lista cadastrada com sucesso!')
        return redirect(self.get_success_url())

    def get_success_url(self):
        cliente = self._cliente_fixo()
        if cliente:
            return reverse('clientes:detalhe', kwargs={'pk': cliente.pk})
        return reverse('listas:detalhe', kwargs={'pk': self.object.pk})


class ListaCanaisUpdateView(PacoteMixin, LoginRequiredMixin, UpdateView):
    model = ListaCanais
    form_class = ListaCanaisForm
    template_name = 'listas/form.html'

    def _acesso_no_painel(self):
        """Com o painel ligado, a senha só muda por ele, para o cadastro não ficar diferente."""
        if not hasattr(self, '_acesso'):
            from conferencia.leitura import tem_token
            from conferencia.operacoes import acessos_das_listas
            acesso = acessos_das_listas([self.object]).get(self.object.pk)
            self._acesso = acesso if acesso and not acesso.lixeira and tem_token(acesso.painel) else None
        return self._acesso

    def _registrar_alteracao(self, form, lista):
        """Guarda no histórico quando o usuário ou a senha mudam no cadastro. A senha não é gravada."""
        partes = []
        if 'usuario' in form.changed_data:
            partes.append(f"Usuário: {form.initial.get('usuario', '')} → {lista.usuario}")
        if 'senha' in form.changed_data:
            partes.append('Senha alterada')
        if partes:
            from conferencia.models import OperacaoPainel
            acesso = self._acesso_no_painel()
            OperacaoPainel.objects.create(
                lista=lista, painel=acesso.painel if acesso else '', usuario_painel=lista.usuario,
                tipo='cadastro', detalhe=' · '.join(partes)[:200], status='ok', feito_por=self.request.user,
            )

    def get_form(self, form_class=None):
        form = self._adicionar_pacote(super().get_form(form_class))
        if self._acesso_no_painel():
            form.fields['senha'].disabled = True
            form.fields['senha'].widget.attrs['class'] += ' opacity-60 cursor-not-allowed'
        return form

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['senha_no_painel'] = self._acesso_no_painel()
        ctx['acesso_painel'] = self._acesso_qualquer()
        ctx['titulo'] = f'Editar: {self.object.nome}'
        ctx['btn_label'] = 'Salvar Alterações'
        ctx['planos_json'] = _planos_json()
        ctx['cancel_url'] = reverse('clientes:detalhe', kwargs={'pk': self.object.cliente.pk})
        return ctx

    def form_valid(self, form):
        lista = form.save(commit=False)
        if lista.plano:
            lista.valor_mensalidade = lista.plano.preco_por_tela * lista.num_telas
        lista.save()
        self._salvar_pacote(form, lista)
        self._registrar_alteracao(form, lista)
        messages.success(self.request, 'Lista atualizada com sucesso!')
        return redirect(self.get_success_url())

    def get_success_url(self):
        return reverse('clientes:detalhe', kwargs={'pk': self.object.cliente.pk})


@login_required
def lista_detalhe(request, pk):
    lista = get_object_or_404(
        ListaCanais.objects.select_related('cliente', 'servidor', 'pagador'),
        pk=pk
    )
    apps = lista.apps.select_related('app').all()
    mensalidades = lista.mensalidades.order_by('-vencimento')[:12]

    from conferencia import escrita
    from conferencia.leitura import LeituraInvalida, tem_token
    from conferencia.models import OperacaoPainel, PlanoRenovacaoLista
    from conferencia.operacoes import acessos_das_listas, pacote_da_lista
    acesso = acessos_das_listas([lista]).get(lista.pk)
    links, erro_links = None, ''
    # Os links são lidos na hora, só quando pedidos, e não ficam salvos.
    if request.GET.get('links') and acesso and acesso.painel == 'bit' and tem_token('bit'):
        try:
            links = escrita.links_bit(acesso.usuario)
        except LeituraInvalida as e:
            erro_links = str(e)
    return render(request, 'listas/detalhe.html', {
        'lista': lista,
        'apps': apps,
        'mensalidades': mensalidades,
        'acesso': acesso,
        'pacote': pacote_da_lista(lista, acesso),
        'pode_links': bool(acesso and acesso.painel == 'bit' and tem_token('bit')),
        'links': links,
        'erro_links': erro_links,
        'historico': OperacaoPainel.objects.filter(lista=lista).select_related('lista__cliente')[:15],
    })


@login_required
def lista_excluir(request, pk):
    lista = get_object_or_404(ListaCanais, pk=pk)
    if request.method == 'POST':
        lista.delete()
        messages.success(request, 'Lista excluída com sucesso!')
        return redirect('listas:lista')
    return redirect('listas:detalhe', pk=pk)


@login_required
def lista_alternar_ativa(request, pk):
    lista = get_object_or_404(ListaCanais, pk=pk)
    if request.method == 'POST':
        lista.ativa = not lista.ativa
        lista.save(update_fields=['ativa'])
        if lista.ativa:
            messages.success(request, f'Lista {lista.nome} reativada.')
        else:
            messages.success(request, f'Lista {lista.nome} inativada. O histórico foi mantido.')
        return redirect(request.POST.get('next') or reverse('listas:detalhe', kwargs={'pk': pk}))
    return redirect('listas:detalhe', pk=pk)


# --- Apps por lista ---

@login_required
def lista_app_adicionar(request, lista_pk):
    lista = get_object_or_404(ListaCanais, pk=lista_pk)
    if request.method == 'POST':
        form = ListaAppForm(request.POST, lista=lista)
        if form.is_valid():
            lista_app = form.save(commit=False)
            lista_app.lista = lista
            lista_app.save()
            messages.success(request, 'Aplicativo adicionado!')
            return redirect('listas:detalhe', pk=lista_pk)
    else:
        form = ListaAppForm(lista=lista)
    return render(request, 'listas/app_form.html', {
        'form': form,
        'lista': lista,
        'titulo': f'Adicionar App — {lista.nome}',
        'btn_label': 'Adicionar',
    })


@login_required
def lista_app_editar(request, lista_pk, app_pk):
    lista = get_object_or_404(ListaCanais, pk=lista_pk)
    lista_app = get_object_or_404(ListaApp, pk=app_pk, lista=lista)
    if request.method == 'POST':
        form = ListaAppForm(request.POST, instance=lista_app, lista=lista)
        if form.is_valid():
            form.save()
            messages.success(request, 'Aplicativo atualizado!')
            return redirect('listas:detalhe', pk=lista_pk)
    else:
        form = ListaAppForm(instance=lista_app, lista=lista)
    return render(request, 'listas/app_form.html', {
        'form': form,
        'lista': lista,
        'titulo': f'Editar App — {lista_app.app.nome}',
        'btn_label': 'Salvar',
    })


@login_required
def lista_app_excluir(request, lista_pk, app_pk):
    lista_app = get_object_or_404(ListaApp, pk=app_pk, lista__pk=lista_pk)
    if request.method == 'POST':
        lista_app.delete()
        messages.success(request, 'Aplicativo removido!')
    return redirect('listas:detalhe', pk=lista_pk)


# --- Servidores ---

class ServidorListView(LoginRequiredMixin, ListView):
    model = Servidor
    template_name = 'listas/servidores.html'
    context_object_name = 'servidores'


class ServidorCreateView(LoginRequiredMixin, CreateView):
    model = Servidor
    form_class = ServidorForm
    template_name = 'listas/servidor_form.html'
    success_url = reverse_lazy('listas:servidores')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = 'Novo Servidor'
        ctx['btn_label'] = 'Cadastrar'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Servidor cadastrado!')
        return super().form_valid(form)


class ServidorUpdateView(LoginRequiredMixin, UpdateView):
    model = Servidor
    form_class = ServidorForm
    template_name = 'listas/servidor_form.html'
    success_url = reverse_lazy('listas:servidores')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = f'Editar: {self.object.nome}'
        ctx['btn_label'] = 'Salvar'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Servidor atualizado!')
        return super().form_valid(form)


@login_required
def servidor_excluir(request, pk):
    servidor = get_object_or_404(Servidor, pk=pk)
    if request.method == 'POST':
        servidor.delete()
        messages.success(request, 'Servidor excluído!')
    return redirect('listas:servidores')


# --- Aplicativos IPTV ---

class AppIPTVListView(LoginRequiredMixin, ListView):
    model = AppIPTV
    template_name = 'listas/aplicativos.html'
    context_object_name = 'aplicativos'


class AppIPTVCreateView(LoginRequiredMixin, CreateView):
    model = AppIPTV
    form_class = AppIPTVForm
    template_name = 'listas/app_iptv_form.html'
    success_url = reverse_lazy('listas:aplicativos')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        from .playlist import VARIAVEIS
        ctx['variaveis_playlist'] = VARIAVEIS
        ctx['titulo'] = 'Novo Aplicativo'
        ctx['btn_label'] = 'Cadastrar'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Aplicativo cadastrado!')
        return super().form_valid(form)


class AppIPTVUpdateView(LoginRequiredMixin, UpdateView):
    model = AppIPTV
    form_class = AppIPTVForm
    template_name = 'listas/app_iptv_form.html'
    success_url = reverse_lazy('listas:aplicativos')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        from .playlist import VARIAVEIS
        ctx['variaveis_playlist'] = VARIAVEIS
        ctx['titulo'] = f'Editar: {self.object.nome}'
        ctx['btn_label'] = 'Salvar'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Aplicativo atualizado!')
        return super().form_valid(form)


@login_required
def app_iptv_excluir(request, pk):
    app = get_object_or_404(AppIPTV, pk=pk)
    if request.method == 'POST':
        app.delete()
        messages.success(request, 'Aplicativo excluído!')
    return redirect('listas:aplicativos')


# --- Planos ---

class PlanoListView(LoginRequiredMixin, ListView):
    model = Plano
    template_name = 'listas/planos.html'
    context_object_name = 'planos'


class PlanoCreateView(LoginRequiredMixin, CreateView):
    model = Plano
    form_class = PlanoForm
    template_name = 'listas/plano_form.html'
    success_url = reverse_lazy('listas:planos')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = 'Novo Plano'
        ctx['btn_label'] = 'Cadastrar'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Plano cadastrado!')
        return super().form_valid(form)


class PlanoUpdateView(LoginRequiredMixin, UpdateView):
    model = Plano
    form_class = PlanoForm
    template_name = 'listas/plano_form.html'
    success_url = reverse_lazy('listas:planos')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['titulo'] = f'Editar: {self.object.nome}'
        ctx['btn_label'] = 'Salvar'
        return ctx

    def form_valid(self, form):
        messages.success(self.request, 'Plano atualizado!')
        return super().form_valid(form)


@login_required
def plano_excluir(request, pk):
    plano = get_object_or_404(Plano, pk=pk)
    if request.method == 'POST':
        plano.delete()
        messages.success(request, 'Plano excluído!')
    return redirect('listas:planos')


# --- Filtros ---

def _checar_dns(url_str):
    """
    Tenta conexão TCP na porta do servidor.
    Qualquer resposta HTTP (mesmo 401/403/404) = online.
    Timeout ou recusa de conexão = offline.
    """
    import socket
    import urllib.parse
    # Normaliza: se não tem esquema, adiciona http://
    if not url_str.startswith('http'):
        url_str = 'http://' + url_str
    parsed = urllib.parse.urlparse(url_str)
    host = parsed.hostname or ''
    port = parsed.port or 80
    try:
        sock = socket.create_connection((host, port), timeout=5)
        sock.close()
        return True
    except Exception:
        return False


@login_required
def servidor_ping(request, pk):
    from django.http import JsonResponse
    servidor = get_object_or_404(Servidor, pk=pk)
    url = servidor.endereco
    online = _checar_dns(url) if url else False
    return JsonResponse({'online': online, 'url': url})


@login_required
def dns_health_check(request):
    """Verifica todos os DNS em uso e retorna JSON com status de cada um."""
    from django.http import JsonResponse
    from concurrent.futures import ThreadPoolExecutor

    dns_map = {}
    for s in Servidor.objects.filter(ativo=True).exclude(dns=''):
        dns_map[s.endereco] = s.nome
    for dns_custom in (ListaApp.objects
                       .filter(lista__ativa=True)
                       .exclude(dns_customizado='')
                       .values_list('dns_customizado', flat=True)
                       .distinct()):
        if dns_custom not in dns_map:
            dns_map[dns_custom] = dns_custom

    def checar(item):
        url, nome = item
        return {'url': url, 'nome': nome, 'online': _checar_dns(url)}

    with ThreadPoolExecutor(max_workers=10) as ex:
        resultados = list(ex.map(checar, dns_map.items()))

    return JsonResponse({'resultados': resultados})


@login_required
def filtrar_por_app(request):
    apps = AppIPTV.objects.all()
    app_id = request.GET.get('app', '')
    listas = ListaCanais.objects.none()
    app_selecionado = None

    if app_id:
        try:
            app_selecionado = AppIPTV.objects.get(pk=app_id)
            listas = (
                ListaCanais.objects
                .filter(apps__app=app_selecionado, ativa=True)
                .select_related('cliente', 'servidor')
                .order_by('cliente__nome')
            )
        except AppIPTV.DoesNotExist:
            pass

    return render(request, 'listas/filtro_app.html', {
        'apps': apps,
        'app_selecionado': app_selecionado,
        'app_id': app_id,
        'listas': listas,
    })


@login_required
def filtrar_por_servidor(request):
    from django.db.models import Q

    # Monta dict de todos os DNS únicos em uso: dns_string -> label
    opcoes_dns = {}
    for s in Servidor.objects.filter(ativo=True).exclude(dns=''):
        opcoes_dns[s.endereco] = f'{s.nome} — {s.endereco}'
    for dns in (ListaApp.objects
                .filter(lista__ativa=True)
                .exclude(dns_customizado='')
                .values_list('dns_customizado', flat=True)
                .distinct()):
        if dns not in opcoes_dns:
            opcoes_dns[dns] = f'{dns} (personalizado)'

    dns_escolhido = request.GET.get('dns', '')
    listas = ListaCanais.objects.none()

    if dns_escolhido:
        # Listas cujo servidor resulta no DNS escolhido
        q = Q()
        for s in Servidor.objects.all():
            if s.endereco and s.endereco == dns_escolhido:
                q |= Q(servidor=s)
        # Listas com algum app usando dns_customizado igual ao escolhido
        q |= Q(apps__dns_customizado=dns_escolhido)
        listas = (
            ListaCanais.objects
            .filter(q, ativa=True)
            .distinct()
            .select_related('cliente', 'servidor')
            .order_by('cliente__nome')
        )

    return render(request, 'listas/filtro_servidor.html', {
        'opcoes_dns': opcoes_dns,
        'dns_escolhido': dns_escolhido,
        'listas': listas,
    })


@login_required
def lista_playlist(request, pk):
    """Devolve a playlist pronta para copiar, ou redireciona para baixar a M3U."""
    from django.http import JsonResponse
    from .playlist import PlaylistIndisponivel, gerar
    lista = get_object_or_404(ListaCanais.objects.select_related('servidor'), pk=pk)
    tipo = request.GET.get('tipo', 'm3u')
    lista_app = None
    if tipo == 'app':
        lista_app = get_object_or_404(ListaApp.objects.select_related('app'), pk=request.GET.get('app') or 0, lista=lista)
    if tipo not in ('m3u', 'curto', 'app'):
        return JsonResponse({'erro': 'Tipo de playlist inválido.'}, status=400)
    try:
        texto, origem = gerar(lista, tipo, lista_app)
    except PlaylistIndisponivel as e:
        return JsonResponse({'erro': str(e)}, status=400)
    if request.GET.get('baixar') and tipo == 'm3u':
        return redirect(texto)
    return JsonResponse({'texto': texto, 'origem': origem})
