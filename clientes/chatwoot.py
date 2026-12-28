"""
Organiza no Chatwoot os contatos que são clientes do IPTV.

Para cada contato do Chatwoot cujo telefone bate com um cliente, pagador
ou número extra de pagamento de uma lista ativa:
  - põe a etiqueta (padrão cliente-iptv) no contato;
  - põe a mesma etiqueta nas conversas dele na caixa escolhida (padrão Celular);
  - muda o tipo do contato para Cliente (customer), se estiver como lead ou visitante.

As etiquetas que já existiam são mantidas: a API do Chatwoot troca a lista
inteira, então a nova é somada às atuais antes de enviar.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from clientes.models import Cliente, NumeroPagamento, Pagador
from financeiro.baixa import numero_canonico


class ErroChatwoot(Exception):
    pass


class Chatwoot:
    def __init__(self, url, conta, token, pausa=0.15):
        self.base = f"{url.rstrip('/')}/api/v1/accounts/{conta}"
        self.token = token
        self.pausa = pausa

    def _pedir(self, metodo, caminho, params=None, corpo=None):
        url = self.base + caminho
        if params:
            url += '?' + urllib.parse.urlencode(params)
        dados = json.dumps(corpo).encode() if corpo is not None else None
        cabecalhos = {'Content-Type': 'application/json', 'Accept': 'application/json',
                      'User-Agent': 'iptv-manager'}  # a Cloudflare barra o 'Python-urllib'
        if self.token:  # sem token: quem põe é o proxy da sessão na nuvem
            cabecalhos['api_access_token'] = self.token
        pedido = urllib.request.Request(url, data=dados, method=metodo, headers=cabecalhos)
        for tentativa in range(4):
            try:
                with urllib.request.urlopen(pedido, timeout=30) as r:
                    texto = r.read().decode() or '{}'
                time.sleep(self.pausa)
                return json.loads(texto)
            except urllib.error.HTTPError as e:
                if e.code == 429 and tentativa < 3:
                    time.sleep(2 * (tentativa + 1))
                    continue
                raise ErroChatwoot(f'{metodo} {caminho}: HTTP {e.code} {e.read()[:200]!r}')
            except urllib.error.URLError as e:
                if tentativa < 3:
                    time.sleep(2)
                    continue
                raise ErroChatwoot(f'{metodo} {caminho}: {e.reason}')

    def caixas(self):
        return self._pedir('GET', '/inboxes').get('payload', [])

    def contatos(self):
        pagina = 1
        while True:
            lote = self._pedir('GET', '/contacts', {'page': pagina, 'sort': 'name'}).get('payload', [])
            if not lote:
                return
            yield from lote
            pagina += 1

    def contato(self, contato_id):
        return self._pedir('GET', f'/contacts/{contato_id}').get('payload', {})

    def etiquetas_contato(self, contato_id):
        return self._pedir('GET', f'/contacts/{contato_id}/labels').get('payload', [])

    def definir_etiquetas_contato(self, contato_id, etiquetas):
        self._pedir('POST', f'/contacts/{contato_id}/labels', corpo={'labels': etiquetas})

    def conversas_contato(self, contato_id):
        return self._pedir('GET', f'/contacts/{contato_id}/conversations').get('payload', [])

    def definir_etiquetas_conversa(self, conversa_id, etiquetas):
        self._pedir('POST', f'/conversations/{conversa_id}/labels', corpo={'labels': etiquetas})

    def mudar_tipo(self, contato_id, tipo):
        self._pedir('PUT', f'/contacts/{contato_id}', corpo={'contact_type': tipo})


def numeros_do_iptv():
    """
    {numero_canonico: nome} de quem tem lista ativa: o cliente (das listas
    sem pagador separado e das com pagador, já que ele também fala no
    WhatsApp), o pagador e os números extras de pagamento.
    """
    numeros = {}

    def guardar(numero, nome):
        c = numero_canonico(numero)
        if len(c) >= 10:
            numeros.setdefault(c, nome)

    for cli in Cliente.objects.filter(ativo=True, listas__ativa=True).distinct():
        guardar(cli.whatsapp, cli.nome)
    for pag in Pagador.objects.filter(listas_pagas__ativa=True).distinct():
        guardar(pag.whatsapp, pag.nome)
    for extra in NumeroPagamento.objects.select_related('pagador', 'cliente'):
        dono = extra.pagador or extra.cliente
        guardar(extra.whatsapp, extra.nome or (dono.nome if dono else ''))
    return numeros


def organizar(cw, caixa_nome='Celular', etiqueta='cliente-iptv', tipo='customer',
              aplicar=False, saida=print, iptv=None):
    """
    Devolve um resumo. Com aplicar=False só mostra o que faria.
    iptv: {numero_canonico: nome}; padrão, os números do banco (numeros_do_iptv).
    """
    caixa = next((c for c in cw.caixas()
                  if str(c.get('name', '')).strip().lower() == caixa_nome.strip().lower()), None)
    if not caixa:
        raise ErroChatwoot(f'Caixa "{caixa_nome}" não encontrada no Chatwoot.')
    caixa_id = caixa['id']

    if iptv is None:
        iptv = numeros_do_iptv()
    achados = set()
    resumo = {'contatos': 0, 'etiqueta_contato': 0, 'tipo': 0, 'conversas': 0,
              'tipo_recusado': False, 'sem_contato': [], 'erros': []}
    tipo_funciona = None

    for ct in cw.contatos():
        num = numero_canonico(ct.get('phone_number') or '')
        if num not in iptv:
            continue
        conversas = [c for c in cw.conversas_contato(ct['id']) if c.get('inbox_id') == caixa_id]
        if not conversas:
            continue
        achados.add(num)
        resumo['contatos'] += 1
        acoes = []
        try:
            atuais = cw.etiquetas_contato(ct['id'])
            if etiqueta not in atuais:
                acoes.append('etiqueta no contato')
                resumo['etiqueta_contato'] += 1
                if aplicar:
                    cw.definir_etiquetas_contato(ct['id'], atuais + [etiqueta])

            tipo_atual = ct.get('contact_type')
            if tipo and tipo_atual != tipo and tipo_funciona is not False:
                acoes.append(f'tipo {tipo_atual or "?"} → {tipo}')
                resumo['tipo'] += 1
                if aplicar:
                    cw.mudar_tipo(ct['id'], tipo)
                    if tipo_funciona is None:
                        tipo_funciona = cw.contato(ct['id']).get('contact_type') == tipo
                        if not tipo_funciona:
                            resumo['tipo_recusado'] = True
                            resumo['tipo'] -= 1
                            acoes[-1] += ' (o Chatwoot não aceitou)'

            for conv in conversas:
                labels = conv.get('labels') or []
                if etiqueta not in labels:
                    acoes.append(f'etiqueta na conversa {conv["id"]}')
                    resumo['conversas'] += 1
                    if aplicar:
                        cw.definir_etiquetas_conversa(conv['id'], labels + [etiqueta])
        except ErroChatwoot as e:
            resumo['erros'].append(f'{ct.get("name")}: {e}')
            saida(f'  ERRO {ct.get("name")}: {e}')
            continue

        nome_iptv = iptv[num]
        saida(f'{ct.get("name")} ({ct.get("phone_number")}) = {nome_iptv}: '
              + (', '.join(acoes) if acoes else 'já estava certo'))

    resumo['sem_contato'] = sorted(nome for num, nome in iptv.items() if num not in achados)
    return resumo
