import json
import os
import urllib.request

from django.core.management.base import BaseCommand, CommandError

from clientes.chatwoot import Chatwoot, ErroChatwoot, organizar


class Command(BaseCommand):
    help = ('Marca no Chatwoot os clientes do IPTV: etiqueta no contato e nas conversas '
            'da caixa Celular, e tipo Cliente. Sem --aplicar só mostra o que faria.')

    def add_arguments(self, parser):
        parser.add_argument('--aplicar', action='store_true', help='Faz as alterações de verdade.')
        parser.add_argument('--caixa', default='Celular')
        parser.add_argument('--etiqueta', default='cliente-iptv')
        parser.add_argument('--sem-tipo', action='store_true', help='Não mexe no tipo do contato.')
        parser.add_argument('--url', default=os.environ.get('CHATWOOT_URL', 'https://chatwoot.losangosolucoes.com.br'))
        parser.add_argument('--de-api', metavar='URL_IPTV',
                            help='Lê os clientes pela API do IPTV (ex.: https://tv.rdmon.com) em vez do banco local. '
                                 'Usa IPTV_TOKEN.')
        parser.add_argument('--conta', default=os.environ.get('CHATWOOT_CONTA', '1'))

    def handle(self, *args, **o):
        token = os.environ.get('CHATWOOT_TOKEN', '')
        if not token and not o['de_api']:
            raise CommandError('Defina CHATWOOT_TOKEN (token de acesso do seu perfil no Chatwoot).')
        cw = Chatwoot(o['url'], o['conta'], token)
        if not o['aplicar']:
            self.stdout.write('PRÉVIA: nada será alterado. Rode de novo com --aplicar.\n')
        iptv = self._da_api(o['de_api']) if o['de_api'] else None
        try:
            r = organizar(cw, caixa_nome=o['caixa'], etiqueta=o['etiqueta'],
                          tipo=None if o['sem_tipo'] else 'customer',
                          aplicar=o['aplicar'], saida=self.stdout.write, iptv=iptv)
        except ErroChatwoot as e:
            raise CommandError(str(e))

        verbo = 'Feito' if o['aplicar'] else 'Faria'
        self.stdout.write(
            f"\n{r['contatos']} contatos do IPTV encontrados na caixa {o['caixa']}.\n"
            f"{verbo}: {r['etiqueta_contato']} etiquetas em contatos, {r['conversas']} em conversas, "
            f"{r['tipo']} mudanças de tipo para Cliente."
        )
        if r['tipo_recusado']:
            self.stdout.write('O Chatwoot não aceitou mudar o tipo pela API; mude pela tela ou use --sem-tipo.')
        if r['erros']:
            self.stdout.write(f"{len(r['erros'])} erros (veja acima).")
        if r['sem_contato']:
            self.stdout.write(f"\nSem conversa na caixa {o['caixa']} ({len(r['sem_contato'])}): "
                              + ', '.join(r['sem_contato']))

    def _da_api(self, url):
        token = os.environ.get('IPTV_TOKEN', '')
        pedido = urllib.request.Request(f"{url.rstrip('/')}/api/v1/contatos/",
                                        headers={'User-Agent': 'iptv-manager', **({'X-Api-Token': token} if token else {})})
        try:
            with urllib.request.urlopen(pedido, timeout=30) as r:
                dados = json.loads(r.read().decode())
        except Exception as e:
            raise CommandError(f'Não consegui ler os contatos do IPTV: {e}')
        self.stdout.write(f"{dados['total']} números lidos do IPTV.")
        return {c['numero']: c['nome'] for c in dados['contatos']}
